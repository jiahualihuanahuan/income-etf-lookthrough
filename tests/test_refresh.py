"""Offline tests for the weekly refresh job and the first-run bootstrap (no network, temp DATA_DIR)."""
import csv
import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from refresh import adapters, http, pipeline, scheduler
from refresh.adapters import Fund, Result


class TempData(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = self.tmp.name
        self.d = Path(self.tmp.name)

    def tearDown(self):
        if self.old is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = self.old
        self.tmp.cleanup()


TOR = ZoneInfo("America/Toronto")


class ScheduleTests(unittest.TestCase):
    def test_default_is_sunday_3am_toronto(self):
        with mock.patch.dict(os.environ, {"REFRESH_SCHEDULE": "", "REFRESH_TZ": ""}):
            wd, hh, mm, tz, text = scheduler.settings()
        self.assertEqual((wd, hh, mm, str(tz)), (6, 3, 0, "America/Toronto"))
        self.assertEqual(text, "sun 03:00 America/Toronto")

    def test_next_run(self):
        sat = dt.datetime(2026, 12, 5, 22, 0, tzinfo=TOR)          # Saturday night
        self.assertEqual(scheduler.next_run(sat, 6, 3, 0, TOR), dt.datetime(2026, 12, 6, 3, 0, tzinfo=TOR))
        at = dt.datetime(2026, 12, 6, 3, 0, tzinfo=TOR)            # exactly at the slot -> next week
        self.assertEqual(scheduler.next_run(at, 6, 3, 0, TOR), dt.datetime(2026, 12, 13, 3, 0, tzinfo=TOR))
        # computed from a UTC "now"
        utc = dt.datetime(2026, 12, 6, 7, 59, tzinfo=dt.timezone.utc)  # 02:59 Toronto
        self.assertEqual(scheduler.next_run(utc, 6, 3, 0, TOR).isoformat(), "2026-12-06T03:00:00-05:00")

    def test_dst_weeks_keep_local_time(self):
        before = dt.datetime(2027, 3, 8, 12, 0, tzinfo=TOR)        # Monday after DST starts (2027-03-14)
        nxt = scheduler.next_run(before, 6, 3, 0, TOR)
        self.assertEqual(nxt.isoformat(), "2027-03-14T03:00:00-04:00")

    def test_env_override_and_bad_value(self):
        with mock.patch.dict(os.environ, {"REFRESH_SCHEDULE": "wed 18:30", "REFRESH_TZ": "UTC"}):
            wd, hh, mm, tz, _ = scheduler.settings()
        self.assertEqual((wd, hh, mm, str(tz)), (2, 18, 30, "UTC"))
        with mock.patch.dict(os.environ, {"REFRESH_SCHEDULE": "someday 3am"}):
            with self.assertRaises(ValueError):
                scheduler.settings()


def fake_response(text="", content=None, headers=None):
    return http.Response("u", 200, headers or {}, content if content is not None else text.encode())


class AdapterParseTests(unittest.TestCase):
    def test_hamilton_table(self):
        page = ('<p>As at October 31, 2026</p><div id="etf-holdings"><table><tr><th>Ticker</th><th>Name</th><th>Weight</th></tr>'
                '<tr><td>RY</td><td>Royal Bank of Canada</td><td>24.5%</td></tr>'
                '<tr><td>SMAX</td><td>Hamilton U.S. Equity YIELD MAXIMIZER ETF</td><td>60.5%</td></tr>'
                '<tr><td></td><td>Total</td><td>100%</td></tr></table>')
        with mock.patch.object(adapters, "get", return_value=fake_response(page)):
            r = adapters.fetch(Fund("HYLD", adapter="hamilton"))
        self.assertEqual([x["holding_ticker"] for x in r.rows], ["RY", "SMAX"])   # "Total" dropped
        self.assertEqual(r.rows[1]["country"], "CA")
        self.assertIn("full", r.scope)

    def test_ishares_underlying_section(self):
        csvtxt = ('Fund Holdings as of,"Nov 27, 2026"\n \n'
                  'Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Location\n'
                  '"IVV","ISHARES CORE S&P ETF TRUST","Financials","Equity","1","99.5","United States"\n'
                  '"CAD","CAD CASH","Cash and/or Derivatives","Cash","1","0.5","Canada"\n'
                  'Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Location\n'
                  '"AAPL","APPLE INC","Information Technology","Equity","1","7.0","United States"\n')
        adapters._ISH["pages"] = {"XSP": "/ca/x/products/1/xsp"}
        try:
            with mock.patch.object(adapters, "get", return_value=fake_response(csvtxt)):
                r = adapters.fetch(Fund("XSP", adapter="ishares"))
        finally:
            adapters._ISH.clear()
        self.assertEqual(r.as_of, "2026-11-27")
        self.assertEqual([(x["holding_ticker"], x["section"]) for x in r.rows], [("IVV", 0), ("CAD", 0), ("AAPL", 1)])

    def test_globalx_ignores_issuer_lookthrough_block(self):
        page = ('<!-- TOP HOLDINGS --><p>As at October 30, 2026</p><table>'
                '<tr><td>Global X S&amp;P 500 Index ETF (HXS)</td><td>100.2%</td></tr></table>'
                '<h3>Top Underlying Holdings</h3><table><tr><td>NVIDIA</td><td>7.9%</td></tr></table>')
        with mock.patch.object(adapters, "get", return_value=fake_response(page)):
            r = adapters.fetch(Fund("USCC", adapter="globalx"))
        self.assertEqual(len(r.rows), 1)
        self.assertEqual(r.rows[0]["holding_ticker"], "HXS")
        self.assertIn("top", r.scope)

    def test_kind_hint(self):
        self.assertEqual(adapters.kind_hint("AAPL US 12/19/26 C250"), "options")
        self.assertEqual(adapters.kind_hint("USD/CAD forward contract"), "forwards")
        self.assertEqual(adapters.kind_hint("Cash and cash equivalents"), "cash")
        self.assertEqual(adapters.kind_hint("Royal Bank of Canada"), "")
        self.assertEqual(adapters.kind_hint("Global X Cash Maximizer ETF"), "")

    def test_unsupported_issuer_reason(self):
        with self.assertRaises(http.Blocked):
            adapters.fetch(Fund("XYZ", adapter="manulife"))
        with self.assertRaises(http.NoData):
            adapters.fetch(Fund("XYZ", adapter="dynamic"))

    def test_zero_rows_is_a_failure(self):
        with mock.patch.dict(adapters.ADAPTERS, {"x": lambda f: Result([], "", "u", "full")}):
            with self.assertRaises(http.NoData):
                adapters.fetch(Fund("XYZ", adapter="x"))


class HttpTests(TempData):
    def test_challenge_pages_are_blocked(self):
        r = http.Response("u", 200, {"Content-Type": "text/html"}, b"<html><title>Vercel Security Checkpoint</title>")
        self.assertTrue(http._challenge(r))
        r = http.Response("u", 403, {"Content-Type": "text/html"}, b"<script src='/cdn-cgi/challenge-platform/x'>")
        self.assertTrue(http._challenge(r))
        r = http.Response("u", 200, {"Content-Type": "application/json"}, b'{"title":"Just a moment..."}')
        self.assertFalse(http._challenge(r))

    def test_disk_cache(self):
        class Fake:
            status = 200
            headers = {"Content-Type": "text/plain"}

            def __init__(self):
                Fake.calls = getattr(Fake, "calls", 0) + 1

            def read(self):
                return b"hello"

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class H(dict):
            def get(self, k, d=None):
                return dict.get(self, k, d)
        Fake.headers = H(Fake.headers)
        with mock.patch.object(http._opener, "open", side_effect=lambda *a, **k: Fake()):
            self.assertEqual(http.get("https://example.invalid/a").text, "hello")
            self.assertEqual(http.get("https://example.invalid/a").text, "hello")
        self.assertEqual(Fake.calls, 1)
        self.assertTrue(any((self.d / "cache" / "http").glob("*.bin")))


def write_list(d: Path, rows):
    p = d / "cboe-screener" / "cboe-canada-etf-screener-options-strategies-2026-11-30.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["rank", "ticker", "fund_name", "issuer", "aum_usd"])
        for i, (t, n, iss) in enumerate(rows, 1):
            w.writerow([i, t, n, iss, 1000 - i])


def write_overview(d: Path, rows):
    p = d / "cboe-overview" / "fund_overview.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["ticker", "name", "issuer", "asset_classes", "inception_date", "all_canada_tickers"])
        for t, n, iss in rows:
            w.writerow([t, n, iss, "Equity", "2020-01-01", t])


class PipelineHoldingsTests(TempData):
    def setUp(self):
        super().setUp()
        write_list(self.d, [("AAA", "Alpha Covered Call ETF", "BMO"), ("BBB", "Beta Income ETF", "Harvest Portfolios Group"),
                            ("CCC", "Gamma ETF", "Some New Issuer")])
        write_overview(self.d, [("SUB", "Sub Index ETF", "BMO")])
        self.log = lambda *a: None

    def fake_fetch(self, f: Fund) -> Result:
        if f.ticker == "AAA":
            return Result([adapters.row("SUB", "Sub Index ETF", 60.0), adapters.row("RY", "Royal Bank of Canada", 40.0)],
                          "2026-11-27", "u", "full")
        if f.ticker == "SUB":
            return Result([adapters.row("TD", "Toronto-Dominion Bank", 100.0)], "2026-11-27", "u", "full")
        raise http.Blocked("site said no")

    def test_failures_keep_last_good_data_and_subfunds_are_followed(self):
        cache = self.d / "holdings-cache"
        cache.mkdir()
        old = {"ticker": "BBB", "adapter": "harvest", "as_of": "2026-09-30", "scope": "full", "source_url": "u",
               "rows": [adapters.row("RY CN", "Royal Bank of Canada", 100.0)]}
        (cache / "BBB.json").write_text(json.dumps(old))
        with mock.patch.object(pipeline, "fetch", side_effect=self.fake_fetch):
            res = pipeline.step_holdings(self.log)
        f = res["funds"]
        self.assertEqual(f["AAA"]["status"], "ok")
        self.assertEqual(f["SUB"]["status"], "ok")                 # found inside AAA, fetched too
        self.assertEqual((f["SUB"]["depth"], f["SUB"]["via"]), (1, "AAA"))
        self.assertEqual(f["BBB"]["status"], "blocked")
        self.assertTrue(f["BBB"]["kept_previous"])
        self.assertEqual(json.loads((cache / "BBB.json").read_text()), old)   # untouched
        self.assertEqual(f["CCC"]["status"], "failed")
        self.assertIn("no adapter mapped", f["CCC"]["error"])
        self.assertFalse((cache / "CCC.json").exists())              # never invented
        self.assertEqual(res["by_adapter"]["harvest"], {"blocked": 1, "kept_previous": 1})

    def test_blocked_site_is_not_hammered(self):
        write_list(self.d, [(f"P{i}", f"Purpose Fund {i}", "Purpose Investments") for i in range(5)])
        calls = []

        def refuse(f):
            calls.append(f.ticker)
            raise http.Blocked("HTTP 429 bot check")
        with mock.patch.object(pipeline, "fetch", side_effect=refuse):
            res = pipeline.step_holdings(self.log)
        self.assertEqual(len(calls), 2)                               # block_after = 2
        self.assertEqual(res["by_adapter"]["purpose"]["blocked"], 5)
        self.assertIn("skipped", res["funds"]["P4"]["error"])

    def test_unit_class_uses_base_portfolio(self):
        write_list(self.d, [("AAA", "Alpha Covered Call ETF", "BMO"), ("AAA.T", "Alpha Covered Call ETF", "BMO")])

        def fetch(f):
            if f.ticker == "AAA":
                return Result([adapters.row("RY", "Royal Bank of Canada", 100.0)], "2026-11-27", "u", "full")
            raise http.NoData("no BMO webProfile for this ticker")
        with mock.patch.object(pipeline, "fetch", side_effect=fetch):
            res = pipeline.step_holdings(self.log)
        r = res["funds"]["AAA.T"]
        self.assertEqual((r["status"], r["class_of"]), ("class-of-base", "AAA"))
        c = json.loads((self.d / "holdings-cache" / "AAA.T.json").read_text())
        self.assertIn("same portfolio as AAA", c["scope"])
        self.assertEqual(c["rows"][0]["holding_name"], "Royal Bank of Canada")

    def test_export_and_snapshot(self):
        with mock.patch.object(pipeline, "fetch", side_effect=self.fake_fetch):
            pipeline.step_holdings(self.log)
        out = pipeline.export_issuers(self.log)
        with open(out / "bmo" / "holdings.csv", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual({r["etf_ticker"] for r in rows}, {"AAA", "SUB"})
        r = pipeline.step_snapshot(self.log, out)
        self.assertEqual(r["status"], "ok", r)
        snap = json.loads((self.d / "holdings.json").read_text())
        self.assertEqual(set(snap["funds"]), {"AAA", "SUB"})
        keys = {h["key"] for h in snap["funds"]["AAA"]["holdings"]}
        self.assertIn("SUB", keys)                                   # sub-fund kept as a fund key for look-through

    def test_subfund_detection_ignores_same_ticker_stocks(self):
        uni = {"DLR": {"name": "Global X US Dollar Currency ETF", "issuer": "Global X"}}
        rows = [adapters.row("DLR", "Digital Realty Trust Inc", 3.0)]
        self.assertEqual(pipeline.subfunds(rows, uni, {}, "X"), {})
        rows = [adapters.row("DLR", "Global X US Dollar Currency ETF", 3.0)]
        self.assertEqual(set(pipeline.subfunds(rows, uni, {}, "X")), {"DLR"})
        # fund-like name with "(TICKER)" that Cboe does not list -> same issuer's fund
        rows = [adapters.row("", "GLOBAL X S&P 500 INDEX ETF (USSX.U)", 99.9)]
        self.assertEqual(pipeline.subfunds(rows, uni, {}, "X"), {"USSX.U": {"name": "GLOBAL X S&P 500 INDEX ETF (USSX.U)", "issuer": ""}})


class BootstrapTests(TempData):
    def test_app_notices_a_finished_refresh(self):
        from app.store import Store
        s = Store()
        self.assertFalse(s.status()["data"]["ready"])
        write_list(self.d, [("AAA", "Alpha ETF", "BMO")])
        (self.d / "holdings.json").write_text(json.dumps({"funds": {"AAA": {"holdings": [
            {"key": "RY.TO", "name": "Royal Bank", "weight": 1.0, "kind": "security", "asset": "stock"}]}}}))
        s._checked = 0
        self.assertTrue(s.changed_on_disk())
        s.reload()
        self.assertTrue(s.status()["data"]["ready"])
        s._checked = 0
        self.assertFalse(s.changed_on_disk())

    def test_empty_data_dir_does_not_crash(self):
        from app.store import Store
        s = Store()
        st = s.status()
        self.assertFalse(st["data"]["ready"])
        self.assertTrue(any("Cboe list" in m for m in st["data"]["missing"]))
        self.assertTrue(any("holdings snapshot" in m for m in st["data"]["missing"]))
        self.assertEqual(s.lists()["aum"]["rows"], [])

    def test_corrupt_snapshot_does_not_crash(self):
        write_list(self.d, [("AAA", "Alpha ETF", "BMO")])
        (self.d / "holdings.json").write_text("{not json")
        from app.store import Store
        st = Store().status()
        self.assertFalse(st["data"]["ready"])
        self.assertTrue(any("could not load data" in m for m in st["data"]["missing"]))

    def test_ready_after_build(self):
        write_list(self.d, [("AAA", "Alpha ETF", "BMO")])
        (self.d / "holdings.json").write_text(json.dumps({"funds": {"AAA": {"holdings": [
            {"key": "RY.TO", "name": "Royal Bank", "weight": 1.0, "kind": "security", "asset": "stock"}]}}}))
        (self.d / "refresh").mkdir()
        (self.d / "refresh" / "scheduler.json").write_text(json.dumps({"schedule": "sun 03:00 America/Toronto",
                                                                       "next_run": "2026-12-06T03:00:00-05:00"}))
        from app.store import Store
        st = Store().status()
        self.assertTrue(st["data"]["ready"], st["data"])
        self.assertEqual(st["data"]["scheduler"]["schedule"], "sun 03:00 America/Toronto")


if __name__ == "__main__":
    unittest.main()
