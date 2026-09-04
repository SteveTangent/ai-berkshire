"""Synthetic prices only: these checks do not read released candidate outcomes."""
import copy
from contextlib import redirect_stdout
from datetime import date, timedelta
from decimal import Decimal, localcontext
import hashlib
import gzip
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import a_share_candidate_event_study as E


def protocol(count=1, horizons=None):
    return {
        "study_kind": "independent_candidate_events_not_portfolio",
        "stock_price_basis": "raw_unadjusted", "entry_rule": "T_PLUS_1_OPEN",
        "exit_rule": "T_PLUS_H_PLUS_1_OPEN", "horizons_sessions": horizons or [5],
        "expected_candidates_per_period": count, "shares_per_event": 100,
        "cutoff_date": "20241001", "maximum_exit_delay_sessions": 0,
        "commission_rate": "0.0003", "minimum_commission": "5",
        "slippage_bps": "5", "slippage_model": "separate_notional_cost",
        "sell_stamp_tax_rates": [
            {"effective_from": "20080919", "rate": "0.001"},
            {"effective_from": "20230828", "rate": "0.0005"},
        ],
        "transfer_fee_rates": [
            {"effective_from": "20080919", "rate": "0.00002"},
            {"effective_from": "20220429", "rate": "0.00001"},
        ],
        "price_tick": "0.01", "reference_price_tolerance_ticks": "1",
        "cash_dividend_rule": "entry_le_record_lt_exit_no_reinvestment",
        "dividend_tax_effective_from": "20150908",
        "dividend_tax_holding_period_convention": "acquisition_through_day_before_sale_calendar_anniversaries_clamped",
        "dividend_tax_rates": {"up_to_one_month": "0.20", "up_to_one_year": "0.10", "over_one_year": "0"},
        "benchmark_symbol": "000300.SH", "benchmark_kind": "price_index",
        "excess_definition": "arithmetic_return_difference",
        "unfilled_entry_rule": "retain_cash_slot_zero_return", "money_rounding": "ROUND_HALF_UP_CENT",
    }


def payload(count=1, start="2023-08-22", session_count=30):
    current = date.fromisoformat(start)
    sessions = []
    # Not an exchange calendar; a deterministic TEST-ONLY weekday fixture.
    while len(sessions) < session_count:
        if current.weekday() < 5:
            sessions.append(current.strftime("%Y%m%d"))
        current += timedelta(days=1)
    symbols = [f"600{index:03d}.SH" for index in range(1, count + 1)]
    securities = {}
    for symbol in symbols:
        securities[symbol] = {
            "daily": [{"ts_code": symbol, "trade_date": day, "open": "10", "high": "10",
                       "low": "10", "close": "10", "pre_close": "10", "vol": "1000"} for day in sessions],
            "stk_limit": [{"ts_code": symbol, "trade_date": day, "up_limit": "11", "down_limit": "9"} for day in sessions],
            "suspend_d": [], "dividend": [],
            "query_coverage": {api: {"start_date": sessions[0], "end_date": sessions[-1], "complete_query": True}
                               for api in ("daily", "stk_limit", "suspend_d")},
        }
        securities[symbol]["query_coverage"]["dividend"] = {"complete_query": True}
    return {
        "periods": [{"as_of": sessions[0], "freeze_at": f"{start}T15:30:00+08:00",
                     "candidate_output_sha256": "a" * 64,
                     "candidates": [{"symbol": symbol, "candidate_rank": index, "name": f"synthetic-{index}"}
                                    for index, symbol in enumerate(symbols, 1)]}],
        "calendar_sessions": sessions, "securities": securities,
        "benchmark_daily": [{"ts_code": "000300.SH", "trade_date": day, "open": str(100 + index)}
                            for index, day in enumerate(sessions)],
    }


def security(data, symbol="600001.SH"):
    return data["securities"][symbol]


def row(data, api, index, symbol="600001.SH"):
    return next(value for value in security(data, symbol)[api]
                if value["trade_date"] == data["calendar_sessions"][index])


def add_action(data, cash="1", stock="0", record_index=3, ex_index=4, pay_index: int | None = 7, list_index=None):
    sessions = data["calendar_sessions"]
    action = {"ts_code": "600001.SH", "div_proc": "实施", "record_date": sessions[record_index],
              "ex_date": sessions[ex_index], "pay_date": sessions[pay_index] if pay_index is not None else None,
              "div_listdate": sessions[list_index] if list_index is not None else None,
              "cash_div_tax": cash, "cash_div": "DO_NOT_USE", "stk_div": stock,
              "stk_bo_rate": "0", "stk_co_rate": stock}
    security(data)["dividend"].append(action)
    return action


def price_from(data, index, price):
    for value in security(data)["daily"]:
        if value["trade_date"] >= data["calendar_sessions"][index]:
            for key in ("open", "high", "low", "close", "pre_close"):
                value[key] = price
    for value in security(data)["stk_limit"]:
        if value["trade_date"] >= data["calendar_sessions"][index]:
            value["down_limit"] = str(Decimal(price) * Decimal("0.9"))
            value["up_limit"] = str(Decimal(price) * Decimal("1.1"))


def no_trading_costs(rules):
    rules["commission_rate"] = rules["minimum_commission"] = rules["slippage_bps"] = "0"
    for key in ("sell_stamp_tax_rates", "transfer_fee_rates"):
        rules[key] = [{"effective_from": "20000101", "rate": "0"}]
    return rules


