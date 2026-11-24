import { screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import App from "./App";
import { api } from "./api/client";
import { renderWithProviders } from "./test/renderWithProviders";

vi.mock("./api/client");

describe("App nav", () => {
  it("hides Admin/Settings for a non-admin user", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "1", auth_subject: "mom", display_name: "Mom", is_admin: false });
    vi.mocked(api.listProjects).mockResolvedValue([]);

    renderWithProviders(<App />);

    await waitFor(() => expect(screen.getByText("Mom")).toBeInTheDocument());
    expect(screen.queryByText("Admin")).not.toBeInTheDocument();
    expect(screen.queryByText("My Settings")).not.toBeInTheDocument();
  });

  it("shows Admin/Settings for an admin user", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "1", auth_subject: "ben", display_name: "Ben", is_admin: true });
    vi.mocked(api.listProjects).mockResolvedValue([]);
    vi.mocked(api.setupStatus).mockResolvedValue([]);

    renderWithProviders(<App />);

    await waitFor(() => expect(screen.getByText("Admin")).toBeInTheDocument());
    expect(screen.getByText("My Settings")).toBeInTheDocument();
  });

  it("renders the Projects page at the root route", async () => {
    vi.mocked(api.me).mockResolvedValue({ id: "1", auth_subject: "ben", display_name: "Ben", is_admin: false });
    vi.mocked(api.listProjects).mockResolvedValue([]);

    renderWithProviders(<App />);

    await waitFor(() => expect(screen.getByRole("heading", { name: "Projects" })).toBeInTheDocument());
  });
});
