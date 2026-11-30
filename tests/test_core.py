"""Offline unit tests (no network, no data dir needed). Run: python3 -m unittest -v"""
import math
import unittest

from app.lookthrough import compose
from app.normalize import asset_of, classify, norm_name, split_ticker
from app.sharpe import sharpe


def h(key, w, name=None, kind="security", asset="stock"):
    return {"key": key, "name": name or key, "weight": w, "kind": kind, "asset": asset}


class TickerTests(unittest.TestCase):
    def test_split(self):
        self.assertEqual(split_ticker("BNS CN EQUITY"), ("BNS", "CA"))
        self.assertEqual(split_ticker("RY.TO"), ("RY", "CA"))
        self.assertEqual(split_ticker("XTSE:BDIV"), ("BDIV", "CA"))
        self.assertEqual(split_ticker("AAPL US"), ("AAPL", "US"))
        self.assertEqual(split_ticker("XUS.U"), ("XUS.U", None))
        self.assertEqual(split_ticker("LLHE CN"), ("LLHE", "CA"))

    def test_names(self):
        self.assertEqual(norm_name("Apple Inc."), norm_name("APPLE INC"))

    def test_classify(self):
        self.assertEqual(classify("Cash and other assets and liabilities"), "cash")
        self.assertEqual(classify("Written Options"), "derivative")
        self.assertEqual(classify("Other holdings (no ticker match)"), "other")
        self.assertEqual(classify("Royal Bank of Canada", "RY"), "security")
        self.assertEqual(classify("X", "", "Forwards"), "derivative")


class LookthroughTests(unittest.TestCase):
    FUNDS = {
        "TOP": {"holdings": [h("A", 0.5), h("B", 0.3), h("CASH", 0.05, "Cash", "cash")], "complete": True},  # 15% undisclosed
        "A": {"holdings": [h("X", 0.6), h("Y", 0.4)], "complete": True},
        "B": {"holdings": [h("X", 0.5), h("Z", 0.25), h("UNK", 0.25, "Mystery Income ETF")], "complete": False},
        "LOOP": {"holdings": [h("LOOP", 1.0)], "complete": True},
    }

    def run_ok(self, t):
        return compose(t, self.FUNDS, {}, {"TOP", "A", "B", "LOOP"})

    def test_weights_multiply_and_merge(self):
        r = self.run_ok("TOP")
        w = {l["key"]: l["weight"] for l in r["leaves"] if l["bucket"] == "security"}
        self.assertAlmostEqual(w["X"], 0.5 * 0.6 + 0.3 * 0.5)  # merged across two paths
        self.assertAlmostEqual(w["Y"], 0.2)
        self.assertAlmostEqual(w["Z"], 0.075)

    def test_buckets_sum_to_one(self):
        r = self.run_ok("TOP")
        self.assertAlmostEqual(sum(r["buckets"].values()), 1.0)
        self.assertAlmostEqual(r["buckets"]["other"], 0.15)
        self.assertAlmostEqual(r["buckets"]["unresolved"], 0.075)  # never estimated
        self.assertAlmostEqual(r["buckets"]["cash"], 0.05)
        self.assertFalse(r["allComplete"])

    def test_effective_n(self):
        r = self.run_ok("TOP")
        sec = [0.45, 0.2, 0.075]
        s = sum(sec)
        self.assertAlmostEqual(r["effectiveN"], 1 / sum((x / s) ** 2 for x in sec))

    def test_stocks_only_hhi(self):
        funds = {
            "MIX": {"holdings": [h("S1", 0.3), h("S2", 0.1), h("BOND", 0.4, "Canada 2.5% 2030", asset="nonstock"),
                                 h("Q", 0.1, "Mystery holding", asset="unclassified"), h("CASH", 0.1, "Cash", "cash")],
                    "complete": True},
        }
        r = compose("MIX", funds, {}, {"MIX"})
        # 1/HHI over the two stocks only, re-normalized: weights 0.75 / 0.25 -> 1 / (0.5625 + 0.0625) = 1.6
        self.assertAlmostEqual(r["effectiveN"], 1.6)
        self.assertEqual(r["stockCount"], 2)
        self.assertAlmostEqual(r["stockShare"], 0.4)
        self.assertAlmostEqual(r["nonStockShare"], 0.4)
        self.assertAlmostEqual(r["unclassifiedShare"], 0.1)

    def test_no_stocks(self):
        funds = {"BONDS": {"holdings": [h("B1", 0.5, asset="nonstock"), h("B2", 0.5, asset="nonstock")], "complete": True}}
        self.assertIsNone(compose("BONDS", funds, {}, {"BONDS"})["effectiveN"])

    def test_cycle(self):
        r = self.run_ok("LOOP")
        self.assertAlmostEqual(r["buckets"]["unresolved"], 1.0)
        self.assertTrue(r["notes"])


