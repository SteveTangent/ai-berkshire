from datetime import date, timedelta
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_batched_team_return as B


ROOT = Path(__file__).resolve().parents[1]


def capital():
    return json.loads((ROOT / "config/a_share_batched_team_capital_protocol.json").read_text())


def frozen():
    return json.loads((ROOT / "local/sector-evidence-agent-v2/frozen-top10.json").read_text())


def sessions():
    current, end, values = date(2022, 1, 1), date(2026, 3, 31), []
    while current <= end:
        if current.weekday() < 5:
            values.append(current.strftime("%Y%m%d"))
        current += timedelta(days=1)
    return values


def test_frozen_funded_list_is_exact_leader_prefix_and_underfill_is_preserved():
    days = B.validate_frozen(frozen(), capital())
    assert [len(day["funded_top5"]) for day in days] == [5, 4]
    assert days[1]["funded_top5"] == days[1]["ordered_top10"]


def test_frozen_release_hash_or_prefix_change_is_rejected():
    value = frozen()
    value["days"][0]["funded_top5"] = value["days"][0]["funded_top5"][1:]
    value["release_sha256"] = B.R.digest({key: item for key, item in value.items() if key != "release_sha256"})
    with pytest.raises(B.R.ContractError, match="FUNDED_LIST_NOT_FROZEN_PREFIX"):
        B.validate_frozen(value, capital())


def test_task_plan_queries_every_selected_security_without_expanding_membership():
    days = B.validate_frozen(frozen(), capital())
    values = sessions()
    tasks = B.build_tasks(days, capital(), values)
    assert len(tasks) == 36
    assert {task["api_name"] for task in tasks} == set(B.APIS)
    assert len({task["params"]["ts_code"] for task in tasks}) == 9
    assert sum(task["api_name"] == "dividend" for task in tasks) == 9


def test_protocol_is_100k_five_slots_and_four_horizons():
    value = capital()
    assert value["initial_capital_cny"] == "100000"
    assert value["maximum_positions"] == 5
    assert value["slot_budget_cny_including_entry_costs"] == "20000"
    assert value["measurement_horizons_trading_days"] == [30, 60, 90, 120]
    B.T.execution_protocol(value, 1)


def test_selected_symbol_evidence_subset_is_hash_bound_without_changing_payload():
    evidence = [{"ts_code": "600000.SH", "ex_date": "20250102", "raw_row_sha256": "a" * 64}]
    payload = {"securities": {"600000.SH": {"corporate_action_evidence": evidence}}}
    protocol = {}
    policy = {"schema_version": "CashDividendPrecisionPolicy.v1"}
    configured = {
        "audited_corporate_action_evidence_source": {
            "subset_derivation": "exact selected-symbol subset of the approved complete evidence list"},
        "cash_precision_policy": policy,
    }
    result = B.apply_outcome_evidence_protocol(protocol, payload, configured)
    assert result["approved_corporate_action_evidence_sha256"] == B.E._canonical_sha256(evidence)
    assert result["cash_precision_policy"] is policy
    assert payload["securities"]["600000.SH"]["corporate_action_evidence"] == evidence
