#!/usr/bin/env python3
"""Build DATA_DIR/holdings.json — one normalized holdings snapshot for every fund we have data for.

Inputs (all read-only, none committed to git):
  --issuer-dir DIR   folder with one sub-folder per issuer, each with a holdings.csv
                     (the earlier Cboe/issuer crawl, e.g. /workspace/cboe_etfs)
  --curated JSON     optional market-desk-lookthru/v1 holdings.json (covered-call crawl)
  --fund-list CSV    one or more fund lists (Cboe screener CSV) used to recognise sub-funds
                     by ticker or by exact (normalized) name

Per fund the importer keeps ONE source: a source that names its positions beats one that is
mostly an "Other holdings" lump, complete holdings beat top-N lists, then the newest as-of wins. Every fund records issuer, source URL, as-of date and scope so the UI can show
where the numbers came from.

Weights are stored as fractions of NAV (0.05 = 5%). Negative weights (borrowing, written
options) are kept as published.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import data_dir, data_path, load_config  # noqa: E402
from app.lookthrough import looks_like_fund  # noqa: E402
from app.normalize import asset_of, aliases, classify, name_key, name_overrides, norm_name, split_ticker  # noqa: E402

csv.field_size_limit(10**9)

FULL_HINTS = re.compile(r"full|complete|all \d+ rows|daily holdings", re.I)


def parse_date(s: str) -> str:
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%b %d, %Y", "%B %d, %Y", "%Y-%m-%dT%H:%M:%S", "%m/%d/%Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(s[:30], fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def num(s) -> float | None:
    if s is None:
        return None
    s = str(s).replace(",", "").replace("%", "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def read_fund_lists(paths: list[Path]) -> tuple[set[str], dict[str, str]]:
    """Fund tickers + exact normalized-label -> ticker (CAD listing preferred over .U)."""
    tickers: set[str] = set()
    by_label: dict[str, str] = {}
    for p in paths:
        with open(p, newline="", encoding="utf-8", errors="replace") as fh:
            for r in csv.DictReader(fh):
                raw = r.get("ticker") or r.get("symbol") or r.get("Ticker") or ""
                t, _ = split_ticker(raw)
                if not t:
                    continue
                tickers.add(t)
                label = norm_name(r.get("fund_name") or r.get("label") or r.get("name") or r.get("Name") or "")
                if label and (label not in by_label or by_label[label].endswith(".U")):
                    by_label[label] = t
    return tickers, by_label


def iter_issuer_rows(issuer_dir: Path, report: dict):
    """Yield (fund, row-dict, issuer folder) for every usable row in <issuer>/holdings.csv."""
    cfg = load_config()["importer"]
    units = cfg.get("weight_units", {})
    skips = cfg.get("skip_rows", {})
    unders = cfg.get("underlying_sections", {})
    skip_names = [re.compile(p, re.I) for p in cfg.get("skip_name_patterns", [])]
    for f in sorted(issuer_dir.glob("*/holdings.csv")):
        issuer = f.parent.name
        with open(f, newline="", encoding="utf-8", errors="replace") as fh:
            reader = csv.DictReader(fh)
            cols = reader.fieldnames or []
            if "weight_pct" in cols:
                wcol, scale = "weight_pct", 0.01
            elif "weight" in cols and issuer in units:
                wcol, scale = "weight", 0.01 if units[issuer] == "percent" else 1.0
            else:
                rows = sum(1 for _ in reader)
                if rows:
                    report["skipped_issuers"][issuer] = f"no weight_pct column and no [importer.weight_units] entry ({rows} rows)"
                continue
            skip = skips.get(issuer)
            skip_re = re.compile(skip[1]) if skip else None
            under = unders.get(issuer)
            under_re = re.compile(under[1]) if under else None
            # iShares appends the underlying fund's holdings after a repeated header row
            # (asset_class == "Asset Class"). Track that per fund.
            section: dict[str, int] = defaultdict(int)
            for r in reader:
                fund, _ = split_ticker(r.get("etf_ticker", ""))
                if not fund:
                    continue
                if (r.get("asset_class") or "").strip() == "Asset Class":
                    section[fund] += 1
                    continue
                if skip_re and skip_re.search(r.get(skip[0]) or ""):
                    continue
                if any(p.search((r.get("holding_name") or "").strip()) for p in skip_names):
                    continue
                w = num(r.get(wcol))
                if w is None:
                    continue
                sec = 1 if (under_re and under_re.search(r.get(under[0]) or "")) else section[fund]
                yield fund, issuer, sec, {
                    "raw_ticker": (r.get("holding_ticker") or "").strip(),
                    "name": (r.get("holding_name") or "").strip(),
                    "weight": w * scale,
                    "sector": (r.get("sector") or r.get("gics_sector") or r.get("segment") or "").strip(),
                    "country": (r.get("country") or r.get("location") or "").strip(),
                    "asset_class": (r.get("asset_class") or r.get("security_type") or "").strip(),
                    "coupon_or_maturity": bool((r.get("coupon") or "").strip() not in ("", "0", "0.0")
                                               or (r.get("maturity_date") or r.get("maturity") or "").strip()),
                    "as_of": parse_date(r.get("as_of", "")),
                    "scope": (r.get("scope") or r.get("list_type") or r.get("holdings_type") or "").strip(),
                    "source_url": (r.get("source_url") or "").strip(),
                }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--issuer-dir", type=Path, required=True)
    ap.add_argument("--curated", type=Path, action="append", default=[])
    ap.add_argument("--fund-list", type=Path, action="append", default=[])
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--overview", type=Path, default=None,
                    help="Cboe fund_overview.csv (asset_classes per fund, for the stock/non-stock fallback); "
                         "default: [sources].fund_overview_csv in DATA_DIR")
    args = ap.parse_args()

    report: dict = {"skipped_issuers": {}, "underlying": {}, "wrapper_trimmed": []}
    icfg = load_config()["importer"]
    min_under = float(icfg.get("underlying_min_weight", 0.95))
    complete_issuers = set(icfg.get("complete_issuers", []))
    wrap = icfg.get("wrapper", {})
    fund_tickers, fund_by_label = read_fund_lists(args.fund_list)
    # Fund-level asset classes ("Equity", "Fixed Income", "Equity|Fixed Income", ...) per fund ticker.
    fund_assets: dict[str, str] = {}
    ov = args.overview or data_path("fund_overview_csv")
    if ov and ov.exists():
        with open(ov, newline="", encoding="utf-8", errors="replace") as fh:
            for r in csv.DictReader(fh):
                t, _ = split_ticker(r.get("ticker", ""))
                if t:
                    fund_assets[t] = r.get("asset_classes", "")
    else:
        print(f"warning: no fund overview at {ov}; fund-level asset-class fallback disabled")
    asset_why: Counter = Counter()

    # ---- 1. collect candidate holdings per fund, per source ---------------------------------
    cands: dict[str, list[dict]] = defaultdict(list)
    blocks: dict[tuple, dict] = {}
    for fund, issuer, section, row in iter_issuer_rows(args.issuer_dir, report):
        key = (fund, issuer, section)
        b = blocks.get(key)
        if b is None:
            b = blocks[key] = {"fund": fund, "issuer": issuer, "section": section, "rows": [], "asOf": "", "scope": "", "source": ""}
        b["rows"].append(row)
        b["asOf"] = max(b["asOf"], row["as_of"])
        b["scope"] = b["scope"] or row["scope"]
        b["source"] = b["source"] or row["source_url"]

    for (fund, issuer, section), b in blocks.items():
        if section == 0:
            cands[fund].append(b)
            continue
        # iShares sub-block: holdings of the single underlying fund in the main block.
        main = blocks.get((fund, issuer, 0))
        big = [r for r in (main["rows"] if main else []) if r["weight"] >= min_under and r["raw_ticker"]]
        if len(big) == 1:
            under, _ = split_ticker(big[0]["raw_ticker"])
            nb = dict(b, fund=under, own=False, scope=f"underlying of {fund} (from {fund}'s {issuer} holdings file)")
            cands[under].append(nb)
            report["underlying"][under] = fund

    for path in args.curated:
        data = json.loads(path.read_text())
        for sym, f in data.get("funds", {}).items():
            fund, _ = split_ticker(sym)
            rows = [
                {
                    "raw_ticker": h.get("symbol", ""), "name": h.get("name", ""), "weight": float(h.get("weight") or 0),
                    "sector": h.get("sector", ""), "country": h.get("country", ""), "asset_class": "",
                }
                for h in f.get("holdings", [])
            ]
            cands[fund].append({
                "fund": fund, "issuer": f.get("issuer", ""), "rows": rows, "asOf": f.get("asOf", ""),
                "scope": f.get("scope", ""), "source": f.get("source", ""),
            })

    # ---- 2. pick one source per fund ----------------------------------------------------------
    def is_full(b) -> bool:
        scope = b["scope"] or ""
        if re.search(r"\btop\b", scope, re.I):
            return False
        return bool(FULL_HINTS.search(scope)) or b["issuer"] in complete_issuers

    def mostly_other(b) -> bool:
        """True when >= 50% of the weight is an "Other holdings" lump (e.g. a crawl that could not
        match tickers). Such a copy loses to any source that names the positions."""
        tot = sum(abs(r["weight"]) for r in b["rows"]) or 1.0
        oth = sum(abs(r["weight"]) for r in b["rows"]
                  if classify(r["name"], r["raw_ticker"], r.get("asset_class", ""), r.get("sector", "")) == "other")
        return oth / tot >= 0.5

    def rank(b):
        # names its positions beats an "Other" lump, complete beats top-N, the fund's own file beats a
        # copy inside another fund's file, then newest as-of, then more rows.
        return (not mostly_other(b), is_full(b), b.get("own", True), b["asOf"] or "", len(b["rows"]))

    chosen = {f: max(bs, key=rank) for f, bs in cands.items()}

    # ---- 3. global facts for ticker resolution -------------------------------------------------
    alias = aliases()
    overrides = name_overrides()
    # Underlying (often US-listed) funds captured from a parent's file, e.g. VTI, ITOT, IVV.
    underlying_funds = {f for f, b in chosen.items() if not b.get("own", True)}
    known_funds = fund_tickers | set(chosen)
    canadian_funds = known_funds - underlying_funds
    fund_label_of = {v: k for k, v in fund_by_label.items()}
    market_seen: dict[str, set] = defaultdict(set)
    # names seen per (ticker, market), to settle bare tickers like "BMO" (TSX bank vs NYSE listing)
    names_by_market: dict[tuple, set] = defaultdict(set)
    name_to_key: dict[str, Counter] = defaultdict(Counter)
    for b in chosen.values():
        for r in b["rows"]:
            t, m = split_ticker(r["raw_ticker"])
            if not t:
                continue
            if m is None and r["country"]:
                m = "CA" if r["country"].lower() in ("canada", "ca") else "US" if r["country"].lower() in ("united states", "us", "usa") else "XX"
            if m:
                market_seen[t].add(m)
                names_by_market[(t, m)].add(norm_name(r["name"]))

    def same_name(name: str, seen: set | None) -> bool:
        """Exact normalized match, or one is a prefix of the other (issuers truncate long names)."""
        if not seen:
            return False
        n = norm_name(name)
        if n in seen:
            return True
        return len(n) >= 12 and any(len(x) >= 12 and (x.startswith(n) or n.startswith(x)) for x in seen)

    def key_for(r) -> tuple[str, str]:
        """Canonical key + how it was resolved ('ticker' | 'name-map' | 'fund-name' | 'name-index' | 'name')."""
        t, m = split_ticker(r["raw_ticker"])
        how = "ticker"
        if not t:
            # "Global X Nasdaq 100 Covered Call ETF (Canada) (QQCC)" -> QQCC when QQCC is a known fund
            par = re.findall(r"\(([A-Z][A-Z0-9.]{1,7})\)", r["name"] or "")
            if par:
                p0 = split_ticker(par[-1])[0]
                p0 = p0[:-2] if p0.endswith(".U") and p0 not in known_funds else p0
                if p0 in known_funds:
                    t, how = p0, "name-ticker"
        t = alias.get(t, t)
        if not t or not re.search(r"[A-Z]", t) or len(t) > 12:
            nk = name_key(r["name"])
            nn = norm_name(r["name"])
            if nk in overrides:
                t, how = overrides[nk], "name-map"
            elif nn in fund_by_label:
                t, how = fund_by_label[nn], "fund-name"
            elif nn and name_to_key.get(nn) and len(name_to_key[nn]) == 1:
                return next(iter(name_to_key[nn])), "name-index"
            else:
                return ("NAME:" + nn) if nn else "NAME:?", "name"
            m = None
        c = (r.get("country") or "").strip().lower()
        if m is None and c:
            m = "CA" if c in ("canada", "ca") else "US" if c in ("united states", "us", "usa", "u.s.") else "FOREIGN"
        # A ticker that is also a Canadian ETF ticker is only treated as that fund when the row is
        # not marked foreign AND it was resolved from a fund name, or its name looks like a fund.
        # (US stocks DLR, HCA, HUM, TECH... share tickers with Canadian ETFs.)
        if t in underlying_funds and t not in fund_tickers and m != "FOREIGN" and looks_like_fund(r["name"]):
            return t, how
        if t in canadian_funds and m not in ("US", "FOREIGN"):
            if how in ("fund-name", "name-ticker", "name-map") or looks_like_fund(r["name"]) \
                    or norm_name(r["name"]) == fund_label_of.get(t):
                return t, how
        if m is None:
            if market_seen.get(t) == {"CA"}:
                m = "CA"
            elif same_name(r["name"], names_by_market.get((t, "CA"))):
                m = "CA"
        if m == "CA":
            return t + ".TO", how
        # A security whose ticker equals a fund ticker (Canadian ETF or captured underlying fund):
        # keep the keys disjoint so the stock is never "expanded" as that fund.
        if t in known_funds:
            return t + (".INTL" if m == "FOREIGN" else ".US"), how
        return t, how

    # name index from rows that carry both a ticker and a name (used for name-only rows)
    for b in chosen.values():
        for r in b["rows"]:
            if r["raw_ticker"] and r["name"]:
                t, m = split_ticker(r["raw_ticker"])
                if t and re.search(r"[A-Z]", t) and len(t) <= 12:
                    name_to_key[norm_name(r["name"])][key_for(r)[0]] += 1

    # ---- 4. write ------------------------------------------------------------------------------
    out_funds = {}
    how_count: Counter = Counter()
    for fund, b in sorted(chosen.items()):
        merged: dict[str, dict] = {}
        for r in b["rows"]:
            kind = classify(r["name"], r["raw_ticker"], r.get("asset_class", ""), r.get("sector", ""))
            if kind == "security":
                k, how = key_for(r)
            else:
                k, how = kind.upper(), kind
            how_count[how] += 1
            h = merged.get(k)
            if h:
                h["weight"] += r["weight"]
                continue
            merged[k] = {
                "key": k, "name": r["name"] or r["raw_ticker"], "weight": r["weight"], "kind": kind,
                "sector": r.get("sector", ""), "country": r.get("country", ""), "resolved_by": how,
            }
            if kind == "security":
                asset, why = asset_of(r["name"], r.get("asset_class", ""), r.get("coupon_or_maturity", False),
                                      fund_assets.get(fund, ""))
                merged[k]["asset"], merged[k]["asset_by"] = asset, why
                asset_why[(asset, why)] += 1
        holdings = sorted(merged.values(), key=lambda h: -h["weight"])
        sec_sum = sum(h["weight"] for h in holdings if h["kind"] == "security")
        wrappers = [h for h in holdings if h["key"] in known_funds and h["key"] != fund
                    and h["weight"] >= float(wrap.get("wrapper_min_weight", 0.9))]
        if b["issuer"] in wrap.get("issuers", []) and sec_sum > float(wrap.get("max_weight_sum", 1.2)) and len(wrappers) == 1:
            dropped = [h for h in holdings if h["kind"] == "security" and h is not wrappers[0]]
            holdings = [h for h in holdings if h["kind"] != "security" or h is wrappers[0]]
            report["wrapper_trimmed"].append(f"{fund}: kept {wrappers[0]['key']}, dropped {len(dropped)} issuer look-through rows")
        for h in holdings:
            h["weight"] = round(h["weight"], 8)
        out_funds[fund] = {
            "asOf": b["asOf"], "issuer": b["issuer"], "source": b["source"], "scope": b["scope"],
            "complete": is_full(b), "holdings": holdings,
        }

    out = args.out or (data_dir() / load_config()["sources"]["holdings_snapshot"])
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "format": "etf-lookthrough/holdings-v1",
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "inputs": [str(args.issuer_dir), *map(str, args.curated)],
        "funds": out_funds,
    }
    out.write_text(json.dumps(payload, separators=(",", ":")))
    print(f"wrote {out}: {len(out_funds)} funds")
    print("holding resolution:", dict(how_count))
    print("asset class (security rows):", {f"{a} via {w}": n for (a, w), n in sorted(asset_why.items())})
    for k, v in report["skipped_issuers"].items():
        print(f"skipped issuer {k}: {v}")
    for line in report["wrapper_trimmed"]:
        print("wrapper:", line)
    if report["underlying"]:
        print(f"underlying funds captured from parent files: {len(report['underlying'])}")


if __name__ == "__main__":
    main()
