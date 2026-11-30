"""Ticker / name normalization and holding classification.

Issuers write the same security many ways ("BNS CN EQUITY", "BNS.TO", "BNS", "XTSE:BDIV").
Everything is reduced to one canonical key so a stock held through several funds merges
into a single row:

  * Canadian listings -> "TICKER.TO" style key (e.g. "BNS.TO")
  * US / other        -> bare ticker ("AAPL")
  * no ticker at all  -> "NAME:<normalized name>"

Rules (exchange-suffix lists, aliases, name->ticker overrides, cash/derivative patterns) come
from config/mappings.toml.
"""
from __future__ import annotations

import re
from functools import lru_cache

from .config import load_config

_WS = re.compile(r"\s+")
_CORP_WORDS = re.compile(
    r"\b(inc|incorporated|corp|corporation|co|company|ltd|limited|plc|sa|ag|nv|se|the|class [a-z]|cl [a-z]|"
    r"com|common|shs|shares|ord|reg|adr|new)\b"
)


def norm_name(name: str) -> str:
    """Lower-case, strip punctuation and corporate suffixes: 'Apple Inc.' == 'APPLE INC' == 'apple'."""
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = _CORP_WORDS.sub(" ", s)
    return _WS.sub(" ", s).strip()


def name_key(name: str) -> str:
    """Looser key for the [names] mapping: lower-case + collapsed whitespace only."""
    return _WS.sub(" ", (name or "").lower()).strip()


@lru_cache(maxsize=1)
def _suffixes() -> tuple[set[str], set[str]]:
    t = load_config()["tickers"]
    return set(t["canadian_suffixes"]), set(t["us_suffixes"])


def split_ticker(raw: str) -> tuple[str, str | None]:
    """Return (bare_ticker, market) where market is 'CA', 'US' or None (unknown).

    'BNS CN EQUITY' -> ('BNS','CA'); 'RY.TO' -> ('RY','CA'); 'XTSE:BDIV' -> ('BDIV','CA');
    'AAPL US' -> ('AAPL','US'); 'XUS.U' -> ('XUS.U', None) (Canadian USD class, kept as-is).
    """
    ca, us = _suffixes()
    s = (raw or "").strip().upper()
    if not s:
        return "", None
    market = None
    if s.startswith("XTSE:") or s.startswith("XTSX:") or s.startswith("NEOE:") or s.startswith("XNEO:"):
        s, market = s.split(":", 1)[1], "CA"
    s = re.sub(r"\s+(EQUITY|EQUITIES)$", "", s)
    parts = s.split()
    if len(parts) == 2 and parts[1] in ca | us:
        s, market = parts[0], ("CA" if parts[1] in ca else "US")
    m = re.match(r"^(.+)\.(TO|NE|V|CN)$", s)
    if m:
        s, market = m.group(1), "CA"
    s = s.replace("/", ".")
    return s, market


def aliases() -> dict[str, str]:
    return {k.upper(): v.upper() for k, v in load_config()["tickers"].get("aliases", {}).items()}


def name_overrides() -> dict[str, str]:
    return {name_key(k): v.upper() for k, v in load_config().get("names", {}).items()}


@lru_cache(maxsize=1)
def _other_patterns() -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in load_config()["lookthrough"].get("other_patterns", [])]


@lru_cache(maxsize=1)
def _patterns() -> tuple[list[re.Pattern], list[re.Pattern], set[str], set[str]]:
    lt = load_config()["lookthrough"]
    cash = [re.compile(p, re.I) for p in lt["cash_patterns"]]
    deriv = [re.compile(p, re.I) for p in lt["derivative_patterns"]]
    return cash, deriv, {a.lower() for a in lt["cash_asset_classes"]}, {a.lower() for a in lt["derivative_asset_classes"]}


def classify(name: str, ticker: str = "", asset_class: str = "", sector: str = "") -> str:
    """'cash', 'derivative', 'other' or 'security' for a holding row (a security may still turn out to be a fund)."""
    cash, deriv, cash_ac, deriv_ac = _patterns()
    if (ticker or "").strip().upper() == "OTHER" or any(p.search((name or "").strip()) for p in _other_patterns()):
        return "other"
    ac = (asset_class or "").strip().lower()
    if ac in deriv_ac:
        return "derivative"
    if ac in cash_ac:
        return "cash"
    label = (name or ticker or "").strip()
    if (sector or "").lower().startswith("cash"):
        return "cash"
    if any(p.search(label) for p in deriv):
        return "derivative"
    if any(p.search(label) for p in cash):
        return "cash"
    if (ticker or "").upper() in {"CASH", "USD", "CAD", "OPTIONS"}:
        return "derivative" if ticker.upper() == "OPTIONS" else "cash"
    return "security"


@lru_cache(maxsize=1)
def _asset_rules():
    a = load_config()["asset_class"]
    comp = lambda xs: [re.compile(x, re.I) for x in xs]  # noqa: E731
    return (comp(a["stock_classes"]), comp(a["non_stock_classes"]), comp(a["non_stock_name_patterns"]),
            {x.lower() for x in a["fund_level_stock"]}, {x.lower() for x in a["fund_level_non_stock"]})


def asset_of(name: str, asset_class: str = "", has_coupon_or_maturity: bool = False,
             fund_asset_classes: str = "") -> tuple[str, str]:
    """Classify a security as 'stock', 'nonstock' or 'unclassified' and say why.

    Order (config [asset_class]): issuer column -> coupon/maturity -> name pattern -> holding fund's
    overall asset class (only when it is a single class). Never defaults to 'stock'."""
    stock_c, non_c, non_name, fund_stock, fund_non = _asset_rules()
    ac = (asset_class or "").strip()
    if ac:
        if any(p.search(ac) for p in non_c):
            return "nonstock", "issuer asset class"
        if any(p.search(ac) for p in stock_c):
            return "stock", "issuer asset class"
    if has_coupon_or_maturity:
        return "nonstock", "coupon/maturity"
    if any(p.search(name or "") for p in non_name):
        return "nonstock", "name pattern"
    classes = {c.strip().lower() for c in (fund_asset_classes or "").split("|") if c.strip()}
    if len(classes) == 1:
        c = next(iter(classes))
        if c in fund_stock:
            return "stock", "fund asset class"
        if c in fund_non:
            return "nonstock", "fund asset class"
    return "unclassified", "no asset class"
