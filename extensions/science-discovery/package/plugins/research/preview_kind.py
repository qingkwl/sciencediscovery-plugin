"""Reader entry dispatch: which renderer a document gets.

Python port of SD upstream ``apps/desktop/src/app/preview-kind.ts``. The name
decides, because the name is what the reader sees on the tab and in the tree,
and because the server answers with ``application/octet-stream`` for every
extension its static table does not know — a ``.py`` or a ``.xlsx`` included.
The answer's media type is the fallback for a name with no extension, which is
where it is the only thing left to go on.
"""

IMAGE_EXTENSIONS = frozenset((
    "avif", "bmp", "gif", "ico", "jpeg", "jpg", "png", "svg", "tif", "tiff", "webp",
))
SHEET_EXTENSIONS = frozenset(("xlsx",))

# Extensions whose bytes are a container or a legacy office file this build
# has no renderer for: an Open XML or ODF package, an OLE document, a tarball.
# Decoding one as UTF-8 is what showed a ``.docx`` as ``PK\x03\x04\x14...``.
UNRENDERABLE_EXTENSIONS = frozenset((
    "7z", "bz2", "doc", "docm", "docx", "dot", "dotm", "dotx", "epub", "gz", "odp", "ods",
    "odt", "otp", "ots", "ott", "pot", "potx", "pps", "ppsx", "ppt", "pptm", "pptx", "rar",
    "tar", "tgz", "xls", "xlsb", "xlsm", "xlt", "xltm", "xltx", "xz", "zip", "zst",
))

# The same containers as the server names them, for a name with no extension
# to go on. A workbook's own type is absent on purpose: it is a sheet, matched
# before this set.
UNRENDERABLE_MEDIA_TYPES = frozenset((
    "application/epub+zip",
    "application/gzip",
    "application/msword",
    "application/vnd.ms-excel",
    "application/vnd.ms-powerpoint",
    "application/vnd.oasis.opendocument.presentation",
    "application/vnd.oasis.opendocument.spreadsheet",
    "application/vnd.oasis.opendocument.text",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/x-7z-compressed",
    "application/x-bzip2",
    "application/x-gzip",
    "application/x-rar-compressed",
    "application/x-tar",
    "application/x-xz",
    "application/x-zip-compressed",
    "application/zip",
))

# The media type an .xlsx is stored and served with, when the server knows the
# extension at all.
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

KINDS = frozenset((
    "csv", "html", "image", "json", "markdown", "pdf", "prose", "python",
    "sheet", "source", "unrenderable",
))


def _extension_of(name):
    bare = str(name).split("?", 1)[0].split("#", 1)[0]
    dot = bare.rfind(".")
    if dot <= 0 or dot == len(bare) - 1:
        return ""
    return bare[dot + 1:].lower()


def is_binary_document(kind):
    """A document drawn from its bytes: a picture, a PDF, a workbook."""
    return kind in ("image", "pdf", "sheet")


def document_kind(name, media_type=""):
    extension = _extension_of(name)
    if extension in IMAGE_EXTENSIONS:
        return "image"
    if extension in SHEET_EXTENSIONS:
        return "sheet"
    if extension == "pdf":
        return "pdf"
    if extension in ("csv", "tsv"):
        return "csv"
    if extension in ("py", "pyw"):
        return "python"
    if extension in ("md", "markdown"):
        return "markdown"
    if extension in ("htm", "html"):
        return "html"
    if extension == "json":
        return "json"
    # A .txt is a document that carries no markup — an answer, a note, a
    # report — rather than a source file; it is set as a page rather than as
    # a listing.
    if extension in ("txt", "text"):
        return "prose"
    # A package or a legacy office file: its bytes are a zip or an OLE
    # compound file, not text, and this build has no renderer to draw one with.
    if extension in UNRENDERABLE_EXTENSIONS:
        return "unrenderable"

    type_ = str(media_type).split(";", 1)[0].strip().lower()
    if type_.startswith("image/"):
        return "image"
    if type_ == "application/pdf":
        return "pdf"
    if type_ == XLSX_MEDIA_TYPE:
        return "sheet"
    if type_ in ("text/csv", "text/tab-separated-values"):
        return "csv"
    if type_ == "text/markdown":
        return "markdown"
    if type_ == "text/html":
        return "html"
    if type_ == "application/json":
        return "json"
    if type_ in UNRENDERABLE_MEDIA_TYPES:
        return "unrenderable"
    # Everything else that can be read as text is shown as source, where a
    # log, a script of a language this build does not colour, and a structure
    # file all land.
    return "source"


def delimited_separator(name):
    """The separator a delimited document uses when its name does not say."""
    return "\t" if _extension_of(name) == "tsv" else None
