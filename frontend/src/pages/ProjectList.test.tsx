import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ProjectList from "./ProjectList";
import { api, IngestStatus, Project } from "../api/client";
import { renderWithProviders } from "../test/renderWithProviders";

vi.mock("../api/client");

const PROJECT: Project = {
  id: "p1",
  name: "Brazil Mission Journals",
  source_type: "drive",
  source_path_or_folder_id: "folder-abc",
  source_display_name: "Brazil Mission Scans",
  grouping_rule: "prefix",
  languages: ["en", "pt"],
  archived: false,
};

function mockListed(status: IngestStatus | null = null) {
  vi.mocked(api.listProjects).mockResolvedValue([PROJECT]);
  vi.mocked(api.listNotebooks).mockResolvedValue([]);
  vi.mocked(api.ingestStatus).mockResolvedValue(status);
  // The check every owner's Drive project asks for on opening (audit #45).
  vi.mocked(api.triggerIngest).mockResolvedValue({ ingest_run_id: "r0", skipped: true });
  // SubmitBatchButton renders nothing when transcription is off --
  // the common default, so most ProjectList tests don't need to care.
  vi.mocked(api.readyCount).mockResolvedValue({ ready: 0, deferred: 0, reviewed_ready: 0, min_pages: 20, transcription_enabled: false });
}

