// The number a page is shown with: where it comes in its journal, the
// first page being page 1. The api's `seq` and `page_seq` count from 0
// (the app's own order for a journal's pages, kept as it is), so every
// page number on screen goes through here. The exports do the same
// (backend app/services/export.py's page_number).
export function pageNumber(seq: number): number {
  return seq + 1;
}
