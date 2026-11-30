"""Share-class grouping (app/share_classes.py + [share_classes] in mappings.toml)."""
import unittest
from pathlib import Path

import tomllib

from app.share_classes import (
    AUM_RULES, MAIN_RULES, METRIC_RULES, ShareClassConfigError,
    family_key, group_rows, settings,
)


REPO = Path(__file__).resolve().parent.parent


def sc(**kw):
    """A minimal config: rankings.aum.column plus a [share_classes] block."""
    block = {
        "enabled": True,
        "suffixes": ["A", "B", "F", "T", "U"],
        "overrides": {},
        "main": {},
        "standalone": [],
        **kw,
    }
    return {"rankings": {"aum": {"column": "aum"}}, "share_classes": block}


def row(ticker, aum=None, sharpe=None, effective_n=None, inception="", **extra):
    r = {
        "ticker": ticker, "name": extra.pop("name", ticker), "issuer": extra.pop("issuer", "X"),
        "aum": aum, "inception": inception,
        "sharpe": {"sharpe": sharpe, "years": extra.pop("years", 5.0)} if sharpe is not None else {"error": extra.pop("sharpe_error", "no sharpe")},
        "hasHoldings": effective_n is not None,
    }
    if effective_n is not None:
        r.update(effectiveN=effective_n, stockCount=10, other=0.02, unresolved=0.0,
                 nonStockShare=0.0, unclassifiedShare=0.0)
    r.update(extra)
    return r


class SettingsFromTomlTests(unittest.TestCase):
    def test_decided_rules_in_real_toml(self):
        with open(REPO / "config" / "mappings.toml", "rb") as fh:
            cfg = tomllib.load(fh)
        self.assertIs(cfg["refresh"]["share_class_fallback"], True)
        s = settings(cfg)
        self.assertTrue(s["enabled"])
        self.assertEqual(s["suffixes"], ["A", "B", "F", "T", "U"])
        self.assertEqual(s["main_ticker_rule"], "largest_aum")
        self.assertEqual(s["group_aum"], "sum")
        self.assertEqual(s["group_sharpe"], "main")
        self.assertEqual(s["group_diversification"], "main")
        self.assertEqual(s.get("standalone"), ["USCC.U"])
        self.assertEqual(s.get("overrides"), {
            "ZPH": "ZPW", "ZWS": "ZWH", "ZWS.T": "ZWH",
            "ZWE": "ZWP", "ZWE.T": "ZWP", "JEPH": "JEPI", "JPQH": "JEPQ",
        })


class FamilyKeyTests(unittest.TestCase):
    def test_suffix_and_override_and_standalone(self):
        cfg = sc(overrides={"ZPH": "ZPW"}, standalone=["USCC.U"])["share_classes"]
        self.assertEqual(family_key("ZWB.T", cfg), "ZWB")
        self.assertEqual(family_key("ZWB", cfg), "ZWB")
        self.assertEqual(family_key("HHL.B", cfg), "HHL")
        self.assertEqual(family_key("CUDC.F", cfg), "CUDC")
        self.assertEqual(family_key("ZPH", cfg), "ZPW")          # override, no shared root
        self.assertEqual(family_key("USCC.U", cfg), "USCC.U")    # not stripped
        self.assertEqual(family_key("AUGB.F", cfg), "AUGB")      # orphan class: key is the root

    def test_override_wins_over_suffix(self):
        cfg = sc(overrides={"FOO.U": "BAR"})["share_classes"]
        self.assertEqual(family_key("FOO.U", cfg), "BAR")


