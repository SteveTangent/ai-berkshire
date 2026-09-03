# pyright: reportMissingImports=false
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import a_share_quality_plus_ablation as quality_plus
import a_share_sector_evidence_scope as scope_tool
import a_share_sector_leadership as leadership
import a_share_sector_relative_quality_ablation as S
from a_share_top10_research import ContractError, digest


def policy():
    return json.loads((ROOT / S.POLICY_PATH).read_text(encoding="utf-8"))


def financial_record(symbol, *, strong=2, roe=15, fcf=1, variability=0.1):
    return {
        "symbol": symbol,
        "strong_pillar_count": strong,
        "metrics": {
            "recent_median_roe_pct": str(roe),
            "positive_fcf_ratio": str(fcf),
            "earnings_variability": str(variability),
        },
    }


def sector(code, *, excess60, excess120, breadth, state="MIXED"):
    return {
        "industry_code": code,
        "industry_name": f"Industry {code}",
        "state": state,
        "excess_vs_csi300": {"60": excess60, "120": excess120},
        "breadth_above_ma60": breadth,
    }


def fixture():
    records = [
        financial_record("A", strong=3, roe=20),
        financial_record("B", strong=2, roe=18),
        financial_record("C", strong=2, roe=16),
    ]
    evidence = {"records": records}
    companies = [
        {"symbol": "A", "industry_code": "I", "industry_name": "Industry I"},
        {"symbol": "B", "industry_code": "I", "industry_name": "Industry I"},
        {"symbol": "C", "industry_code": "J", "industry_name": "Industry J"},
    ]
    scopes = {
        "schema_version": scope_tool.OUTPUT_SCHEMA,
        "freeze_date": "20240102",
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "arms": [
            {
                "arm_id": "N0_NATIVE_ELIGIBLE",
                "companies": companies,
                "research_symbols": ["A", "B", "C"],
            },
            {"arm_id": "L0_ALL_CURRENT_SMD", "research_symbols": ["A"]},
        ],
        "sectors": [
            sector("I", excess60=0.02, excess120=0.03, breadth=0.4),
            sector("J", excess60=-0.01, excess120=-0.02, breadth=0.3),
        ],
    }
    scopes["output_sha256"] = digest(scopes)
    pit = {
        "schema_version": leadership.OUTPUT_SCHEMA,
        "freeze_date": "20240102",
        "financial_evidence_sha256": digest(evidence),
        "classification": {
            "scheme": "OFFICIAL_CSRC_LISTED_COMPANY_MAJOR_CLASS_PIT",
            "level": "MAJOR_CLASS_2_DIGIT",
            "snapshot_available_from": "20231201",
            "published_at": "20231201",
            "source_hash": "a" * 64,
            "point_in_time": True,
        },
        "sector_price_method": "MEDIAN_MEMBER_PROXY",
        "coverage": {"industry_coverage": 1.0},
        "companies": companies,
        "sectors": scopes["sectors"],
        "returns_loaded": False,
        "model_calls_made": 0,
    }
    pit["output_sha256"] = digest(pit)
    prior = {
        "schema_version": quality_plus.OUTPUT_SCHEMA,
        "financial_evidence_sha256": digest(evidence),
        "evidence_scopes_sha256": scopes["output_sha256"],
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "arms": [
            {"arm_id": "N0_NATIVE_ELIGIBLE", "research_symbols": ["A", "B", "C"]},
            {"arm_id": "L0_ALL_CURRENT_SMD", "research_symbols": ["A"]},
            {"arm_id": quality_plus.DIRECT_ARM, "research_symbols": ["A", "B"]},
            {"arm_id": quality_plus.MODERATE_SMD_ARM, "research_symbols": ["A"]},
        ],
    }
    prior["output_sha256"] = digest(prior)
    return evidence, scopes, pit, prior


def test_policy_freezes_two_development_only_non_agent_arms():
    rules = S.validate_policy(policy())
    assert tuple(rules["new_arm_order"]) == S.NEW_ARMS
    assert rules["mainline_sector"]["minimum_signals_required"] == 2
    assert rules["mainline_sector"]["positive_absolute_return_required"] is False
    assert rules["sector_evidence"]["minimum_native_candidate_industry_coverage"] == "0.90"
    assert rules["model_allowed"] is rules["agent_allowed"] is False


def test_mainline_uses_two_of_three_and_allows_bear_market_relative_strength():
    rules = S.validate_policy(policy())
    selected, audit = S._mainline_sectors(
        [
            sector("RELATIVE", excess60=0.01, excess120=0.02, breadth=0.2),
            sector("BREADTH", excess60=0.01, excess120=-0.01, breadth=0.5),
            sector("ONE_ONLY", excess60=0.01, excess120=-0.01, breadth=0.49),
            sector("MISSING", excess60=0.01, excess120=None, breadth=0.8),
        ],
        rules,
    )
    assert selected == {"RELATIVE", "BREADTH"}
    assert audit["RELATIVE"]["passed_signal_count"] == 2
    assert audit["MISSING"]["known"] is False


