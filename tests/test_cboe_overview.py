"""Offline tests for the Cboe overview writer: rich fields, share classes, FX on refreshed data."""
from __future__ import annotations

import csv
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from refresh import cboe
from tests.test_fx import FX

REPO = Path(__file__).resolve().parent.parent

# search_v2-shaped docs (CAD:aum is the JSON key for the CAD$3axaum request field).
BMAX_DOC = {
    "ticker": "BMAX", "label": "Brompton Enhanced Multi-Asset Income ETF",
    "provider": "Brompton Group", "currency": "CAD", "CAD:aum": 178038000,
    "usd_aum": 127092000, "creationDate": 1666224000, "isin": "CA11221Y1051",
    "allCanadaTickers": ["BMAX"], "expense_ratio": 0.0262, "cboeTraded": False,
}
BEPR_DOC = {
    "ticker": "BEPR", "label": "Brompton Flaherty & Crumrine Enhanced Investment Grade Preferred ETF",
    "provider": "Brompton Group", "currency": "CAD", "CAD:aum": 53718000,
    "usd_aum": 38432000, "creationDate": 1637884800, "isin": "CA11223L1013",
    "allCanadaTickers": ["BEPR"],
}
BEPRU_DOC = {
    "ticker": "BEPR.U", "label": "Brompton Flaherty & Crumrine Enhanced Investment Grade Preferred ETF",
    "provider": "Brompton Group", "currency": "USD", "CAD:aum": 3799076.64,
    "usd_aum": 2718000, "creationDate": 1643932800, "isin": "CA11223L2003",
    "allCanadaTickers": ["BEPR.U"],
}

BMAX_FUNDS = {
    "ticker": "BMAX", "label": "Brompton Enhanced Multi-Asset Income ETF",
    "shareLabel": "Brompton Enhanced Multi-Asset Income ETF - CAD",
    "provider": {"label": "Brompton Group", "url": None},
    "isin": "CA11221Y1051", "creationDate": 1666224000000,
    "expenseRatio": 0.0262, "managementFees": 0, "baseCurrency": "CAD",
    "assetClasses": ["Equity", "Fixed Income"], "shareClass": "D - CAD Share Class",
    "isTradedOnCBOE": False,
}
BMAX_DAILY = {"currency": "CAD", "snap": {"aum": 178038436, "nav": 14.300276, "stamp": 1793664000000}}

BEPR_FUNDS = {
    "ticker": "BEPR",
    "label": "Brompton Flaherty & Crumrine Enhanced Investment Grade Preferred ETF",
    "shareLabel": "Brompton Flaherty & Crumrine Enhanced Investment Grade Preferred ETF - CAD",
    "provider": {"label": "Brompton Group"}, "creationDate": 1637884800000,
    "baseCurrency": "CAD", "assetClasses": ["Equity", "Fixed Income"],
}
BEPR_DAILY = {"currency": "CAD", "snap": {"aum": 53718371, "nav": 8.0634, "stamp": 1793750400000}}

BEPRU_FUNDS = {
    "ticker": "BEPR.U",
    "label": "Brompton Flaherty & Crumrine Enhanced Investment Grade Preferred ETF",
    "shareLabel": "Brompton Flaherty & Crumrine Enhanced Investment Grade Preferred ETF - USD",
    "provider": {"label": "Brompton Group"}, "creationDate": 1643932800000,
    "baseCurrency": "USD", "assetClasses": ["Equity", "Fixed Income"],
    "shareClass": "D - USD Share Class",
}
BEPRU_DAILY = {"currency": "USD", "snap": {"aum": 2718390, "nav": 9.0613, "stamp": 1793750400000}}


def _details(*pairs):
    return {t: {"funds": f, "daily": d} for t, f, d in pairs}


def _clear():
    from app.config import load_config
    load_config.cache_clear()


