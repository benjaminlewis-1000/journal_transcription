import { Alert, Text } from "@mantine/core";
import { OriginalProblem } from "../api/client";

/** Short label for a scan whose original file the worker found missing
 * or changed (backend app/services/originals_check.py). */
export function originalProblemLabel(problem: OriginalProblem | undefined): string | null {
  if (problem === "missing") return "Original file missing";
  if (problem === "changed") return "Original file changed";
  return null;
}

/** Shown above a page's picture when its scan's original is missing or
 * changed, or when the picture simply failed to load -- in place of a
 * silently broken image. */
export function OriginalProblemAlert({
  page,
  imageFailed,
}: {
  page: { scan_filename?: string; original_problem?: OriginalProblem; original_problem_note?: string | null };
  imageFailed: boolean;
}) {
  const problem = page.original_problem ?? null;
  if (!problem && !imageFailed) return null;
  const name = page.scan_filename ?? "this page's scan";
  if (!problem) {
    return (
      <Alert color="red" title="Couldn't load this page's picture" mb="xs">
        <Text size="sm">
          If it keeps happening, the original file for {name} may be missing -- the admin banner lists any missing
          originals.
        </Text>
      </Alert>
    );
  }
  return (
    <Alert color="red" title={problem === "missing" ? "This page's original scan is missing" : "This page's original scan has changed"} mb="xs">
      <Text size="sm">
        {problem === "missing"
          ? `${name} isn't in the originals folder.`
          : `${name} is no longer the file that was ingested, so its picture can't be trusted.`}{" "}
        {page.original_problem_note}
      </Text>
      <Text size="sm" mt={4}>
        Until it's restored, this page is held out of transcription and OCR. The admin banner has the details.
      </Text>
    </Alert>
  );
}
