"""Pull the Cboe Canada ETF screener lists (public search-api/search_v2, same as the website).

etfmarket.cboe.com sits behind an AWS WAF that only answers a real browser, so this step
drives headless Chromium (Playwright): it opens the public screener page once, then asks
the site's own search API for the lists, ~10 requests in total, 1 s apart.

Writes (atomically; a failed pull leaves the previous files in place):
  DATA_DIR/cboe-screener/cboe-canada-etf-screener-options-strategies-<date>.csv
      the list the app ranks (filter in [refresh.cboe] list_filter: CAD, fi_s=11, ju=39)
  DATA_DIR/<[sources].fund_overview_csv>
      every CAD-listed ETF: ticker, name, issuer, asset classes, inception. Used to find
      sub-funds, their issuer (=> which adapter), and the fund-level asset-class fallback.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import time
from pathlib import Path

from app.config import data_dir, data_path, load_config

FIELDS = ["ticker", "label", "provider", "currency", "CAD$3axaum", "usd_aum", "expense_ratio", "creationDate", "isin",
          "nav", "cboeTraded", "allCanadaTickers", "exposure_description"]
FETCH_JS = """async (u) => {
  for (let i = 0; i < 4; i++) {
    try {
      const r = await AwsWafIntegration.fetch(u); const t = await r.text();
      if (r.status == 200 && !t.startsWith('<')) return {s: 200, t};
      if (r.status == 403 || r.status == 404) return {s: r.status, t: t.slice(0, 200)};
    } catch (e) {}
    await new Promise(z => setTimeout(z, 1500 * (i + 1)));
  }
  return {s: -1, t: ''};
}"""


class CboeError(Exception):
    pass


def _cfg() -> dict:
    return load_config()["refresh"]["cboe"]


def _iso(ts) -> str:
    try:
        return dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).date().isoformat()
    except (TypeError, ValueError, OSError):
        return ""


def pull(log=print) -> dict:
    """Fetch both lists. Returns {"list": [...docs], "universe": [...docs], "asset_class": {ticker: "A|B"}}."""
    from playwright.sync_api import sync_playwright  # only the refresh job needs Playwright

    cfg = _cfg()
    base = cfg.get("base_url", "https://etfmarket.cboe.com")
    flds = ",".join(FIELDS)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"],
                                    **({"channel": os.environ["PLAYWRIGHT_CHANNEL"]} if os.environ.get("PLAYWRIGHT_CHANNEL") else {}))
        try:
            page = browser.new_page(user_agent=cfg.get("browser_user_agent") or None)
            page.goto(base + cfg.get("screener_page", "/canada/en/etf-screener"), wait_until="domcontentloaded", timeout=90000)
            page.wait_for_function("() => typeof AwsWafIntegration !== 'undefined'", timeout=60000)
            page.wait_for_timeout(3000)

            def api(path: str) -> dict:
                time.sleep(float(cfg.get("delay_s", 1.0)))
                r = page.evaluate(FETCH_JS, base + "/search-api/" + path)
                if r["s"] != 200:
                    raise CboeError(f"Cboe search API HTTP {r['s']} for {path[:120]}: {r['t'][:120]}")
                d = json.loads(r["t"])
                if "error" in d:
                    raise CboeError(f"Cboe search API error for {path[:120]}: {d['error']}")
                return d["results"]

            def search(flt: str, fields: str) -> list[dict]:
                docs, off = [], 0
                while True:
                    res = api(f"search_v2/_/{flt}/{fields}/usd_aum%20desc/{off}/500")
                    docs += res["docs"]
                    off += 500
                    if len(docs) >= res["count"] or not res["docs"]:
                        return docs

            lst = search(cfg["list_filter"], flds)
            log(f"cboe: options-strategies list {len(lst)} ETFs ({cfg['list_filter']})")
            uni = search(cfg["universe_filter"], flds)
            log(f"cboe: universe {len(uni)} ETFs ({cfg['universe_filter']})")
            ac: dict[str, list[str]] = {}
            for code, label in cfg.get("asset_class_codes", {}).items():
                for d in search(f"ac={code}&{cfg['universe_filter']}", "ticker"):
                    ac.setdefault(d["ticker"], []).append(label)
            log(f"cboe: asset classes for {len(ac)} ETFs")
        finally:
            browser.close()
    if len(lst) < int(cfg.get("min_list_size", 50)):
        raise CboeError(f"options list has only {len(lst)} rows (< min_list_size); keeping the previous file")
    return {"list": lst, "universe": uni, "asset_class": {k: "|".join(sorted(v)) for k, v in ac.items()}}


def _write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    os.replace(tmp, path)


LIST_HEADER = ["rank", "ticker", "fund_name", "issuer", "trading_currency", "aum_cad", "aum_usd", "mer_pct",
               "inception_date", "isin", "nav", "listed_on_cboe_canada", "all_canada_tickers", "exposure_description"]
OVERVIEW_HEADER = ["ticker", "name", "issuer", "asset_classes", "inception_date", "all_canada_tickers", "aum_usd"]


def _list_row(i: int, d: dict) -> list:
    mer = d.get("expense_ratio")
    return [i, d.get("ticker", ""), d.get("label", ""), d.get("provider", ""), d.get("currency", ""), d.get("CAD:aum", ""),
            d.get("usd_aum", ""), "" if mer is None else round(mer * 100, 4), _iso(d.get("creationDate")), d.get("isin", ""),
            d.get("nav", ""), d.get("cboeTraded", ""), ";".join(d.get("allCanadaTickers") or []), d.get("exposure_description", "")]


def write(res: dict, today: str | None = None) -> dict:
    today = today or dt.date.today().isoformat()
    cfg = _cfg()
    out_dir = data_dir() / Path(load_config()["sources"]["cboe_list_glob"]).parent
    lp = out_dir / f"{cfg.get('list_file_prefix', 'cboe-canada-etf-screener-options-strategies')}-{today}.csv"
    _write_csv(lp, LIST_HEADER, [_list_row(i, d) for i, d in enumerate(res["list"], 1)])
    # keep the newest few list files, delete older ones (the app always reads the newest)
    keep = int(cfg.get("keep_list_files", 4))
    olds = sorted(out_dir.glob("*.csv"), key=lambda p: p.stat().st_mtime)
    for p in olds[:-keep] if keep > 0 else []:
        p.unlink(missing_ok=True)
    op = data_path("fund_overview_csv")
    rows = [[d.get("ticker", ""), d.get("label", ""), d.get("provider", ""), res["asset_class"].get(d.get("ticker", ""), ""),
             _iso(d.get("creationDate")), ";".join(d.get("allCanadaTickers") or []), d.get("usd_aum", "")] for d in res["universe"]]
    if op:
        _write_csv(op, OVERVIEW_HEADER, rows)
    return {"list_file": str(lp), "overview_file": str(op), "list": len(res["list"]), "universe": len(res["universe"])}
