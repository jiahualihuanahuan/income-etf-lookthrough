"""Loads everything from DATA_DIR and builds the three ranked lists.

  * Cboe list      newest CSV matching [sources].cboe_list_glob (the screener export)
  * holdings       DATA_DIR/holdings.json from scripts/build_snapshot.py
  * prices / rf    caches from scripts/fetch_prices.py and scripts/fetch_riskfree.py

Nothing here touches the network; the server only reads files.
"""
from __future__ import annotations

import csv
import json
import threading
import time
from pathlib import Path

from .config import data_dir, data_path, load_config
from .lookthrough import compose
from .normalize import split_ticker
from .share_classes import ShareClassConfigError, enabled as share_classes_enabled, group_rows
from .sharpe import load_riskfree, sharpe


def _num(v) -> float | None:
    try:
        s = str(v).replace(",", "").replace("$", "").strip()
        return float(s) if s else None
    except ValueError:
        return None


def _pick(row: dict, candidates: list[str]) -> str:
    lower = {k.lower(): k for k in row}
    for c in candidates:
        k = lower.get(c.lower())
        if k is not None and row[k] not in (None, ""):
            return row[k]
    return ""


def load_cboe_list() -> tuple[list[dict], dict]:
    """Rows: ticker, name, issuer, aum, aum_cad, inception. Meta: file used (or why none)."""
    cfg = load_config()
    files = sorted(data_dir().glob(cfg["sources"]["cboe_list_glob"]), key=lambda p: p.stat().st_mtime)
    if not files:
        return [], {"file": None, "error": f"No Cboe list CSV found at {data_dir()}/{cfg['sources']['cboe_list_glob']}"}
    path = files[-1]
    cols = cfg["cboe_list"]["columns"]
    rows, seen = [], set()
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        for r in csv.DictReader(fh):
            t, _ = split_ticker(_pick(r, cols["ticker"]))
            if not t or t in seen:
                continue
            seen.add(t)
            rows.append({
                "ticker": t, "name": _pick(r, cols["name"]), "issuer": _pick(r, cols["issuer"]),
                "aum": _num(_pick(r, cols["aum"])), "aum_cad": _num(_pick(r, cols["aum_cad"])),
                "inception": _pick(r, cols["inception"])[:10],
            })
    return rows, {"file": path.name, "rows": len(rows)}


def _overview() -> tuple[dict[str, str], dict[str, str]]:
    """(ticker -> inception, ticker -> name) from the optional earlier Cboe fund-overview crawl.

    Covers ~2,100 Canadian ETFs, so sub-funds outside the screener list still get a name and are
    recognised as funds."""
    p = data_path("fund_overview_csv")
    inc: dict[str, str] = {}
    names: dict[str, str] = {}
    if p and p.exists():
        with open(p, newline="", encoding="utf-8", errors="replace") as fh:
            for r in csv.DictReader(fh):
                t, _ = split_ticker(r.get("ticker", ""))
                if not t:
                    continue
                if r.get("inception_date"):
                    inc[t] = r["inception_date"][:10]
                if r.get("name"):
                    names[t] = r["name"]
    return inc, names


