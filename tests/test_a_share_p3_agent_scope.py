from copy import deepcopy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_p3_agent_scope as P3
from a_share_top10_research import digest


def _hashed(value):
    return {**value, "output_sha256": digest(value)}


def _fixture():
    company = {
        "symbol": "600001.SH",
        "research_disposition": "RESEARCH",
        "leader_labels": ["DEFENSIVE_LEADER"],
    }
    scopes = _hashed({
        "freeze_date": "20240102",
        "arms": [{
            "arm_id": "D0_DEFENSIVE_ONLY",
            "companies": [company],
            "research_symbols": ["600001.SH"],
            "research_scope_status": "INSUFFICIENT_SCOPE_FOR_TOP10",
            "sector_state_counts": {"MIXED": 1},
        }],
        "baseline": {"classification": {"scheme": "CSRC", "point_in_time": True}},
        "coverage": {},
        "market": {},
        "sectors": [],
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
    })
    selection = _hashed({
        "freeze_date": "20240102",
        "arms": [{"arm_id": "P3_PIT_DEFENSIVE_ONLY", "research_symbols": ["600001.SH"]}],
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
    })
    financial = {"records": [{"symbol": "600001.SH", "native_status": "PASS_STRICT"}]}
    return scopes, selection, financial


def test_adapter_preserves_exact_p3_membership_and_records_known_limit():
    scopes, selection, financial = _fixture()
    period = P3.build_period(
        day="20240102",
        freeze_at="2024-01-02T15:30:00+08:00",
        input_sha256="input",
        screen_output_sha256="screen",
        financial_evidence=financial,
        pit_scopes=scopes,
        candidate_selection=selection,
    )
    adapted = period["scopes"]
    assert adapted["active_scope_arm"] == P3.P3_ARM
    assert adapted["active_research_symbols"] == ["600001.SH"]
    assert adapted["p3_membership_changed"] is False
    assert adapted["known_methodology_limitations"]
    assert period["financial_evidence"]["records"][0]["symbol"] == "600001.SH"


def test_adapter_rejects_any_p3_membership_drift():
    scopes, selection, financial = _fixture()
    changed = deepcopy(selection)
    changed["arms"][0]["research_symbols"] = ["600002.SH"]
    body = dict(changed)
    body.pop("output_sha256")
    changed["output_sha256"] = digest(body)
    try:
        P3.build_period(
            day="20240102",
            freeze_at="2024-01-02T15:30:00+08:00",
            input_sha256="input",
            screen_output_sha256="screen",
            financial_evidence=financial,
            pit_scopes=scopes,
            candidate_selection=changed,
        )
    except ValueError as exc:
        assert str(exc) == "P3_AGENT_MEMBERSHIP_NOT_EXACT_DEFENSIVE_ARM"
    else:
        raise AssertionError("membership drift was accepted")
