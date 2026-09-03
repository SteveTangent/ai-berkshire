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


def test_history_team_allows_versioned_p3_scope_without_changing_smd_configs():
    assert Team.ACTIVE_SCOPE_ARMS == {
        "L0_ALL_CURRENT_SMD",
        "P3_PIT_DEFENSIVE_ONLY",
    }
