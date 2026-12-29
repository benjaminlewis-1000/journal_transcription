import { useCallback, useRef, useState } from "react";

/** An element's height, kept current as it changes (a failed save's
 * message makes the review screen's save bar taller, say), through a
 * callback ref: `const [height, ref] = useMeasuredHeight<HTMLDivElement>()`
 * and `ref={ref}`. Moved here from pages/TranscriptionReview.tsx (audit
 * #50). */
export function useMeasuredHeight<T extends HTMLElement>(): [number, (el: T | null) => void] {
  const [height, setHeight] = useState(0);
  const observerRef = useRef<ResizeObserver | null>(null);
  const ref = useCallback((el: T | null) => {
    observerRef.current?.disconnect();
    observerRef.current = null;
    if (!el) return;
    const measure = () => setHeight(el.offsetHeight);
    measure();
    observerRef.current = new ResizeObserver(measure);
    observerRef.current.observe(el);
  }, []);
  return [height, ref];
}
