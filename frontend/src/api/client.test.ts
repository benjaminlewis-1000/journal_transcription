import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "./client";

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

  it("treats a refused action (a 403 on anything but loading) as an ordinary error, staying put", async () => {
    // One button this person's role doesn't allow -- an editor pressing an
    // owner-only one, say -- used to send the whole app to /forbidden
    // (audit #33). The screen shows the message instead.
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: "Requires owner role on this project" }), { status: 403 }))
    );

    const err = await api.stitch("p1", "nb1").catch((e) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect(err.message).toBe("Requires owner role on this project");
    expect(err.status).toBe(403);
    expect(window.location.href).toBe("https://journal.example.com/projects/p1");
  });

  it("asks for a check on opening with if_not_recent, and the Ingest button without it (audit #45)", async () => {
    const fetchMock = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ ingest_run_id: "r1" }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await api.triggerIngest("p1", { ifNotRecent: true });
    await api.triggerIngest("p1");

    expect(fetchMock.mock.calls.map(([url, init]) => [url, init?.method])).toEqual([
      ["/api/projects/p1/ingest?if_not_recent=true", "POST"],
      ["/api/projects/p1/ingest", "POST"],
    ]);
  });
});
