import { describe, expect, it } from "vitest";
import conf from "../nginx.conf.template?raw";

// The web server's own rules for what browsers may keep and what gets
// compressed (nginx.conf.template). This only reads the file, so an
// ordinary test run notices a rule being dropped; scripts/check_nginx.py
// runs the server for real, logged in and logged out.

/** The inside of one `location ... {}` (none of them nest braces). */
function location(match: string): string {
  const start = conf.indexOf(`location ${match} {`);
  expect(start, `location ${match}`).toBeGreaterThanOrEqual(0);
  return conf.slice(start, conf.indexOf("}", start));
}
// Directives only, not the comments explaining them.
const rules = conf
  .split("\n")
  .map((line) => line.replace(/#.*/, "").trim())
  .filter(Boolean)
  .join("\n");

describe("nginx.conf.template", () => {
  it("lets a browser keep the app's code only when it was sent, or confirmed unchanged", () => {
    expect(location("/assets/")).toContain("add_header Cache-Control $assets_cache_control always;");
    const at = rules.indexOf("map $status $assets_cache_control {");
    expect(at).toBeGreaterThanOrEqual(0);
    const map = rules.slice(at, rules.indexOf("}", at));
    expect(map).toMatch(/^200\s+"private, max-age=31536000, immutable";$/m);
    expect(map).toMatch(/^304\s+"private, max-age=31536000, immutable";$/m);
    // Above all, never a redirect to the login page.
    expect(map).toMatch(/^default\s+"no-store";$/m);
    expect(map.match(/max-age/g)).toHaveLength(2);
  });

  it("never lets a browser keep the start page", () => {
    expect(location("/")).toContain('add_header Cache-Control "no-store" always;');
  });

  it("asks for a login for everything but the API, which checks it itself", () => {
    expect(rules).toMatch(/^auth_request \/authelia_verify;$/m);
    expect(rules.match(/auth_request off;/g)).toHaveLength(1);
    expect(location("/api/")).toContain("auth_request off;");
  });

  it("compresses text only: never pictures or exports", () => {
    expect(rules).toMatch(/^gzip on;$/m);
    // Requests through the Cloudflare tunnel may count as proxied.
    expect(rules).toMatch(/^gzip_proxied any;$/m);
    const types = rules.match(/^gzip_types (.*);$/m)?.[1].split(/\s+/) ?? [];
    expect(types).toEqual(expect.arrayContaining(["application/json", "application/javascript", "text/css"]));
    for (const type of types) expect(type).toMatch(/^(text\/|application\/(json|javascript)$|image\/svg\+xml$)/);
  });
});
