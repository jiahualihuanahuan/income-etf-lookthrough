"""Bank of Canada Valet helpers: parse a cached series and look up a rate on or before a date.

The app only reads files. Scripts (fetch_riskfree.py, fetch_fx.py) do the HTTP fetch
against the Valet API (no key). Series names and the base URL live in mappings.toml
and are never hardcoded at the call site.
"""
from __future__ import annotations

import json
from pathlib import Path

DEFAULT_VALET_BASE = "https://www.bankofcanada.ca/valet/"


def observations_url(series: str, base: str = DEFAULT_VALET_BASE, start_date: str = "1990-01-01") -> str:
    base = (base or DEFAULT_VALET_BASE).rstrip("/") + "/"
    return f"{base}observations/{series}/json?start_date={start_date}"


def parse_observations(payload: dict, series: str) -> list[tuple[str, float]]:
    """Valet JSON -> sorted (date, value) pairs. Rows with a blank/missing value are skipped."""
    out: list[tuple[str, float]] = []
    for o in payload.get("observations") or []:
        v = (o.get(series) or {}).get("v")
        if v in (None, ""):
            continue
        try:
            out.append((o["d"], float(v)))
        except (TypeError, ValueError, KeyError):
            continue
    out.sort()
    return out


def load_observations(path: Path | None) -> list[tuple[str, float]]:
    if not path or not path.exists():
        return []
    data = json.loads(path.read_text())
    series = data.get("series") or ""
    raw = data.get("observations") or []
    # On-disk format is [[date, value], ...], already parsed by the fetch script.
    if raw and isinstance(raw[0], (list, tuple)) and len(raw[0]) >= 2:
        out = []
        for row in raw:
            try:
                out.append((str(row[0])[:10], float(row[1])))
            except (TypeError, ValueError, IndexError):
                continue
        out.sort()
        return out
    return parse_observations(data, series)


def rate_on_or_before(observations: list[tuple[str, float]], day: str) -> tuple[str, float] | None:
    """Observation on `day`, or the nearest earlier one. None if every observation is after `day`.

    Never interpolates and never takes a later date. Used for FXUSDCAD on an AUM as-of
    date (or the previous business day when the as-of date is a weekend or holiday).
    """
    if not observations or not day:
        return None
    day = day[:10]
    # observations are sorted by date; bisect to the last date <= day.
    lo, hi = 0, len(observations)
    while lo < hi:
        mid = (lo + hi) // 2
        if observations[mid][0] <= day:
            lo = mid + 1
        else:
            hi = mid
    if lo == 0:
        return None
    return observations[lo - 1]


def cad_to_usd(cad: float, as_of: str, observations: list[tuple[str, float]], series: str) -> dict:
    """Convert a CAD AUM to USD. Returns {aum, aumFx} or {error}. Never invents a rate.

    FXUSDCAD (and any BoC USD/CAD series quoted the same way) is Canadian dollars per
    one US dollar, so USD = CAD / rate.
    """
    if not as_of:
        return {"error": "AUM as-of date not published (cannot pick an FX rate)"}
    if not observations:
        return {"error": f"{series or 'FX'} series not downloaded (run scripts/fetch_fx.py)"}
    if not series:
        return {"error": "FX series not set in [fx]"}
    hit = rate_on_or_before(observations, as_of)
    if not hit:
        return {"error": f"no {series} observation on or before {as_of[:10]}"}
    rate_date, rate = hit
    if rate <= 0:
        return {"error": f"{series} rate on {rate_date} is not a positive number"}
    return {
        "aum": cad / rate,
        "aumFx": {
            "converted": True,
            "cad": cad,
            "rate": rate,
            "rateDate": rate_date,
            "asOf": as_of[:10],
            "series": series,
        },
    }
