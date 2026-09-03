# pyright: reportMissingImports=false
"""Synthetic contracts for the deterministic research-priority funnel."""
import copy
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import a_share_pit_quality_screen as S
import a_share_research_priority as R

_saved_run_screen = S.run_screen
try:
    _helpers = runpy.run_path(str(ROOT / "tests/test_a_share_pit_quality_screen.py"))
finally:
    S.run_screen = _saved_run_screen
F = SimpleNamespace(**{name: _helpers[name] for name in ("_package", "_rehash")})


def policy():
    return json.loads((ROOT / R.POLICY_PATH).read_text())


def financial_policy():
    return json.loads((ROOT / R.FINANCIAL_EVIDENCE_POLICY_PATH).read_text())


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
    symbols = [company["symbol"] for company in companies]
    payload["universe_contract"].update(
        member_symbols=symbols, screen_symbols=symbols,
        member_count=len(symbols), screen_count=len(symbols),
        members_sha256=S.canonical_sha256(symbols), screen_sha256=S.canonical_sha256(symbols),
    )
    return F._rehash(payload)


def set_fact(payload, company_index, metric, year, value):
    for fact in payload["companies"][company_index]["facts"]:
        if fact["metric"] == metric and fact["report_period"] == f"{year}-12-31":
            fact["value"] = str(value)
            fact["raw_value"] = str(value)
            return
    raise AssertionError(f"missing fixture fact {metric}.{year}")


def make_strong(payload, company_index):
    for offset, year in enumerate(range(2015, 2025)):
        set_fact(payload, company_index, "roe_pct", year, 18)
        set_fact(payload, company_index, "revenue_cny", year, 1000 + offset * 100)
        set_fact(payload, company_index, "net_profit_total_cny", year, 100 + offset * 12)
        if year >= 2020:
            set_fact(payload, company_index, "operating_cost_cny", year, 500 + offset * 40)
            set_fact(payload, company_index, "operating_cash_flow_cny", year, 150 + offset * 15)
            set_fact(payload, company_index, "capital_expenditure_cash_paid_cny", year, 20)


def prepared(payload):
    F._rehash(payload)
    package = S.validate_input(payload, repository_root=ROOT, allow_uncommitted_adapter=True)
    rows = [S.evaluate_company(company, freeze_at=package["freeze_at_value"]) for company in package["companies_validated"]]
    result = {
        "schema_version": S.OUTPUT_SCHEMA,
        "artifact_class": "FORMAL",
        "data_attestation_status": "PASSED",
        "eligible_for_phase4": True,
        "ranking_policy": "none",
        "strategy_rank": None,
        "freeze_at": payload["freeze_at"],
        "input_sha256": payload["payload_sha256"],
        "results": rows,
        "summary": {
            "company_count": len(rows),
            "status_counts": {status: sum(row["status"] == status for row in rows) for status in S.ALLOWED_STATUSES},
        },
    }
    result["output_sha256"] = S.canonical_sha256(result)
    return result


def rehash_result(result):
    result.pop("output_sha256", None)
    result["output_sha256"] = S.canonical_sha256(result)


