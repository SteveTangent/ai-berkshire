from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import a_share_pit_quality_screen as native_screen
import a_share_quality_plus_ablation as Q
from a_share_top10_research import ContractError, digest


def policy():
    return json.loads((ROOT / Q.POLICY_PATH).read_text(encoding="utf-8"))


def native_row(symbol, *, roe=15, fcf=1, interest=5, gross=25, cash=1, margin=10, dilution=10, status="PASS_STRICT"):
    values = (
        ("ten_year_average_roe", roe, "PASS"),
        ("five_year_cumulative_free_cash_flow", fcf, "PASS"),
        ("interest_coverage", interest, "PASS"),
        ("five_year_average_gross_margin", gross, "PASS"),
        ("five_year_average_ocf_to_net_profit", cash, "PASS"),
        ("ten_year_average_net_margin", margin, "PASS"),
        ("five_year_adjusted_share_dilution", dilution, "PASS"),
    )
    return {
        "symbol": symbol,
        "status": status,
        "checks": [
            {"metric": metric, "value": str(value), "status": check_status}
            for metric, value, check_status in values
        ],
    }


def financial_record(symbol, *, strong=2, weak=0, severe=False, roe=15):
    states = ["STRONG"] * strong + ["WEAK"] * weak
    states += ["ADEQUATE"] * (4 - len(states))
    return {
        "symbol": symbol,
        "native_status": "PASS_STRICT",
        "pillar_states": dict(zip(("profitability_durability", "cash_quality", "growth_consistency", "financial_safety"), states)),
        "strong_pillar_count": strong,
        "severe_recent_deterioration": severe,
        "metrics": {
            "recent_median_roe_pct": str(roe),
            "positive_fcf_ratio": "1",
            "earnings_variability": "0.1",
        },
    }


def price(*, r20=0.01, r60=0.10, r120=0.20, capture=0.5, drawdown=0.2):
    return {
        "last_close": 11.0,
        "ma60": 10.0,
        "returns": {"20": r20, "60": r60, "120": r120, "252": r120},
        "downside_capture252": capture,
        "max_drawdown252": drawdown,
        "benchmark_down_days252": 30,
    }


def test_policy_freezes_two_non_agent_non_trading_arms():
    rules = Q.validate_policy(policy())
    assert rules["direct"]["arm_id"] == Q.DIRECT_ARM
    assert rules["moderate_then_smd"]["arm_id"] == Q.MODERATE_SMD_ARM
    assert rules["target_scope"] == {
        "preferred_minimum": 35,
        "preferred_maximum": 45,
        "force_fill": False,
        "automatic_truncation": False,
    }
    assert rules["agent_allowed"] is rules["model_allowed"] is False


def test_direct_boundary_is_inclusive_except_positive_fcf():
    rules = Q.validate_policy(policy())
    assert Q._passes_direct(native_row("A"), rules)
    assert not Q._passes_direct(native_row("A", roe=14.999), rules)
    assert not Q._passes_direct(native_row("A", fcf=0), rules)
    assert not Q._passes_direct(native_row("A", status="REVIEW_EXEMPT"), rules)
    bank = native_row("BANK")
    bank["checks"][2].update(status="N/A", value=None)
    assert Q._passes_direct(bank, rules)


def test_moderate_boundary_requires_two_strong_no_weak_and_no_deterioration():
    rules = Q.validate_policy(policy())
    records = [
        financial_record("PASS"),
        financial_record("ONE_STRONG", strong=1),
        financial_record("WEAK", strong=3, weak=1),
        financial_record("DETERIORATING", severe=True),
    ]
    assert Q._moderate_members(records, rules) == {"PASS"}


def test_smd_is_recomputed_inside_moderate_pool_instead_of_intersecting_old_labels():
    records = {
        "A": financial_record("A", roe=20),
        "B": financial_record("B", roe=18),
    }
    companies = {
        "A": {"symbol": "A", "industry_code": "I", "price_metrics": price(r60=0.05, r120=0.10, capture=0.7)},
        "B": {"symbol": "B", "industry_code": "I", "price_metrics": price(r60=0.20, r120=0.30, capture=0.4)},
    }
    sectors = {
        "I": {
            "industry_code": "I",
            "returns": {"20": 0.0, "60": 0.02, "120": 0.04},
            "median_member_max_drawdown252": 0.3,
        }
    }
    baseline_policy = {
        "defensive_leader": {
            "minimum_benchmark_down_days": 20,
            "maximum_downside_capture": "0.80",
        }
    }
    members, labels = Q._recompute_smd(
        {"A", "B"}, records, companies, sectors, baseline_policy
    )
    assert members == {"A", "B"}
    assert "STRUCTURAL_FINANCIAL_CANDIDATE" in labels["A"]
    assert "MARKET_RELATIVE_LEADER" in labels["B"]
    assert "DEFENSIVE_LEADER" in labels["B"]


