"""Synthetic prices only; real future outcomes are never loaded in these tests."""
import copy
from decimal import Decimal
import json
from pathlib import Path
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import a_share_top10_return_test as T
from test_a_share_candidate_event_study import payload,protocol,no_trading_costs,row,price_from,add_action
from tools import a_share_candidate_event_study as E


def capital():
    return json.loads((Path(__file__).resolve().parents[1]/"config/a_share_top10_30_90_capital_protocol.json").read_text())


def test_20000_budget_keeps_cash_and_charges_both_sides_on_actual_lots():
    rules=T.execution_protocol(capital(),1)
    rules.update(horizons_sessions=[5],cutoff_date="20241001")
    event=E.run_study(payload(),rules)["events"][0]
    assert event["status"]=="COMPLETE" and event["shares_at_entry"]=="1900"
    assert Decimal(event["entry_cash_residual_cny"])==Decimal("985.31")
    assert Decimal(event["net_profit"])==Decimal("-38.88")
    assert Decimal(event["net_return"])==Decimal("-38.88")/Decimal("20000")
    summary=T.cohort_summary([event],capital(),benchmark_return=Decimal(0),common_exit=event["actual_exit_date"])
    assert summary["unselected_cash_slots"]==4
    assert Decimal(summary["net_return"])==Decimal("-38.88")/Decimal("100000")
    assert Decimal(summary["net_assets_at_exit_cny"])==Decimal("99961.12")


def test_lot_that_fits_price_but_not_fees_stays_cash_no_next_stock():
    data=payload()
    price_from(data,0,"200")
    rules=T.execution_protocol(capital(),1)
    rules.update(horizons_sessions=[5],cutoff_date="20241001")
    event=E.run_study(data,rules)["events"][0]
    assert event["status"]=="ENTRY_NOT_EXECUTED_CASH" and event["shares_at_entry"]=="0"
    assert event["net_profit"]==event["costs_total"]=="0"


def test_empty_list_is_all_cash_and_still_compared_to_benchmark():
    summary=T.cohort_summary([],capital(),benchmark_return=Decimal("0.1"),common_exit="20240101")
    assert summary["net_return"]=="0" and summary["net_excess_return"]=="-0.1"
    assert Decimal(summary["net_assets_at_exit_cny"])==100000


def test_unresolved_position_blocks_full_result_not_removed_from_denominator():
    assert T.cohort_summary([{"status":"BLOCKED"}],capital(),benchmark_return=Decimal(0),common_exit="20240101")["net_return"] is None


def test_budget_sizing_does_not_change_legacy_100_share_results():
    event=E.run_study(payload(),no_trading_costs(protocol()))["events"][0]
    assert event["shares_at_entry"]=="100" and "entry_cash_residual_cny" not in event


def test_dividend_receivable_is_an_asset_not_reinvested_cash():
    data=payload()
    add_action(data,cash="1",record_index=3,ex_index=4,pay_index=8)
    price_from(data,4,"9")
    rules=no_trading_costs(T.execution_protocol(capital(),1))
    rules.update(horizons_sessions=[5],cutoff_date="20241001")
    event=E.run_study(data,rules)["events"][0]
    assert event["status"]=="COMPLETE"
    assert Decimal(event["dividend_receivable_cny"])==2000
    assert Decimal(event["net_assets_at_exit_cny"])==Decimal(event["cash_at_exit_net_of_tax_provision_cny"])+2000


def test_outcomes_remain_unopened_until_every_leader_is_validated(tmp_path):
    with pytest.raises((FileNotFoundError,T.R.ContractError)):
        T.freeze_lists(tmp_path,Path(__file__).resolve().parents[1]/"config/a_share_top10_30_90_capital_protocol.json",tmp_path/"release.json")
    assert not (tmp_path/"release.json").exists()


def test_capital_and_slot_budgets_cannot_silently_disagree():
    c=capital()
    c["slot_budget_cny_including_entry_costs"]="30000"
    with pytest.raises(T.R.ContractError,match="CAPITAL_SLOTS"):
        T.execution_protocol(c,5)


def test_top10_protocol_is_explicit_and_uses_ten_equal_slots():
    c=capital()
    c.update(maximum_positions=10,
             selection="first_up_to_ten_in_immutable_team_lead_order",
             slot_budget_cny_including_entry_costs="10000")
    rules=T.execution_protocol(c,10)
    assert rules["event_notional_cny"]=="10000"
    assert rules["expected_candidates_per_period"]==10


def test_unsupported_position_count_cannot_become_an_implicit_new_protocol():
    c=capital()
    c.update(maximum_positions=7,
             selection="first_up_to_seven_in_immutable_team_lead_order",
             slot_budget_cny_including_entry_costs=str(Decimal("100000")/7))
    with pytest.raises(T.R.ContractError,match="UNSUPPORTED_SELECTION"):
        T.execution_protocol(c,7)
