"""Explicit single-session binding to a trusted, local, isolated ScienceDiscovery Runner.

This file also serves as the operator CLI. No tool accepts an endpoint or token.
Only the server's isolated workspace is used. Never mount the desktop filesystem.
"""
import argparse
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import getpass
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import threading
import time
import uuid


ROOT = Path.home() / ".local/share/science.discovery.native/runner-v1"
WAIT_SECONDS = 120


def path(sid):
    if not isinstance(sid, str) or not re.fullmatch(r"web_[A-Za-z0-9_-]{1,128}", sid):
        return None
    return ROOT / (sid + ".json")


@dataclass(frozen=True)
class Binding:
    session: str
    port: int
    runner: str
    policy: str
    token: str = field(repr=False)

    def __post_init__(self):
        if (not path(self.session) or type(self.port) is not int or not 1024 <= self.port <= 65535
                or self.policy not in ("ask", "fail")
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", self.runner)
                or not re.fullmatch(r"[!-~]{16,512}", self.token)):
            raise ValueError("invalid Runner configuration")


def binding(sid):
    """None means unbound. Invalid bindings never fall back to local execution."""
    if not sid or sid[0] or not (file := path(sid[1])):
        return None
    try:
        if not os.path.lexists(file):
            return None
        if ROOT.is_symlink() or file.is_symlink():
            return False
        with file.open("rb") as f:
            info = os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or not hasattr(os, "getuid")
                    or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 4096):
                return False
            value = Binding(**json.loads(f.read(4097)))
        return value if value.session == sid[1] else False
    except (OSError, ValueError, TypeError):
        return False


def request(b, route, payload=None):
    """No proxies or redirects. Use upstream Runner request signing for execution.

    Managed execution endpoints answer 202 (accepted) or 200 (duplicate
    submission returns the original receipt); both are success statuses and
    the code is returned alongside the payload for the caller to distinguish.
    """
    content = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else None
    headers = {"Authorization": "Bearer " + b.token}
    if content is not None:
        headers["Content-Type"] = "application/json"
    execute = route == "/execute-shell" or route == "/shell-executions"
    if execute:
        timestamp = str(int(time.time() * 1000))
        signed = timestamp + "\n" + hashlib.sha256(content).hexdigest()
        headers["x-science-execution-timestamp"] = timestamp
        headers["x-science-execution-signature"] = hmac.new(b.token.encode(), signed.encode(), "sha256").hexdigest()
    conn = http.client.HTTPConnection("127.0.0.1", b.port, timeout=40 if execute else 5)
    try:
        conn.request("POST" if content is not None else "GET", route, content, headers)
        response = conn.getresponse()
        if response.status not in (200, 202):
            raise ValueError("Runner request failed: " + str(response.status))
        data = json.loads(response.read(262145))
        if not isinstance(data, dict):
            raise ValueError("invalid Runner response")
        return data, response.status
    finally:
        conn.close()


def capability(b):
    h, _ = request(b, "/health")
    if (h.get("executionAuth") != "bearer+hmac-sha256" or not h.get("runnerVersion")
            or h.get("networkPolicy") != "none" or h.get("sandbox") != "bubblewrap"):
        raise ValueError("unsupported isolation or authentication")
    result, _ = request(b, "/execution-capability", {})
    if result.get("sandbox") != "bubblewrap" or type(result.get("ready")) is not bool:
        raise ValueError("unknown isolation state")
    return result


def path_list(value):
    """A file list as the runner reports it: a list of relative paths. Anything else
    (missing key, wrong type) reads as "nothing reported", never as a crash."""
    return [p for p in value if isinstance(p, str)] if isinstance(value, list) else []


