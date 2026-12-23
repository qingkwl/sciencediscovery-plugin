"""Portable research checkpoints in WorkSwarm extension state. No private memory backend."""

from . import recovery
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
import re
import uuid
from openjiuwen.core.extension.data import StateRef
from . import lab, setup_sd

PACKAGE = "science.discovery.research"
# Deliberately excludes tool permissions, file excerpts, UI events and queued approvals.
KEEP = (
    "mode",
    "depth",
    "budget",
    "width",
    "template",
    "direction",
    "branches",
    "active",
    "seq",
    "versions",
    "experiments",
    "sd_history",
    "design",
    "algorithm",
    "origins",
)
MAX_BYTES = 4_000_000
READ_TOOLS = frozenset({"memory_search", "memory_get", "agent_memory_search"})


def parse(q):
    if q in ("保存研究进度", "保存科研进度"):
        return "save"
    if q in ("研究进度列表", "接续研究", "查看研究进度"):
        return "list"
    if q in ("继续上次研究", "接续上次研究"):
        return "load:1"
    m = re.fullmatch(r"(接续研究|恢复研究|继续研究|忘记研究进度)\s*#?(10|[1-9])", q)
    if m:
        return ("drop:" if m[1] == "忘记研究进度" else "load:") + m[2]


def occupied(s):
    return bool(
        s.get("versions")
        or s.get("design", {}).get("step")
        or len(s["branches"]) > 1
        or any(
            b["name"] != "主问题"
            or b.get("notes")
            or b.get("papers")
            or b.get("research")
            for b in s["branches"]
        )
    )


def domain(meta, ctx):
    """Use only the authenticated host's identity, never an id from user content."""
    uid = str(meta.get("user_id") or "")
    mode = meta.get("mode") or ""
    if (
        meta.get("session_id") != ctx.session_id
        or meta.get("channel_id") not in ("web", "webui")
        or uid != str(ctx.metadata.get("user_id") or "")
        or meta.get("team_name")
        or not (mode.startswith("agent.") or mode in ("agent", "code"))
    ):
        raise ValueError("unavailable identity")
    project = meta.get("project_id")
    root = meta.get("project_dir") or ""
    if not project or (project != "default" and not root):
        raise ValueError("unavailable project")
    if root:
        if not os.path.isabs(root):
            raise ValueError("invalid project")
        root = os.path.normcase(os.path.realpath(root))
    scope = [uid, meta["channel_id"], meta.get("work_mode"), project, root]
    return "study_" + lab.digest(json.dumps(scope, ensure_ascii=False))[:48]


async def host(ops):
    ctx = ops.session_context
    async with asyncio.timeout(7), setup_sd.local_gateway() as rpc:
        meta = await rpc("session.get_metadata", dict(session_id=ctx.session_id))
        key = domain(meta, ctx)
        status = await rpc("memory.status", dict(mode=meta["mode"]))
    return (
        StateRef(PACKAGE, key, scope="application"),
        status.get("enabled") is True,
        meta["project_id"] == "default",
    )


def forbidden(body):
    from jiuwenswarm.agents.harness.common.memory.forbidden import (
        contains_forbidden_memory_content,
    )

    return bool(
        re.search(
            r"sk-[\w-]{18,}|-----BEGIN [A-Z ]*PRIVATE KEY|Bearer\s+[\w.\-]{20,}",
            body,
            re.I,
        )
    ) or contains_forbidden_memory_content(body)


def study_title(data):
    """Prefer a topic or a successful search to a final acknowledgement."""
    b = data["branches"][data["active"]]
    objective = (data.get("design") or {}).get("objective")
    if data["mode"] == "evolve" and objective:
        return objective
    if b.get("objective") or b.get("name") not in (None, "", "主问题"):
        return b.get("objective") or b["name"]
    if objective:
        return objective
    versions = data.get("versions", [])
    for version in versions:
        search = version.get("literature") or {}
        if (version.get("branch") == data["active"] and search.get("rows")
                and search.get("query")):
            return search["query"]
    for v in reversed(versions):
        if v.get("branch") == data["active"] and v.get("file") and v.get("source_mime"):
            return os.path.basename(v["file"])
    return next((v["text"][:50] for v in reversed(versions) if v.get("text")), "研究笔记")


def display_title(item):
    # Rebuild the old auto-generated label without changing the saved bytes.
    title = study_title(item["data"]).strip() or "研究笔记"
    return title.splitlines()[0][:64]


def snapshot(s, sid):
    if not occupied(s):
        raise LookupError("还没有可保存的课题或成果。")
    if s.get("idea_live") or s.get("design", {}).get("status") in ("running", "checking"):
        raise LookupError("请等本轮结束或暂停后保存。")
    data = deepcopy({k: s[k] for k in KEEP if k in s})
    for v in data.get("versions", []):
        v.pop("mcp", None)
    for b in data["branches"]:
        # Search responses and abstracts are not a grant to reuse raw retrieved text.
        b.pop("papers", None)
        b.pop("retrieved", None)
        b.pop("lookup_query", None)
        b.pop("paper_request", None)
    d = data.get("design", {})
    if d:
        for k in ("request", "launch", "migrated", "adjust", "new", "summary", "error"):
            d.pop(k, None)
        d["auto"] = False
        if d["status"] == "design":
            d["id"] = uuid.uuid4().hex
            if d.get("input") or d["step"] >= 3:
                d.update(step=1, history=[])
                d.pop("model", None)
                d.pop("probe", None)
    title = study_title(data).strip() or "研究笔记"
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True)
    if len(raw.encode()) > MAX_BYTES:
        raise LookupError("研究进度超过 4 MB，请使用成果页导出研究包。")
    if forbidden(raw):
        raise LookupError("内容命中记忆保护规则，未保存。")
    return dict(
        token=uuid.uuid4().hex[:16],
        session=lab.digest(sid),
        title=title.splitlines()[0][:64],
        time=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        sha=lab.digest(raw),
        data=data,
    )


