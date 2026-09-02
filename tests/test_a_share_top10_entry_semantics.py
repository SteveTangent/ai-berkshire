from pathlib import Path
import copy
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_research_output as Output
import a_share_top10_entry_semantics as Entry
import a_share_top10_research as R


def _request():
    value = {
        "request_hash": "placeholder",
        "contract": "Berkshire contract",
        "fork_extension": "lead contract",
        "response_schema": Output.SCHEMA,
        "response_format": {
            "schema": Output.SCHEMA,
            "ranking": [{"company_id": "SELECTED_COMPANY", "status": "PRIORITY_RESEARCH",
                         "reason": "reason"}],
        },
    }
    value["request_hash"] = R.digest({key: item for key, item in value.items()
                                      if key != "request_hash"})
    return value


def _rank(research="PRIORITY_RESEARCH", posture="BUILD_READY", trigger=None):
    return {
        "company_id": "C001",
        "research_status": research,
        "paper_entry_posture": posture,
        "entry_trigger": trigger,
        "reason": "evidence-bound reason",
    }


def _shape_request():
    return {
        "role": R.LEAD,
        "model_id": "deepseek-v4-flash",
        "request_hash": "a" * 64,
        "comparison_scope": ["C001", "C002"],
        "top_n": 10,
    }


def _shape_value(row):
    return {
        "schema": Entry.RESPONSE_SCHEMA,
        "role": R.LEAD,
        "request_hash": "a" * 64,
        "model_id": "deepseek-v4-flash",
        "companies": [],
        "ranking": [row],
    }


def test_request_overlay_changes_only_leader_semantics_and_keeps_no_outcomes():
    source = _request()
    request = Entry._entry_request(source, source_file_sha256="b" * 64)
    assert request["response_schema"] == Entry.RESPONSE_SCHEMA
    assert request["response_format"]["ranking"][0]["paper_entry_posture"].startswith("BUILD_READY")
    assert request["entry_semantics"]["provider_outcome_fields_included"] is False
    assert request["entry_semantics"]["formal_purchase_enabled"] is False
    assert "全部公司" in request["fork_extension"]
    assert "不得只返回入选公司" in request["fork_extension"]
    assert request["request_hash"] == R.digest({key: value for key, value in request.items()
                                                if key != "request_hash"})


def test_entry_contract_accepts_independent_priority_and_wait_postures():
    request = _shape_request()
    Entry._entry_shape(_shape_value(_rank()), request)
    Entry._entry_shape(_shape_value(_rank(posture="WAIT_FOR_TRIGGER",
                                               trigger="量价冲突解除且风险反证未恶化")), request)
    Entry._entry_shape(_shape_value(_rank(posture="AVOID_THIS_CYCLE")), request)


def test_wait_research_cannot_be_silently_treated_as_build_ready():
    with pytest.raises(R.ContractError, match="WAIT_RESEARCH_CANNOT_BUILD"):
        Entry._entry_shape(
            _shape_value(_rank(research="WAIT_FOR_CATALYST", posture="BUILD_READY")),
            _shape_request(),
        )


def test_trigger_is_present_only_for_wait_for_trigger():
    with pytest.raises(R.ContractError, match="ENTRY_TRIGGER_REQUIRED"):
        Entry._entry_shape(_shape_value(_rank(posture="WAIT_FOR_TRIGGER")), _shape_request())
    with pytest.raises(R.ContractError, match="ENTRY_TRIGGER_MUST_BE_NULL"):
        Entry._entry_shape(_shape_value(_rank(trigger="extra")), _shape_request())


def test_reference_projection_preserves_research_status_for_existing_validator():
    value = _shape_value(_rank(posture="WAIT_FOR_TRIGGER", trigger="observable trigger"))
    projected = Entry._reference_response(value)
    assert projected["schema"] == Output.SCHEMA
    assert projected["ranking"] == [{
        "company_id": "C001",
        "status": "PRIORITY_RESEARCH",
        "reason": "evidence-bound reason",
    }]
    assert "paper_entry_posture" not in projected["ranking"][0]


def test_build_ready_arm_leaves_other_slots_as_cash_without_replacement():
    ranking = [
        {**_rank(), "company_id": "C001"},
        {**_rank(posture="WAIT_FOR_TRIGGER", trigger="trigger"), "company_id": "C002"},
        {**_rank(posture="AVOID_THIS_CYCLE"), "company_id": "C003"},
    ]
    assert Entry.arm_company_ids(ranking, "RESEARCH_TOP10_EVENT") == ["C001", "C002", "C003"]
    assert Entry.arm_company_ids(ranking, "BUILD_READY_TOP10") == ["C001"]


def test_actual_frozen_reference_report_passes_after_lossless_semantic_projection():
    root = R.ROOT / "local/sector-evidence-agent-v3-overextension-mask-transport-recovery-001/20220823"
    source_request = R.parse_response((root / "team-lead-request.json").read_bytes())
    request = Entry._entry_request(
        source_request, source_file_sha256=R.file_hash(root / "team-lead-request.json")
    )
    old = R.parse_response((root / "team-lead.normalized.c25f21e93af1.json").read_bytes())
    value = copy.deepcopy(old)
    value["schema"] = Entry.RESPONSE_SCHEMA
    value["request_hash"] = request["request_hash"]
    value["ranking"] = [{
        "company_id": item["company_id"],
        "research_status": item["status"],
        "paper_entry_posture": (
            "BUILD_READY" if item["status"] == "PRIORITY_RESEARCH" else "WAIT_FOR_TRIGGER"
        ),
        "entry_trigger": (
            None if item["status"] == "PRIORITY_RESEARCH" else "原等待条件获得冻结后新证据确认"
        ),
        "reason": item["reason"],
    } for item in old["ranking"]]
    normalized, _ = Entry.validate_entry_response(value, request)
    assert len(normalized["ranking"]) == 10
    assert normalized["ranking"][0]["paper_entry_posture"] == "BUILD_READY"
