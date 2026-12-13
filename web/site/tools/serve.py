"""Preview the built site locally the way Cloudflare serves it.

Serves web/site/dist on 127.0.0.1 with clean URLs (/features -> features.html),
404.html for missing pages, and the headers from dist/_headers, including the
Content-Security-Policy. For local testing only.

    py -3.14 web/site/tools/serve.py [port]
"""

import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

DIST = Path(__file__).resolve().parents[1] / "dist"


def load_headers(dist):
    headers = []
    path = dist / "_headers"
    if not path.is_file():
        return headers
    current = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")):
            current = line.strip()
            continue
        if current == "/*" and ":" in line:
            name, _, value = line.strip().partition(":")
            headers.append((name.strip(), value.strip()))
    return headers


class Handler(SimpleHTTPRequestHandler):
    extra_headers = ()

    def resolve(self):
        path = unquote(urlsplit(self.path).path)
        if path == "/":
            return "index.html"
        if path.endswith("/"):
            return None
        relative = path.lstrip("/")
        target = (DIST / relative).resolve()
        if DIST.resolve() not in target.parents and target != DIST.resolve():
            return None
        if target.is_file() and target.suffix != ".html":
            return relative
        if target.suffix == ".html":
            return None  # Cloudflare redirects /page.html to /page; keep previews honest.
        if (DIST / f"{relative}.html").is_file():
            return f"{relative}.html"
        return None

    def do_GET(self):
        relative = self.resolve()
        if relative is None or relative.startswith("_headers"):
            self.send_page("404.html", 404)
            return
        self.send_page(relative, 200)

    def do_HEAD(self):
        self.do_GET()

    def send_page(self, relative, status):
        path = DIST / relative
        body = path.read_bytes()
        self.send_response(status)
        self.send_header("Content-Type", self.guess_type(str(path)))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in self.extra_headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, format, *args):
        pass


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 4318
    if not (DIST / "index.html").is_file():
        raise SystemExit("Build the site first: py -3.14 web/site/tools/build_site.py")
    handler = partial(Handler, directory=str(DIST))
    Handler.extra_headers = tuple(load_headers(DIST))
    Handler.extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".webmanifest": "application/manifest+json"}
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    print(f"Serving {DIST} at http://127.0.0.1:{port}/")
    server.serve_forever()


if __name__ == "__main__":
    main()
