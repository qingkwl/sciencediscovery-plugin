"""Text classification and line pagination for workspace reads.

Python port of SD upstream ``packages/workspace/src/file-page.ts``. Two rules
keep a read bounded before it becomes model input. First, binary content is
never inlined — not as a body and not as base64 — so the model gets type and
size metadata and picks a non-text path instead. Second, text is served one
page at a time, streamed so a multi-gigabyte log costs one page of memory
rather than a full buffer.

Classification is content-based on purpose: scientific text formats such as
PDB, CIF, FASTA, and MOL carry media types that are not ``text/*``, and they
must stay readable.
"""

import io
import os
from pathlib import PurePosixPath

# Matches upstream DEFAULT_TOOL_OUTPUT_MAX_LINES (2000) — see
# agent-core filesystem.py ReadFileTool constants.
DEFAULT_TOOL_OUTPUT_MAX_LINES = 2_000

# Matches upstream DEFAULT_READ_PAGE_MAX_BYTES (40 KiB).
DEFAULT_READ_PAGE_MAX_BYTES = 40 * 1_024

# Bytes inspected when deciding whether content is text.
SNIFF_BYTES = 8_192

MEDIA_TYPES = {
    ".adoc": "text/plain",
    ".bin": "application/octet-stream",
    ".bz2": "application/x-bzip2",
    ".cif": "chemical/x-cif",
    ".csv": "text/csv",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".fasta": "chemical/x-fasta",
    ".gif": "image/gif",
    ".gz": "application/gzip",
    ".h5": "application/x-hdf5",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".json": "application/json",
    ".log": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".mdx": "text/markdown",
    ".mol": "chemical/x-mdl-molfile",
    ".mrc": "application/octet-stream",
    ".nc": "application/x-netcdf",
    ".npy": "application/x-numpy",
    ".npz": "application/x-numpy",
    ".parquet": "application/vnd.apache.parquet",
    ".pdb": "chemical/x-pdb",
    ".pdf": "application/pdf",
    ".pkl": "application/octet-stream",
    ".png": "image/png",
    ".org": "text/plain",
    ".pt": "application/octet-stream",
    ".qmd": "text/markdown",
    ".py": "text/x-python",
    ".r": "text/x-r",
    ".sdf": "chemical/x-mdl-sdfile",
    ".rst": "text/plain",
    ".tar": "application/x-tar",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".tsv": "text/tab-separated-values",
    ".txt": "text/plain",
    ".webp": "image/webp",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xml": "application/xml",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".zip": "application/zip",
}
assert len(MEDIA_TYPES) == 46, "keep in lockstep with upstream file-page.ts"


def guess_media_type(path: str) -> str:
    return MEDIA_TYPES.get(PurePosixPath(path).suffix.lower(), "application/octet-stream")


def is_binary_content(sample: bytes, partial_sample: bool = False) -> bool:
    """Decide from the bytes whether content can enter model input as text.

    A NUL byte or invalid UTF-8 means binary; a trailing partial code point at
    the end of the sniff window does not.
    """
    if not sample:
        return False
    if b"\0" in sample:
        return True
    backoff = 3 if partial_sample else 0
    for trim in range(0, backoff + 1):
        try:
            sample[: len(sample) - trim].decode("utf-8", errors="strict")
            return False
        except UnicodeDecodeError:
            # Retry without the trailing bytes that may hold a split code point.
            continue
    return True


def detect_binary_file(path: str) -> bool:
    """Sniff the first SNIFF_BYTES of a local file for binary content."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        raw = os.read(fd, SNIFF_BYTES)
    finally:
        os.close(fd)
    return is_binary_content(raw, partial_sample=len(raw) == SNIFF_BYTES)


def read_text_file_page(path: str, *, limit: int = None, max_bytes: int = None, offset: int = None) -> dict:
    """Read one page of lines, preserving each line's own terminator.

    Byte-identical to a whole-file read when the page covers the file. Reading
    stops as soon as the page is full, so paging never depends on total file
    size.
    """
    start_line = max(1, int(offset or 1))
    max_lines = max(1, int(limit if limit is not None else DEFAULT_TOOL_OUTPUT_MAX_LINES))
    max_bytes = max(1, int(max_bytes if max_bytes is not None else DEFAULT_READ_PAGE_MAX_BYTES))

    kept = []
    bytes_ = 0
    line_number = 0
    has_more = False
    partial_line = False
    reached_end = True

    def accept(line: str) -> bool:
        """Returns False when the page is full and reading must stop."""
        nonlocal bytes_, partial_line
        if len(kept) >= max_lines:
            return False
        size = len(line.encode("utf-8"))
        if bytes_ + size > max_bytes:
            if kept:
                return False
            # A single line wider than the page budget still yields a usable head.
            head = _slice_to_bytes(line, max_bytes)
            kept.append(head)
            bytes_ = len(head.encode("utf-8"))
            partial_line = True
            return False
        kept.append(line)
        bytes_ += size
        return True

    # Line-streamed read: never load more than the page plus one chunk.
    with open(path, "r", encoding="utf-8", newline="") as stream:
        pending = ""
        reading = True
        while reading:
            chunk = stream.readline()
            if chunk == "":
                break
            line_number += 1
            if line_number >= start_line and not accept(chunk):
                has_more = True
                reached_end = False
                reading = False
                break
        # Note: upstream watches a trailing partial line after EOF; with
        # readline() the last line without terminator is returned whole, so
        # nothing extra is needed here.
        if reading is False:
            # Page filled early; discard the rest without reading it.
            pass

    end_line = start_line + len(kept) - 1
    result = {
        "bytes": bytes_,
        "endLine": end_line,
        "hasMore": has_more,
        "partialLine": partial_line,
        "startLine": start_line,
        "text": "".join(kept),
    }
    if has_more:
        result["nextOffset"] = end_line + 1
    if reached_end:
        result["totalLines"] = line_number
    return result


def _slice_to_bytes(text: str, max_bytes: int) -> str:
    picked = []
    bytes_ = 0
    for character in text:
        size = len(character.encode("utf-8"))
        if bytes_ + size > max_bytes:
            break
        picked.append(character)
        bytes_ += size
    return "".join(picked)
