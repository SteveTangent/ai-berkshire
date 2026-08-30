import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import a_share_pit_quality_screen as S
import a_share_pit_top30 as R


def policy():
    return json.loads((ROOT / R.POLICY_PATH).read_text())


def row(symbol, roe="12", cash="1", dilution="0", status="PASS_STRICT"):
    names = ["ten_year_average_roe", "five_year_cumulative_free_cash_flow", "interest_coverage", "five_year_average_gross_margin", "five_year_average_ocf_to_net_profit", "ten_year_average_net_margin", "five_year_adjusted_share_dilution"]
    values = [roe, "100", "5", "30", cash, "10", dilution]
    return {
        "symbol": symbol, "name": symbol, "status": status, "strategy_rank": None,
        "checks": [{"index": i, "metric": name, "value": value, "status": "PASS"} for i, (name, value) in enumerate(zip(names, values), 1)],
        "exemptions": [],
    }


def result(rows):
    value = {
        "schema_version": S.OUTPUT_SCHEMA, "artifact_class": "FORMAL",
        "data_attestation_status": "PASSED", "eligible_for_phase4": True,
        "ranking_policy": "none", "strategy_rank": None,
        "freeze_at": "2020-03-23T15:30:00+08:00", "input_sha256": "a" * 64,
        "summary": {"company_count": len(rows), "status_counts": {status: sum(x["status"] == status for x in rows) for status in S.ALLOWED_STATUSES}},
        "results": rows,
    }
    value["output_sha256"] = S.canonical_sha256(value)
    return value


class Top30Tests(unittest.TestCase):
    def test_cap_and_permutation_invariance(self):
        rows = [row(f"600{i:03d}.SH", str(i + 8)) for i in range(40)]
        first = R.reduce_screen_result(result(rows), policy())
        second = R.reduce_screen_result(result(list(reversed(rows))), policy())
        self.assertEqual(first["selected_count"], 30)
        self.assertEqual(first["candidate_order_sha256"], second["candidate_order_sha256"])
        self.assertEqual(first["candidates"][0]["symbol"], "600039.SH")
        self.assertEqual(len(first["eligible_ranking"]), 40)

    def test_no_fill_from_reject_unknown_or_empty(self):
        rows = [row("600001.SH"), row("600002.SH", status="REJECT"), row("600003.SH", status="UNKNOWN")]
        self.assertEqual(R.reduce_screen_result(result(rows), policy())["selected_count"], 1)
        self.assertEqual(R.reduce_screen_result(result([]), policy())["selected_count"], 0)

    def test_strict_priority_cannot_be_compensated(self):
        strict = row("600001.SH", "8")
        review = row("600002.SH", "100", "100", "-50", "REVIEW_EXEMPT")
        review["checks"][5]["status"] = "EXEMPT_REVIEW"
        reduced = R.reduce_screen_result(result([review, strict]), policy())
        self.assertEqual([x["symbol"] for x in reduced["candidates"]], ["600001.SH", "600002.SH"])
        self.assertTrue(reduced["candidates"][1]["requires_qualitative_review"])

    def test_roe_cannot_be_compensated_by_cash_or_dilution(self):
        higher_roe = row("600002.SH", "12.000001", ".7", "20")
        lower_roe = row("600001.SH", "12", "100000", "-90")
        reduced = R.reduce_screen_result(result([lower_roe, higher_roe]), policy())
        self.assertEqual(reduced["candidates"][0]["symbol"], "600002.SH")

    def test_secondary_criteria_only_break_exact_ties(self):
        rows = [row("600003.SH", cash="1", dilution="10"), row("600002.SH", cash="2", dilution="10"), row("600001.SH", cash="2", dilution="0")]
        reduced = R.reduce_screen_result(result(rows), policy())
        self.assertEqual([x["symbol"] for x in reduced["candidates"]], ["600001.SH", "600002.SH", "600003.SH"])

    def test_complete_ties_are_stable_and_metadata_does_not_rank(self):
        rows = [row("600002.SH"), row("600001.SH")]
        rows[0]["name"] = "AAAA"
        self.assertEqual(R.reduce_screen_result(result(rows), policy())["candidates"][0]["symbol"], "600001.SH")

    def test_source_rows_are_not_mutated(self):
        source = result([row("600001.SH")])
        before = copy.deepcopy(source)
        reduced = R.reduce_screen_result(source, policy())
        self.assertEqual(reduced["artifact_class"], "TEST_ONLY")
        self.assertNotIn("output_sha256", reduced)
        self.assertEqual(source, before)

    def test_invalid_hash_and_test_only_result_are_blocked(self):
        source = result([row("600001.SH")])
        source["output_sha256"] = "b" * 64
        with self.assertRaisesRegex(S.InputContractError, "hash mismatch"):
            R.reduce_screen_result(source, policy())
        source = result([row("600001.SH")])
        source["artifact_class"] = "TEST_ONLY"
        source.pop("output_sha256")
        source["output_sha256"] = S.canonical_sha256(source)
        with self.assertRaisesRegex(S.InputContractError, "formally released"):
            R.reduce_screen_result(source, policy())

    def test_duplicate_and_invalid_numbers_are_blocked(self):
        with self.assertRaises(S.InputContractError):
            R.reduce_screen_result(result([row("600001.SH"), row("600001.SH")]), policy())
        for value in (None, True, "NaN", "Infinity", "bad"):
            with self.subTest(value=value), self.assertRaises(S.InputContractError):
                R.reduce_screen_result(result([row("600001.SH", roe=value)]), policy())

    def test_inconsistent_status_and_summary_are_blocked(self):
        invalid = row("600001.SH")
        invalid["checks"][0]["status"] = "UNKNOWN"
        with self.assertRaises(S.InputContractError):
            R.reduce_screen_result(result([invalid]), policy())
        invalid = row("600001.SH", status="REVIEW_EXEMPT")
        with self.assertRaises(S.InputContractError):
            R.reduce_screen_result(result([invalid]), policy())

    def test_policy_parameters_cannot_enable_fallback_or_blending(self):
        for key, value in (("maximum_candidates", 31), ("maximum_candidates", True), ("model_allowed", True), ("selection_method", "weighted_sum"), ("sector_quota", 2)):
            rules = policy()
            rules[key] = value
            with self.subTest(key=key), self.assertRaises(S.InputContractError):
                R.validate_policy(rules)
        rules = policy()
        rules["maximum_candidates"] = 1
        self.assertEqual(R.reduce_screen_result(result([row("600001.SH"), row("600002.SH")]), rules)["selected_count"], 1)


if __name__ == "__main__":
    unittest.main()
