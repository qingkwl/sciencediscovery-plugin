"""Local Quick checks. A background job never retains a WorkSwarm capability."""
import json
import logging
from pathlib import Path
import re
import threading
import time
import uuid

from . import lab, recovery, report_refs

QUIET = 60
_lock = threading.Lock()
_pending = set()
# Scheduled runs only: path -> Timer, and path -> {"taskId", "status"} shared with the runner.
# A cancelled job keeps its entry until the timer thread exits, so a late wake-up is refused.
_timers = {}
_jobs = {}


def receipt(turn, call_id, text):
    try:
        result = json.loads(text)
    except (ValueError, TypeError):
        return
    if (isinstance(result, dict) and result.get("unchanged") is False
            and isinstance(call_id, str) and 0 < len(call_id) <= 160
            and isinstance(result.get("version_id"), str)):
        turn.setdefault("published", {})[result["version_id"]] = (
            call_id, result.get("path"), result.get("sha256"), time.time()
        )


def admit(state, declared, turn):
    if state.get("automaticReviewEnabled") is not True:
        return []
    jobs = []
    for v in declared:
        ident = "version-" + str(v["id"])
        match = turn.get("published", {}).get(ident)
        if (not match or v.get("quick_task") or Path(v["file"]).suffix.lower() not in (".md", ".markdown")
                or match[1:3] != (v["file"], v["sha"]) or lab.digest(v["text"]) != v["sha"]):
            continue
        v["quick_task"] = dict(
            id=uuid.uuid4().hex, toolCallId=match[0], artifactVersionId=ident,
            artifactContentHash=v["sha"], sourceRunId=v["request_id"],
            reviewLevel="quick", origin="artifact_registered", status="queued",
            createdAt=match[3], dueAt=match[3] + QUIET, reviewIds=[])
        jobs.append(v)
    return jobs


def check(task, filename, body, resolved):
    """Inspect frozen bytes only. Never open links, execute content or infer factual accuracy."""
    if lab.digest(body) != task["artifactContentHash"]:
        raise ValueError("snapshot changed")
    plain = re.sub(r"(?ms)^(?:```|~~~).*?^(?:```|~~~).*?$|`[^`\n]+`", "", body)
    aliases = set(re.findall(r"(?<![!\\])\[((?:sourcefile|artifact|evidence|dbrecord)\d+)\](?![\[(])", plain))
    citations = set(re.findall(r"(?<![!\\])\[(\d+)\](?![\[(])", plain))
    definitions = set(re.findall(r"(?m)^\s*\[(\d+)\](?:\s+|:\s*)\S", plain))
    findings = []
    if aliases - resolved:
        findings.append("有引用缺少可回读的成果或来源快照。")
    if citations - definitions:
        findings.append("有编号引用未找到对应的参考文献条目。")
    if re.search(r"\d+(?:\.\d+)?\s*(?:%|％)", plain) and not aliases & resolved:
        findings.append("百分比未关联可追溯的证据，请核对数据来源。")
    checks = ["snapshot"]
    if aliases:
        checks.append("evidence_links")
    if citations:
        checks.append("citation")
    decision = "REVISE_AND_RETRY" if findings else "ACCEPT_AND_PROCEED" if len(checks) > 1 else "SKIPPED"
    finished = time.time()
    review = dict(id=uuid.uuid4().hex, taskId=task["id"], toolCallId=task["toolCallId"],
                  artifactLogicalName=filename, artifactVersionId=task["artifactVersionId"],
                  artifactContentHash=task["artifactContentHash"], reviewLevel="quick",
                  checks=checks, findings=findings, decision=decision, status="completed",
                  notChecked=["claim_support", "computation"], finishedAt=finished)
    return dict(task=dict(task, status="completed", reviewIds=[review["id"]], finishedAt=finished),
                review=review)


def location(ops, ref, task):
    base = recovery.location(ops, ref)
    if base and re.fullmatch("[a-f0-9]{32}", task["id"]):
        return base.parent.parent / "quick-v1" / (lab.digest(base.stem + task["id"]) + ".json")


def result(path, task):
    if not path:
        return
    data = recovery.read(path)
    if not data:
        return
    saved = data["task"]
    if any(saved[k] != task[k] for k in ("id", "toolCallId", "artifactVersionId", "artifactContentHash", "sourceRunId")):
        raise ValueError("wrong audit")
    if saved["status"] == "completed":
        review = data["review"]
        if (saved["reviewIds"] != [review["id"]] or review["taskId"] != task["id"]
                or any(review[k] != task[k] for k in ("toolCallId", "artifactVersionId", "artifactContentHash", "reviewLevel"))):
            raise ValueError("disconnected review")
    return data


