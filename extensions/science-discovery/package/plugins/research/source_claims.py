"""Bind user-selected WorkSwarm text attachments to the report that cites them."""
import asyncio
from pathlib import Path
import re

from . import continuity, lab, memory, recovery, report_files, setup_sd

# Machine-readable error codes, named constants instead of bare strings
# (mirrors upstream MEMORY_GRAPH_UNAUTHORIZED in packages/memory's client).
INACTIVE_TOOL_CONTEXT = "inactive_tool_context"
GRAPH_DISABLED = "graph_disabled"
INVALID_QUERY = "invalid_query"
EXPECTED_TEXT_FILE_CLAIM = "expected_text_file_claim"
CLAIM_SCOPE_OR_LIMIT = "claim_scope_or_limit"
ALIAS_CONFLICT = "alias_conflict"
UNKNOWN_SOURCE_FILE = "unknown_source_file"
SOURCE_LIMIT = "source_limit"
HOST_PERMISSION_REQUIRED = "host_permission_required"
HOST_DENIED = "host_denied"
SOURCE_UNAVAILABLE = "source_unavailable"
INCOMPLETE_SOURCE = "incomplete_source"
SOURCE_NOT_ELIGIBLE = "source_not_eligible"


async def uploads(ops):
    """Only accept assets registered in this local session by WorkSwarm."""
    ctx = ops.session_context
    async with asyncio.timeout(7), setup_sd.local_gateway() as rpc:
        meta = await rpc("session.get_metadata", {"session_id": ctx.session_id})
        continuity.domain(meta, ctx)
        response = await rpc("session.assets.list", {"session_id": ctx.session_id})
    result = {}
    for asset in response.get("assets", []):
        path = Path(asset.get("path") or "")
        key = asset.get("asset_id")
        if (asset.get("source") == "upload" and key and path.is_absolute()
                and not path.name.startswith(".") and path.suffix.lower() in report_files.FORMATS):
            result[key] = str(path)
    return result


def lookup(state, files, query):
    terms = set(query.casefold().split())
    hits = []
    for key, path in files.items():
        hits.append(dict(id=key, label="SourceFile", extra=dict(file_id=key, filename=Path(path).name)))
    for item in memory.project(memory.snapshot(state))["nodes"]:
        hits.append(dict(id=item["key"], label=item["kind"], extra=dict(title=item["title"][:240])))
    def rank(hit):
        title = " ".join(hit["extra"].values()).casefold()
        return sum(term in title for term in terms)
    matches = sorted(filter(rank, hits), key=rank, reverse=True)
    return dict(hits=matches[:25], total=len(matches), truncated=len(matches) > 25)


