"""Private, upgrade-independent checkpoints. The host remains authoritative."""
import asyncio
import hashlib
import json
import logging
import os
import tempfile
from weakref import WeakKeyDictionary
from pathlib import Path
from openjiuwen.core.extension.data.state_models import StateSnapshot
from . import setup_sd

log = logging.getLogger(__name__)
_locks = WeakKeyDictionary()
_mutations = WeakKeyDictionary()
_views = WeakKeyDictionary()
_checkpoints = WeakKeyDictionary()
CHECKPOINT_LIMIT = 64
_WORKER = os.urandom(16).hex()
CONFLICT_NOTICE = "研究进度已变化，请刷新后重试。"


class StateConflict(RuntimeError):
    """The host state version moved; the caller should retry from a fresh read."""
# Never restore UI actions, file grants, approvals, pending model calls or tool responses.
FIELDS = ("mode depth budget width template direction maxTokens branches active seq versions "
          "experiments export_drafts interruptedRuns design algorithm origins sd_history page plain_chat reader_font "
          "automaticReviewEnabled schemaVersion").split()

SCHEMA_VERSION = 1


def _json_clone(value):
    try:
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("State must contain only finite JSON values") from exc
    return json.loads(raw)


def migrate_state(state, target=SCHEMA_VERSION, migrations=None):
    """Upgrade a saved state one declared schema version at a time.

    Ported from the original migrateComponentState: positive integer versions,
    no downgrade, an explicit step for each version, JSON-only results, and
    the source snapshot is never mutated.
    """
    table = MIGRATIONS if migrations is None else migrations
    limit = 2**53 - 1
    if type(target) is not int or not 1 <= target <= limit:
        raise ValueError("Invalid state schema version")
    if not isinstance(state, dict):
        raise ValueError("Invalid state schema version")
    if "schemaVersion" in state:
        version = state["schemaVersion"]
        if type(version) is not int or not 1 <= version <= limit:
            raise ValueError("Invalid state schema version")
    else:
        version = 0  # legacy checkpoints predate the version field
    if version > target:
        raise ValueError("不支持的状态版本（State downgrade is unsupported）")
    current = _json_clone(state)
    while version < target:
        step = table.get(version)
        if step is None:
            raise ValueError(f"Missing state migration: research@{version}")
        upgraded = step(current)
        if not isinstance(upgraded, dict):
            raise ValueError("State migration result must be a JSON object")
        upgraded["schemaVersion"] = version + 1
        current = _json_clone(upgraded)
        version += 1
    return current


def _upgrade_from_v0(state):
    from . import experiment
    return experiment.upgrade_state(state)


MIGRATIONS = {0: _upgrade_from_v0}


def canonical_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def revision(version, value):
    return f"{version}:{digest(value)}"


def location(ops, ref):
    ctx = getattr(ops, "session_context", None)
    if os.environ.get("SD_DISABLE_RECOVERY") == "1":
        return
    if not ctx or not getattr(ctx, "session_id", None) or not hasattr(ref, "scope"):
        return
    meta = getattr(ctx, "metadata", {}) or {}
    if meta.get("team_name"):
        return
    if "user_id" not in meta:
        # beta1 constructs turn/tool contexts without a UI user_id. Resolve
        # only that host-bound local personal session, never another profile.
        if not ctx.session_id.startswith("web_"):
            return
        try:
            from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata
            saved = get_session_metadata(ctx.session_id, enable_writeback=False)
        except (ImportError, OSError, RuntimeError, TypeError, ValueError):
            return
        if (not isinstance(saved, dict) or saved.get("session_id") != ctx.session_id
                or saved.get("channel_id") not in ("web", "webui")
                or saved.get("team_name") or saved.get("user_id") != ""
                or not str(saved.get("mode")).startswith(("agent.", "code"))):
            return
        meta = saved
    group = ref.scope == "application"
    if group and not ref.key.startswith("study_"):
        return
    profile = os.environ.get("JIUWENSWARM_GATEWAY_CONFIG_DIR") or str(Path.home())
    identity = [os.path.realpath(profile), str(meta["user_id"]), ref.package,
                ref.scope, ref.key, None if group else ctx.session_id]
    digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return setup_sd.STATE_DIR / "recovery-v1" / (digest + ".json")


