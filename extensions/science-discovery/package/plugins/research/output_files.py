"""SD viewer links for host-delivered outputs. Resolve only in this session."""

from pathlib import Path, PurePosixPath
import json, re, asyncio, logging
from . import structures, lab, programs, preview_kind

DOCS = {
    ".csv",
    ".tsv",
    ".json",
    ".md",
    ".txt",
    ".py",
    ".tex",
    ".ipynb",
    ".log",
    ".jsonl",
}


def supported(name):
    return isinstance(name, str) and (
        structures.supported(name) or Path(name).suffix.lower() in DOCS
    )


def paths(call):
    try:
        args = (
            json.loads(call.arguments)
            if isinstance(call.arguments, str)
            else call.arguments
        )
        name = call.tool_name
        if name == "tool_call":
            name, args = args["name"], args["args"]
        if name == "send_file_to_user":
            raw = args.get("abs_file_path_list", [])
            if isinstance(raw, str) and raw.lstrip().startswith("["):
                raw = json.loads(raw)
            return raw[:10] if isinstance(raw, list) else [raw]
        if name in ("write_file", "edit_file"):
            return [args.get("file_path")]
    except (ValueError, TypeError, KeyError, AttributeError):
        pass
    return []


BINARY_PREVIEW_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".avif",
    ".ico", ".tif", ".tiff", ".pdf", ".xlsx",
)


def previewable(name):
    """A viewer-only path: the text documents, structures and binary kinds."""
    return supported(name) or (
        isinstance(name, str)
        and Path(name).suffix.lower() in BINARY_PREVIEW_SUFFIXES
    )


def relative(path, base, *, kinds=supported):
    if (
        not base
        or not kinds(path)
        or len(path) > 512
        or any(ord(x) < 32 for x in path)
    ):
        return
    p = Path(path)
    if p.is_absolute():
        try:
            p = p.relative_to(base)
        except ValueError:
            return
    if not p.parts or any(x.startswith(".") or ":" in x or "\\" in x for x in p.parts):
        return
    return p.as_posix()


async def workspace(ops):
    root = await ops.session.root() or await ops.session.cwd()
    if not root or not Path(root).is_absolute() or Path(root).parent == Path(root):
        return
    return str(Path(root))


def reference_name(raw):
    """Old reply cards may have stored an entire inline command as a path."""
    if not isinstance(raw, str):
        return ""
    return re.sub(r"^(?:样本|预览文件|分析文件)\s*[:：]\s*", "", raw.strip()).strip()


def command_reference(raw):
    # A backticked shell command is not a filename. Preserve spaces in true paths.
    match = re.match(
        r"^(?:python(?:[23](?:[.]\d+)?)?|pythonw|bash|sh|zsh|node|cat|head|tail|less|more|uv run)\s+",
        raw,
    )
    if not match:
        return False
    arg = raw[match.end():]
    return "/" in arg or arg.startswith("-") or arg.endswith((".py", ".sh", ".js"))


def display_entries(entries):
    # Keep the original key so already-rendered action IDs remain usable.
    unique = {}
    for key, raw in entries.items():
        name = reference_name(raw)
        if supported(name) and not command_reference(name):
            unique.setdefault(name, key)
    return {key: name for name, key in unique.items()}


def references(text):
    if not isinstance(text, str):
        return []
    return [
        reference_name(x)
        for x in re.findall(r"(?:`|\]\()([^`\n()]{1,400})(?:`|\))", text[:60000])
        if supported(reference_name(x)) and not command_reference(reference_name(x))
    ][:8]


