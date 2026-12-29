import { useEffect, useState } from "react";
import { api, PageNeighbors } from "../../api/client";
import type { PageTextSaver } from "../../utils/pageTextSaver";

/** The words just before and after this page (read-only context, see
 * NeighborLine). Fetched once any saves still on their way have landed
 * -- most often the page just left, whose last line may have just been
 * edited (a removed page number, say) -- so it shows as it is now.
 *
 * Moved here from pages/TranscriptionReview.tsx (audit #50). */
export function usePageNeighbors(projectId: string | undefined, pageId: string | undefined, saver: PageTextSaver): PageNeighbors | undefined {
  const [neighbors, setNeighbors] = useState<{ pageId: string; around: PageNeighbors } | null>(null);
  useEffect(() => {
    if (!projectId || !pageId) return;
    let stale = false;
    saver
      .flush()
      .then(() => api.pageNeighbors(projectId, pageId))
      .then((around) => {
        if (!stale && around) setNeighbors({ pageId, around });
      })
      .catch(() => undefined); // context only: if it can't load, the bands just stay empty
    return () => {
      stale = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, pageId]);
  return neighbors && pageId && neighbors.pageId === pageId ? neighbors.around : undefined;
}
