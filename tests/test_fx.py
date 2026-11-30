"""Bank of Canada FXUSDCAD lookup and CAD-to-USD AUM conversion (offline, no network)."""
from __future__ import annotations

import csv
import json
import os
import tempfile
import unittest
from pathlib import Path

from app.share_classes import group_rows
from app.valet import cad_to_usd, parse_observations, rate_on_or_before
from tests.test_share_classes import row, sc

REPO = Path(__file__).resolve().parent.parent

# Sorted mock series: a Friday, then a Monday, then mid-week.
FX = [
    ("2026-10-30", 1.4000),  # Friday
    ("2026-11-02", 1.3900),  # Monday
    ("2026-11-03", 1.3872),  # Tuesday
]


class RateLookupTests(unittest.TestCase):
    def test_exact_date(self):
        self.assertEqual(rate_on_or_before(FX, "2026-11-03"), ("2026-11-03", 1.3872))

    def test_nearest_earlier_business_day(self):
        # Saturday 2026-10-31 and Sunday 2026-11-01 -> Friday 2026-10-30.
        self.assertEqual(rate_on_or_before(FX, "2026-10-31"), ("2026-10-30", 1.4000))
        self.assertEqual(rate_on_or_before(FX, "2026-11-01"), ("2026-10-30", 1.4000))

    def test_before_first_observation_is_none(self):
        self.assertIsNone(rate_on_or_before(FX, "2026-10-29"))
        self.assertIsNone(rate_on_or_before(FX, "1990-01-01"))

    def test_empty_or_blank_is_none(self):
        self.assertIsNone(rate_on_or_before([], "2026-11-03"))
        self.assertIsNone(rate_on_or_before(FX, ""))

    def test_parse_valet_payload(self):
        payload = {"observations": [
            {"d": "2026-11-03", "FXUSDCAD": {"v": "1.3872"}},
            {"d": "2026-11-02", "FXUSDCAD": {"v": "1.3900"}},
            {"d": "2026-11-01", "FXUSDCAD": {"v": None}},  # holiday / blank, skipped
        ]}
        obs = parse_observations(payload, "FXUSDCAD")
        self.assertEqual(obs, [("2026-11-02", 1.3900), ("2026-11-03", 1.3872)])


class ConvertTests(unittest.TestCase):
    def test_converts_with_tooltip_fields(self):
        r = cad_to_usd(178_038_436, "2026-11-03", FX, "FXUSDCAD")
        self.assertAlmostEqual(r["aum"], 178_038_436 / 1.3872)
        fx = r["aumFx"]
        self.assertTrue(fx["converted"])
        self.assertEqual(fx["cad"], 178_038_436)
        self.assertEqual(fx["rate"], 1.3872)
        self.assertEqual(fx["rateDate"], "2026-11-03")
        self.assertEqual(fx["asOf"], "2026-11-03")
        self.assertEqual(fx["series"], "FXUSDCAD")

    def test_uses_nearest_earlier_rate(self):
        r = cad_to_usd(1000, "2026-11-01", FX, "FXUSDCAD")
        self.assertAlmostEqual(r["aum"], 1000 / 1.4000)
        self.assertEqual(r["aumFx"]["rateDate"], "2026-10-30")
        self.assertEqual(r["aumFx"]["asOf"], "2026-11-01")

    def test_no_as_of_date(self):
        r = cad_to_usd(1000, "", FX, "FXUSDCAD")
        self.assertIn("error", r)
        self.assertNotIn("aum", r)
        self.assertIn("as-of", r["error"].lower())

    def test_missing_series_file(self):
        r = cad_to_usd(1000, "2026-11-03", [], "FXUSDCAD")
        self.assertIn("error", r)
        self.assertIn("not downloaded", r["error"])

    def test_no_observation_on_or_before(self):
        r = cad_to_usd(1000, "2020-01-01", FX, "FXUSDCAD")
        self.assertIn("error", r)
        self.assertIn("on or before 2020-01-01", r["error"])
        self.assertNotIn("aum", r)

    def test_non_positive_rate_is_rejected(self):
        r = cad_to_usd(1000, "2026-11-03", [("2026-11-03", 0.0)], "FXUSDCAD")
        self.assertIn("error", r)
        self.assertNotIn("aum", r)


class GroupSumAfterConversionTests(unittest.TestCase):
    def test_mixed_family_sums_after_conversion(self):
        cfg = sc(group_aum="sum", group_sharpe="main", group_diversification="main")
        cad = 53_718_371
        rate = 1.3872
        bepr = row("BEPR", cad / rate, sharpe=0.4, effective_n=None, inception="2021-11-26", aum_cad=cad)
        bepr["aumFx"] = {"converted": True, "cad": cad, "rate": rate, "rateDate": "2026-11-04",
                         "asOf": "2026-11-04", "series": "FXUSDCAD"}
        bepr_u = row("BEPR.U", 2_718_390, sharpe=0.3, inception="2022-02-04")
        g = group_rows([bepr, bepr_u], cfg)[0]
        self.assertEqual(g["ticker"], "BEPR")
        self.assertAlmostEqual(g["aum"], cad / rate + 2_718_390)
        self.assertTrue(g["aumFx"]["converted"])
        by = {m["ticker"]: m for m in g["aumFx"]["members"]}
        self.assertEqual(by["BEPR"]["cad"], cad)
        self.assertEqual(by["BEPR"]["rate"], rate)
        self.assertEqual(by["BEPR.U"]["aum"], 2_718_390)
        self.assertNotIn("cad", by["BEPR.U"])
        self.assertEqual([c["ticker"] for c in g["classes"]], ["BEPR", "BEPR.U"])