def dispatch(b, command, operation):
    epoch = dict(id=uuid.uuid4().hex, sessionId=b.session, createdAt=datetime.now(timezone.utc).isoformat(),
                 reason="Desktop session tool permission", executeGrantScope="once",
                 environmentRevisionId="default", mounts=[dict(mode="read-write", source="workspace")], secretRefs=[], networkPolicy="none")
    payload = dict(executionId=operation, agentId="desktop", code=command,
                   kernelMode="ephemeral", permissionEpoch=epoch, runnerWorkspaceKey=b.session,
                   workspaceRoot="", executionTimeoutMs=30000, maxOutputBytes=32000)
    try:
        result, _ = request(b, "/execute-shell", payload)
        if (result.get("executionId") != operation or type(result.get("exitCode")) is not int
                or result.get("sandbox") != "bubblewrap" or result.get("networkPolicy") != "none"
                or result.get("kernelMode") != "ephemeral" or not isinstance(result.get("stdout"), str)
                or not isinstance(result.get("stderr"), str)):
            raise ValueError("incomplete execution")
        # The runner diffs a workspace snapshot taken before and after the shell
        # (upstream shell-session-manager.ts:504-509); these two lists are what the
        # turn-files row under the reply is built from.
        return dict(runnerId=b.runner, operationId=operation, success=result["exitCode"] == 0,
                    exitCode=result["exitCode"], stdout=result["stdout"][:32000],
                    stderr=result["stderr"][:32000], sandbox=result["sandbox"],
                    networkPolicy=result["networkPolicy"],
                    createdFiles=path_list(result.get("createdFiles")),
                    modifiedFiles=path_list(result.get("modifiedFiles")))
    except (OSError, ValueError, http.client.HTTPException):
        return dict(error="RUNNER_RESULT_UNKNOWN", operationId=operation, retry=False)


# --- Managed background executions (J lane, 0.9.261) ---
# Receipt-intent persistence mirrors the upstream SAVEPOINT recovery_intent
# semantics: submit is persisted, restart reconciliation only queries and
# never resubmits, cancelled records are settled, unknown stays unknown.

EXEC_FIELDS = ("executionId commandPreview commandDigest workspaceKey session agentId "
               "background queuedAt acceptedAt submissionDigest phase state outcome finishedAt "
               "observedAt timeoutMs note").split()
TERMINAL = ("completed", "failed", "cancelled")


def command_digest(command):
    return hashlib.sha256(command.encode()).hexdigest()


def records_path(session):
    """One receipt-intent file per session next to recovery-v1 (quick-v1 layout)."""
    if not isinstance(session, str) or not re.fullmatch(r"web_[A-Za-z0-9_-]{1,128}", session):
        return None
    from . import setup_sd
    digest = hashlib.sha256(("executions-v1:" + session).encode()).hexdigest()
    return setup_sd.STATE_DIR / "executions-v1" / (digest + ".json")


def _project(record):
    """Model-visible projection: keep EXEC_FIELDS only, drop internal fields."""
    return {key: record[key] for key in EXEC_FIELDS if key in record}


def load_records(session):
    """Read the session's receipts; sanitize legacy records in place."""
    path = records_path(session)
    if not path:
        return []
    from . import recovery
    try:
        data = recovery.read(path)
    except (ValueError, OSError):
        return []
    if not isinstance(data, list):
        return []
    dirty = False
    records = []
    for item in data:
        if not isinstance(item, dict):
            dirty = True
            continue
        record = _project(item)
        if record != item:
            dirty = True
        records.append(record)
    if dirty:
        try:
            recovery.write(path, records)
        except (ValueError, OSError):
            pass
    return records


def save_record(b, record):
    """Persist one receipt intent atomically; dedupe by executionId."""
    path = records_path(b.session)
    if not path:
        return record
    from . import recovery
    records = load_records(b.session)
    for i, item in enumerate(records):
        if item.get("executionId") == record["executionId"]:
            records[i] = record
            break
    else:
        records.append(record)
    try:
        recovery.write(path, records)
    except (ValueError, OSError):
        pass
    return record


def submit(b, execution_id, command, background=True, execution_timeout_ms=None):
    """POST /shell-executions: accepted (202) or duplicate receipt (200).

    The receipt is persisted as intent so a restart can reconcile by query
    only. This is the client-side separation of submission and observation.
    """
    epoch = dict(id=uuid.uuid4().hex, sessionId=b.session, createdAt=datetime.now(timezone.utc).isoformat(),
                 reason="Desktop session background tool permission", executeGrantScope="session",
                 environmentRevisionId="default", mounts=[dict(mode="read-write", source="workspace")], secretRefs=[], networkPolicy="none")
    payload = dict(executionId=execution_id, agentId="desktop", code=command,
                   kernelMode="ephemeral", permissionEpoch=epoch, runnerWorkspaceKey=b.session,
                   workspaceRoot="", background=background, maxOutputBytes=32000)
    if execution_timeout_ms is not None:
        payload["executionTimeoutMs"] = execution_timeout_ms
    data, code = request(b, "/shell-executions", payload)
    receipt = data.get("receipt") if isinstance(data.get("receipt"), dict) else {}
    record = dict(executionId=execution_id, commandPreview=command[:200], commandDigest=command_digest(command),
                  workspaceKey=b.session, session=b.session, agentId="desktop", background=background,
                  queuedAt=data.get("queuedAt"), acceptedAt=datetime.now(timezone.utc).isoformat(),
                  submissionDigest=receipt.get("requestDigest"), phase="pending", state=data.get("state", "queued"))
    return save_record(b, record)


