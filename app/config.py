"""Loads config/mappings.toml (the single editable mapping file) and resolves data paths.

DATA_DIR  env var -> where data lives (default: <repo>/data). Never committed.
CONFIG    env var -> path to the mappings file (default: <repo>/config/mappings.toml).
"""
from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or REPO / "data")


def config_path() -> Path:
    return Path(os.environ.get("CONFIG") or REPO / "config" / "mappings.toml")


@lru_cache(maxsize=1)
def load_config() -> dict:
    with open(config_path(), "rb") as fh:
        return tomllib.load(fh)


def data_path(key: str) -> Path | None:
    """Path for a [sources] entry, relative to DATA_DIR. None when the entry is blank."""
    rel = load_config()["sources"].get(key, "")
    return data_dir() / rel if rel else None


def extra_fund_tickers(cfg: dict | None = None) -> list[str]:
    """Tickers from [extra_funds].tickers, uppercased and de-duplicated, order preserved.

    A ticker already on the Cboe screener is still returned here; the list loader
    treats it as a no-op (no duplicate row).
    """
    if cfg is None:
        cfg = load_config()
    raw = (cfg.get("extra_funds") or {}).get("tickers") or []
    from .normalize import split_ticker
    out, seen = [], set()
    for item in raw:
        t, _ = split_ticker(str(item).strip())
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out