class AssetClassTests(unittest.TestCase):
    def test_order(self):
        self.assertEqual(asset_of("Royal Bank", "Equity")[0], "stock")
        self.assertEqual(asset_of("Canada Govt", "Fixed Income")[0], "nonstock")
        self.assertEqual(asset_of("Anything", "", True)[0], "nonstock")              # coupon/maturity
        self.assertEqual(asset_of("ENBRIDGE 4.5% 06/15/2031")[0], "nonstock")       # name pattern
        self.assertEqual(asset_of("Dividend 15 Split Corp. Preferred Shares")[0], "nonstock")
        self.assertEqual(asset_of("Royal Bank", "", False, "Equity")[0], "stock")    # fund-level fallback
        self.assertEqual(asset_of("Royal Bank", "", False, "Equity|Fixed Income")[0], "unclassified")
        self.assertEqual(asset_of("Royal Bank")[0], "unclassified")                  # never assumed


class SharpeTests(unittest.TestCase):
    def test_needs_frequency(self):
        self.assertIn("error", sharpe({"dates": [], "adjclose": []}, [("2001-01-01", 2.0)], {"return_frequency": ""}))

    def test_known_value(self):
        # Alternating +2% / 0% monthly with a flat 1.2% T-bill.
        dates, px, p = [], [], 100.0
        for i in range(25):
            y, m = 2020 + i // 12, i % 12 + 1
            dates.append(f"{y}-{m:02d}-28")
            px.append(p)
            p *= 1.02 if i % 2 == 0 else 1.0
        rf = [("2000-01-01", 1.2)]
        r = sharpe({"dates": dates, "adjclose": px}, rf,
                   {"return_frequency": "monthly", "risk_free_conversion": "simple", "min_periods": 12})
        ex = [(0.02 if i % 2 == 0 else 0.0) - 0.001 for i in range(24)]
        mean = sum(ex) / 24
        sd = math.sqrt(sum((x - mean) ** 2 for x in ex) / 23)
        self.assertAlmostEqual(r["sharpe"], mean / sd * math.sqrt(12))
        self.assertEqual(r["periods"], 24)

    def test_inception_discards_earlier_yahoo_prices(self):
        # Monthly prices from 2020-01 through 2021-12. Cutting at 2021-01-28 keeps 12 months.
        dates, px, p = [], [], 100.0
        for i in range(24):
            y, m = 2020 + i // 12, i % 12 + 1
            dates.append(f"{y}-{m:02d}-28")
            px.append(p)
            p *= 1.02 if i % 2 == 0 else 1.0
        rf = [("2000-01-01", 1.2)]
        params = {"return_frequency": "monthly", "risk_free_conversion": "simple", "min_periods": 6}
        full = sharpe({"dates": dates, "adjclose": px}, rf, params)
        cut = sharpe({"dates": dates, "adjclose": px}, rf, params, inception="2021-01-28")
        self.assertEqual(full["periods"], 23)
        self.assertEqual(cut["start"], "2021-01-28")
        self.assertEqual(cut["end"], "2021-12-28")
        self.assertEqual(cut["periods"], 11)
        self.assertIn("discarded", cut["note"])
        self.assertNotAlmostEqual(cut["sharpe"], full["sharpe"])
        # Years are measured from the first remaining price (the inception date here).
        from datetime import date
        expected = (date(2021, 12, 28) - date(2021, 1, 28)).days / 365.25
        self.assertAlmostEqual(cut["years"], expected, places=2)

    def test_no_cboe_inception_keeps_full_yahoo_window(self):
        dates, px, p = [], [], 100.0
        for i in range(24):
            y, m = 2020 + i // 12, i % 12 + 1
            dates.append(f"{y}-{m:02d}-28")
            px.append(p)
            p *= 1.02 if i % 2 == 0 else 1.0
        rf = [("2000-01-01", 1.2)]
        params = {"return_frequency": "monthly", "risk_free_conversion": "simple", "min_periods": 6}
        full = sharpe({"dates": dates, "adjclose": px}, rf, params)
        same = sharpe({"dates": dates, "adjclose": px}, rf, params, inception="")
        also = sharpe({"dates": dates, "adjclose": px}, rf, params, inception=None)
        self.assertEqual(same["start"], full["start"])
        self.assertEqual(same["periods"], full["periods"])
        self.assertEqual(same["sharpe"], full["sharpe"])
        self.assertEqual(also["sharpe"], full["sharpe"])
        self.assertFalse(same.get("note"))


