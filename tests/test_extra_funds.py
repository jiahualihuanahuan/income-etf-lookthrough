"""[extra_funds] in mappings.toml: parsing, list merge, no-duplicates, share classes, em dash."""
from __future__ import annotations

import csv
import json
import os
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _clear_config():
    from app.config import load_config
    load_config.cache_clear()


class ConfigParsingTests(unittest.TestCase):
    def test_extra_funds_section_is_documented_and_loads(self):
        text = (REPO / "config" / "mappings.toml").read_text()
        self.assertIn("[extra_funds]", text)
        self.assertIn("How to add a ticker", text)
        self.assertIn("A ticker that is already on the screener is ignored", text)
        # Isolate from other tests that may point CONFIG at a temp file.
        old = os.environ.get("CONFIG")
        os.environ.pop("CONFIG", None)
        _clear_config()
        try:
            from app.config import extra_fund_tickers
            self.assertEqual(
                extra_fund_tickers(),
                ["BMAX", "HBIE", "BEPR", "BEPR.U", "GRCC", "HBIG"],
            )
        finally:
            if old is None:
                os.environ.pop("CONFIG", None)
            else:
                os.environ["CONFIG"] = old
            _clear_config()


def _write_screener(d: Path, rows: list[dict]):
    p = d / "cboe-screener" / "cboe-canada-etf-screener-options-strategies-2026-11-30.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    fields = ["ticker", "fund_name", "issuer", "aum_usd", "inception_date"]
    with open(p, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})


def _write_overview(d: Path, rows: list[dict], fields=None):
    p = d / "cboe-overview" / "fund_overview.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    fields = fields or [
        "ticker", "name", "issuer", "asset_classes", "aum", "aum_usd",
        "inception_date", "base_currency", "trading_currency", "nav_aum_as_of",
    ]
    with open(p, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})


def _write_holdings(d: Path, tickers: list[str]):
    funds = {}
    for t in tickers:
        funds[t] = {
            "asOf": "2026-09-30", "source": "test", "issuer": "X",
            "complete": True, "scope": "full",
            "holdings": [
                {"key": "RY.TO", "name": "Royal Bank", "weight": 0.6, "kind": "security", "asset": "stock"},
                {"key": "TD.TO", "name": "TD Bank", "weight": 0.4, "kind": "security", "asset": "stock"},
            ],
        }
    (d / "holdings.json").write_text(json.dumps({"funds": funds, "generated": "test"}))


def _write_prices(d: Path, tickers: list[str]):
    from datetime import date, timedelta
    pdir = d / "prices"
    pdir.mkdir(parents=True, exist_ok=True)
    # Start on/after Cboe inception dates used in these fixtures so the Sharpe
    # window is not empty after the inception cutoff.
    d0 = date(2022, 10, 20)
    dates, px, p = [], [], 100.0
    for i in range(40):
        dates.append((d0 + timedelta(days=i)).isoformat())
        px.append(p)
        p *= 1.01 if i % 2 == 0 else 0.995
    for t in tickers:
        (pdir / f"{t}.json").write_text(json.dumps({
            "symbol": f"{t}.TO", "firstTradeDate": dates[0],
            "dates": dates, "adjclose": px,
        }))
    (d / "riskfree.json").write_text(json.dumps({
        "series": "TB.CDN.90D.MID",
        "observations": [["2000-01-01", 3.0]],
    }))


def _slim_mappings(dest: Path, tickers: list[str], src: Path | None = None):
    """Copy the repo mappings and replace [extra_funds].tickers."""
    import re
    text = (src or REPO / "config" / "mappings.toml").read_text()
    block = "[extra_funds]\ntickers = [" + ", ".join(json.dumps(t) for t in tickers) + "]\n"
    if "[extra_funds]" in text:
        text = re.sub(r"\[extra_funds\]\s*tickers\s*=\s*\[[^\]]*\]", block.strip(), text, count=1, flags=re.S)
    else:
        text += "\n" + block
    dest.write_text(text)


class ExtraFundsFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.cfg_path = self.d / "mappings.toml"
        self.old_data = os.environ.get("DATA_DIR")
        self.old_cfg = os.environ.get("CONFIG")
        os.environ["DATA_DIR"] = str(self.d)
        os.environ["CONFIG"] = str(self.cfg_path)
        _clear_config()

    def tearDown(self):
        if self.old_data is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = self.old_data
        if self.old_cfg is None:
            os.environ.pop("CONFIG", None)
        else:
            os.environ["CONFIG"] = self.old_cfg
        _clear_config()
        self.tmp.cleanup()

    def _boot(self, extras, screener, overview, holdings=None, prices=None, ov_fields=None):
        _slim_mappings(self.cfg_path, extras)
        _clear_config()
        _write_screener(self.d, screener)
        _write_overview(self.d, overview, fields=ov_fields)
        if holdings is not None:
            _write_holdings(self.d, holdings)
        if prices is not None:
            _write_prices(self.d, prices)
        from app.store import Store
        return Store()


