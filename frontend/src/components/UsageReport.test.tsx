import { MantineProvider } from "@mantine/core";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import UsageReport, { formatDuration, UsageRow } from "./UsageReport";
import { theme } from "../theme";

function renderReport(rows: UsageRow[], timezone = "UTC") {
  return render(
    <MantineProvider theme={theme}>
      <UsageReport rows={rows} userName={(id) => `User ${id}`} projectName={(id) => `Project ${id}`} timezone={timezone} />
    </MantineProvider>
  );
}

describe("formatDuration", () => {
  it("formats sub-hour durations as minutes only", () => {
    expect(formatDuration(5 * 60)).toBe("5m");
  });

  it("formats durations over an hour as hours and minutes", () => {
    expect(formatDuration(90 * 60)).toBe("1h 30m");
  });
});

describe("UsageReport", () => {
  it("shows the grand total across all rows up front, detail collapsed", () => {
    renderReport([
      { user_id: "u1", project_id: "p1", started_at: "2026-01-01T10:00:00Z", last_seen_at: "2026-01-01T10:02:00Z", seconds_active: 120 },
      { user_id: "u1", project_id: null, started_at: "2026-01-01T11:00:00Z", last_seen_at: "2026-01-01T11:03:00Z", seconds_active: 180 },
    ]);

    expect(screen.getByText("Total usage")).toBeInTheDocument();
    expect(screen.getByText("5m")).toBeInTheDocument(); // 120 + 180 = 300s = 5m, detail collapsed so just the stat
    expect(screen.queryByText("Admin tasks")).not.toBeInTheDocument(); // detail not expanded yet
  });

  it("expands into a grouped-by-day table showing user, project, and admin tasks", async () => {
    const user = userEvent.setup();
    renderReport([
      { user_id: "u1", project_id: "p1", started_at: "2026-01-01T10:00:00Z", last_seen_at: "2026-01-01T10:02:00Z", seconds_active: 120 },
      { user_id: "u1", project_id: null, started_at: "2026-01-01T11:00:00Z", last_seen_at: "2026-01-01T11:03:00Z", seconds_active: 180 },
    ]);

    await user.click(screen.getByRole("button", { name: /generate detailed report/i }));

    expect(screen.getAllByText("User u1")).toHaveLength(2); // one row per project (p1 and admin tasks)
    expect(screen.getByText("Project p1")).toBeInTheDocument();
    expect(screen.getByText("Admin tasks")).toBeInTheDocument();
    expect(screen.getByText("2m")).toBeInTheDocument();
    expect(screen.getByText("3m")).toBeInTheDocument();
  });

  it("merges same user+project rows within a period into one total instead of listing them separately", async () => {
    const user = userEvent.setup();
    renderReport([
      { user_id: "u1", project_id: "p1", started_at: "2026-01-01T10:00:00Z", last_seen_at: "2026-01-01T10:02:00Z", seconds_active: 120 },
      { user_id: "u1", project_id: "p1", started_at: "2026-01-01T14:00:00Z", last_seen_at: "2026-01-01T14:03:00Z", seconds_active: 180 },
    ]);

    await user.click(screen.getByRole("button", { name: /generate detailed report/i }));

    // Same day, same user+project -> one merged row of 5m, not two separate ones.
    expect(screen.getAllByText("Project p1")).toHaveLength(1);
    expect(screen.getAllByText("5m")).toHaveLength(2); // grand total stat + the one merged table row
  });

  it("re-groups by month when the period selector changes", async () => {
    const user = userEvent.setup();
    renderReport([
      { user_id: "u1", project_id: "p1", started_at: "2026-01-05T10:00:00Z", last_seen_at: "2026-01-05T10:02:00Z", seconds_active: 120 },
      { user_id: "u1", project_id: "p1", started_at: "2026-01-20T10:00:00Z", last_seen_at: "2026-01-20T10:03:00Z", seconds_active: 180 },
    ]);

    await user.click(screen.getByRole("button", { name: /generate detailed report/i }));
    await user.click(screen.getByRole("textbox", { name: "Group by" }));
    await user.click(await screen.findByText("Month"));

    // Different days, same month -> merged into one 5m row under "2026-01".
    expect(screen.getByText("2026-01")).toBeInTheDocument();
    expect(screen.getAllByText("Project p1")).toHaveLength(1);
    expect(screen.getAllByText("5m")).toHaveLength(2); // grand total stat + the one merged table row
  });

  it("buckets by calendar day in the chosen timezone, not UTC", async () => {
    // Regression: this used to call .toISOString() for bucketing, which
    // is always UTC regardless of the viewer's own timezone -- 11pm
    // Eastern on Nov 23 (04:00 UTC on Nov 24) used to show up filed
    // under Nov 24, not the real local day it happened on.
    const user = userEvent.setup();
    renderReport(
      [{ user_id: "u1", project_id: "p1", started_at: "2026-11-24T04:00:00Z", last_seen_at: "2026-11-24T04:01:00Z", seconds_active: 60 }],
      "America/New_York"
    );

    await user.click(screen.getByRole("button", { name: /generate detailed report/i }));

    expect(screen.getByText("2026-11-23")).toBeInTheDocument();
    expect(screen.queryByText("2026-11-24")).not.toBeInTheDocument();
  });
});
