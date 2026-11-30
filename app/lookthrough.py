"""Recursive look-through: fund -> sub-funds -> ... -> individual securities.

Adapted (ported to Python) from composeLookthrough in portfolio-x-ray
(src/lib/lookthru/lookthrough.ts): weights multiply down each layer, the same security reached
through several paths merges into one row, and any part of a fund the issuer does not name is
shown as "Other / undisclosed" instead of being estimated.

Every leaf ends up in exactly one bucket:
  security    an individual stock / bond / other security. Each carries asset = stock | nonstock |
              unclassified (decided by the importer, see [asset_class] in the config); only
              stocks count toward the diversification metric
  cash        cash, T-bills, money market, receivables (negative = borrowing / leverage)
  derivative  written options, forwards, futures, swaps
  other       the part of a fund's NAV its holdings list does not cover ("Other / undisclosed")
  unresolved  a sub-fund we have no holdings for, a cycle, or the depth limit — never estimated
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from .config import load_config


@lru_cache(maxsize=1)
def _fund_name_res() -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in load_config()["lookthrough"]["fund_name_patterns"]]


def looks_like_fund(name: str) -> bool:
    return any(p.search(name or "") for p in _fund_name_res())


@dataclass
class Leaf:
    key: str
    name: str
    bucket: str
    weight: float = 0.0
    sector: str = ""
    country: str = ""
    asset: str = ""
    via: list = field(default_factory=list)  # [{"path": "BMAX > TLF", "weight": 0.012}]


def compose(ticker: str, funds: dict, fund_names: dict[str, str], listed: set[str]) -> dict:
    """Look through one fund.

    funds       ticker -> snapshot entry ({"holdings": [...], "asOf", "issuer", "source", "scope", "complete"})
    fund_names  ticker -> display name (Cboe list label)
    listed      every ticker on the Cboe list (anything in here is a fund, even without holdings)
    """
    cfg = load_config()["lookthrough"]
    max_depth = int(cfg["max_depth"])
    tol = float(cfg["rounding_tolerance"])
    leaves: dict[str, Leaf] = {}
    notes: list[str] = []
    used: dict[str, dict] = {}  # funds whose holdings were used: ticker -> provenance

    def add_leaf(key, name, bucket, w, path, sector="", country="", asset=""):
        lk = f"{bucket}:{key}" if bucket != "security" else key
        leaf = leaves.get(lk)
        if leaf is None:
            leaf = leaves[lk] = Leaf(key=key, name=name, bucket=bucket, sector=sector, country=country)
        # Same security via several funds: a definite class beats "unclassified".
        if asset and (not leaf.asset or leaf.asset == "unclassified"):
            leaf.asset = asset
        leaf.weight += w
        leaf.sector = leaf.sector or sector
        leaf.country = leaf.country or country
        leaf.via.append({"path": " > ".join(path), "weight": w})

    def expand(key, name, w, depth, path, kind="security", sector="", country="", asset=""):
        node = {"key": key, "name": name, "weightOfNav": w, "children": []}
        fund = funds.get(key)
        if kind != "security":
            node["bucket"] = kind
            label = {"cash": "Cash & equivalents", "derivative": "Derivatives / options", "other": "Other / undisclosed"}[kind]
            add_leaf(kind.upper(), label, kind, w, path)
            return node
        if fund and key in path:
            node["bucket"] = "unresolved"
            node["reason"] = "cycle"
            add_leaf(key, name, "unresolved", w, path, sector, country)
            notes.append(f"{key} holds itself through {' > '.join(path)}; that slice is left unresolved.")
            return node
        if fund and depth >= max_depth:
            node["bucket"] = "unresolved"
            node["reason"] = "depth limit"
            add_leaf(key, name, "unresolved", w, path, sector, country)
            return node
        if fund:
            used[key] = {k: fund.get(k) for k in ("asOf", "issuer", "source", "scope", "complete")}
            node["fund"] = True
            node["asOf"] = fund.get("asOf")
            node["complete"] = fund.get("complete")
            nxt = path + [key]
            total = 0.0
            for h in fund["holdings"]:
                total += h["weight"]
                child = expand(h["key"], h["name"], w * h["weight"], depth + 1, nxt, h.get("kind", "security"),
                               h.get("sector", ""), h.get("country", ""), h.get("asset", ""))
                child["weightOfParent"] = h["weight"]
                node["children"].append(child)
            gap = 1.0 - total
            if gap > tol:
                add_leaf("OTHER", "Other / undisclosed", "other", w * gap, nxt)
                node["children"].append({"key": "OTHER", "name": "Other / undisclosed", "bucket": "other",
                                         "weightOfParent": gap, "weightOfNav": w * gap, "children": []})
            elif gap < -tol:
                notes.append(f"{key}: published weights add to {total:.1%} of NAV (leverage, shorts or rounding); kept as published.")
            return node
        # A leaf. Is it a fund we cannot open?
        if key in listed or looks_like_fund(name):
            node["bucket"] = "unresolved"
            node["reason"] = "no holdings data for this fund"
            add_leaf(key, name, "unresolved", w, path, sector, country)
            return node
        node["bucket"] = "security"
        node["asset"] = asset or "unclassified"
        add_leaf(key, name, "security", w, path, sector, country, asset or "unclassified")
        return node

    tree = expand(ticker, fund_names.get(ticker, ticker), 1.0, 0, [])
    rows = sorted(leaves.values(), key=lambda l: -l.weight)
    buckets: dict[str, float] = {}
    for l in rows:
        buckets[l.bucket] = buckets.get(l.bucket, 0.0) + l.weight
    sec_all = [l for l in rows if l.bucket == "security"]
    share = {a: sum(l.weight for l in sec_all if l.asset == a) for a in ("stock", "nonstock", "unclassified")}
    # Diversification: 1 / HHI over STOCKS only, re-normalized over the disclosed stock weight.
    stocks = [l for l in sec_all if l.asset == "stock" and l.weight > 0]
    s = sum(l.weight for l in stocks)
    effective_n = (1.0 / sum((l.weight / s) ** 2 for l in stocks)) if s > 0 else None
    secs = [l for l in sec_all if l.weight > 0]
    complete = all(v.get("complete") for v in used.values()) if used else False
    return {
        "ticker": ticker,
        "name": fund_names.get(ticker, ticker),
        "resolved": bool(used) and ticker in used,
        "tree": tree,
        "leaves": [
            {"key": l.key, "name": l.name, "bucket": l.bucket, "weight": l.weight, "sector": l.sector,
             "country": l.country, "asset": l.asset, "via": sorted(l.via, key=lambda v: -abs(v["weight"]))[:20], "paths": len(l.via)}
            for l in rows
        ],
        "buckets": buckets,
        "effectiveN": effective_n,
        "stockCount": len(stocks),
        "securityCount": len(secs),
        "stockShare": share["stock"],
        "nonStockShare": share["nonstock"],
        "unclassifiedShare": share["unclassified"],
        "allComplete": complete,
        "fundsUsed": used,
        "notes": notes,
    }
