"""Run the frontend image's nginx for real and check what it caches and
compresses, for a logged-in and a logged-out browser.

    docker compose build frontend && python3 frontend/scripts/check_nginx.py

The image's own nginx and built app, in a throwaway container with no
network. Its config is this folder's nginx.conf.template with two
stand-ins: the login check (Authelia) passes a request carrying the cookie
"session=ok" and refuses any other, and the API answers a few made-up
requests. A made-up login domain is used; the real one never appears.
Exits non-zero if any check fails.
"""
import json
import re
import subprocess
import sys
import time
from pathlib import Path

IMAGE = sys.argv[1] if len(sys.argv) > 1 else "journal_transcription-frontend"
NAME = "journal_nginx_check"
TEMPLATE = Path(__file__).resolve().parent.parent / "nginx.conf.template"
LOGIN = "auth.example.test"


def config() -> str:
    conf = TEMPLATE.read_text().replace("${AUTH_DOMAIN}", LOGIN)
    for old, new in [
        (f"set $authelia_backend https://{LOGIN};", "set $authelia_backend http://127.0.0.1:8082;"),
        ("set $api_backend http://api:8000;", "set $api_backend http://127.0.0.1:8081;"),
    ]:
        assert conf.count(old) == 1, f"the template no longer has {old!r}: update this script"
        conf = conf.replace(old, new)
    text = "x" * 3000
    return conf + f"""
server {{ listen 8082; location / {{ if ($http_cookie ~ "session=ok") {{ return 204; }} return 401; }} }}
server {{ listen 8081;
  location /projects/p/review-queue {{ default_type application/json; return 200 '[{{"page_id": "{text}"}}]'; }}
  location /projects/p/pages/x/image {{ default_type image/jpeg; add_header ETag '"abc"'; return 200 '{text}'; }}
  location /projects/p/export {{ default_type application/epub+zip; return 200 '{text}'; }}
}}
"""


def run(*cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


def get(path: str, *headers: str) -> tuple[int, dict, int]:
    """Status, headers (lower-case names) and body size of one request."""
    args = ["docker", "exec", NAME, "curl", "-s", "-o", "/tmp/body", "-D", "-"]
    for header in headers:
        args += ["-H", header]
    out = run(*args, f"http://127.0.0.1{path}").stdout
    size = int(run("docker", "exec", NAME, "sh", "-c", "wc -c < /tmp/body").stdout.strip() or 0)
    status = int(out.split()[1]) if out else 0
    return status, {k.lower(): v.strip() for k, v in re.findall(r"^([\w-]+):\s*(.*)$", out, re.M)}, size


def main() -> int:
    run("docker", "rm", "-f", NAME)
    # The config goes in through the environment: a mounted folder isn't
    # always visible to the Docker daemon.
    started = run(
        "docker", "run", "-d", "--name", NAME, "--network", "none", "-e", f"NGINX_CONF={config()}",
        "--entrypoint", "sh", IMAGE, "-c",
        'printf "%s" "$NGINX_CONF" > /etc/nginx/conf.d/default.conf && exec nginx -g "daemon off;"',
    )
    if started.returncode:
        print(started.stderr)
        return 1
    try:
        for _ in range(50):
            if get("/")[0]:
                break
            time.sleep(0.1)
        else:
            print(run("docker", "logs", NAME).stderr)
            return 1
        return checks()
    finally:
        run("docker", "rm", "-f", NAME)


def checks() -> int:
    listing = run("docker", "exec", NAME, "ls", "/usr/share/nginx/html/assets").stdout.split()
    js = next(f for f in listing if f.endswith(".js"))
    css = next(f for f in listing if f.endswith(".css"))
    logged_in, gzip, proxied = "Cookie: session=ok", "Accept-Encoding: gzip", "Via: 1.1 cloudflare"
    kept = "private, max-age=31536000, immutable"
    failed = 0

    def check(name: str, ok: bool, detail: object = "") -> None:
        nonlocal failed
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name}  {json.dumps(detail) if detail != '' else ''}")

    s, h, n = get(f"/assets/{js}", logged_in)
    check("logged in: the app's code is sent and kept", s == 200 and h.get("cache-control") == kept, [s, h.get("cache-control"), n])
    s, h, n2 = get(f"/assets/{js}", logged_in, gzip, proxied)
    check(
        "logged in: the code is compressed, through a proxy too",
        s == 200 and h.get("content-encoding") == "gzip" and h.get("cache-control") == kept and "accept-encoding" in h.get("vary", "").lower(),
        [n, n2],
    )
    s, h, n = get(f"/assets/{css}", logged_in, gzip)
    check("logged in: the styles are compressed and kept", s == 200 and h.get("content-encoding") == "gzip" and h.get("cache-control") == kept, n)
    modified = get(f"/assets/{js}", logged_in)[1].get("last-modified", "")
    s, h, _ = get(f"/assets/{js}", logged_in, f"If-Modified-Since: {modified}")
    check("logged in: a code file confirmed unchanged (304) stays kept", s == 304 and h.get("cache-control") == kept, [s, h.get("cache-control")])
    s, h, _ = get("/assets/gone-123.js", logged_in)
    check("logged in: a missing code file is a 404, never kept", s == 404 and h.get("cache-control") == "no-store", [s, h.get("cache-control")])
    s, h, _ = get(f"/assets/{js}")
    check(
        "logged out: the code is a redirect to the login page, never kept",
        s == 302 and LOGIN in h.get("location", "") and "max-age" not in h.get("cache-control", ""),
        [s, h.get("cache-control")],
    )
    s, h, _ = get("/", logged_in)
    check("logged in: the start page is never kept", s == 200 and h.get("cache-control") == "no-store", [s, h.get("cache-control")])
    s, h, _ = get("/projects/p/review", logged_in)
    check("logged in: an address in the app gets the start page, never kept", s == 200 and h.get("cache-control") == "no-store", s)
    s, h, _ = get("/")
    check("logged out: the start page is a redirect to the login page", s == 302 and LOGIN in h.get("location", ""), s)
    s, h, n = get("/api/projects/p/review-queue", gzip, proxied)
    check("the API's JSON is compressed, through a proxy too", s == 200 and h.get("content-encoding") == "gzip", n)
    s, h, n = get("/api/projects/p/review-queue")
    check("the API's JSON is plain for a browser that doesn't ask", s == 200 and "content-encoding" not in h, n)
    s, h, _ = get("/api/projects/p/pages/x/image", gzip)
    check("a page picture isn't compressed, and its ETag is untouched", s == 200 and "content-encoding" not in h and h.get("etag") == '"abc"', h.get("etag"))
    s, h, _ = get("/api/projects/p/export", gzip)
    check("an export isn't compressed, and its size is still sent", s == 200 and "content-encoding" not in h and "content-length" in h, h.get("content-length"))
    print("all ok" if not failed else f"{failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
