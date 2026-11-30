"""Share-class grouping: one row per fund on the main lists, other unit classes nested under it.

Canadian ETFs often list several unit classes of ONE fund: ZWB + ZWB.T (T = target cash-flow units),
HHL + HHL.B (B = unhedged), CUDC + CUDC.F (F = hedged), XXX.U (USD units). Every rule for how those
classes are grouped lives in the [share_classes] section of config/mappings.toml:

  enabled        true/false. false = old behaviour, one row per listed ticker.
  suffixes       a listed ticker "<ROOT>.<SUFFIX>" with SUFFIX in this list is a class of ROOT.
  [share_classes.overrides]   "CLASS" = "FAMILY KEY" — put a ticker into a family the suffix rule
                 would not find (e.g. a hedged twin with its own ticker). Wins over the suffix rule.
  standalone     tickers that are never grouped, even though they look like "<ROOT>.<SUFFIX>".
  [share_classes.main]        "FAMILY KEY" = "TICKER" — the ticker shown on the grouped row.

The family key is the ROOT (for ZWB.T: "ZWB"). The grouped row's main ticker is:
  1. [share_classes.main][key], when set;
  2. otherwise the plain ROOT ticker, when it is itself listed;
  3. otherwise main_ticker_rule (UNDECIDED — see mappings.toml). Needed only for a family of 2+
     listed classes with no plain root ticker.

What the grouped row shows for each metric is also UNDECIDED and must be set explicitly:
  group_aum, group_sharpe, group_diversification.

Nothing is guessed. When grouping needs a rule that is not set, ShareClassConfigError is raised with
a message naming the missing key and the families that need it; the API shows it on each list.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Allowed values for the undecided keys. Each is implemented below so that, once a value is chosen
# in mappings.toml, no code change is needed.
MAIN_RULES = {
    "largest_aum":      "the class with the largest AUM",
    "longest_history":  "the class with the earliest inception date",
    "suffix_order":     "the first class in main_suffix_order (e.g. [\"F\", \"B\", \"U\"])",
    "explicit_only":    "no automatic choice: every such family must be listed in [share_classes.main]",
}
AUM_RULES = {
    "sum":  "sum of the AUM of every listed class (fund-level AUM)",
    "main": "the main ticker's own AUM",
}
METRIC_RULES = {
    "main":            "the main ticker's own value",
    "largest_aum":     "the value of the class with the largest AUM",
    "longest_history": "the value of the class with the earliest inception (most years of data)",
    "best":            "the best value among the classes",
}


class ShareClassConfigError(ValueError):
    """A grouping rule needed for the current data is missing or invalid in [share_classes]."""


@dataclass
class Family:
    key: str                       # family key (the ROOT ticker, or an override's target)
    members: list[str] = field(default_factory=list)
    main: str = ""
    main_reason: str = ""


def settings(cfg: dict) -> dict:
    return cfg.get("share_classes", {}) or {}


def enabled(cfg: dict) -> bool:
    return bool(settings(cfg).get("enabled", False))


def family_key(ticker: str, sc: dict) -> str:
    """Family key for one listed ticker (overrides > standalone > suffix rule > itself)."""
    t = ticker.upper()
    overrides = {k.upper(): v.upper() for k, v in (sc.get("overrides") or {}).items()}
    if t in overrides:
        return overrides[t]
    if t in {x.upper() for x in sc.get("standalone", [])}:
        return t
    sfx = sc.get("suffixes") or []
    if sfx:
        m = re.match(rf"^(.+)\.({'|'.join(re.escape(s.upper()) for s in sfx)})$", t)
        if m:
            return m.group(1)
    return t


def build_families(tickers: list[str], sc: dict) -> dict[str, Family]:
    """Group listed tickers into families. Order of members follows the input order."""
    fams: dict[str, Family] = {}
    for t in tickers:
        k = family_key(t, sc)
        fams.setdefault(k, Family(key=k)).members.append(t)
    return fams


def _aum(row: dict, col: str) -> float:
    v = row.get(col)
    return v if isinstance(v, (int, float)) else float("-inf")


def _inception(row: dict) -> str:
    return row.get("inception") or row.get("firstPrice") or "9999"


def choose_mains(fams: dict[str, Family], rows: dict[str, dict], sc: dict, aum_col: str) -> None:
    """Set Family.main for every family, or raise ShareClassConfigError naming what is missing."""
    explicit = {k.upper(): v.upper() for k, v in (sc.get("main") or {}).items()}
    need_rule: list[Family] = []
    for f in fams.values():
        if f.key in explicit:
            if explicit[f.key] not in f.members:
                raise ShareClassConfigError(
                    f"[share_classes.main] {f.key} = {explicit[f.key]!r}, but that ticker is not a listed class of "
                    f"this family (listed: {', '.join(f.members)}).")
            f.main, f.main_reason = explicit[f.key], "set in [share_classes.main]"
        elif len(f.members) == 1:
            f.main, f.main_reason = f.members[0], "only listed class"
        elif f.key in f.members:
            f.main, f.main_reason = f.key, "plain base ticker"
        else:
            need_rule.append(f)
    if not need_rule:
        return
    rule = sc.get("main_ticker_rule")
    names = "; ".join(f"{f.key}: {', '.join(f.members)}" for f in need_rule)
    if not rule:
        raise ShareClassConfigError(
            "[share_classes] main_ticker_rule is not set, and these families have no plain base ticker: "
            f"{names}. Set main_ticker_rule to one of {sorted(MAIN_RULES)} or name each one in [share_classes.main].")
    if rule not in MAIN_RULES:
        raise ShareClassConfigError(f"[share_classes] main_ticker_rule = {rule!r}; allowed: {sorted(MAIN_RULES)}")
    if rule == "explicit_only":
        raise ShareClassConfigError(
            f"[share_classes] main_ticker_rule = 'explicit_only' and these families are not in [share_classes.main]: {names}")
    order = [s.upper() for s in sc.get("main_suffix_order", [])]
    if rule == "suffix_order" and not order:
        raise ShareClassConfigError("[share_classes] main_ticker_rule = 'suffix_order' needs main_suffix_order, e.g. [\"F\", \"B\", \"U\"]")
    for f in need_rule:
        if rule == "largest_aum":
            if all(rows[t].get(aum_col) is None for t in f.members):
                raise ShareClassConfigError(
                    f"[share_classes] main_ticker_rule = 'largest_aum' but none of {', '.join(f.members)} "
                    f"(family {f.key}) has an AUM. Set [share_classes.main] for this family.")
            f.main = max(f.members, key=lambda t: _aum(rows[t], aum_col))
        elif rule == "longest_history":
            if all(not (rows[t].get("inception") or rows[t].get("firstPrice")) for t in f.members):
                raise ShareClassConfigError(
                    f"[share_classes] main_ticker_rule = 'longest_history' but none of {', '.join(f.members)} "
                    f"(family {f.key}) has an inception date. Set [share_classes.main] for this family.")
            f.main = min(f.members, key=lambda t: _inception(rows[t]))
        else:  # suffix_order
            rank = {s: i for i, s in enumerate(order)}
            f.main = min(f.members, key=lambda t: rank.get(t.rsplit(".", 1)[-1] if "." in t else "", len(order)))
        f.main_reason = f"main_ticker_rule = {rule}"


def _rule(sc: dict, key: str, allowed: dict, fams: dict[str, Family]) -> str:
    v = sc.get(key)
    if not v:
        multi = [f.key for f in fams.values() if len(f.members) > 1]
        raise ShareClassConfigError(
            f"[share_classes] {key} is not set; it decides what a grouped row shows for {len(multi)} families with "
            f"several classes (e.g. {', '.join(multi[:5])}). Set it to one of {sorted(allowed)}.")
    if v not in allowed:
        raise ShareClassConfigError(f"[share_classes] {key} = {v!r}; allowed: {sorted(allowed)}")
    return v


def _pick(members: list[dict], main: dict, rule: str, value, aum_col: str, higher_is_better: bool = True):
    """Return the class row whose metric the grouped row shows (rows without a value are skipped)."""
    have = [m for m in members if value(m) is not None]
    if rule == "main":
        # Always the main class, even when the metric is missing, so unranked
        # reasons (no stocks, no prices, …) come from that class rather than a blank row.
        return main
    if not have:
        return None
    if rule == "largest_aum":
        return max(have, key=lambda m: _aum(m, aum_col))
    if rule == "longest_history":
        return min(have, key=_inception)
    return (max if higher_is_better else min)(have, key=value)  # best


def group_rows(rows: list[dict], cfg: dict) -> list[dict]:
    """One row per family: a copy of the main class's summary, with metrics replaced per the
    configured rules, plus 'classes' (every listed class's own summary, main first) and 'groupInfo'
    (which class each metric came from). Rows of single-class families are returned with classes=[].

    Raises ShareClassConfigError when a needed rule is not set (never falls back to a default).
    """
    sc = settings(cfg)
    aum_col = cfg["rankings"]["aum"]["column"]
    by_t = {r["ticker"]: r for r in rows}
    fams = build_families([r["ticker"] for r in rows], sc)
    choose_mains(fams, by_t, sc, aum_col)
    if any(len(f.members) > 1 for f in fams.values()):
        aum_rule = _rule(sc, "group_aum", AUM_RULES, fams)
        sharpe_rule = _rule(sc, "group_sharpe", METRIC_RULES, fams)
        div_rule = _rule(sc, "group_diversification", METRIC_RULES, fams)
    out = []
    for f in fams.values():
        main = by_t[f.main]
        if len(f.members) == 1:
            out.append({**main, "classes": [], "familyKey": f.key})
            continue
        members = [by_t[f.main]] + [by_t[t] for t in f.members if t != f.main]
        g = {**main, "familyKey": f.key, "classes": members}
        info = {"main": f.main, "mainReason": f.main_reason}

        # AUM
        if aum_rule == "sum":
            # Only sum when every listed class has a USD AUM. A partial sum (e.g. a
            # CAD class with no USD figure plus a USD class) would understate the fund.
            missing = [m["ticker"] for m in members if m.get(aum_col) is None]
            if missing:
                g[aum_col] = None
                info["aum"] = f"sum incomplete: USD AUM missing for {', '.join(missing)}"
            else:
                vals = [m.get(aum_col) for m in members]
                g[aum_col] = sum(vals) if vals else None
                info["aum"] = f"sum of {len(vals)} classes"
                # The parent row was copied from the main class; replace a single-class
                # aumFx with a group record so the tooltip describes the sum.
                converted = [m for m in members if (m.get("aumFx") or {}).get("converted")]
                if converted:
                    def _fx_bit(m):
                        fx = m.get("aumFx") or {}
                        if fx.get("converted"):
                            return {"ticker": m["ticker"], "cad": fx.get("cad"), "rate": fx.get("rate"),
                                    "rateDate": fx.get("rateDate"), "asOf": fx.get("asOf"),
                                    "series": fx.get("series"), "aum": m.get(aum_col)}
                        return {"ticker": m["ticker"], "aum": m.get(aum_col)}
                    g["aumFx"] = {"converted": True, "members": [_fx_bit(m) for m in members]}
                else:
                    g.pop("aumFx", None)
        else:
            info["aum"] = f.main

        # Sharpe (the whole sharpe dict travels with the chosen class: years, start, note)
        src = _pick(members, main, sharpe_rule, lambda m: (m.get("sharpe") or {}).get("sharpe"), aum_col)
        g["sharpe"] = src["sharpe"] if src else {"error": f"no class has a Sharpe ({sharpe_rule})"}
        if src:
            g["inception"], g["firstPrice"] = src.get("inception"), src.get("firstPrice")
        info["sharpe"] = src["ticker"] if src else None

        # Diversification (all look-through fields travel together so gap/non-stock stay consistent)
        lt_keys = ("effectiveN", "securityCount", "stockCount", "stockShare", "nonStockShare", "unclassifiedShare",
                   "security", "other", "unresolved", "cash", "derivative", "allComplete", "holdingsAsOf",
                   "issuerSource", "hasHoldings")
        src = _pick(members, main, div_rule, lambda m: m.get("effectiveN"), aum_col)
        for k in lt_keys:
            g.pop(k, None)
        if src:
            g.update({k: src[k] for k in lt_keys if k in src})
        else:
            g["hasHoldings"] = any(m.get("hasHoldings") for m in members)
        info["diversification"] = src["ticker"] if src else None

        g["groupInfo"] = info
        out.append(g)
    return out