async def listed_entries(ops, entries):
    """Match hints to host-listed regular files, never read their contents here.

    Runs on render so previous releases' reply cards are checked too. A missing
    binding or partial directory listing must not turn a guess into a link.
    """
    hints = display_entries(entries)
    if not hints:
        return {}
    sid = getattr(getattr(ops, "session_context", None), "session_id", None)
    if not sid:
        return {}
    try:
        async with asyncio.timeout(2):
            root = await ops.session.root()
            task = None
            if not root and any(Path(v).is_absolute() for v in hints.values()):
                task = await structures.task_root(ops)
            base = root or task
            candidates = {}
            parents = set()
            for key, raw in hints.items():
                absolute = Path(raw).is_absolute()
                if absolute and not base:
                    continue
                path = relative(raw, str(base or "/"))
                if not path or len(Path(path).parts) > 8:
                    continue
                options = [path]
                if not root:
                    if not absolute and "/" not in path:
                        options = ["work/" + path, "outputs/" + path]
                    elif not path.startswith(("work/", "outputs/")):
                        continue
                candidates[key] = options
                for item in options:
                    parents.update(str(d) for d in PurePosixPath(item).parents if str(d) != ".")
            if not candidates:
                return {}
            tree = await ops.session.files(expanded_paths=sorted(parents))
            if tree.get("status") != "ready" or ops.session_context.session_id != sid:
                return {}
            files = set()
            pending = list(tree.get("treeData") or [])
            while pending:
                node = pending.pop()
                if node.get("kind") == "file":
                    files.add(node["path"])
                else:
                    pending.extend(node.get("children") or ())
            unique = {}
            for key, options in candidates.items():
                if len(options) > 1 and (tree.get("truncated") or tree.get("readFailed")):
                    continue
                found = [path for path in options if path in files]
                if len(found) == 1:
                    unique.setdefault(found[0], key)
            return {key: path for path, key in unique.items()}
    except (TimeoutError, OSError, ValueError, TypeError, RuntimeError, AttributeError, KeyError):
        return {}


def path_index(request, paths):
    return {lab.digest(request + "\n" + path)[:20]: path for path in paths}


def checkpoint(entries):
    """Keep local paths, never absolute host paths, action IDs or file grants."""
    saved = {}
    if not isinstance(entries, dict):
        return saved
    for request, items in list(entries.items())[-32:]:
        if not isinstance(request, str) or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,160}", request):
            continue
        if not isinstance(items, dict):
            continue
        paths = []
        for raw in items.values():
            if (isinstance(raw, str) and not Path(raw).is_absolute()
                    and relative(raw, "/") == raw and not command_reference(raw)):
                paths.append(raw)
        if paths:
            saved[request] = paths[:6]
    return saved



def record_delivery(pending, call, name, outcome, candidates):
    """Keep proof of an explicit text delivery separate from preview hints."""
    if name not in ("write_file", "send_file_to_user") or not candidates:
        return
    query = pending.get("user_query") or ""
    if not re.search(r"\bartifacts?\b|\bdeliver(?:able)?s?\b|交付|作为成果|登记成果|作为产物|声明产物", query, re.I):
        return
    result = outcome.result
    plain_send = name == "send_file_to_user" and isinstance(result, str)
    if not plain_send and getattr(result, "success", None) is not True:
        return
    if name == "write_file":
        args = call.arguments
        if isinstance(args, str):
            args = json.loads(args)  # Already parsed successfully by paths().
        if call.tool_name == "tool_call":
            args = args["args"]
        body = args.get("content")
        if isinstance(body, str) and 0 < len(body) <= 50000 and supported(candidates[0]):
            writes = pending.setdefault("writes", {})
            if len(writes) < 12 or candidates[0] in writes:
                writes[candidates[0]] = lab.digest(body)
        return
    # beta1 may package a denial, duplicate or partial send as a successful tool
    # result. Only accept a receipt for every file in this batch.
    payload = result if plain_send else getattr(result, "data", None)
    if isinstance(payload, dict):
        payload = payload.get("content")
    receipt = payload if isinstance(payload, str) else outcome.text or ""
    count = len(candidates)
    first = receipt.strip().partition("\n")[0] if isinstance(receipt, str) else ""
    if first not in (f"成功发送 {count} 个文件", f"Sent {count} file(s)"):
        return
    if pending.get("writes") and all(supported(p) and Path(p).is_absolute() for p in candidates):
        sent = pending.setdefault("sent", {})
        for path in candidates:
            if len(sent) < 3:
                sent[path] = pending["writes"].copy()


async def delivery_document(ops, absolute):
    """Resolve beta1's unbound completion callback via authenticated session metadata."""
    from . import continuity, setup_sd

    sid = ops.session_context.session_id
    root = await ops.session.root()
    if not root:
        async with asyncio.timeout(3), setup_sd.local_gateway() as rpc:
            meta = await rpc("session.get_metadata", dict(session_id=sid))
        continuity.domain(meta, ops.session_context)
        root = meta.get("project_dir")
    if not root:
        return await document(ops, absolute)
    path = relative(absolute, root)
    if not path or Path(root).parent == Path(root) or ops.session_context.session_id != sid:
        raise ValueError("Invalid workspace binding")
    reply = await ops.session.read_file(path=path)
    raw = await programs.workspace_bytes(ops, path, 200000, reply=reply)
    if ops.session_context.session_id != sid:
        raise ValueError("Session switched")
    return dict(path=path, content=raw.decode("utf-8"), mimeType=reply["file"].get("mimeType"))