UI_FIELDS = (
    "chat_history", "chat_ix", "chat_label", "chat_mode", "chat_note", "chat_request",
    "chat_target", "detail", "expanded", "export_project", "export_token", "export_version",
    "file", "it_edit", "last_reply", "lookup_prompt", "mcp", "notice", "notice_kind",
    "notice_page", "outputs", "pending", "preview_link", "reader", "reply_version",
    "source_confirmation", "source_index", "tree_submission", "version",
)
# Each reader only gets the top-level fields it declared. Anything not listed
# (or an unknown reader) is invisible: ``view`` returns an empty mapping.
READER_FIELDS = {
    "prompt": (
        "mode", "active", "branches", "versions", "design", "width", "depth", "budget",
        "template", "direction", "seq", "schemaVersion",
        # Stage prompts and the token cap ride on the top-level state (ideas.PARAM_KEYS);
        # idea_defaults is the in-memory mirror of account-level settings.
        "maxTokens", "designPrompt", "aggregatePrompt", "propagatePrompt", "idea_defaults",
    ),
    "tool": (*FIELDS, "mcp"),
    "report": ("active", "branches", "versions"),
    "ui": tuple(sorted(set(FIELDS) | set(UI_FIELDS))),
}


def view(state, reader):
    """Return a top-level copy of ``state`` limited to what ``reader`` may read."""
    fields = READER_FIELDS.get(reader)
    if not fields or not isinstance(state, dict):
        return {}
    return {key: state[key] for key in fields if key in state}


def clean(state):
    data = {k: state[k] for k in FIELDS if k in state}
    # Only restore a passive view over this session's saved data. Never
    # replay an export, reopen a file, or join other sessions on upgrade.
    # Keep navigation only when it refers to retained records. Source
    # confirmations, file access and execution approvals stay ephemeral.
    versions = data.get("versions") or []
    selected = state.get("version")
    if data.get("page") == "versions" and versions:
        if selected is None:
            selected = versions[-1]["id"]
        record = next((v for v in versions if type(selected) is int and v["id"] == selected), None)
        if record:
            data["version"] = selected
            detail = state.get("detail")
            if detail in ("read", "trace", "diff", "sources"):
                data["detail"] = detail
            if detail == "diff":
                other = state.get("against")
                if type(other) is int and other != selected and any(v["id"] == other for v in versions):
                    data["against"] = other
            if detail == "sources":
                index = state.get("source_index")
                if type(index) is int and 0 <= index < len(record.get("sources") or []):
                    data["source_index"] = index
    if state.get("reader") == "@memory":
        data["reader"] = "@memory"
        center = state.get("memory_center")
        branches = data.get("branches", [])
        if (any(center == f"b{i}" for i in range(len(branches)))
                or any(center == f"v{v['id']}" for v in data.get("versions", []))):
            data["memory_center"] = center
    from . import output_files
    paths = output_files.checkpoint(state.get("outputs"))
    if paths:
        data["preview_paths"] = paths
    d = data.get("design")
    if d:
        d = data["design"] = dict(d, auto=False)
        for key in ("launch", "request", "adjust", "new", "migrated", "pendingModel", "source_job", "fork_error"):
            d.pop(key, None)
        if d.get("status") == "checking":
            d.pop("probeStage", None)
            d.update(status="design", error="上次验证已中断。请重新验证，搜索尚未启动。")
        if d.get("status") == "running":
            d.update(status="failed", interruption=True, error="服务已重启，上次搜索已中断。")
        if d.get("status") == "design" and d.get("step"):
            d.update(step=1, history=[])
            d.pop("probe", None)
            d.pop("model", None)
    if state.get("idea_live"):
        i = data["active"]
        data["branches"] = list(data["branches"])
        data["branches"][i] = dict(data["branches"][i], study_error="上次研究中断。可从最近的研究检查点继续。")
    return data