class LoadAndListsTests(ExtraFundsFixture):
    def test_extra_fund_appears_in_all_three_lists(self):
        s = self._boot(
            extras=["BMAX"],
            screener=[{"ticker": "AAA", "fund_name": "Alpha", "issuer": "X", "aum_usd": "1000000", "inception_date": "2020-01-01"}],
            overview=[{
                "ticker": "BMAX", "name": "Brompton Enhanced Multi-Asset Income ETF", "issuer": "Brompton Group",
                "asset_classes": "Equity|Fixed Income", "aum_usd": "50000000", "inception_date": "2022-10-20",
                "trading_currency": "USD", "nav_aum_as_of": "2026-11-03",
            }],
            holdings=["AAA", "BMAX"],
            prices=["AAA", "BMAX"],
        )
        rows, meta = __import__("app.store", fromlist=["load_cboe_list"]).load_cboe_list()
        by = {r["ticker"]: r for r in rows}
        self.assertIn("BMAX", by)
        self.assertEqual(by["BMAX"]["name"], "Brompton Enhanced Multi-Asset Income ETF")
        self.assertEqual(by["BMAX"]["aum"], 50_000_000)
        self.assertEqual(by["BMAX"]["inception"], "2022-10-20")
        self.assertTrue(by["BMAX"]["extra"])
        self.assertEqual(meta["extra_added"], ["BMAX"])
        self.assertEqual(meta["extra_already_on_screener"], [])

        L = s.lists()
        self.assertIn("BMAX", {r["ticker"] for r in L["aum"]["rows"]})
        self.assertIn("BMAX", {r["ticker"] for r in L["diversification"]["rows"]})
        self.assertIn("BMAX", {r["ticker"] for r in L["performance"]["rows"]})
        # Look-through and picker (onList) see it too.
        f = s.fund("BMAX")
        self.assertIsNotNone(f)
        self.assertTrue(f["summary"]["onList"])
        self.assertTrue(f["summary"]["hasHoldings"])
        self.assertIsNotNone(f["lookthrough"])
        self.assertEqual(f["summary"]["inceptionSource"], "Cboe fund overview")

    def test_already_on_screener_is_a_noop(self):
        s = self._boot(
            extras=["HBIE", "BMAX"],
            screener=[{
                "ticker": "HBIE", "fund_name": "Harvest Balanced Income & Growth Enhanced ETF",
                "issuer": "Harvest Portfolios Group", "aum_usd": "9204000", "inception_date": "2024-04-15",
            }],
            overview=[
                {"ticker": "HBIE", "name": "SHOULD NOT REPLACE SCREENER NAME", "issuer": "Harvest",
                 "aum": "1", "trading_currency": "CAD", "inception_date": "1999-01-01"},
                {"ticker": "BMAX", "name": "Brompton Enhanced Multi-Asset Income ETF", "issuer": "Brompton Group",
                 "aum": "178038436", "trading_currency": "CAD", "inception_date": "2022-10-20"},
            ],
        )
        from app.store import load_cboe_list
        rows, meta = load_cboe_list()
        tickers = [r["ticker"] for r in rows]
        self.assertEqual(tickers.count("HBIE"), 1)
        self.assertEqual(meta["extra_already_on_screener"], ["HBIE"])
        self.assertEqual(meta["extra_added"], ["BMAX"])
        hbie = next(r for r in rows if r["ticker"] == "HBIE")
        self.assertEqual(hbie["name"], "Harvest Balanced Income & Growth Enhanced ETF")
        self.assertEqual(hbie["aum"], 9_204_000)
        self.assertEqual(hbie["inception"], "2024-04-15")
        self.assertFalse(hbie.get("extra"))
        # Both appear in the lists (BMAX in AUM unranked: CAD overview AUM is not treated as USD).
        L = s.lists()
        ranked = {r["ticker"] for r in L["aum"]["rows"]}
        unranked = {r["ticker"] for r in L["aum"]["unranked"]}
        self.assertIn("HBIE", ranked)
        self.assertIn("BMAX", unranked)
        self.assertNotIn("BMAX", ranked)

    def test_bepr_u_nests_under_bepr(self):
        s = self._boot(
            extras=["BEPR", "BEPR.U"],
            screener=[{"ticker": "AAA", "fund_name": "Alpha", "issuer": "X", "aum_usd": "1000000", "inception_date": "2020-01-01"}],
            overview=[
                {"ticker": "BEPR", "name": "Brompton Flaherty & Crumrine Enhanced Investment Grade Preferred ETF",
                 "issuer": "Brompton Group", "aum": "53718371", "trading_currency": "CAD",
                 "inception_date": "2021-11-26", "nav_aum_as_of": "2026-11-04"},
                {"ticker": "BEPR.U", "name": "Brompton Flaherty & Crumrine Enhanced Investment Grade Preferred ETF",
                 "issuer": "Brompton Group", "aum": "2718390", "trading_currency": "USD",
                 "inception_date": "2022-02-04", "nav_aum_as_of": "2026-11-04"},
            ],
            holdings=["AAA", "BEPR", "BEPR.U"],
        )
        L = s.lists()
        for key in ("aum", "diversification", "performance"):
            by = {r["ticker"]: r for r in L[key]["rows"] + L[key].get("unranked", [])}
            self.assertIn("BEPR", by, key)
            self.assertNotIn("BEPR.U", by, key)
            self.assertEqual([c["ticker"] for c in by["BEPR"]["classes"]], ["BEPR", "BEPR.U"])
        # Group USD AUM is not a partial sum of the USD class alone.
        aum_by = {r["ticker"]: r for r in L["aum"]["unranked"]}
        self.assertIn("BEPR", aum_by)
        self.assertIsNone(aum_by["BEPR"]["aum"])
        self.assertIn("sum incomplete", aum_by["BEPR"]["groupInfo"]["aum"])
        # Child keeps its own USD AUM; parent Sharpe/div come from the main class.
        bepr = aum_by["BEPR"]
        self.assertEqual(bepr["classes"][1]["ticker"], "BEPR.U")
        self.assertEqual(bepr["classes"][1]["aum"], 2_718_390)
        self.assertIsNone(bepr["classes"][0]["aum"])

    def test_em_dash_fields_stay_empty_when_overview_is_missing_values(self):
        # No aum, no inception, no currency — the loader must not invent any of them.
        s = self._boot(
            extras=["NEWX"],
            screener=[{"ticker": "AAA", "fund_name": "Alpha", "issuer": "X", "aum_usd": "1000000", "inception_date": "2020-01-01"}],
            overview=[{"ticker": "NEWX", "name": "New Fund", "issuer": "Someone"}],
            ov_fields=["ticker", "name", "issuer", "asset_classes", "aum", "inception_date",
                       "base_currency", "trading_currency"],
        )
        from app.store import load_cboe_list
        rows, _ = load_cboe_list()
        r = next(x for x in rows if x["ticker"] == "NEWX")
        self.assertEqual(r["name"], "New Fund")
        self.assertIsNone(r["aum"])
        self.assertIsNone(r["aum_cad"])
        self.assertEqual(r["inception"], "")
        self.assertEqual(r["currency"], "")
        L = s.lists()
        un = next(x for x in L["aum"]["unranked"] if x["ticker"] == "NEWX")
        self.assertIsNone(un["aum"])
        self.assertEqual(un["inception"], "")
        self.assertEqual(un["unrankedReason"], "AUM not in the Cboe fund overview")
        # The UI money() helper already renders null AUM as an em dash; same for blank inception.

    def test_cad_overview_aum_is_not_treated_as_usd(self):
        from app.store import load_cboe_list
        self._boot(
            extras=["BMAX"],
            screener=[{"ticker": "AAA", "fund_name": "Alpha", "issuer": "X", "aum_usd": "1", "inception_date": "2020-01-01"}],
            overview=[{
                "ticker": "BMAX", "name": "Brompton Enhanced Multi-Asset Income ETF", "issuer": "Brompton",
                "aum": "178038436", "trading_currency": "CAD", "inception_date": "2022-10-20",
                "nav_aum_as_of": "2026-11-03",
            }],
        )
        r = next(x for x in load_cboe_list()[0] if x["ticker"] == "BMAX")
        self.assertIsNone(r["aum"])
        self.assertEqual(r["aum_cad"], 178_038_436)
        self.assertEqual(r["currency"], "CAD")

    def test_list_tickers_includes_extra_funds(self):
        self._boot(
            extras=["BMAX", "HBIE"],
            screener=[{"ticker": "HBIE", "fund_name": "Harvest", "issuer": "Harvest", "aum_usd": "1", "inception_date": "2024-04-15"},
                      {"ticker": "AAA", "fund_name": "Alpha", "issuer": "X", "aum_usd": "2", "inception_date": "2020-01-01"}],
            overview=[{"ticker": "BMAX", "name": "BMAX", "issuer": "Brompton", "aum": "1", "trading_currency": "CAD"}],
        )
        from refresh.pipeline import list_tickers
        ts = list_tickers()
        self.assertIn("AAA", ts)
        self.assertIn("HBIE", ts)
        self.assertIn("BMAX", ts)
        self.assertEqual(ts.count("HBIE"), 1)


class ExtraFundTickersHelperTests(unittest.TestCase):
    def test_dedupes_and_normalizes(self):
        from app.config import extra_fund_tickers
        cfg = {"extra_funds": {"tickers": ["bmax", "BMAX", " BEPR.U ", "", "HBIE"]}}
        self.assertEqual(extra_fund_tickers(cfg), ["BMAX", "BEPR.U", "HBIE"])

    def test_missing_section_is_empty(self):
        from app.config import extra_fund_tickers
        self.assertEqual(extra_fund_tickers({}), [])
        self.assertEqual(extra_fund_tickers({"extra_funds": {}}), [])


if __name__ == "__main__":
    unittest.main()