def test_relative_quality_selects_one_per_industry_and_two_only_for_large_pool():
    rules = S.validate_policy(policy())
    symbols = [f"L{index:02d}" for index in range(11)] + ["SMALL1", "SMALL2"]
    companies = {
        symbol: {
            "symbol": symbol,
            "industry_code": "LARGE" if symbol.startswith("L") else "SMALL",
        }
        for symbol in symbols
    }
    records = {
        symbol: financial_record(symbol, strong=2, roe=10 + index)
        for index, symbol in enumerate(symbols)
    }
    members, reasons, counts = S._quality_members(
        native=set(symbols),
        companies=companies,
        financial_records=records,
        allowed_sectors={"LARGE", "SMALL"},
        policy=rules,
    )
    assert members == {"L10", "L09", "SMALL2"}
    assert counts == {"LARGE": 11, "SMALL": 2}
    assert reasons["L09"] == [
        "INDUSTRY_RELATIVE_FINANCIAL_CHALLENGER_NATIVE_POOL_GE_10"
    ]


def test_missing_structural_history_is_deferred_without_changing_native_capacity():
    rules = S.validate_policy(policy())
    symbols = [f"A{index:02d}" for index in range(10)] + ["GAP"]
    companies = {
        symbol: {"symbol": symbol, "industry_code": "I"}
        for symbol in symbols
    }
    records = {
        symbol: financial_record(symbol, strong=2, roe=10 + index)
        for index, symbol in enumerate(symbols[:-1])
    }
    records["GAP"] = {
        "symbol": "GAP",
        "strong_pillar_count": 0,
        "metrics": {"required_annual_period_at_freeze": "2023-12-31"},
        "reason_codes": ["INSUFFICIENT_CONSECUTIVE_ANNUAL_FACTS"],
    }

    members, _reasons, counts = S._quality_members(
        native=set(symbols),
        companies=companies,
        financial_records=records,
        allowed_sectors={"I"},
        policy=rules,
    )

    assert counts == {"I": 11}
    assert len(members) == 2
    assert "GAP" not in members


def test_integration_preserves_references_and_isolates_the_mainline_gate():
    evidence, scopes, pit, prior = fixture()
    result = S.build_sector_relative_quality_ablation(
        evidence, scopes, pit, prior, policy()
    )
    arms = {arm["arm_id"]: arm for arm in result["arms"]}
    assert tuple(arms) == S.ARM_ORDER
    assert arms[S.RELATIVE_QUALITY_ARM]["research_symbols"] == ["A", "C"]
    assert arms[S.MAINLINE_RELATIVE_QUALITY_ARM]["research_symbols"] == ["A"]
    assert result["mainline_sector_codes"] == ["I"]
    assert result["returns_loaded"] is False
    assert result["model_calls_made"] == result["agent_calls_made"] == 0
    assert arms[S.MAINLINE_RELATIVE_QUALITY_ARM]["rank"] is None
    assert arms[S.MAINLINE_RELATIVE_QUALITY_ARM]["predicted_return"] is None


def test_explicit_unknown_industry_at_coverage_gate_is_not_imputed_or_ranked():
    evidence, scopes, pit, prior = fixture()
    pit.pop("output_sha256")
    pit["companies"] = deepcopy(pit["companies"])
    pit["companies"][2]["industry_code"] = None
    pit["companies"][2]["industry_name"] = None
    pit["coverage"]["industry_coverage"] = 0.90
    pit["output_sha256"] = digest(pit)

    result = S.build_sector_relative_quality_ablation(
        evidence, scopes, pit, prior, policy()
    )
    arms = {arm["arm_id"]: arm for arm in result["arms"]}

    assert arms["N0_NATIVE_ELIGIBLE"]["research_symbols"] == ["A", "B", "C"]
    assert arms[S.RELATIVE_QUALITY_ARM]["research_symbols"] == ["A"]
    assert arms[S.MAINLINE_RELATIVE_QUALITY_ARM]["research_symbols"] == ["A"]


def test_hash_drift_and_incomplete_industry_coverage_are_blocked():
    evidence, scopes, pit, prior = fixture()
    drifted = deepcopy(prior)
    drifted["arms"][0]["research_symbols"].append("X")
    with pytest.raises(ContractError, match="SECTOR_RELATIVE_PRIOR_HASH_MISMATCH"):
        S.build_sector_relative_quality_ablation(
            evidence, scopes, pit, drifted, policy()
        )

    incomplete = deepcopy(pit)
    incomplete.pop("output_sha256")
    incomplete["sectors"] = incomplete["sectors"][:1]
    incomplete["companies"] = incomplete["companies"][:2]
    incomplete["coverage"]["industry_coverage"] = 2 / 3
    incomplete["output_sha256"] = digest(incomplete)
    with pytest.raises(
        ContractError, match="SECTOR_RELATIVE_PIT_SECTOR_IDENTITY_INVALID"
    ):
        S.build_sector_relative_quality_ablation(
            evidence, scopes, incomplete, prior, policy()
        )


def test_non_point_in_time_sector_map_is_rejected():
    evidence, scopes, pit, prior = fixture()
    pit.pop("output_sha256")
    pit["classification"]["point_in_time"] = False
    pit["output_sha256"] = digest(pit)
    with pytest.raises(
        ContractError, match="SECTOR_RELATIVE_PIT_SECTOR_IDENTITY_INVALID"
    ):
        S.build_sector_relative_quality_ablation(
            evidence, scopes, pit, prior, policy()
        )
