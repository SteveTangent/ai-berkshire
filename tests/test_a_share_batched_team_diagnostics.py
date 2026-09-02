from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_batched_team_diagnostics as D
import a_share_top10_research as R


def test_cost_cash_prefix_and_trim_diagnostics_do_not_add_candidates():
    events = []
    for rank, profit in enumerate(("100", "200", "-300", "400"), 1):
        events.append({"status": "COMPLETE", "candidate_rank": rank, "symbol": str(rank),
                       "net_profit": profit, "gross_profit": str(int(profit) + 10),
                       "costs_total": "10", "buy_notional": "19000", "net_return": str(int(profit) / 20000)})
    source = {"status": "COMPLETE", "candidate_membership_modified": False,
              "rows": [{"date": "20250101", "horizon": 30, "events": events}]}
    result = D.analyze(source)
    row = result["row_diagnostics"][0]
    assert row["account_net_return"] == "0.004"
    assert row["selected_slot_net_return"] == "0.005"
    assert row["account_cost_drag"] == "0.0004"
    assert row["trim_one_best_one_worst_mean_stock_slot_return"] == "0.0075"
    prefix = next(item for item in result["rank_prefix_rows"] if item["prefix"] == 2)
    assert prefix["account_net_return"] == "0.003"
    assert prefix["unselected_cash_slots"] == 3
    assert result["candidate_membership_changed"] is False


def test_frozen_wait_status_can_only_remove_original_event_and_leave_cash():
    events = [
        {"status": "COMPLETE", "candidate_rank": 1, "symbol": "A", "net_profit": "100",
         "gross_profit": "110", "costs_total": "10", "buy_notional": "19000", "net_return": "0.005"},
        {"status": "COMPLETE", "candidate_rank": 2, "symbol": "B", "net_profit": "-500",
         "gross_profit": "-490", "costs_total": "10", "buy_notional": "18000", "net_return": "-0.025"},
    ]
    frozen = {
        "schema": "BerkshireBatchedTop10Freeze.v1", "outcome_files_read": False,
        "days": [{"day": "20250101", "funded_top5": [
            {"rank": 1, "status": "PRIORITY_RESEARCH"},
            {"rank": 2, "status": "WAIT_FOR_CATALYST"},
        ]}],
    }
    frozen["release_sha256"] = R.digest(frozen)
    source = {
        "status": "COMPLETE", "candidate_membership_modified": False,
        "frozen_top10_release_sha256": frozen["release_sha256"],
        "rows": [{"date": "20250101", "horizon": 30, "benchmark_return": "0.01", "events": events}],
    }
    result = D.analyze(source, frozen)["frozen_status_execution_diagnostic"]
    row = result["rows"][0]
    assert row["priority_positions"] == 1 and row["wait_positions_removed"] == 1
    assert row["cash_slots"] == 4 and row["account_net_return"] == "0.001"
    assert row["net_excess_return"] == "-0.009"
    assert result["adds_security"] is False and result["reranks_security"] is False
