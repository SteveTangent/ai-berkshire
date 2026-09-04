"""Funded fixed-holding diagnostics after ALL four leader lists are frozen.

No model, network, selector, rebalance, or ASV3 import. The existing native
raw-price event engine owns execution, costs and corporate-action accounting.
"""
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import json
from pathlib import Path

import a_share_candidate_event_study as E
import a_share_top10_research as R

ARMS=("native_four","with_alpha")


def execution_protocol(capital, count):
    R.require(capital["schema"]=="BerkshireTop10FixedHoldingCapitalProtocol.v1", "CAPITAL_SCHEMA")
    R.require(capital["rebalance"] is False and capital["entry"]=="T_plus_1_open"
              and capital["exit"]=="T_plus_H_plus_1_open" and capital["lot_size_shares"]==100,
              "UNSUPPORTED_CAPITAL_RULE")
    selections = {
        5: "first_up_to_five_in_immutable_team_lead_order",
        10: "first_up_to_ten_in_immutable_team_lead_order",
    }
    maximum = capital["maximum_positions"]
    R.require(maximum in selections and capital["selection"] == selections[maximum]
              and capital["research_list_maximum_size"] >= maximum
              and capital["benchmark"]["symbol"]=="000300.SH",
              "UNSUPPORTED_SELECTION_OR_BENCHMARK")
    budget=Decimal(capital["initial_capital_cny"])
    slot=Decimal(capital["slot_budget_cny_including_entry_costs"])
    R.require(budget.is_finite() and budget>0 and slot*maximum==budget,
              "CAPITAL_SLOTS_DO_NOT_SUM")
    costs=capital["costs"]
    return {
        "study_kind":"independent_candidate_events_not_portfolio",
        "stock_price_basis":"raw_unadjusted","entry_rule":"T_PLUS_1_OPEN","exit_rule":"T_PLUS_H_PLUS_1_OPEN",
        "horizons_sessions":capital["measurement_horizons_trading_days"],
        "expected_candidates_per_period":count,"shares_per_event":100,
        "event_notional_cny":str(slot),"cutoff_date":capital["latest_allowed_common_data_cutoff"],
        "maximum_exit_delay_sessions":capital["maximum_exit_delay_trading_days"],
        "commission_rate":costs["commission_rate_per_side"],"minimum_commission":costs["minimum_commission_cny"],
        "slippage_bps":costs["slippage_bps_per_side"],"slippage_model":"separate_notional_cost",
        "sell_stamp_tax_rates":[{"effective_from":"20080919","rate":costs["stamp_duty_sell_rate_before_20230828"]},
                                {"effective_from":"20230828","rate":costs["stamp_duty_sell_rate_from_20230828"]}],
        "transfer_fee_rates":[{"effective_from":"20080919","rate":costs["transfer_fee_rate_before_20220429"]},
                              {"effective_from":"20220429","rate":costs["transfer_fee_rate_from_20220429"]}],
        "price_tick":"0.01","reference_price_tolerance_ticks":"1",
        "cash_dividend_rule":"entry_le_record_lt_exit_no_reinvestment","dividend_tax_effective_from":"20150908",
        "dividend_tax_holding_period_convention":"acquisition_through_day_before_sale_calendar_anniversaries_clamped",
        "dividend_tax_rates":{"up_to_one_month":"0.20","up_to_one_year":"0.10","over_one_year":"0"},
        "benchmark_symbol":"000300.SH","benchmark_kind":"price_index",
        "excess_definition":"arithmetic_return_difference","unfilled_entry_rule":"retain_cash_slot_zero_return",
        "money_rounding":"ROUND_HALF_UP_CENT",
    }


def freeze_lists(run_root, capital_path, destination):
    """Research-only gate. No outcome file is opened until this succeeds."""
    run_root,capital_path,destination=Path(run_root),Path(capital_path),Path(destination)
    capital=R.parse_response(capital_path.read_bytes())
    execution_protocol(capital,1)
    lists=[]
    for day in capital["freeze_dates"]:
        for arm in ARMS:
            run=run_root/day/arm
            state=R.status(run)
            R.require(state["state"]=="REAL_REPORT_VALIDATED_NOT_PUBLISHED", "ALL_LEADERS_MUST_BE_VALIDATED_BEFORE_OUTCOMES")
            _,spec,_=R._load(run)
            R.require(spec["freeze_at"][:10].replace("-","")==day and spec["arm"].lower()==arm
                      and spec["research_horizon_trading_days"]==capital["measurement_horizons_trading_days"],
                      "RESEARCH_MEASUREMENT_SCOPE_MISMATCH")
            report=R.parse_response((run/(R.LEAD+".raw")).read_bytes())
            bundle=R.parse_response((R.ROOT/spec["data_manifest"]["path"]).read_bytes())
            selected=[]
            for rank,item in enumerate(report["ranking"][:capital["maximum_positions"]],1):
                identity=bundle["coverage_rows"][item["company_id"]]
                selected.append({"symbol":identity["symbol"],"name":identity["name"],"candidate_rank":rank})
            lists.append({"as_of":day,"arm":arm,"freeze_at":spec["freeze_at"],"run_directory":str(run.relative_to(R.ROOT)),
                "input_sha256":R.digest(spec),"leader_raw_sha256":R.file_hash(run/(R.LEAD+".raw")),
                "ranking":report["ranking"],"candidates":selected})
    release={"schema":"BerkshireFundedTop5Lists.v1","created_at":datetime.now(timezone.utc).isoformat(),
        "capital":capital,"capital_sha256":R.file_hash(capital_path),"lists":lists,
        "research_identity":R.identity(),"measurement_code_sha256":{Path(p).name:R.file_hash(p) for p in (__file__,E.__file__)},
        "outcome_files_read":False,"formal_purchase_enabled":False}
    if destination.exists():
        saved=R.parse_response(destination.read_bytes())
        R.require(saved["lists"]==lists and saved["capital_sha256"]==release["capital_sha256"]
                  and saved["measurement_code_sha256"]==release["measurement_code_sha256"],"FROZEN_LISTS_OR_PROTOCOL_CHANGED")
        return saved
    destination.parent.mkdir(parents=True,exist_ok=True)
    R._write_new(destination,release)
    return release


