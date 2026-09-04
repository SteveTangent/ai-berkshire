from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_top10_history_team as Team


def test_history_team_batches_are_chronological_and_reuse_only_completed_dates():
    config = Team._load_config(Team.R.ROOT / "config/a_share_top10_history_team.json")
    requested, pending, reused = Team._batch(config, 1)
    assert requested == ["20220110", "20220328", "20220614", "20220823", "20221109"]
    assert pending == ["20220110", "20220328", "20220614", "20221109"]
    assert reused == ["20220823"]
    _, pending4, reused4 = Team._batch(config, 4)
    assert "20250618" not in pending4 and reused4 == ["20250618"]


def test_all_twenty_dates_appear_once_and_capacity_is_not_truncated():
    config = Team._load_config(Team.R.ROOT / "config/a_share_top10_history_team.json")
    dates = [day for rows in config["date_batches"] for day in rows]
    assert len(dates) == len(set(dates)) == 20
    assert config["operational_scope_maximum"] == 64
    assert config["specialist_batch_maximum"] == 12


def test_v3_uses_current_contract_without_reusing_different_universes():
    config = Team._load_config(Team.R.ROOT / "config/a_share_top10_history_team_v3.json")
    dates = [day for rows in config["date_batches"] for day in rows]
    assert len(dates) == len(set(dates)) == 20
    assert config["output_contract"] == Team.Structured.SCHEMA
    assert config["reused_complete_dates"] == {}
    assert config["specialist_batch_maximum"] == 32
    requested, pending, reused = Team._batch(config, 1)
    assert pending == requested and reused == []


def test_history_team_allows_versioned_research_scopes_without_changing_smd_configs():
    assert Team.ACTIVE_SCOPE_ARMS == {
        "L0_ALL_CURRENT_SMD",
        "P3_PIT_DEFENSIVE_ONLY",
        "K3_COMMON5_SEQUENTIAL_FUNNEL",
    }


def test_reserved_twenty_date_p3_agent_path_is_separate_and_exact():
    config = Team._load_config(
        Team.R.ROOT / "config/a_share_top10_history_team_p3_reserved20.json"
    )
    dates = [day for batch in config["date_batches"] for day in batch]
    assert len(dates) == len(set(dates)) == 20
    assert dates == sorted(dates)
    assert config["active_scope_arm"] == "P3_PIT_DEFENSIVE_ONLY"
    assert config["specialist_batch_maximum"] == 20
    assert config["reused_complete_dates"] == {}
    assert config["run_root_prefix"] == "local/berkshire-top10-p3-agent-reserved20/batch-"

    coverage = Team.Coverage._load_config(
        Team.R.ROOT / config["coverage_config"]["path"]
    )
    assert coverage["active_scope_arm"] == "P3_PIT_DEFENSIVE_ONLY"
    assert coverage["scope_sources"] == [coverage["candidate_release"]]

    capital_path = Team.PROJECT / coverage["capital_protocol_source"]["path"]
    capital = Team.R.parse_response(capital_path.read_bytes())
    assert capital["freeze_dates"] == dates
    assert capital["initial_capital_cny"] == "100000"
    assert capital["maximum_positions"] == 5
    assert capital["measurement_horizons_trading_days"] == [30, 60, 90, 120]


def test_reserved_twenty_date_k3_agent_path_is_top40_to_top10_only():
    config = Team._load_config(
        Team.R.ROOT / "config/a_share_top10_history_team_k3_reserved20.json"
    )
    dates = [day for batch in config["date_batches"] for day in batch]
    assert len(dates) == len(set(dates)) == 20
    assert dates == sorted(dates)
    assert config["active_scope_arm"] == "K3_COMMON5_SEQUENTIAL_FUNNEL"
    assert config["specialist_batch_maximum"] == 20
    assert config["top_n"] == 10
    assert config["reused_complete_dates"] == {}
    assert config["agent"] == {
        "model": "deepseek-v4-flash",
        "maximum_concurrency": 2,
        "retries": 0,
        "fallback": False,
        "maximum_calls_per_role_company_batch": 1,
    }

    coverage = Team.Coverage._load_config(
        Team.R.ROOT / config["coverage_config"]["path"]
    )
    assert coverage["active_scope_arm"] == "K3_COMMON5_SEQUENTIAL_FUNNEL"
    capital_path = Team.PROJECT / coverage["capital_protocol_source"]["path"]
    capital = Team.R.parse_response(capital_path.read_bytes())
    assert capital["freeze_dates"] == dates
    assert capital["initial_capital_cny"] == "100000"
    assert capital["maximum_positions"] == 10
    assert capital["selection"] == "first_up_to_ten_in_immutable_team_lead_order"


def test_strict78_p3_agent_plan_is_top10_only_and_not_started():
    config = Team._load_config(
        Team.R.ROOT / "config/a_share_top10_history_team_p3_strict78.json"
    )
    dates = [day for batch in config["date_batches"] for day in batch]
    assert len(dates) == len(set(dates)) == 78
    assert len(config["date_batches"]) == 16
    assert dates == sorted(dates)
    assert config["top_n"] == 10
    assert config["execution_state"] == "PREPARED_NOT_STARTED"
    assert config["active_scope_arm"] == "P3_PIT_DEFENSIVE_ONLY"
    assert config["agent"]["model"] == "deepseek-v4-flash"
    assert config["agent"]["retries"] == 0
    assert config["agent"]["fallback"] is False

    coverage = Team.Coverage._load_config(
        Team.R.ROOT / config["coverage_config"]["path"]
    )
    capital_path = Team.PROJECT / coverage["capital_protocol_source"]["path"]
    capital = Team.R.parse_response(capital_path.read_bytes())
    assert capital["freeze_dates"] == dates
    assert capital["maximum_positions"] == 10
    assert capital["selection"] == "first_up_to_ten_in_immutable_team_lead_order"
    assert capital["company_action_evidence_status"].startswith("PENDING_BY_DESIGN")
    assert capital["formal_purchase_enabled"] is False


def test_v3_freeze_passes_top10_capacity_to_generic_freezer(tmp_path, monkeypatch):
    config = {"schema": "BerkshireTop10HistoryTeamConfig.v3", "top_n": 10}
    monkeypatch.setattr(
        Team, "_load_plan", lambda _config, _index: ({}, {}, tmp_path, config)
    )
    seen = {}

    def fake_freeze(root, *, funded_capacity):
        seen.update(root=root, funded_capacity=funded_capacity)
        return {"frozen_days": 1}

    monkeypatch.setattr(Team.B, "freeze", fake_freeze)
    result = Team.freeze(Path("unused.json"), 1)
    assert seen == {"root": tmp_path, "funded_capacity": 10}
    assert result == {"status": "FROZEN", "batch_index": 1, "frozen_days": 1}
