# pyright: reportMissingImports=false
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import a_share_pit_smd_benchmark_ablation as A
import a_share_sector_leadership as L
import a_share_sector_relative_quality_ablation as R
from a_share_top10_research import ContractError, digest


def _json(path: str):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def _sessions(count=321):
    values = []
    current = date(2020, 1, 1)
    while len(values) < count:
        if current.weekday() < 5:
            values.append(current.strftime("%Y%m%d"))
        current += timedelta(days=1)
    return values


def _bars(days, down_return, up_return):
    price = 100.0
    output = []
    for index, day in enumerate(days):
        if index:
            price *= 1 + (down_return if index % 2 else up_return)
        output.append({"trade_date": day, "close": price})
    return output


def _record(symbol, roe):
    return {
        "symbol": symbol,
        "name": symbol,
        "native_status": "PASS_STRICT",
        "pillar_states": {
            "profitability_durability": "STRONG",
            "cash_quality": "STRONG",
            "growth_consistency": "STRONG",
            "financial_safety": "STRONG",
        },
        "strong_pillar_count": 4,
        "metrics": {
            "recent_median_roe_pct": str(roe),
            "positive_fcf_ratio": "1",
            "earnings_variability": "0.1",
        },
    }


def _fixture():
    days = _sessions()
    universe = {
        "S1A": _bars(days, -0.002, 0.018),
        "S1B": _bars(days, -0.006, 0.014),
        "S1C": _bars(days, -0.008, 0.013),
        "S2A": _bars(days, -0.002, -0.001),
        "S2B": _bars(days, -0.020, 0.003),
        "S2C": _bars(days, -0.018, 0.002),
    }
    context = {
        "schema_version": L.CONTEXT_SCHEMA,
        "freeze_date": days[-1],
        "classification": {
            "scheme": "OFFICIAL_CSRC_LISTED_COMPANY_MAJOR_CLASS_PIT",
            "level": "MAJOR_CLASS_2_DIGIT",
            "snapshot_available_from": days[-20],
            "published_at": days[-20],
            "source_hash": "a" * 64,
            "point_in_time": True,
        },
        "sector_price_method": "MEDIAN_MEMBER_PROXY",
        "industry_by_symbol": {
            symbol: {
                "industry_code": "10" if symbol.startswith("S1") else "20",
                "industry_name": "强行业" if symbol.startswith("S1") else "弱行业",
            }
            for symbol in universe
        },
        "benchmark_bars": _bars(days, -0.01, 0.012),
        "universe_bars": universe,
        "industry_bars": {},
    }
    evidence = {
        "freeze_at": (
            f"{days[-1][:4]}-{days[-1][4:6]}-{days[-1][6:]}T15:30:00+08:00"
        ),
        "records": [
            _record("S1A", 25), _record("S1B", 18), _record("S1C", 15),
            _record("S2A", 24), _record("S2B", 16), _record("S2C", 14),
        ],
    }
    leadership = L.build_sector_leadership(
        evidence, context, _json(L.POLICY_PATH)
    )
    native = sorted(universe)

    def arm(arm_id, symbols):
        return {
            "arm_id": arm_id,
            "role": "TEST_REFERENCE",
            "research_symbols": sorted(symbols),
            "research_count": len(symbols),
            "capacity_status": "TEST",
            "membership_reasons": {},
            "rank": None,
            "predicted_return": None,
        }

    current = {
        "schema_version": R.OUTPUT_SCHEMA,
        "freeze_date": days[-1],
        "pit_sector_evidence_sha256": leadership["output_sha256"],
        "arms": [
            arm("N0_NATIVE_ELIGIBLE", native),
            arm("L0_ALL_CURRENT_SMD", ["S1A", "S2A"]),
            arm("Q1_QUALITY_PLUS_DIRECT", ["S1A"]),
            arm("Q2_MODERATE_QUALITY_PLUS_SMD", ["S1A"]),
            arm(R.RELATIVE_QUALITY_ARM, ["S1A", "S2A"]),
            arm(R.MAINLINE_RELATIVE_QUALITY_ARM, ["S1A"]),
        ],
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
    }
    current["output_sha256"] = digest(current)
    return evidence, context, leadership, current


def test_pit_smd_is_rebuilt_from_pit_labels_and_not_legacy_membership():
    evidence, context, leadership, current = _fixture()
    result = A.build_pit_smd_benchmark_ablation(
        evidence,
        context,
        leadership,
        current,
        _json(R.POLICY_PATH),
        _json(A.POLICY_PATH),
    )
    arms = {row["arm_id"]: row for row in result["arms"]}
    companies = {row["symbol"]: row for row in leadership["companies"]}
    labels = {
        symbol: set(row["leader_labels"]) for symbol, row in companies.items()
    }
    assert set(arms[A.PIT_S_ARM]["research_symbols"]) == {
        symbol for symbol, values in labels.items() if A.S_LABEL in values
    }
    assert set(arms[A.PIT_M_ARM]["research_symbols"]) == {
        symbol for symbol, values in labels.items() if A.M_LABEL in values
    }
    assert set(arms[A.PIT_D_ARM]["research_symbols"]) == {
        symbol for symbol, values in labels.items() if A.D_LABEL in values
    }
    assert set(arms[A.PIT_SMD_ARM]["research_symbols"]) == set().union(
        arms[A.PIT_S_ARM]["research_symbols"],
        arms[A.PIT_M_ARM]["research_symbols"],
        arms[A.PIT_D_ARM]["research_symbols"],
    )
    assert arms[A.LEGACY_SMD_ARM]["role"] == (
        "LEGACY_NON_PIT_SMD_REFERENCE_ONLY_NO_CAUSAL_USE"
    )
    assert tuple(row["arm_id"] for row in result["arms"]) == A.ARM_ORDER
    assert result["returns_loaded"] is False
    assert result["agent_calls_made"] == result["model_calls_made"] == 0


def test_matched_arm_changes_only_the_selection_comparator():
    evidence, context, leadership, current = _fixture()
    result = A.build_pit_smd_benchmark_ablation(
        evidence,
        context,
        leadership,
        current,
        _json(R.POLICY_PATH),
        _json(A.POLICY_PATH),
    )
    arm = next(row for row in result["arms"] if row["arm_id"] == A.MATCHED_MAINLINE_ARM)
    assert result["same_universe_median_coverage"]["60"] == 6
    assert result["same_universe_median_coverage"]["120"] == 6
    assert arm["research_symbols"]
    assert all(
        "MAINLINE_RELATIVE_TO_SAME_PIT_UNIVERSE_MEDIAN" in reasons
        for reasons in arm["membership_reasons"].values()
    )
    assert not any("score" in key.lower() for key in result)


def test_context_drift_is_rejected_instead_of_repricing_saved_evidence():
    evidence, context, leadership, current = _fixture()
    changed = deepcopy(context)
    changed["universe_bars"]["S1A"][-1]["close"] *= 1.01
    with pytest.raises(ContractError, match="IDENTITY_INVALID"):
        A.build_pit_smd_benchmark_ablation(
            evidence,
            changed,
            leadership,
            current,
            _json(R.POLICY_PATH),
            _json(A.POLICY_PATH),
        )
