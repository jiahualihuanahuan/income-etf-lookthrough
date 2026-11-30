"""The weekly refresh: rebuild everything in DATA_DIR from free public sources, then tell the app.

    python -m refresh.pipeline                 # full run (what the scheduler and `docker compose run --rm refresh` do)
    python -m refresh.pipeline --skip-cboe     # reuse the current Cboe list files
    python -m refresh.pipeline --only ZWC,HMAX # just these funds (plus their sub-funds); other funds keep their data
    python -m refresh.pipeline --no-reload     # do not POST /api/reload

Steps, in order (each step logs and carries on; nothing is ever estimated):
  1. Cboe Canada lists (refresh/cboe.py): the options-strategies list the app ranks + every
     CAD-listed ETF (names, issuers, asset classes). Failure -> previous files stay.
  2. Holdings, fund by fund, from each issuer's own public site (refresh/adapters.py). The
     issuer comes from the Cboe "provider" and maps to an adapter in [refresh.issuer_adapters].
     Sub-funds found in those holdings (a Canadian ETF in the Cboe universe) are fetched too,
     up to [refresh] max_subfund_depth. A successful fetch replaces DATA_DIR/holdings-cache/
     <TICKER>.json; a failure is logged and leaves that file (the last good data) untouched.
  3. Export the cache as DATA_DIR/issuers/<adapter>/holdings.csv and rebuild holdings.json
     with scripts/build_snapshot.py (written to a temp file, swapped in only on success).
  4. Bank of Canada 3-month T-bill (scripts/fetch_riskfree.py), USD/CAD FX
     (scripts/fetch_fx.py, FXUSDCAD) and Yahoo adjusted-close prices
     (scripts/fetch_prices.py). Failures keep the previous files.
  5. POST /api/reload to the running app ([refresh] reload_url or env RELOAD_URL).

Every run writes DATA_DIR/refresh/last_run.json (per-fund and per-issuer results, timings) and
a log in DATA_DIR/refresh/logs/.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import traceback
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from app.config import data_dir, data_path, load_config  # noqa: E402
from app.lookthrough import looks_like_fund  # noqa: E402
from app.normalize import norm_name, split_ticker  # noqa: E402

from . import cboe, http  # noqa: E402
from .adapters import Fund, fetch  # noqa: E402

EXPORT_COLS = ["etf_ticker", "as_of", "holding_name", "holding_ticker", "weight_pct", "asset_class", "sector", "country",
               "coupon", "maturity", "scope", "source_url"]


class Log:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(path, "a", encoding="utf-8")
        self.path = path

    def __call__(self, *parts) -> None:
        line = f"{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} " + " ".join(str(p) for p in parts)
        print(line, flush=True)
        self.fh.write(line + "\n")
        self.fh.flush()


def rcfg() -> dict:
    return load_config()["refresh"]


def cache_dir() -> Path:
    return data_dir() / rcfg().get("holdings_cache_dir", "holdings-cache")


def _atomic_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":"), default=str))
    os.replace(tmp, path)


# ------------------------------------------------------------------------------ universe
def newest_list_file() -> Path | None:
    files = sorted(data_dir().glob(load_config()["sources"]["cboe_list_glob"]), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def read_universe() -> tuple[dict[str, dict], dict[str, str]]:
    """(ticker -> {name, issuer}) for every CAD-listed ETF, and normalized name -> ticker."""
    uni: dict[str, dict] = {}
    by_name: dict[str, str] = {}
    paths = [p for p in (data_path("fund_overview_csv"), newest_list_file()) if p and p.exists()]
    for p in paths:
        with open(p, newline="", encoding="utf-8-sig", errors="replace") as fh:
            for r in csv.DictReader(fh):
                t, _ = split_ticker(r.get("ticker", ""))
                if not t:
                    continue
                name = r.get("name") or r.get("fund_name") or ""
                uni.setdefault(t, {"name": name, "issuer": r.get("issuer") or r.get("provider") or ""})
                for alt in (r.get("all_canada_tickers") or "").split(";"):
                    a, _ = split_ticker(alt)
                    if a and a not in uni:
                        uni[a] = {"name": name, "issuer": r.get("issuer") or "", "alias_of": t}
                n = norm_name(name)
                if n and (n not in by_name or by_name[n].endswith(".U")):
                    by_name[n] = t
    return uni, by_name


def list_tickers() -> list[str]:
    """Tickers the weekly refresh fetches: the Cboe screener plus [extra_funds], no duplicates."""
    from app.config import extra_fund_tickers
    p = newest_list_file()
    seen: set[str] = set()
    out: list[str] = []
    if p:
        with open(p, newline="", encoding="utf-8-sig", errors="replace") as fh:
            for r in csv.DictReader(fh):
                t, _ = split_ticker(r.get("ticker", ""))
                if t and t not in seen:
                    seen.add(t)
                    out.append(t)
    for t in extra_fund_tickers():
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def adapter_for(issuer: str) -> str:
    m = rcfg().get("issuer_adapters", {})
    return m.get(issuer, "") or ""


def subfunds(rows: list[dict], uni: dict, by_name: dict, me: str) -> dict[str, dict]:
    """Funds that appear in a fund's own holdings -> {ticker: {"name", "issuer"}} (issuer "" = look it up).

    A holding counts as a fund when its ticker is a Canadian ETF in the Cboe universe and the row
    looks like a fund (US stocks such as DLR or HUM share tickers with Canadian ETFs), or its name is
    exactly a Cboe fund name. A fund-like name ending in "(TICKER)" that Cboe does not list (e.g. a
    new Global X fund) is taken as the SAME issuer's fund and fetched with the parent's adapter."""
    out: dict[str, dict] = {}
    for r in rows:
        if r.get("section", 0):
            continue
        name = r.get("holding_name", "")
        t, mkt = split_ticker(r.get("holding_ticker", ""))
        from_name = False
        if not t:
            par = re.findall(r"\(([A-Z][A-Z0-9.]{1,7})\)\s*$", name)
            t, from_name = (split_ticker(par[-1])[0], True) if par else ("", False)
        cand, hint = None, {}
        if t in uni and mkt != "US" and (looks_like_fund(name) or norm_name(name) == norm_name(uni[t]["name"])):
            cand = t
        elif norm_name(name) in by_name:
            cand = by_name[norm_name(name)]
        elif from_name and looks_like_fund(name):
            cand, hint = t, {"name": name, "issuer": ""}
        if cand and cand != me:
            # A unit-class listing (USSX.U) is fetched as itself (its own page, or the base fund's
            # portfolio via share_classes()); the base fund is queued too.
            out[cand] = hint
            base = uni.get(cand, {}).get("alias_of")
            if base and base != me:
                out.setdefault(base, {})
    return out


# ------------------------------------------------------------------------------ steps
def step_cboe(log) -> dict:
    t0 = time.time()
    try:
        res = cboe.pull(log)
        info = cboe.write(res)
        log(f"cboe: wrote {info['list']} list rows -> {info['list_file']}; {info['universe']} ETFs -> {info['overview_file']}")
        return {"status": "ok", "seconds": round(time.time() - t0, 1), **info}
    except Exception as e:  # noqa: BLE001
        log(f"cboe: FAILED ({e.__class__.__name__}: {str(e)[:300]}); keeping previous list files")
        return {"status": "failed", "error": f"{e.__class__.__name__}: {str(e)[:300]}", "seconds": round(time.time() - t0, 1)}


def step_holdings(log, only: set[str] | None = None, adapters: set[str] | None = None) -> dict:
    t0 = time.time()
    cfg = rcfg()
    uni, by_name = read_universe()
    roots = list_tickers()
    if only:
        roots = [t for t in roots if t in only] + sorted(only - set(roots))
    keys = cfg.get("source_keys", {})
    max_depth = int(cfg.get("max_subfund_depth", 3))
    cdir = cache_dir()
    cdir.mkdir(parents=True, exist_ok=True)
    queue = [(t, 0, "", {}) for t in roots]
    seen: set[str] = set()
    results: dict[str, dict] = {}
    # Circuit breaker: once a site has refused us `block_after` times with no success this run,
    # the rest of that adapter's funds are skipped (logged as blocked) instead of hammering it.
    block_after = int(cfg.get("block_after", 2))
    refusals: Counter = Counter()
    ok_adapters: set[str] = set()
    tripped: dict[str, str] = {}
    n = 0
    while queue:
        tk, depth, parent, hint = queue.pop(0)
        if tk in seen:
            continue
        seen.add(tk)
        info = uni.get(tk) or {"name": hint.get("name", ""), "issuer": uni.get(parent, {}).get("issuer", "") if hint else ""}
        issuer = info.get("issuer", "")
        ad = adapter_for(issuer)
        if adapters and ad not in adapters:
            continue
        n += 1
        f = Fund(ticker=tk, name=info.get("name", ""), issuer=issuer, adapter=ad or "none",
                 source_key=str(keys.get(ad, {}).get(tk, "")))
        cpath = cdir / f"{tk}.json"
        prev = json.loads(cpath.read_text()) if cpath.exists() else None
        rec = {"ticker": tk, "issuer": issuer, "adapter": f.adapter, "depth": depth, "via": parent}
        rows = []
        try:
            if not ad:
                raise http.NoData(f"no adapter mapped for issuer '{issuer or 'unknown'}' ([refresh.issuer_adapters])")
            if ad in tripped:
                raise http.Blocked(f"skipped: {ad} refused {block_after}x earlier this run ({tripped[ad][:120]})")
            res = fetch(f)
            ok_adapters.add(ad)
            rows = res.rows
            _atomic_json(cpath, {"ticker": tk, "issuer": issuer, "adapter": ad, "as_of": res.as_of, "source_url": res.source_url,
                                 "scope": res.scope, "method": res.method, "fetched": dt.datetime.now().isoformat(timespec="seconds"),
                                 "rows": rows})
            rec.update(status="ok", as_of=res.as_of, rows=len(rows))
        except http.Blocked as e:
            rec.update(status="blocked", error=str(e)[:300])
            if ad and ad not in tripped and ad not in ok_adapters:
                refusals[ad] += 1
                if refusals[ad] >= block_after:
                    tripped[ad] = str(e)
                    log(f"  {ad}: refused {block_after}x with no success; skipping its remaining funds this run")
        except http.NoData as e:
            rec.update(status="failed", error=str(e)[:300])
        except Exception as e:  # noqa: BLE001 - one bad page must not stop the run
            rec.update(status="failed", error=f"{e.__class__.__name__}: {str(e)[:250]}")
            log("  " + traceback.format_exc().strip().splitlines()[-1])
        if rec["status"] != "ok":
            rec["kept_previous"] = bool(prev)
            if prev:
                rec["previous_as_of"] = prev.get("as_of", "")
                rows = prev.get("rows", [])
        results[tk] = rec
        extra = "" if rec["status"] == "ok" else f" {rec['error'][:140]}" + (" [kept last good data]" if rec.get("kept_previous") else "")
        log(f"[{n}] {f.adapter:10} {tk:8} d{depth} {rec['status']:7} {rec.get('as_of') or rec.get('previous_as_of', '')} "
            f"{rec.get('rows', '')}{extra}")
        if depth < max_depth:
            for s, h in sorted(subfunds(rows, uni, by_name, tk).items()):
                if s not in seen:
                    queue.append((s, depth + 1, tk, h))
    share_classes(log, results, cdir)
    per = defaultdict(Counter)
    for r in results.values():
        per[r["adapter"]][r["status"]] += 1
        if r.get("kept_previous"):
            per[r["adapter"]]["kept_previous"] += 1
    log("holdings by adapter: " + "; ".join(f"{a}: " + ", ".join(f"{k}={v}" for k, v in sorted(c.items()))
                                             for a, c in sorted(per.items())))
    return {"seconds": round(time.time() - t0, 1), "funds": results, "by_adapter": {a: dict(c) for a, c in per.items()},
            "list_funds": len(roots), "subfunds": sum(1 for r in results.values() if r["depth"] > 0)}


def share_classes(log, results: dict, cdir: Path) -> None:
    """A unit class (ZWP.T, CUDC.F, HHL.B, ...) whose own fetch failed gets its base fund's holdings.

    Issuers publish one portfolio per fund; the classes (T = T6 distribution, F = hedged,
    B = unhedged/accumulating, U = USD) differ in currency/distribution terms, not in what the
    fund owns. The copy is labelled in its scope ("same portfolio as ZWP"). Toggle with
    [refresh] share_class_fallback; suffixes in [refresh] share_class_suffixes.
    """
    cfg = rcfg()
    if not cfg.get("share_class_fallback", True):
        return
    sfx = "|".join(re.escape(x) for x in cfg.get("share_class_suffixes", ["A", "B", "F", "T", "U"]))
    for tk, rec in results.items():
        m = re.match(rf"^(.+)\.({sfx})$", tk)
        if rec["status"] == "ok" or not m:
            continue
        base = m.group(1)
        bpath = cdir / f"{base}.json"
        base_fresh = results.get(base, {}).get("status") == "ok"
        if not bpath.exists() or (rec.get("kept_previous") and not base_fresh):
            continue
        b = json.loads(bpath.read_text())
        _atomic_json(cdir / f"{tk}.json", {**b, "ticker": tk, "class_of": base,
                                           "scope": f"{b.get('scope', '')}; same portfolio as {base} (holdings are published per fund, not per unit class)",
                                           "fetched": dt.datetime.now().isoformat(timespec="seconds")})
        rec.update(status="class-of-base", class_of=base, as_of=b.get("as_of", ""), rows=len(b.get("rows", [])),
                   own_error=rec.pop("error", ""), kept_previous=False)
        log(f"  {tk}: own fetch failed ({rec['own_error'][:80]}); using {base}'s published portfolio")


def export_issuers(log) -> Path:
    """holdings-cache/*.json -> issuers/<adapter>/holdings.csv (the importer's input format)."""
    out = data_dir() / rcfg().get("issuer_export_dir", "issuers")
    by: dict[str, list] = defaultdict(list)
    for p in sorted(cache_dir().glob("*.json")):
        try:
            d = json.loads(p.read_text())
        except ValueError:
            log(f"export: unreadable cache file {p.name}, skipped")
            continue
        sec = 0
        for r in d.get("rows", []):
            if r.get("section", 0) != sec:   # iShares-style underlying block -> marker row
                sec = r.get("section", 0)
                by[d["adapter"]].append({"etf_ticker": d["ticker"], "asset_class": "Asset Class"})
            by[d["adapter"]].append({"etf_ticker": d["ticker"], "as_of": d.get("as_of", ""), "holding_name": r.get("holding_name", ""),
                                     "holding_ticker": r.get("holding_ticker", ""), "weight_pct": r.get("weight_pct"),
                                     "asset_class": r.get("asset_class", ""), "sector": r.get("sector", ""), "country": r.get("country", ""),
                                     "coupon": r.get("coupon", ""), "maturity": r.get("maturity", ""), "scope": d.get("scope", ""),
                                     "source_url": d.get("source_url", "")})
    for ad, rows in by.items():
        p = out / ad / "holdings.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        with open(tmp, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, EXPORT_COLS)
            w.writeheader()
            w.writerows(rows)
        os.replace(tmp, p)
    for d in out.glob("*"):   # adapters with no cached funds any more
        if d.is_dir() and d.name not in by:
            (d / "holdings.csv").unlink(missing_ok=True)
    log(f"export: {sum(len(v) for v in by.values())} rows for {len(list(cache_dir().glob('*.json')))} funds -> {out}")
    return out


def run_script(log, args: list[str], timeout: int = 3600) -> dict:
    t0 = time.time()
    try:
        p = subprocess.run([sys.executable, *args], cwd=REPO, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        log(f"{args[0]}: TIMEOUT after {timeout}s")
        return {"status": "failed", "error": "timeout", "seconds": round(time.time() - t0, 1)}
    for line in (p.stdout + p.stderr).strip().splitlines()[-25:]:
        log(f"  {Path(args[0]).name}: {line}")
    st = "ok" if p.returncode == 0 else "failed"
    return {"status": st, "returncode": p.returncode, "seconds": round(time.time() - t0, 1),
            **({"error": (p.stderr or p.stdout).strip().splitlines()[-1][:300]} if st == "failed" and (p.stderr or p.stdout).strip() else {})}


def step_snapshot(log, issuer_dir: Path) -> dict:
    snap = data_path("holdings_snapshot")
    tmp = snap.with_suffix(".building.json")
    args = ["scripts/build_snapshot.py", "--issuer-dir", str(issuer_dir), "--out", str(tmp)]
    for p in (newest_list_file(), data_path("fund_overview_csv")):
        if p and p.exists():
            args += ["--fund-list", str(p)]
    r = run_script(log, args)
    if r["status"] == "ok" and tmp.exists():
        os.replace(tmp, snap)
        log(f"snapshot: replaced {snap}")
    else:
        tmp.unlink(missing_ok=True)
        log("snapshot: build FAILED; previous holdings.json kept")
    return r


def reload_app(log) -> dict:
    url = os.environ.get("RELOAD_URL") or rcfg().get("reload_url", "")
    if not url:
        return {"status": "skipped", "error": "no reload_url"}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=b"", method="POST"), timeout=120) as r:
            log(f"reload: POST {url} -> HTTP {r.status}")
            return {"status": "ok"}
    except Exception as e:  # noqa: BLE001 - the app may simply not be running (first build)
        log(f"reload: POST {url} failed ({e.__class__.__name__}: {e}); the app picks the data up on its next start")
        return {"status": "failed", "error": str(e)[:200]}


# ------------------------------------------------------------------------------ main
def run(skip_cboe=False, only=None, adapters=None, do_reload=True, prices=True, cboe_only=False) -> dict:
    ddir = data_dir()
    rdir = ddir / "refresh"
    rdir.mkdir(parents=True, exist_ok=True)
    lockf = open(rdir / ".lock", "w")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another refresh is already running; exiting", flush=True)
        return {"status": "already-running"}
    started = dt.datetime.now()
    log = Log(rdir / "logs" / f"refresh-{started.strftime('%Y%m%d-%H%M%S')}.log")
    log(f"refresh start; DATA_DIR={ddir}")
    summary: dict = {"started": started.isoformat(timespec="seconds"), "steps": {}}
    t0 = time.time()
    summary["steps"]["cboe"] = {"status": "skipped"} if skip_cboe else step_cboe(log)
    if cboe_only:
        log("cboe-only: skipping issuer crawl, snapshot, risk-free, FX and prices")
        for step in ("holdings", "snapshot", "riskfree", "fx", "prices"):
            summary["steps"][step] = {"status": "skipped"}
        if not newest_list_file() and summary["steps"]["cboe"].get("status") != "ok":
            log("no Cboe list file available (the Cboe step failed and there is no previous one); stopping")
            summary["status"] = "failed"
        else:
            summary["steps"]["reload"] = reload_app(log) if do_reload else {"status": "skipped"}
            summary["status"] = "ok" if summary["steps"]["cboe"].get("status") in ("ok", "skipped") else "failed"
    elif not newest_list_file():
        log("no Cboe list file available (the Cboe step failed and there is no previous one); stopping")
        summary["status"] = "failed"
    else:
        h = step_holdings(log, only, adapters)
        summary["steps"]["holdings"] = {k: v for k, v in h.items() if k != "funds"}
        summary["funds"] = h["funds"]
        summary["steps"]["snapshot"] = step_snapshot(log, export_issuers(log))
        summary["steps"]["riskfree"] = run_script(log, ["scripts/fetch_riskfree.py"])
        summary["steps"]["fx"] = run_script(log, ["scripts/fetch_fx.py"])
        if prices:
            summary["steps"]["prices"] = run_script(log, ["scripts/fetch_prices.py"], timeout=7200)
        summary["steps"]["reload"] = reload_app(log) if do_reload else {"status": "skipped"}
        summary["status"] = "ok" if summary["steps"]["snapshot"]["status"] == "ok" else "failed"
    summary["finished"] = dt.datetime.now().isoformat(timespec="seconds")
    summary["seconds"] = round(time.time() - t0, 1)
    summary["http"] = http.stats()
    summary["log"] = str(log.path)
    removed = http.prune_cache(float(rcfg().get("cache_keep_days", 30)))
    _atomic_json(rdir / "last_run.json", summary)
    for old in sorted((rdir / "logs").glob("refresh-*.log"))[:-int(rcfg().get("keep_logs", 20))]:
        old.unlink(missing_ok=True)
    log(f"refresh done in {summary['seconds']:.0f}s, status {summary['status']} (http {summary['http']}, pruned {removed} cache files)")
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skip-cboe", action="store_true", help="reuse the current Cboe list files")
    ap.add_argument("--cboe-only", action="store_true",
                    help="refresh Cboe list + fund overview only; skip issuer crawl, snapshot and prices")
    ap.add_argument("--only", default="", help="comma-separated fund tickers (their sub-funds are followed too)")
    ap.add_argument("--adapters", default="", help="comma-separated adapter names to run (e.g. bmo,ci)")
    ap.add_argument("--no-reload", action="store_true")
    ap.add_argument("--no-prices", action="store_true")
    a = ap.parse_args(argv)
    only = {x.strip().upper() for x in a.only.split(",") if x.strip()} or None
    ads = {x.strip() for x in a.adapters.split(",") if x.strip()} or None
    s = run(a.skip_cboe, only, ads, not a.no_reload, not a.no_prices, a.cboe_only)
    return 0 if s.get("status") in ("ok", "already-running") else 1


if __name__ == "__main__":
    sys.exit(main())