def canonical_sha256(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def approve_suspension_evidence(data, rules):
    rows = [item for sec in data["securities"].values() for item in sec.get("suspension_evidence", [])]
    rules["approved_suspension_evidence_sha256"] = canonical_sha256(
        sorted(rows, key=lambda item: (item["ts_code"], item["trade_date"], item["raw_row_sha256"])))


def bind_action_evidence(data, rules):
    rows = [item for sec in data["securities"].values() for item in sec.get("corporate_action_evidence", [])]
    rules["approved_corporate_action_evidence_sha256"] = canonical_sha256(
        sorted(rows, key=lambda item: (item["ts_code"], item["ex_date"], item["raw_row_sha256"])))


def add_action_evidence(data, rules, action=None, **verified_values):
    action = action if action is not None else security(data)["dividend"][0]
    proof = {key: action[key] for key in ("ts_code", "ex_date", "cash_div_tax", "stk_div", "stk_bo_rate", "stk_co_rate")}
    proof.update(raw_row_sha256=canonical_sha256(action), source_sha256="b" * 64, **verified_values)
    security(data, action["ts_code"]).setdefault("corporate_action_evidence", []).append(proof)
    bind_action_evidence(data, rules)
    return proof


def mark_non_differential_reference_nulls(proof):
    proof.update(reference_cash_div_tax=None, reference_stk_div=None,
                 reference_basis="NOT_APPLICABLE_ANNOUNCEMENT_EXPLICITLY_NON_DIFFERENTIAL",
                 field_evidence={"reference_basis": {
                     "source_sha256": proof["source_sha256"], "pages": [1],
                     "basis": "Synthetic issuer notice explicitly says the distribution is non-differential.",
                     "method": "original_announcement_reading"}})


def bind_missing_suspension_evidence(data, rules):
    rows = [item for sec in data["securities"].values() for item in sec.get("missing_suspension_evidence", [])]
    rules["approved_missing_suspension_evidence_sha256"] = canonical_sha256(
        sorted(rows, key=lambda item: (item["ts_code"], item["trade_date"], item["provider_response_sha256"])))


def missing_suspension_fixture():
    data, rules = payload(), protocol()
    security(data)["daily"] = [item for item in security(data)["daily"] if item["trade_date"] != "20230823"]
    proof = {"ts_code": "600001.SH", "trade_date": "20230823", "suspend_type": "S", "suspend_timing": None,
             "source_sha256": "c" * 64, "provider_response_sha256": "d" * 64, "absence_verified": True}
    security(data)["missing_suspension_evidence"] = [proof]
    bind_missing_suspension_evidence(data, rules)
    return data, rules, proof


def fractional_fixture(count=1, session_count=30):
    # The authorized identity/date are real; ALL prices and outcomes here are invented.
    data = payload(count, start="2024-07-01", session_count=session_count)
    rules = no_trading_costs(protocol(count))
    action = add_action(data, cash="0", stock="0.400595", pay_index=None, list_index=4)
    action["stk_bo_rate"], action["stk_co_rate"] = "0.400595", "0"
    price_from(data, 4, "7.14")
    old, symbol = "600001.SH", "600763.SH"
    sec = data["securities"].pop(old)
    data["securities"][symbol] = sec
    for api in ("daily", "stk_limit", "suspend_d", "dividend"):
        for raw in sec[api]:
            raw["ts_code"] = symbol
    data["periods"][0]["candidates"][0]["symbol"] = symbol
    rules["fractional_share_policy"] = {"mode": "explicit_floor_ceil_scenario_interval",
                                         "allowed_actions": [{"ts_code": symbol, "ex_date": "20240705"}]}
    proof = add_action_evidence(data, rules, action, bonus_share_taxable_value_per_share="1")
    return data, rules, proof


def cash_precision_policy():
    return {"schema_version": "CashDividendPrecisionPolicy.v1", "field": "cash_div_tax",
            "max_absolute_per_share": "0.000001", "max_relative_difference": "0.000001",
            "relative_denominator": "max_absolute_raw_and_issuer", "max_cumulative_settlement_difference_cny": "0.01",
            "canonical_value": "issuer_disclosed", "authorization_sha256": "a" * 64,
            "reject_zero_nonzero_change": True, "outcome_only": True}


def non_implemented_dividend_policy():
    return {"schema_version": "NonImplementedDividendPolicy.v1",
            "allowed_stages": ["预披露", "股东提议", "停止实施", "未通过"],
            "required_null_fields": ["imp_ann_date", "record_date", "ex_date", "pay_date", "div_listdate"],
            "action": "audit_only_do_not_accrue", "authorization_sha256": "a" * 64}


def add_non_implemented_dividends(data):
    policy = non_implemented_dividend_policy()
    rows = [{"ts_code": "600001.SH", "div_proc": stage, "cash_div_tax": "999", "stk_div": "99",
             **dict.fromkeys(policy["required_null_fields"])} for stage in policy["allowed_stages"]]
    security(data)["dividend"].extend(rows)
    return rows


def cash_precision_fixture(raw_cash="1.700894", issuer_cash="1.7008943", shares=100):
    data, rules = payload(), no_trading_costs(protocol())
    rules.update(cash_precision_policy=cash_precision_policy(), shares_per_event=shares)
    action = add_action(data, cash=raw_cash)
    price_from(data, 4, str((Decimal("10") - Decimal(raw_cash)).quantize(Decimal("0.01"))))
    proof = add_action_evidence(data, rules, action, cash_div_tax=issuer_cash)
    return data, rules, proof


def resumption_fixture():
    data, rules = payload(), protocol()
    raw = {"ts_code": "600001.SH", "trade_date": "20230823", "suspend_type": None, "suspend_timing": None}
    evidence = {**raw, "suspend_type": "R", "raw_row_sha256": canonical_sha256(raw), "source_sha256": "e" * 64}
    security(data)["suspend_d"] = [raw]
    security(data)["suspension_evidence"] = [evidence]
    approve_suspension_evidence(data, rules)
    return data, rules, raw, evidence


def pre_entry_gift_fixture():
    data = payload(start="2022-06-03", session_count=140)
    rules = protocol(horizons=[30, 60, 90, 120])
    raw = {"ts_code": "600001.SH", "div_proc": "实施", "ann_date": "20170322",
           "record_date": "20170505", "ex_date": None, "pay_date": None, "div_listdate": "20170719",
           "cash_div_tax": "0", "stk_div": "0.388", "stk_bo_rate": "0.388", "stk_co_rate": None}
    security(data)["dividend"].append(raw)
    proof = {"ts_code": raw["ts_code"], "raw_row_sha256": canonical_sha256(raw),
             "record_date": raw["record_date"], "completed_date": "20170719", "source_publication_date": "20170712",
             "source_document_sha256": "d" * 64, "source_url": "https://example.test/synthetic-issuer-gift.pdf",
             "action_type": "shareholder_performance_compensation_gift", "total_share_capital_unchanged": True}
    rules["pre_entry_share_gift_policy"] = {
        "schema_version": "PreEntryCompletedShareholderGiftPolicy.v1", "approved_by": "user", "outcome_only": True,
        "authorization_sha256": "e" * 64, "approved_events": [proof]}
    return data, rules, raw, proof


class CandidateEventStudyTests(unittest.TestCase):
    def first_event(self, data=None, rules=None):
        return E.run_study(data or payload(), rules or protocol())["events"][0]

    def test_flat_raw_price_has_zero_gross_and_negative_net_after_all_costs(self):
        event = self.first_event()
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["gross_return"]), 0)
        self.assertEqual(Decimal(event["costs_total"]), Decimal("11.52"))
        self.assertEqual(Decimal(event["initial_capital_including_entry_costs"]), Decimal("1005.51"))
        self.assertLess(Decimal(event["net_return"]), 0)
        self.assertEqual(event["planned_entry_date"], "20230823")
        self.assertEqual(event["planned_exit_date"], "20230830")

    def test_unapproved_pre_entry_gift_missing_ex_date_keeps_original_block(self):
        data, rules, _, _ = pre_entry_gift_fixture()
        rules.pop("pre_entry_share_gift_policy")
        study = E.run_study(data, rules)
        self.assertEqual(study["status_counts"], {"BLOCKED": 4})
        self.assertEqual(study["blocked_event_reason_counts"], {"INVALID_DATE": 4})
        self.assertNotIn("pre_entry_share_gift_audit", study)
        self.assertTrue(all(row["period_equal_weight_means"] is None for row in study["horizon_summaries"]))

    def test_approved_pre_entry_gifts_preserve_in_period_cash_and_all_input_bytes(self):
        data, rules, raw, proof = pre_entry_gift_fixture()
        second = {**raw, "ann_date": "20180316", "record_date": "20180327", "div_listdate": "20180518",
                  "stk_div": "0.0335", "stk_bo_rate": "0.0335"}
        security(data)["dividend"].append(second)
        rules["pre_entry_share_gift_policy"]["approved_events"].append({
            **proof, "record_date": second["record_date"], "completed_date": second["div_listdate"],
            "source_publication_date": "20180511", "raw_row_sha256": canonical_sha256(second)})
        normal = add_action(data, cash="0.15")
        self.assertEqual(normal["ex_date"], "20220609")
        price_from(data, 4, "9.85")
        control = copy.deepcopy(data)
        security(control)["dividend"] = [copy.deepcopy(normal)]
        control_rules = copy.deepcopy(rules)
        control_rules.pop("pre_entry_share_gift_policy")
        expected = E.run_study(control, control_rules)
        before = canonical_sha256(data), canonical_sha256(rules)
        study = E.run_study(data, rules)
        self.assertEqual(study["status"], "COMPLETED")
        self.assertEqual({key: value for key, value in study.items() if key != "pre_entry_share_gift_audit"}, expected)
        self.assertEqual(study["event_count"], 4)
        self.assertTrue(all(Decimal(event["cash_dividend_gross"]) == 15 for event in study["events"]))
        self.assertTrue(all(len(event["corporate_actions"]) == 1 and event["exit_shares"] == "100" for event in study["events"]))
        audit = study["pre_entry_share_gift_audit"]
        self.assertEqual(audit["eligible_period_candidate_raw_row_count"], 2)
        self.assertEqual([row["raw_row_sha256"] for row in audit["rows"]], [canonical_sha256(raw), canonical_sha256(second)])
        self.assertTrue(all(row["disposition"] == "eligible_outside_holding_period" for row in audit["rows"]))
        self.assertEqual((canonical_sha256(data), canonical_sha256(rules)), before)
        self.assertIsNone(raw["ex_date"])
        self.assertIsNone(raw["stk_co_rate"])

    def test_pre_entry_gift_conflicts_or_in_period_facts_never_skip_original_checks(self):
        for case in ("in_period_record", "entry_day_record", "late_completion", "late_publication", "entry_day_publication",
                     "wrong_hash", "wrong_symbol", "conflicting_record", "nonzero_cash", "missing_cash", "negative_cash",
                     "zero_stock", "negative_stock", "wrong_stage", "late_listing", "entry_day_listing", "listing_before_completion",
                     "invalid_listing", "conflicting_ex_date"):
            with self.subTest(case=case):
                data, rules, raw, proof = pre_entry_gift_fixture()
                entry = data["calendar_sessions"][1]
                if case in {"in_period_record", "entry_day_record"}:
                    raw["record_date"] = proof["record_date"] = "20220608" if case == "in_period_record" else entry
                    proof["completed_date"] = raw["div_listdate"] = "20220609"
                elif case == "late_completion":
                    proof["completed_date"] = raw["div_listdate"] = "20220609"
                elif case in {"late_publication", "entry_day_publication"}:
                    proof["source_publication_date"] = "20220609" if case == "late_publication" else entry
                elif case == "wrong_symbol":
                    proof["ts_code"] = "600002.SH"
                elif case == "conflicting_record":
                    proof["record_date"] = "20170504"
                elif case in {"nonzero_cash", "missing_cash", "negative_cash"}:
                    raw["cash_div_tax"] = {"nonzero_cash": "0.01", "missing_cash": None, "negative_cash": "-1"}[case]
                elif case in {"zero_stock", "negative_stock"}:
                    raw["stk_div"] = "0" if case == "zero_stock" else "-1"
                elif case == "wrong_stage":
                    raw["div_proc"] = "UNKNOWN_GIFT"
                elif case in {"late_listing", "entry_day_listing", "listing_before_completion", "invalid_listing"}:
                    raw["div_listdate"] = {"late_listing": "20220609", "entry_day_listing": entry,
                                           "listing_before_completion": "20170718", "invalid_listing": "broken"}[case]
                elif case == "conflicting_ex_date":
                    raw["ex_date"] = "20220609"
                proof["raw_row_sha256"] = "f" * 64 if case == "wrong_hash" else canonical_sha256(raw)
                study = E.run_study(data, rules)
                self.assertEqual(study["status"], "BLOCKED")
                self.assertEqual(study["event_count"], 4)
                self.assertEqual(study["pre_entry_share_gift_audit"]["rows"], [])
                self.assertTrue(all(row["period_equal_weight_means"] is None for row in study["horizon_summaries"]))

    def test_invalid_pre_entry_gift_policy_fails_before_any_event(self):
        for case in ("null", "schema", "approval", "outcome_scope", "authorization", "empty_events", "duplicate", "extra_field",
                     "source_hash", "source_url", "event_hash", "action_type", "capital_changed", "missing_field",
                     "invalid_date", "completion_before_record"):
            with self.subTest(case=case):
                data, rules, _, proof = pre_entry_gift_fixture()
                policy = rules["pre_entry_share_gift_policy"]
                if case == "null":
                    rules["pre_entry_share_gift_policy"] = None
                elif case in {"schema", "approval", "outcome_scope", "authorization"}:
                    key = {"schema": "schema_version", "approval": "approved_by", "outcome_scope": "outcome_only", "authorization": "authorization_sha256"}[case]
                    policy[key] = False if case == "outcome_scope" else "invalid"
                elif case == "empty_events":
                    policy["approved_events"] = []
                elif case == "duplicate":
                    policy["approved_events"].append(copy.deepcopy(proof))
                elif case == "extra_field":
                    policy["skip_all_old_rows"] = True
                elif case in {"source_hash", "source_url", "event_hash", "action_type"}:
                    proof[{"source_hash": "source_document_sha256", "source_url": "source_url", "event_hash": "raw_row_sha256", "action_type": "action_type"}[case]] = "bad"
                elif case == "capital_changed":
                    proof["total_share_capital_unchanged"] = False
                elif case == "missing_field":
                    proof.pop("record_date")
                elif case == "invalid_date":
                    proof["source_publication_date"] = "20170230"
                else:
                    proof["completed_date"] = "20170504"
                with mock.patch.object(E, "_event", side_effect=AssertionError("invalid policy must not evaluate events")):
                    with self.assertRaises(E.StudyContractError):
                        E.run_study(data, rules)

    def test_pre_entry_gift_audit_is_eligibility_not_a_false_claim_of_execution(self):
        data, rules, _, _ = pre_entry_gift_fixture()
        row(data, "daily", 1)["vol"] = "0"
        with mock.patch.object(E, "_actions", side_effect=AssertionError("unfilled entry must not evaluate actions")):
            study = E.run_study(data, rules)
        self.assertEqual(study["status_counts"], {"ENTRY_NOT_EXECUTED_CASH": 4})
        audit = study["pre_entry_share_gift_audit"]
        self.assertEqual(audit["eligible_period_candidate_raw_row_count"], 1)
        self.assertIn("not proof", audit["counting_basis"])
        self.assertTrue(all(event["actual_entry_date"] is None for event in study["events"]))

    def test_saved_pre_entry_gift_audit_is_rebuilt_and_tamper_rejected_without_repricing(self):
        data, rules, _, _ = pre_entry_gift_fixture()
        result = E.run_study(data, rules)
        result.update(lineage={"synthetic": "gift-test"}, paper_only=True)
        result["result_sha256"] = canonical_sha256(result)
        context = {"input": data, "protocol": rules, "result_lineage": result["lineage"]}
        with mock.patch.object(E, "run_study", side_effect=AssertionError("saved audit must not reprice")):
            E._validate_saved_result(result, context)
            for case in ("missing", "empty", "source", "count", "entry_date", "disposition"):
                with self.subTest(case=case):
                    bad = copy.deepcopy(result)
                    audit = bad["pre_entry_share_gift_audit"]
                    if case == "missing":
                        bad.pop("pre_entry_share_gift_audit")
                    elif case == "empty":
                        audit["rows"] = []
                    elif case == "count":
                        audit["eligible_period_candidate_raw_row_count"] = 0
                    else:
                        audit["rows"][0][{"source": "source_document_sha256", "entry_date": "planned_entry_date", "disposition": "disposition"}[case]] = "changed"
                    bad.pop("result_sha256")
                    bad["result_sha256"] = canonical_sha256(bad)
                    with self.assertRaisesRegex(E.StudyContractError, "saved pre-entry share gift audit mismatch"):
                        E._validate_saved_result(bad, context)
        clean = payload()
        clean_result = E.run_study(clean, protocol())
        clean_result.update(lineage={}, paper_only=True, pre_entry_share_gift_audit=result["pre_entry_share_gift_audit"])
        clean_result["result_sha256"] = canonical_sha256(clean_result)
        with self.assertRaisesRegex(E.StudyContractError, "unapproved pre-entry share gift"):
            E._validate_saved_result(clean_result, {"input": clean, "protocol": protocol(), "result_lineage": {}})

    def test_cash_ex_dividend_and_late_receivable_are_not_double_counted(self):
        data = payload()
        action = add_action(data)
        security(data)["dividend"].append(copy.deepcopy(action))
        price_from(data, 4, "9")
        event = self.first_event(data, no_trading_costs(protocol()))
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["gross_return"]), 0)
        self.assertEqual(Decimal(event["net_return"]), Decimal("-0.02"))
        self.assertEqual(Decimal(event["cash_dividend_gross"]), 100)
        self.assertEqual(Decimal(event["cash_received_gross"]), 0)
        self.assertEqual(Decimal(event["cash_receivable_gross"]), 100)
        self.assertEqual(len(event["corporate_actions"]), 1)

    def test_ex_date_purchase_has_no_old_dividend_entitlement(self):
        data = payload()
        add_action(data)
        price_from(data, 4, "9")
        data["periods"][0]["as_of"] = "20230825"
        data["periods"][0]["freeze_at"] = "2023-08-25T15:30:00+08:00"
        event = self.first_event(data, no_trading_costs(protocol()))
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(event["actual_entry_date"], "20230828")
        self.assertEqual(Decimal(event["cash_dividend_gross"]), 0)
        self.assertEqual(Decimal(event["gross_return"]), 0)

    def test_sale_on_record_date_has_no_entitlement(self):
        data = payload()
        add_action(data, record_index=6, ex_index=7, pay_index=8)
        price_from(data, 7, "9")
        event = self.first_event(data, no_trading_costs(protocol()))
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["cash_dividend_gross"]), 0)

    def test_verified_split_is_economically_neutral_and_combined_cash_counts_once(self):
        data = payload()
        add_action(data, cash="1", stock="1", list_index=4)
        price_from(data, 4, "4.5")
        rules = no_trading_costs(protocol())
        add_action_evidence(data, rules, share_premium_capital_reserve_non_taxable=True)
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["exit_shares"]), 200)
        self.assertEqual(Decimal(event["gross_return"]), 0)
        self.assertEqual(Decimal(event["net_return"]), Decimal("-0.02"))

    def test_unverified_capital_reserve_bonus_shares_and_fractional_shares_block(self):
        for case, expected in (("no_tax_evidence", "CAPITAL_RESERVE_TAX_BASIS_UNKNOWN"),
                               ("bonus", "BONUS_SHARE_TAX_BASIS_UNKNOWN"),
                               ("fraction", "FRACTIONAL_SHARES_UNSUPPORTED")):
            with self.subTest(case=case):
                data = payload()
                rules = protocol()
                action = add_action(data, cash="0", stock="1", list_index=4)
                price_from(data, 4, "5")
                if case == "bonus":
                    action["stk_bo_rate"], action["stk_co_rate"] = "1", "0"
                if case == "fraction":
                    action["stk_div"] = action["stk_co_rate"] = "0.3333"
                    add_action_evidence(data, rules, share_premium_capital_reserve_non_taxable=True)
                event = self.first_event(data, rules)
                self.assertEqual(event["status"], "BLOCKED")
                self.assertEqual(event["blocker"]["code"], expected)

    def test_missing_dividend_fields_or_component_conflict_are_not_zero_filled(self):
        for key, value, code in (("cash_div_tax", None, "INVALID_NUMERIC_FIELD"),
                                 ("stk_div", "1", "STOCK_DIVIDEND_COMPONENT_MISMATCH"),
                                 ("pay_date", None, "INVALID_DATE")):
            with self.subTest(key=key):
                data = payload()
                action = add_action(data)
                action[key] = value
                event = self.first_event(data)
                self.assertEqual(event["status"], "BLOCKED")
                self.assertEqual(event["blocker"]["code"], code)

    def test_unknown_cash_action_does_not_use_after_tax_cash_field(self):
        data = payload()
        action = add_action(data)
        action.pop("cash_div_tax")
        action["cash_div"] = "1"
        self.assertEqual(self.first_event(data)["blocker"]["code"], "INVALID_NUMERIC_FIELD")

    def test_zero_stock_total_accepts_not_applicable_null_components_without_mutation(self):
        data = payload()
        action = add_action(data)
        action["stk_bo_rate"] = action["stk_co_rate"] = None
        price_from(data, 4, "9")
        original_hash = canonical_sha256(data)
        event = self.first_event(data, no_trading_costs(protocol()))
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["gross_return"]), 0)
        self.assertEqual(event["corporate_actions"][0]["not_applicable_components"], ["stk_bo_rate", "stk_co_rate"])
        self.assertEqual(canonical_sha256(data), original_hash)
        self.assertIsNone(action["stk_bo_rate"])
        self.assertIsNone(action["stk_co_rate"])

    def test_zero_stock_total_rejects_nonzero_or_invalid_components(self):
        for key in ("stk_bo_rate", "stk_co_rate"):
            for value in ("0.1", "-0.1", "bad", True):
                with self.subTest(key=key, value=value):
                    data = payload()
                    add_action(data)[key] = value
                    self.assertEqual(self.first_event(data)["status"], "BLOCKED")

    def test_positive_stock_total_still_requires_explicit_components(self):
        for key in ("stk_bo_rate", "stk_co_rate"):
            with self.subTest(key=key):
                data = payload()
                add_action(data, cash="0", stock="1", list_index=4, pay_index=None)[key] = None
                self.assertEqual(self.first_event(data)["blocker"]["code"], "INVALID_NUMERIC_FIELD")

    def test_approved_action_facts_explain_only_exact_null_components_without_mutating_raw(self):
        data, rules = payload(), no_trading_costs(protocol())
        raw = add_action(data, cash="1", stock="1", list_index=4)
        raw["stk_bo_rate"] = raw["stk_co_rate"] = None
        price_from(data, 4, "4.5")
        add_action_evidence(data, rules, stk_bo_rate="1", stk_co_rate="0", bonus_share_taxable_value_per_share="1")
        original = canonical_sha256(data)
        study = E.run_study(data, rules)
        event = study["events"][0]
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["exit_shares"]), 200)
        self.assertEqual(Decimal(event["cash_dividend_tax"]), 20)
        self.assertEqual(Decimal(event["bonus_share_tax"]), 20)
        self.assertEqual(Decimal(event["dividend_tax"]), 40)
        self.assertEqual(event["corporate_actions"][0]["bonus_share_taxable_value_per_share"], "1")
        self.assertEqual(study["corporate_action_evidence_audit"]["applied_row_count"], 1)
        self.assertEqual(study["corporate_action_evidence_audit"]["applied_sha256"], rules["approved_corporate_action_evidence_sha256"])
        self.assertEqual(canonical_sha256(data), original)
        self.assertIsNone(raw["stk_bo_rate"])
        self.assertIsNone(raw["stk_co_rate"])

    def test_action_evidence_rejects_hash_drift_wrong_stock_wrong_date_and_nonnull_conflicts(self):
        cases = {
            "unapproved": "CORPORATE_ACTION_EVIDENCE_NOT_APPROVED",
            "evidence_drift": "CORPORATE_ACTION_EVIDENCE_HASH_MISMATCH",
            "raw_drift": "UNMATCHED_CORPORATE_ACTION_EVIDENCE",
            "raw_hash": "UNMATCHED_CORPORATE_ACTION_EVIDENCE",
            "cash_conflict": "CORPORATE_ACTION_EVIDENCE_RAW_MISMATCH",
            "precision_conflict": "CORPORATE_ACTION_EVIDENCE_RAW_MISMATCH",
            "component_conflict": "CORPORATE_ACTION_EVIDENCE_RAW_MISMATCH",
            "wrong_stock": "EXTRANEOUS_CORPORATE_ACTION_EVIDENCE",
            "wrong_date": "CORPORATE_ACTION_EVIDENCE_RAW_MISMATCH",
            "source": "INVALID_CORPORATE_ACTION_EVIDENCE",
            "duplicate": "DUPLICATE_CORPORATE_ACTION_EVIDENCE",
        }
        for case, reason in cases.items():
            with self.subTest(case=case):
                data, rules = payload(), protocol()
                raw = add_action(data, stock="1", list_index=4)
                proof = add_action_evidence(data, rules, share_premium_capital_reserve_non_taxable=True)
                if case == "unapproved":
                    rules.pop("approved_corporate_action_evidence_sha256")
                elif case == "evidence_drift":
                    proof["source_sha256"] = "e" * 64
                elif case == "raw_drift":
                    raw["cash_div_tax"] = "2"
                else:
                    if case == "raw_hash":
                        proof["raw_row_sha256"] = "e" * 64
                    elif case == "cash_conflict":
                        proof["cash_div_tax"] = "2"
                    elif case == "precision_conflict":
                        raw["cash_div_tax"], proof["cash_div_tax"] = "1.700894", "1.7008943"
                        proof["raw_row_sha256"] = canonical_sha256(raw)
                    elif case == "component_conflict":
                        proof["stk_bo_rate"], proof["stk_co_rate"] = "1", "0"
                    elif case == "wrong_stock":
                        proof["ts_code"] = "600002.SH"
                    elif case == "wrong_date":
                        proof["ex_date"] = "20230829"
                    elif case == "source":
                        proof["source_sha256"] = "invalid"
                    elif case == "duplicate":
                        security(data)["corporate_action_evidence"].append(copy.deepcopy(proof))
                    bind_action_evidence(data, rules)
                original = canonical_sha256(data)
                with self.assertRaisesRegex(E.StudyContractError, reason):
                    E.run_study(data, rules)
                self.assertEqual(canonical_sha256(data), original)

    def test_ex_rights_reference_facts_do_not_determine_holder_cash_or_shares(self):
        data, rules = payload(), no_trading_costs(protocol())
        add_action(data, cash="1", stock="1", list_index=4)
        # Differential-distribution reference: (10 - 0.5) / (1 + 0.9) == 5.
        price_from(data, 4, "5")
        add_action_evidence(data, rules, reference_cash_div_tax="0.5", reference_stk_div="0.9",
                            share_premium_capital_reserve_non_taxable=True)
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["cash_dividend_gross"]), 100)  # Not 50.
        self.assertEqual(Decimal(event["exit_shares"]), 200)  # Not 190.
        self.assertEqual(Decimal(event["cash_dividend_tax"]), 20)
        self.assertEqual(Decimal(event["gross_return"]), Decimal("0.1"))
        audit = event["corporate_actions"][0]
        self.assertEqual(audit["reference_cash_div_tax"], "0.5")
        self.assertEqual(audit["cash_div_tax_per_original_share"], "1")
        # Removing only reference evidence restores the raw-price continuity block.
        proof = security(data)["corporate_action_evidence"][0]
        proof.pop("reference_cash_div_tax")
        proof.pop("reference_stk_div")
        bind_action_evidence(data, rules)
        self.assertEqual(self.first_event(data, rules)["blocker"]["code"], "UNEXPLAINED_REFERENCE_PRICE_CHANGE")

    def test_authorized_non_implemented_rows_are_audited_once_and_never_accrued(self):
        data, rules = payload(2), protocol(2, [5, 10])
        rules["non_implemented_dividend_policy"] = non_implemented_dividend_policy()
        expected = E.run_study(data, rules)
        rows = add_non_implemented_dividends(data)
        security(data)["dividend"].append(copy.deepcopy(rows[0]))
        before = canonical_sha256(data), canonical_sha256(rules)
        study = E.run_study(data, rules)
        self.assertEqual(study["status"], "COMPLETED")
        self.assertEqual(study["event_count"], 4)
        self.assertEqual(study["events"], expected["events"])
        self.assertEqual(study["horizon_summaries"], expected["horizon_summaries"])
        audit = study["non_implemented_dividend_audit"]
        self.assertEqual(audit["policy_sha256"], canonical_sha256(rules["non_implemented_dividend_policy"]))
        self.assertEqual(audit["source_row_count"], 5)
        self.assertEqual(audit["distinct_row_count"], 4)
        self.assertEqual(audit["disposition_counts"], {"AUDIT_ONLY_NO_ACCRUAL": 4})
        self.assertEqual({row["raw_row_sha256"] for row in audit["rows"]}, {canonical_sha256(raw) for raw in rows})
        self.assertTrue(all(row["missing_fields"] == [] and row["non_null_fields"] == [] for row in audit["rows"]))
        self.assertTrue(all(row["implementation_fields"] == dict.fromkeys(rules["non_implemented_dividend_policy"]["required_null_fields"])
                            for row in audit["rows"]))
        self.assertEqual((canonical_sha256(data), canonical_sha256(rules)), before)

    def test_each_new_non_implemented_stage_requires_all_five_explicit_null_fields(self):
        policy = non_implemented_dividend_policy()
        for stage in policy["allowed_stages"]:
            for field in policy["required_null_fields"]:
                for mutation in ("conflict", "blank", "missing"):
                    with self.subTest(stage=stage, field=field, mutation=mutation):
                        data, rules = payload(), protocol()
                        rules["non_implemented_dividend_policy"] = copy.deepcopy(policy)
                        raw = next(row for row in add_non_implemented_dividends(data) if row["div_proc"] == stage)
                        if mutation != "missing":
                            raw[field] = "20230828" if mutation == "conflict" else ""
                        else:
                            raw.pop(field)
                        before = canonical_sha256(data)
                        study = E.run_study(data, rules)
                        self.assertEqual(study["status"], "BLOCKED")
                        self.assertEqual(study["events"][0]["blocker"]["code"], "NON_IMPLEMENTED_DIVIDEND_CONFLICT")
                        self.assertIsNone(study["horizon_summaries"][0]["period_equal_weight_means"])
                        record = next(row for row in study["non_implemented_dividend_audit"]["rows"] if row["div_proc"] == stage)
                        self.assertEqual(record["disposition"], "BLOCKED")
                        self.assertEqual(record["missing_fields"] if mutation == "missing" else record["non_null_fields"], [field])
                        self.assertEqual(canonical_sha256(data), before)

    def test_non_implemented_policy_does_not_skip_actual_implementation_or_unknown_stages(self):
        data, rules = payload(), no_trading_costs(protocol())
        rules["non_implemented_dividend_policy"] = non_implemented_dividend_policy()
        add_non_implemented_dividends(data)
        add_action(data)
        price_from(data, 4, "9")
        study = E.run_study(data, rules)
        self.assertEqual(study["status"], "COMPLETED")
        self.assertEqual(Decimal(study["events"][0]["cash_dividend_gross"]), 100)
        self.assertEqual(len(study["events"][0]["corporate_actions"]), 1)
        self.assertEqual(study["non_implemented_dividend_audit"]["distinct_row_count"], 4)
        for stage in ("实施", "UNKNOWN_NEW_STAGE"):
            unknown = payload()
            raw = add_non_implemented_dividends(unknown)[0]
            raw["div_proc"] = stage
            blocked = E.run_study(unknown, rules)
            self.assertEqual(blocked["status"], "BLOCKED")
            self.assertNotIn(canonical_sha256(raw), {row["raw_row_sha256"] for row in blocked["non_implemented_dividend_audit"]["rows"]})

    def test_non_implemented_policy_requires_explicit_authorization_and_cannot_expand_stage_scope(self):
        for case in ("absent", "subset", "extra_stage", "duplicate_stage", "empty_stage", "missing_field",
                     "extra_field", "duplicate_field", "action", "schema", "authorization", "null_policy"):
            with self.subTest(case=case):
                data, rules = payload(), protocol()
                rows = add_non_implemented_dividends(data)
                policy = non_implemented_dividend_policy()
                if case == "absent":
                    blocked = E.run_study(data, rules)
                    self.assertEqual(blocked["events"][0]["blocker"]["code"], "UNKNOWN_DIVIDEND_IMPLEMENTATION")
                    self.assertNotIn("non_implemented_dividend_audit", blocked)
                    continue
                if case == "subset":
                    policy["allowed_stages"] = [rows[0]["div_proc"]]
                elif case == "extra_stage":
                    policy["allowed_stages"].append("实施")
                elif case == "duplicate_stage":
                    policy["allowed_stages"].append(policy["allowed_stages"][0])
                elif case == "empty_stage":
                    policy["allowed_stages"] = []
                elif case == "missing_field":
                    policy["required_null_fields"].pop()
                elif case == "extra_field":
                    policy["required_null_fields"].append("ann_date")
                elif case == "duplicate_field":
                    policy["required_null_fields"].append("record_date")
                elif case == "action":
                    policy["action"] = "fill_missing_with_zero"
                elif case == "schema":
                    policy["schema_version"] = "other"
                elif case == "authorization":
                    policy["authorization_sha256"] = "bad"
                rules["non_implemented_dividend_policy"] = None if case == "null_policy" else policy
                if case == "subset":
                    blocked = E.run_study(data, rules)
                    self.assertEqual(blocked["events"][0]["blocker"]["code"], "UNKNOWN_DIVIDEND_IMPLEMENTATION")
                    self.assertEqual(blocked["non_implemented_dividend_audit"]["distinct_row_count"], 1)
                else:
                    with self.assertRaisesRegex(E.StudyContractError, "INVALID_NON_IMPLEMENTED_DIVIDEND_POLICY"):
                        E.run_study(data, rules)

    def test_proven_non_differential_null_references_equal_omitted_path_without_input_changes(self):
        for kind in ("cash_and_stock", "cash_precision", "fractional_scenarios"):
            with self.subTest(kind=kind):
                if kind == "cash_and_stock":
                    data, rules = payload(), no_trading_costs(protocol())
                    add_action(data, cash="1", stock="1", list_index=4)
                    price_from(data, 4, "4.50")
                    proof = add_action_evidence(data, rules, share_premium_capital_reserve_non_taxable=True)
                elif kind == "cash_precision":
                    data, rules, proof = cash_precision_fixture()
                else:
                    data, rules, proof = fractional_fixture()
                expected = E.run_study(data, rules)
                mark_non_differential_reference_nulls(proof)
                bind_action_evidence(data, rules)
                original_data, original_rules = canonical_sha256(data), canonical_sha256(rules)
                result = E.run_study(data, rules)
                self.assertEqual(result["status"], expected["status"])
                self.assertEqual(result["period_horizon_summaries"], expected["period_horizon_summaries"])
                self.assertEqual(result["horizon_summaries"], expected["horizon_summaries"])
                actual_event = copy.deepcopy(result["events"][0])
                event_points = actual_event.get("scenario_results", {"point": actual_event}).values()
                for point in event_points:
                    audit = point["corporate_actions"][0].pop("reference_applicability")
                    self.assertEqual(audit["status"], proof["reference_basis"])
                    self.assertEqual(audit["calculation_source"], "raw_actual_cash_and_stock_distribution")
                    self.assertIsNone(audit["issuer_reference_cash_div_tax"])
                    self.assertIsNone(audit["issuer_reference_stk_div"])
                    self.assertEqual(audit["evidence"], proof["field_evidence"]["reference_basis"])
                self.assertEqual(actual_event, expected["events"][0])
                self.assertEqual(canonical_sha256(data), original_data)
                self.assertEqual(canonical_sha256(rules), original_rules)
                self.assertIsNone(proof["reference_cash_div_tax"])
                self.assertIsNone(proof["reference_stk_div"])

    def test_null_references_require_complete_approved_original_announcement_proof(self):
        for case in ("marker", "field_evidence", "source", "pages_empty", "pages_zero", "pages_bool",
                     "pages_string", "basis", "method", "unapproved", "hash_drift"):
            with self.subTest(case=case):
                data, rules, proof = cash_precision_fixture()
                mark_non_differential_reference_nulls(proof)
                bind_action_evidence(data, rules)
                evidence = proof["field_evidence"]["reference_basis"]
                if case == "marker":
                    proof.pop("reference_basis")
                elif case == "field_evidence":
                    proof.pop("field_evidence")
                elif case == "source":
                    evidence["source_sha256"] = "c" * 64
                elif case.startswith("pages_"):
                    evidence["pages"] = {"pages_empty": [], "pages_zero": [0], "pages_bool": [True],
                                         "pages_string": ["1"]}[case]
                elif case == "basis":
                    evidence["basis"] = "  "
                elif case == "method":
                    evidence["method"] = "inferred"
                elif case == "unapproved":
                    rules.pop("approved_corporate_action_evidence_sha256")
                else:
                    evidence["basis"] = "Changed without rebinding the whole approved fact list."
                if case not in {"unapproved", "hash_drift"}:
                    bind_action_evidence(data, rules)
                original = canonical_sha256(data)
                with self.assertRaises(E.StudyContractError):
                    E.run_study(data, rules)
                self.assertEqual(canonical_sha256(data), original)

    def test_differential_or_partial_null_references_remain_blocked(self):
        for case in ("differential", "numeric_cash", "numeric_stock", "missing_cash", "missing_stock"):
            with self.subTest(case=case):
                data, rules, proof = cash_precision_fixture()
                mark_non_differential_reference_nulls(proof)
                if case == "differential":
                    proof["reference_basis"] = "DIFFERENTIAL_DISTRIBUTION"
                elif case == "numeric_cash":
                    proof["reference_cash_div_tax"] = "0.5"
                elif case == "numeric_stock":
                    proof["reference_stk_div"] = "0"
                else:
                    proof.pop("reference_cash_div_tax" if case == "missing_cash" else "reference_stk_div")
                bind_action_evidence(data, rules)
                original = canonical_sha256(data)
                with self.assertRaisesRegex(E.StudyContractError, "REFERENCE_NULL_NOT_APPLICABLE_UNPROVEN"):
                    E.run_study(data, rules)
                self.assertEqual(canonical_sha256(data), original)

    def test_bonus_share_tax_requires_positive_evidenced_basis_and_is_separate_from_cash_tax(self):
        data, rules = payload(), no_trading_costs(protocol())
        raw = add_action(data, cash="1", stock="0.4", list_index=4)
        raw["stk_bo_rate"], raw["stk_co_rate"] = "0.4", "0"
        price_from(data, 4, "6.43")
        proof = add_action_evidence(data, rules, bonus_share_taxable_value_per_share="1")
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["cash_dividend_tax"]), 20)
        self.assertEqual(Decimal(event["bonus_share_tax"]), 8)
        self.assertEqual(Decimal(event["dividend_tax"]), 28)
        proof.pop("bonus_share_taxable_value_per_share")
        bind_action_evidence(data, rules)
        self.assertEqual(self.first_event(data, rules)["blocker"]["code"], "BONUS_SHARE_TAX_BASIS_UNKNOWN")
        for invalid in (None, "0", "-1", True):
            proof["bonus_share_taxable_value_per_share"] = invalid
            bind_action_evidence(data, rules)
            with self.assertRaisesRegex(E.StudyContractError, "INVALID_NUMERIC_FIELD"):
                E.run_study(data, rules)

    def test_second_zero_cash_taxable_bonus_requires_proven_holding_period_inheritance(self):
        for first_kind in ("bonus", "reserve"):
            with self.subTest(first_kind=first_kind):
                data, rules = payload(), no_trading_costs(protocol(horizons=[20]))
                first = add_action(data, cash="0", stock="1", list_index=4, pay_index=None)
                if first_kind == "bonus":
                    first["stk_bo_rate"], first["stk_co_rate"] = "1", "0"
                second = add_action(data, cash="0", stock="1", record_index=10, ex_index=11,
                                    pay_index=None, list_index=11)
                second["stk_bo_rate"], second["stk_co_rate"] = "1", "0"
                price_from(data, 4, "5")
                price_from(data, 11, "2.5")
                proof = add_action_evidence(data, rules, first, bonus_share_taxable_value_per_share="1",
                                            share_premium_capital_reserve_non_taxable=True)
                add_action_evidence(data, rules, second, bonus_share_taxable_value_per_share="1")
                event = self.first_event(data, rules)
                self.assertEqual(event["status"], "BLOCKED")
                self.assertEqual(event["blocker"]["code"], "NEW_SHARE_DIVIDEND_HOLDING_BASIS_UNKNOWN")
                proof["holding_period_inherits_original"] = False
                bind_action_evidence(data, rules)
                self.assertEqual(self.first_event(data, rules)["status"], "BLOCKED")
                proof["holding_period_inherits_original"] = True
                bind_action_evidence(data, rules)
                event = self.first_event(data, rules)
                self.assertEqual(event["status"], "COMPLETE")
                self.assertEqual(Decimal(event["exit_shares"]), 400)
                self.assertEqual(Decimal(event["cash_dividend_tax"]), 0)
                self.assertEqual(Decimal(event["bonus_share_tax"]), 60 if first_kind == "bonus" else 40)

    def test_newly_listed_shares_use_their_own_acquisition_lot_for_later_dividend_tax(self):
        data = payload(start="2023-01-02", session_count=90)
        rules = no_trading_costs(protocol(horizons=[60]))
        first = add_action(data, cash="0", stock="1", record_index=40, ex_index=41,
                           pay_index=None, list_index=41)
        first["stk_bo_rate"], first["stk_co_rate"] = "0", "1"
        second = add_action(data, cash="1", record_index=50, ex_index=51, pay_index=52)
        price_from(data, 41, "5")
        price_from(data, 51, "4")
        add_action_evidence(
            data, rules, first,
            share_premium_capital_reserve_non_taxable=True,
            new_share_holding_period_basis=(
                "each_acquired_share_lot_from_acquisition_date_to_day_before_transfer"),
            new_share_acquisition_date=first["div_listdate"],
            holding_period_policy_source_sha256="c" * 64,
        )
        add_action_evidence(data, rules, second)

        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["exit_shares"]), 200)
        self.assertEqual(Decimal(event["cash_dividend_gross"]), 200)
        self.assertEqual(Decimal(event["cash_dividend_tax"]), 30)
        taxable_action = event["corporate_actions"][1]
        self.assertIsNone(taxable_action["dividend_tax_rate"])
        self.assertEqual(
            [Decimal(lot["dividend_tax_rate"]) for lot in taxable_action["dividend_tax_lots"]],
            [Decimal("0.10"), Decimal("0.20")],
        )
        self.assertEqual(
            event["corporate_actions"][0]["new_share_acquisition_date"],
            first["div_listdate"],
        )

    def test_new_share_holding_period_proof_is_exact_and_source_bound(self):
        for case in ("missing", "wrong_date", "bad_hash", "legacy_collision"):
            with self.subTest(case=case):
                data, rules = payload(), no_trading_costs(protocol())
                action = add_action(data, cash="0", stock="1", pay_index=None, list_index=4)
                proof = add_action_evidence(
                    data, rules, action,
                    share_premium_capital_reserve_non_taxable=True,
                    new_share_holding_period_basis=(
                        "each_acquired_share_lot_from_acquisition_date_to_day_before_transfer"),
                    new_share_acquisition_date=action["div_listdate"],
                    holding_period_policy_source_sha256="c" * 64,
                )
                if case == "missing":
                    proof.pop("new_share_acquisition_date")
                elif case == "wrong_date":
                    proof["new_share_acquisition_date"] = data["calendar_sessions"][5]
                elif case == "bad_hash":
                    proof["holding_period_policy_source_sha256"] = "bad"
                else:
                    proof["holding_period_inherits_original"] = True
                bind_action_evidence(data, rules)
                with self.assertRaisesRegex(E.StudyContractError, "INVALID_NEW_SHARE_HOLDING_PERIOD_EVIDENCE"):
                    E.run_study(data, rules)

    def test_cash_precision_is_explicit_cash_only_and_leaves_raw_and_reference_unchanged(self):
        data, rules, _ = cash_precision_fixture()
        original = canonical_sha256(data)
        study = E.run_study(data, rules)
        event = study["events"][0]
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(canonical_sha256(data), original)
        self.assertEqual(security(data)["dividend"][0]["cash_div_tax"], "1.700894")
        self.assertEqual(event["corporate_actions"][0]["cash_div_tax_per_original_share"], "1.7008943")
        self.assertEqual(event["corporate_actions"][0]["reference_cash_div_tax"], "1.700894")
        adjustment = event["precision_adjustments"][0]
        self.assertEqual(Decimal(adjustment["absolute_per_share_difference"]), Decimal("0.0000003"))
        self.assertEqual(Decimal(adjustment["conservative_settlement_impact_cny"]), Decimal("0.00003"))
        self.assertEqual(study["cash_precision_audit"]["summary"]["affected_event_count"], 1)
        strict = copy.deepcopy(rules)
        strict.pop("cash_precision_policy")
        with self.assertRaisesRegex(E.StudyContractError, "CORPORATE_ACTION_EVIDENCE_RAW_MISMATCH"):
            E.run_study(data, strict)

    def test_cash_precision_absolute_relative_boundaries_and_zero_are_not_isclose_defaults(self):
        cases = [("1", "1", None), ("0", "0", None),
                 ("1", "1.0000009", "ACCEPTED"), ("1", "1.000001", "ACCEPTED"),
                 ("1", "1.0000011", "CASH_PRECISION_ABSOLUTE_LIMIT_EXCEEDED"),
                 ("0.09999991", "0.1", "ACCEPTED"), ("0.0999999", "0.1", "ACCEPTED"),
                 ("0.09999989", "0.1", "CASH_PRECISION_RELATIVE_LIMIT_EXCEEDED"),
                 ("0", "0.0000001", "CASH_PRECISION_ZERO_NONZERO_CHANGE"),
                 ("0.0000001", "0", "CASH_PRECISION_ZERO_NONZERO_CHANGE")]
        for raw, issuer, expected in cases:
            with self.subTest(raw=raw, issuer=issuer):
                data, rules, _ = cash_precision_fixture(raw, issuer)
                _, audit = E._approved_action_facts(data, rules, {"600001.SH"})
                preflight = audit["cash_precision_preflight"]
                if expected is None:
                    self.assertEqual(preflight["precision_adjustments"], [])
                    self.assertEqual(preflight["alarms"], [])
                elif expected == "ACCEPTED":
                    self.assertEqual(preflight["precision_adjustments"][0]["status"], "ACCEPTED")
                    self.assertEqual(preflight["alarms"], [])
                else:
                    self.assertEqual(preflight["alarms"][0]["reason"], expected)
                    with self.assertRaisesRegex(E.StudyContractError, "CASH_PRECISION_PREFLIGHT_BLOCKED"):
                        E.run_study(data, rules)

    def test_cash_precision_invalid_missing_or_nonfinite_values_remain_detailed_alarms(self):
        for target in ("raw", "issuer"):
            for invalid in (None, "-1", "NaN", "Infinity", True):
                with self.subTest(target=target, invalid=invalid):
                    data, rules, proof = cash_precision_fixture()
                    raw = security(data)["dividend"][0]
                    if target == "raw":
                        raw["cash_div_tax"] = invalid
                        proof["raw_row_sha256"] = canonical_sha256(raw)
                    else:
                        proof["cash_div_tax"] = invalid
                    bind_action_evidence(data, rules)
                    _, audit = E._approved_action_facts(data, rules, {"600001.SH"})
                    alarm = audit["cash_precision_preflight"]["alarms"][0]
                    self.assertEqual(alarm["reason"], "CASH_PRECISION_INVALID_OR_MISSING_VALUE")
                    self.assertEqual(alarm[f"{target}_cash_div_tax"], invalid)
                    self.assertEqual(alarm["raw_row_sha256"], canonical_sha256(raw))

    def test_cash_precision_cannot_relax_source_bindings_other_fields_or_invalid_policy_limits(self):
        for case in ("raw_hash", "source_hash", "stock", "missing_authorization", "broader_scope",
                     "invalid_relative", "negative_limit", "nonfinite_limit"):
            with self.subTest(case=case):
                data, rules, proof = cash_precision_fixture()
                if case == "raw_hash":
                    proof["raw_row_sha256"] = "f" * 64
                elif case == "source_hash":
                    proof["source_sha256"] = "bad"
                elif case == "stock":
                    proof["stk_div"], proof["stk_co_rate"] = "0.0000001", "0.0000001"
                elif case == "missing_authorization":
                    rules["cash_precision_policy"].pop("authorization_sha256")
                elif case == "broader_scope":
                    rules["cash_precision_policy"]["field"] = "reference_cash_div_tax"
                elif case == "invalid_relative":
                    rules["cash_precision_policy"]["max_relative_difference"] = "1"
                elif case == "negative_limit":
                    rules["cash_precision_policy"]["max_absolute_per_share"] = "-0.01"
                else:
                    rules["cash_precision_policy"]["max_cumulative_settlement_difference_cny"] = "NaN"
                bind_action_evidence(data, rules)
                with self.assertRaises(E.StudyContractError):
                    E.run_study(data, rules)

    def test_cash_precision_thresholds_come_from_frozen_policy_not_duplicate_code_ceilings(self):
        data, rules, _ = cash_precision_fixture("1", "1.0000015", 10000)
        rules["cash_precision_policy"].update(max_absolute_per_share="0.000002", max_relative_difference="0.000002",
                                              max_cumulative_settlement_difference_cny="0.02", authorization_sha256="e" * 64)
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["precision_cumulative_settlement_difference_cny"]), Decimal("0.02"))
        self.assertEqual(event["precision_adjustments"][0]["policy"]["authorization_sha256"], "e" * 64)

    def test_revised_cash_absolute_limit_is_inclusive_and_relative_limit_still_binds(self):
        for raw_cash, issuer_cash, reason in (("100", "100.0001", None),
                                             ("100", "100.0001001", "CASH_PRECISION_ABSOLUTE_LIMIT_EXCEEDED"),
                                             ("1", "1.0001", "CASH_PRECISION_RELATIVE_LIMIT_EXCEEDED")):
            with self.subTest(raw_cash=raw_cash, issuer_cash=issuer_cash):
                data, rules, _ = cash_precision_fixture(raw_cash, issuer_cash)
                rules["cash_precision_policy"]["max_absolute_per_share"] = "0.0001"
                _, audit = E._approved_action_facts(data, rules, {"600001.SH"})
                preflight = audit["cash_precision_preflight"]
                if reason is None:
                    self.assertEqual(preflight["alarms"], [])
                    accepted = preflight["precision_adjustments"][0]
                    impact = E._cash_precision_impact(accepted, Decimal(100), Decimal("0.2"), Decimal(0), Decimal(0))
                    self.assertEqual(impact["settlement_status"], "ACCEPTED")
                    self.assertEqual(Decimal(impact["cumulative_settlement_impact_cny"]), Decimal("0.01"))
                else:
                    self.assertEqual(preflight["alarms"][0]["reason"], reason)

    def test_revised_cash_limit_keeps_cumulative_budget_across_two_distributions(self):
        data, rules = payload(), no_trading_costs(protocol(horizons=[20]))
        rules["cash_precision_policy"] = cash_precision_policy()
        rules["cash_precision_policy"]["max_absolute_per_share"] = "0.0001"
        price_from(data, 0, "300")
        first = add_action(data, cash="100")
        second = add_action(data, cash="100", record_index=10, ex_index=11, pay_index=12)
        for action in (first, second):
            add_action_evidence(data, rules, action, cash_div_tax="100.00006")
        price_from(data, 4, "200")
        price_from(data, 11, "100")
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "BLOCKED")
        self.assertEqual(event["blocker"]["code"], "CASH_PRECISION_CUMULATIVE_LIMIT_EXCEEDED")
        self.assertEqual([row["settlement_status"] for row in event["precision_adjustments"]], ["ACCEPTED", "BLOCKED"])
        self.assertEqual(Decimal(event["precision_cumulative_settlement_difference_cny"]), Decimal("0.02"))

    def test_cash_precision_cumulative_cap_is_inclusive_and_is_not_a_second_pnl_cost(self):
        for shares, expected_status in ((100, "COMPLETE"), (10000, "COMPLETE"), (20000, "BLOCKED")):
            with self.subTest(shares=shares):
                data, rules, _ = cash_precision_fixture("1", "1.000001", shares)
                event = self.first_event(data, rules)
                self.assertEqual(event["status"], expected_status)
                self.assertEqual(Decimal(event["precision_cumulative_settlement_difference_cny"]), Decimal(shares) / 1000000)
                if expected_status == "BLOCKED":
                    self.assertEqual(event["blocker"]["code"], "CASH_PRECISION_CUMULATIVE_LIMIT_EXCEEDED")
                else:
                    self.assertIsNone(event["precision_alarm"])
        data, rules, _ = cash_precision_fixture("1.000049", "1.000050")
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["precision_cumulative_settlement_difference_cny"]), Decimal("0.01"))
        self.assertEqual(Decimal(event["cash_dividend_gross"]), Decimal("100.01"))
        self.assertEqual(Decimal(event["dividend_tax"]), Decimal("20.00"))
        self.assertEqual(Decimal(event["costs_total"]), Decimal("20.00"))
        self.assertEqual(Decimal(event["net_profit"]), Decimal("-19.99"))  # Budget is not charged again.

    def test_cash_precision_shadow_tax_uses_same_bonus_inclusive_tax_function(self):
        data, rules, proof = cash_precision_fixture("1.000249", "1.000250")
        raw = security(data)["dividend"][0]
        raw.update(stk_div="1", stk_bo_rate="1", stk_co_rate="0", div_listdate=raw["ex_date"])
        proof.update(stk_div="1", stk_bo_rate="1", stk_co_rate="0", raw_row_sha256=canonical_sha256(raw),
                     bonus_share_taxable_value_per_share="1")
        bind_action_evidence(data, rules)
        price_from(data, 4, "4.50")
        with mock.patch.object(E, "_dividend_taxes", wraps=E._dividend_taxes) as shared_tax:
            event = self.first_event(data, rules)
        self.assertGreaterEqual(shared_tax.call_count, 3)
        self.assertEqual(event["status"], "BLOCKED")
        record = event["precision_adjustments"][0]
        self.assertEqual(Decimal(record["raw_bonus_tax_cny"]), 20)
        self.assertEqual(record["raw_bonus_tax_cny"], record["issuer_bonus_tax_cny"])
        self.assertEqual(Decimal(record["raw_total_dividend_tax_cny"]), Decimal("40.00"))
        self.assertEqual(Decimal(record["issuer_total_dividend_tax_cny"]), Decimal("40.01"))
        self.assertEqual(Decimal(record["conservative_settlement_impact_cny"]), Decimal("0.02"))

    def test_cash_precision_opposing_deltas_accumulate_instead_of_cancelling(self):
        data, rules, _ = cash_precision_fixture("1", "1.0000006", 10000)
        rules["horizons_sessions"] = [20]
        second = add_action(data, cash="1", record_index=10, ex_index=11, pay_index=12)
        add_action_evidence(data, rules, second, cash_div_tax="0.9999994")
        price_from(data, 11, "8")
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "BLOCKED")
        self.assertEqual(len(event["precision_adjustments"]), 2)
        self.assertEqual(Decimal(event["precision_cumulative_settlement_difference_cny"]), Decimal("0.02"))
        self.assertEqual(event["precision_adjustments"][0]["settlement_status"], "ACCEPTED")
        self.assertEqual(event["precision_adjustments"][1]["settlement_status"], "BLOCKED")

    def test_cash_precision_budget_uses_entitled_post_transfer_shares(self):
        data, rules = payload(), no_trading_costs(protocol(horizons=[20]))
        rules.update(shares_per_event=10000, cash_precision_policy=cash_precision_policy())
        first = add_action(data, cash="0", stock="1", list_index=4, pay_index=None)
        add_action_evidence(data, rules, first, share_premium_capital_reserve_non_taxable=True, holding_period_inherits_original=True)
        second = add_action(data, cash="1", record_index=10, ex_index=11, pay_index=12)
        add_action_evidence(data, rules, second, cash_div_tax="1.000001")
        price_from(data, 4, "5")
        price_from(data, 11, "4")
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "BLOCKED")
        self.assertEqual(Decimal(event["precision_adjustments"][0]["entitled_shares"]), 20000)
        self.assertEqual(Decimal(event["precision_cumulative_settlement_difference_cny"]), Decimal("0.02"))

    def test_cash_precision_each_fractional_scenario_keeps_own_cap_and_full_denominator(self):
        data, rules, first_proof = fractional_fixture()
        rules.update(horizons_sessions=[20], cash_precision_policy=cash_precision_policy())
        first_proof["holding_period_inherits_original"] = True
        sec = security(data, "600763.SH")
        second = {"ts_code": "600763.SH", "div_proc": "实施", "record_date": data["calendar_sessions"][10],
                  "ex_date": data["calendar_sessions"][11], "pay_date": data["calendar_sessions"][12], "div_listdate": None,
                  "cash_div_tax": "1.000177857", "stk_div": "0", "stk_bo_rate": "0", "stk_co_rate": "0"}
        sec["dividend"].append(second)
        add_action_evidence(data, rules, second, cash_div_tax="1.000178857")
        for raw in sec["daily"]:
            if raw["trade_date"] >= second["ex_date"]:
                raw.update(open="6.14", high="6.14", low="6.14", close="6.14", pre_close="6.14")
        for raw in sec["stk_limit"]:
            if raw["trade_date"] >= second["ex_date"]:
                raw.update(up_limit="6.75", down_limit="5.53")
        study = E.run_study(data, rules)
        event = study["events"][0]
        self.assertEqual(study["status"], "BLOCKED")
        self.assertEqual(study["event_count"], 1)
        self.assertEqual(event["scenario_results"]["floor"]["status"], "BLOCKED")
        self.assertEqual(event["scenario_results"]["ceil"]["status"], "COMPLETE")
        self.assertEqual(Decimal(event["scenario_results"]["floor"]["precision_adjustments"][0]["entitled_shares"]), 140)
        self.assertEqual(Decimal(event["scenario_results"]["ceil"]["precision_adjustments"][0]["entitled_shares"]), 141)
        summary = study["cash_precision_audit"]["summary"]
        self.assertEqual(summary["affected_event_count"], 1)
        self.assertEqual(summary["settlement_warning_record_count"], 2)
        self.assertEqual(summary["settlement_alarm_scenario_count"], 1)
        self.assertIsNone(study["horizon_summaries"][0]["scenario_means"])

    def test_missing_suspension_facts_preserve_raw_absence_and_coexist_with_null_type_facts(self):
        data, rules, _ = missing_suspension_fixture()
        original = canonical_sha256(data)
        study = E.run_study(data, rules)
        self.assertEqual(study["events"][0]["status"], "ENTRY_NOT_EXECUTED_CASH")
        self.assertEqual(study["missing_suspension_evidence_audit"]["applied_row_count"], 1)
        self.assertEqual(canonical_sha256(data), original)
        self.assertEqual(security(data)["suspend_d"], [])
        raw = {"ts_code": "600001.SH", "trade_date": "20230824", "suspend_type": None, "suspend_timing": None}
        security(data)["suspend_d"] = [raw]
        security(data)["suspension_evidence"] = [{**raw, "suspend_type": "R", "raw_row_sha256": canonical_sha256(raw),
                                                  "source_sha256": "f" * 64}]
        approve_suspension_evidence(data, rules)
        study = E.run_study(data, rules)
        self.assertEqual(study["status"], "COMPLETED")
        self.assertEqual(study["suspension_evidence_audit"]["applied_row_count"], 1)
        self.assertEqual(study["missing_suspension_evidence_audit"]["applied_row_count"], 1)
        self.assertIsNone(raw["suspend_type"])

    def test_missing_suspension_facts_cannot_replace_existing_rows_or_enable_unapproved_halts(self):
        for case, reason in (("unapproved", "MISSING_SUSPENSION_EVIDENCE_NOT_APPROVED"),
                             ("drift", "MISSING_SUSPENSION_EVIDENCE_HASH_MISMATCH"),
                             ("existing", "MISSING_SUSPENSION_EVIDENCE_NOT_ABSENT"),
                             ("duplicate", "DUPLICATE_MISSING_SUSPENSION_EVIDENCE"),
                             ("resume", "INVALID_MISSING_SUSPENSION_EVIDENCE"),
                             ("intraday", "INVALID_MISSING_SUSPENSION_EVIDENCE"),
                             ("unverified", "INVALID_MISSING_SUSPENSION_EVIDENCE"),
                             ("response_hash", "INVALID_MISSING_SUSPENSION_EVIDENCE")):
            with self.subTest(case=case):
                data, rules, proof = missing_suspension_fixture()
                if case == "unapproved":
                    rules.pop("approved_missing_suspension_evidence_sha256")
                elif case == "drift":
                    proof["trade_date"] = "20230824"
                else:
                    if case == "existing":
                        security(data)["suspend_d"] = [{"ts_code": "600001.SH", "trade_date": "20230823",
                                                       "suspend_type": None, "suspend_timing": None}]
                    elif case == "duplicate":
                        security(data)["missing_suspension_evidence"].append(copy.deepcopy(proof))
                    elif case == "resume":
                        proof["suspend_type"] = "R"
                    elif case == "intraday":
                        proof["suspend_timing"] = "13:00-14:00"
                    elif case == "unverified":
                        proof["absence_verified"] = False
                    elif case == "response_hash":
                        proof["provider_response_sha256"] = "invalid"
                    bind_missing_suspension_evidence(data, rules)
                with self.assertRaisesRegex(E.StudyContractError, reason):
                    E.run_study(data, rules)

    def test_fractional_shares_have_two_explicit_scenarios_not_a_point_or_real_allocation(self):
        data, rules, _ = fractional_fixture()
        original = canonical_sha256(data)
        study = E.run_study(data, rules)
        event = study["events"][0]
        self.assertEqual(study["status"], "COMPLETED_INTERVAL")
        self.assertEqual(event["status"], "COMPLETE_INTERVAL")
        self.assertIsNone(event["net_return"])
        self.assertFalse(event["actual_allocation_reconstructed"])
        self.assertEqual(set(event["scenario_results"]), {"floor", "ceil"})
        for scenario, shares, tax in (("floor", 140, "8"), ("ceil", 141, "8.2")):
            result = event["scenario_results"][scenario]
            self.assertEqual(Decimal(result["exit_shares"]), shares)
            self.assertEqual(Decimal(result["bonus_share_tax"]), Decimal(tax))
            self.assertEqual(result["cash_dividend_tax"], "0.00")
            self.assertEqual(result["corporate_actions"][0]["fractional_share_assumption"]["theoretical_new_shares"], "40.059500")
            self.assertEqual(result["actual_exit_date"], event["actual_exit_date"])
        self.assertLess(Decimal(event["return_intervals"]["net_return"]["lower"]),
                        Decimal(event["return_intervals"]["net_return"]["upper"]))
        self.assertIn("not_confidence_interval", event["interval_kind"])
        self.assertEqual(canonical_sha256(data), original)

    def test_fractional_policy_never_spreads_to_other_stock_date_or_mixed_components(self):
        for case in ("missing", "other_stock", "other_date", "mixed"):
            with self.subTest(case=case):
                data, rules, proof = fractional_fixture()
                if case == "missing":
                    rules.pop("fractional_share_policy")
                elif case == "other_stock":
                    rules["fractional_share_policy"]["allowed_actions"][0]["ts_code"] = "600002.SH"
                elif case == "other_date":
                    rules["fractional_share_policy"]["allowed_actions"][0]["ex_date"] = "20240708"
                else:
                    raw = security(data, "600763.SH")["dividend"][0]
                    raw["stk_co_rate"], raw["stk_bo_rate"] = "0.2", "0.200595"
                    proof.update(stk_co_rate="0.2", stk_bo_rate="0.200595", raw_row_sha256=canonical_sha256(raw),
                                 share_premium_capital_reserve_non_taxable=True)
                    bind_action_evidence(data, rules)
                event = self.first_event(data, rules)
                self.assertEqual(event["status"], "BLOCKED")
                self.assertEqual(event["blocker"]["code"], "FRACTIONAL_COMPONENT_ALLOCATION_UNSUPPORTED" if case == "mixed"
                                 else "FRACTIONAL_SHARES_UNSUPPORTED")

    def test_scenario_means_keep_cash_slots_and_consistent_whole_sample_denominators(self):
        data, rules, _ = fractional_fixture(2)
        sec = security(data, "600002.SH")
        sec["daily"] = [value for value in sec["daily"] if value["trade_date"] != "20240702"]
        sec["suspend_d"] = [{"ts_code": "600002.SH", "trade_date": "20240702", "suspend_type": "S", "suspend_timing": None}]
        study = E.run_study(data, rules)
        self.assertEqual(study["event_count"], 2)
        summary = study["period_horizon_summaries"][0]
        self.assertEqual(summary["frozen_slot_count"], 2)
        self.assertIsNone(summary["means"])
        self.assertEqual(study["events"][1]["status"], "ENTRY_NOT_EXECUTED_CASH")
        for scenario in ("floor", "ceil"):
            with localcontext() as context:
                context.prec = 34
                single = Decimal(study["events"][0]["scenario_results"][scenario]["net_return"])
                self.assertEqual(Decimal(summary["scenario_means"][scenario]["net_return"]), single / 2)
                self.assertEqual(study["horizon_summaries"][0]["scenario_means"][scenario], summary["scenario_means"][scenario])

    def test_one_failed_scenario_blocks_full_interval_without_selecting_successful_floor(self):
        data, rules, _ = fractional_fixture()
        row(data, "daily", 6, "600763.SH")["vol"] = "1.40"
        study = E.run_study(data, rules)
        event = study["events"][0]
        self.assertEqual(study["status"], "BLOCKED")
        self.assertEqual(event["status"], "BLOCKED")
        self.assertEqual(event["scenario_results"]["floor"]["status"], "COMPLETE")
        self.assertEqual(event["scenario_results"]["ceil"]["blocker"]["code"], "INSUFFICIENT_REPORTED_DAILY_VOLUME")
        self.assertIsNone(event["return_intervals"])
        self.assertIsNone(event["net_return"])
        self.assertIsNone(study["horizon_summaries"][0]["scenario_means"])
        self.assertIsNone(study["horizon_summaries"][0]["period_equal_weight_means"])

    def test_full_twenty_by_thirty_by_six_denominator_not_doubled_by_scenarios(self):
        data, rules, _ = fractional_fixture(30, session_count=150)
        template = data["periods"][0]
        data["periods"] = []
        for day in data["calendar_sessions"][:20]:
            period = copy.deepcopy(template)
            period.update(as_of=day, freeze_at=f"{date.fromisoformat(day).isoformat()}T15:30:00+08:00")
            data["periods"].append(period)
        rules.update(horizons_sessions=[5, 10, 20, 40, 60, 120], cutoff_date=data["calendar_sessions"][-1])
        study = E.run_study(data, rules)
        self.assertEqual(study["status"], "COMPLETED_INTERVAL")
        self.assertEqual(study["frozen_candidate_slots"], 600)
        self.assertEqual(study["event_count"], 3600)
        self.assertEqual(sum(study["status_counts"].values()), 3600)
        self.assertEqual(len(study["period_horizon_summaries"]), 120)
        self.assertTrue(all(row["frozen_slot_count"] == 30 for row in study["period_horizon_summaries"]))
        self.assertTrue(all(row["frozen_period_count"] == 20 for row in study["horizon_summaries"]))

    def test_complete_dividend_query_required_even_for_empty_list(self):
        data = payload()
        security(data)["query_coverage"]["dividend"]["complete_query"] = False
        self.assertEqual(self.first_event(data)["blocker"]["code"], "DIVIDEND_QUERY_INCOMPLETE")

    def test_unexplained_reference_adjustment_is_blocked(self):
        data = payload()
        row(data, "daily", 3)["pre_close"] = "9.8"
        self.assertEqual(self.first_event(data)["blocker"]["code"], "UNEXPLAINED_REFERENCE_PRICE_CHANGE")

    def test_full_day_suspension_with_no_daily_row_retains_cash_slot(self):
        data = payload(2)
        sec = security(data)
        sec["daily"] = [value for value in sec["daily"] if value["trade_date"] != "20230823"]
        sec["suspend_d"] = [{"ts_code": "600001.SH", "trade_date": "20230823", "suspend_type": "S", "suspend_timing": None}]
        study = E.run_study(data, protocol(2))
        self.assertEqual(study["status"], "COMPLETED")
        self.assertEqual(study["event_count"], 2)
        self.assertEqual(study["events"][0]["status"], "ENTRY_NOT_EXECUTED_CASH")
        self.assertEqual(study["events"][0]["net_return"], "0")
        summary = study["period_horizon_summaries"][0]
        self.assertEqual(summary["frozen_slot_count"], 2)
        with localcontext() as context:
            context.prec = 34
            self.assertEqual(Decimal(summary["means"]["net_return"]), Decimal(study["events"][1]["net_return"]) / 2)

    def test_missing_daily_without_suspension_is_not_cash_or_excluded(self):
        data = payload(2)
        sec = security(data)
        sec["daily"] = [value for value in sec["daily"] if value["trade_date"] != "20230823"]
        study = E.run_study(data, protocol(2))
        self.assertEqual(study["status"], "BLOCKED")
        self.assertEqual(study["events"][0]["blocker"]["code"], "DAILY_PATH_INCOMPLETE")
        self.assertIsNone(study["period_horizon_summaries"][0]["means"])
        self.assertIsNone(study["horizon_summaries"][0]["period_equal_weight_means"])
        self.assertEqual(study["event_count"], 2)

    def test_open_intraday_halt_and_zero_volume_are_non_executable(self):
        data = payload()
        security(data)["suspend_d"] = [{"ts_code": "600001.SH", "trade_date": "20230823",
                                       "suspend_type": "S", "suspend_timing": "09:30-10:30"}]
        self.assertEqual(self.first_event(data)["entry_unavailable_reason"], "OPEN_SUSPENDED")
        data = payload()
        row(data, "daily", 1)["vol"] = "0"
        self.assertEqual(self.first_event(data)["entry_unavailable_reason"], "ZERO_VOLUME")

    def test_malformed_suspension_or_conflicting_raw_daily_cannot_be_skipped(self):
        for timing, expected in (("unknown", "INVALID_SUSPENSION_TIMING"),
                                 (["09:30", "10:30"], "INVALID_SUSPENSION_TIMING"),
                                 (None, "SUSPENSION_PRICE_CONFLICT")):
            with self.subTest(timing=timing):
                data = payload()
                security(data)["suspend_d"] = [{"ts_code": "600001.SH", "trade_date": "20230823",
                                               "suspend_type": "S", "suspend_timing": timing}]
                self.assertEqual(self.first_event(data)["blocker"]["code"], expected)
        data = payload()
        security(data)["suspend_d"] = [{"ts_code": "600001.SH", "trade_date": "20230823",
                                       "suspend_type": "S", "suspend_timing": "9:30:00-10:30:00"}]
        self.assertEqual(self.first_event(data)["entry_unavailable_reason"], "OPEN_SUSPENDED")

    def test_resumption_needs_explicit_non_intraday_timing(self):
        for timing in ("13:00", ["broken"], "09:30-10:30"):
            with self.subTest(timing=timing):
                data = payload()
                security(data)["suspend_d"] = [{"ts_code": "600001.SH", "trade_date": "20230823",
                                               "suspend_type": "R", "suspend_timing": timing}]
                event = self.first_event(data)
                self.assertEqual(event["status"], "BLOCKED")
                self.assertEqual(event["blocker"]["code"], "INTRADAY_RESUMPTION_UNSUPPORTED")
                self.assertIsNone(event["actual_entry_date"])
        for timing in (None, ""):
            with self.subTest(timing=timing):
                data = payload()
                security(data)["suspend_d"] = [{"ts_code": "600001.SH", "trade_date": "20230823",
                                               "suspend_type": "R", "suspend_timing": timing}]
                self.assertEqual(self.first_event(data)["status"], "COMPLETE")

    def test_approved_null_suspension_facts_use_copies_and_preserve_raw_and_candidates(self):
        data, rules = payload(), protocol()
        sec = security(data)
        sec["daily"] = [item for item in sec["daily"] if item["trade_date"] != "20230830"]
        sec["suspend_d"] = [
            {"ts_code": "600001.SH", "trade_date": "20230830", "suspend_type": None, "suspend_timing": None},
            {"ts_code": "600001.SH", "trade_date": "20230831", "suspend_type": None, "suspend_timing": None},
        ]
        self.assertEqual(self.first_event(data, rules)["blocker"]["code"], "UNKNOWN_SUSPENSION_TYPE")
        sec["suspension_evidence"] = [
            {**raw, "suspend_type": kind, "raw_row_sha256": canonical_sha256(raw),
             "source_sha256": "e" * 64, "source_note": "合成原公告证据"}
            for raw, kind in zip(sec["suspend_d"], ("S", "R"))
        ][::-1]
        approve_suspension_evidence(data, rules)
        rules["maximum_exit_delay_sessions"] = 5
        original_data, original_rules = copy.deepcopy(data), copy.deepcopy(rules)
        study = E.run_study(data, rules)
        event = study["events"][0]
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(event["actual_exit_date"], "20230831")
        self.assertEqual(event["exit_delay_sessions"], 1)
        audit = study["suspension_evidence_audit"]
        self.assertEqual(audit["applied_sha256"], rules["approved_suspension_evidence_sha256"])
        self.assertEqual(audit["applied_row_count"], 2)
        self.assertTrue(audit["raw_inputs_unchanged"])
        self.assertEqual(data, original_data)
        self.assertEqual(rules, original_rules)
        self.assertTrue(all(item["suspend_type"] is None for item in sec["suspend_d"]))

    def test_suspension_evidence_requires_exact_complete_protocol_authorization(self):
        data, rules, _, _ = resumption_fixture()
        rules.pop("approved_suspension_evidence_sha256")
        with self.assertRaisesRegex(E.StudyContractError, "SUSPENSION_EVIDENCE_NOT_APPROVED"):
            E.run_study(data, rules)
        approve_suspension_evidence(data, rules)
        security(data)["suspension_evidence"][0]["source_sha256"] = "f" * 64
        with self.assertRaisesRegex(E.StudyContractError, "SUSPENSION_EVIDENCE_HASH_MISMATCH"):
            E.run_study(data, rules)
        data, rules, _, _ = resumption_fixture()
        security(data)["suspension_evidence"] = []
        with self.assertRaisesRegex(E.StudyContractError, "SUSPENSION_EVIDENCE_HASH_MISMATCH"):
            E.run_study(data, rules)
        study = E.run_study(payload(), protocol())
        self.assertEqual(study["suspension_evidence_audit"]["applied_row_count"], 0)
        self.assertIsNone(study["suspension_evidence_audit"]["applied_sha256"])

    def test_authorized_suspension_facts_still_must_match_one_raw_null_row_exactly(self):
        cases = (
            ("ts_code", "600002.SH", "EXTRANEOUS_SUSPENSION_EVIDENCE"),
            ("trade_date", "20230824", "SUSPENSION_EVIDENCE_RAW_MISMATCH"),
            ("suspend_timing", "13:00", "SUSPENSION_EVIDENCE_RAW_MISMATCH"),
            ("raw_row_sha256", "f" * 64, "UNMATCHED_SUSPENSION_EVIDENCE"),
            ("source_sha256", "bad", "INVALID_SUSPENSION_EVIDENCE"),
            ("suspend_type", "X", "INVALID_SUSPENSION_EVIDENCE"),
        )
        for key, value, expected in cases:
            with self.subTest(key=key):
                data, rules, _, evidence = resumption_fixture()
                evidence[key] = value
                approve_suspension_evidence(data, rules)
                with self.assertRaisesRegex(E.StudyContractError, expected):
                    E.run_study(data, rules)
        for kind in ("S", "R", "MISSING_KEY"):
            with self.subTest(original_type=kind):
                data, rules, raw, evidence = resumption_fixture()
                if kind == "MISSING_KEY":
                    raw.pop("suspend_type")
                else:
                    raw["suspend_type"] = kind
                evidence["raw_row_sha256"] = canonical_sha256(raw)
                approve_suspension_evidence(data, rules)
                with self.assertRaisesRegex(E.StudyContractError, "SUSPENSION_EVIDENCE_CANNOT_REPLACE_NON_NULL"):
                    E.run_study(data, rules)

    def test_duplicate_or_ambiguous_suspension_evidence_is_not_applied(self):
        data, rules, _, evidence = resumption_fixture()
        security(data)["suspension_evidence"].append(copy.deepcopy(evidence))
        approve_suspension_evidence(data, rules)
        with self.assertRaisesRegex(E.StudyContractError, "DUPLICATE_SUSPENSION_EVIDENCE"):
            E.run_study(data, rules)
        data, rules, raw, _ = resumption_fixture()
        security(data)["suspend_d"].append(copy.deepcopy(raw))
        with self.assertRaisesRegex(E.StudyContractError, "UNMATCHED_SUSPENSION_EVIDENCE"):
            E.run_study(data, rules)

    def test_suspension_approval_hash_covers_all_securities_in_canonical_order(self):
        data, rules = payload(2), protocol(2)
        for symbol, sec in data["securities"].items():
            raw = {"ts_code": symbol, "trade_date": "20230823", "suspend_type": None, "suspend_timing": None}
            sec["suspend_d"] = [raw]
            sec["suspension_evidence"] = [{**raw, "suspend_type": "R", "raw_row_sha256": canonical_sha256(raw),
                                           "source_sha256": "e" * 64}]
        approve_suspension_evidence(data, rules)
        data["securities"] = dict(reversed(list(data["securities"].items())))
        study = E.run_study(data, rules)
        self.assertEqual(study["status"], "COMPLETED")
        self.assertEqual(study["suspension_evidence_audit"]["applied_row_count"], 2)
        self.assertEqual(study["suspension_evidence_audit"]["applied_sha256"], rules["approved_suspension_evidence_sha256"])

    def test_same_day_suspend_and_non_intraday_resumption_conflict(self):
        for suspension_timing in (None, "13:00-14:00"):
            with self.subTest(suspension_timing=suspension_timing):
                data = payload()
                security(data)["suspend_d"] = [
                    {"ts_code": "600001.SH", "trade_date": "20230823", "suspend_type": "S", "suspend_timing": suspension_timing},
                    {"ts_code": "600001.SH", "trade_date": "20230823", "suspend_type": "R", "suspend_timing": None},
                ]
                self.assertEqual(self.first_event(data)["blocker"]["code"], "CONFLICTING_SUSPENSION_RECORDS")

    def test_positive_daily_volume_shortage_blocks_without_partial_fill_or_cash(self):
        for index, side in ((1, "BUY"), (6, "SELL")):
            with self.subTest(side=side):
                data = payload()
                row(data, "daily", index)["vol"] = "0.50"
                study = E.run_study(data, protocol())
                event = study["events"][0]
                self.assertEqual(event["status"], "BLOCKED")
                self.assertEqual(event["blocker"]["code"], "INSUFFICIENT_REPORTED_DAILY_VOLUME")
                self.assertIn(f":{side}:", event["blocker"]["detail"])
                self.assertIn("required_shares=100", event["blocker"]["detail"])
                self.assertIsNone(event["net_return"])
                self.assertIsNone(study["period_horizon_summaries"][0]["means"])
        data = payload()
        row(data, "daily", 1)["vol"] = row(data, "daily", 6)["vol"] = "1.00"
        self.assertEqual(self.first_event(data)["status"], "COMPLETE")

    def test_exit_volume_covers_post_transfer_shares_not_original_lot(self):
        data = payload()
        add_action(data, cash="0", stock="1", list_index=4, pay_index=None)
        price_from(data, 4, "5")
        row(data, "daily", 6)["vol"] = "1.50"
        rules = no_trading_costs(protocol())
        add_action_evidence(data, rules, share_premium_capital_reserve_non_taxable=True)
        rules["maximum_exit_delay_sessions"] = 2
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "BLOCKED")
        self.assertEqual(event["blocker"]["code"], "INSUFFICIENT_REPORTED_DAILY_VOLUME")
        self.assertIn("required_shares=200", event["blocker"]["detail"])
        self.assertEqual(len(event["exit_attempts"]), 1)
        self.assertIsNone(event["actual_exit_date"])
        row(data, "daily", 6)["vol"] = "2.00"
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(Decimal(event["exit_shares"]), 200)

    def test_duplicate_raw_days_or_company_action_revisions_block(self):
        data = payload()
        security(data)["daily"].append(copy.deepcopy(row(data, "daily", 1)))
        self.assertEqual(self.first_event(data)["blocker"]["code"], "DUPLICATE_RAW_DAY")
        data = payload()
        action = add_action(data)
        revised = copy.deepcopy(action)
        revised["cash_div_tax"] = "2"
        security(data)["dividend"].append(revised)
        self.assertEqual(self.first_event(data)["blocker"]["code"], "CONFLICTING_CORPORATE_ACTION")

    def test_zero_price_before_reference_date_or_unlisted_new_shares_do_not_fabricate_returns(self):
        data = payload()
        row(data, "daily", 0)["close"] = "0"
        self.assertEqual(self.first_event(data)["blocker"]["code"], "INVALID_NUMERIC_FIELD")
        data = payload()
        add_action(data, cash="0", stock="1", list_index=8, pay_index=None)
        price_from(data, 4, "5")
        rules = no_trading_costs(protocol())
        add_action_evidence(data, rules, share_premium_capital_reserve_non_taxable=True)
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "BLOCKED")
        self.assertEqual(event["exit_attempts"][0]["unavailable_reason"], "NEW_SHARES_NOT_LISTED_AT_EXIT")
        rules["maximum_exit_delay_sessions"] = 2
        event = self.first_event(data, rules)
        self.assertEqual(event["actual_exit_date"], "20230901")
        self.assertEqual(Decimal(event["gross_return"]), 0)

    def test_at_open_limit_not_intraday_high_controls_execution(self):
        data = payload()
        row(data, "daily", 1)["high"] = "11"
        self.assertEqual(self.first_event(data)["status"], "COMPLETE")
        row(data, "stk_limit", 1)["up_limit"] = "10"
        self.assertEqual(self.first_event(data)["entry_unavailable_reason"], "OPEN_AT_UP_LIMIT")
        data = payload()
        row(data, "stk_limit", 6)["down_limit"] = "10"
        self.assertEqual(self.first_event(data)["blocker"]["code"], "EXIT_NOT_EXECUTABLE_WITHIN_FROZEN_RULE")

    def test_exit_deferral_requires_explicit_parameter_and_aligns_benchmark(self):
        data = payload()
        sec = security(data)
        sec["daily"] = [value for value in sec["daily"] if value["trade_date"] != "20230830"]
        sec["suspend_d"] = [{"ts_code": "600001.SH", "trade_date": "20230830", "suspend_type": "S", "suspend_timing": None}]
        event = self.first_event(data)
        self.assertEqual(event["status"], "BLOCKED")
        self.assertEqual(len(event["exit_attempts"]), 1)
        rules = protocol()
        rules["maximum_exit_delay_sessions"] = 2
        event = self.first_event(data, rules)
        self.assertEqual(event["status"], "COMPLETE")
        self.assertEqual(event["planned_exit_date"], "20230830")
        self.assertEqual(event["actual_exit_date"], "20230831")
        self.assertEqual(event["exit_delay_sessions"], 1)
        self.assertAlmostEqual(float(event["benchmark_return"]), 107 / 101 - 1)

    def test_delay_cannot_cross_cutoff(self):
        data = payload()
        row(data, "stk_limit", 6)["down_limit"] = "10"
        rules = protocol()
        rules["maximum_exit_delay_sessions"] = 2
        rules["cutoff_date"] = "20230830"
        event = self.first_event(data, rules)
        self.assertEqual(event["blocker"]["code"], "EXIT_DELAY_REACHES_CUTOFF")

    def test_interior_path_gap_and_query_scope_are_required(self):
        data = payload()
        sec = security(data)
        sec["daily"] = [value for value in sec["daily"] if value["trade_date"] != "20230825"]
        self.assertEqual(self.first_event(data)["blocker"]["code"], "DAILY_PATH_INCOMPLETE")
        data = payload()
        security(data)["query_coverage"]["daily"]["end_date"] = "20230825"
        self.assertEqual(self.first_event(data)["blocker"]["code"], "QUERY_COVERAGE_MISSING")

    def test_fee_table_changes_and_commission_minimum(self):
        rules = protocol()
        before = E._fees(Decimal("100000"), "20220428", "BUY", rules)
        after = E._fees(Decimal("100000"), "20220429", "BUY", rules)
        self.assertEqual(before["transfer_fee"], 2)
        self.assertEqual(after["transfer_fee"], 1)
        self.assertEqual(E._fees(Decimal("100000"), "20230825", "SELL", rules)["stamp_tax"], 100)
        self.assertEqual(E._fees(Decimal("100000"), "20230828", "SELL", rules)["stamp_tax"], 50)
        self.assertEqual(E._fees(Decimal("1000"), "20230828", "BUY", rules)["commission"], 5)

    def test_dividend_tax_uses_calendar_months_and_years_not_thirty_days(self):
        rules = protocol()
        cases = [("20230131", "20230228", "0.2"), ("20230131", "20230301", "0.1"),
                 ("20230131", "20240131", "0.1"), ("20230131", "20240201", "0"),
                 ("20200229", "20210228", "0.1"), ("20200229", "20210301", "0")]
        for entry, exit_day, rate in cases:
            with self.subTest(entry=entry, exit=exit_day):
                self.assertEqual(E._dividend_tax_rate(entry, exit_day, rules), Decimal(rate))

    def test_bad_price_fields_limits_and_qfq_are_blocked(self):
        for key, value, code in (("open", "NaN", "INVALID_NUMERIC_FIELD"),
                                 ("vol", None, "INVALID_NUMERIC_FIELD"),
                                 ("low", "12", "INVALID_OHLC"),
                                 ("adjustflag", "2", "ADJUSTED_PRICE_NOT_EXECUTABLE")):
            with self.subTest(key=key):
                data = payload()
                row(data, "daily", 1)[key] = value
                self.assertEqual(self.first_event(data)["blocker"]["code"], code)
        data = payload()
        row(data, "stk_limit", 1)["up_limit"] = "8"
        self.assertEqual(self.first_event(data)["blocker"]["code"], "INVALID_PRICE_LIMITS")

    def test_invalid_identity_and_non_lot_shares_fail_before_calculation(self):
        for key, value in (("shares_per_event", 50), ("shares_per_event", True),
                           ("maximum_exit_delay_sessions", 6), ("horizons_sessions", [5, 5])):
            with self.subTest(key=key):
                rules = protocol()
                rules[key] = value
                with self.assertRaises(E.StudyContractError):
                    E.run_study(payload(), rules)
        data = payload()
        data["periods"][0]["freeze_at"] = "2023-08-22T14:30:00+08:00"
        with self.assertRaisesRegex(E.StudyContractError, "INVALID_FREEZE"):
            E.run_study(data, protocol())

    def test_original_top30_rank_supported_alias_conflicts_rejected(self):
        data = payload()
        candidate = data["periods"][0]["candidates"][0]
        candidate.update(selected=True, upstream_status="PASS_STRICT", sort_values={"ten_year_average_roe": "12"},
                         exemptions=[], screen_record_sha256="c" * 64, reason="within_frozen_capacity",
                         requires_qualitative_review=False)
        self.assertEqual(self.first_event(data)["candidate_rank"], 1)
        candidate["rank"] = 2
        with self.assertRaisesRegex(E.StudyContractError, "CONFLICTING_CANDIDATE_RANK"):
            E.run_study(data, protocol())

    def test_future_outcomes_never_change_candidate_membership_or_order_and_inputs_immutable(self):
        data, rules = payload(2), protocol(2)
        old_data, old_rules = copy.deepcopy(data), copy.deepcopy(rules)
        first = E.run_study(data, rules)
        self.assertEqual(data, old_data)
        self.assertEqual(rules, old_rules)
        # Alter a later realized close coherently, not the frozen candidates.
        for value in security(data)["daily"]:
            if value["trade_date"] == "20230830":
                value["open"] = value["high"] = value["close"] = "10.5"
        second = E.run_study(data, rules)
        self.assertEqual(first["candidate_identity_sha256"], second["candidate_identity_sha256"])
        self.assertEqual([(x["symbol"], x["candidate_rank"]) for x in first["events"]],
                         [(x["symbol"], x["candidate_rank"]) for x in second["events"]])
        self.assertNotEqual(first["events"][0]["gross_return"], second["events"][0]["gross_return"])
        data["periods"][0]["candidates"][0]["future_return"] = 1
        with self.assertRaisesRegex(E.StudyContractError, "UNEXPECTED_CANDIDATE_FIELDS"):
            E.run_study(data, rules)

    def test_missing_benchmark_cannot_publish_an_event_mean(self):
        data = payload()
        data["benchmark_daily"] = [value for value in data["benchmark_daily"] if value["trade_date"] != "20230830"]
        study = E.run_study(data, protocol())
        self.assertEqual(study["events"][0]["blocker"]["code"], "BENCHMARK_OPEN_MISSING")
        self.assertIsNone(study["horizon_summaries"][0]["period_equal_weight_means"])

    def test_every_horizon_and_period_remains_a_separate_event(self):
        data = payload(2)
        another = copy.deepcopy(data["periods"][0])
        another.update(as_of="20230823", freeze_at="2023-08-23T15:30:00+08:00", candidate_output_sha256="d" * 64)
        data["periods"].append(another)
        study = E.run_study(data, protocol(2, [5, 10, 20]))
        self.assertEqual(study["event_count"], 12)
        self.assertEqual(len(study["period_horizon_summaries"]), 6)
        self.assertNotIn("nav", study)
        self.assertNotIn("sharpe", study)
        self.assertEqual(study["status"], "COMPLETED")


class CandidateReleaseCliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="berkshire-event-cli-test-")
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.configuration = self.base / "config"
        self.cache = self.base / "cache"
        self.configuration.mkdir()
        self.cache.mkdir()
        self.release_path = self.configuration / "release.json"
        self.input_path = self.cache / "input.json.gz"
        self.protocol_path = self.configuration / "protocol.json"
        self.prepare_release()
        patcher = mock.patch.object(E, "_git_output", side_effect=self.git_output)
        self.git_mock = patcher.start()
        self.addCleanup(patcher.stop)

    def prepare_release(self):
        self.data, self.rules = payload(), protocol()
        self.data["lineage"] = {
            "candidate_owner_commit": E.CANDIDATE_OWNER_COMMIT,
            "candidate_receipt": {"receipt_sha256": "a" * 64},
            "raw_receipt_sha256": "b" * 64, "asv3_strategy_used": False,
        }
        self.release = {
            "schema_version": E.RELEASE_SCHEMA,
            "execution_fork": {"repository": E.FORK_REPOSITORY, "accepted_origin_urls": sorted(E.ACCEPTED_ORIGIN_URLS),
                               "commit": "c" * 40, "upstream_repository": E.UPSTREAM_REPOSITORY,
                               "upstream_commit": E.UPSTREAM_COMMIT},
            "candidate_owner_commit": E.CANDIDATE_OWNER_COMMIT,
            "allowed_changes_since_candidate": sorted(E.MEASUREMENT_CODE_FILES),
            "code_files_sha256": {relative: hashlib.sha256((ROOT / relative).read_bytes()).hexdigest()
                                   for relative in E.MEASUREMENT_CODE_FILES},
            "input": {"relative_path": "../cache/input.json.gz", "candidate_receipt_sha256": "a" * 64,
                      "raw_receipt_sha256": "b" * 64},
            "protocol": {"relative_path": "protocol.json"},
            "expected_period_count": 1, "expected_candidate_slots": 1,
            "output_directory": "../cache/event-studies", "paper_only": True, "formal_purchase_enabled": False,
        }
        self.write_bound_inputs()

    def write_bound_inputs(self):
        self.data.pop("input_sha256", None)
        self.data["input_sha256"] = canonical_sha256(self.data)
        stored = gzip.compress(json.dumps(self.data, ensure_ascii=True, sort_keys=True,
                                         separators=(",", ":"), allow_nan=False).encode(), mtime=0)
        self.input_path.write_bytes(stored)
        rules_bytes = json.dumps(self.rules, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        self.protocol_path.write_bytes(rules_bytes)
        self.release["input"].update(file_sha256=hashlib.sha256(stored).hexdigest(), input_sha256=self.data["input_sha256"])
        self.release["protocol"].update(file_sha256=hashlib.sha256(rules_bytes).hexdigest(), protocol_sha256=canonical_sha256(self.rules))
        self.write_release()

    def write_release(self):
        self.release.pop("release_sha256", None)
        self.release["release_sha256"] = canonical_sha256(self.release)
        self.release_path.write_text(json.dumps(self.release, ensure_ascii=True, sort_keys=True,
                                                separators=(",", ":"), allow_nan=False), encoding="utf-8")

    def prepare_measurement_revision(self):
        self.rules.update(cash_precision_policy=cash_precision_policy(), revision=2, experiment_id="synthetic-v2",
                          previous_event_protocol_sha256="e" * 64, evidence_consumption_authorization_path="unchanged-source-authorization.json")
        self.baseline_rules = copy.deepcopy(self.rules)
        self.data["lineage"]["event_protocol_sha256"] = canonical_sha256(self.baseline_rules)
        self.write_bound_inputs()
        self.baseline_protocol_path = self.configuration / "baseline-protocol.json"
        self.baseline_protocol_path.write_bytes(self.protocol_path.read_bytes())
        self.baseline_release_path = self.configuration / "baseline-release.json"
        self.baseline_release = copy.deepcopy(self.release)
        self.baseline_release["execution_fork"]["commit"] = "d" * 40  # Baseline must not be checked against current HEAD.
        self.baseline_release["protocol"]["relative_path"] = self.baseline_protocol_path.name
        self.baseline_release.pop("release_sha256")
        self.baseline_release["release_sha256"] = canonical_sha256(self.baseline_release)
        self.baseline_release_path.write_text(json.dumps(self.baseline_release, ensure_ascii=True, sort_keys=True,
                                                        separators=(",", ":")), encoding="utf-8")
        self.rules.update(revision=3, experiment_id="synthetic-v3", previous_event_protocol_sha256=canonical_sha256(self.baseline_rules),
                          non_implemented_dividend_policy=non_implemented_dividend_policy())
        self.rules["cash_precision_policy"]["max_absolute_per_share"] = "0.0001"
        self.authorization_path = self.configuration / "measurement-authorization.json"
        self.authorization = {
            "schema_version": "AshareCandidateEventStudyMeasurementAuthorization.v1", "approved_by": "user",
            "approval_date": "20260830", "user_message": "Synthetic approval of this outcome-only revision.",
            "outcome_only": True, "candidate_owner_commit": E.CANDIDATE_OWNER_COMMIT,
            "baseline_release": {"relative_path": self.baseline_release_path.name,
                                 "file_sha256": hashlib.sha256(self.baseline_release_path.read_bytes()).hexdigest(),
                                 "release_sha256": self.baseline_release["release_sha256"]},
            "baseline_protocol": {"relative_path": self.baseline_protocol_path.name,
                                  "file_sha256": hashlib.sha256(self.baseline_protocol_path.read_bytes()).hexdigest(),
                                  "protocol_sha256": canonical_sha256(self.baseline_rules)},
            "input": copy.deepcopy(self.release["input"]),
            "approved_policies": {key: {field: value for field, value in self.rules[key].items() if field != "authorization_sha256"}
                                  for key in ("cash_precision_policy", "non_implemented_dividend_policy")},
        }
        self.release["supersedes_release_sha256"] = self.baseline_release["release_sha256"]
        self.write_measurement_authorization()

    def write_measurement_authorization(self):
        self.authorization.pop("authorization_sha256", None)
        digest = canonical_sha256(self.authorization)
        self.authorization["authorization_sha256"] = digest
        self.authorization_path.write_text(json.dumps(self.authorization, ensure_ascii=True, sort_keys=True,
                                                     separators=(",", ":")), encoding="utf-8")
        for key in ("cash_precision_policy", "non_implemented_dividend_policy"):
            self.rules[key]["authorization_sha256"] = digest
        self.release["measurement_authorization"] = {"relative_path": self.authorization_path.name,
            "file_sha256": hashlib.sha256(self.authorization_path.read_bytes()).hexdigest(), "authorization_sha256": digest}
        self.write_bound_inputs()

    def write_saved_fixture(self, path, saved):
        saved.pop("result_sha256", None)
        saved["result_sha256"] = canonical_sha256(saved)
        path.write_text(json.dumps(saved, ensure_ascii=True, sort_keys=True, allow_nan=False), encoding="utf-8")
        return path.read_bytes()

    def git_output(self, root, *arguments):
        self.assertEqual(root, ROOT)
        command = arguments[0]
        if command == "rev-parse":
            return (self.release["execution_fork"]["commit"] + "\n").encode()
        if command == "config":
            return (E.FORK_REPOSITORY + "\n").encode()
        if command in {"status", "merge-base"}:
            return b""
        if command == "diff":
            return ("\0".join(sorted(E.MEASUREMENT_CODE_FILES)) + "\0").encode()
        if command == "show":
            return (ROOT / arguments[1].split(":", 1)[1]).read_bytes()
        raise AssertionError(f"unexpected git command: {command}")

    def test_default_cli_is_read_only_and_does_not_calculate(self):
        output = io.StringIO()
        with mock.patch.object(E, "run_study") as calculate, mock.patch.object(E, "_write_result_exclusive") as write:
            with redirect_stdout(output):
                exit_code = E.main(["--release", str(self.release_path)])
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "DRY_RUN_VALIDATED")
        calculate.assert_not_called()
        write.assert_not_called()
        self.assertFalse((self.cache / "event-studies").exists())

    def test_measurement_revision_preserves_source_lineage_and_reuses_verified_status_audit(self):
        add_non_implemented_dividends(self.data)
        self.prepare_measurement_revision()
        before = self.input_path.read_bytes(), self.baseline_protocol_path.read_bytes(), self.baseline_release_path.read_bytes()
        with mock.patch.object(E, "run_study", side_effect=AssertionError("dry-run must not calculate")):
            dry = E.run_release(self.release_path)
        self.assertEqual(dry["status"], "DRY_RUN_VALIDATED")
        self.assertEqual(dry["non_implemented_dividend_summary"]["distinct_row_count"], 4)
        first = E.run_release(self.release_path, execute=True)
        path = Path(first["result_path"])
        original = path.read_bytes()
        result = json.loads(original)
        self.assertEqual(first["status"], "COMPLETED")
        self.assertEqual(result["lineage"]["measurement_authorization"], self.release["measurement_authorization"])
        self.assertEqual(self.data["lineage"]["event_protocol_sha256"], canonical_sha256(self.baseline_rules))
        self.assertNotEqual(self.data["lineage"]["event_protocol_sha256"], canonical_sha256(self.rules))
        with mock.patch.object(E, "run_study", side_effect=AssertionError("must not replay saved prices")):
            self.assertTrue(E.run_release(self.release_path, execute=True)["reused_existing_result"])
        for case in ("missing", "count", "raw_hash", "stage", "implementation_fields"):
            with self.subTest(case=case):
                altered = copy.deepcopy(result)
                audit = altered["non_implemented_dividend_audit"]
                if case == "missing":
                    altered.pop("non_implemented_dividend_audit")
                elif case == "count":
                    audit["source_row_count"] = 999
                elif case == "raw_hash":
                    audit["rows"][0]["raw_row_sha256"] = "f" * 64
                elif case == "stage":
                    audit["rows"][0]["div_proc"] = "实施"
                else:
                    audit["rows"][0]["implementation_fields"]["ex_date"] = "20230828"
                bad_bytes = self.write_saved_fixture(path, altered)
                with mock.patch.object(E, "run_study", side_effect=AssertionError("corrupt audit must not trigger retry")):
                    with self.assertRaisesRegex(E.StudyContractError, "non-implemented dividend audit"):
                        E.run_release(self.release_path, execute=True)
                self.assertEqual(path.read_bytes(), bad_bytes)
        path.write_bytes(original)
        self.assertEqual((self.input_path.read_bytes(), self.baseline_protocol_path.read_bytes(), self.baseline_release_path.read_bytes()), before)

    def test_non_implemented_conflicts_preflight_without_returns_and_save_immutable_alarm(self):
        rows = add_non_implemented_dividends(self.data)
        rows[0]["record_date"] = ""
        rows[1].pop("imp_ann_date")
        self.prepare_measurement_revision()
        with mock.patch.object(E, "run_study", side_effect=AssertionError("no returns before preflight passes")):
            dry = E.run_release(self.release_path)
            self.assertEqual(dry["status"], "BLOCKED")
            self.assertEqual(dry["returns_computed"], 0)
            self.assertFalse(dry["alarm_saved"])
            first = E.run_release(self.release_path, execute=True)
            repeated = E.run_release(self.release_path, execute=True)
        self.assertTrue(repeated["reused_existing_alarm"])
        self.assertNotIn("horizon_summaries", first)
        audit = first["non_implemented_dividend_audit"]
        self.assertEqual(audit["disposition_counts"], {"AUDIT_ONLY_NO_ACCRUAL": 2, "BLOCKED": 2})
        path = Path(first["alarm_path"])
        self.assertFalse(path.with_name("result.json").exists())
        alarm = json.loads(path.read_bytes())
        self.assertEqual(alarm["schema_version"], "CandidateOutcomePreflightAlarm.v1")
        self.assertEqual(alarm["non_implemented_dividend_audit"], audit)
        self.assertNotIn("events", alarm)
        alarm["non_implemented_dividend_audit"]["distinct_row_count"] = 99
        alarm.pop("alarm_sha256")
        alarm["alarm_sha256"] = canonical_sha256(alarm)
        path.write_text(json.dumps(alarm), encoding="utf-8")
        changed = path.read_bytes()
        with self.assertRaisesRegex(E.StudyContractError, "saved preflight alarm mismatch"):
            E.run_release(self.release_path, execute=True)
        self.assertEqual(path.read_bytes(), changed)

    def test_revised_policy_cannot_bypass_missing_or_corrupt_release_authorization(self):
        for case in ("absent", "null", "cash_only_changed", "file_hash", "self_hash", "baseline_release", "baseline_protocol"):
            with self.subTest(case=case):
                self.prepare_release()
                self.prepare_measurement_revision()
                binding = self.release["measurement_authorization"]
                assert isinstance(binding, dict)
                if case in {"absent", "cash_only_changed"}:
                    self.release.pop("measurement_authorization")
                    if case == "cash_only_changed":
                        self.rules.pop("non_implemented_dividend_policy")
                    self.write_bound_inputs()
                elif case == "null":
                    self.release["measurement_authorization"] = None
                    self.write_release()
                elif case == "file_hash":
                    binding["file_sha256"] = "f" * 64
                    self.write_release()
                elif case == "self_hash":
                    self.authorization["authorization_sha256"] = "f" * 64
                    self.authorization_path.write_text(json.dumps(self.authorization), encoding="utf-8")
                    binding["file_sha256"] = hashlib.sha256(self.authorization_path.read_bytes()).hexdigest()
                    self.write_release()
                else:
                    target = self.baseline_release_path if case == "baseline_release" else self.baseline_protocol_path
                    target.write_text("{}", encoding="utf-8")
                with mock.patch.object(E, "run_study") as calculate, mock.patch.object(E, "_write_result_exclusive") as write:
                    with self.assertRaises(E.StudyContractError):
                        E.run_release(self.release_path, execute=True)
                calculate.assert_not_called()
                write.assert_not_called()

    def test_measurement_authorization_rejects_rehashed_scope_or_baseline_drift(self):
        for case in ("input", "candidate", "scope", "approver", "policy", "relative", "cumulative", "cost",
                     "source_lineage", "previous", "supersedes", "policy_authorization", "stage_policy"):
            with self.subTest(case=case):
                self.prepare_release()
                self.prepare_measurement_revision()
                if case == "input":
                    self.authorization["input"]["candidate_receipt_sha256"] = "f" * 64
                elif case == "candidate":
                    self.authorization["candidate_owner_commit"] = "f" * 40
                elif case == "scope":
                    self.authorization["outcome_only"] = False
                elif case == "approver":
                    self.authorization["approved_by"] = "automatic"
                elif case in {"relative", "cumulative"}:
                    field = "max_relative_difference" if case == "relative" else "max_cumulative_settlement_difference_cny"
                    changed = "0.000002" if case == "relative" else "0.02"
                    self.rules["cash_precision_policy"][field] = changed
                    self.authorization["approved_policies"]["cash_precision_policy"][field] = changed
                elif case == "cost":
                    self.rules["slippage_bps"] = "0"
                elif case == "source_lineage":
                    self.data["lineage"]["event_protocol_sha256"] = "f" * 64
                elif case == "previous":
                    self.rules["previous_event_protocol_sha256"] = "f" * 64
                elif case == "supersedes":
                    self.release["supersedes_release_sha256"] = "f" * 64
                self.write_measurement_authorization()
                if case in {"policy", "policy_authorization", "stage_policy"}:
                    if case == "policy":
                        self.rules["cash_precision_policy"]["max_absolute_per_share"] = "0.0002"
                    elif case == "policy_authorization":
                        self.rules["cash_precision_policy"]["authorization_sha256"] = "f" * 64
                    else:
                        self.rules["non_implemented_dividend_policy"]["allowed_stages"].pop()
                    self.write_bound_inputs()
                with mock.patch.object(E, "run_study") as calculate, mock.patch.object(E, "_write_result_exclusive") as write:
                    with self.assertRaises(E.StudyContractError):
                        E.run_release(self.release_path, execute=True)
                calculate.assert_not_called()
                write.assert_not_called()

    def test_unchanged_legacy_protocol_with_previous_hash_needs_no_new_authorization(self):
        self.rules["previous_event_protocol_sha256"] = "e" * 64
        self.data["lineage"]["event_protocol_sha256"] = canonical_sha256(self.rules)
        self.write_bound_inputs()
        self.assertEqual(E.run_release(self.release_path)["status"], "DRY_RUN_VALIDATED")
        self.assertNotIn("measurement_authorization", E.validate_release(self.release_path)["result_lineage"])

    def test_execution_is_saved_once_reused_and_new_release_has_own_directory(self):
        with mock.patch.object(E, "run_study", wraps=E.run_study) as calculate:
            first = E.run_release(self.release_path, execute=True)
            calculate.assert_called_once()
        self.assertEqual(first["status"], "COMPLETED")
        self.assertIn("horizon_summaries", first)
        result_path = Path(first["result_path"])
        original = result_path.read_bytes()
        result = json.loads(original)
        self.assertEqual(result["result_sha256"], canonical_sha256({key: value for key, value in result.items() if key != "result_sha256"}))
        self.assertEqual(result["lineage"]["release_sha256"], self.release["release_sha256"])
        with mock.patch.object(E, "run_study", side_effect=AssertionError("must reuse")):
            second = E.run_release(self.release_path, execute=True)
            dry = E.run_release(self.release_path)
        self.assertTrue(second["reused_existing_result"])
        self.assertFalse(second["return_calculation_executed"])
        self.assertNotIn("horizon_summaries", dry)
        self.assertEqual(result_path.read_bytes(), original)
        self.rules["test_revision"] = "another-frozen-test-release"
        self.write_bound_inputs()
        third = E.run_release(self.release_path, execute=True)
        self.assertNotEqual(first["result_path"], third["result_path"])
        self.assertEqual(result_path.read_bytes(), original)

    def test_interval_cli_publishes_both_scenarios_and_reuses_without_recalculation(self):
        lineage = self.data["lineage"]
        self.data, self.rules, _ = fractional_fixture()
        self.data["lineage"] = lineage
        self.write_bound_inputs()
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = E.main(["--release", str(self.release_path), "--execute"])
        self.assertEqual(exit_code, 0)
        summary = json.loads(output.getvalue())
        self.assertEqual(summary["status"], "COMPLETED_INTERVAL")
        horizon = summary["horizon_summaries"][0]
        self.assertIsNone(horizon["period_equal_weight_means"])
        self.assertEqual(set(horizon["scenario_means"]), {"floor", "ceil"})
        self.assertEqual(set(horizon["mean_intervals"]["net_return"]), {"lower", "upper"})
        path = Path(summary["result_path"])
        before = path.read_bytes()
        with mock.patch.object(E, "run_study", side_effect=AssertionError("must reuse both stored scenarios")):
            repeated = E.run_release(self.release_path, execute=True)
        self.assertTrue(repeated["reused_existing_result"])
        self.assertFalse(repeated["return_calculation_executed"])
        self.assertEqual(path.read_bytes(), before)
        saved = json.loads(before)
        saved["events"][0]["scenario_results"].pop("floor")
        saved.pop("result_sha256")
        saved["result_sha256"] = canonical_sha256(saved)
        path.write_text(json.dumps(saved), encoding="utf-8")
        with mock.patch.object(E, "run_study", side_effect=AssertionError("invalid stored result must not retry")):
            with self.assertRaisesRegex(E.StudyContractError, "invalid saved scenario event"):
                E.run_release(self.release_path, execute=True)

    def test_blocked_interval_cli_saves_both_audits_but_prints_no_successful_scenario_returns(self):
        lineage = self.data["lineage"]
        self.data, self.rules, _ = fractional_fixture()
        self.data["lineage"] = lineage
        row(self.data, "daily", 6, "600763.SH")["vol"] = "1.40"
        self.write_bound_inputs()
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = E.main(["--release", str(self.release_path), "--execute"])
        self.assertEqual(exit_code, 2)
        summary = json.loads(output.getvalue())
        self.assertNotIn("horizon_summaries", summary)
        self.assertNotIn("net_return", output.getvalue())
        saved = json.loads(Path(summary["result_path"]).read_bytes())
        self.assertEqual(saved["event_count"], 1)
        event = saved["events"][0]
        self.assertEqual(event["status"], "BLOCKED")
        self.assertEqual(event["scenario_results"]["floor"]["status"], "COMPLETE")
        self.assertEqual(event["scenario_results"]["ceil"]["status"], "BLOCKED")
        with mock.patch.object(E, "run_study", side_effect=AssertionError("blocked interval must not retry")):
            self.assertTrue(E.run_release(self.release_path, execute=True)["reused_existing_result"])

    def test_cash_precision_preflight_alarm_is_separate_immutable_and_never_calculates_returns(self):
        lineage = self.data["lineage"]
        self.data, self.rules, _ = cash_precision_fixture("1", "1.00001")
        self.data["lineage"] = lineage
        self.write_bound_inputs()
        with mock.patch.object(E, "run_study", side_effect=AssertionError("preflight must not calculate")), \
             mock.patch.object(E, "_event", side_effect=AssertionError("preflight must not replay prices")):
            dry = E.run_release(self.release_path)
            self.assertEqual(dry["status"], "BLOCKED")
            self.assertFalse(dry["alarm_saved"])
            self.assertFalse(Path(dry["alarm_path"]).exists())
            saved = E.run_release(self.release_path, execute=True)
            path = Path(saved["alarm_path"])
            before = path.read_bytes()
            alarm = json.loads(before)
            self.assertEqual(alarm["expected_period_count"], 1)
            self.assertEqual(alarm["expected_candidate_slots"], 1)
            self.assertEqual(alarm["expected_event_count"], 1)
            self.assertEqual(alarm["returns_computed"], 0)
            self.assertNotIn("events", alarm)
            self.assertFalse(path.with_name("result.json").exists())
            self.assertEqual(alarm["cash_precision_preflight"]["alarms"][0]["raw_cash_div_tax"], "1")
            repeated = E.run_release(self.release_path, execute=True)
            self.assertTrue(repeated["reused_existing_alarm"])
            self.assertEqual(path.read_bytes(), before)
            alarm["cash_precision_preflight"]["alarms"][0]["raw_cash_div_tax"] = "changed"
            alarm.pop("alarm_sha256")
            alarm["alarm_sha256"] = canonical_sha256(alarm)
            path.write_text(json.dumps(alarm), encoding="utf-8")
            corrupted = path.read_bytes()
            with self.assertRaisesRegex(E.StudyContractError, "saved preflight alarm mismatch"):
                E.run_release(self.release_path, execute=True)
            self.assertEqual(path.read_bytes(), corrupted)

    def test_cash_precision_preflight_identity_failure_does_not_create_a_trusted_alarm(self):
        lineage = self.data["lineage"]
        self.data, self.rules, _ = cash_precision_fixture("1", "1.00001")
        self.data["lineage"] = lineage
        self.write_bound_inputs()
        self.release["input"]["file_sha256"] = "f" * 64
        self.write_release()
        with mock.patch.object(E, "_write_result_exclusive") as write, mock.patch.object(E, "run_study") as calculate:
            with self.assertRaisesRegex(E.StudyContractError, "file hash mismatch"):
                E.run_release(self.release_path, execute=True)
            write.assert_not_called()
            calculate.assert_not_called()
        self.assertFalse((self.cache / "event-studies").exists())

    def test_cash_precision_result_reuse_revalidates_audit_cap_and_warning_counts(self):
        lineage = self.data["lineage"]
        self.data, self.rules, _ = cash_precision_fixture()
        self.data["lineage"] = lineage
        self.write_bound_inputs()
        summary = E.run_release(self.release_path, execute=True)
        self.assertEqual(summary["status"], "COMPLETED")
        self.assertEqual(summary["cash_precision_summary"]["affected_event_count"], 1)
        path = Path(summary["result_path"])
        valid_bytes = path.read_bytes()
        valid = json.loads(valid_bytes)
        with mock.patch.object(E, "run_study", side_effect=AssertionError("must reuse precision result")):
            self.assertTrue(E.run_release(self.release_path, execute=True)["reused_existing_result"])
        self.assertEqual(path.read_bytes(), valid_bytes)
        for case in ("missing_ledger", "raw_value", "impact", "cumulative", "policy", "warnings", "tax_rate"):
            with self.subTest(case=case):
                result = copy.deepcopy(valid)
                event = result["events"][0]
                if case == "missing_ledger":
                    event["precision_adjustments"] = []
                    event["precision_cumulative_settlement_difference_cny"] = "0"
                elif case == "raw_value":
                    event["precision_adjustments"][0]["raw_cash_div_tax"] = "1.7008943"
                elif case == "impact":
                    event["precision_adjustments"][0]["conservative_settlement_impact_cny"] = "0"
                elif case == "cumulative":
                    event["precision_cumulative_settlement_difference_cny"] = "0"
                elif case == "policy":
                    event["precision_adjustments"][0]["policy"]["authorization_sha256"] = "e" * 64
                elif case == "tax_rate":
                    event["precision_adjustments"][0]["dividend_tax_rate"] = "0"
                    event["corporate_actions"][0]["dividend_tax_rate"] = "0"
                else:
                    result["cash_precision_audit"]["summary"]["affected_event_count"] = 999
                before = self.write_saved_fixture(path, result)
                with mock.patch.object(E, "run_study", side_effect=AssertionError("invalid audit must not replay")):
                    with self.assertRaises(E.StudyContractError):
                        E.run_release(self.release_path, execute=True)
                self.assertEqual(path.read_bytes(), before)

    def test_cash_precision_settlement_alarm_is_a_blocked_result_not_a_preflight_or_extra_fee(self):
        lineage = self.data["lineage"]
        self.data, self.rules, _ = cash_precision_fixture("1", "1.000001", shares=20000)
        self.data["lineage"] = lineage
        self.write_bound_inputs()
        result = E.run_release(self.release_path, execute=True)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["event_count"], 1)
        self.assertNotIn("horizon_summaries", result)
        self.assertEqual(result["cash_precision_summary"]["settlement_alarm_event_count"], 1)
        path = Path(result["result_path"])
        self.assertFalse(path.with_name("preflight-alarm.json").exists())
        stored = json.loads(path.read_bytes())
        self.assertEqual(stored["events"][0]["precision_alarm"]["code"], "CASH_PRECISION_CUMULATIVE_LIMIT_EXCEEDED")
        with mock.patch.object(E, "run_study", side_effect=AssertionError("blocked cap must not retry")):
            self.assertTrue(E.run_release(self.release_path, execute=True)["reused_existing_result"])

    def test_old_no_precision_result_cannot_be_reused_under_a_new_precision_policy(self):
        original = E.run_release(self.release_path, execute=True)
        original_path = Path(original["result_path"])
        original_bytes = original_path.read_bytes()
        self.rules["cash_precision_policy"] = cash_precision_policy()
        self.write_bound_inputs()
        new_path = E.validate_release(self.release_path)["result_path"]
        self.assertNotEqual(new_path, original_path)
        new_path.parent.mkdir(parents=True)
        new_path.write_bytes(original_bytes)  # Deliberately wrong checkpoint in this synthetic test directory.
        with mock.patch.object(E, "run_study", side_effect=AssertionError("do not replace wrong-policy result")):
            with self.assertRaisesRegex(E.StudyContractError, "saved result identity mismatch"):
                E.run_release(self.release_path, execute=True)
        self.assertEqual(original_path.read_bytes(), original_bytes)
        self.assertEqual(new_path.read_bytes(), original_bytes)

    def test_self_hashed_saved_point_result_requires_finite_returns_and_complete_denominators(self):
        summary = E.run_release(self.release_path, execute=True)
        path = Path(summary["result_path"])
        valid = json.loads(path.read_bytes())
        for case in ("missing_periods", "missing_period", "period_slots", "period_mean", "horizon_periods",
                     "horizon_mean", "frozen_slots", "frozen_periods", "missing_return", "nan", "infinity"):
            with self.subTest(case=case):
                saved = copy.deepcopy(valid)
                if case == "missing_periods":
                    saved.pop("period_horizon_summaries")
                elif case == "missing_period":
                    saved["period_horizon_summaries"] = []
                elif case == "period_slots":
                    saved["period_horizon_summaries"][0]["frozen_slot_count"] = 999
                elif case == "period_mean":
                    saved["period_horizon_summaries"][0]["means"]["net_return"] = "99"
                elif case == "horizon_periods":
                    saved["horizon_summaries"][0]["frozen_period_count"] = 999
                elif case == "horizon_mean":
                    saved["horizon_summaries"][0]["period_equal_weight_means"]["net_return"] = "99"
                elif case == "frozen_slots":
                    saved["frozen_candidate_slots"] = 999
                elif case == "frozen_periods":
                    saved["frozen_period_count"] = 999
                elif case == "missing_return":
                    saved["events"][0].pop("net_return")
                else:
                    saved["events"][0]["net_return"] = "NaN" if case == "nan" else "Infinity"
                before = self.write_saved_fixture(path, saved)
                with mock.patch.object(E, "run_study", side_effect=AssertionError("do not rerun prices")), \
                     mock.patch.object(E, "_event", side_effect=AssertionError("do not replay events")):
                    with self.assertRaises(E.StudyContractError):
                        E.run_release(self.release_path, execute=True)
                self.assertEqual(path.read_bytes(), before)

    def test_valid_pre_interval_point_summaries_can_still_be_reused_without_price_replay(self):
        summary = E.run_release(self.release_path, execute=True)
        path = Path(summary["result_path"])
        saved = json.loads(path.read_bytes())
        for key in ("period_horizon_summaries", "horizon_summaries"):
            for item in saved[key]:
                item.pop("scenario_means")
                item.pop("mean_intervals")
        before = self.write_saved_fixture(path, saved)
        with mock.patch.object(E, "run_study", side_effect=AssertionError("reuse the old point schema")), \
             mock.patch.object(E, "_event", side_effect=AssertionError("do not replay prices")):
            reused = E.run_release(self.release_path, execute=True)
            dry = E.run_release(self.release_path)
        self.assertTrue(reused["reused_existing_result"])
        self.assertFalse(reused["return_calculation_executed"])
        self.assertEqual(dry["status"], "DRY_RUN_VALIDATED")
        self.assertEqual(path.read_bytes(), before)

    def test_self_hashed_saved_interval_requires_both_complete_events_and_recomputed_aggregates(self):
        lineage = self.data["lineage"]
        self.data, self.rules, _ = fractional_fixture()
        self.data["lineage"] = lineage
        self.write_bound_inputs()
        summary = E.run_release(self.release_path, execute=True)
        path = Path(summary["result_path"])
        valid = json.loads(path.read_bytes())
        for case in ("missing_periods", "horizon_periods", "horizon_interval", "period_interval",
                     "event_interval", "missing_floor_return", "nonfinite_floor_return", "scenario_mean",
                     "invalid_scenario_status", "missing_scenario_blocker"):
            with self.subTest(case=case):
                saved = copy.deepcopy(valid)
                if case == "missing_periods":
                    saved.pop("period_horizon_summaries")
                elif case == "horizon_periods":
                    saved["horizon_summaries"][0]["frozen_period_count"] = 999
                elif case == "horizon_interval":
                    saved["horizon_summaries"][0]["mean_intervals"]["net_return"] = {"lower": "99", "upper": "100"}
                elif case == "period_interval":
                    saved["period_horizon_summaries"][0]["mean_intervals"]["net_return"] = {"lower": "99", "upper": "100"}
                elif case == "event_interval":
                    saved["events"][0]["return_intervals"]["net_return"] = {"lower": "99", "upper": "100"}
                elif case == "missing_floor_return":
                    saved["events"][0]["scenario_results"]["floor"].pop("net_return")
                elif case == "nonfinite_floor_return":
                    saved["events"][0]["scenario_results"]["floor"]["net_return"] = "NaN"
                elif case == "invalid_scenario_status":
                    saved["events"][0]["scenario_results"]["floor"]["status"] = []
                elif case == "missing_scenario_blocker":
                    broken = saved["events"][0]["scenario_results"]["floor"]
                    broken.update(status="BLOCKED", blocker={})
                    broken.update({key: None for key in E.RETURN_METRICS})
                else:
                    saved["horizon_summaries"][0]["scenario_means"]["floor"]["net_return"] = "99"
                before = self.write_saved_fixture(path, saved)
                with mock.patch.object(E, "run_study", side_effect=AssertionError("do not rerun prices")), \
                     mock.patch.object(E, "_event", side_effect=AssertionError("do not replay events")):
                    with self.assertRaises(E.StudyContractError):
                        E.run_release(self.release_path, execute=True)
                self.assertEqual(path.read_bytes(), before)

    def test_blocked_result_is_saved_without_selective_mean_stdout_and_not_retried(self):
        security(self.data)["daily"] = [item for item in security(self.data)["daily"] if item["trade_date"] != "20230823"]
        self.write_bound_inputs()
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = E.main(["--release", str(self.release_path), "--execute"])
        summary = json.loads(output.getvalue())
        self.assertEqual(exit_code, 2)
        self.assertEqual(summary["status"], "BLOCKED")
        self.assertNotIn("horizon_summaries", summary)
        self.assertNotIn("net_return", output.getvalue())
        path = Path(summary["result_path"])
        old = path.read_bytes()
        saved = json.loads(old)
        self.assertEqual(saved["event_count"], 1)
        self.assertEqual(saved["events"][0]["status"], "BLOCKED")
        with mock.patch.object(E, "run_study", side_effect=AssertionError("do not retry a failed release")):
            repeat = E.run_release(self.release_path, execute=True)
        self.assertTrue(repeat["reused_existing_result"])
        self.assertEqual(path.read_bytes(), old)

    def test_hash_damage_or_existing_result_damage_is_never_overwritten(self):
        self.release["expected_candidate_slots"] = 99  # Do not update release self-hash.
        self.release_path.write_text(json.dumps(self.release), encoding="utf-8")
        with self.assertRaisesRegex(E.StudyContractError, "release hash mismatch"):
            E.run_release(self.release_path, execute=True)
        self.prepare_release()
        self.protocol_path.write_text(json.dumps({**self.rules, "tampered": True}), encoding="utf-8")
        with self.assertRaisesRegex(E.StudyContractError, "file hash mismatch"):
            E.run_release(self.release_path, execute=True)
        self.prepare_release()
        self.release["input"]["input_sha256"] = "f" * 64
        self.write_release()
        with self.assertRaisesRegex(E.StudyContractError, "input canonical hash mismatch"):
            E.run_release(self.release_path, execute=True)
        self.prepare_release()
        self.release["protocol"]["protocol_sha256"] = "f" * 64
        self.write_release()
        with self.assertRaisesRegex(E.StudyContractError, "protocol canonical hash mismatch"):
            E.run_release(self.release_path, execute=True)
        self.prepare_release()
        complete = E.run_release(self.release_path, execute=True)
        path = Path(complete["result_path"])
        broken = json.loads(path.read_bytes())
        broken["status"] = "BLOCKED"
        path.write_text(json.dumps(broken), encoding="utf-8")
        before = path.read_bytes()
        with mock.patch.object(E, "run_study") as calculate:
            with self.assertRaisesRegex(E.StudyContractError, "saved result hash mismatch"):
                E.run_release(self.release_path, execute=True)
            calculate.assert_not_called()
        self.assertEqual(path.read_bytes(), before)

    def test_git_scope_or_purchase_boundary_failure_prevents_execution_and_output(self):
        for command, response in (("rev-parse", b"f" * 40), ("config", b"https://example.invalid/not-berkshire.git"),
                                  ("status", b" M tools/a_share_candidate_event_study.py\0"),
                                  ("diff", b"skills/quality-screen.md\0"), ("show", b"uncommitted replacement")):
            with self.subTest(command=command):
                def reply(root, *arguments):
                    return response if arguments[0] == command else self.git_output(root, *arguments)
                with mock.patch.object(E, "_git_output", side_effect=reply), mock.patch.object(E, "run_study") as calculate:
                    with self.assertRaises(E.StudyContractError):
                        E.run_release(self.release_path, execute=True)
                    calculate.assert_not_called()
                self.assertFalse((self.cache / "event-studies").exists())
        self.release["formal_purchase_enabled"] = True
        self.write_release()
        with self.assertRaisesRegex(E.StudyContractError, "purchase posture"):
            E.run_release(self.release_path, execute=True)
        self.prepare_release()
        self.data["lineage"]["asv3_strategy_used"] = True
        self.write_bound_inputs()
        with self.assertRaisesRegex(E.StudyContractError, "strategy boundary mismatch"):
            E.run_release(self.release_path, execute=True)

    def test_compression_limits_and_invalid_json_are_checked_before_calculation(self):
        with mock.patch.object(E, "MAX_COMPRESSED_BYTES", 1):
            with self.assertRaisesRegex(E.StudyContractError, "oversized artifact"):
                E._read_artifact(self.input_path)
        with mock.patch.object(E, "MAX_JSON_BYTES", 128):
            with self.assertRaisesRegex(E.StudyContractError, "decompressed artifact exceeds limit"):
                E._read_artifact(self.input_path)
        self.input_path.write_bytes(b"not-gzip")
        with self.assertRaisesRegex(E.StudyContractError, "invalid artifact encoding"):
            E._read_artifact(self.input_path)
        self.protocol_path.write_text('{"duplicate":1,"duplicate":2}', encoding="utf-8")
        with self.assertRaisesRegex(E.StudyContractError, "duplicate JSON key"):
            E._read_artifact(self.protocol_path)

    def test_trusted_execution_contract_error_is_saved_as_blocked_audit(self):
        with mock.patch.object(E, "run_study", side_effect=E.StudyContractError("synthetic validator error")):
            summary = E.run_release(self.release_path, execute=True)
        self.assertEqual(summary["status"], "BLOCKED")
        self.assertNotIn("horizon_summaries", summary)
        saved = json.loads(Path(summary["result_path"]).read_bytes())
        self.assertEqual(saved["event_count"], 0)
        self.assertEqual(saved["expected_event_count"], 1)
        self.assertIn("synthetic validator error", saved["execution_error"])


if __name__ == "__main__":
    unittest.main()