def write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("invalid recovery location")
    if data == []:
        path.unlink(missing_ok=True)
        return
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    if len(raw) > 32 * 1024**2:
        raise ValueError("checkpoint too large")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(hashlib.sha256(raw).hexdigest().encode() + b"\n" + raw)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def read(path):
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        return None
    if path.stat().st_size > 32 * 1024**2 + 65:
        raise ValueError("oversized checkpoint")
    digest, raw = path.read_bytes().split(b"\n", 1)
    if hashlib.sha256(raw).hexdigest().encode() != digest:
        raise ValueError("invalid checksum")
    return json.loads(raw)


def _history_payload(result):
    """Return the structured payload of one paired tool result, or None."""
    value = result.get("result")
    if value is None:
        text = result.get("text")
        if not isinstance(text, str):
            return None
        try:
            value = json.loads(text)
        except ValueError:
            return None
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _history_pairs(messages):
    """Pair each tool call with its result in host history order.

    Mirrors the original hydrate: calls enter a pending map by call ID and a
    later tool result pops its call, so results are observed in sequence
    order. Calls the host already paired in place (an outcome on the call
    itself without a separate result message) are kept at the end in their
    original order.
    """
    pending, pairs = {}, []
    for message in messages:
        if not isinstance(message, dict):
            continue
        uses = message.get("toolUses")
        if isinstance(uses, list):
            for call in uses:
                if (isinstance(call, dict) and isinstance(call.get("tool_use_id"), str)
                        and call["tool_use_id"] and isinstance(call.get("tool"), str)):
                    pending[call["tool_use_id"]] = call
        rows = message.get("toolResults")
        if isinstance(rows, list):
            for result in rows:
                if not isinstance(result, dict):
                    continue
                call = pending.pop(result.get("tool_use_id"), None)
                if call is not None:
                    pairs.append((call, result))
    for call in pending.values():
        if "result" in call or "text" in call:
            result = {
                "tool_use_id": call["tool_use_id"],
                "text": call.get("text") if isinstance(call.get("text"), str) else "",
                "isError": call.get("isError") is True,
            }
            if "result" in call:
                result["result"] = call["result"]
            pairs.append((call, result))
    return pairs


def _history_number(value, prefix):
    if isinstance(value, str) and value.startswith(prefix) and value[len(prefix):].isdigit():
        number = int(value[len(prefix):])
        return number if number > 0 else None
    return None


