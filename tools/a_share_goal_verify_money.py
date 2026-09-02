"""Independent arithmetic receipt for this completed, fixed-slot pilot.

Uses Decimal and the frozen fee table, not the economic engine's calculations.
Not a new live gate: a failed check reports an accounting discrepancy to fix.
"""
import argparse
from decimal import Decimal as D, ROUND_HALF_UP, localcontext
from pathlib import Path

import a_share_goal_measure as M
import a_share_top10_research as R


def cents(value):
    return value.quantize(D("0.01"), rounding=ROUND_HALF_UP)


def fees(notional, day, selling, costs):
    transfer = costs["transfer_fee_rate_before_20220429" if day < "20220429" else "transfer_fee_rate_from_20220429"]
    stamp = costs["stamp_duty_sell_rate_before_20230828" if day < "20230828" else "stamp_duty_sell_rate_from_20230828"]
    return {"commission": cents(max(D(costs["minimum_commission_cny"]), notional * D(costs["commission_rate_per_side"]))),
        "slippage": cents(notional * D(costs["slippage_bps_per_side"]) / 10000),
        "transfer_fee": cents(notional * D(transfer)), "stamp_tax": cents(notional * D(stamp)) if selling else D(0)}


def verify(run):
    release = R.parse_response((run / "frozen-lists.json").read_bytes())
    baseline = R.parse_response((run / "baseline-v1.returns.json").read_bytes())
    diagnostics = R.parse_response((run / "diagnostic-v1.returns.json").read_bytes())
    datasets = [R.parse_response((run / name).read_bytes()) for name in
                ("baseline-v1.outcomes.json", "diagnostic-v1.outcomes.json")]
    securities = {s: b for data in datasets for s, b in data["securities"].items()}
    prices = {s: {r["trade_date"]: r for r in b["daily"]} for s, b in securities.items()}
    benchmark = {r["trade_date"]: D(str(r["open"])) for r in datasets[0]["benchmark_daily"]}
    calendar = datasets[0]["calendar_sessions"]
    capital = release["capital"]
    costs, slot, initial = capital["costs"], D(capital["slot_budget_cny_including_entry_costs"]), D(capital["initial_capital_cny"])
    rows = baseline["rows"] + diagnostics["D1_wait_cash"] + diagnostics["D2_original_ranks_6_to_10"]
    unique_events = set()
    with localcontext() as context:
        context.prec = 40
        for row in rows:
            assert row["status"] == "COMPLETE" and len(row["events"]) <= 5
            i = calendar.index(row["date"])
            assert row["entry"] == calendar[i+1] and row["planned_exit"] == calendar[i+row["horizon"]+1]
            expected_benchmark = benchmark[row["common_liquidation_date"]] / benchmark[row["entry"]] - 1
            assert abs(D(row["benchmark_return"]) - expected_benchmark) < D("1e-32")
            gross = net = total_cost = invested = D(0)
            for event in row["events"]:
                assert event["status"] == "COMPLETE" and event["exit_delay_sessions"] == 0
                shares = D(event["shares_at_entry"])
                assert shares > 0 and shares % 100 == 0 and D(event["exit_shares"]) == shares
                entry, exit_day, symbol = event["actual_entry_date"], event["actual_exit_date"], event["symbol"]
                entry_price, exit_price = D(str(prices[symbol][entry]["open"])), D(str(prices[symbol][exit_day]["open"]))
                assert entry_price == D(event["entry_open"]) and exit_price == D(event["exit_open"])
                buy, sell = entry_price * shares, exit_price * shares
                buy_fees, sell_fees = fees(buy, entry, False, costs), fees(sell, exit_day, True, costs)
                for actual, expected in ((event["buy_costs"], buy_fees), (event["sell_costs"], sell_fees)):
                    assert all(D(actual[k]) == value for k, value in expected.items())
                    assert D(actual["total"]) == sum(expected.values())
                assert buy == D(event["buy_notional"]) and sell == D(event["sell_notional"])
                assert buy + sum(buy_fees.values()) <= slot
                next_lot = buy + entry_price * 100
                assert next_lot + sum(fees(next_lot, entry, False, costs).values()) > slot
                assert D(event["entry_cash_residual_cny"]) == slot - buy - sum(buy_fees.values())
                dividend = tax = D(0)
                for action in event["corporate_actions"]:
                    assert entry <= action["record_date"] < exit_day
                    cash = cents(D(action["cash_div_tax_per_original_share"]) * D(action["entitled_shares"]))
                    assert cash == D(action["cash_gross"]) and D(action["bonus_shares_allocated"]) == 0
                    dividend += cash
                    # These actual 30/90-session positions all exceed one calendar month and are under a year.
                    assert D(action["dividend_tax_rate"]) == D("0.10")
                    tax += cents(cash * D("0.10"))
                assert dividend == D(event["cash_dividend_gross"]) and tax == D(event["dividend_tax"])
                event_gross = sell - buy + dividend
                event_cost = sum(buy_fees.values()) + sum(sell_fees.values()) + tax
                assert event_gross == D(event["gross_profit"]) and event_cost == D(event["costs_total"])
                assert event_gross - event_cost == D(event["net_profit"])
                gross += event_gross
                total_cost += event_cost
                net += event_gross - event_cost
                invested += buy
                unique_events.add((row["date"], row["horizon"], symbol))
            assert gross == D(row["gross_profit_cny"]) and total_cost == D(row["costs_total_cny"])
            assert net == D(row["net_profit_cny"]) and initial + net == D(row["net_assets_at_exit_cny"])
            assert net / initial == D(row["net_return"]) and invested / initial == D(row["initial_stock_exposure"])
            assert abs(D(row["net_excess_return"]) - (net / initial - expected_benchmark)) < D("1e-32")
    receipt = {"status": "PASSED", "rows": len(rows), "event_records": sum(len(r["events"]) for r in rows),
        "unique_date_horizon_stock_events": len(unique_events), "initial_capital_cny": str(initial),
        "verified": ["raw opening prices", "T+1 entry and trading-session horizon", "largest affordable 100-share lot",
                     "dated fees rounded per component", "dividend cash and tax", "cash and full-account denominator", "aligned benchmark"],
        "does_not_certify": ["strict historical archived PIT", "model inference correctness", "whole-market selection", "alpha"],
        "baseline_sha256": R.file_hash(run / "baseline-v1.returns.json"),
        "diagnostics_sha256": R.file_hash(run / "diagnostic-v1.returns.json"), "verification_code_sha256": R.file_hash(__file__)}
    M.save(run / "money-verification-v1.json", receipt)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", required=True, type=Path)
    print(verify(parser.parse_args().run_root.resolve()))
