// How the review screen spaces a page's lines against its picture, and
// where the neighbouring pages' words go. Moved here unchanged from
// pages/TranscriptionReview.tsx (audit #50).

// The backend snaps every line's y onto a uniform, real pixel-measured
// grid (see backend/app/services/pages_review.py's
// _apply_even_spacing_cadence) -- but that grid's pitch is measured off
// the *source scan*, and a scan can be a few thousand pixels tall. Scaling
// the image down to fit a normal browser column width shrinks that same
// pitch down to just a few rendered pixels -- tighter than even one line
// of normal-sized text can fit in. A line's position has to stay an exact
// multiple of that pitch (no per-line adjustment, ever -- an earlier
// version let an overlong line push itself and everything after it down
// a little to avoid overlapping, which looked like "the spacing is wrong
// again" even though the underlying grid never moved). What actually
// keeps every row exactly on the grid is: text never wraps (see
// `whiteSpace: "nowrap"` below, so a row is always exactly one line
// tall regardless of content length -- it scrolls sideways instead), and
// the font shrinks when the pitch is tight so that one line's own natural
// height still fits inside its slot.
export const MIN_FONT_PX = 9;
export const MAX_FONT_PX = 14; // matches Mantine's "sm" Text size, the previous fixed size
export const LINE_HEIGHT_RATIO = 1.55; // Mantine's default body line-height multiplier
export const LINE_PADDING_BLOCK = 2;

export function medianGap(values: number[]): number | null {
  if (values.length < 2) return null;
  const diffs: number[] = [];
  for (let i = 1; i < values.length; i++) diffs.push(values[i] - values[i - 1]);
  diffs.sort((a, b) => a - b);
  const mid = Math.floor(diffs.length / 2);
  return diffs.length % 2 ? diffs[mid] : (diffs[mid - 1] + diffs[mid]) / 2;
}

// Where the neighbouring pages' words go (see NeighborLine): one line-gap
// above the first line and below the last, as if they were two more
// lines. If the first line sits too close to the top of the scan for
// that, `shift` moves the scan and every line down by the difference,
// keeping the lines level with the scan. `before`/`after` are null when
// the lines aren't positioned against the scan (no OCR): then the words
// simply flow before and after them.
export function neighborPlacement(
  lineTops: (number | null)[],
  pitch: number,
  hasBefore: boolean
): { shift: number; before: number | null; after: number | null } {
  const placed = lineTops.filter((top): top is number => top !== null);
  if (placed.length === 0) return { shift: 0, before: null, after: null };
  const first = Math.min(...placed);
  const last = Math.max(...placed);
  const shift = hasBefore ? Math.max(0, Math.ceil(pitch - first)) : 0;
  return { shift, before: first + shift - pitch, after: last + shift + pitch };
}