async def invoke(host, ops, turn, name, args):
    from .extension import STATE, graph_setting, unpack
    sid = host.sid(ops)
    request = turn.get("request_id")

    def active():
        return (request and turn.get("request_id") == request and turn.get("user_query")
                and host.sid(ops) == sid and host.inflight.get(sid) is turn
                and not any(turn.get(k) for k in ("exited", "lookup_only", "brief", "conversation_only",
                                                   "native_search", "local_reply")))

    if not active():
        return dict(error=INACTIVE_TOOL_CONTEXT)
    pref = await recovery.get(ops, graph_setting(ops))
    if pref.exists and pref.value.get("disabled"):
        return dict(error=GRAPH_DISABLED)
    state = unpack(await recovery.snapshot_or_get(ops, turn, STATE))
    files = await uploads(ops)
    if not active():
        return dict(error=INACTIVE_TOOL_CONTEXT)
    scope = (sid, request, state["active"])
    if name == "query_graph":
        query = args.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > 512:
            return dict(error=INVALID_QUERY)
        result = lookup(state, files, query)
        seen = turn.setdefault("graph_uploads", {})
        for hit in result["hits"]:
            if hit["label"] == "SourceFile":
                seen[hit["id"]] = (scope, files[hit["id"]])
        return result

    text = args.get("content")
    refs = args.get("cites_source_file_aliases")
    if (not isinstance(text, str) or not text.strip() or len(text) > 2000 or continuity.forbidden(text)
            or not isinstance(refs, dict) or not 1 <= len(refs) <= 3
            or any(args.get(k) for k in ("cites_evidence_aliases", "cites_artifact_aliases",
                                         "cites_db_record_aliases", "artifact_id"))):
        return dict(error=EXPECTED_TEXT_FILE_CLAIM)
    pending = turn.get("file_claims") or dict(scope=scope, files={}, claims=[])
    if pending["scope"] != scope or len(pending["claims"]) >= 50:
        return dict(error=CLAIM_SCOPE_OR_LIMIT)
    snapshots = dict(pending["files"])
    for alias, key in refs.items():
        if (not re.fullmatch(r"sourcefile[1-9][0-9]?", alias) or not isinstance(key, str)
                or key not in files or turn.get("graph_uploads", {}).get(key) != (scope, files[key])):
            return dict(error=UNKNOWN_SOURCE_FILE, message="Use query_graph with the uploaded filename first.")
        if alias in snapshots and snapshots[alias]["key"] != key:
            return dict(error=ALIAS_CONFLICT)
        if alias in snapshots:
            continue
        if len(snapshots) >= 3:
            return dict(error=SOURCE_LIMIT)
        path = files[key]
        options = dict(file_path=path)
        check = await ops.tool.check("read_file", options)
        if check.decision != "allow":
            return dict(error=HOST_PERMISSION_REQUIRED if check.decision == "ask" else HOST_DENIED)
        if not active():
            return dict(error=INACTIVE_TOOL_CONTEXT)
        reply = await ops.tool.call("read_file", options)
        data = getattr(reply.result, "data", None)
        if not getattr(reply.result, "success", False) or not isinstance(data, dict):
            return dict(error=SOURCE_UNAVAILABLE)
        lines = (data.get("content") or "").splitlines()
        if (data.get("file_path") != path or not lines or data.get("start_line") != 1
                or data.get("line_count") != len(lines) or data.get("end_line") != len(lines)
                or len(lines) >= 2000 or any(not line.startswith(f"{i:6}\t") for i, line in enumerate(lines, 1))):
            return dict(error=INCOMPLETE_SOURCE)
        content = "\n".join(line[7:] for line in lines)
        if len(content) > 50000 or not content.strip() or continuity.forbidden(content):
            return dict(error=SOURCE_NOT_ELIGIBLE)
        snapshots[alias] = dict(key=key, name=Path(path).name, text=content)
    if not active():
        return dict(error=INACTIVE_TOOL_CONTEXT)
    claim = dict(text=text, aliases=list(refs))
    if claim not in pending["claims"]:
        pending["claims"].append(claim)
    pending["files"] = snapshots
    turn["file_claims"] = pending
    return dict(status="pending_artifact", claim_id="claim-" + str(pending["claims"].index(claim)+1),
                aliases=list(refs), message="Call declare_artifact last to commit the file citations.")


def attach(state, turn, sid, body):
    """Prepare verified input versions on the same uncommitted copy as the report."""
    pending = turn.get("file_claims")
    if not pending:
        return {}
    if pending["scope"] != (sid, turn["request_id"], state["active"]):
        raise ValueError("claim_scope_changed")
    tokens = set(re.findall(r"\[(sourcefile[1-9][0-9]?)\]", body))
    if tokens != pending["files"].keys():
        raise ValueError("citation_alias_mismatch")
    inputs = []
    for alias, src in pending["files"].items():
        key = "upload-" + lab.digest(turn["request_id"] + "/" + alias)
        if not report_files.save_text(state, "uploads/" + src["name"], src["text"], None, key):
            raise ValueError("source_snapshot_failed")
        v = state["versions"][-1]
        v.update(upload_id=src["key"], normalized=True)
        inputs.append(dict(id=v["id"], sha=v["sha"], sourcefile=True, alias=alias))
    return dict(file_claims=pending["claims"], inputs=inputs, reference_schema=1, sources=[], citations=[])
