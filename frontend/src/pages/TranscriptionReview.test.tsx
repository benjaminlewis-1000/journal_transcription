import { MantineProvider } from "@mantine/core";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import TranscriptionReview from "./TranscriptionReview";
import { api, ReviewPage } from "../api/client";
import { theme } from "../theme";

vi.mock("../api/client");
vi.mock("../hooks/useActivityHeartbeat", () => ({ useActivityHeartbeat: () => undefined }));

const PAGE: ReviewPage = {
  page_id: "pg1",
  image_path: "/img.jpg",
  status: "transcribed",
  text: "Hello world",
  flags: [{ id: "f1", line: 1, text: "wrld", alts: ["world"], reason: "unclear", status: "open" }],
};

function renderReview() {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/projects/p1/review"]}>
        <Routes>
          <Route path="/projects/:projectId/review" element={<TranscriptionReview />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>
  );
}

describe("TranscriptionReview", () => {
  it("opens a queued page and shows its text and flags", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", image_path: "/img.jpg", open_flags: 1 }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);

    const user = userEvent.setup();
    renderReview();

    await waitFor(() => expect(screen.getByText(/pg1/)).toBeInTheDocument());
    await user.click(screen.getByText(/pg1/));

    expect(await screen.findByDisplayValue("Hello world")).toBeInTheDocument();
    expect(screen.getByText(/unclear/)).toBeInTheDocument();
    expect(screen.getByText('Use "world"')).toBeInTheDocument();
  });

  it("saves edited text and removes the page from the queue", async () => {
    vi.mocked(api.reviewQueue).mockResolvedValue([{ page_id: "pg1", image_path: "/img.jpg", open_flags: 1 }]);
    vi.mocked(api.getPage).mockResolvedValue(PAGE);
    vi.mocked(api.updatePageText).mockResolvedValue(undefined);

    const user = userEvent.setup();
    renderReview();

    await user.click(await screen.findByText(/pg1/));
    const textarea = await screen.findByDisplayValue("Hello world");
    await user.clear(textarea);
    await user.type(textarea, "Edited text");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(api.updatePageText).toHaveBeenCalledWith("p1", "pg1", "Edited text"));
  });
});