def resume(s, item):
    if occupied(s):
        raise LookupError("当前会话已有研究。请在同一工作区新建任务后恢复。")
    data = deepcopy(item["data"])
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True)
    if lab.digest(raw) != item["sha"] or forbidden(raw):
        raise LookupError("快照校验或记忆保护检查未通过。")
    origin = dict(
        title=display_title(item),
        time=item["time"],
        sha=item["sha"],
        session=item["session"][:12],
    )
    data["origins"] = (data.get("origins", []) + [origin])[-8:]
    for v in data.get("versions", []):
        v.setdefault("origin", origin)
    # Loading a checkpoint must not activate a mode the user already closed.
    data["page"] = data["mode"] if data["mode"] in ("tree", "evolve") else "versions"
    if data["mode"] == "off" and not data.get("versions"):
        data["page"] = "evolve" if data.get("design", {}).get("step") else "tree"
    s.clear()
    s.update(data)


def describe(item):
    d = item["data"]
    r = d["branches"][d["active"]].get("research")
    info = f"v{d.get('seq', 0)}" if d.get("seq") else "草稿"
    count = sum(len(b.get("notes", [])) for b in d["branches"])
    if count:
        info += f" · {count} 条证据"
    files = sum(bool(v.get("source_mime")) for v in d.get("versions", []))
    if files:
        info += f" · {files} 份文件快照"
    if r:
        info += " · 第 " + str(r["round"]) + " 轮"
    if d.get("design", {}).get("step"):
        info += " · Evolve " + str(d["design"]["step"]) + "/4"
    return dict(
        token=item["token"],
        title=display_title(item),
        info=info + " · " + item["time"][:16].replace("T", " ") + " UTC",
    )


def list_row(index, item):
    # Keep DOI and arXiv punctuation. A saved title is untrusted text, not
    # Markdown, and must never turn into an outbound link or a new list row.
    title = re.sub(r"[`\x00-\x1f\x7f\u2028-\u202e\u2066-\u2069]", " ", item["title"])
    return f"{index}. `{title.strip() or '研究笔记'}` · {item['info']}"


def list_hint(s, rows):
    if not rows:
        return "还没有保存的研究。"
    if occupied(s):
        return "当前会话已有研究。要恢复其他进度，请在同一工作区新建任务，再打开「已保存的研究」。"
    return "点「恢复研究」载入进度。恢复后不会自动运行实验。"


async def perform(ops, s, cmd):
    sid = ops.session_context.session_id
    s.pop("shelf", None)
    s["picker"] = "carry"
    try:
        ref, enabled, personal = await host(ops)
        if not enabled and not cmd.startswith("drop:"):
            raise LookupError(
                "宿主记忆已关闭，无法保存或恢复。仍可按编号忘记已保存的进度。"
            )
        old = await recovery.get(ops, ref)
        rows = old.value if old.exists else []
        s["shelf"] = dict(personal=personal, items=[describe(i) for i in rows])
        if cmd == "list":
            return list_hint(s, rows)
        if cmd == "save":
            item = snapshot(s, sid)
            rows = [item] + [i for i in rows if i["session"] != item["session"]]
            if len(rows) > 10 or len(json.dumps(rows, ensure_ascii=False).encode()) > 18_000_000:
                raise LookupError("进度已达到 10 份或 18 MB 的上限，请先忘记一份旧进度。")
            msg = "已保存研究进度。在同一工作区新建任务，发送「查看研究进度」选择要恢复的研究。"
        else:
            action, ident = cmd.split(":", 1)
            item = next(
                (
                    x
                    for i, x in enumerate(rows, 1)
                    if str(i) == ident or x["token"] == ident
                ),
                None,
            )
            if not item:
                raise LookupError("没有找到这份进度，请刷新列表。")
            if action == "load":
                resume(s, item)
                return "已恢复「" + display_title(item) + "」，未启动实验。"
            if action != "drop":
                raise ValueError("unknown action")
            rows = [x for x in rows if x["token"] != item["token"]]
            msg = "已忘记这份进度。原会话和已恢复的副本仍然保留。"
        try:
            result = await recovery.put(ops, ref, rows, expected_version=old.version)
        except recovery.StateConflict:
            raise LookupError("进度已变化，请刷新后重试。")
        if not result.is_set:
            raise LookupError("进度已变化，请刷新后重试。")
        s["shelf"]["items"] = [describe(i) for i in rows]
        return msg
    except LookupError as exc:
        if type(exc) is LookupError:
            return str(exc)
        return "未找到研究记录。"
    except Exception as exc:
        import logging

        logging.getLogger(__name__).warning(
            "Study continuity unavailable (%s)", type(exc).__name__
        )
        return "无法核对宿主记忆或会话范围。请检查本机网关连接。"


async def saved_studies(ops):
    ref, enabled, _ = await host(ops)
    if not enabled:
        raise LookupError("宿主记忆已关闭。")
    saved = await recovery.get(ops, ref)
    rows = []
    for item in saved.value if saved.exists else []:
        raw = json.dumps(item["data"], ensure_ascii=False, sort_keys=True)
        if lab.digest(raw) != item["sha"] or forbidden(raw):
            raise LookupError("快照校验未通过。")
        rows.append((item["token"], display_title(item), item["data"],
                     item["session"] == lab.digest(ops.session_context.session_id)))
    return rows
