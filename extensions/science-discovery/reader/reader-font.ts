// Reader font arithmetic (port of upstream reader-font.ts). The plugin reader
// has no localStorage (esbuild defines it away): the preference arrives in the
// payload and is posted back through the page's own control events.

export const READER_FONT_SIZES = [15, 17, 20] as const;

export type ReaderFontSize = (typeof READER_FONT_SIZES)[number];

export const READER_FONT_DEFAULT: ReaderFontSize = 15;

/** A handed-in value, or the default when it is not one of the three. */
export function normalizeReaderFontSize(value: unknown): ReaderFontSize {
  const number = Number(value);
  return (READER_FONT_SIZES as readonly number[]).includes(number)
    ? (number as ReaderFontSize)
    : READER_FONT_DEFAULT;
}

/** The line height that goes with a size: the document's own 26px at 15, and
 *  the same proportion above it, rounded to a whole pixel. */
export function readerLineHeight(size: ReaderFontSize): number {
  return Math.round(size * (26 / 15));
}

/** Whether this keydown is the shortcut that enters or leaves the reading
 *  mode (upstream use-dialog-escape.ts isReaderShortcut). */
export function isReaderShortcut(event: {
  altKey?: boolean;
  ctrlKey: boolean;
  key: string;
  metaKey: boolean;
  repeat?: boolean;
  shiftKey: boolean;
}): boolean {
  // A held key is one press: auto-repeat must not toggle the mode again.
  return event.repeat !== true
    && (event.ctrlKey || event.metaKey) && event.shiftKey && event.altKey !== true
    && event.key.toLowerCase() === "f";
}

/** Whether a key press is going into a field rather than to the window. */
export function isTypingTarget(target: EventTarget | null): boolean {
  if (target === null || typeof target !== "object") return false;
  const element = target as { isContentEditable?: unknown; tagName?: unknown };
  if (element.isContentEditable === true) return true;
  const tag = typeof element.tagName === "string" ? element.tagName.toUpperCase() : "";
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
}