class GroupRowsTests(unittest.TestCase):
    def test_singletons_do_not_need_the_undecided_rules(self):
        rows = group_rows([row("ZWB", 100), row("HMAX", 50)], sc())
        self.assertEqual([r["ticker"] for r in rows], ["ZWB", "HMAX"])
        self.assertEqual(rows[0]["classes"], [])

    def test_plain_base_is_the_main_ticker(self):
        cfg = sc(group_aum="main", group_sharpe="main", group_diversification="main")
        rows = group_rows([
            row("HHL.B", 11.4e6, sharpe=0.775, effective_n=40, inception="2020-02-27"),
            row("HHL", 1.38e9, sharpe=0.305, effective_n=41, inception="2014-12-18"),
        ], cfg)
        self.assertEqual(len(rows), 1)
        g = rows[0]
        self.assertEqual(g["ticker"], "HHL")
        self.assertEqual(g["groupInfo"]["main"], "HHL")
        self.assertEqual(g["aum"], 1.38e9)
        self.assertEqual(g["sharpe"]["sharpe"], 0.305)
        self.assertEqual(g["effectiveN"], 41)
        self.assertEqual([c["ticker"] for c in g["classes"]], ["HHL", "HHL.B"])

    def test_sum_aum_keeps_main_metrics(self):
        cfg = sc(group_aum="sum", group_sharpe="main", group_diversification="main")
        # UYLD (hedged, smaller) is the unsuffixed main; UYLD.B is the larger unhedged class.
        rows = group_rows([
            row("UYLD.B", 34_619_000, sharpe=0.807, effective_n=20, inception="2024-06-04"),
            row("UYLD", 4_665_000, sharpe=0.482, effective_n=21, inception="2024-06-04"),
        ], cfg)
        g = rows[0]
        self.assertEqual(g["ticker"], "UYLD")
        self.assertEqual(g["aum"], 34_619_000 + 4_665_000)
        self.assertEqual(g["groupInfo"]["aum"], "sum of 2 classes")
        self.assertEqual(g["sharpe"]["sharpe"], 0.482)
        self.assertEqual(g["effectiveN"], 21)
        self.assertEqual(g["groupInfo"]["sharpe"], "UYLD")

    def test_main_rule_keeps_lookthrough_when_metric_is_missing(self):
        cfg = sc(group_aum="sum", group_sharpe="main", group_diversification="main")
        # Preferred-heavy fund: holdings but no stocks, so no effective N.
        main = row("BEPR", 10, sharpe=0.3, inception="2021-11-26")
        main.update(hasHoldings=True, nonStockShare=0.431, other=0.569, unresolved=0.0,
                    stockCount=0, unclassifiedShare=0.0)
        other = row("BEPR.U", 2, sharpe=0.1, inception="2022-02-04")
        other.update(hasHoldings=True, nonStockShare=0.431, other=0.569, unresolved=0.0,
                     stockCount=0, unclassifiedShare=0.0)
        g = group_rows([main, other], cfg)[0]
        self.assertIsNone(g.get("effectiveN"))
        self.assertEqual(g["nonStockShare"], 0.431)
        self.assertEqual(g["other"], 0.569)
        self.assertTrue(g["hasHoldings"])
        self.assertEqual(g["groupInfo"]["diversification"], "BEPR")
        self.assertEqual(g["sharpe"]["sharpe"], 0.3)

    def test_sum_aum_is_none_when_a_class_lacks_usd(self):
        # A partial sum would understate the fund (e.g. CAD class + USD class).
        cfg = sc(group_aum="sum", group_sharpe="main", group_diversification="main")
        g = group_rows([
            row("BEPR", None, sharpe=0.4, effective_n=8, inception="2021-11-26", aum_cad=53_718_371),
            row("BEPR.U", 2_718_390, sharpe=0.3, effective_n=8, inception="2022-02-04"),
        ], cfg)[0]
        self.assertEqual(g["ticker"], "BEPR")
        self.assertIsNone(g["aum"])
        self.assertIn("sum incomplete", g["groupInfo"]["aum"])
        self.assertIn("BEPR", g["groupInfo"]["aum"])
        self.assertEqual(g["sharpe"]["sharpe"], 0.4)
        self.assertEqual([c["ticker"] for c in g["classes"]], ["BEPR", "BEPR.U"])

    def test_missing_group_aum_raises_no_silent_default(self):
        cfg = sc()  # no group_* keys
        with self.assertRaises(ShareClassConfigError) as cm:
            group_rows([row("ZWB", 100), row("ZWB.T", 5)], cfg)
        self.assertIn("group_aum is not set", str(cm.exception))
        self.assertIn("ZWB", str(cm.exception))

    def test_missing_main_ticker_rule_raises_when_no_plain_base(self):
        cfg = sc(group_aum="sum", group_sharpe="main", group_diversification="main")
        with self.assertRaises(ShareClassConfigError) as cm:
            group_rows([row("FOO.U", 10), row("FOO.F", 20)], cfg)
        msg = str(cm.exception)
        self.assertIn("main_ticker_rule is not set", msg)
        self.assertIn("FOO.U", msg)
        self.assertIn("FOO.F", msg)

    def test_main_ticker_rule_largest_aum(self):
        cfg = sc(main_ticker_rule="largest_aum", group_aum="main", group_sharpe="main",
                 group_diversification="main")
        g = group_rows([row("FOO.U", 10, sharpe=1.0), row("FOO.F", 20, sharpe=0.5)], cfg)[0]
        self.assertEqual(g["ticker"], "FOO.F")
        self.assertEqual(g["aum"], 20)
        self.assertEqual(g["groupInfo"]["mainReason"], "main_ticker_rule = largest_aum")

    def test_main_ticker_rule_longest_history(self):
        cfg = sc(main_ticker_rule="longest_history", group_aum="main", group_sharpe="main",
                 group_diversification="main")
        g = group_rows([
            row("FOO.U", 10, sharpe=1.0, inception="2022-01-01"),
            row("FOO.F", 20, sharpe=0.5, inception="2020-01-01"),
        ], cfg)[0]
        self.assertEqual(g["ticker"], "FOO.F")

    def test_main_ticker_rule_suffix_order(self):
        cfg = sc(main_ticker_rule="suffix_order", main_suffix_order=["U", "F"],
                 group_aum="main", group_sharpe="main", group_diversification="main")
        g = group_rows([row("FOO.F", 20, sharpe=0.5), row("FOO.U", 10, sharpe=1.0)], cfg)[0]
        self.assertEqual(g["ticker"], "FOO.U")

    def test_suffix_order_without_list_raises(self):
        cfg = sc(main_ticker_rule="suffix_order", group_aum="main", group_sharpe="main",
                 group_diversification="main")
        with self.assertRaises(ShareClassConfigError) as cm:
            group_rows([row("FOO.U", 10), row("FOO.F", 20)], cfg)
        self.assertIn("main_suffix_order", str(cm.exception))

    def test_explicit_main_wins(self):
        cfg = sc(main={"UYLD": "UYLD.B"}, group_aum="main", group_sharpe="main",
                 group_diversification="main")
        g = group_rows([row("UYLD", 4), row("UYLD.B", 34)], cfg)[0]
        self.assertEqual(g["ticker"], "UYLD.B")
        self.assertEqual(g["groupInfo"]["mainReason"], "set in [share_classes.main]")

    def test_explicit_main_must_be_a_listed_member(self):
        cfg = sc(main={"ZWB": "NOTREAL"}, group_aum="sum", group_sharpe="main",
                 group_diversification="main")
        with self.assertRaises(ShareClassConfigError) as cm:
            group_rows([row("ZWB", 100), row("ZWB.T", 5)], cfg)
        self.assertIn("NOTREAL", str(cm.exception))

    def test_override_groups_different_roots(self):
        cfg = sc(overrides={"ZPH": "ZPW"}, group_aum="sum", group_sharpe="main",
                 group_diversification="main")
        rows = group_rows([
            row("ZPW", 77.9e6, sharpe=0.402, effective_n=30, inception="2015-09-02"),
            row("ZPH", 24.6e6, sharpe=0.247, effective_n=29, inception="2017-02-09"),
            row("HMAX", 1e9, sharpe=1.0, effective_n=50),
        ], cfg)
        by = {r["ticker"]: r for r in rows}
        self.assertEqual(set(by), {"ZPW", "HMAX"})
        self.assertEqual(by["ZPW"]["aum"], 77.9e6 + 24.6e6)
        self.assertEqual([c["ticker"] for c in by["ZPW"]["classes"]], ["ZPW", "ZPH"])

    def test_best_sharpe_picks_the_higher_class(self):
        cfg = sc(group_aum="main", group_sharpe="best", group_diversification="main")
        g = group_rows([
            row("HHL", 1.38e9, sharpe=0.305, effective_n=41, inception="2014-12-18", years=11.9),
            row("HHL.B", 11.4e6, sharpe=0.775, effective_n=40, inception="2020-02-27", years=6.7),
        ], cfg)[0]
        self.assertEqual(g["ticker"], "HHL")            # main is still the plain base
        self.assertEqual(g["sharpe"]["sharpe"], 0.775)  # but the row shows HHL.B's Sharpe
        self.assertEqual(g["groupInfo"]["sharpe"], "HHL.B")
        self.assertEqual(g["effectiveN"], 41)

    def test_unknown_rule_is_rejected(self):
        cfg = sc(group_aum="average", group_sharpe="main", group_diversification="main")
        with self.assertRaises(ShareClassConfigError) as cm:
            group_rows([row("ZWB", 1), row("ZWB.T", 2)], cfg)
        self.assertIn("group_aum = 'average'", str(cm.exception))

    def test_real_toml_groups_a_multi_class_family(self):
        with open(REPO / "config" / "mappings.toml", "rb") as fh:
            cfg = tomllib.load(fh)
        g = group_rows([
            row("ZWB", 100, sharpe=0.66, effective_n=12, inception="2011-01-28"),
            row("ZWB.T", 5, sharpe=1.0, effective_n=12, inception="2026-02-09"),
        ], cfg)
        self.assertEqual(len(g), 1)
        self.assertEqual(g[0]["ticker"], "ZWB")
        self.assertEqual(g[0]["aum"], 105)
        self.assertEqual(g[0]["sharpe"]["sharpe"], 0.66)
        self.assertEqual([c["ticker"] for c in g[0]["classes"]], ["ZWB", "ZWB.T"])

    def test_real_toml_overrides_and_standalone(self):
        with open(REPO / "config" / "mappings.toml", "rb") as fh:
            cfg = tomllib.load(fh)
        sc = settings(cfg)
        self.assertEqual(family_key("ZPH", sc), "ZPW")
        self.assertEqual(family_key("ZWS.T", sc), "ZWH")
        self.assertEqual(family_key("ZWE.T", sc), "ZWP")
        self.assertEqual(family_key("ZWH.T", sc), "ZWH")  # suffix only, no override needed
        self.assertEqual(family_key("JEPH", sc), "JEPI")
        self.assertEqual(family_key("JPQH", sc), "JEPQ")
        self.assertEqual(family_key("USCC.U", sc), "USCC.U")
        rows = group_rows([
            row("ZWH", 798, sharpe=0.675, effective_n=40, inception="2014-02-14"),
            row("ZWH.T", 1.6, sharpe=1.4, effective_n=40, inception="2026-02-09"),
            row("ZWS", 83, sharpe=0.328, effective_n=39, inception="2018-03-07"),
            row("ZWS.T", 1.5, sharpe=0.65, effective_n=2, inception="2026-02-09"),
            row("USCC.U", 408, sharpe=0.476, effective_n=50, inception="2011-09-14"),
        ], cfg)
        by = {r["ticker"]: r for r in rows}
        self.assertEqual(set(by), {"ZWH", "USCC.U"})
        self.assertEqual(by["ZWH"]["aum"], 798 + 1.6 + 83 + 1.5)
        self.assertEqual(by["ZWH"]["sharpe"]["sharpe"], 0.675)
        self.assertEqual([c["ticker"] for c in by["ZWH"]["classes"]], ["ZWH", "ZWH.T", "ZWS", "ZWS.T"])
        self.assertEqual(by["USCC.U"]["classes"], [])

    def test_allowed_value_tables_are_documented(self):
        # Guard against a typo in mappings.toml comments drifting from the code.
        self.assertEqual(set(MAIN_RULES), {"largest_aum", "longest_history", "suffix_order", "explicit_only"})
        self.assertEqual(set(AUM_RULES), {"sum", "main"})
        self.assertEqual(set(METRIC_RULES), {"main", "largest_aum", "longest_history", "best"})

