from decimal import Decimal
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_batched_team_capacity as C


def test_slot_budgets_preserve_cash_and_never_overspend():
    total = Decimal("100000")
    assert [C._slot_budget(total, count) for count in (5, 10, 20, 30)] == [
        Decimal("20000.00"), Decimal("10000.00"), Decimal("5000.00"), Decimal("3333.33")
    ]
    assert total - C._slot_budget(total, 30) * 30 == Decimal("0.10")


def test_selection_modes_use_the_same_prefix_and_leave_wait_slots_cash():
    prefix = [
        {"rank": 1, "symbol": "600001.SH", "name": "600001.SH", "status": "PRIORITY_RESEARCH"},
        {"rank": 2, "symbol": "600002.SH", "name": "600002.SH", "status": "WAIT_FOR_CATALYST"},
        {"rank": 3, "symbol": "600003.SH", "name": "600003.SH", "status": "PRIORITY_RESEARCH"},
    ]
    assert [row["candidate_rank"] for row in C._selected(prefix, "ALL_PREFIX")] == [1, 2, 3]
    assert [row["candidate_rank"] for row in C._selected(prefix, "PRIORITY_ONLY")] == [1, 3]


def test_public_queries_consolidate_overlapping_symbols_into_one_history_window():
    sessions = [f"20220{month}{day:02d}" for month in (1, 2, 3, 4, 5, 6, 7, 8, 9)
                for day in range(1, 29)]
    sessions = sorted(sessions)
    first, second = sessions[20], sessions[40]
    days = [
        {"day": first, "ordered_top30": [{"symbol": "600001.SH"}, {"symbol": "000001.SZ"}]},
        {"day": second, "ordered_top30": [{"symbol": "600001.SH"}]},
    ]
    capital = {"measurement_horizons_trading_days": [1], "maximum_exit_delay_trading_days": 0}
    queries = C._public_queries(days, capital, sessions)
    histories = [row for row in queries if row["kind"] == "unadjusted_history"]
    assert len(histories) == 2
    repeated = next(row for row in histories if row["ts_code"] == "600001.SH")
    assert repeated["start_date"] == sessions[12]
    assert repeated["end_date"] == sessions[42]


def test_capacity_request_changes_only_the_diagnostic_output_contract():
    source = {
        "request_hash": "placeholder",
        "contract": "formal Top10 contract",
        "fork_extension": "逐公司说明，最后最多10家。",
        "response_format": {"ranking": [{"reason": "old"}]},
    }
    source["request_hash"] = C.R.digest({key: value for key, value in source.items()
                                         if key != "request_hash"})
    merge = {"merge_sha256": "a" * 64}
    request = C._diagnostic_request(source, merge, source_root=C.R.ROOT / "local/source",
                                    day="P01", top_n=30)
    assert request["top_n"] == 30
    assert request["capacity_diagnostic"]["formal_top10_unchanged"] is True
    assert request["capacity_diagnostic"]["provider_outcome_fields_included"] is False
    assert "恰好30家" in request["fork_extension"]
    assert request["request_hash"] == C.R.digest({key: value for key, value in request.items()
                                                  if key != "request_hash"})