def rebuild_from_history(messages):
    """Rebuild whitelisted persistent fields from paired host tool history.

    Only successful ``search_literature`` and ``declare_artifact`` results
    contribute, using the same shapes the live writers produce:

    * search rows become the active branch's ``papers`` snapshot and its
      evidence ``notes`` / ``citations`` / ``note_ids`` (like
      ``conversation.save_paper``, capped at 12 notes);
    * declared artifacts become ``versions`` metadata records (no body text
      is present in history, so the record is marked ``cut``).

    Returns None when the history holds no recognized result.
    """
    from . import lab

    notes, note_ids, citations = [], {}, {}
    papers, versions = None, {}
    for call, result in _history_pairs(messages):
        if result.get("isError") is True:
            continue
        payload = _history_payload(result)
        if not isinstance(payload, dict) or payload.get("error"):
            continue
        name = call.get("tool")
        if name == "search_literature":
            rows = payload.get("rows")
            query, source = payload.get("query"), payload.get("source")
            if (not isinstance(rows, list) or not isinstance(query, str)
                    or not isinstance(source, str)):
                continue
            papers = {"query": query, "source": source, "rows": _json_clone(rows)}
            if isinstance(payload.get("provider"), str):
                papers["provider"] = payload["provider"]
            for row in rows:
                if not isinstance(row, dict):
                    continue
                identifier, title = row.get("identifier"), row.get("title")
                if not isinstance(identifier, str) or not isinstance(title, str):
                    continue
                note = (identifier + " · " + title)[:280]
                if note in notes or len(notes) >= 12:
                    continue
                notes.append(note)
                citations[note] = {k: v for k, v in row.items() if k != "abstract"}
                key = lab.digest(note)
                note_ids[key] = key[:32]
        elif name == "declare_artifact":
            version = _history_number(payload.get("version_id"), "version-")
            sha, path = payload.get("sha256"), payload.get("path")
            if (version is None or not isinstance(sha, str) or not isinstance(path, str)
                    or payload.get("unchanged") is True):
                continue
            versions[version] = {
                "id": version,
                "branch": 0,
                "path": ["主问题"],
                "stage": "report",
                "turn": call["tool_use_id"],
                "time": "",
                "model": None,
                "tools": [],
                "sha": sha,
                "text": "",
                "cut": True,
                "previous": None,
                "sources": [],
                "note_ids": {},
                "mcp": None,
                "citations": [],
                "file": path,
                "origin": "llm_declared",
                "artifact_root": _history_number(payload.get("artifact_id"), "result-") or version,
            }
    if papers is None and not versions:
        return None
    branch = {"name": "主问题", "notes": notes}
    if note_ids:
        branch.update(note_ids=note_ids, citations=citations)
    if papers is not None:
        branch["papers"] = papers
    state = {
        "schemaVersion": SCHEMA_VERSION,
        "mode": "off",
        "depth": 5,
        "budget": 100,
        "width": 2,
        "branches": [branch],
        "active": 0,
        "rebuilt_from_history": True,
    }
    if versions:
        items = [versions[key] for key in sorted(versions)][-lab.VERSION_LIMIT:]
        for index, record in enumerate(items):
            record["previous"] = items[index - 1]["sha"] if index else None
        state["versions"] = items
        state["seq"] = items[-1]["id"]
    return state


async def _history_state(ops, ref):
    """Best-effort hydrate for one missing session state, or None."""
    if getattr(ref, "scope", "") != "session":
        return None
    session = getattr(ops, "session", None)
    query = getattr(session, "messages", None)
    if not callable(query):
        return None
    try:
        view = await query()
    except Exception as exc:
        log.warning("SD history hydrate skipped (%s)", type(exc).__name__)
        return None
    if not isinstance(view, list):
        return None
    try:
        return rebuild_from_history(view)
    except (TypeError, ValueError, KeyError):
        log.warning("SD history hydrate rejected")
        return None


async def get(ops, ref):
    snap = await ops.state.get(ref)
    if snap.exists or snap.version:
        if snap.exists and getattr(ref, "scope", "") == "session" and isinstance(snap.value, dict):
            data = snap.value
            active = data.get("idea_live") or data.get("design", {})
            previous = active.get("worker") if active else None
            if previous and previous != _WORKER and (data.get("idea_live") or active.get("status") in ("running", "checking")):
                # The desktop worker was replaced. A saved running label is not
                # evidence that a task still has an attached model transport.
                clean_state = clean(data)
                return StateSnapshot(True, clean_state, snap.version)
        return snap
    path = location(ops, ref)
    if path:
        try:
            saved = await asyncio.to_thread(read, path)
            if saved is not None:
                # Old checkpoints have already dropped approvals. Explain
                # this only on the fallback path, not every ordinary render.
                d = saved.get("design") if ref.scope == "session" and isinstance(saved, dict) else None
                if isinstance(d, dict) and d.get("status") == "design" and d.get("step") == 1:
                    d["restoredDesign"] = True
                return StateSnapshot(True, saved, snap.version)
        except (ValueError, OSError) as exc:
            log.warning("SD recovery skipped (%s)", type(exc).__name__)
    rebuilt = await _history_state(ops, ref)
    if rebuilt is None:
        return snap
    # Host state and private copy are both gone: write the rebuild back once
    # against the missing snapshot's version. A concurrent writer that got
    # there first wins; the rebuilt value is still returned for this read.
    try:
        result = await put(ops, ref, rebuilt, expected_version=snap.version)
    except StateConflict:
        return StateSnapshot(True, _json_clone(rebuilt), snap.version)
    version = getattr(result, "version", None)
    if type(version) is not int:
        version = snap.version + 1
    return StateSnapshot(True, _json_clone(rebuilt), version)