def _clear():
    from app.config import load_config
    load_config.cache_clear()


def _slim_mappings(dest: Path):
    dest.write_text((REPO / "config" / "mappings.toml").read_text())


def _write_screener(d: Path, rows):
    p = d / "cboe-screener" / "list.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["ticker", "fund_name", "issuer", "aum_usd", "inception_date"])
        w.writeheader()
        for r in rows:
            w.writerow(r)


def _write_overview(d: Path, rows):
    p = d / "cboe-overview" / "fund_overview.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    fields = ["ticker", "name", "issuer", "aum", "trading_currency", "inception_date", "nav_aum_as_of"]
    with open(p, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})


class StoreFxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.old_data = os.environ.get("DATA_DIR")
        self.old_cfg = os.environ.get("CONFIG")
        os.environ["DATA_DIR"] = str(self.d)
        os.environ["CONFIG"] = str(self.d / "mappings.toml")
        _slim_mappings(self.d / "mappings.toml")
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

    def _write_fx(self, observations=None):
        (self.d / "fx-usdcad.json").write_text(json.dumps({
            "series": "FXUSDCAD",
            "observations": observations or [[d, v] for d, v in FX],
        }))

    def _boot(self, extras, overview, fx=True):
        # Point extra_funds at the test tickers by rewriting the copy.
        import re
        text = (self.d / "mappings.toml").read_text()
        block = "[extra_funds]\ntickers = [" + ", ".join(json.dumps(t) for t in extras) + "]"
        text = re.sub(r"\[extra_funds\]\s*tickers\s*=\s*\[[^\]]*\]", block, text, count=1, flags=re.S)
        (self.d / "mappings.toml").write_text(text)
        _clear()
        _write_screener(self.d, [{"ticker": "AAA", "fund_name": "Alpha", "issuer": "X",
                                  "aum_usd": "1000000", "inception_date": "2020-01-01"}])
        _write_overview(self.d, overview)
        if fx:
            self._write_fx()
        from app.store import Store
        return Store()

    def test_converted_aum_has_tooltip_data_and_is_ranked(self):
        s = self._boot(["BMAX"], [{
            "ticker": "BMAX", "name": "Brompton Enhanced Multi-Asset Income ETF", "issuer": "Brompton",
            "aum": "178038436", "trading_currency": "CAD", "inception_date": "2022-10-20",
            "nav_aum_as_of": "2026-11-03",
        }])
        L = s.lists()
        ranked = {r["ticker"]: r for r in L["aum"]["rows"]}
        self.assertIn("BMAX", ranked)
        r = ranked["BMAX"]
        self.assertAlmostEqual(r["aum"], 178_038_436 / 1.3872)
        self.assertEqual(r["aum_cad"], 178_038_436)
        fx = r["aumFx"]
        self.assertTrue(fx["converted"])
        self.assertEqual(fx["cad"], 178_038_436)
        self.assertEqual(fx["rate"], 1.3872)
        self.assertEqual(fx["rateDate"], "2026-11-03")
        self.assertEqual(fx["series"], "FXUSDCAD")

    def test_mixed_family_is_ranked_as_a_sum(self):
        s = self._boot(["BEPR", "BEPR.U"], [
            {"ticker": "BEPR", "name": "BEPR", "issuer": "Brompton", "aum": "53718371",
             "trading_currency": "CAD", "inception_date": "2021-11-26", "nav_aum_as_of": "2026-11-03"},
            {"ticker": "BEPR.U", "name": "BEPR", "issuer": "Brompton", "aum": "2718390",
             "trading_currency": "USD", "inception_date": "2022-02-04", "nav_aum_as_of": "2026-11-03"},
        ])
        L = s.lists()
        ranked = {r["ticker"]: r for r in L["aum"]["rows"]}
        self.assertIn("BEPR", ranked)
        self.assertNotIn("BEPR.U", ranked)
        r = ranked["BEPR"]
        self.assertAlmostEqual(r["aum"], 53_718_371 / 1.3872 + 2_718_390)
        self.assertTrue(r["aumFx"]["converted"])
        self.assertEqual([c["ticker"] for c in r["classes"]], ["BEPR", "BEPR.U"])
        self.assertAlmostEqual(r["classes"][0]["aum"], 53_718_371 / 1.3872)
        self.assertEqual(r["classes"][1]["aum"], 2_718_390)

    def test_fetch_failure_leaves_fund_unranked(self):
        s = self._boot(["BMAX"], [{
            "ticker": "BMAX", "name": "BMAX", "issuer": "Brompton", "aum": "178038436",
            "trading_currency": "CAD", "inception_date": "2022-10-20", "nav_aum_as_of": "2026-11-03",
        }], fx=False)
        L = s.lists()
        ranked = {r["ticker"] for r in L["aum"]["rows"]}
        un = {r["ticker"]: r for r in L["aum"]["unranked"]}
        self.assertNotIn("BMAX", ranked)
        self.assertIn("BMAX", un)
        self.assertIsNone(un["BMAX"]["aum"])
        self.assertIn("not downloaded", un["BMAX"]["unrankedReason"])
        self.assertNotIn("aumFx", un["BMAX"])


if __name__ == "__main__":
    unittest.main()