async def save_deliveries(ops, state, request, pending):
    """Snapshot only the exact bytes written and sent in this completed turn."""
    from . import report_files

    changed = False
    for absolute, writes in pending.get("sent", {}).items():
        try:
            doc = await delivery_document(ops, absolute)
            path = doc["path"]
            if writes.get(absolute, writes.get(path)) != lab.digest(doc["content"]):
                continue
            turn = "delivery-" + lab.digest(request + "\0" + path)
            changed |= report_files.save_text(
                state, path, doc["content"], doc["mimeType"], turn, pending.get("trace")
            )
        except (AttributeError, OSError, ValueError, RuntimeError, TypeError, KeyError,
                programs.ExperimentError) as exc:
            logging.getLogger(__name__).warning("SD delivery snapshot unavailable (%s)", type(exc).__name__)
            continue
    if pending.get("writes") and not changed:
        logging.getLogger(__name__).info(
            "SD delivery snapshot unchanged, writes=%d receipts=%d",
            len(pending["writes"]), len(pending.get("sent", {})),
        )
    return changed


async def remember(ops, s, req, candidates):
    # The host may not have a bound cwd at turn completion. Retain the
    # candidates for a later UI check only if that binding isn't available.
    raw_paths = []
    for raw in candidates:
        raw = reference_name(raw)
        if not supported(raw) or len(raw) > 512 or any(ord(x) < 32 for x in raw):
            continue
        p = Path(raw)
        if ".." in p.parts or not p.name or p.name.startswith("."):
            continue
        if not p.is_absolute() and not relative(raw, "/"):
            continue
        raw_paths.append(str(p))
    if not raw_paths:
        return []
    hints = path_index(req, raw_paths[:12])
    matched = await listed_entries(ops, hints)
    paths = list(matched.values())
    if not paths:
        # Absolute delivery receipts can arrive before a cwd is bound. Keep
        # them only in host state for rechecking, never in the upgrade copy.
        paths = [name for name in hints.values() if Path(name).is_absolute()]
    if not paths:
        return []
    entries = path_index(req, paths[:6])
    s["outputs"] = dict(list({**s.get("outputs", {}), req: entries}.items())[-32:])
    return list(entries.values())


def _structure(base, cwd, raw):
    """Use only the host root and approved relative paths. Never follow links inside it."""
    root = Path(base).resolve(strict=True)
    if root.parent == root or not root.is_dir():
        return None, "当前会话没有可用工作目录。"
    original = Path(raw)
    if ".." in original.parts or not original.name:
        return None, "文件路径超出当前会话。"
    name = relative(raw, base)
    if original.is_absolute() and not name:
        # macOS can expose /var and /private/var for the same workspace.
        name = relative(raw, str(root))
        if not name:
            for parent in original.parents:
                if parent == parent.parent:
                    break
                if parent.resolve(strict=False) == root:
                    name = relative(raw, str(parent))
                    break
    if not name:
        return None, "文件不在当前会话的工作区内。请将其保存到项目中或选择本地文件。"
    options = []
    if not original.is_absolute() and cwd and Path(cwd).is_absolute():
        for prefix in (Path(base), root):
            try:
                sub = Path(cwd).relative_to(prefix)
            except ValueError:
                continue
            nested = relative((sub / name).as_posix(), str(root))
            if nested and nested != name:
                options.append(nested)
            break
    options.append(name)
    if not original.is_absolute() and len(original.parts) == 1:
        options.extend(["outputs/" + name, "output/" + name])
    matches = []
    for item in dict.fromkeys(options):
        try:
            file = structures.selected(root, item)
        except FileNotFoundError:
            continue
        except UnicodeError:
            return None, "文件不是 UTF-8 结构文本，请先解压或转换编码。"
        if not file:
            return (
                None,
                "无法读取该结构。请选择 4 MB 以内的普通文本文件，不支持链接或二进制文件。",
            )
        if not file["content"].strip():
            return None, "结构文件为空，请检查生成或下载是否完成。"
        if item == name and not matches:
            return file, None
        matches.append(file)
    if len(matches) == 1:
        return matches[0], None
    if matches:
        return None, "工作区有同名文件，请在会话发送「预览文件：目录/文件名」。"
    return None, "当前工作区找不到该文件。请核对生成位置，或选择已下载的本地文件。"


