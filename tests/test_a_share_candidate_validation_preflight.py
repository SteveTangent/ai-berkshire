from pathlib import Path
import sys


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_candidate_validation_preflight as Preflight


CONFIG = (
    Path(__file__).resolve().parents[1]
    / "config/a_share_candidate_validation_150.json"
)


def test_frozen_schedule_is_a_disjoint_20_80_20_30_partition():
    config = Preflight._load_config(CONFIG)
    groups = config["schedule"]["groups"]
    assert {name: len(values) for name, values in groups.items()} == {
        "observed_development": 20,
        "deterministic_candidate_validation": 80,
        "agent_ablation_reserved": 20,
        "final_lockbox": 30,
    }
    assert groups == Preflight._expected_groups(
        config["schedule"], groups["observed_development"]
    )
    assert "20260303" in groups["final_lockbox"]


def test_preflight_contract_has_no_model_or_outcome_access():
    config = Preflight._load_config(CONFIG)
    assert config["measurement"]["primary_horizon_sessions"] == 60
    assert config["statistics"]["primary_contrast"].startswith(
        "P3_PIT_DEFENSIVE_ONLY_MINUS_N0_NATIVE_ELIGIBLE"
    )
    assert config["safety"] == {
        "preflight_only": True,
        "outcome_values_read": False,
        "candidate_selections_generated": False,
        "model_allowed": False,
        "agent_allowed": False,
        "network_allowed": False,
        "asv3_strategy_runtime_allowed": False,
        "automatic_retry_allowed": False,
        "fallback_allowed": False,
        "formal_purchase_enabled": False,
    }


def test_audit_hash_ignores_only_generation_metadata():
    first = {"created_at": "one", "inventory_gate_passed": True}
    second = {"created_at": "two", "inventory_gate_passed": True}
    assert Preflight._audit_sha256(first) == Preflight._audit_sha256(second)
    second["inventory_gate_passed"] = False
    assert Preflight._audit_sha256(first) != Preflight._audit_sha256(second)


def test_mainboard_and_snapshot_readiness_rules_are_fail_closed():
    assert Preflight._is_mainboard({
        "board": "main", "exchange": "SSE", "ts_code": "600000.SH"
    })
    assert not Preflight._is_mainboard({
        "board": "star", "exchange": "SSE", "ts_code": "688001.SH"
    })
    complete = [{
        "status": "completed", "attempt_count": 1,
        "last_error_class": None, "retained_row_count": 12,
    }]
    empty = [{**complete[0], "retained_row_count": 0}]
    repaired = [{**complete[0], "attempt_count": 2}]
    assert Preflight._task_ready(complete, allow_empty=False) == (True, 12)
    assert Preflight._task_ready(repaired, allow_empty=False) == (True, 12)
    assert Preflight._task_ready(empty, allow_empty=False) == (False, 0)
    assert Preflight._task_ready([], allow_empty=False) == (False, 0)
