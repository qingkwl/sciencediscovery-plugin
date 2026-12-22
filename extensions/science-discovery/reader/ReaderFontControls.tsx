import { useSyncExternalStore } from "react";
import {
  READER_FONT_DEFAULT,
  READER_FONT_SIZES,
  normalizeReaderFontSize,
  readerLineHeight,
  type ReaderFontSize,
} from "./reader-font";

// The sandboxed page has no storage and no transport back to the plugin
// process: the preference lives in this page only, reset when the reader is
// reopened with a fresh payload. The host re-ships it through the payload's
// readerFont field, whose value the plugin persists in its recovery state.
let current: ReaderFontSize = READER_FONT_DEFAULT;
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function setReaderFontSize(next: ReaderFontSize): void {
  current = next;
  for (const listener of listeners) listener();
}

/** The size the page's prose is drawn at right now. */
export function useReaderFontSize(): ReaderFontSize {
  return useSyncExternalStore(
    (listener) => subscribe(listener),
    () => current,
    () => current,
  );
}

export function setInitialReaderFontSize(value: unknown): void {
  current = normalizeReaderFontSize(value);
}

/** A− / reset / A+ over the three sizes, shown only for text documents. */
export function ReaderFontControls(): JSX.Element {
  const size = useReaderFontSize();
  const at = READER_FONT_SIZES.indexOf(size);
  return (
    <div className="reader-font-controls" role="group" aria-label="阅读字号">
      <button
        aria-label="缩小字号"
        aria-pressed={false}
        disabled={at <= 0}
        onClick={() => setReaderFontSize(READER_FONT_SIZES[Math.max(0, at - 1)])}
        type="button"
      >
        A−
      </button>
      <button
        aria-pressed={at === 0}
        disabled={at === 0}
        onClick={() => setReaderFontSize(READER_FONT_SIZES[0])}
        title="15px"
        type="button"
      >
        15
      </button>
      <button
        aria-pressed={at === 1}
        disabled={at === 1}
        onClick={() => setReaderFontSize(READER_FONT_SIZES[1])}
        title="17px"
        type="button"
      >
        17
      </button>
      <button
        aria-pressed={at === 2}
        disabled={at === 2}
        onClick={() => setReaderFontSize(READER_FONT_SIZES[2])}
        title="20px"
        type="button"
      >
        20
      </button>
      <button
        aria-label="放大字号"
        aria-pressed={false}
        disabled={at >= READER_FONT_SIZES.length - 1}
        onClick={() => setReaderFontSize(READER_FONT_SIZES[Math.min(READER_FONT_SIZES.length - 1, at + 1)])}
        type="button"
      >
        A+
      </button>
    </div>
  );
}

/** The prose style that goes with the current size. */
export function readerFontStyle(size: ReaderFontSize): React.CSSProperties {
  return { fontSize: size, lineHeight: `${readerLineHeight(size)}px` };
}