class StoreListsTests(unittest.TestCase):
    def test_lists_group_real_snapshot(self):
        """With the decided mappings and a local snapshot, lists are one row per fund."""
        from app.config import data_path, load_config
        snap = data_path("holdings_snapshot")
        if not snap or not snap.exists():
            self.skipTest("no local holdings snapshot")
        load_config.cache_clear()
        from app.store import Store
        L = Store().lists()
        for key in ("aum", "diversification", "performance"):
            self.assertEqual(L[key]["state"], "ok", (key, L[key].get("reason")))
        by = {r["ticker"]: r for r in L["aum"]["rows"]}
        # UYLD (hedged, smaller) is the unsuffixed main; AUM is the sum of both classes.
        self.assertIn("UYLD", by)
        self.assertNotIn("UYLD.B", by)
        self.assertAlmostEqual(by["UYLD"]["aum"], 4_665_000 + 34_619_000, delta=1)
        self.assertEqual([c["ticker"] for c in by["UYLD"]["classes"]], ["UYLD", "UYLD.B"])
        # HHL expands to HHL.B; Sharpe stays the main class's.
        self.assertEqual([c["ticker"] for c in by["HHL"]["classes"]], ["HHL", "HHL.B"])
        self.assertAlmostEqual(by["HHL"]["sharpe"]["sharpe"], by["HHL"]["classes"][0]["sharpe"]["sharpe"])
        # Hedged twin with a different root sits under the unhedged main.
        self.assertEqual([c["ticker"] for c in by["ZPW"]["classes"]], ["ZPW", "ZPH"])
        self.assertNotIn("ZPH", by)
        self.assertAlmostEqual(by["ZPW"]["aum"], 77_899_000 + 24_555_000, delta=1)
        # ZWS / ZWS.T nest under ZWH (and ZWH.T, which suffix-strips on its own).
        self.assertEqual(set(c["ticker"] for c in by["ZWH"]["classes"]), {"ZWH", "ZWH.T", "ZWS", "ZWS.T"})
        self.assertNotIn("ZWS", by)
        # USCC.U is standalone — not grouped under a missing USCC.
        self.assertIn("USCC.U", by)
        self.assertEqual(by["USCC.U"]["classes"], [])
        self.assertNotIn("USCC", by)


if __name__ == "__main__":
    unittest.main()