class Store:
    """In-memory view of DATA_DIR. Rebuilt by reload(); readers get a consistent snapshot."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reload()

    def reload(self) -> None:
        """Re-read DATA_DIR. Never raises: a broken or missing file leaves the previous view in place
        (or an empty one on first start) and is reported by status()["data"]."""
        try:
            self._reload()
            self.load_error = ""
        except Exception as e:  # noqa: BLE001 - the server must keep running
            self.load_error = f"{e.__class__.__name__}: {e}"
            print(f"reload failed: {self.load_error}", flush=True)
            if not hasattr(self, "summaries"):
                self.cfg, self.etfs, self.list_meta = load_config(), [], {"file": None, "error": self.load_error}
                self.funds, self.names, self.listed, self.summaries = {}, {}, set(), {}
                self.snapshot_meta, self.rf_meta, self.load_seconds = {}, {}, 0

    def changed_on_disk(self) -> bool:
        """True when the refresh job has written new data since the last load (checked at most
        every 15 s). Lets the app pick up a finished refresh even if POST /api/reload never arrived."""
        now = time.time()
        if now - getattr(self, "_checked", 0) < 15:
            return False
        self._checked = now
        return _stamp() != getattr(self, "stamp", None)

    def _reload(self) -> None:
        t0 = time.time()
        self.stamp = _stamp()
        cfg = load_config()
        etfs, list_meta = load_cboe_list()
        snap_path = data_path("holdings_snapshot")
        snap = json.loads(snap_path.read_text()) if snap_path and snap_path.exists() else {"funds": {}}
        funds = snap.get("funds", {})
        ov, ov_names = _overview()
        names = {**ov_names, **{r["ticker"]: r["name"] for r in etfs}}
        listed = set(names)
        rf = load_riskfree(data_path("riskfree_file"))
        perf = cfg["rankings"]["performance"]
        prices_dir = data_path("prices_dir")

        summaries: dict[str, dict] = {}
        for r in etfs:
            t = r["ticker"]
            lt = compose(t, funds, names, listed) if t in funds else None
            inception = r["inception"] or ov.get(t, "")
            s = {
                **r,
                "inception": inception,
                "inceptionSource": "Cboe list" if r["inception"] else ("Cboe fund overview" if inception else ""),
                "hasHoldings": t in funds,
            }
            if lt:
                b = lt["buckets"]
                s.update({
                    "effectiveN": lt["effectiveN"], "securityCount": lt["securityCount"], "stockCount": lt["stockCount"],
                    "stockShare": lt["stockShare"], "nonStockShare": lt["nonStockShare"],
                    "unclassifiedShare": lt["unclassifiedShare"],
                    "security": b.get("security", 0.0), "other": b.get("other", 0.0),
                    "unresolved": b.get("unresolved", 0.0), "cash": b.get("cash", 0.0),
                    "derivative": b.get("derivative", 0.0), "allComplete": lt["allComplete"],
                    "holdingsAsOf": funds[t].get("asOf"), "issuerSource": funds[t].get("source"),
                })
            pf = prices_dir / f"{t}.json" if prices_dir else None
            if pf and pf.exists():
                px = json.loads(pf.read_text())
                s["firstPrice"] = px.get("firstTradeDate") or (px.get("dates") or [""])[0]
                s["sharpe"] = sharpe(px, rf, perf)
            else:
                s["sharpe"] = {"error": "no price history cached"}
            summaries[t] = s

        with self.lock:
            self.cfg, self.etfs, self.list_meta = cfg, etfs, list_meta
            self.funds, self.names, self.listed, self.summaries = funds, names, listed, summaries
            self.snapshot_meta = {k: snap.get(k) for k in ("generated", "format", "inputs")}
            self.rf_meta = {"observations": len(rf), "first": rf[0][0] if rf else None, "last": rf[-1][0] if rf else None}
            self.load_seconds = round(time.time() - t0, 1)

    # ---- API payloads ------------------------------------------------------------------------
    def lists(self) -> dict:
        rk = self.cfg["rankings"]
        rows = list(self.summaries.values())
        out = {}
        grouping_error = None
        if share_classes_enabled(self.cfg):
            # One row per fund; other unit classes nest under it. Raises when a needed
            # [share_classes] rule is unset — we surface that instead of inventing a default.
            try:
                rows = group_rows(rows, self.cfg)
            except ShareClassConfigError as e:
                grouping_error = str(e)
                print(f"share-class grouping: {grouping_error}", flush=True)

        def payload(title, **extra):
            if grouping_error:
                return {"title": title, "state": "config_error", "reason": grouping_error, **extra}
            return None

        col = rk["aum"]["column"]
        blocked = payload(rk["aum"]["title"], column=col)
        if blocked:
            out["aum"] = blocked
        else:
            aum_rows = sorted([r for r in rows if r.get(col) is not None], key=lambda r: -r[col])
            out["aum"] = {"title": rk["aum"]["title"], "state": "ok" if aum_rows else "empty", "column": col, "rows": aum_rows}

        dv = rk["diversification"]
        blocked = payload(dv["title"], gapFilter=dv.get("gap_filter"))
        if blocked:
            out["diversification"] = blocked
        elif dv.get("metric") != "effective_n":
            out["diversification"] = {"title": dv["title"], "state": "pending", "reason": "Diversification metric not chosen yet."}
        else:
            ranked = sorted([r for r in rows if r.get("effectiveN")], key=lambda r: -r["effectiveN"])
            no = []
            for r in rows:
                if r.get("effectiveN"):
                    continue
                if not r.get("hasHoldings"):
                    why = "no holdings data"
                elif r.get("unclassifiedShare", 0) > 0.005:
                    why = "no stocks identified (some securities have no asset class)"
                elif r.get("nonStockShare", 0) > 0:
                    why = "holds no stocks after look-through"
                else:
                    why = "no disclosed securities after look-through"
                no.append({**r, "unrankedReason": why})
            out["diversification"] = {"title": dv["title"], "state": "ok", "rows": ranked, "unranked": no,
                                      "gapFilter": dv.get("gap_filter")}

        pf = rk["performance"]
        params = {k: pf.get(k) for k in ("lookback", "return_frequency", "risk_free_series",
                                          "risk_free_source", "price_source", "risk_free_conversion")}
        blocked = payload(pf["title"], params=params)
        if blocked:
            out["performance"] = blocked
        else:
            missing = [k for k in ("lookback", "return_frequency", "risk_free_series") if not pf.get(k)]
            if pf.get("metric") != "sharpe" or missing:
                out["performance"] = {"title": pf["title"], "state": "pending",
                                      "reason": "Sharpe parameters not chosen yet: " + ", ".join(missing or ["metric"]),
                                      "params": params}
            else:
                ranked = sorted([r for r in rows if "sharpe" in (r.get("sharpe") or {})], key=lambda r: -r["sharpe"]["sharpe"])
                no = [r for r in rows if "sharpe" not in (r.get("sharpe") or {})]
                out["performance"] = {"title": pf["title"], "state": "ok", "rows": ranked, "unranked": no, "params": params}
        return out

    def fund(self, ticker: str) -> dict | None:
        t, _ = split_ticker(ticker)
        if t not in self.summaries and t not in self.funds:
            return None
        lt = compose(t, self.funds, self.names, self.listed) if t in self.funds else None
        summary = self.summaries.get(t)
        if summary is None:
            # A fund outside the Cboe list (e.g. a sub-fund, or typed in the search box).
            summary = {"ticker": t, "name": self.names.get(t, t), "issuer": self.funds.get(t, {}).get("issuer", ""),
                       "onList": False, "hasHoldings": t in self.funds,
                       "sharpe": {"error": "not on the current Cboe list (no price history cached)"}}
        else:
            summary = {**summary, "onList": True}
        return {"summary": summary, "lookthrough": lt}

    def data_state(self) -> dict:
        """Is DATA_DIR built? 'ready' needs a Cboe list AND a holdings snapshot. Missing pieces are
        listed so the UI can show a "data not built yet, run the refresh" page instead of empty lists."""
        missing = [f"could not load data: {self.load_error}"] if getattr(self, "load_error", "") else []
        if not self.list_meta.get("file"):
            missing.append(self.list_meta.get("error") or "Cboe list CSV")
        if not self.funds:
            p = data_path("holdings_snapshot")
            missing.append(f"holdings snapshot ({p})")
        rdir = data_dir() / "refresh"
        info = {}
        for name in ("last_run", "scheduler"):
            f = rdir / f"{name}.json"
            if f.exists():
                try:
                    d = json.loads(f.read_text())
                except ValueError:
                    continue
                info[name] = {k: d.get(k) for k in ("started", "finished", "seconds", "status", "schedule", "next_run",
                                                    "last_run", "last_exit") if k in d}
                if name == "last_run" and "holdings" in d.get("steps", {}):
                    info[name]["byAdapter"] = d["steps"]["holdings"].get("by_adapter")
        running = (rdir / ".lock").exists() and _locked(rdir / ".lock")
        return {"ready": not missing, "missing": missing, "dataDir": str(data_dir()), "refreshRunning": running, **info}

    def status(self) -> dict:
        rows = list(self.summaries.values())
        by_issuer: dict[str, list[int]] = {}
        for r in rows:
            b = by_issuer.setdefault(r.get("issuer") or "?", [0, 0])
            b[0 if r["hasHoldings"] else 1] += 1
        return {
            "cboeList": self.list_meta, "snapshot": self.snapshot_meta, "riskfree": self.rf_meta,
            "funds": len(rows), "withHoldings": sum(r["hasHoldings"] for r in rows),
            "withoutHoldings": sum(not r["hasHoldings"] for r in rows),
            "withPrices": sum("firstPrice" in r for r in rows),
            "byIssuer": {k: {"resolved": v[0], "unresolved": v[1]} for k, v in sorted(by_issuer.items())},
            "loadSeconds": self.load_seconds,
            "data": self.data_state(),
        }


def _locked(path) -> bool:
    """True while a refresh holds DATA_DIR/refresh/.lock."""
    import fcntl
    try:
        with open(path) as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(fh, fcntl.LOCK_UN)
    except OSError:
        return False
    return False


def _stamp() -> tuple:
    """mtimes of the files a refresh replaces (the list, the snapshot, the end-of-run summary)."""
    cfg = load_config()["sources"]
    paths = [data_path("holdings_snapshot"), data_dir() / "refresh" / "last_run.json"]
    paths += sorted(data_dir().glob(cfg["cboe_list_glob"]))
    return tuple((str(p), p.stat().st_mtime) for p in paths if p and p.exists())
