from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_top10_history_coverage as Coverage


def test_coverage_config_keeps_full_scope_and_no_outcomes():
    config = Coverage._load_config(
        Coverage.R.ROOT / "config/a_share_top10_history_coverage.json"
    )
    assert config["operational_scope_maximum"] == 64
    assert config["research_list_maximum"] == 10
    assert config["safety"]["automatic_truncation"] is False
    assert config["safety"]["outcomes_read_for_selection"] is False


def test_price_gap_audit_requires_all_current_alpha_inputs():
    complete = {
        "price_metrics": {
            "returns": {key: 0 for key in ("20", "60", "120", "252")},
            "max_drawdown252": 0,
            "downside_capture252": 0,
            "benchmark_down_days252": 1,
        },
        "factor_confirmation": {"status": "SUPPORT"},
        "macd": {"status": "SUPPORT"},
    }
    assert Coverage._price_gaps(complete) == []
    incomplete = {**complete, "macd": {"status": None}}
    assert Coverage._price_gaps(incomplete) == ["macd.status"]


def test_coverage_allows_smd_p3_and_k3():
    assert Coverage.ACTIVE_SCOPE_ARMS == {
        "L0_ALL_CURRENT_SMD",
        "P3_PIT_DEFENSIVE_ONLY",
        "K3_COMMON5_SEQUENTIAL_FUNNEL",
    }


def test_strict78_coverage_is_top10_only_and_zero_model():
    config = Coverage._load_config(
        Coverage.R.ROOT / "config/a_share_top10_history_coverage_p3_strict78.json"
    )
    assert config["expected_date_count"] == 78
    assert config["active_scope_arm"] == "P3_PIT_DEFENSIVE_ONLY"
    assert config["research_list_maximum"] == 10
    assert config["safety"]["model_calls"] == 0
    assert config["safety"]["outcomes_read_for_selection"] is False


def test_coverage_audit_digest_excludes_creation_time():
    first = {"schema": "x", "created_at": "first", "date_count": 78}
    second = {"schema": "x", "created_at": "second", "date_count": 78}
    assert Coverage._audit_digest(first) == Coverage._audit_digest(second)
