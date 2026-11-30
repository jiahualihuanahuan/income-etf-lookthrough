"""The shared favourites list (one list for everyone), stored on the server.

File: DATA_DIR/<[favourites].server_file>, {"tickers": ["ZWB", ...], "updated": "<UTC ISO time>"},
written atomically (temp file + rename) under a lock so concurrent stars never corrupt it.
Order is preserved (newest star last). Tickers are upper-cased, validated, de-duplicated, capped.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone

from .config import data_dir, load_config

_LOCK = threading.Lock()
_TICKER = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")


def _cfg() -> dict:
    return load_config().get("favourites", {})


def _path():
    return data_dir() / _cfg().get("server_file", "favourites.json")


def load() -> list[str]:
    p = _path()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text())
        return [t for t in data.get("tickers", []) if isinstance(t, str) and _TICKER.match(t)]
    except (OSError, ValueError, AttributeError):
        return []


def _clean(tickers) -> list[str]:
    if not isinstance(tickers, list):
        raise ValueError("expected a list of tickers")
    out: list[str] = []
    for t in tickers:
        t = str(t).strip().upper()
        if _TICKER.match(t) and t not in out:
            out.append(t)
    return out[: int(_cfg().get("max_items", 200))]


def _write(tickers: list[str]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"tickers": tickers, "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}))
    os.replace(tmp, p)


def save(tickers) -> list[str]:
    """Replace the whole list."""
    clean = _clean(tickers)
    with _LOCK:
        _write(clean)
    return clean


def set_star(ticker: str, starred: bool) -> list[str]:
    """Star / unstar one ticker. Read-modify-write under the lock, so two people starring at the
    same time both win (unlike replacing the whole list)."""
    t = str(ticker).strip().upper()
    if not _TICKER.match(t):
        raise ValueError("invalid ticker")
    with _LOCK:
        cur = load()
        if starred and t not in cur:
            cur.append(t)
        if not starred:
            cur = [x for x in cur if x != t]
        cur = _clean(cur)
        _write(cur)
    return cur