async def preview_roots(ops):
    """Wait briefly for the current host binding, never infer it from the file."""
    sid = getattr(getattr(ops, "session_context", None), "session_id", None)
    for delay in (0, 0.12, 0.28):
        if delay:
            await asyncio.sleep(delay)
        root = await ops.session.root()
        task = None if root or not sid else await structures.task_root(ops)
        if getattr(getattr(ops, "session_context", None), "session_id", None) != sid:
            raise programs.ExperimentError("会话已切换，请在原会话中重新打开文件。")
        if root or task or not sid:
            break
    return root, task


async def large_document(ops, path, sid, expected_root):
    """Only for the reader, after a too_large response for the same listed file."""
    if not sid or (await listed_entries(ops, {"selected": path})).get("selected") != path:
        return None
    root, task = await preview_roots(ops)
    if root != expected_root or not (root or task) or (task and not path.startswith(("work/", "outputs/"))):
        return None
    if ops.session_context.session_id != sid:
        return None
    try:
        item = await asyncio.to_thread(structures.selected_text, root or task, path, DOCS)
    except (OSError, ValueError):
        return None
    if ops.session_context.session_id != sid or (root, task) != await preview_roots(ops):
        return None
    return item if ops.session_context.session_id == sid else None


# A binary reader payload (data URL) costs ~4/3 of its bytes; keep the same
# cap the reader's local open allows.
MAX_BINARY_BYTES = 4_000_000


async def _binary_document(ops, candidate, reply, limit=MAX_BINARY_BYTES):
    """Read a picture/PDF/workbook as bytes via the verified snapshot channel.

    The text channel (workspace_bytes) rejects non-UTF-8 by design; a binary
    document goes through the same signed downloadUrl the host serves, keeping
    the token/session/size/digest checks, and ships as a data URL.
    """
    from base64 import b64encode

    file = reply.get("file") or {}
    size = file.get("size")
    if isinstance(size, int) and size > limit:
        raise programs.ExperimentError(
            f"文件太大放不下（上限 {limit // (1024 * 1024)} MB），请下载后查看。"
        )
    if not file.get("downloadUrl"):
        # The plugin can only read bytes the host signed; no URL, no read.
        raise programs.ExperimentError("宿主未提供该二进制文件的读取通道。")
    data = await asyncio.to_thread(
        programs._snapshot_bytes, file, ops.session_context.session_id, candidate, limit
    )
    mime = file.get("mimeType") or ""
    if not mime:
        from . import file_page

        mime = file_page.guess_media_type(candidate)
    return data, "data:" + mime + ";base64," + b64encode(data).decode("ascii")