describe("ProjectList", () => {
  // The tab's memory of which projects it has asked to check (audit #45).
  beforeEach(() => sessionStorage.clear());

  it("shows an empty state with no projects", async () => {
    vi.mocked(api.listProjects).mockResolvedValue([]);

    renderWithProviders(<ProjectList />);

    await waitFor(() => expect(screen.getByText(/no projects yet/i)).toBeInTheDocument());
  });

  it("renders a project card with its languages, notebooks, and the Drive folder's display name", async () => {
    mockListed();
    vi.mocked(api.listNotebooks).mockResolvedValue([{ id: "nb1", label: "Book 1", layout: "single", has_reviewed_pages: true }]);

    renderWithProviders(<ProjectList />);

    await waitFor(() => expect(screen.getByText("Brazil Mission Journals")).toBeInTheDocument());
    expect(screen.getByText("English")).toBeInTheDocument();
    expect(screen.getByText("Portuguese")).toBeInTheDocument();
    expect(screen.getByText(/Book 1/)).toBeInTheDocument();
    expect(screen.getByText("Brazil Mission Scans")).toBeInTheDocument(); // not the raw folder id
  });

  it("shows a viewer only what they can read", async () => {
    // Audit #33: owner- and editor-only buttons were shown to everyone,
    // and a refused click sent them out of the app.
    mockListed();
    vi.mocked(api.listProjects).mockResolvedValue([{ ...PROJECT, my_role: "viewer" }]);
    vi.mocked(api.listNotebooks).mockResolvedValue([{ id: "nb1", label: "Book 1", layout: "single", has_reviewed_pages: true }]);

    renderWithProviders(<ProjectList />);

    expect(await screen.findByRole("link", { name: "Read" })).toBeInTheDocument();
    for (const name of ["Ingest", "Split", "Review", "Deferred", "Failed"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
      expect(screen.queryByRole("link", { name })).not.toBeInTheDocument();
    }
  });

  it("shows an editor the review screens but not the owner's ingest", async () => {
    mockListed();
    vi.mocked(api.listProjects).mockResolvedValue([{ ...PROJECT, my_role: "editor" }]);

    renderWithProviders(<ProjectList />);

    expect(await screen.findByRole("link", { name: "Review" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Split" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ingest" })).not.toBeInTheDocument();
  });

  it("disables the Read button for a notebook with no transcribed pages yet", async () => {
    mockListed();
    vi.mocked(api.listNotebooks).mockResolvedValue([{ id: "nb1", label: "Book 1", layout: "single", has_reviewed_pages: false }]);

    renderWithProviders(<ProjectList />);

    const readButton = await screen.findByRole("button", { name: "Read" });
    expect(readButton).toBeDisabled();
  });

  it("enables the Read button once a notebook has at least one transcribed page", async () => {
    mockListed();
    vi.mocked(api.listNotebooks).mockResolvedValue([{ id: "nb1", label: "Book 1", layout: "single", has_reviewed_pages: true }]);

    renderWithProviders(<ProjectList />);

    // Enabled, it's a Link (an <a>, role "link"), not a <button> --
    // only the disabled state renders as a plain, non-navigating Button.
    const readLink = await screen.findByRole("link", { name: "Read" });
    expect(readLink).toHaveAttribute("href", "/projects/p1/notebooks/nb1/entries");
  });

  it("shows the current ingest status on mount, even without clicking Ingest", async () => {
    mockListed({
      id: "r1",
      status: "running",
      phase: "listing",
      total_files: null,
      processed_files: 0,
      added_count: 0,
      changed_files: [],
      error: null,
      started_at: "2026-01-01T00:00:00",
      finished_at: null,
    });

    renderWithProviders(<ProjectList />);

    expect(await screen.findByText("Walking through folders...")).toBeInTheDocument();
  });

  it("triggers ingest and shows live progress through to completion", async () => {
    mockListed();
    vi.mocked(api.triggerIngest).mockResolvedValue({ ingest_run_id: "r1" });
    vi.mocked(api.ingestStatus).mockResolvedValueOnce(null).mockResolvedValueOnce({
      id: "r1",
      status: "done",
      phase: "done",
      total_files: 3,
      processed_files: 3,
      added_count: 3,
      changed_files: [],
      error: null,
      started_at: "2026-01-01T00:00:00",
      finished_at: "2026-01-01T00:00:05",
    });

    const user = userEvent.setup();
    renderWithProviders(<ProjectList />);

    await waitFor(() => expect(screen.getByText("Brazil Mission Journals")).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: /ingest/i }));

    expect(api.triggerIngest).toHaveBeenCalledWith("p1");
    expect(await screen.findByText(/added 3 new scans/)).toBeInTheDocument();
  });

  it("shows a clear error, not a silent failure, when ingest fails", async () => {
    mockListed({
      id: "r1",
      status: "failed",
      phase: "adding",
      total_files: 5,
      processed_files: 2,
      added_count: 1,
      changed_files: [],
      error: "Google Drive API error: insufficient permissions",
      started_at: "2026-01-01T00:00:00",
      finished_at: "2026-01-01T00:00:05",
    });

    renderWithProviders(<ProjectList />);

    expect(await screen.findByText(/Ingest failed/)).toBeInTheDocument();
    expect(screen.getByText(/insufficient permissions/)).toBeInTheDocument();
  });

  it("warns about files changed since last ingest, without hiding the success summary", async () => {
    mockListed({
      id: "r1",
      status: "done",
      phase: "done",
      total_files: 3,
      processed_files: 3,
      added_count: 0,
      changed_files: ["page_0003.jpg", "page_0007.jpg"],
      error: null,
      started_at: "2026-01-01T00:00:00",
      finished_at: "2026-01-01T00:00:05",
    });

    renderWithProviders(<ProjectList />);

    expect(await screen.findByText(/nothing new/)).toBeInTheDocument();
    expect(screen.getByText(/2 files changed since last ingest/)).toBeInTheDocument();
    expect(screen.getByText(/page_0003\.jpg, page_0007\.jpg/)).toBeInTheDocument();
  });

  it("shows how many pages have been reviewed out of the project's total", async () => {
    mockListed();
    vi.mocked(api.listProjects).mockResolvedValue([{ ...PROJECT, pages_done: 119, pages_total: 1635 }]);

    renderWithProviders(<ProjectList />);

    const progress = await screen.findByTestId("review-progress");
    expect(progress).toHaveTextContent("Reviewed");
    expect(progress).toHaveTextContent("119 / 1,635 (7.3%)");
  });

  it("leaves the progress line out for a project with no pages yet", async () => {
    mockListed();
    vi.mocked(api.listProjects).mockResolvedValue([{ ...PROJECT, pages_done: 0, pages_total: 0 }]);

    renderWithProviders(<ProjectList />);

    await screen.findByText("Brazil Mission Journals");
    expect(screen.queryByTestId("review-progress")).not.toBeInTheDocument();
  });

  // --- Opening the page asks for a check of each Drive project (audit #45) ---

  it("asks for a check of an owner's Drive project on opening, once per tab", async () => {
    mockListed();

    const first = renderWithProviders(<ProjectList />);
    await waitFor(() => expect(api.triggerIngest).toHaveBeenCalledWith("p1", { ifNotRecent: true }));
    first.unmount();

    // Coming back to the page (or reloading it) in the same tab.
    renderWithProviders(<ProjectList />);
    await waitFor(() => expect(api.ingestStatus).toHaveBeenCalledTimes(2));
    expect(api.triggerIngest).toHaveBeenCalledTimes(1);
  });

  it("doesn't ask for editors or viewers, who can't ingest", async () => {
    for (const my_role of ["editor", "viewer"] as const) {
      sessionStorage.clear();
      mockListed();
      vi.mocked(api.listProjects).mockResolvedValue([{ ...PROJECT, my_role }]);

      const view = renderWithProviders(<ProjectList />);
      await waitFor(() => expect(api.ingestStatus).toHaveBeenCalled());
      expect(api.triggerIngest).not.toHaveBeenCalled();
      view.unmount();
    }
  });

  it("doesn't ask for a local folder, which the worker checks every minute anyway", async () => {
    mockListed();
    vi.mocked(api.listProjects).mockResolvedValue([{ ...PROJECT, source_type: "local", source_display_name: null }]);

    renderWithProviders(<ProjectList />);

    await waitFor(() => expect(api.ingestStatus).toHaveBeenCalled());
    expect(api.triggerIngest).not.toHaveBeenCalled();
  });

  it("says when the project was last checked, in the viewer's own timezone", async () => {
    mockListed({
      id: "r1",
      status: "done",
      phase: "done",
      total_files: 1299,
      processed_files: 1299,
      added_count: 0,
      changed_files: [],
      error: null,
      started_at: "2026-12-29T20:39:55Z",
      finished_at: "2026-12-29T20:40:01Z",
    });

    renderWithProviders(<ProjectList timezone="America/New_York" />);

    expect(await screen.findByText(/Checked Dec 29, 2026, 3:40\sPM: nothing new/)).toBeInTheDocument();
  });
});
