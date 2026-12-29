import { useEffect, useState } from "react";
import { api } from "../../api/client";

/** Boxed pictures on the page on screen (see PictureBoxEditor): how many,
 * for the button, and whether the drawing window is open (closed again on
 * moving to another page). Moved here from pages/TranscriptionReview.tsx
 * (audit #50). */
export function usePictureCount(projectId: string | undefined, pageId: string | undefined) {
  const [pictureCount, setPictureCount] = useState<{ pageId: string; n: number } | null>(null);
  const [boxing, setBoxing] = useState(false);
  useEffect(() => {
    if (!projectId || !pageId) return;
    setBoxing(false);
    api
      .listPictures(projectId, pageId)
      .then((list) => setPictureCount({ pageId, n: list.length }))
      .catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, pageId]);
  const picturesHere = pictureCount && pageId && pictureCount.pageId === pageId ? pictureCount.n : 0;
  return { picturesHere, setPictureCount, boxing, setBoxing };
}
