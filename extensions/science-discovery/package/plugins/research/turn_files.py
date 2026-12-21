"""The files a turn's shell executions wrote, for the row under the reply.

Ported from upstream SD desktop ``app/turn-files.ts`` (fdffe03c4): the same
path spelling, the same tooling directories left out, the same "created wins
over modified" merge, the same reading of a file's kind from its name.

What the plugin does not have, and so does not do here: the upstream list
also carries each file's size, its added / removed line counts and whether
it still exists. Those come from the server's provenance recorder, which
the plugin does not go through; the Runner answer only names the files.
"""

TOOLING_DIRECTORIES = frozenset({
    ".cache", ".git", ".hg", ".mypy_cache", ".pytest_cache", ".svn", ".venv",
    "__pycache__", "node_modules", "site-packages", "venv",
})

IMAGE_EXTENSIONS = frozenset({
    "avif", "bmp", "gif", "ico", "jpeg", "jpg", "png", "svg", "tif", "tiff", "webp",
})
SHEET_EXTENSIONS = frozenset({"xlsx"})


def normalize(value):
    """A workspace path as the row compares it: ``/`` between segments and no
    ``.`` segment, so ``./report.md`` and ``report.md`` are one file. A path
    that climbs out of the workspace names nothing the row can open."""
    if not isinstance(value, str):
        return None
    segments = []
    for segment in value.replace("\\", "/").split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            return None
        segments.append(segment)
    return "/".join(segments) if segments else None


def is_tooling(path):
    """Whether a path is inside a directory that only holds tooling state."""
    return any(segment in TOOLING_DIRECTORIES for segment in path.split("/"))


def file_kind(path):
    """What a file is, from its name: the reading the upstream panel gives a
    document, narrowed to what the row draws differently."""
    extension = path.rsplit(".", 1)[-1].lower() if "." in path.rsplit("/", 1)[-1] else ""
    if extension in IMAGE_EXTENSIONS:
        return "figure"
    if extension in ("csv", "tsv") or extension in SHEET_EXTENSIONS:
        return "dataset"
    if extension == "json":
        return "json"
    if extension in ("md", "markdown"):
        return "markdown"
    if extension in ("htm", "html"):
        return "html"
    if extension in ("py", "pyw"):
        return "script"
    return "other"


def _paths(execution, key):
    value = execution.get(key) if isinstance(execution, dict) else None
    return [p for p in value if isinstance(p, str)] if isinstance(value, list) else []


def turn_files(executions, declared):
    """The files a turn wrote, ready for the row: one record per path, in path
    order. ``declared`` holds the paths the turn's declared artifacts stand
    for; those are left out because the artifact cards already show them.

    A file the turn created and then edited counts as created (upstream
    records the created list first for each execution). The list is read
    from what each execution wrote, so a failed or cancelled execution's
    files are listed too, whether or not the model declared anything.
    """
    files = {}
    for execution in executions or ():
        for key, change in (("createdFiles", "created"), ("modifiedFiles", "modified")):
            for raw in _paths(execution, key):
                path = normalize(raw)
                if path is None or is_tooling(path) or path in declared:
                    continue
                if path not in files:
                    files[path] = dict(change=change, kind=file_kind(path), path=path)
                elif change == "created":
                    files[path]["change"] = "created"
    return [files[path] for path in sorted(files)]