if __name__ == "__main__":
    unittest.main()


class CompoundRiskFreeTests(unittest.TestCase):
    def test_compound_daily(self):
        # Prices alternate +1% / -0.5% daily; T-bill flat 3% -> per-day rf = 1.03^(1/252) - 1.
        dates, px, p = [], [], 100.0
        from datetime import date, timedelta
        d0 = date(2020, 1, 1)
        for i in range(41):
            dates.append((d0 + timedelta(days=i)).isoformat())
            px.append(p)
            p *= 1.01 if i % 2 == 0 else 0.995
        rf = [("2000-01-01", 3.0)]
        r = sharpe({"dates": dates, "adjclose": px}, rf,
                   {"return_frequency": "daily", "risk_free_conversion": "compound", "min_periods": 12})
        rfd = 1.03 ** (1 / 252) - 1
        ex = [px[i + 1] / px[i] - 1 - rfd for i in range(40)]
        mean = sum(ex) / 40
        sd = math.sqrt(sum((x - mean) ** 2 for x in ex) / 39)
        self.assertAlmostEqual(r["sharpe"], mean / sd * math.sqrt(252), places=9)
        simple = sharpe({"dates": dates, "adjclose": px}, rf,
                        {"return_frequency": "daily", "risk_free_conversion": "simple", "min_periods": 12})
        self.assertNotAlmostEqual(r["sharpe"], simple["sharpe"], places=9)


class FavouritesTests(unittest.TestCase):
    """Shared server-side favourites: one list for everyone, stored in DATA_DIR."""

    def setUp(self):
        import os
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = self.tmp.name

    def tearDown(self):
        import os
        if self.old is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = self.old
        self.tmp.cleanup()

    def test_star_unstar_shared(self):
        from app import favourites
        self.assertEqual(favourites.load(), [])
        favourites.set_star("zwb", True)
        favourites.set_star("HMAX", True)
        favourites.set_star("ZWB", True)            # no duplicates
        self.assertEqual(favourites.load(), ["ZWB", "HMAX"])
        favourites.set_star("ZWB", False)
        self.assertEqual(favourites.load(), ["HMAX"])

    def test_validation_and_replace(self):
        from app import favourites
        self.assertEqual(favourites.save(["xiu", "bad ticker!", "XIU", "HDIV"]), ["XIU", "HDIV"])
        with self.assertRaises(ValueError):
            favourites.set_star("../etc", True)
        with self.assertRaises(ValueError):
            favourites.save("ZWB")

    def test_concurrent_stars_all_kept(self):
        import threading
        from app import favourites
        ts = [threading.Thread(target=favourites.set_star, args=(f"T{i}", True)) for i in range(20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(favourites.load()), sorted(f"T{i}" for i in range(20)))
