#!/usr/bin/env python3
"""Non-selective diagnostics over completed frozen funded returns.

Every ablation reuses the exact executed events.  It may remove ranks, remove
costs, or change the reporting denominator, but it never adds a security or
feeds an outcome back to the research team.
"""
from __future__ import annotations

import argparse
from decimal import Decimal, localcontext
import json
from pathlib import Path
from typing import Any, cast

import a_share_top10_research as R


def _mean(values: list[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / len(values)


def _median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def _status_aware_diagnostic(
    result: dict[str, Any], rows: list[dict[str, Any]], frozen: dict[str, Any]
) -> dict[str, Any]:
    R.require(frozen.get("schema") == "BerkshireBatchedTop10Freeze.v1"
              and frozen.get("outcome_files_read") is False, "FROZEN_TOP10_REQUIRED")
    unsigned = {key: value for key, value in frozen.items() if key != "release_sha256"}
    R.require(frozen.get("release_sha256") == R.digest(unsigned)
              and result.get("frozen_top10_release_sha256") == frozen.get("release_sha256"),
              "FROZEN_TOP10_BINDING_CHANGED")
    statuses: dict[tuple[str, int], str] = {}
    for day in frozen.get("days", []):
        for item in day.get("funded_top5", []):
            key = day["day"], item["rank"]
            R.require(key not in statuses and item["status"] in {"PRIORITY_RESEARCH", "WAIT_FOR_CATALYST"},
                      "FROZEN_STATUS_CHANGED")
            statuses[key] = item["status"]
    counterfactual_rows = []
    with localcontext() as context:
        context.prec = 34
        for row in rows:
            events = cast(list[dict[str, Any]], row["events"])
            R.require(all((row["date"], event["candidate_rank"]) in statuses for event in events),
                      "FROZEN_STATUS_MISSING")
            selected = [event for event in events
                        if statuses[(row["date"], event["candidate_rank"])] == "PRIORITY_RESEARCH"]
            net_profit = sum((Decimal(event["net_profit"]) for event in selected), Decimal(0))
            gross_profit = sum((Decimal(event["gross_profit"]) for event in selected), Decimal(0))
            costs = sum((Decimal(event["costs_total"]) for event in selected), Decimal(0))
            exposure = sum((Decimal(event.get("buy_notional", "0")) for event in selected), Decimal(0))
            benchmark = Decimal(row["benchmark_return"])
            net_return = net_profit / Decimal("100000")
            counterfactual_rows.append({
                "date": row["date"], "horizon": row["horizon"],
                "priority_positions": len(selected), "wait_positions_removed": len(events) - len(selected),
                "cash_slots": 5 - len(selected), "initial_stock_exposure": str(exposure / Decimal("100000")),
                "account_net_return": str(net_return), "account_gross_return": str(gross_profit / Decimal("100000")),
                "benchmark_return": str(benchmark), "net_excess_return": str(net_return - benchmark),
                "net_profit_cny": str(net_profit), "costs_cny": str(costs),
            })
    aggregates = []
    for horizon in sorted({row["horizon"] for row in counterfactual_rows}):
        sample = [row for row in counterfactual_rows if row["horizon"] == horizon]
        net = [Decimal(row["account_net_return"]) for row in sample]
        benchmark = [Decimal(row["benchmark_return"]) for row in sample]
        aggregates.append({
            "horizon": horizon, "date_count": len(sample),
            "date_equal_mean_account_net_return": str(_mean(net)),
            "date_equal_mean_benchmark_return": str(_mean(benchmark)),
            "date_equal_mean_net_excess_return": str(_mean(net) - _mean(benchmark)),
            "date_equal_mean_initial_stock_exposure": str(_mean([
                Decimal(row["initial_stock_exposure"]) for row in sample
            ])),
            "combined_net_profit_cny": str(sum((Decimal(row["net_profit_cny"]) for row in sample), Decimal(0))),
            "combined_costs_cny": str(sum((Decimal(row["costs_cny"]) for row in sample), Decimal(0))),
        })
    return {
        "schema": "BerkshireFrozenStatusExecutionDiagnostic.v1",
        "source_frozen_top10_sha256": R.digest(frozen),
        "rule": "within_original_funded_prefix_keep_PRIORITY_RESEARCH_only; WAIT_FOR_CATALYST_slots_remain_cash; no_replacement",
        "rows": counterfactual_rows, "horizon_aggregates": aggregates,
        "uses_only_pre_outcome_frozen_status": True, "adds_security": False, "reranks_security": False,
        "constructed_after_outcomes": True, "diagnostic_only_not_independent_alpha_proof": True,
    }


def analyze(result: dict[str, Any], frozen: dict[str, Any] | None = None) -> dict[str, Any]:
    R.require(result.get("status") == "COMPLETE" and result.get("candidate_membership_modified") is False,
              "COMPLETED_FROZEN_RETURNS_REQUIRED")
    rows_value = result.get("rows")
    R.require(isinstance(rows_value, list) and rows_value, "RETURN_ROWS_REQUIRED")
    rows = cast(list[dict[str, Any]], rows_value)
    account = Decimal("100000")
    slot = Decimal("20000")
    row_diagnostics = []
    prefix_rows = []
    with localcontext() as context:
        context.prec = 34
        for row in rows:
            events_value = row.get("events")
            R.require(isinstance(events_value, list) and events_value, "EVENTS_INCOMPLETE")
            events = cast(list[dict[str, Any]], events_value)
            R.require(all(event["status"] in {"COMPLETE", "ENTRY_NOT_EXECUTED_CASH"} for event in events),
                      "EVENTS_INCOMPLETE")
            profits = [Decimal(event["net_profit"]) for event in events]
            slot_returns = [Decimal(event["net_return"]) for event in events]
            selected_slots = len(events)
            positive = sorted((value for value in profits if value > 0), reverse=True)
            negative = sorted((abs(value) for value in profits if value < 0), reverse=True)
            trimmed = sorted(slot_returns)[1:-1] if len(slot_returns) >= 4 else slot_returns
            buy_notional = sum((Decimal(event.get("buy_notional", "0")) for event in events), Decimal(0))
            net_profit = sum(profits, Decimal(0))
            gross_profit = sum((Decimal(event["gross_profit"]) for event in events), Decimal(0))
            costs = sum((Decimal(event["costs_total"]) for event in events), Decimal(0))
            row_diagnostics.append({
                "date": row["date"], "horizon": row["horizon"], "selected_slots": selected_slots,
                "account_net_return": str(net_profit / account), "account_gross_return": str(gross_profit / account),
                "account_cost_drag": str(costs / account),
                "selected_slot_net_return": str(net_profit / (slot * selected_slots)),
                "actual_stock_notional_profit_ratio": str(net_profit / buy_notional),
                "median_stock_slot_return": str(_median(slot_returns)),
                "trim_one_best_one_worst_mean_stock_slot_return": str(_mean(trimmed)),
                "winning_stock_count": len(positive), "losing_stock_count": len(negative),
                "largest_winner_share_of_positive_profit": str(positive[0] / sum(positive)) if positive else None,
                "largest_loser_share_of_absolute_loss": str(negative[0] / sum(negative)) if negative else None,
            })
            for count in range(1, 6):
                selected = [event for event in events if event["candidate_rank"] <= count]
                profit = sum((Decimal(event["net_profit"]) for event in selected), Decimal(0))
                prefix_rows.append({
                    "date": row["date"], "horizon": row["horizon"], "prefix": count,
                    "available_positions": len(selected), "unselected_cash_slots": 5 - len(selected),
                    "account_net_return": str(profit / account),
                    "selected_slot_net_return": str(profit / (slot * len(selected))) if selected else "0",
                })
    horizons = []
    for horizon in sorted({row["horizon"] for row in rows}):
        sample = [row for row in row_diagnostics if row["horizon"] == horizon]
        primary = [Decimal(row["account_net_return"]) for row in sample]
        gross = [Decimal(row["account_gross_return"]) for row in sample]
        selected = [Decimal(row["selected_slot_net_return"]) for row in sample]
        robust = [Decimal(row["trim_one_best_one_worst_mean_stock_slot_return"]) for row in sample]
        horizons.append({
            "horizon": horizon, "date_count": len(sample),
            "mean_account_net_return": str(_mean(primary)), "mean_account_gross_return": str(_mean(gross)),
            "mean_cost_drag": str(_mean([Decimal(row["account_cost_drag"]) for row in sample])),
            "mean_selected_slot_net_return": str(_mean(selected)),
            "mean_trimmed_stock_slot_return": str(_mean(robust)),
            "cross_date_min_account_return": str(min(primary)), "cross_date_max_account_return": str(max(primary)),
            "cross_date_range": str(max(primary) - min(primary)),
            "positive_date_count": sum(value > 0 for value in primary),
        })
    prefix_horizons = []
    for horizon in sorted({row["horizon"] for row in prefix_rows}):
        for count in range(1, 6):
            sample = [Decimal(row["account_net_return"]) for row in prefix_rows
                      if row["horizon"] == horizon and row["prefix"] == count]
            prefix_horizons.append({"horizon": horizon, "prefix": count,
                                    "date_equal_mean_account_net_return": str(_mean(sample))})
    diagnostic = {
        "schema": "BerkshireBatchedTop10ReturnDiagnostics.v1",
        "source_return_sha256": R.digest(result),
        "row_diagnostics": row_diagnostics, "rank_prefix_rows": prefix_rows,
        "horizon_diagnostics": horizons, "rank_prefix_horizon_means": prefix_horizons,
        "candidate_membership_changed": False, "outcome_informed_reranking_performed": False,
        "diagnostic_only_not_independent_alpha_proof": True, "model_calls": 0,
        "formal_purchase_enabled": False,
    }
    if frozen is not None:
        diagnostic["frozen_status_execution_diagnostic"] = _status_aware_diagnostic(result, rows, frozen)
    return diagnostic


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--returns", type=Path, required=True)
    parser.add_argument("--frozen-top10", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    frozen = R.parse_response(args.frozen_top10.read_bytes()) if args.frozen_top10 is not None else None
    result = analyze(R.parse_response(args.returns.read_bytes()), frozen)
    if args.output.exists():
        R.require(R.parse_response(args.output.read_bytes()) == result, "DIAGNOSTIC_ARTIFACT_CHANGED")
    else:
        R._write_new(args.output, result)
    print(json.dumps({"status": "COMPLETE", "horizon_diagnostics": result["horizon_diagnostics"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
