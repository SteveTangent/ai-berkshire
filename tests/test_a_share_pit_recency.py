"""Synthetic-only contracts; no real candidates, prices, or model requests."""
import copy
from decimal import Context, Decimal, ROUND_UP, localcontext
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import a_share_pit_quality_screen as S
import a_share_pit_top30 as B
import a_share_pit_recency as R

# Reuse fixture helpers without registering their normal test-module name. Its
# run_screen wrapper must not leak here or depend on combined-suite import order.
_saved_run_screen = S.run_screen
try:
    _fixture_helpers = runpy.run_path(str(ROOT / "tests/test_a_share_pit_quality_screen.py"))
finally:
    S.run_screen = _saved_run_screen
F = SimpleNamespace(**{name: _fixture_helpers[name] for name in ("_package", "_rehash", "_fact")})


def policy():
    return json.loads((ROOT / R.POLICY_PATH).read_text())


def baseline_policy():
    return json.loads((ROOT / B.POLICY_PATH).read_text())


def raw_input(count=1):
    payload = F._package()
    template = payload["companies"][0]
    companies = []
    for index in range(count):
        company = copy.deepcopy(template)
        symbol = f"600{index + 1:03d}.SH"
        company["symbol"] = symbol
        for key in ("security_master_record", "annual_period_anchor", "share_action_reconciliation_record"):
            company[key]["symbol"] = symbol
        for key in ("facts", "share_snapshots", "corporate_actions"):
            for record in company[key]:
                record["symbol"] = symbol
        companies.append(company)
    payload["companies"] = companies
    payload["universe_contract"]["member_symbols"] = [company["symbol"] for company in companies]
    payload["universe_contract"]["screen_symbols"] = list(payload["universe_contract"]["member_symbols"])
    return F._rehash(payload)


def set_fact(payload, company_index, metric, year, value):
    for fact in payload["companies"][company_index]["facts"]:
        if fact["metric"] == metric and fact["report_period"] == f"{year}-12-31":
            fact["value"] = str(value)
            fact["raw_value"] = str(value)
            return
    raise AssertionError("fixture fact does not exist")


def set_roe(payload, company_index, values):
    if len(values) != 10:
        raise AssertionError("fixture requires ten annual observations")
    for year, value in zip(range(2015, 2025), values):
        set_fact(payload, company_index, "roe_pct", year, value)


def prepared(payload):
    F._rehash(payload)
    package = S.validate_input(payload, repository_root=ROOT)
    rows = [S.evaluate_company(company, freeze_at=package["freeze_at_value"]) for company in package["companies_validated"]]
    # This in-memory FORMAL-shaped screen is a synthetic validator fixture only.
    result = {
        "schema_version": S.OUTPUT_SCHEMA, "artifact_class": "FORMAL",
        "data_attestation_status": "PASSED", "eligible_for_phase4": True,
        "ranking_policy": "none", "strategy_rank": None,
        "freeze_at": payload["freeze_at"], "input_sha256": payload["payload_sha256"],
        "results": rows,
        "summary": {
            "company_count": len(rows),
            "status_counts": {status: sum(row["status"] == status for row in rows) for status in S.ALLOWED_STATUSES},
        },
    }
    result["output_sha256"] = S.canonical_sha256(result)
    return package, result


def rehash_output(artifact):
    artifact.pop("output_sha256", None)
    artifact["output_sha256"] = S.canonical_sha256(artifact)


def features(payload, rules=None):
    package, result = prepared(payload)
    return R.build_features(package, result, rules or policy(), baseline_policy())


def order(artifact):
    return [row["symbol"] for row in artifact["candidates"]]


