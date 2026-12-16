import { afterEach, describe, expect, it, vi } from "vitest";
import { waitFor } from "@testing-library/react";
import { api } from "./api/client";

vi.mock("./api/client");

/** Mounts the real entry point (main.tsx), not a hand-wrapped test
 * substitute -- this is the regression test for the bug where `App` was
 * rendered without a `<BrowserRouter>` around it (production crashed with
 * "Cannot destructure property 'future' of useContext(...) as it is
 * null" -- a white screen in the browser). A test that wraps `<App />` in
 * its own router, the way most component tests here do, would never
 * have caught that: the bug was in main.tsx itself, not in App. Only
 * importing main.tsx for real, against a real #root node, exercises it.
 */
describe("app entry point (main.tsx)", () => {
  afterEach(() => {
    document.body.innerHTML = "";
    vi.resetModules();
  });

  it("mounts without crashing and renders the shell", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "1", auth_subject: "ben", display_name: "Ben", is_admin: false, timezone: "UTC" });
    vi.mocked(api.listProjects).mockResolvedValue([]);

    const root = document.createElement("div");
    root.id = "root";
    document.body.appendChild(root);

    await import("./main");

    await waitFor(() => {
      expect(root.textContent).toContain("Journal Transcription");
    });
    // Importing the whole real app is slow (~2s alone); under the full
    // suite's parallel load it crossed the 5s default and failed spuriously.
  }, 20_000);
});
