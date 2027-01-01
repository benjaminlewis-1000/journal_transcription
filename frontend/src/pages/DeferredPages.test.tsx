import { MantineProvider } from "@mantine/core";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { notifications } from "@mantine/notifications";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import DeferredPages from "./DeferredPages";
import { api, DeferredPageItem } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client");
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

function renderDeferredPages() {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/projects/p1/deferred"]}>
        <Routes>
          <Route path="/projects/:projectId/deferred" element={<DeferredPages />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>
  );
}

const ITEMS: DeferredPageItem[] = [
  { page_id: "pg1", notebook_id: "nb1", notebook_label: "Journal 1", seq: 3, include_image: true },
  { page_id: "pg2", notebook_id: "nb1", notebook_label: "Journal 1", seq: 9, include_image: false },
];

describe("DeferredPages", () => {
  it("lists each deferred page's notebook and position", async () => {
    vi.mocked(api.deferredPages).mockResolvedValue(ITEMS);

    renderDeferredPages();

    await waitFor(() => expect(screen.getAllByText(/Journal 1 · page 4/)).toHaveLength(1));
    expect(screen.getByText(/Journal 1 · page 10/)).toBeInTheDocument();
    expect(screen.getByAltText("Journal 1 page 4")).toBeInTheDocument(); // seq 3, counted from 1
  });

  it("shows an empty state once loaded with nothing deferred", async () => {
    vi.mocked(api.deferredPages).mockResolvedValue([]);

    renderDeferredPages();

    await waitFor(() => expect(screen.getByText(/nothing deferred/i)).toBeInTheDocument());
  });

  it("un-defers a page and reloads the list", async () => {
    vi.mocked(api.deferredPages).mockResolvedValueOnce(ITEMS).mockResolvedValueOnce([ITEMS[1]]);
    vi.mocked(api.deferPage).mockResolvedValue({ ok: true, deferred: false, include_image: true });
    const user = userEvent.setup();

    renderDeferredPages();
    await waitFor(() => expect(screen.getByText(/Journal 1 · page 4/)).toBeInTheDocument());

    const undoButtons = screen.getAllByRole("button", { name: /un-defer/i });
    await user.click(undoButtons[0]);

    expect(api.deferPage).toHaveBeenCalledWith("p1", "pg1", false);
    await waitFor(() =>
      expect(notifications.show).toHaveBeenCalledWith(expect.objectContaining({ message: "Journal 1, page 4 is back in the normal pipeline" }))
    );
    await waitFor(() => expect(api.deferredPages).toHaveBeenCalledTimes(2));
  });

  it("toggles whether a deferred page's image is included in exports", async () => {
    vi.mocked(api.deferredPages).mockResolvedValue(ITEMS);
    vi.mocked(api.setIncludeImage).mockResolvedValue({ ok: true, include_image: true });
    const user = userEvent.setup();

    renderDeferredPages();
    await waitFor(() => expect(screen.getByText(/Journal 1 · page 10/)).toBeInTheDocument());

    const checkboxes = screen.getAllByRole("checkbox", { name: /include image in exports/i });
    expect(checkboxes[0]).toBeChecked();
    expect(checkboxes[1]).not.toBeChecked();

    await user.click(checkboxes[1]);
    expect(api.setIncludeImage).toHaveBeenCalledWith("p1", "pg2", true);
  });
});
