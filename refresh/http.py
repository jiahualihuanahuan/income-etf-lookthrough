"""Polite HTTP client for the refresh pipeline (standard library only).

* One fixed, honest User-Agent (configurable in [refresh] user_agent).
* A minimum delay between requests to the same host ([refresh] default_delay_s), longer
  where the site's robots.txt asks for a Crawl-delay ([refresh.crawl_delay]).
* Retries with back-off on network errors, 429 and 503.
* Bot walls (401/403, Cloudflare / Vercel / AWS challenge pages) raise Blocked: we never
  try to get around them, the fund is simply logged as blocked.
* Disk cache under DATA_DIR/cache/http (TTL [refresh] cache_ttl_hours) so a re-run on the
  same day does not hit issuer sites again. Only 200 responses are cached.
"""
from __future__ import annotations

import gzip
import http.cookiejar
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from urllib.parse import urlencode, urlparse

from app.config import data_dir, load_config


class Blocked(Exception):
    """The site refused a script (bot wall, robots.txt, 401/403/429)."""


class NoData(Exception):
    """The request worked but the data we need is not there (404, empty file, parse failure)."""


CHALLENGE_MARKERS = ("Vercel Security Checkpoint", "<title>Just a moment...</title>", "<title>Human Verification</title>",
                     "/cdn-cgi/challenge-platform/", "challenges.cloudflare.com")


class Response:
    def __init__(self, url: str, status: int, headers: dict, content: bytes):
        self.url, self.status_code, self.headers, self.content = url, status, headers, content

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.content.decode("utf-8-sig", "replace"))


def _cfg() -> dict:
    return load_config().get("refresh", {})


_last: dict[str, float] = {}
# One cookie jar for the run (CI's CSRF token is tied to its session cookie).
_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
_stats = {"requests": 0, "cache_hits": 0}


def stats() -> dict:
    return dict(_stats)


def _cache_dir() -> Path:
    return data_dir() / "cache" / "http"


def _cache_key(method: str, url: str, body: bytes | None) -> str:
    h = hashlib.sha256(f"{method} {url}".encode() + b"\0" + (body or b"")).hexdigest()
    return h[:40]


def get(url: str, method: str = "GET", *, json_body=None, data: dict | None = None,
        headers: dict | None = None, timeout: float = 60, cache: bool = True) -> Response:
    cfg = _cfg()
    body = None
    hdrs = {"User-Agent": cfg.get("user_agent", "income-etf-lookthrough"),
            "Accept-Language": "en-CA,en;q=0.9", "Accept-Encoding": "gzip"}
    if json_body is not None:
        body = json.dumps(json_body).encode()
        hdrs["Content-Type"] = "application/json"
    elif data is not None:
        body = urlencode(data).encode()
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    hdrs.update(headers or {})

    ttl = float(cfg.get("cache_ttl_hours", 20)) * 3600
    key = _cache_key(method, url, body)
    cdir = _cache_dir()
    cpath, mpath = cdir / f"{key}.bin", cdir / f"{key}.json"
    if cache and ttl > 0 and cpath.exists() and mpath.exists() and time.time() - cpath.stat().st_mtime < ttl:
        meta = json.loads(mpath.read_text())
        _stats["cache_hits"] += 1
        return Response(url, 200, meta.get("headers", {}), cpath.read_bytes())

    host = urlparse(url).netloc
    delay = float(cfg.get("crawl_delay", {}).get(host, cfg.get("default_delay_s", 1.1)))
    r = None
    for attempt in range(3):
        wait = delay - (time.time() - _last.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, data=body, method=method, headers=hdrs)
        try:
            with _opener.open(req, timeout=timeout) as resp:
                r = _read(url, resp.status, resp.headers, resp.read())
        except urllib.error.HTTPError as e:
            r = _read(url, e.code, e.headers, e.read() if e.fp else b"")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            _last[host] = time.time()
            _stats["requests"] += 1
            if attempt == 2:
                raise NoData(f"network error at {url}: {e.__class__.__name__}: {str(e)[:120]}") from None
            time.sleep(5 * (attempt + 1))
            continue
        _last[host] = time.time()
        _stats["requests"] += 1
        if r.status_code in (429, 503) and attempt < 2 and not _challenge(r):
            time.sleep(15 * (attempt + 1))
            continue
        break
    assert r is not None
    if r.status_code in (401, 403) or _challenge(r):
        raise Blocked(f"HTTP {r.status_code} bot protection/forbidden at {url}")
    if r.status_code == 429:
        raise Blocked(f"HTTP 429 rate-limited at {url}")
    if r.status_code != 200:
        raise NoData(f"HTTP {r.status_code} at {url}")
    if cache and ttl > 0:
        cdir.mkdir(parents=True, exist_ok=True)
        tmp = cpath.with_suffix(".tmp")
        tmp.write_bytes(r.content)
        os.replace(tmp, cpath)
        mpath.write_text(json.dumps({"url": url, "method": method, "headers": r.headers}))
    return r


def _read(url: str, status: int, headers: Message, content: bytes) -> Response:
    if (headers.get("Content-Encoding") or "").lower() == "gzip":
        try:
            content = gzip.decompress(content)
        except OSError:
            pass
    keep = {k: headers.get(k) for k in ("Content-Type", "Last-Modified") if headers.get(k)}
    return Response(url, status, keep, content)


def _challenge(r: Response) -> bool:
    """True for bot-wall pages (Cloudflare, Vercel, AWS WAF) — which we never try to get past."""
    if "html" not in (r.headers.get("Content-Type") or "html").lower():
        return False
    head = r.content[:4000].decode("utf-8", "replace")
    if any(m in head for m in CHALLENGE_MARKERS[:3]):
        return True
    return r.status_code != 200 and any(m in head for m in CHALLENGE_MARKERS[3:])


def prune_cache(max_age_days: float = 30) -> int:
    """Delete cached responses older than max_age_days. Returns files removed."""
    n = 0
    cut = time.time() - max_age_days * 86400
    for p in _cache_dir().glob("*"):
        if p.stat().st_mtime < cut:
            p.unlink(missing_ok=True)
            n += 1
    return n