def test_integration_preserves_references_and_emits_no_return_or_agent_claim():
    rules = Q.validate_policy(policy())
    native_rows = [native_row("A"), native_row("B", roe=14)]
    screen = {
        "freeze_at": "2024-01-02T15:30:00+08:00",
        "results": native_rows,
    }
    screen["output_sha256"] = native_screen.canonical_sha256(screen)
    records = [financial_record("A", roe=20), financial_record("B", roe=18)]
    evidence = {
        "freeze_at": screen["freeze_at"],
        "screen_output_sha256": screen["output_sha256"],
        "records": records,
    }
    companies = [
        {"symbol": "A", "industry_code": "I", "price_metrics": price(r60=0.05, r120=0.10)},
        {"symbol": "B", "industry_code": "I", "price_metrics": price(r60=0.20, r120=0.30)},
    ]
    scopes = {
        "schema_version": "AshareSectorEvidenceCausalScopes.v1",
        "freeze_date": "20240102",
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "baseline": {
            "financial_evidence_sha256": digest(evidence),
            "policy": {
                "defensive_leader": {
                    "minimum_benchmark_down_days": 20,
                    "maximum_downside_capture": "0.80",
                }
            },
        },
        "arms": [
            {"arm_id": "N0_NATIVE_ELIGIBLE", "companies": companies, "research_symbols": ["A", "B"]},
            {"arm_id": "L0_ALL_CURRENT_SMD", "research_symbols": ["A"]},
        ],
        "sectors": [
            {
                "industry_code": "I",
                "returns": {"20": 0.0, "60": 0.02, "120": 0.04},
                "median_member_max_drawdown252": 0.3,
            }
        ],
    }
    scopes["output_sha256"] = digest(scopes)
    result = Q.build_quality_plus_ablation(screen, evidence, scopes, rules)
    arms = {arm["arm_id"]: arm for arm in result["arms"]}
    assert arms["N0_NATIVE_ELIGIBLE"]["research_symbols"] == ["A", "B"]
    assert arms["L0_ALL_CURRENT_SMD"]["research_symbols"] == ["A"]
    assert arms[Q.DIRECT_ARM]["research_symbols"] == ["A"]
    assert set(arms[Q.MODERATE_SMD_ARM]["research_symbols"]) == {"A", "B"}
    assert result["returns_loaded"] is False
    assert result["agent_calls_made"] == result["model_calls_made"] == 0


def test_hash_or_freeze_drift_is_blocked():
    row = native_row("A")
    screen = {"freeze_at": "2024-01-02T15:30:00+08:00", "results": [row]}
    screen["output_sha256"] = native_screen.canonical_sha256(screen)
    evidence = {
        "freeze_at": screen["freeze_at"],
        "screen_output_sha256": screen["output_sha256"],
        "records": [financial_record("A")],
    }
    scopes = {
        "schema_version": "AshareSectorEvidenceCausalScopes.v1",
        "freeze_date": "20240103",
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "baseline": {"financial_evidence_sha256": digest(evidence), "policy": {"defensive_leader": {"minimum_benchmark_down_days": 20, "maximum_downside_capture": "0.80"}}},
        "arms": [
            {"arm_id": "N0_NATIVE_ELIGIBLE", "companies": [{"symbol": "A", "industry_code": "I", "price_metrics": price()}], "research_symbols": ["A"]},
            {"arm_id": "L0_ALL_CURRENT_SMD", "research_symbols": ["A"]},
        ],
        "sectors": [{"industry_code": "I", "returns": {"20": 0, "60": 0, "120": 0}, "median_member_max_drawdown252": 0.3}],
    }
    scopes["output_sha256"] = digest(scopes)
    with pytest.raises(ContractError, match="QUALITY_PLUS_FREEZE_MISMATCH"):
        Q.build_quality_plus_ablation(screen, evidence, scopes, policy())