def cohort_summary(events, capital, *, benchmark_return, common_exit):
    """Always divide by the entire account, including unselected/cash slots."""
    total=Decimal(capital["initial_capital_cny"])
    R.require(len(events)<=capital["maximum_positions"],"TOO_MANY_POSITIONS")
    if any(e["status"] not in ("COMPLETE","ENTRY_NOT_EXECUTED_CASH") for e in events):
        return {"status":"BLOCKED","net_return":None,"events":events}
    net=sum((Decimal(e["net_profit"]) for e in events),Decimal(0))
    gross=sum((Decimal(e["gross_profit"]) for e in events),Decimal(0))
    cost=sum((Decimal(e["costs_total"]) for e in events),Decimal(0))
    invested=sum((Decimal(e.get("buy_notional","0")) for e in events),Decimal(0))
    receivable=sum((Decimal(e.get("dividend_receivable_cny","0")) for e in events),Decimal(0))
    unused=capital["maximum_positions"]-len(events)
    assets=total+net
    return {"status":"COMPLETE","initial_capital_cny":str(total),"net_assets_at_exit_cny":str(assets),
        "cash_at_exit_net_of_tax_provision_cny":str(assets-receivable),"dividend_receivable_cny":str(receivable),
        "net_profit_cny":str(net),"gross_profit_cny":str(gross),"costs_total_cny":str(cost),
        "net_return":str(net/total),"gross_return":str(gross/total),"benchmark_return":str(benchmark_return),
        "net_excess_return":str(net/total-benchmark_return),"initial_stock_exposure":str(invested/total),
        "selected_slots":len(events),"unselected_cash_slots":unused,"common_liquidation_date":common_exit,"events":events}


def measure(release, outcomes, *, evidence_policies=None):
    """Neutral raw outcomes only; the selected prefix/order cannot be changed."""
    capital=release["capital"]
    groups={}
    for item in release["lists"]:
        selected=item["candidates"]
        if not selected:
            groups[(item["as_of"],item["arm"])]=[]
            continue
        payload={"periods":[{"as_of":item["as_of"],"freeze_at":item["freeze_at"],
            "candidate_output_sha256":item["leader_raw_sha256"],"candidates":selected}],
            "calendar_sessions":outcomes["calendar_sessions"],"benchmark_daily":outcomes["benchmark_daily"],
            "securities":{c["symbol"]:outcomes["securities"][c["symbol"]] for c in selected}}
        rules=execution_protocol(capital,len(selected))
        # These must be separately supplied hash-bound issuer/query proofs,
        # not an automatic interpretation or a copy of a different experiment.
        policies=(evidence_policies or {}).get((item["as_of"],item["arm"]),{})
        R.require(set(policies)<= {"approved_suspension_evidence_sha256","approved_missing_suspension_evidence_sha256",
            "approved_corporate_action_evidence_sha256","non_implemented_dividend_policy",
            "pre_entry_share_gift_policy","cash_precision_policy","fractional_share_policy"},"EVIDENCE_CANNOT_OVERRIDE_EXECUTION_RULES")
        rules.update(policies)
        result=E.run_study(payload,rules)
        groups[(item["as_of"],item["arm"])]=result["events"]
    benchmark=E._index(outcomes["benchmark_daily"],"000300.SH","benchmark_daily")
    calendar=outcomes["calendar_sessions"]
    rows=[]
    with localcontext() as ctx:
        ctx.prec=34
        for day in capital["freeze_dates"]:
            for horizon in capital["measurement_horizons_trading_days"]:
                i=calendar.index(day)
                entry,planned_exit=calendar[i+1],calendar[i+horizon+1]
                R.require(planned_exit<=capital["latest_allowed_common_data_cutoff"],"OUTCOME_NOT_MATURE")
                selected_by_arm={arm:[e for e in groups[(day,arm)] if e["horizon_sessions"]==horizon] for arm in ARMS}
                common=max([planned_exit,*[e["actual_exit_date"] for values in selected_by_arm.values() for e in values if e.get("actual_exit_date")]])
                benchmark_return=E._benchmark_return(benchmark,entry,common)
                for arm,events in selected_by_arm.items():
                    summary=cohort_summary(events,capital,benchmark_return=benchmark_return,common_exit=common)
                    rows.append({"date":day,"arm":arm,"horizon":horizon,"entry":entry,"planned_exit":planned_exit,**summary})
    return {"schema":"BerkshireFundedTop5Returns.v1","status":"BLOCKED" if any(r["status"]=="BLOCKED" for r in rows) else "COMPLETE",
        "rows":rows,"capital":capital,"list_release_sha256":R.digest(release),"outcome_sha256":R.digest(outcomes),
        "independent_cohorts_not_continuous_nav":True,"model_calls":0,"formal_purchase_enabled":False}
