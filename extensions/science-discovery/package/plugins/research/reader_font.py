"""The type size the full-screen reader uses for prose (Python port).

SD upstream ``apps/desktop/src/app/reader-font.ts``. Three sizes rather than a
variable slider: a report is read at a desk, on a projector, or for a long
time, and each of those wants a different size without wanting to tune one.
The line height follows the size so the paragraph keeps its rhythm; 15px keeps
the 26px the document body has always had, so a reader who never touches the
control sees no change.

The plugin's reader page has no localStorage (esbuild defines it away), so the
stored preference lives in the recovery state field ``reader_font`` and ships
to the page through the payload.
"""

READER_FONT_SIZES = (15, 17, 20)

# What a document has always been set at.
READER_FONT_DEFAULT = 15

# The recovery field that carries the preference between renders.
READER_FONT_FIELD = "reader_font"


def normalize_reader_font_size(value):
    """A stored or handed-in value, or the default when it is not one of the three.

    State is written by this plugin and may survive older builds, so an
    unknown value is read rather than trusted.
    """
    try:
        number = int(value)
    except (TypeError, ValueError):
        return READER_FONT_DEFAULT
    return number if number in READER_FONT_SIZES else READER_FONT_DEFAULT


def stored_reader_font_size(state):
    """The preference as last written in the recovery state, or the default."""
    raw = (state or {}).get(READER_FONT_FIELD)
    return normalize_reader_font_size(raw)


def reader_line_height(size):
    """The line height that goes with a size: the document's own 26px at 15,
    and the same proportion above it, rounded to a whole pixel."""
    return round(size * (26 / 15))
