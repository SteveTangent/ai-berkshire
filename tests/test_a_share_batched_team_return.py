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


def test_current_funded_selection_supports_top10_without_legacy_top5_alias():
    value = frozen()
    value["funded_capacity"] = 10
    for day in value["days"]:
        day["funded_selection"] = day["ordered_top10"][:10]
        day.pop("funded_top5", None)
    value["release_sha256"] = B.R.digest(
        {key: item for key, item in value.items() if key != "release_sha256"}
    )
    protocol = capital()
    protocol.update(
        maximum_positions=10,
        selection="first_up_to_ten_in_immutable_team_lead_order",
        slot_budget_cny_including_entry_costs="10000",
    )

    days = B.validate_frozen(value, protocol)
    assert [len(B._funded(day)) for day in days] == [10, 4]
    assert len(B.build_tasks(days, protocol, sessions())) == 56


def test_current_top10_release_preserves_empty_all_cash_day_and_real_name():
    value = frozen()
    value["funded_capacity"] = 10
    value["days"][0]["ordered_top10"][0]["name"] = "示例公司"
    value["days"][0]["funded_selection"] = value["days"][0]["ordered_top10"][:10]
    value["days"][1]["ordered_top10"] = []
    value["days"][1]["funded_selection"] = []
    for day in value["days"]:
        day.pop("funded_top5", None)
    value["release_sha256"] = B.R.digest(
        {key: item for key, item in value.items() if key != "release_sha256"}
    )
    protocol = capital()
    protocol.update(
        maximum_positions=10,
        selection="first_up_to_ten_in_immutable_team_lead_order",
        slot_budget_cny_including_entry_costs="10000",
    )

    days = B.validate_frozen(value, protocol)
    assert [len(B._funded(day)) for day in days] == [10, 0]
    assert len(B.build_tasks(days, protocol, sessions())) == 40


def test_current_top10_empty_release_measures_as_all_cash_without_event_engine():
    value = frozen()
    value["funded_capacity"] = 10
    for day in value["days"]:
        day["ordered_top10"] = []
        day["funded_selection"] = []
        day.pop("funded_top5", None)
    value["release_sha256"] = B.R.digest(
        {key: item for key, item in value.items() if key != "release_sha256"}
    )
    protocol = capital()
    protocol.update(
        maximum_positions=10,
        selection="first_up_to_ten_in_immutable_team_lead_order",
        slot_budget_cny_including_entry_costs="10000",
    )
    calendar = sessions()
    outcomes = {
        "calendar_sessions": calendar,
        "benchmark_daily": [
            {"ts_code": "000300.SH", "trade_date": day, "open": "100"}
            for day in calendar
        ],
        "securities": {},
    }

    result = B.calculate(
        value, protocol, outcomes, capital_protocol_file_sha256="a" * 64
    )

    assert result["status"] == "COMPLETE"
    assert len(result["rows"]) == 8
    assert all(row["net_return"] == "0" for row in result["rows"])
    assert all(row["selected_slots"] == 0 for row in result["rows"])
    assert all(row["unselected_cash_slots"] == 10 for row in result["rows"])


def test_current_funded_capacity_must_match_capital_protocol():
    value = frozen()
    value["funded_capacity"] = 10
    value["release_sha256"] = B.R.digest(
        {key: item for key, item in value.items() if key != "release_sha256"}
    )
    with pytest.raises(B.R.ContractError, match="FROZEN_FUNDED_CAPACITY_CHANGED"):
        B.validate_frozen(value, capital())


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
