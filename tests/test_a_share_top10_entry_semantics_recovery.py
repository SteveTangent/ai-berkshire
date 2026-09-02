from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_top10_entry_semantics as Entry
import a_share_top10_entry_semantics_recovery as Recovery
import a_share_top10_research as R


def _request():
    return {
        "role": R.LEAD,
        "model_id": "deepseek-v4-flash",
        "request_hash": "a" * 64,
        "comparison_scope": ["C001", "C002"],
        "top_n": 10,
    }


def _value(posture, trigger):
    return {
        "schema": Entry.RESPONSE_SCHEMA,
        "role": R.LEAD,
        "request_hash": "a" * 64,
        "model_id": "deepseek-v4-flash",
        "companies": [],
        "ranking": [{
            "company_id": "C001",
            "research_status": "PRIORITY_RESEARCH",
            "paper_entry_posture": posture,
            "entry_trigger": trigger,
            "reason": "reason remains required",
        }],
    }


def test_static_arm_may_keep_missing_wait_trigger_as_explicit_cash_limitation():
    assert Recovery._relaxed_shape(_value("WAIT_FOR_TRIGGER", None), _request()) == ["C001"]


def test_recovery_never_allows_trigger_on_build_ready_or_avoid():
    for posture in ("BUILD_READY", "AVOID_THIS_CYCLE"):
        with pytest.raises(R.ContractError, match="ENTRY_TRIGGER_MUST_BE_NULL"):
            Recovery._relaxed_shape(_value(posture, "not allowed"), _request())


def test_recovery_never_turns_wait_research_into_build_ready():
    value = _value("BUILD_READY", None)
    value["ranking"][0]["research_status"] = "WAIT_FOR_CATALYST"
    with pytest.raises(R.ContractError, match="WAIT_RESEARCH_CANNOT_BUILD"):
        Recovery._relaxed_shape(value, _request())


def test_empty_trigger_string_is_not_silently_treated_as_missing():
    with pytest.raises(R.ContractError, match="ENTRY_TRIGGER_INVALID"):
        Recovery._relaxed_shape(_value("WAIT_FOR_TRIGGER", "  "), _request())