async def document(ops, name, *, viewer=False):
    """Resolve session-relative documents. Only explicit previews can load large local files."""
    sid = getattr(getattr(ops, "session_context", None), "session_id", None)
    absolute = Path(name).is_absolute()
    if absolute:
        root, task = await preview_roots(ops)
    else:
        root, task = await ops.session.root(), None
    if absolute and not (root or task):
        raise programs.ExperimentError("文件不在当前会话的工作区内。")
    short = relative(name, str(root or task or "/"), kinds=previewable if viewer else supported)
    if not short or (task and not short.startswith(("work/", "outputs/"))):
        raise programs.ExperimentError("请使用当前工作区内的文件路径。")
    choices = [short]
    if not root and not absolute and "/" not in short:
        # Projectless task files are often referenced by basename only.
        choices.extend(["work/" + short, "outputs/" + short])
    selected = None
    for candidate in choices:
        reply = await ops.session.read_file(path=candidate)
        if reply.get("status") == "missing":
            continue
        binary_kind = (
            viewer
            and preview_kind.is_binary_document(preview_kind.document_kind(candidate, (reply.get("file") or {}).get("mimeType") or ""))
        )
        if binary_kind:
            data, data_url = await _binary_document(ops, candidate, reply)
            if not data:
                raise programs.ExperimentError("文件为空，请检查是否已经写入完成。")
            if selected and selected[1] != data:
                raise programs.ExperimentError(
                    "有多份不同的同名文件，请指定 work/ 或 outputs/ 下的路径。"
                )
            if not selected:
                selected = (candidate, data, data_url)
            continue
        if viewer and reply.get("status") == "too_large":
            item = await large_document(ops, candidate, sid, root)
            if not item:
                raise programs.ExperimentError(
                    "文件超过宿主文本预览的 1 MiB 限制。请确认文件在本会话目录中且不超过 4 MB，或选择本地文件。"
                )
            data = item["content"].encode("utf-8")
            mime = item["mimeType"]
        else:
            data = await programs.workspace_bytes(ops, candidate, 4_000_000, reply=reply)
            mime = reply["file"].get("mimeType") or ""
        if not data:
            raise programs.ExperimentError("文件为空，请检查是否已经写入完成。")
        if selected and selected[1] != data:
            raise programs.ExperimentError(
                "有多份不同的同名文件，请指定 work/ 或 outputs/ 下的路径。"
            )
        if not selected:
            selected = (candidate, data, mime)
    if not selected:
        raise programs.ExperimentError("当前工作区找不到该文件，请核对文件路径。")
    path, data, tail = selected
    if isinstance(tail, str) and tail.startswith("data:"):
        return dict(name=Path(path).name, path=path, dataUrl=tail)
    return dict(
        name=Path(path).name, path=path, content=data.decode("utf-8"), mimeType=tail
    )


async def listed_structure(ops, task, name):
    """Preview only the host-visible path when an idle task has no cwd."""
    sid = ops.session_context.session_id
    path = (await listed_entries(ops, {"preview": name})).get("preview")
    if not path or not path.startswith(("outputs/", "work/")):
        return None, "当前任务中没有唯一匹配的文件，请核对 work/ 或 outputs/ 下的完整路径。"
    reply = await ops.session.read_file(path=path)
    if reply.get("status") not in {"unsupported", "ready", "too_large"}:
        return None, "宿主未允许预览此文件，请核对文件路径和访问权限。"

    async def bound():
        return (ops.session_context.session_id == sid
                and await structures.task_root(ops) == task
                and ops.session_context.session_id == sid)

    if await bound():
        result = await asyncio.to_thread(_structure, task, None, path)
        if await bound():
            return result
    return None, "会话或工作区已切换，请在原会话中重新打开文件。"


async def resolve(ops, name):
    try:
        name = reference_name(name)
        if PurePosixPath(name).suffix.lower() in DOCS:
            return await document(ops, name, viewer=True), None
        if structures.supported(name):
            root, task = await preview_roots(ops)
            base = root or task or await workspace(ops)
            if not base:
                return None, "未绑定工作区。请回到生成文件的会话或打开本地文件。"
            try:
                cwd = await ops.session.cwd()
            except (RuntimeError, ValueError, AttributeError):
                cwd = None
            if task:
                if cwd is None:
                    return await listed_structure(ops, task, name)
                short = relative(name, str(task))
                if short and short.startswith(("outputs/", "work/")):
                    return await asyncio.to_thread(_structure, task, None, short)
                if short and "/" not in short:
                    # Do not silently choose another file if both directories contain this name.
                    options = []
                    for sub in ("outputs", "work"):
                        item, reason = await asyncio.to_thread(
                            _structure, task, None, sub + "/" + short
                        )
                        if item:
                            options.append(item)
                    if len(options) > 1:
                        return (
                            None,
                            "工作目录和产物目录有同名文件，请指定 outputs/ 或 work/ 下的路径。",
                        )
                    if options:
                        return options[0], None
                return None, "请使用当前会话 work/ 或 outputs/ 中的结构文件。"
            return await asyncio.to_thread(_structure, base, cwd, name)
    except programs.ExperimentError as exc:
        return None, str(exc)
    except PermissionError:
        return None, "宿主没有读取该文件的权限，请检查项目授权。"
    except (OSError, ValueError, TypeError, RuntimeError, AttributeError, KeyError):
        pass
    return None, "工作区无法读取该文件，请核对文件路径和访问权限。"


async def read(ops, name):
    return (await resolve(ops, name))[0]
