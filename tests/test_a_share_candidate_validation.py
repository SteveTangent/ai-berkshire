# pyright: reportMissingImports=false
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import a_share_candidate_validation as V
import a_share_pit_smd_benchmark_ablation as S
import a_share_sector_leadership as L
from a_share_top10_research import ContractError, digest


def _policy():
    return json.loads((ROOT / V.POLICY_PATH).read_text())


def _arm(arm_id, symbols):
    return {
        "arm_id": arm_id,
        "role": "FIXTURE",
        "research_symbols": sorted(symbols),
        "research_count": len(symbols),
        "capacity_status": "FIXTURE",
        "rank": None,
        "predicted_return": None,
    }


def _fixture(regime="RISK_ON"):
    symbols = ["A", "B", "C", "D"]
    sector = {
        "schema_version": L.OUTPUT_SCHEMA,
        "freeze_date": "20240102",
        "market": {"regime": regime},
        "companies": [
            {"symbol": "A", "industry_code": "10"},
            {"symbol": "B", "industry_code": "10"},
            {"symbol": "C", "industry_code": "20"},
            {"symbol": "D", "industry_code": "20"},
        ],
        "returns_loaded": False,
        "model_calls_made": 0,
    }
    sector["output_sha256"] = digest(sector)
    arms = [
        _arm(S.NATIVE_ARM, symbols),
        _arm(S.LEGACY_SMD_ARM, ["A"]),
        _arm(S.PIT_S_ARM, ["A"]),
        _arm(S.PIT_M_ARM, ["B", "D"]),
        _arm(S.PIT_D_ARM, ["A", "C"]),
        _arm(S.PIT_SMD_ARM, symbols),
        _arm("R1_SECTOR_RELATIVE_QUALITY", ["A", "C"]),
        _arm("R2_MAINLINE_SECTOR_RELATIVE_QUALITY", ["A"]),
        _arm(S.MATCHED_MAINLINE_ARM, ["B", "C"]),
    ]
    smd = {
        "schema_version": S.OUTPUT_SCHEMA,
        "freeze_date": "20240102",
        "pit_sector_evidence_sha256": sector["output_sha256"],
        "arms": arms,
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
    }
    smd["output_sha256"] = digest(smd)
    return smd, sector


@pytest.mark.parametrize(
    ("regime", "expected"),
    [
        ("RISK_ON", {"B", "D"}),
        ("RISK_OFF", {"A", "C"}),
        ("NEUTRAL", {"A", "B", "C", "D"}),
        ("UNKNOWN", set()),
    ],
)
def test_p5_uses_only_the_frozen_regime_mapping(regime, expected):
    smd, sector = _fixture(regime)
    result = V.build_candidate_validation(smd, sector, _policy())
    arms = {row["arm_id"]: row for row in result["arms"]}
    assert set(arms[V.P5_ARM]["research_symbols"]) == expected
    assert result["regime_date_paused"] is (regime == "UNKNOWN")
    assert result["returns_loaded"] is False
    assert result["model_calls_made"] == result["agent_calls_made"] == 0


def test_c0_matches_p3_industries_and_is_stable_without_outcomes():
    smd, sector = _fixture()
    first = V.build_candidate_validation(smd, sector, _policy())
    second = V.build_candidate_validation(deepcopy(smd), deepcopy(sector), _policy())
    arms = {row["arm_id"]: row for row in first["arms"]}
    assert first == second
    assert arms[V.C0_ARM]["research_count"] == 2
    assert first["c0_target_industries"] == ["10", "20"]
    selected = set(arms[V.C0_ARM]["research_symbols"])
    by_symbol = {row["symbol"]: row["industry_code"] for row in sector["companies"]}
    assert {by_symbol[symbol] for symbol in selected} == {"10", "20"}
    assert not any("return" in key.lower() for key in first if key != "returns_loaded")


def test_source_hash_drift_is_rejected():
    smd, sector = _fixture()
    sector["market"]["regime"] = "RISK_OFF"
    with pytest.raises(ContractError, match="SECTOR_HASH_MISMATCH"):
        V.build_candidate_validation(smd, sector, _policy())
