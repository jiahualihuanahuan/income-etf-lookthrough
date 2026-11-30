"""Pull the Cboe Canada ETF screener lists (public search-api/search_v2, same as the website).

etfmarket.cboe.com sits behind an AWS WAF that only answers a real browser, so this step
drives headless Chromium (Playwright): it opens the public screener page once, then asks
the site's own search API for the lists, and the per-fund data-api for native AUM.

Writes (atomically; a failed pull leaves the previous files in place):
  DATA_DIR/cboe-screener/cboe-canada-etf-screener-options-strategies-<date>.csv
      the list the app ranks (filter in [refresh.cboe] list_filter: CAD, fi_s=11, ju=39)
  DATA_DIR/<[sources].fund_overview_csv>
      every Canadian-listed ETF share class (CAD and USD), with issuer, asset classes,
      inception, trading/base currency, native AUM and the AUM/NAV as-of date. Used to
      find sub-funds, their issuer (=> which adapter), fund-level asset-class fallback,
      and CAD AUM for FX conversion.

Field mapping for the overview (search_v2 document, plus data-api when the fetch works):

  overview column     search_v2                    data-api/funds/{T}.json          data-api/funds/{T}/daily.json
  -----------------   --------------------------   ------------------------------   -----------------------------
  ticker              ticker                       ticker
  name                label                        label
  share_label                                      shareLabel
  issuer              provider                     provider.label
  issuer_url                                       provider.url
  isin                isin                         isin
  inception_date      creationDate (unix seconds)  creationDate (unix ms)
  expense_ratio       expense_ratio                expenseRatio
  management_fee                                   managementFees
  base_currency                                    baseCurrency
  trading_currency    currency                                                  currency
  aum                                              (unused when snap is present)    snap.aum  (native currency)
  nav                 nav                                                       snap.nav
  nav_aum_as_of                                                                 snap.stamp (unix ms)
  asset_classes       (facet search on ac=)        assetClasses
  share_class                                      shareClass
  traded_on_cboe      cboeTraded                   isTradedOnCBOE
  exposure            exposure_description         exposureDescription
  description                                      description
  source_url          (built)                      (built from ticker)
  all_canada_tickers  allCanadaTickers
  aum_usd             usd_aum   — filled only when daily snap.aum is missing (thin fallback)
  aum_cad             CAD:aum   — filled only when daily snap.aum is missing.
                      Requested as CAD$3axaum; the API returns the key CAD:aum
                      ($3ax is the search API's encoding of a colon).

When daily snap.aum is present, aum_usd and aum_cad are left blank so the loader
treats `aum` as the native figure in trading_currency. A CAD-only row is then
converted to USD at Bank of Canada FXUSDCAD. See app/store.py (load_overview_funds).
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import time
from pathlib import Path
from urllib.parse import quote

from app.config import data_dir, data_path, extra_fund_tickers, load_config

# CAD$3axaum is how search_v2 wants the CAD AUM field in the URL; the JSON key comes
# back as CAD:aum. Same pattern as CAD$3axflow* on the Cboe website.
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
FETCH_MANY_JS = """async (urls) => {
  const one = async (u) => {
    for (let i = 0; i < 4; i++) {
      try {
        const r = await AwsWafIntegration.fetch(u); const t = await r.text();
        if (r.status == 200 && !t.startsWith('<')) return {s: 200, t};
        if (r.status == 403 || r.status == 404) return {s: r.status, t: t.slice(0, 200)};
      } catch (e) {}
      await new Promise(z => setTimeout(z, 1500 * (i + 1)));
    }
    return {s: -1, t: ''};
  };
  return Promise.all(urls.map(one));
}"""


class CboeError(Exception):
    pass


def _cfg() -> dict:
    return load_config()["refresh"]["cboe"]


def _iso(ts) -> str:
    """Unix seconds or milliseconds, or an ISO date string, to YYYY-MM-DD. Blank if unknown."""
    if ts in (None, ""):
        return ""
    if isinstance(ts, str) and len(ts) >= 10 and ts[4] == "-" and ts[7] == "-":
        return ts[:10]
    try:
        v = float(ts)
    except (TypeError, ValueError):
        return ""
    # data-api timestamps are milliseconds; search_v2 creationDate is seconds.
    if v >= 1e12:
        v /= 1000.0
    try:
        return dt.datetime.fromtimestamp(int(v), dt.timezone.utc).date().isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def search_aum_cad(d: dict):
    """CAD AUM on a search_v2 document (key CAD:aum, requested as CAD$3axaum)."""
    v = d.get("CAD:aum")
    if v in (None, ""):
        v = d.get("CAD$3axaum")
    return "" if v in (None, "") else v


def has_fund_detail(detail: dict | None) -> bool:
    if not detail:
        return False
    return bool(detail.get("daily") or detail.get("funds"))


def pull(log=print) -> dict:
    """Fetch both lists and per-fund details.

    Returns {"list", "universe", "asset_class", "details"} where details maps ticker to
    {"funds": dict|None, "daily": dict|None}. A failed detail fetch leaves that ticker
    out of details (the overview row then falls back to search_v2 fields).
    """
    from playwright.sync_api import sync_playwright  # only the refresh job needs Playwright

    cfg = _cfg()
    base = cfg.get("base_url", "https://etfmarket.cboe.com").rstrip("/")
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
            tickers = []
            seen: set[str] = set()
            for d in uni:
                t = d.get("ticker") or ""
                if t and t not in seen:
                    seen.add(t)
                    tickers.append(t)
            for t in extra_fund_tickers():
                if t not in seen:
                    seen.add(t)
                    tickers.append(t)
                    uni.append({"ticker": t})
            details = _fetch_details(page, base, tickers, cfg, log)
        finally:
            browser.close()
    if len(lst) < int(cfg.get("min_list_size", 50)):
        raise CboeError(f"options list has only {len(lst)} rows (< min_list_size); keeping the previous file")
    return {"list": lst, "universe": uni, "asset_class": {k: "|".join(sorted(v)) for k, v in ac.items()},
            "details": details}


def _fetch_details(page, base: str, tickers: list[str], cfg: dict, log) -> dict[str, dict]:
    """funds.json + daily.json for each ticker. Per-ticker failures are skipped, not fatal."""
    delay = float(cfg.get("detail_delay_s", 0.3))
    out: dict[str, dict] = {}
    ok = 0
    for i, t in enumerate(tickers):
        enc = quote(t, safe=".")
        urls = [f"{base}/data-api/funds/{enc}.json", f"{base}/data-api/funds/{enc}/daily.json"]
        try:
            rs = page.evaluate(FETCH_MANY_JS, urls)
        except Exception as e:  # noqa: BLE001 - one ticker must not abort the pull
            log(f"cboe: detail fetch failed for {t}: {e.__class__.__name__}: {e}")
            time.sleep(delay)
            continue
        funds = daily = None
        if rs and len(rs) >= 1 and rs[0].get("s") == 200:
            try:
                funds = json.loads(rs[0]["t"])
            except (TypeError, ValueError, json.JSONDecodeError):
                funds = None
        if rs and len(rs) >= 2 and rs[1].get("s") == 200:
            try:
                daily = json.loads(rs[1]["t"])
            except (TypeError, ValueError, json.JSONDecodeError):
                daily = None
        if funds or daily:
            out[t] = {"funds": funds, "daily": daily}
            ok += 1
        if i % 50 == 0 or i + 1 == len(tickers):
            log(f"cboe: fund details {i + 1}/{len(tickers)} ({ok} ok)")
        time.sleep(delay)
    log(f"cboe: fund details finished: {ok}/{len(tickers)} with funds or daily JSON")
    return out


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
# Rich overview shape (plus aum_usd/aum_cad, filled only as a thin fallback when daily
# snap.aum is missing). The loader already accepted this layout; a thin aum_usd-only
# file from an older refresh is still valid (see load_overview_funds).
OVERVIEW_HEADER = [
    "ticker", "name", "share_label", "issuer", "issuer_url", "isin",
    "inception_date", "expense_ratio", "management_fee",
    "base_currency", "trading_currency", "aum", "nav", "nav_aum_as_of",
    "asset_classes", "share_class", "traded_on_cboe", "exposure", "description",
    "source_url", "all_canada_tickers", "aum_usd", "aum_cad",
]


def _cell(v) -> str:
    if v is None:
        return ""
    if v is True:
        return "True"
    if v is False:
        return "False"
    return v


def _join_tickers(v) -> str:
    if not v:
        return ""
    if isinstance(v, list):
        return ";".join(str(x) for x in v)
    return str(v)


def overview_row(doc: dict, asset_classes: str = "", funds: dict | None = None,
                 daily: dict | None = None, base_url: str = "") -> dict:
    """One overview row from a search_v2 doc plus optional funds/daily payloads. No network."""
    funds = funds or {}
    daily = daily or {}
    snap = daily.get("snap") or {}
    prov = funds.get("provider") if isinstance(funds.get("provider"), dict) else {}
    t = (doc.get("ticker") or funds.get("ticker") or "").strip()
    base = (base_url or "").rstrip("/") or _cfg().get("base_url", "https://etfmarket.cboe.com").rstrip("/")
    ac = ""
    if funds.get("assetClasses"):
        ac = "|".join(str(x) for x in funds["assetClasses"])
    ac = ac or asset_classes or ""
    trading = daily.get("currency") or doc.get("currency") or ""
    native = snap.get("aum") if snap else None
    nav = snap.get("nav") if snap and snap.get("nav") is not None else doc.get("nav")
    row = {k: "" for k in OVERVIEW_HEADER}
    row.update({
        "ticker": t,
        "name": funds.get("label") or doc.get("label") or "",
        "share_label": funds.get("shareLabel") or "",
        "issuer": (prov.get("label") if prov else None) or doc.get("provider") or "",
        "issuer_url": (prov.get("url") if prov else None) or "",
        "isin": funds.get("isin") or doc.get("isin") or "",
        "inception_date": _iso(funds.get("creationDate")) or _iso(doc.get("creationDate")),
        "expense_ratio": funds["expenseRatio"] if funds.get("expenseRatio") is not None else (doc.get("expense_ratio") or ""),
        "management_fee": funds["managementFees"] if funds.get("managementFees") is not None else "",
        "base_currency": funds.get("baseCurrency") or "",
        "trading_currency": trading or "",
        "nav_aum_as_of": _iso(snap.get("stamp")),
        "asset_classes": ac,
        "share_class": funds.get("shareClass") or "",
        "traded_on_cboe": funds["isTradedOnCBOE"] if funds.get("isTradedOnCBOE") is not None else (doc.get("cboeTraded") or ""),
        "exposure": funds.get("exposureDescription") or doc.get("exposure_description") or "",
        "description": funds.get("description") or "",
        "source_url": f"{base}/canada/en/fund/{t}" if t else "",
        "all_canada_tickers": _join_tickers(doc.get("allCanadaTickers")),
    })
    if native not in (None, ""):
        # Native AUM in trading_currency. Leave aum_usd/aum_cad blank so a CAD-only
        # figure is converted at FXUSDCAD rather than losing out to published usd_aum.
        row["aum"] = native
        row["nav"] = "" if nav in (None, "") else nav
    else:
        # Thin fallback, same columns an older refresh wrote: published USD and CAD:aum.
        # load_overview_funds then applies today's rule (published USD wins when both exist).
        row["aum_usd"] = "" if doc.get("usd_aum") in (None, "") else doc.get("usd_aum")
        row["aum_cad"] = search_aum_cad(doc)
        row["nav"] = "" if nav in (None, "") else nav
    return row


def _list_row(i: int, d: dict) -> list:
    mer = d.get("expense_ratio")
    return [i, d.get("ticker", ""), d.get("label", ""), d.get("provider", ""), d.get("currency", ""), search_aum_cad(d),
            d.get("usd_aum", ""), "" if mer is None else round(mer * 100, 4), _iso(d.get("creationDate")), d.get("isin", ""),
            d.get("nav", ""), d.get("cboeTraded", ""), _join_tickers(d.get("allCanadaTickers")), d.get("exposure_description", "")]


def _load_overview(path: Path) -> dict[str, dict]:
    if not path or not path.exists():
        return {}
    out: dict[str, dict] = {}
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        for r in csv.DictReader(fh):
            t = (r.get("ticker") or "").strip()
            if t:
                out[t] = r
    return out


def _row_from_existing(old: dict) -> dict:
    """Keep a previous overview row (do not drop tickers the new pull missed). No invented values."""
    row = {k: "" for k in OVERVIEW_HEADER}
    for k in OVERVIEW_HEADER:
        if k in old and old[k] not in (None, ""):
            row[k] = old[k]
    return row


def details_ok_count(details: dict) -> int:
    return sum(1 for d in (details or {}).values() if has_fund_detail(d))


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
    previous = _load_overview(op) if op else {}
    details = res.get("details") or {}
    n_ok = details_ok_count(details)
    universe = list(res.get("universe") or [])
    info = {"list_file": str(lp), "overview_file": str(op), "list": len(res["list"]),
            "universe": len(universe), "details_ok": n_ok, "overview_kept_previous": False}

    # If almost no per-fund details arrived, keep the previous rich overview rather
    # than replacing it with a thin search_v2-only file (no as-of, no FX conversion).
    min_count = int(cfg.get("min_overview_details", 50))
    min_frac = float(cfg.get("min_overview_details_frac", 0.5))
    # The floor of 50 only applies to a full-size universe; a short fixture (or a
    # tiny first run) uses the fraction alone so a successful 3-fund write is kept.
    if universe and len(universe) >= min_count:
        threshold = max(min_count, int(len(universe) * min_frac))
    elif universe:
        threshold = max(1, int(len(universe) * min_frac))
    else:
        threshold = min_count
    if op and previous and n_ok < threshold:
        info["overview_kept_previous"] = True
        info["overview_rows"] = len(previous)
        return info

    ac_map = res.get("asset_class") or {}
    base = cfg.get("base_url", "https://etfmarket.cboe.com")
    by: dict[str, dict] = {}
    order: list[str] = []
    for d in universe:
        t = (d.get("ticker") or "").strip()
        if not t:
            continue
        det = details.get(t) or {}
        row = overview_row(d, asset_classes=ac_map.get(t, ""), funds=det.get("funds"),
                           daily=det.get("daily"), base_url=base)
        by[t] = row
        order.append(t)
    # Don't drop share classes (or extra funds) that this pull missed but the last file had.
    for t, old in previous.items():
        if t not in by:
            by[t] = _row_from_existing(old)
            order.append(t)
    rows = [[_cell(by[t].get(k, "")) for k in OVERVIEW_HEADER] for t in order if t in by]
    if op:
        _write_csv(op, OVERVIEW_HEADER, rows)
    info["overview_rows"] = len(rows)
    return info


def main(argv=None) -> int:
    """Run only the Cboe list + overview step (no issuer crawl)."""
    import sys
    log = print
    try:
        res = pull(log)
        info = write(res)
        log(f"cboe: wrote {info['list']} list rows -> {info['list_file']}; "
            f"{info.get('overview_rows', info['universe'])} ETFs -> {info['overview_file']}"
            f"{' (kept previous overview)' if info.get('overview_kept_previous') else ''}")
        return 0
    except Exception as e:  # noqa: BLE001
        log(f"cboe: FAILED ({e.__class__.__name__}: {e})")
        return 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
