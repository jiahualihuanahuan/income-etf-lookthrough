"""Sharpe ratio since inception, total return, Canadian 3-month T-bill as the risk-free rate.

Inputs (cached in DATA_DIR by the fetch scripts, never committed):
  prices/<TICKER>.json   {"symbol", "firstTradeDate", "dates": [...], "adjclose": [...]}
                         Yahoo Finance adjusted close = price with distributions reinvested.
  riskfree.json          {"series", "observations": [["YYYY-MM-DD", yield_percent], ...]}
                         Bank of Canada Valet, TB.CDN.90D.MID (daily from 2001-01-02).

Method (parameters from [rankings.performance] in config/mappings.toml):
  1. Sample the adjusted-close series at return_frequency (daily / weekly = last close of each
     ISO week / monthly = last close of each month).
  2. Period return r_t = P_t / P_{t-1} - 1.
  3. Risk-free for that period = T-bill yield observed on/before the period start, converted to
     the period with risk_free_conversion: "compound" = (1 + yield)^(1/periods-per-year) - 1
     (Jenny's choice), or "simple" = yield / periods-per-year.
  4. Sharpe = mean(r - rf) / stdev(r - rf) * sqrt(periods-per-year), sample stdev.

Lookback "inception" = from the first price Yahoo has. If that is before the T-bill series starts,
the window starts at the series start instead, and the result says so.
"""
from __future__ import annotations

import bisect
import json
import math
from datetime import date
from pathlib import Path

PERIODS_PER_YEAR = {"daily": 252, "weekly": 52, "monthly": 12}


def load_riskfree(path: Path | None) -> list[tuple[str, float]]:
    if not path or not path.exists():
        return []
    data = json.loads(path.read_text())
    return [(d, float(v)) for d, v in data.get("observations", [])]


def _sample(dates: list[str], px: list[float], freq: str) -> list[tuple[str, float]]:
    pts = [(d, p) for d, p in zip(dates, px) if p is not None and p > 0]
    if freq == "daily":
        return pts
    out: dict[tuple, tuple[str, float]] = {}
    for d, p in pts:
        y, m, dd = map(int, d.split("-"))
        k = date(y, m, dd).isocalendar()[:2] if freq == "weekly" else (y, m)
        out[k] = (d, p)  # last observation in the bucket wins
    return [out[k] for k in sorted(out)]


def sharpe(prices: dict, rf: list[tuple[str, float]], params: dict) -> dict:
    """Return {"sharpe", "start", "end", "periods", "years", "note"} or {"error": ...}."""
    freq = params.get("return_frequency", "")
    if freq not in PERIODS_PER_YEAR:
        return {"error": "return_frequency not chosen"}
    if not rf:
        return {"error": "risk-free series not downloaded (run scripts/fetch_riskfree.py)"}
    ppy = PERIODS_PER_YEAR[freq]
    conv = params.get("risk_free_conversion", "")
    if conv not in ("simple", "compound"):
        return {"error": "risk_free_conversion not chosen"}
    pts = _sample(prices.get("dates", []), prices.get("adjclose", []), freq)
    note = ""
    rf_start = rf[0][0]
    if pts and pts[0][0] < rf_start:
        pts = [p for p in pts if p[0] >= rf_start]
        note = f"price history starts before the T-bill series ({rf_start}); window starts there"
    if len(pts) < int(params.get("min_periods", 12)) + 1:
        return {"error": f"only {max(len(pts) - 1, 0)} {freq} returns (min {params.get('min_periods', 12)})"}
    rf_dates = [d for d, _ in rf]
    excess = []
    for (d0, p0), (_, p1) in zip(pts, pts[1:]):
        i = bisect.bisect_right(rf_dates, d0) - 1
        y = rf[max(i, 0)][1] / 100.0
        rfp = (1 + y) ** (1 / ppy) - 1 if conv == "compound" else y / ppy
        excess.append(p1 / p0 - 1 - rfp)
    n = len(excess)
    mean = sum(excess) / n
    var = sum((x - mean) ** 2 for x in excess) / (n - 1)
    sd = math.sqrt(var)
    if sd == 0:
        return {"error": "zero volatility"}
    start, end = pts[0][0], pts[-1][0]
    years = (date.fromisoformat(end) - date.fromisoformat(start)).days / 365.25
    return {"sharpe": mean / sd * math.sqrt(ppy), "start": start, "end": end, "periods": n,
            "years": round(years, 2), "note": note}