async def capture(ops, ref):
    """Return the state bound to its host version, as a deep copy.

    The revision is the host version as a decimal string; changing the
    captured value can never alias the snapshot it came from.
    """
    snap = await get(ops, ref)
    value = getattr(snap, "value", None)
    value = None if value is None else _json_clone(value)
    return {"revision": str(snap.version), "value": value}


async def snapshot_or_get(ops, turn_or_state, ref, *, reader=None):
    """Read ``ref`` preferring this turn's snapshot, else re-read the host.

    Readers share one field table (``READER_FIELDS`` / :func:`view`): when the
    current turn already captured the session state together with its host
    version, tools and prompts read that snapshot instead of the live store.
    A missing or unversioned snapshot falls back to :func:`get`.  ``reader``
    limits the returned value to that reader's view for read-only callers.
    """
    turn = turn_or_state if isinstance(turn_or_state, dict) else None
    if (
        turn is not None
        and getattr(ref, "scope", "") == "session"
        and isinstance(turn.get("state"), dict)
        and type(turn.get("state_version")) is int
    ):
        value = _json_clone(turn["state"])
        if reader:
            value = view(value, reader)
        return StateSnapshot(True, value, turn["state_version"])
    snap = await get(ops, ref)
    if reader and isinstance(snap.value, dict):
        return StateSnapshot(snap.exists, view(snap.value, reader), snap.version)
    return snap


async def put(ops, ref, value, *, expected_version):
    if getattr(ref, "scope", "") == "session" and isinstance(value, dict):
        value["schemaVersion"] = SCHEMA_VERSION
    if getattr(ref, "scope", "") == "session":
        active = value.get("idea_live") or value.get("design", {})
        if value.get("idea_live") or active.get("status") in ("running", "checking"):
            active["worker"] = _WORKER
    result = await ops.state.set(ref, value, expected_version=expected_version)
    if getattr(result, "is_set", True) is False:
        raise StateConflict(CONFLICT_NOTICE)
    version = getattr(result, "version", None)
    if type(version) is not int:
        version = expected_version + 1
    _record_view(ops, ref, version, value)
    path = location(ops, ref)
    if path and (ref.scope == "application" or value.get("branches")):
        try:
            # Serialize *after* the host commit. Re-read inside the per-loop lock so
            # overlapping UI/progress events cannot overwrite a more recent state.
            loop = asyncio.get_running_loop()
            lock = _locks.setdefault(loop, asyncio.Lock())
            async with lock:
                current = await ops.state.get(ref)
                if current.exists:
                    data = current.value if ref.scope == "application" else clean(current.value)
                    await asyncio.to_thread(write, path, data)
        except Exception as exc:
            log.warning("SD host saved but recovery copy failed (%s)", type(exc).__name__)
    return result


def _state_key(ops, ref):
    ctx = getattr(ops, "session_context", None)
    meta = getattr(ctx, "metadata", {}) if ctx else {}
    return (
        getattr(ref, "package", None),
        getattr(ref, "scope", None),
        getattr(ref, "key", None),
        getattr(ctx, "session_id", None) if ctx else None,
        meta.get("user_id") if isinstance(meta, dict) else None,
    )


