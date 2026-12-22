import { createContext, ReactNode, useCallback, useContext, useEffect, useState } from "react";
import { api } from "../api/client";

export interface SetupIssue {
  id: string;
  severity: "error" | "warning";
  title: string;
  detail: string;
  steps: string[];
  action: SetupAction | null;
}

/** Either a page to go to, or an API call to make once `confirm` is agreed to. */
export type SetupAction = { label: string; to: string } | { label: string; post: string; confirm: string };

interface SetupStatusValue {
  issues: SetupIssue[];
  refresh: () => void;
}

const SetupStatusContext = createContext<SetupStatusValue>({ issues: [], refresh: () => {} });

/** Shared setup-status state so it can go stale the moment it's actually
 * fixed, not just on the next full page load. Any action that resolves an
 * issue -- creating the first project, saving an API key, uploading a
 * Drive credential -- calls `refresh()` from `useSetupStatus()` right
 * after it succeeds, so the banner/modal updates immediately instead of
 * only on the next mount.
 */
export function SetupStatusProvider({ isAdmin, children }: { isAdmin: boolean; children: ReactNode }) {
  const [issues, setIssues] = useState<SetupIssue[]>([]);

  const refresh = useCallback(() => {
    if (!isAdmin) {
      setIssues([]);
      return;
    }
    api.setupStatus().then(setIssues).catch(() => undefined);
  }, [isAdmin]);

  useEffect(refresh, [refresh]);

  return <SetupStatusContext.Provider value={{ issues, refresh }}>{children}</SetupStatusContext.Provider>;
}

export function useSetupStatus() {
  return useContext(SetupStatusContext);
}
