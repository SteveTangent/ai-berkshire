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


def test_coverage_allows_smd_and_p3_only():
    assert Coverage.ACTIVE_SCOPE_ARMS == {
        "L0_ALL_CURRENT_SMD",
        "P3_PIT_DEFENSIVE_ONLY",
    }