def _same_execution(data, execution_id):
    """Runner managed records use `id` (ManagedExecution); accept legacy executionId."""
    return data.get("id") == execution_id or data.get("executionId") == execution_id


def status(b, execution_id):
    """GET /shell-executions/:id with owner query params from the Binding."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", execution_id):
        raise ValueError("invalid execution id")
    route = "/shell-executions/{}?sessionId={}&agentId=desktop".format(execution_id, b.session)
    try:
        data, _ = request(b, route)
    except ValueError as exc:
        if "failed: 404" in str(exc):
            raise ValueError("EXECUTION_NOT_FOUND: " + execution_id) from exc
        raise
    if not _same_execution(data, execution_id):
        raise ValueError("EXECUTION_NOT_FOUND: " + execution_id)
    return data


def logs(b, execution_id, cursor=0):
    """GET /shell-executions/:id/logs with cursor pagination."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", execution_id) or type(cursor) is not int or cursor < 0:
        raise ValueError("invalid logs query")
    route = "/shell-executions/{}/logs?sessionId={}&agentId=desktop&cursor={}".format(
        execution_id, b.session, cursor)
    try:
        data, _ = request(b, route)
    except ValueError as exc:
        if "failed: 404" in str(exc):
            raise ValueError("EXECUTION_NOT_FOUND: " + execution_id) from exc
        raise
    if not isinstance(data.get("chunks"), list) or "nextCursor" not in data:
        raise ValueError("invalid logs response")
    return data


