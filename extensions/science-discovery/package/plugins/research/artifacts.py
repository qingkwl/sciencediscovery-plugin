"""Model-proposed files stay in the session. Export is always initiated by the reader."""

import json, math, re
from pathlib import PurePosixPath
from . import lab, file_page

FENCE = re.compile(
    r"(?m)^[ \t]*(`{3,}|~{3,})[ \t]*([^\r\n]*)\r?\n(.*?)^[ \t]*\1[ \t]*\r?$", re.S
)
MAX_FILE = 96000
MAX_CODE = 12000


def safe_name(name, ext):
    stem = re.split(r"[/\\]", str(name))[-1].strip()
    if not re.fullmatch(
        r"[a-zA-Z0-9一-龥][a-zA-Z0-9一-龥_-]{0,62}\." + ext, stem, re.I
    ) or re.match(r"^(?:com\d|lpt\d|aux|con|prn|nul)\.", stem, re.I):
        return "structure.pdb" if ext == "pdb" else "calculation.py"
    return stem


def pdb(text, name="structure.pdb"):
    if not isinstance(text, str) or len(text) > MAX_FILE:
        return
    text = text.replace("\r\n", "\n").strip("\n") + "\n"
    if not re.fullmatch(r"[\x20-\x7e\n]+", text) or len(text) > MAX_FILE:
        return
    count = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        if not re.fullmatch(r"[A-Z0-9]{2,6}", line[:6].strip()) or len(line) > 180:
            return
        if line.startswith(("ATOM  ", "HETATM")):
            try:
                if (
                    len(line) < 54
                    or not line[12:16].strip()
                    or not all(
                        math.isfinite(float(line[i : i + 8])) for i in (30, 38, 46)
                    )
                ):
                    return
                int(line[6:11])
            except (ValueError, OverflowError):
                return
            count += 1
    if not count:
        return
    return dict(ext="pdb", name=safe_name(name, "pdb"), body=text, atoms=count)


def extract(answer, allow_python=True):
    if not isinstance(answer, str) or len(answer) > 300000:
        return []
    out = []
    for _, info, src in FENCE.findall(answer):
        lang = info.strip().lower()
        item = None
        if lang in ("pdb", "text", "plaintext", "txt", "") or lang.endswith(".pdb"):
            item = pdb(src, info.strip())
        elif (
            allow_python
            and lang in ("py", "python", "python3")
            and 0 < len(src.strip())
            and len(src.encode()) <= MAX_CODE
        ):
            item = dict(ext="py", name="calculation.py", body=src)
        if item and item["body"] not in [x["body"] for x in out]:
            out.append(item)
        if len(out) == 3:
            break
    if not out:
        item = pdb(answer)
        if item:
            out.append(item)
    return out


def proposed(call):
    if call.tool_name not in ("write_file", "tool_call"):
        return
    try:
        args = (
            json.loads(call.arguments)
            if isinstance(call.arguments, str)
            else call.arguments
        )
        if call.tool_name == "tool_call":
            if args["name"] != "write_file":
                return
            args = args["args"]
        name = args.get("file_path") or args.get("path")
        if isinstance(name, str) and name.lower().endswith(".pdb"):
            return pdb(args["content"], name)
    except (ValueError, KeyError, AttributeError, TypeError):
        return


def save(state, turn, request, items, model=None, trace=None):
    if not request or not items:
        return []
    stored = []
    for i, item in enumerate(items[:3]):
        key = turn + "-sd-file-" + str(i)
        if any(v["turn"] == key for v in state.get("versions", [])):
            continue
        body = item["body"]
        lab.save(
            state,
            key,
            body,
            model=model,
            source=item["name"],
            trace=trace,
            collect=False,
        )
        v = state["versions"][-1]
        v.update(
            text=body,
            cut=False,
            artifact=item["ext"],
            artifact_request=request,
            atoms=item.get("atoms"),
        )
        stored.append(v)
    return stored


def for_reply(s, req):
    return [
        v
        for v in s.get("versions", [])
        if req
        and v.get("artifact_request") == req
        and v.get("artifact") in ("pdb", "py")
    ]


# ---------------------------------------------------------------------------
# Workspace artifact registration (I1) — Python port of SD upstream
# packages/artifact-manager/src/manager.ts + schema scientific-artifact.ts.
# Ports are callables so tests and future adapters can stub them.

