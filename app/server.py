"""HTTP server: JSON API + the static single-page UI. Python standard library only.

  GET /                     web/index.html
  GET /static/<file>        web/<file>
  GET /api/lists            the three ranked lists (AUM, diversification, Sharpe)
  GET /api/fund/<TICKER>    full look-through for one fund (any fund in the snapshot)
  GET /api/status           data freshness, coverage counts
  GET /api/favourites       the shared favourites list {"tickers": [...]}
  PUT /api/favourites       replace it: {"tickers": [...]}
  POST /api/favourites/<T>  star one ETF;  DELETE /api/favourites/<T>  unstar it
  POST /api/reload          re-read DATA_DIR (after running the importer / fetch scripts)

Env: PORT (default 8093), HOST (default 0.0.0.0), DATA_DIR, CONFIG.
"""
from __future__ import annotations

import gzip
import json
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import favourites
from .store import Store

WEB = Path(__file__).resolve().parent.parent / "web"
STORE: Store | None = None
_lists_cache: bytes | None = None


class Handler(BaseHTTPRequestHandler):
    server_version = "income-etf-lookthrough"

    def log_message(self, fmt, *args):  # quieter logs
        if os.environ.get("ACCESS_LOG"):
            super().log_message(fmt, *args)

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        if "gzip" in (self.headers.get("Accept-Encoding") or "") and len(body) > 2048:
            body = gzip.compress(body, 5)
            self.send_response(code)
            self.send_header("Content-Encoding", "gzip")
        else:
            self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, separators=(",", ":")).encode(), "application/json")

    def do_GET(self):  # noqa: N802
        global _lists_cache
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html") or path.startswith("/fund/"):
            return self._file(WEB / "index.html")
        if path.startswith("/static/"):
            f = (WEB / path[len("/static/"):]).resolve()
            if WEB.resolve() in f.parents and f.is_file():
                return self._file(f)
            return self._json({"error": "not found"}, 404)
        if path.startswith("/api/") and STORE.changed_on_disk():
            # a refresh finished (and its POST /api/reload did not reach us): re-read DATA_DIR
            STORE.reload()
            _lists_cache = None
        if path == "/api/lists":
            if _lists_cache is None:
                _lists_cache = json.dumps(STORE.lists(), separators=(",", ":")).encode()
            return self._send(200, _lists_cache, "application/json")
        if path.startswith("/api/fund/"):
            data = STORE.fund(path[len("/api/fund/"):])
            return self._json(data) if data else self._json({"error": "unknown fund"}, 404)
        if path == "/api/status":
            return self._json(STORE.status())
        if path == "/api/favourites":
            return self._json({"tickers": favourites.load()})
        if path == "/healthz":
            return self._json({"ok": True})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):  # noqa: N802
        global _lists_cache
        if urlparse(self.path).path.startswith("/api/favourites/"):
            return self._star(True)
        if urlparse(self.path).path == "/api/reload":
            # Re-reads DATA_DIR only. Edits to config/mappings.toml need a restart.
            STORE.reload()
            _lists_cache = None
            return self._json({"ok": True, **STORE.status()})
        return self._json({"error": "not found"}, 404)

    def do_PUT(self):  # noqa: N802
        if urlparse(self.path).path != "/api/favourites":
            return self._json({"error": "not found"}, 404)
        n = int(self.headers.get("Content-Length") or 0)
        if n > 64_000:
            return self._json({"error": "too large"}, 413)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            return self._json({"tickers": favourites.save(body.get("tickers"))})
        except (ValueError, AttributeError) as e:
            return self._json({"error": str(e)}, 400)

    def _star(self, starred: bool) -> None:
        path = unquote(urlparse(self.path).path)
        try:
            return self._json({"tickers": favourites.set_star(path[len("/api/favourites/"):], starred)})
        except ValueError as e:
            return self._json({"error": str(e)}, 400)

    def do_DELETE(self):  # noqa: N802
        if urlparse(self.path).path.startswith("/api/favourites/"):
            return self._star(False)
        return self._json({"error": "not found"}, 404)

    def _file(self, f: Path) -> None:
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._send(200, f.read_bytes(), ctype)


def main() -> None:
    global STORE
    STORE = Store()
    port = int(os.environ.get("PORT", "8093"))
    host = os.environ.get("HOST", "0.0.0.0")
    print(f"income-etf-lookthrough: {STORE.status()['funds']} funds loaded in {STORE.load_seconds}s; http://{host}:{port}", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