def _mutation_lock(ops, ref):
    loop = asyncio.get_running_loop()
    locks = _mutations.setdefault(loop, {})
    return locks.setdefault(_state_key(ops, ref), asyncio.Lock())


def _record_view(ops, ref, version, value):
    loop = asyncio.get_running_loop()
    views = _views.setdefault(loop, {})
    views[_state_key(ops, ref)] = {
        "version": version,
        "revision": revision(version, value),
    }


def view_stamp(ops, ref):
    """Last successfully committed revision seen locally for ``ref``, or None.

    Only a successful put advances the stamp. A failed write or a change that
    aborts (returns None) leaves the previous stamp untouched so a stale view
    can never be mistaken for a newer commit.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    return (_views.get(loop) or {}).get(_state_key(ops, ref))


def _state_label(ref):
    return ":".join(str(getattr(ref, part, "")) for part in ("package", "scope", "key"))


async def checkpoint(ops, phase, ref):
    """Record the committed host revision and digest at a turn checkpoint.

    The value is always captured fresh from the host (never reused across a
    write, and never advanced by a rejected ``expected_version``), so the
    entry belongs to the revision that is live at this phase.  History keeps
    the newest ``CHECKPOINT_LIMIT`` entries for this state address.
    """
    captured = await capture(ops, ref)
    raw = captured["revision"]
    version = int(raw) if raw.isdigit() else raw
    value = captured["value"]
    entry = {
        "phase": phase,
        "ref": _state_label(ref),
        "version": version,
        "digest": None if value is None else digest(value),
    }
    loop = asyncio.get_running_loop()
    rows = _checkpoints.setdefault(loop, {}).setdefault(_state_key(ops, ref), [])
    rows.append(entry)
    del rows[:-CHECKPOINT_LIMIT]
    log.info("SD state checkpoint %s %s v%s %s",
             phase, entry["ref"], version, entry["digest"])
    return dict(entry)


def checkpoints(ops, ref):
    """Recorded trace checkpoints for ``ref``, oldest first."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return []
    rows = (_checkpoints.get(loop) or {}).get(_state_key(ops, ref)) or []
    return [dict(row) for row in rows]


async def mutate(ops, ref, change, *, attempts=3):
    """Serialize a read-modify-write of one state document with version retry.

    Ported from the original StateCoordinator's optimistic update loop:
    ``change(snapshot)`` receives the current host snapshot (a fresh read on
    every attempt) and returns the replacement value, or None to abort without
    writing.  The write always carries that snapshot's host version as
    expected_version; a version conflict retries from a new read.  Returns the
    committed snapshot (with schemaVersion stamped by put), or None when the
    change aborted.  After ``attempts`` conflicts a StateConflict is raised so
    event entry points can render a retryable notice.
    """
    if type(attempts) is not int or attempts < 1:
        raise ValueError("attempts must be a positive integer")
    async with _mutation_lock(ops, ref):
        for attempt in range(attempts):
            snap = await get(ops, ref)
            proposal = change(snap)
            if proposal is None:
                return None
            expected = snap.version
            try:
                result = await put(ops, ref, proposal, expected_version=expected)
            except StateConflict:
                if attempt + 1 < attempts:
                    continue
                raise
            if getattr(result, "is_set", True) is False:
                if attempt + 1 < attempts:
                    continue
                raise StateConflict(CONFLICT_NOTICE)
            version = getattr(result, "version", None)
            if type(version) is int:
                # Read-after-write barrier: confirm the committed host revision
                # through capture (I3).  A different revision means another
                # writer replaced the value; recompute on a fresh read.
                checked = await capture(ops, ref)
                if checked["revision"] != str(version):
                    if attempt + 1 < attempts:
                        continue
                    raise StateConflict(CONFLICT_NOTICE)
            else:
                version = expected + 1
            return StateSnapshot(True, _json_clone(proposal), version)
    raise StateConflict(CONFLICT_NOTICE)
