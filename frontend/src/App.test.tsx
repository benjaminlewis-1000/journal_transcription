import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { api } from "./api/client";
import { PHONE_QUERY } from "./components/review/PhoneReview";
import { backClosesSettled } from "./hooks/useBackCloses";
import { renderWithProviders } from "./test/renderWithProviders";

vi.mock("./api/client");

describe("App nav", () => {
  it("hides Admin/Settings for a non-admin user", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "1", auth_subject: "mom", display_name: "Mom", is_admin: false, timezone: "UTC" });
    vi.mocked(api.listProjects).mockResolvedValue([]);

    renderWithProviders(<App />);

    await waitFor(() => expect(screen.getByText("Mom")).toBeInTheDocument());
    expect(screen.queryByText("Admin")).not.toBeInTheDocument();
    expect(screen.queryByText("App API Settings")).not.toBeInTheDocument();
    // My Account (timezone etc.) is universal, not admin-gated.
    expect(screen.getByText("My Account")).toBeInTheDocument();
  });

  it("shows Admin/Settings for an admin user", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "1", auth_subject: "ben", display_name: "Ben", is_admin: true, timezone: "UTC" });
    vi.mocked(api.listProjects).mockResolvedValue([]);
    vi.mocked(api.setupStatus).mockResolvedValue([]);

    renderWithProviders(<App />);

    await waitFor(() => expect(screen.getByText("Admin")).toBeInTheDocument());
    expect(screen.getByText("App API Settings")).toBeInTheDocument();
  });

  it("renders the Projects page at the root route", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "1", auth_subject: "ben", display_name: "Ben", is_admin: false, timezone: "UTC" });
    vi.mocked(api.listProjects).mockResolvedValue([]);

    renderWithProviders(<App />);

    await waitFor(() => expect(screen.getByRole("heading", { name: "Projects" })).toBeInTheDocument());
  });
});

describe("App on a phone", () => {
  const realMatchMedia = window.matchMedia;
  const matching = (...wanted: string[]) =>
    ((query: string) => ({
      matches: wanted.includes(query),
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    })) as typeof window.matchMedia;
  const settled = () => waitFor(() => expect(backClosesSettled()).toBe(true), { timeout: 2000 });
  const marks = (): string[] => (history.state as { openPanels?: string[] } | null)?.openPanels ?? [];
  const menuOpen = (container: HTMLElement) => container.querySelector(".mantine-Burger-burger")!.hasAttribute("data-opened");

  beforeEach(async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "1", auth_subject: "mom", display_name: "Mom", is_admin: false, timezone: "UTC" });
    vi.mocked(api.listProjects).mockResolvedValue([]);
    await settled();
    history.pushState({ place: "app" }, "");
  });
  afterEach(() => {
    window.matchMedia = realMatchMedia;
  });

  it("closes the menu on back, staying on the page", async () => {
    window.matchMedia = matching(PHONE_QUERY);
    const { container } = renderWithProviders(<App />);
    await screen.findByText("Mom");
    fireEvent.click(container.querySelector(".mantine-Burger-root")!);
    expect(menuOpen(container)).toBe(true);
    await settled();
    expect(marks()).toHaveLength(1);
    const popped = new Promise<void>((resolve) => window.addEventListener("popstate", () => resolve(), { once: true }));
    await act(async () => {
      history.back();
      await popped;
    });
    await settled();
    expect(menuOpen(container)).toBe(false);
    expect((history.state as { place?: string }).place).toBe("app");
    expect(screen.getByRole("heading", { name: "Projects" })).toBeInTheDocument();
  });

  it("adds nothing to history for the menu on a computer, where it's beside the page", async () => {
    const length = history.length;
    const { container } = renderWithProviders(<App />);
    await screen.findByText("Mom");
    fireEvent.click(container.querySelector(".mantine-Burger-root")!);
    expect(menuOpen(container)).toBe(true);
    await settled();
    expect(history.length).toBe(length);
    expect(marks()).toEqual([]);
  });

  it("keeps the title on one line, leaving the name out on the narrowest phones", async () => {
    window.matchMedia = matching(PHONE_QUERY, "(max-width: 25em)");
    renderWithProviders(<App />);
    await waitFor(() => expect(api.me).toHaveBeenCalled());
    expect(screen.getByText("Journal Transcription")).toHaveStyle({ whiteSpace: "nowrap" });
    expect(screen.queryByText("Mom")).not.toBeInTheDocument();
  });
});
