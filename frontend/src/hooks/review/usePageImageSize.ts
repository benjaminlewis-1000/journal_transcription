import { useEffect, useRef, useState } from "react";

/** The page picture's natural size (from its file) and the size it's drawn
 * at, which together scale every box and line position onto it. Moved here
 * from pages/TranscriptionReview.tsx (audit #50). */
export function usePageImageSize(pageId: string | undefined) {
  const [imgNaturalSize, setImgNaturalSize] = useState<{ w: number; h: number } | null>(null);
  const [imgRenderedSize, setImgRenderedSize] = useState<{ w: number; h: number } | null>(null);
  const imgRef = useRef<HTMLImageElement>(null);

  // A one-shot measurement in onLoad used to set imgRenderedSize --
  // confirmed wrong in practice: a dynamically-sized flex layout isn't
  // always done settling by that instant, silently offsetting every
  // overlay box by the same wrong factor. A ResizeObserver instead keeps
  // tracking the element's *actual* rendered size for as long as the
  // image is mounted, correcting itself if the layout shifts after the
  // initial paint (e.g. the queue rail's hover overlay opening, if it
  // ever affects layout width -- it doesn't today since it's absolutely
  // positioned, but this stays correct regardless).
  useEffect(() => {
    const el = imgRef.current;
    if (!el) return;
    const observer = new ResizeObserver(() => {
      setImgRenderedSize({ w: el.clientWidth, h: el.clientHeight });
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [pageId]);

  return { imgRef, imgNaturalSize, setImgNaturalSize, imgRenderedSize, setImgRenderedSize };
}