EXTENSION_KIND = {
    ".adoc": "report",
    ".csv": "dataset",
    ".cif": "structure",
    ".docx": "report",
    ".feather": "dataset",
    ".htm": "html",
    ".html": "html",
    ".ipynb": "notebook",
    ".jpeg": "figure",
    ".jpg": "figure",
    ".json": "json",
    ".markdown": "markdown",
    ".mdx": "markdown",
    ".md": "markdown",
    ".mmcif": "structure",
    ".mol2": "structure",
    ".parquet": "dataset",
    ".pdf": "report",
    ".pdb": "structure",
    ".png": "figure",
    ".org": "report",
    ".qmd": "markdown",
    ".rst": "report",
    ".sdf": "structure",
    ".svg": "figure",
    ".tex": "latex",
    ".tsv": "dataset",
    ".txt": "report",
    ".webp": "figure",
    ".xlsx": "dataset",
    ".xyz": "structure",
}

SCIENTIFIC_ARTIFACT_KINDS = (
    "dataset", "figure", "html", "json", "latex", "markdown", "notebook", "other", "report", "structure",
)


def _extension(path):
    tail = str(path).replace("\\", "/").split("/")[-1]
    dot = tail.rfind(".")
    if dot <= 0:  # dot == -1 (none) or dot == 0 (e.g. ".gitignore")
        return ""
    return tail[dot:].lower()


def classify_scientific_artifact(path):
    """Resolve the artifact kind for a workspace path by extension; None if unknown.

    The ``.structure.json`` atom bag is reported as ``structure``; every other
    ``.json`` file is ``json`` — a plain JSON document, not necessarily tabular.
    """
    extension = _extension(path)
    if not extension:
        return None
    if extension == ".json" and str(path).endswith(".structure.json"):
        return "structure"
    return EXTENSION_KIND.get(extension)


# The manager's media table is a superset view over the shared file_page
# table plus report/figure specific entries not covered there.
_MANAGER_MEDIA_EXTRA = {
    ".feather": "application/vnd.apache.arrow.file",
    ".htm": "text/html",
    ".html": "text/html",
    ".ipynb": "application/x-ipynb+json",
    ".mmcif": "chemical/x-mmcif",
    ".mol2": "chemical/x-mol2",
    ".svg": "image/svg+xml",
    ".tex": "application/x-tex",
    ".xyz": "chemical/x-xyz",
    ".sdf": "chemical/x-mdl-sdfile",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".mdx": "text/markdown",
    ".qmd": "text/markdown",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".parquet": "application/vnd.apache.parquet",
    ".pdb": "chemical/x-pdb",
    ".cif": "chemical/x-cif",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".json": "application/json",
    ".adoc": "text/plain",
    ".org": "text/plain",
    ".rst": "text/plain",
}


def artifact_media_type(path):
    """Conservative media type for an artifact path, binary fallback for unknown."""
    return _MANAGER_MEDIA_EXTRA.get(_extension(path), "application/octet-stream")


class ArtifactManager:
    """Domain entry point shared by declaration, download, upload and executor adapters.

    ``content`` and ``catalog`` are ports: callables or objects with
    ``put_workspace_file(root, path) -> ref`` and ``create_version(input)``.
    Keeping them as plain callables matches the plugin's testing style.
    """

    def __init__(self, content, catalog):
        self._put = content if callable(content) else content.put_workspace_file
        self._create = catalog if callable(catalog) else catalog.create_version

    def register_workspace_artifact(self, **input):
        path = input["path"]
        content = self._put(input.get("workspaceRoot", ""), path)
        candidate = {
            "content": content,
            "artifactId": input.get("artifactId"),
            "baseVersionId": input.get("baseVersionId"),
            "publicationId": input.get("publicationId"),
            "description": input.get("description"),
            "executionRunIds": input.get("executionRunIds"),
            "inputArtifactVersionIds": input.get("inputArtifactVersionIds"),
            "kind": input.get("kind") or classify_scientific_artifact(path) or "other",
            "logicalName": input.get("logicalName") or path,
            "mediaType": artifact_media_type(path),
            "origin": input.get("origin") or "user_upload",
            "originMeta": input.get("originMeta"),
            "references": input.get("references"),
            "sessionId": input.get("sessionId"),
            "sourcePath": input.get("sourcePath") or path,
            "title": input.get("title"),
            "turnId": input.get("turnId"),
        }
        if input.get("forceNewVersion"):
            candidate["forceNewVersion"] = True
        if input.get("forceNewArtifact"):
            candidate["forceNewArtifact"] = True
        before = input.get("beforeCreateVersion")
        if before:
            before(candidate)
        return self._create(candidate)