class RecencyTests(unittest.TestCase):
    def test_original_is_exactly_the_old_reducer_including_six_decimal_ties(self):
        payload = raw_input(35)
        for index in range(35):
            set_roe(payload, index, [str(Decimal("12.00000001") + Decimal(index) / Decimal("10000000000"))] * 10)
        package, source = prepared(payload)
        original = B.reduce_screen_result(source, baseline_policy())
        extracted = R.build_features(package, source, policy(), baseline_policy())
        result = R.reduce_candidates(extracted, "ORIGINAL", policy())
        self.assertEqual(result["candidates"], original["candidates"])
        self.assertEqual(result["eligible_ranking"], original["eligible_ranking"])
        self.assertEqual(result["candidate_members_sha256"], original["candidate_members_sha256"])
        self.assertEqual(result["candidate_order_sha256"], original["candidate_order_sha256"])
        self.assertEqual(len(result["candidates"]), 30)
        self.assertEqual(extracted["qualifying_count"], 35)

    def test_alternatives_use_all_eligible_not_only_old_top30(self):
        payload = raw_input(31)
        set_roe(payload, 30, [8] * 5 + [16] * 5)
        extracted = features(payload)
        self.assertNotIn("600031.SH", order(R.reduce_candidates(extracted, "ORIGINAL", policy())))
        self.assertEqual(order(R.reduce_candidates(extracted, "LATEST1", policy()))[0], "600031.SH")
        self.assertEqual(extracted["qualifying_count"], 31)

    def test_statistics_and_normalized_finite_exponential_weights(self):
        payload = raw_input()
        set_roe(payload, 0, [12] * 5 + [8, 10, 12, 14, 16])
        extracted = features(payload)["features"][0]
        stats = {key: Decimal(value) for key, value in extracted["arm_statistics_pct"].items()}
        self.assertEqual(stats["MEAN5"], Decimal(12))
        self.assertEqual(stats["MEDIAN5"], Decimal(12))
        self.assertEqual(stats["LATEST1"], Decimal(16))
        with localcontext(Context(prec=50)):
            self.assertEqual(stats["EWMA5_H1"], Decimal(444) / Decimal(31))
        self.assertLess(stats["MEAN5"], stats["EWMA5_H3"])
        self.assertLess(stats["EWMA5_H3"], stats["EWMA5_H2"])
        self.assertLess(stats["EWMA5_H2"], stats["EWMA5_H1"])
        self.assertLess(stats["EWMA5_H1"], stats["LATEST1"])
        self.assertEqual(extracted["annual_years"], [2020, 2021, 2022, 2023, 2024])
        self.assertEqual(extracted["net_profit_years"], [2023, 2024])
        self.assertEqual(len(extracted["source_facts"]), 7)

    def test_half_life_and_window_are_configuration_not_code_constants(self):
        payload = raw_input()
        set_roe(payload, 0, [12] * 5 + [8, 10, 12, 14, 16])
        original = features(payload)
        rules = policy()
        rules["arms"][3]["half_life_years"] = "4"
        changed = features(payload, rules)
        self.assertNotEqual(original["policy_sha256"], changed["policy_sha256"])
        self.assertLess(Decimal(changed["features"][0]["arm_statistics_pct"]["EWMA5_H2"]), Decimal(original["features"][0]["arm_statistics_pct"]["EWMA5_H2"]))
        rules["recent_annual_years"] = 3
        changed = features(payload, rules)
        self.assertEqual(changed["features"][0]["annual_years"], [2022, 2023, 2024])
        self.assertEqual(Decimal(changed["features"][0]["arm_statistics_pct"]["MEAN5"]), Decimal(14))

    def test_context_independence_and_exact_constant_series_ties(self):
        payload = raw_input(2)
        set_roe(payload, 0, [12] * 5 + [8, 10, 12, 14, 16])
        package, source = prepared(payload)
        first = R.build_features(package, source, policy(), baseline_policy())
        with localcontext(Context(prec=7, rounding=ROUND_UP)):
            second = R.build_features(package, source, policy(), baseline_policy())
        self.assertEqual(first, second)
        constant = second["features"][1]["arm_statistics_pct"]
        self.assertTrue(all(Decimal(value) == Decimal(12) for value in constant.values()))

    def test_strict_group_always_precedes_review_even_when_strict_is_cautious(self):
        payload = raw_input(3)
        set_roe(payload, 0, [40] * 5 + [25, 24, 23, 22, 21])
        set_fact(payload, 0, "net_profit_total_cny", 2024, 90)
        set_roe(payload, 2, [100] * 10)
        for year in range(2020, 2025):
            set_fact(payload, 2, "operating_cost_cny", year, 900)
        extracted = features(payload)
        self.assertEqual([row["baseline"]["upstream_status"] for row in extracted["features"]], ["PASS_STRICT", "PASS_STRICT", "REVIEW_EXEMPT"])
        for arm_id in R.ARM_IDS:
            result = R.reduce_candidates(extracted, arm_id, policy())
            self.assertEqual(result["candidates"][-1]["upstream_status"], "REVIEW_EXEMPT")
            self.assertTrue(result["candidates"][-1]["requires_qualitative_review"])
        annual = R.reduce_candidates(extracted, "ANNUAL_REVIEW", policy())
        self.assertEqual(order(annual), ["600002.SH", "600001.SH", "600003.SH"])
        self.assertEqual(annual["selected_count"], 3)

    def test_annual_review_is_strict_conjunction_not_or_or_non_strict_comparison(self):
        payload = raw_input(4)
        for index in range(4):
            set_roe(payload, index, [20] * 5 + [20, 20, 20, 20, 10 if index in (0, 2) else 20])
            set_fact(payload, index, "net_profit_total_cny", 2024, 90 if index in (0, 1) else 100)
        extracted = features(payload)
        flags = {row["symbol"]: row["annual_review_cautious"] for row in extracted["features"]}
        self.assertEqual(flags, {"600001.SH": True, "600002.SH": False, "600003.SH": False, "600004.SH": False})

    def test_secondary_metrics_only_break_exact_roe_ties(self):
        payload = raw_input(3)
        for year in range(2020, 2025):
            set_fact(payload, 1, "operating_cash_flow_cny", year, 200)
        set_roe(payload, 2, ["12.000000001"] * 10)
        extracted = features(payload)
        result = R.reduce_candidates(extracted, "MEAN5", policy())
        self.assertEqual(order(result), ["600003.SH", "600002.SH", "600001.SH"])
        self.assertEqual(order(R.reduce_candidates(extracted, "ORIGINAL", policy())), ["600002.SH", "600001.SH", "600003.SH"])

    def test_dilution_and_symbol_stabilize_complete_statistic_and_cash_ties(self):
        payload = raw_input(3)
        payload["companies"][0]["share_snapshots"][1].update({"total_shares": "110", "raw_value": "110"})
        extracted = features(payload)
        for arm_id in R.ARM_IDS:
            self.assertEqual(order(R.reduce_candidates(extracted, arm_id, policy())), ["600002.SH", "600003.SH", "600001.SH"])

    def test_reject_unknown_not_filled_and_empty_eligible_is_valid(self):
        payload = raw_input(2)
        set_roe(payload, 0, [1] * 10)
        for fact in payload["companies"][1]["facts"]:
            if fact["metric"] == "roe_pct" and fact["report_period"] == "2024-12-31":
                fact["validation_status"] = "quarantined"
        extracted = features(payload)
        self.assertEqual(extracted["qualifying_count"], 0)
        for arm_id in R.ARM_IDS:
            result = R.reduce_candidates(extracted, arm_id, policy())
            self.assertEqual(result["candidates"], [])
            self.assertEqual(result["selected_count"], 0)

    def test_each_required_missing_or_conflicted_fact_stops_entire_feature_artifact(self):
        package, source = prepared(raw_input(2))
        for metric, year in (("roe_pct", 2020), ("roe_pct", 2024), ("net_profit_total_cny", 2023), ("net_profit_total_cny", 2024)):
            for missing in (False, True):
                with self.subTest(metric=metric, year=year, missing=missing):
                    broken = copy.deepcopy(package)
                    facts = broken["companies_validated"][1]["facts_validated"]
                    for fact in list(facts):
                        if fact["metric"] == metric and fact["report_period"] == f"{year}-12-31":
                            if missing:
                                facts.remove(fact)
                            else:
                                fact["validation_status"] = "warning"
                    with self.assertRaisesRegex(S.InputContractError, "missing/conflicted"):
                        R.build_features(broken, source, policy(), baseline_policy())

    def test_anchor_mismatch_incomplete_anchor_or_missing_company_stops(self):
        package, source = prepared(raw_input())
        broken = copy.deepcopy(source)
        broken["results"][0]["required_annual_period_at_freeze"] = "2023-12-31"
        rehash_output(broken)
        with self.assertRaisesRegex(S.InputContractError, "annual anchor"):
            R.build_features(package, broken, policy(), baseline_policy())
        package["companies_validated"][0]["annual_anchor_complete"] = False
        with self.assertRaisesRegex(S.InputContractError, "annual anchor"):
            R.build_features(package, source, policy(), baseline_policy())
        package["companies_validated"] = []
        with self.assertRaisesRegex(S.InputContractError, "entire validated universe"):
            R.build_features(package, source, policy(), baseline_policy())

    def test_raw_boundary_reuses_upstream_validator_and_does_not_mutate_input(self):
        payload = raw_input()
        package, source = prepared(payload)
        before = copy.deepcopy((payload, package, source))
        with mock.patch.object(S, "validate_input", wraps=S.validate_input) as validate:
            extracted = R.validate_and_build_features(payload, source, policy(), baseline_policy(), repository_root=ROOT)
        validate.assert_called_once()
        saved_features = copy.deepcopy(extracted)
        result = R.reduce_candidates(extracted, "EWMA5_H2", policy())
        result["candidates"][0]["sort_values"]["ten_year_average_roe"] = "999"
        self.assertEqual((payload, package, source), before)
        self.assertEqual(extracted, saved_features)
        self.assertEqual(result["artifact_class"], "TEST_ONLY")

    def test_future_or_quarterly_or_strategy_fields_fail_at_raw_boundary(self):
        original = raw_input()
        _, source = prepared(original)
        cases = [
            ("report_period", "2025-12-31"), ("report_type", "quarterly"),
            ("available_from", "2026-05-06T09:30:00+08:00"),
            ("observed_at", "2026-05-06T09:30:00+08:00"),
            ("published_at", "2026-05-06"), ("future_return", "0.99"),
        ]
        for key, value in cases:
            payload = copy.deepcopy(original)
            payload["companies"][0]["facts"][-1][key] = value
            F._rehash(payload)
            with self.subTest(key=key), self.assertRaises(S.InputContractError):
                R.validate_and_build_features(payload, source, policy(), baseline_policy(), repository_root=ROOT)

    def test_missing_latest_year_cannot_slide_back_to_an_older_window(self):
        package, source = prepared(raw_input())
        company = package["companies_validated"][0]
        company["facts_validated"] = [fact for fact in company["facts_validated"] if not (fact["metric"] == "roe_pct" and fact["report_period"] == "2024-12-31")]
        with self.assertRaisesRegex(S.InputContractError, "2024-12-31"):
            R.build_features(package, source, policy(), baseline_policy())

    def test_latest_conflicted_revision_does_not_fall_back_to_old_passed_value(self):
        package, source = prepared(raw_input())
        facts = package["companies_validated"][0]["facts_validated"]
        newer = copy.deepcopy(next(fact for fact in facts if fact["metric"] == "roe_pct" and fact["report_period"] == "2024-12-31"))
        newer.update({"revision": 2, "validation_status": "quarantined"})
        facts.append(newer)
        with self.assertRaisesRegex(S.InputContractError, "missing/conflicted"):
            R.build_features(package, source, policy(), baseline_policy())

    def test_latest_validated_revision_and_total_not_parent_net_profit_are_used(self):
        payload = raw_input()
        set_roe(payload, 0, [20] * 5 + [20, 20, 20, 20, 10])
        set_fact(payload, 0, "net_profit_total_cny", 2024, 90)
        facts = payload["companies"][0]["facts"]
        facts.append(F._fact("parent_net_profit_cny", 2024, "999999"))
        old = next(fact for fact in facts if fact["metric"] == "roe_pct" and fact["report_period"] == "2024-12-31")
        newer = copy.deepcopy(old)
        newer.update({
            "fact_id": "roe_pct-2024-r2", "revision": 2,
            "supersedes_fact_id": old["fact_id"],
            "value": "11", "raw_value": "11", "published_at": "2025-04-25",
            "observed_at": "2025-04-28T09:30:00+08:00",
            "available_from": "2025-04-28T09:30:00+08:00",
            "next_trading_session_open": "2025-04-28T09:30:00+08:00",
        })
        facts.append(newer)
        extracted = features(payload)["features"][0]
        self.assertEqual(extracted["arm_statistics_pct"]["LATEST1"], "11")
        self.assertTrue(extracted["annual_review_cautious"])
        self.assertEqual(extracted["net_profit_total_cny"], ["100", "90"])
        selected = next(fact for fact in extracted["source_facts"] if fact["metric"] == "roe_pct" and fact["report_period"] == "2024-12-31")
        self.assertEqual(selected["revision"], 2)
        self.assertEqual(selected["record_payload_sha256"], newer["payload_sha256"])

    def test_invalid_features_hash_policy_or_review_flag_are_blocked(self):
        extracted = features(raw_input())
        broken = copy.deepcopy(extracted)
        broken["features"][0]["arm_statistics_pct"]["LATEST1"] = "900"
        with self.assertRaisesRegex(S.InputContractError, "hash mismatch"):
            R.reduce_candidates(broken, "LATEST1", policy())
        changed_policy = policy()
        changed_policy["arms"][3]["half_life_years"] = "4"
        with self.assertRaisesRegex(S.InputContractError, "policy"):
            R.reduce_candidates(extracted, "EWMA5_H2", changed_policy)
        broken = copy.deepcopy(extracted)
        broken["features"][0]["annual_review_cautious"] = None
        rehash_output(broken)
        with self.assertRaisesRegex(S.InputContractError, "missing/conflicted"):
            R.reduce_candidates(broken, "ANNUAL_REVIEW", policy())

    def test_no_metadata_or_input_order_dependency(self):
        payload = raw_input(3)
        original = features(payload)
        payload["companies"].reverse()
        for index, company in enumerate(payload["companies"]):
            company["facts"].reverse()
            company["security_master_record"]["name"] = f"Metadata-{index}"
        changed = features(payload)
        for arm_id in R.ARM_IDS:
            self.assertEqual(order(R.reduce_candidates(original, arm_id, policy())), order(R.reduce_candidates(changed, arm_id, policy())))

    def test_policy_cannot_enable_models_blending_fallback_or_unknown_arms(self):
        for key, value in (("maximum_candidates", 31), ("recent_annual_years", True), ("decimal_precision", 6), ("model_allowed", True), ("sector_quota", 2), ("selection_method", "weighted_sum"), ("fill_from_reject_or_unknown", True)):
            rules = policy()
            rules[key] = value
            with self.subTest(key=key), self.assertRaises(S.InputContractError):
                R.validate_policy(rules)
        for value in ("0", "-1", "NaN", None, True):
            rules = policy()
            rules["arms"][2]["half_life_years"] = value
            with self.subTest(half_life=value), self.assertRaises(S.InputContractError):
                R.validate_policy(rules)
        extracted = features(raw_input())
        with self.assertRaises(S.InputContractError):
            R.reduce_candidates(extracted, "UNREGISTERED", policy())


if __name__ == "__main__":
    unittest.main()
