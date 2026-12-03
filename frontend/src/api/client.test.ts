import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "./client";

describe("request", () => {
  const originalLocation = window.location;

  beforeEach(() => {
    // jsdom's real `window.location.href =` setter attempts an actual
    // navigation (and logs a "not implemented" error) -- bypass the
    // typed setter via defineProperty so the redirect can be asserted
    // on a plain writable stand-in instead.
    Object.defineProperty(window, "location", {
      configurable: true,
      value: {
        ...originalLocation,
        href: "https://journal.example.com/projects/p1",
        origin: "https://journal.example.com",
        pathname: "/projects/p1",
        search: "",
      },
    });
  });

  afterEach(() => {
    Object.defineProperty(window, "location", { configurable: true, value: originalLocation });
    vi.unstubAllGlobals();
  });

  it("redirects to Authelia on a 401, rather than surfacing it as an ordinary error toast", async () => {
    // The real gate is nginx's own auth_request in front of the whole
    // container -- this is the client-side fallback for when a stale
    // cached/back-forward-cached shell bypasses that redirect and a
    // signed-out visitor's API calls start silently 401ing with no way
    // back to login.
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "Not authenticated" }), { status: 401 }))
    );

    await expect(api.listProjects()).rejects.toThrow();

    // Whatever VITE_AUTHELIA_URL is configured as in this environment --
    // the point under test is the redirect shape (Authelia's own portal
    // path + rd param), not a specific hardcoded domain.
    expect(window.location.href).toMatch(/^https:\/\/[^/]+\/\?rd=/);
    expect(window.location.href).toContain(encodeURIComponent("https://journal.example.com/projects/p1"));
  });

  it("sends a 403 to the dedicated Forbidden page instead of just an error toast", async () => {
    // Authenticated (nginx/Authelia already let the request through),
    // just not permitted for this particular project -- a generic error
    // toast leaves no obvious way out, so land on a page that at least
    // offers to log out and sign back in as someone else.
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "Not a member of this project" }), { status: 403 }))
    );

    await expect(api.listProjects()).rejects.toThrow("Not a member of this project");

    expect(window.location.href).toBe(
      "/forbidden?detail=" +
        encodeURIComponent("Not a member of this project") +
        "&from=" +
        encodeURIComponent("/projects/p1")
    );
  });
});