class IsoTests(unittest.TestCase):
    def test_seconds_and_milliseconds(self):
        self.assertEqual(cboe._iso(1666224000), "2022-10-20")
        self.assertEqual(cboe._iso(1666224000000), "2022-10-20")
        self.assertEqual(cboe._iso("2022-10-20T00:00:00Z"), "2022-10-20")
        self.assertEqual(cboe._iso(None), "")
        self.assertEqual(cboe._iso(""), "")

    def test_search_aum_cad_accepts_either_key(self):
        self.assertEqual(cboe.search_aum_cad({"CAD:aum": 10}), 10)
        self.assertEqual(cboe.search_aum_cad({"CAD$3axaum": 11}), 11)
        self.assertEqual(cboe.search_aum_cad({}), "")


class OverviewRowTests(unittest.TestCase):
    def test_rich_row_keeps_native_aum_currency_as_of_and_inception(self):
        row = cboe.overview_row(
            BMAX_DOC, asset_classes="Equity", funds=BMAX_FUNDS, daily=BMAX_DAILY,
            base_url="https://etfmarket.cboe.com",
        )
        self.assertEqual(row["ticker"], "BMAX")
        self.assertEqual(row["aum"], 178038436)
        self.assertEqual(row["trading_currency"], "CAD")
        self.assertEqual(row["base_currency"], "CAD")
        self.assertEqual(row["nav_aum_as_of"], "2026-11-03")
        self.assertEqual(row["inception_date"], "2022-10-20")
        self.assertEqual(row["asset_classes"], "Equity|Fixed Income")
        self.assertEqual(row["aum_usd"], "")
        self.assertEqual(row["aum_cad"], "")
        self.assertEqual(row["source_url"], "https://etfmarket.cboe.com/canada/en/fund/BMAX")

    def test_usd_share_class_uses_native_usd_aum(self):
        row = cboe.overview_row(BEPRU_DOC, funds=BEPRU_FUNDS, daily=BEPRU_DAILY)
        self.assertEqual(row["ticker"], "BEPR.U")
        self.assertEqual(row["aum"], 2718390)
        self.assertEqual(row["trading_currency"], "USD")
        self.assertEqual(row["nav_aum_as_of"], "2026-11-04")
        self.assertEqual(row["inception_date"], "2022-02-04")
        self.assertEqual(row["aum_usd"], "")
        self.assertEqual(row["aum_cad"], "")

    def test_thin_fallback_when_details_are_missing(self):
        row = cboe.overview_row(BMAX_DOC)
        self.assertEqual(row["ticker"], "BMAX")
        self.assertEqual(row["aum"], "")
        self.assertEqual(row["aum_usd"], 127092000)
        self.assertEqual(row["aum_cad"], 178038000)
        self.assertEqual(row["trading_currency"], "CAD")
        self.assertEqual(row["inception_date"], "2022-10-20")
        self.assertEqual(row["nav_aum_as_of"], "")


class WriteOverviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.old = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = str(self.d)
        _clear()

    def tearDown(self):
        if self.old is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = self.old
        _clear()
        self.tmp.cleanup()

    def _res(self, details=None, universe=None, lst=None):
        return {
            "list": lst if lst is not None else [BMAX_DOC],
            "universe": universe or [BMAX_DOC, BEPR_DOC, BEPRU_DOC],
            "asset_class": {"BMAX": "Equity|Fixed Income", "BEPR": "Equity|Fixed Income",
                            "BEPR.U": "Equity|Fixed Income"},
            "details": details or {},
        }

    def _read_overview(self):
        p = self.d / "cboe-overview" / "fund_overview.csv"
        with open(p, newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))

    def test_write_keeps_aum_cad_as_of_and_share_classes(self):
        details = _details(
            ("BMAX", BMAX_FUNDS, BMAX_DAILY),
            ("BEPR", BEPR_FUNDS, BEPR_DAILY),
            ("BEPR.U", BEPRU_FUNDS, BEPRU_DAILY),
        )
        info = cboe.write(self._res(details=details), today="2026-11-30")
        self.assertFalse(info["overview_kept_previous"])
        rows = {r["ticker"]: r for r in self._read_overview()}
        self.assertIn("BEPR.U", rows)
        self.assertEqual(set(rows), {"BMAX", "BEPR", "BEPR.U"})
        b = rows["BMAX"]
        self.assertEqual(b["aum"], "178038436")
        self.assertEqual(b["trading_currency"], "CAD")
        self.assertEqual(b["nav_aum_as_of"], "2026-11-03")
        self.assertEqual(b["inception_date"], "2022-10-20")
        self.assertEqual(b["aum_usd"], "")
        self.assertEqual(b["aum_cad"], "")
        u = rows["BEPR.U"]
        self.assertEqual(u["aum"], "2718390")
        self.assertEqual(u["trading_currency"], "USD")
        self.assertEqual(u["nav_aum_as_of"], "2026-11-04")
        self.assertEqual(u["inception_date"], "2022-02-04")

    def test_write_does_not_drop_a_previous_share_class(self):
        # First write only BMAX+BEPR, then a second pull without BEPR.U must keep it.
        details = _details(("BMAX", BMAX_FUNDS, BMAX_DAILY), ("BEPR", BEPR_FUNDS, BEPR_DAILY),
                           ("BEPR.U", BEPRU_FUNDS, BEPRU_DAILY))
        cboe.write(self._res(details=details), today="2026-11-29")
        later = self._res(
            details=_details(("BMAX", BMAX_FUNDS, BMAX_DAILY), ("BEPR", BEPR_FUNDS, BEPR_DAILY)),
            universe=[BMAX_DOC, BEPR_DOC],
        )
        cboe.write(later, today="2026-11-30")
        rows = {r["ticker"]: r for r in self._read_overview()}
        self.assertIn("BEPR.U", rows)
        self.assertEqual(rows["BEPR.U"]["aum"], "2718390")

    def test_thin_details_keep_previous_overview(self):
        details = _details(("BMAX", BMAX_FUNDS, BMAX_DAILY), ("BEPR", BEPR_FUNDS, BEPR_DAILY),
                           ("BEPR.U", BEPRU_FUNDS, BEPRU_DAILY))
        cboe.write(self._res(details=details), today="2026-11-29")
        # A later pull with no per-fund details must not replace the rich file.
        info = cboe.write(self._res(details={}), today="2026-11-30")
        self.assertTrue(info["overview_kept_previous"])
        rows = {r["ticker"]: r for r in self._read_overview()}
        self.assertEqual(rows["BMAX"]["aum"], "178038436")
        self.assertEqual(rows["BMAX"]["nav_aum_as_of"], "2026-11-03")
        self.assertIn("BEPR.U", rows)


