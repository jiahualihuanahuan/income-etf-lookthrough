#!/usr/bin/env python3
"""Cache daily adjusted-close history (total return, distributions reinvested) for every ETF on the Cboe list (screener plus [extra_funds]).

Source: Yahoo Finance chart API (free, unofficial, no key). Tries TICKER.TO, then TICKER.NE
(Cboe Canada listings). "XUS.U" becomes "XUS-U.TO". Files go to DATA_DIR/prices/<TICKER>.json;
existing files younger than --max-age-hours are skipped, so re-running only refreshes stale ones.

  python3 scripts/fetch_prices.py               # whole Cboe list (screener + extra_funds)
  python3 scripts/fetch_prices.py XIU BMAX      # just these
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import data_path  # noqa: E402
from app.store import load_cboe_list  # noqa: E402

UA = "Mozilla/5.0"  # Yahoo answers 429 to many longer/custom user agents; this plain one works


def yahoo_symbols(ticker: str) -> list[str]:
    base = ticker.replace(".", "-")
    return [f"{base}.TO", f"{base}.NE"]


def fetch(sym: str) -> dict | None:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1=0&period2=9999999999&interval=1d&events=div%2Csplit"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=30) as r:
            data = json.load(r)
    except Exception:
        return None
    res = (data.get("chart", {}).get("result") or [None])[0]
    if not res or not res.get("timestamp"):
        return None
    adj = ((res.get("indicators", {}).get("adjclose") or [{}])[0]).get("adjclose")
    if not adj:
        return None
    dates = [datetime.fromtimestamp(t, tz=timezone.utc).date().isoformat() for t in res["timestamp"]]
    meta = res.get("meta", {})
    first = meta.get("firstTradeDate")
    return {
        "symbol": sym, "currency": meta.get("currency"), "source": "Yahoo Finance chart API (adjclose)",
        "firstTradeDate": datetime.fromtimestamp(first, tz=timezone.utc).date().isoformat() if first else dates[0],
        "fetched": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dates": dates, "adjclose": [round(x, 6) if x is not None else None for x in adj],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("tickers", nargs="*")
    ap.add_argument("--max-age-hours", type=float, default=20)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    tickers = args.tickers or [r["ticker"] for r in load_cboe_list()[0]]
    outdir = data_path("prices_dir")
    outdir.mkdir(parents=True, exist_ok=True)
    ok = miss = skip = 0

    def one(t: str):
        f = outdir / f"{t}.json"
        if f.exists() and time.time() - f.stat().st_mtime < args.max_age_hours * 3600:
            return "skip"
        for sym in yahoo_symbols(t):
            d = fetch(sym)
            time.sleep(0.25)
            if d:
                tmp = f.with_suffix(".tmp")
                tmp.write_text(json.dumps(d, separators=(",", ":")))
                tmp.replace(f)   # atomic: a crash never leaves a half-written file
                return "ok"
        return "miss"

    with ThreadPoolExecutor(args.workers) as ex:
        for t, r in zip(tickers, ex.map(one, tickers)):
            if r == "ok":
                ok += 1
            elif r == "skip":
                skip += 1
            else:
                miss += 1
                print("no price history:", t)
    print(f"prices: {ok} fetched, {skip} fresh, {miss} not found")


if __name__ == "__main__":
    main()
