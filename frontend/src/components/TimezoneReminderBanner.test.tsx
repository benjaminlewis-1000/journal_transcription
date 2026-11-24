import { MantineProvider } from "@mantine/core";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";
import TimezoneReminderBanner from "./TimezoneReminderBanner";
import { theme } from "../theme";

function renderBanner(timezone: string | null) {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <TimezoneReminderBanner timezone={timezone} />
      </MemoryRouter>
    </MantineProvider>
  );
}

describe("TimezoneReminderBanner", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it("shows a nudge when the timezone is still the untouched UTC default", () => {
    renderBanner("UTC");
    expect(screen.getByText(/haven't set your timezone/i)).toBeInTheDocument();
  });

  it("renders nothing once a real timezone has been set", () => {
    renderBanner("America/New_York");
    expect(screen.queryByText(/haven't set your timezone/i)).not.toBeInTheDocument();
  });

  it("renders nothing until the timezone has loaded", () => {
    renderBanner(null);
    expect(screen.queryByText(/haven't set your timezone/i)).not.toBeInTheDocument();
  });

  it("stays dismissed across remounts once closed", async () => {
    const user = userEvent.setup();
    const { unmount } = renderBanner("UTC");

    await user.click(screen.getByRole("button"));
    expect(screen.queryByText(/haven't set your timezone/i)).not.toBeInTheDocument();

    unmount();
    renderBanner("UTC");
    expect(screen.queryByText(/haven't set your timezone/i)).not.toBeInTheDocument();
  });
});