class StoreOnRefreshedOverviewTests(unittest.TestCase):
    """FX conversion still works when the Store reads a file written by refresh/cboe.write."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.old_data = os.environ.get("DATA_DIR")
        self.old_cfg = os.environ.get("CONFIG")
        os.environ["DATA_DIR"] = str(self.d)
        os.environ["CONFIG"] = str(self.d / "mappings.toml")
        (self.d / "mappings.toml").write_text((REPO / "config" / "mappings.toml").read_text())
        _clear()

    def tearDown(self):
        if self.old_data is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = self.old_data
        if self.old_cfg is None:
            os.environ.pop("CONFIG", None)
        else:
            os.environ["CONFIG"] = self.old_cfg
        _clear()
        self.tmp.cleanup()

    def _set_extras(self, extras):
        text = (self.d / "mappings.toml").read_text()
        block = "[extra_funds]\ntickers = [" + ", ".join(json.dumps(t) for t in extras) + "]"
        text = re.sub(r"\[extra_funds\]\s*tickers\s*=\s*\[[^\]]*\]", block, text, count=1, flags=re.S)
        (self.d / "mappings.toml").write_text(text)
        _clear()

    def _screener(self):
        p = self.d / "cboe-screener" / "list.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["ticker", "fund_name", "issuer", "aum_usd", "inception_date"])
            w.writeheader()
            w.writerow({"ticker": "AAA", "fund_name": "Alpha", "issuer": "X",
                        "aum_usd": "1000000", "inception_date": "2020-01-01"})

    def _fx(self):
        (self.d / "fx-usdcad.json").write_text(json.dumps({
            "series": "FXUSDCAD",
            "observations": [[d, v] for d, v in FX],
        }))

    def test_fx_conversion_works_on_refreshed_overview(self):
        self._set_extras(["BMAX", "BEPR", "BEPR.U"])
        self._screener()
        self._fx()
        details = _details(
            ("BMAX", BMAX_FUNDS, BMAX_DAILY),
            ("BEPR", BEPR_FUNDS, BEPR_DAILY),
            ("BEPR.U", BEPRU_FUNDS, BEPRU_DAILY),
        )
        cboe.write({
            "list": [{"ticker": "AAA", "label": "Alpha", "provider": "X", "usd_aum": 1000000,
                      "creationDate": 1577836800}],
            "universe": [BMAX_DOC, BEPR_DOC, BEPRU_DOC],
            "asset_class": {},
            "details": details,
        }, today="2026-11-30")
        from app.store import Store
        s = Store()
        self.assertNotIn("BEPR.U", s.list_meta.get("extra_missing_overview") or [])
        b = s.summaries["BMAX"]
        self.assertEqual(b["aum_cad"], 178038436)
        self.assertEqual(b["aum_as_of"], "2026-11-03")
        self.assertAlmostEqual(b["aum"], 178038436 / 1.3872)
        self.assertTrue(b["aumFx"]["converted"])
        self.assertEqual(b["aumFx"]["rate"], 1.3872)
        u = s.summaries["BEPR.U"]
        self.assertEqual(u["aum"], 2718390)
        self.assertIsNone(u.get("aum_cad"))
        self.assertNotIn("aumFx", u)
        self.assertEqual(u["currency"], "USD")

    def test_thin_overview_keeps_published_usd_and_does_not_convert(self):
        self._set_extras(["BMAX"])
        self._screener()
        self._fx()
        # No previous file, no details: write() falls back to the thin search_v2 columns.
        cboe.write({
            "list": [{"ticker": "AAA", "label": "Alpha", "provider": "X", "usd_aum": 1000000,
                      "creationDate": 1577836800}],
            "universe": [BMAX_DOC],
            "asset_class": {},
            "details": {},
        }, today="2026-11-30")
        with (self.d / "cboe-overview" / "fund_overview.csv").open() as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(rows[0]["aum_usd"], "127092000")
        self.assertEqual(rows[0]["aum_cad"], "178038000")
        from app.store import Store
        s = Store()
        b = s.summaries["BMAX"]
        self.assertEqual(b["aum"], 127092000)
        self.assertEqual(b["aum_cad"], 178038000)
        self.assertNotIn("aumFx", b)  # both figures present: published USD wins

    def test_handwritten_thin_aum_usd_only_is_unchanged(self):
        # An older refresh file that has only aum_usd still loads the same way.
        self._set_extras(["BMAX"])
        self._screener()
        self._fx()
        p = self.d / "cboe-overview" / "fund_overview.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["ticker", "name", "issuer", "asset_classes",
                                               "inception_date", "all_canada_tickers", "aum_usd"])
            w.writeheader()
            w.writerow({"ticker": "BMAX", "name": "BMAX", "issuer": "Brompton",
                        "asset_classes": "", "inception_date": "2022-10-20",
                        "all_canada_tickers": "BMAX", "aum_usd": "123580000"})
        from app.store import Store
        s = Store()
        b = s.summaries["BMAX"]
        self.assertEqual(b["aum"], 123580000)
        self.assertIsNone(b["aum_cad"])
        self.assertEqual(b["aum_as_of"], "")
        self.assertNotIn("aumFx", b)


if __name__ == "__main__":
    unittest.main()
