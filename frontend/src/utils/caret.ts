import type React from "react";

/** Maps a click inside a rendered line (plain text, or text with flagged
 * inline spans -- both are just `fullText` sliced into sibling text
 * nodes, so this still has to work across element boundaries) to an
 * absolute character offset into `fullText`, so clicking to start
 * editing a line can drop the cursor at the point clicked -- especially
 * useful at the end of a long line, which used to always enter edit mode
 * with the cursor wherever the browser's default focus behavior put it.
 * Uses the precise DOM caret APIs where available; falls back to a
 * monospace char-width estimate from the element's own rendered width
 * (also what runs under jsdom in tests, which has neither API).
 */
export function clickedCharIndex(e: React.MouseEvent<HTMLElement>, fullText: string): number {
  const container = e.currentTarget;
  const doc = container.ownerDocument as Document & {
    caretRangeFromPoint?: (x: number, y: number) => Range | null;
    caretPositionFromPoint?: (x: number, y: number) => { offsetNode: Node; offset: number } | null;
  };
  let node: Node | null = null;
  let offset = 0;
  if (doc.caretRangeFromPoint) {
    const range = doc.caretRangeFromPoint(e.clientX, e.clientY);
    if (range) {
      node = range.startContainer;
      offset = range.startOffset;
    }
  } else if (doc.caretPositionFromPoint) {
    const pos = doc.caretPositionFromPoint(e.clientX, e.clientY);
    if (pos) {
      node = pos.offsetNode;
      offset = pos.offset;
    }
  }
  if (node) {
    // Node-local offset -> absolute offset: sum the text length of every
    // text node that comes before `node` in document order.
    let absolute = 0;
    const walker = doc.createTreeWalker(container, NodeFilter.SHOW_TEXT);
    let current = walker.nextNode();
    while (current) {
      if (current === node) return Math.max(0, Math.min(fullText.length, absolute + offset));
      absolute += current.textContent?.length ?? 0;
      current = walker.nextNode();
    }
  }
  const rect = container.getBoundingClientRect();
  const charWidth = fullText.length > 0 ? rect.width / fullText.length : 0;
  if (charWidth <= 0) return fullText.length;
  return Math.max(0, Math.min(fullText.length, Math.round((e.clientX - rect.left) / charWidth)));
}
