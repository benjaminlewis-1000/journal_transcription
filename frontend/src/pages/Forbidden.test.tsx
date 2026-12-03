import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import Forbidden from "./Forbidden";
import { renderWithProviders } from "../test/renderWithProviders";

describe("Forbidden", () => {
  it("shows the passed-through detail and a logout link back to where the 403 happened", async () => {
    renderWithProviders(<Forbidden />, {
      route: "/forbidden?detail=" + encodeURIComponent("Not a member of this project") + "&from=" + encodeURIComponent("/projects/p1"),
    });

    expect(await screen.findByText("Not a member of this project")).toBeInTheDocument();

    const link = screen.getByRole("link", { name: /log out and sign in as someone else/i });
    const href = link.getAttribute("href") ?? "";
    expect(href).toContain("/logout?rd=");
    expect(href).toContain(encodeURIComponent("/projects/p1"));
  });

  it("falls back to a generic message and the projects list when nothing was passed", async () => {
    renderWithProviders(<Forbidden />, { route: "/forbidden" });

    expect(await screen.findByText(/you don't have access to this/i)).toBeInTheDocument();

    const link = screen.getByRole("link", { name: /log out and sign in as someone else/i });
    expect(link.getAttribute("href")).toContain(encodeURIComponent("/"));
  });
});