class ResearchPriorityTests(unittest.TestCase):
    def test_capacity_neutral_financial_evidence_has_no_tier_or_rank(self):
        payload = raw_input(2)
        for index in range(2):
            make_strong(payload, index)
        evidence = R.build_financial_evidence(
            payload, prepared(payload), financial_policy()
        )
        self.assertEqual(
            evidence["evidence_mode"], "CAPACITY_NEUTRAL_FOUR_PILLAR_EVIDENCE"
        )
        self.assertNotIn("research_now_maximum", evidence["policy"])
        for record in evidence["records"]:
            self.assertFalse(
                {
                    "priority_tier_pre_capacity", "priority_tier",
                    "research_disposition", "research_priority_rank",
                }.intersection(record)
            )
            self.assertEqual(record["strong_pillar_count"], 4)

    def test_zero_interest_positive_ebit_is_valid_strong_safety_evidence(self):
        payload = raw_input()
        make_strong(payload, 0)
        set_fact(payload, 0, "interest_expense_cny", 2024, 0)
        set_fact(payload, 0, "ebit_cny", 2024, 100)
        source = prepared(payload)
        interest = source["results"][0]["checks"][2]

        self.assertEqual((interest["status"], interest["value"]), ("PASS", None))
        evidence = R.build_financial_evidence(
            payload, source, financial_policy()
        )
        self.assertEqual(
            evidence["records"][0]["pillar_states"]["financial_safety"],
            "STRONG",
        )

    def test_capacity_is_a_research_limit_not_a_weighted_score(self):
        payload = raw_input(45)
        for index in range(45):
            make_strong(payload, index)
        source = prepared(payload)
        evidence = R.build_financial_evidence(payload, source, policy())
        result = R.build_funnel(payload, source, policy())
        self.assertEqual(len(evidence["records"]), 45)
        self.assertTrue(all(row["research_disposition"] == "UNASSIGNED" for row in evidence["records"]))
        self.assertEqual(result["native_eligible_count"], 45)
        self.assertEqual(result["priority_tier_counts"], {"A": 20, "B": 25, "C": 0})
        self.assertEqual(result["research_disposition_counts"]["RESEARCH_NOW"], 20)
        self.assertEqual(result["research_disposition_counts"]["RESERVE_NEXT"], 20)
        self.assertEqual(result["research_disposition_counts"]["WAITLIST_CAPACITY"], 5)
        self.assertEqual(result["research_now_symbols"], [f"600{index:03d}.SH" for index in range(1, 21)])
        self.assertEqual(result["reserve_symbols"], [f"600{index:03d}.SH" for index in range(21, 41)])
        self.assertFalse(result["returns_loaded"])
        self.assertFalse(result["alpha_factors_loaded"])
        self.assertEqual(result["model_calls_made"], 0)
        self.assertFalse(any("score" in key.lower() for row in result["records"] for key in row))

    def test_legacy_24_plus_16_policy_remains_reproducible(self):
        legacy = json.loads((ROOT / R.LEGACY_POLICY_PATH).read_text())
        validated = R.validate_policy(legacy)
        self.assertEqual(validated["policy_id"], "berkshire_research_priority_v1")
        self.assertEqual(validated["research_now_maximum"], 24)
        self.assertEqual(validated["research_reserve_maximum"], 16)

    def test_no_minimum_fill_and_recent_deterioration_is_deferred(self):
        payload = raw_input(2)
        for index in range(2):
            make_strong(payload, index)
        set_fact(payload, 1, "roe_pct", 2024, 5)
        set_fact(payload, 1, "net_profit_total_cny", 2024, 20)
        set_fact(payload, 1, "revenue_cny", 2024, 400)
        set_fact(payload, 1, "operating_cash_flow_cny", 2024, 0)
        result = R.build_funnel(payload, prepared(payload), policy())
        by_symbol = {row["symbol"]: row for row in result["records"]}
        self.assertEqual(result["research_disposition_counts"]["RESEARCH_NOW"], 1)
        self.assertTrue(result["research_now_below_preferred_minimum"])
        self.assertEqual(by_symbol["600002.SH"]["priority_tier"], "C")
        self.assertIn("SEVERE_RECENT_DETERIORATION", by_symbol["600002.SH"]["reason_codes"])

    def test_review_exemption_can_never_enter_a(self):
        payload = raw_input()
        make_strong(payload, 0)
        source = prepared(payload)
        source["results"][0]["status"] = "REVIEW_EXEMPT"
        source["results"][0]["checks"][0]["status"] = "EXEMPT_REVIEW"
        source["results"][0]["exemptions"] = [{"id": "TEST", "status": "REVIEW_REQUIRED"}]
        rehash_result(source)
        record = R.build_funnel(payload, source, policy())["records"][0]
        self.assertEqual(record["priority_tier"], "B")
        self.assertEqual(record["research_disposition"], "WAITLIST_REVIEW")
        self.assertIn("NATIVE_EXEMPTION_REVIEW_REQUIRED", record["reason_codes"])

    def test_input_and_screen_hashes_are_binding(self):
        payload = raw_input()
        make_strong(payload, 0)
        source = prepared(payload)
        source["freeze_at"] = "2024-01-01T15:30:00+08:00"
        with self.assertRaisesRegex(S.InputContractError, "screen output hash mismatch"):
            R.build_funnel(payload, source, policy())


if __name__ == "__main__":
    unittest.main()
