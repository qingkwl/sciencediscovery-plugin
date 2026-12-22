"""Workspace media: what a document's images point at (Python port).

SD upstream ``apps/desktop/src/app/workspace-media.ts``. A report's Markdown
names workspace files like ``figures/pillars.svg``; the sandboxed reader page
cannot fetch them (CSP ``connect-src 'none'``), so the backend resolves each
destination, reads the bytes, and inlines a data URL before the payload ships.
"""

import re
import urllib.parse

from . import preview_kind

# The largest workspace image the prose will read. A data URL carries a third
# more than its bytes and lives in the payload; an answer naming a larger file
# says it cannot be shown instead of pulling the file into memory.
MAX_WORKSPACE_IMAGE_BYTES = 24 * 1024 * 1024


def normalize_workspace_path(value):
    """A workspace path with ``.``/``/`` noise removed; ``..`` is rejected."""
    segments = []
    for segment in str(value).replace("\\", "/").split("/"):
        if segment == "" or segment == ".":
            continue
        if segment == "..":
            return None
        segments.append(segment)
    return "/".join(segments) if segments else None


def resolve_relative_to(document_path, source):
    """The workspace path a destination names, read from the directory holding
    the document.

    Markdown resolves a relative image against the document that writes it: a
    report in ``reports/`` that names ``fig.png`` means ``reports/fig.png``.
    """
    segments = str(document_path).replace("\\", "/").split("/")[:-1]
    for segment in str(source).replace("\\", "/").split("/"):
        if segment == "" or segment == ".":
            continue
        if segment == "..":
            if not segments:
                return None
            segments.pop()
            continue
        segments.append(segment)
    return normalize_workspace_path("/".join(segments))


def _decode_workspace_path(value):
    """Undo percent-encoding once; a stray ``%`` stays part of the name."""
    try:
        return urllib.parse.unquote(value, errors="strict")
    except UnicodeDecodeError:
        return value


def resolve_workspace_image_source(source, document_path=None):
    """Classify an image destination before anything is read.

    Returns one of ``{"kind": "direct", "src": ...}``,
    ``{"kind": "workspace", "path": ..., "candidates": [...]}``,
    ``{"kind": "unsupported"}``.
    """
    value = str(source).strip()
    if re.match(r"^https?://", value, re.I):
        return {"kind": "direct", "src": value}
    if re.match(r"^[a-z][a-z\d+.-]*:", value, re.I):
        return {"kind": "unsupported"}
    raw = value.split("?", 1)[0].split("#", 1)[0].strip()
    if raw.startswith("/") or raw.startswith("~"):
        return {"kind": "unsupported"}
    decoded = _decode_workspace_path(raw)
    relative = (
        None
        if document_path is None or document_path == ""
        else resolve_relative_to(document_path, decoded)
    )
    root = normalize_workspace_path(decoded)
    candidates = []
    for path in (relative, root):
        if path is not None and path not in candidates:
            candidates.append(path)
    if not candidates:
        return {"kind": "unsupported"}
    path = candidates[0]
    if preview_kind.document_kind(path) != "image":
        return {"kind": "unsupported"}
    return {"kind": "workspace", "path": path, "candidates": candidates}


def resolve_workspace_file_link(href, exists):
    """The workspace file a link names, when it names one that exists."""
    value = str(href).strip()
    if value == "" or value.startswith("#"):
        return None
    if re.match(r"^[a-z][a-z\d+.-]*:", value, re.I):
        return None
    raw = value.split("?", 1)[0].split("#", 1)[0].strip()
    if raw.startswith("/"):
        return None
    path = normalize_workspace_path(_decode_workspace_path(raw))
    if path is None or not exists(path):
        return None
    return path


# ── media cache (root, path, mtime, size) keyed ────────────────────────────
#
# The Python side runs per request; keep a small process-local cache so a
# re-render of the same payload does not re-read files whose stat did not
# change. Failures are never cached; concurrent reads for the same key are
# merged into one.

_CACHE = {}
_LOCK_KEY = object()


def cache_key(root, path, mtime_ns, size):
    return f"{root}\0{path}\0{mtime_ns}\0{size}"


def cached_data_url(key):
    return _CACHE.get(key)


def store_data_url(key, url):
    if url:
        _CACHE[key] = url
    # Failures are not cached: a later render retries the read.
