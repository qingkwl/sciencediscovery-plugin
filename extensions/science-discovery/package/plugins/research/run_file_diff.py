"""The created-file side of a run's file comparison, compatible with SD
Desktop ``services/api/src/run-file-diff.ts`` (fdffe03c4).

A file the run created has no earlier side and every line is an addition
(upstream runFileDiff: "created has no earlier side"). The earlier side of a
file the run only modified is not something the plugin can read — only the
host's provenance recorder holds it — so this module reports created files
only; modified files are left to the host interface (R30).

Binary and oversized answers carry a kind instead of a diff, as upstream:
a change whose bytes cannot be shown is reported, never faked.
"""

from . import version_diff

# Upstream MAX_COUNTED_BYTES (run-file-diff.ts): a change larger than this is
# reported by counts and kind, not by lines.
MAX_COUNTED_BYTES = 262144


def created_report(path, content):
    """The comparison of a file the run created: every line is an addition.

    A binary (NUL byte) or oversized answer carries its kind instead, with
    zero counts, exactly as the four upstream degradation answers do.
    """
    if "\x00" in content[:4096]:
        return dict(path=path, kind="binary", added=0, deleted=0, created=True)
    if len(content.encode("utf-8")) > MAX_COUNTED_BYTES:
        return dict(path=path, kind="oversized", added=0, deleted=0, created=True)
    rows = list(version_diff.changes("", content))
    added = sum(1 for r in rows if r[0] == "added")
    deleted = sum(1 for r in rows if r[0] == "removed")
    return dict(path=path, kind="created", added=added, deleted=deleted, created=True)


def rows(before, after):
    """The line operations, in the version_diff shape the reply renders."""
    return version_diff.changes(before, after)


def reason(kind, path):
    """The one-sentence answer for a change that cannot be shown, upstream
    run-failure style: binary, oversized, unreadable."""
    if kind == "binary":
        return "二进制文件改动无法按行对比：" + path
    if kind == "oversized":
        return "文件过大（超过 256 KB），改动无法按行对比：" + path
    return "读不到这份文件的改动前内容：" + path
