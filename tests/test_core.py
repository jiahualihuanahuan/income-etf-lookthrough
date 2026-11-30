"""Offline unit tests (no network, no data dir needed). Run: python3 -m unittest -v"""
import math
import unittest

from app.lookthrough import compose
from app.normalize import classify, norm_name, split_ticker
from app.sharpe import sharpe


def h(key, w, name=None, kind="security"):
    return {"key": key, "name": name or key, "weight": w, "kind": kind}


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

    def test_cycle(self):
        r = self.run_ok("LOOP")
        self.assertAlmostEqual(r["buckets"]["unresolved"], 1.0)
        self.assertTrue(r["notes"])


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
        r = sharpe({"dates": dates, "adjclose": px}, rf, {"return_frequency": "monthly", "min_periods": 12})
        ex = [(0.02 if i % 2 == 0 else 0.0) - 0.001 for i in range(24)]
        mean = sum(ex) / 24
        sd = math.sqrt(sum((x - mean) ** 2 for x in ex) / 23)
        self.assertAlmostEqual(r["sharpe"], mean / sd * math.sqrt(12))
        self.assertEqual(r["periods"], 24)


if __name__ == "__main__":
    unittest.main()