def cancel(b, execution_id):
    """POST /shell-executions/:id/cancel with owner query params."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", execution_id):
        raise ValueError("invalid execution id")
    route = "/shell-executions/{}/cancel?sessionId={}&agentId=desktop".format(execution_id, b.session)
    try:
        data, _ = request(b, route, dict())
    except ValueError as exc:
        if "failed: 404" in str(exc):
            raise ValueError("EXECUTION_NOT_FOUND: " + execution_id) from exc
        raise
    if not _same_execution(data, execution_id):
        raise ValueError("EXECUTION_NOT_FOUND: " + execution_id)
    return data


def reconcile(b):
    """Restart reconciliation: query-only, never resubmit.

    - terminal state settles the record (outcome/finishedAt written);
    - unknown stays pending with an explicit do-not-resubmit note;
    - running keeps pending and refreshes observedAt;
    - Runner unreachable keeps the record pending (no exception out).
    Idempotent: settled records are not re-queried.
    """
    records = load_records(b.session)
    changed = False
    for record in records:
        if record.get("phase") == "settled":
            continue
        try:
            view = status(b, record["executionId"])
        except (OSError, ValueError, http.client.HTTPException):
            changed = True  # keep pending; observedAt untouched on failure
            continue
        state = view.get("state")
        if state in TERMINAL:
            if state == "cancelled":
                record.update(state="cancelled", phase="settled",
                              finishedAt=view.get("finishedAt"), observedAt=None)
            else:
                record.update(state=state, phase="settled", outcome=view.get("outcome"),
                              finishedAt=view.get("finishedAt"), observedAt=None)
            changed = True
        elif state == "unknown":
            record.update(state="unknown", note="状态未验证，不重放，等 Runner 恢复后用 execution_status 查询。")
            changed = True
        else:
            record.update(state=state, observedAt=datetime.now(timezone.utc).isoformat())
            changed = True
    if changed:
        path = records_path(b.session)
        if path:
            from . import recovery
            try:
                recovery.write(path, records)
            except (ValueError, OSError):
                pass
    return records


@dataclass
class Block:
    runner: str
    operation: str
    reason: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def action_id(self):
        return f"cancel_runner_{self.id}_{self.operation}"


async def run(host, ops, turn, command, b):
    sid = host.sid(ops)
    from . import runner_failures

    def finish(result):
        # Keep the model-facing dict unchanged; a RUNNER_* failure also leaves
        # a structured record on the turn so the reply view can draw the
        # plugin-side Runner-layer failure card after completion.
        if isinstance(result, dict) and str(result.get("error", "")).startswith("RUNNER_"):
            runner_failures.record(turn, result, getattr(b, "runner", None))
        return result

    def live():
        return host.inflight.get(sid) is turn and not turn.get("exited") and binding(sid) == b

    if not b or not live():
        return finish(dict(error="RUNNER_BINDING_INVALID", executed=False))
    targets = re.findall(r"(?i)\brunner\s+[`'\"]?([A-F0-9]{32})\b", turn.get("user_query", ""))
    if any(target.lower() != b.runner.lower() for target in targets):
        return finish(dict(error="RUNNER_NOT_BOUND", executed=False))
    if turn.get("runner_stop") or sid in host.runner_blocks:
        return finish(dict(error="RUNNER_STOPPED", executed=False, retry=False))
    try:
        status = await asyncio.to_thread(capability, b)
    except (OSError, ValueError, http.client.HTTPException):
        status = dict(ready=False, reason="connection-or-capability-unavailable")
    if not live():
        return finish(dict(error="RUNNER_BINDING_CHANGED", executed=False))
    if not isinstance(status.get("shell"), (dict, type(None))):
        return finish(dict(error="RUNNER_INVALID_CAPABILITY", executed=False))
    operation = uuid.uuid4().hex
    if status["ready"] and (status.get("shell") or {}).get("available") is not False:
        check = await ops.tool.check("bash", {"command": command})
        if not live() or check.decision != "allow":
            return dict(error="host_permission_required" if check.decision == "ask" else "host_denied",
                        executed=False)
        result = await asyncio.to_thread(dispatch, b, command, operation)
        if result.get("error"):
            turn["runner_stop"] = True
        else:
            # Keep what this execution wrote on the turn, so the row under the
            # reply can list it when the turn ends (upstream turn-files.ts
            # reads the same two lists off each execution record).
            turn.setdefault("executions", []).append(
                {key: result[key] for key in ("createdFiles", "modifiedFiles", "success")})
        return finish(result)
    turn["runner_stop"] = True
    reason = status.get("reason")
    if not isinstance(reason, str) or not re.fullmatch("[a-z0-9-]{1,80}", reason):
        reason = "shell-unavailable"
    failed = dict(error="RUNNER_UNAVAILABLE", reason=reason, runnerId=b.runner,
                  executed=False, retry=False)
    if b.policy == "fail":
        return finish(failed)
    block = Block(b.runner, operation, reason)
    if host.runner_blocks.setdefault(sid, block) is not block:
        return finish(failed)
    try:
        await host.render_targets(ops, [("conversation.input.below", "mode")])
        limit = time.monotonic() + WAIT_SECONDS
        while not block.cancel.is_set() and time.monotonic() < limit:
            await asyncio.sleep(.2)
            if host.inflight.get(sid) is not turn or turn.get("exited"):
                return finish(failed)
        action = "cancel" if block.cancel.is_set() else "timeout"
        return finish(dict(failed, recovery=dict(action=action, operationId=operation, decisionId=block.id)))
    finally:
        if host.runner_blocks.get(sid) is block:
            host.runner_blocks.pop(sid)
            await host.render_targets(ops, [("conversation.input.below", "mode")])


def main():
    parser = argparse.ArgumentParser(description="Bind a private desktop session to a loopback SD Runner.")
    parser.add_argument("action", choices=["bind", "status", "unbind"])
    parser.add_argument("session")
    parser.add_argument("--port", type=int)
    parser.add_argument("--policy", choices=["fail", "ask"], default="fail")
    parser.add_argument("--token-stdin", action="store_true")
    args = parser.parse_args()
    file = path(args.session)
    if not file or ROOT.is_symlink() or not hasattr(os, "getuid"):
        parser.error("use a local POSIX desktop web session")
    if args.action == "unbind":
        file.unlink(missing_ok=True)
        return
    if args.action == "bind":
        token = sys.stdin.readline().strip() if args.token_stdin else getpass.getpass("Runner token: ")
        b = Binding(args.session, args.port, uuid.uuid4().hex, args.policy, token)
    else:
        b = binding(("", args.session))
        if not b:
            parser.error("session is not bound or the binding is invalid")
    result = capability(b)
    if args.action == "bind":
        ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=ROOT, delete=False) as f:
            json.dump(vars(b), f)
        try:
            os.replace(f.name, file)
        finally:
            Path(f.name).unlink(missing_ok=True)
    print(json.dumps(dict(runnerId=b.runner, policy=b.policy, connected=True,
                          ready=result["ready"], reason=result.get("reason"))))


if __name__ == "__main__":
    main()