def _run(path, task, filename, body, resolved, job=None):
    """Settle one scheduled job at most once. `job` is None only for direct replay callers."""
    try:
        if job is not None:
            with _lock:
                if path not in _pending or job.get("status") != "queued":
                    return
        try:
            try:
                data = check(task, filename, body, resolved)
            except Exception:
                data = dict(task=dict(task, status="failed", finishedAt=time.time()))
            if job is not None:
                with _lock:
                    if job.get("status") != "queued" or result(path, task):
                        return
                    job["status"] = data["task"]["status"]
                    recovery.write(path, data)
            else:
                recovery.write(path, data)
        finally:
            with _lock:
                _pending.discard(path)
                if job is not None:
                    _timers.pop(path, None)
                    _jobs.pop(path, None)
    except (OSError, ValueError):
        logging.getLogger(__name__).warning("Quick review could not be saved")


def schedule(ops, ref, state, v):
    """Return the durable result, or enqueue once. On restart use the original deadline."""
    task = v["quick_task"]
    try:
        path = location(ops, ref, task)
        if not path:
            return dict(error="当前会话不能保存审查记录。")
        with _lock:
            if path in _pending:
                return
            saved = result(path, task)
            if saved:
                return saved
            status = task.get("status", "queued")
            if status != "queued":
                # Cancelled or paused: never arm a timer again (including after a restart).
                return
            if len(_pending) >= 32:
                return dict(error="审查队列繁忙，请稍后刷新。")
            resolved = {r["label"] for r in report_refs.cited(state, v)}
            job = {"taskId": task["id"], "status": "queued"}
            timer = threading.Timer(max(0, task["dueAt"] - time.time()), _run,
                                    (path, dict(task), v["file"], v["text"], resolved, job))
            timer.daemon = True
            _pending.add(path)
            _jobs[path] = job
            _timers[path] = timer
            try:
                timer.start()
            except RuntimeError:
                _pending.discard(path)
                _jobs.pop(path, None)
                _timers.pop(path, None)
                raise
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        return dict(error="快速审查记录不可用，请检查本地存储。")


def cancel(version, path=None):
    """Cancel one pending job. Settled or already cancelled jobs keep their record verbatim."""
    task = (version or {}).get("quick_task")
    if not isinstance(task, dict):
        return None
    if task.get("status", "queued") not in ("queued", "paused"):
        return task
    with _lock:
        if path:
            try:
                if result(path, task):
                    return task
            except (OSError, ValueError):
                pass
        task["status"] = "cancelled"
        task["cancelledAt"] = time.time()
        for key, job in list(_jobs.items()):
            if job.get("taskId") != task["id"]:
                continue
            job["status"] = "cancelled"
            timer = _timers.pop(key, None)
            if timer is not None:
                timer.cancel()
            _pending.discard(key)
    return task


_LABELS = {"queued": "等待审查", "paused": "已暂停", "cancelled": "已取消",
           "completed": "已完成", "failed": "未得出结论"}


def list_jobs(state, results=None):
    """Quick checks of this session in due order. A settled result outranks the stored state."""
    items = []
    for v in state.get("versions", []):
        task = v.get("quick_task")
        if not isinstance(task, dict):
            continue
        data = (results or {}).get(v["id"])
        saved = data.get("task", {}) if isinstance(data, dict) else {}
        status = task.get("status", "queued")
        if status not in ("cancelled", "paused") and saved.get("status") in ("completed", "failed"):
            status = saved["status"]
        items.append(dict(
            id=task["id"], versionId=v["id"], file=v.get("file") or "",
            reviewLevel="quick", status=status, label=_LABELS[status],
            dueAt=task.get("dueAt"), createdAt=task.get("createdAt"),
            finishedAt=saved.get("finishedAt"),
            decision=(data.get("review") or {}).get("decision") if status == "completed" else None,
        ))
    return sorted(items, key=lambda item: (item["dueAt"], item["id"]))


def stored(ops, ref, state):
    """Durable results of this session's quick checks, keyed by version id. Never raises."""
    found = {}
    for v in state.get("versions", []):
        task = v.get("quick_task")
        if not isinstance(task, dict):
            continue
        try:
            data = result(location(ops, ref, task), task)
        except (OSError, ValueError):
            continue
        if data:
            found[v["id"]] = data
    return found
