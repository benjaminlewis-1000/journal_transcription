import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { SetupStatusProvider, useSetupStatus } from "./SetupStatusContext";
import { api } from "../api/client";

vi.mock("../api/client");

function Probe() {
  const { issues, refresh } = useSetupStatus();
  return (
    <div>
      <div data-testid="count">{issues.length}</div>
      <button onClick={refresh}>refresh</button>
    </div>
  );
}

describe("SetupStatusContext", () => {
  it("fetches no issues for a non-admin", async () => {
    render(
      <SetupStatusProvider isAdmin={false}>
        <Probe />
      </SetupStatusProvider>
    );

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("0"));
    expect(api.setupStatus).not.toHaveBeenCalled();
  });

  it("picks up a resolved issue immediately when refresh() is called, without remounting", async () => {
    vi.mocked(api.setupStatus).mockResolvedValueOnce([
      { id: "no_projects", severity: "warning", title: "x", detail: "x", steps: [], action: null },
    ]);

    const user = userEvent.setup();
    render(
      <SetupStatusProvider isAdmin={true}>
        <Probe />
      </SetupStatusProvider>
    );

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("1"));

    // Simulates creating the first project: the issue is now resolved
    // server-side, and the caller invokes refresh() right after success.
    vi.mocked(api.setupStatus).mockResolvedValueOnce([]);
    await user.click(screen.getByText("refresh"));

    await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("0"));
  });
});
