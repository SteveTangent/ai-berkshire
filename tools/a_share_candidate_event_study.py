"""Independent, raw-price candidate events; never a portfolio or a selector.

``run_study(payload, protocol)`` is a pure, stdlib-only calculation. The caller
must verify the committed candidate/input release and the query receipts before
calling it. The pure function does not read files, fetch data, call models,
change candidate order, or reuse ASV3 strategy code. The strict CLI below reads
only a frozen release and defaults to validation without calculation or writes.
Monetary values and returns are decimal strings (fractions, not percentages).

Payload: ``periods`` contain ``as_of``, post-close ``freeze_at``, immutable
``candidate_output_sha256`` and the unchanged ordered Top30 ``candidates``.
The original candidate_rank is used; a rank alias must agree if also supplied.
``calendar_sessions`` is a frozen, sorted YYYYMMDD trading calendar.
``securities[symbol]`` contains raw Tushare ``daily``, ``stk_limit``,
``suspend_d`` and ``dividend`` rows plus successful ``query_coverage``. Date
coverage uses start_date/end_date; dividend requires complete_query=true.
Daily and suspension coverage must span the path, not just return endpoints.
``benchmark_daily`` contains raw index_daily rows for the declared benchmark.
Optional ``suspension_evidence`` may only explain a matching raw null type;
its complete canonical list must match the protocol's explicit approval hash.
Only temporary lookup rows are interpreted; provider records stay unchanged.

Protocol economic assumptions are deliberately explicit; see the synthetic
unit-test protocol for the small input contract. No defaults can enable exit
deferral. Dividend is cash_div_tax (pre-tax per-share cash), not cash_div.
Unknown actions, unapproved fractional shares, unknown bonus-share tax bases
or an unexplained raw pre_close adjustment block the event. Approved action
facts bind the complete raw row and independent source; reference-price facts
never determine holder entitlements. An explicitly scoped floor/ceil interval
is a settlement scenario range, not actual allocation or a confidence interval.
An optional, separately authorized cash_precision_policy permits only bounded
raw/issuer cash-dividend precision differences. Its cumulative settlement
budget is audited per event/scenario, never charged as another P&L cost.
"""
from __future__ import annotations

import argparse
import calendar
from collections import Counter
from datetime import date, datetime, time, timedelta
from decimal import Decimal, DecimalException, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, localcontext
import hashlib
import gzip
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any
import zlib


SCHEMA_VERSION = "AshareCandidateEventStudy.v1"
ZERO = Decimal("0")
ONE = Decimal("1")
CENT = Decimal("0.01")
RELEASE_SCHEMA = "AshareCandidateEventStudyRelease.v1"
FORK_REPOSITORY = "https://github.com/SteveTangent/ai-berkshire.git"
ACCEPTED_ORIGIN_URLS = {FORK_REPOSITORY, "git@github.com:SteveTangent/ai-berkshire.git"}
UPSTREAM_REPOSITORY = "https://github.com/xbtlin/ai-berkshire.git"
UPSTREAM_COMMIT = "58d09b1c825f3531ae3eace7d1216560511520b2"
CANDIDATE_OWNER_COMMIT = "7a7f85292bbc94c5b8e3c2e64cbcb52155b75154"
MEASUREMENT_CODE_FILES = {"tools/a_share_candidate_event_study.py", "tests/test_a_share_candidate_event_study.py"}
MAX_COMPRESSED_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 256 * 1024 * 1024
RETURN_METRICS = ("gross_return", "net_return", "benchmark_return", "gross_excess_return", "net_excess_return")
FRACTIONAL_SCENARIOS = ("floor", "ceil")


class StudyContractError(ValueError):
    """Malformed frozen protocol or candidate identity; no study is attempted."""


class OutcomeBlocked(ValueError):
    """A real event remains in the denominator, but cannot be valued safely."""

    def __init__(self, code: str, detail: str, *, audit: dict[str, Any] | None = None):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.audit = audit


def _need(condition: bool, code: str, detail: str) -> None:
    if not condition:
        raise OutcomeBlocked(code, detail)


def _number(value: Any, label: str, *, positive: bool = False) -> Decimal:
    try:
        if value is None or isinstance(value, bool):
            raise ValueError
        number = Decimal(str(value))
    except (ValueError, InvalidOperation):
        raise OutcomeBlocked("INVALID_NUMERIC_FIELD", label) from None
    _need(number.is_finite() and (number > 0 if positive else number >= 0),
          "INVALID_NUMERIC_FIELD", label)
    return number


def _day(value: Any, label: str) -> date:
    try:
        if not isinstance(value, str) or re.fullmatch(r"\d{8}", value) is None:
            raise ValueError
        return datetime.strptime(value, "%Y%m%d").date()
    except ValueError:
        raise OutcomeBlocked("INVALID_DATE", label) from None


def _sha(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _candidate_rank(candidate: dict[str, Any]) -> Any:
    return candidate.get("candidate_rank", candidate.get("rank"))


def _canonical_sha256(value: Any) -> str:
    try:
        encoded = json.dumps(value, ensure_ascii=True, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise OutcomeBlocked("INVALID_EVIDENCE_ENCODING", "canonical JSON required") from None
    return hashlib.sha256(encoded).hexdigest()


def _approved_suspension_rows(payload: dict[str, Any], protocol: dict[str, Any],
                              symbols: set[str]) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Apply only hash-authorized null-type facts to temporary row copies."""
    try:
        evidence = []
        for symbol, security in payload["securities"].items():
            if not isinstance(security, dict):
                continue  # Existing per-event validation owns missing security data.
            items = security.get("suspension_evidence", [])
            _need(isinstance(items, list), "INVALID_SUSPENSION_EVIDENCE", str(symbol))
            for item in items:
                _need(isinstance(item, dict), "INVALID_SUSPENSION_EVIDENCE", str(symbol))
                _need(symbol in symbols and item.get("ts_code") == symbol,
                      "EXTRANEOUS_SUSPENSION_EVIDENCE", str(symbol))
                _day(item.get("trade_date"), "suspension_evidence.trade_date")
                _need(isinstance(item.get("suspend_type"), str) and item["suspend_type"] in {"S", "R"}
                      and "suspend_timing" in item and _sha(item.get("raw_row_sha256"))
                      and _sha(item.get("source_sha256")),
                      "INVALID_SUSPENSION_EVIDENCE", str(symbol))
                evidence.append(item)
        ordered = sorted(evidence, key=lambda item: (item["ts_code"], item["trade_date"], item["raw_row_sha256"]))
        evidence_sha = _canonical_sha256(ordered)
        approved = protocol.get("approved_suspension_evidence_sha256")
        if evidence or approved is not None:
            _need(_sha(approved), "SUSPENSION_EVIDENCE_NOT_APPROVED", "explicit protocol SHA256 required")
            _need(approved == evidence_sha, "SUSPENSION_EVIDENCE_HASH_MISMATCH", "complete evidence list differs from approval")
        interpreted: dict[str, list[dict[str, Any]]] = {}
        seen = set()
        for item in ordered:
            symbol = item["ts_code"]
            target = (symbol, item["raw_row_sha256"])
            _need(target not in seen, "DUPLICATE_SUSPENSION_EVIDENCE", f"{symbol}:{item['trade_date']}")
            seen.add(target)
            rows = payload["securities"][symbol].get("suspend_d")
            _need(isinstance(rows, list), "UNMATCHED_SUSPENSION_EVIDENCE", symbol)
            matches = [(index, raw) for index, raw in enumerate(rows)
                       if isinstance(raw, dict) and _canonical_sha256(raw) == item["raw_row_sha256"]]
            _need(len(matches) == 1, "UNMATCHED_SUSPENSION_EVIDENCE", f"{symbol}:{item['trade_date']}")
            index, raw = matches[0]
            _need("suspend_type" in raw and raw["suspend_type"] is None,
                  "SUSPENSION_EVIDENCE_CANNOT_REPLACE_NON_NULL", f"{symbol}:{item['trade_date']}")
            _need(raw.get("ts_code") == symbol and raw.get("trade_date") == item["trade_date"]
                  and "suspend_timing" in raw
                  and _canonical_sha256(raw["suspend_timing"]) == _canonical_sha256(item["suspend_timing"]),
                  "SUSPENSION_EVIDENCE_RAW_MISMATCH", f"{symbol}:{item['trade_date']}")
            if symbol not in interpreted:
                interpreted[symbol] = list(rows)
            interpreted[symbol][index] = {**raw, "suspend_type": item["suspend_type"]}
        return interpreted, {
            "approved_sha256": approved, "applied_sha256": evidence_sha if evidence else None,
            "applied_row_count": len(evidence), "raw_inputs_unchanged": True,
            "scope": "temporary_event_study_indices_only",
        }
    except OutcomeBlocked as exc:
        raise StudyContractError(str(exc)) from None


def _approved_fact_list(payload: dict[str, Any], protocol: dict[str, Any], symbols: set[str],
                        key: str, order: tuple[str, ...]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Bind every supplied fact, including metadata; never authorize a subset."""
    evidence = []
    for symbol, security in payload["securities"].items():
        if not isinstance(security, dict):
            continue
        items = security.get(key, [])
        _need(isinstance(items, list), f"INVALID_{key.upper()}", str(symbol))
        for item in items:
            _need(isinstance(item, dict) and symbol in symbols and item.get("ts_code") == symbol,
                  f"EXTRANEOUS_{key.upper()}", str(symbol))
            _need(all(isinstance(item.get(field), str) for field in order) and _sha(item.get("source_sha256")),
                  f"INVALID_{key.upper()}", str(symbol))
            evidence.append(item)
    evidence.sort(key=lambda item: tuple(item[field] for field in order))
    digest = _canonical_sha256(evidence)
    approved = protocol.get(f"approved_{key}_sha256")
    if evidence or approved is not None:
        _need(_sha(approved), f"{key.upper()}_NOT_APPROVED", "explicit protocol SHA256 required")
        _need(approved == digest, f"{key.upper()}_HASH_MISMATCH", "complete evidence list differs from approval")
    return evidence, {"approved_sha256": approved, "applied_sha256": digest if evidence else None,
                      "applied_row_count": len(evidence), "raw_inputs_unchanged": True,
                      "scope": "outcome_measurement_only_never_candidate_input"}


def _cash_precision_policy(protocol: dict[str, Any]) -> dict[str, Any] | None:
    if "cash_precision_policy" not in protocol:
        return None
    policy = protocol["cash_precision_policy"]
    _need(isinstance(policy, dict), "INVALID_CASH_PRECISION_POLICY", "policy object required")
    constants = {"schema_version": "CashDividendPrecisionPolicy.v1", "field": "cash_div_tax",
                 "relative_denominator": "max_absolute_raw_and_issuer", "canonical_value": "issuer_disclosed"}
    _need(all(policy.get(key) == value for key, value in constants.items())
          and policy.get("reject_zero_nonzero_change") is True and policy.get("outcome_only") is True
          and _sha(policy.get("authorization_sha256")), "INVALID_CASH_PRECISION_POLICY", "scope or authorization mismatch")
    for key in ("max_absolute_per_share", "max_relative_difference", "max_cumulative_settlement_difference_cny"):
        _number(policy.get(key), key)
    _need(_number(policy["max_relative_difference"], "max_relative_difference") < ONE,
          "INVALID_CASH_PRECISION_POLICY", "relative threshold must be a fraction below one")
    return policy


def _cash_precision_decision(raw: dict[str, Any], issuer: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any] | None:
    """Issuer precision is considered only after whole raw/source facts are bound."""
    audit = {"ts_code": issuer["ts_code"], "ex_date": issuer["ex_date"],
             "raw_row_sha256": issuer["raw_row_sha256"], "source_sha256": issuer["source_sha256"],
             "raw_cash_div_tax": raw.get("cash_div_tax"), "issuer_cash_div_tax": issuer.get("cash_div_tax"),
             "absolute_per_share_difference": None, "relative_difference": None, "policy": policy,
             "status": "BLOCKED", "reason": None,
             "scope": "actual_holder_cash_only_reference_unchanged_without_separate_evidence"}
    try:
        raw_value = _number(raw.get("cash_div_tax"), "raw.cash_div_tax")
        issuer_value = _number(issuer.get("cash_div_tax"), "issuer.cash_div_tax")
    except OutcomeBlocked:
        audit["reason"] = "CASH_PRECISION_INVALID_OR_MISSING_VALUE"
        return audit
    if raw_value == issuer_value:
        return None
    with localcontext() as context:
        context.prec = 34
        absolute = abs(raw_value - issuer_value)
        denominator = max(raw_value, issuer_value)
        relative = absolute / denominator
        audit.update(absolute_per_share_difference=_text(absolute), relative_difference=_text(relative))
        if raw_value == 0 or issuer_value == 0:
            audit["reason"] = "CASH_PRECISION_ZERO_NONZERO_CHANGE"
        elif absolute > _number(policy["max_absolute_per_share"], "max_absolute_per_share"):
            audit["reason"] = "CASH_PRECISION_ABSOLUTE_LIMIT_EXCEEDED"
        elif absolute > _number(policy["max_relative_difference"], "max_relative_difference") * denominator:
            audit["reason"] = "CASH_PRECISION_RELATIVE_LIMIT_EXCEEDED"
        else:
            audit.update(status="ACCEPTED", reason="CASH_PRECISION_ISSUER_VALUE_ACCEPTED")
    return audit


def _reference_null_applicability(item: dict[str, Any]) -> dict[str, Any] | None:
    keys = ("reference_cash_div_tax", "reference_stk_div")
    if not any(key in item and item[key] is None for key in keys):
        return None
    detail = f"{item.get('ts_code')}:{item.get('ex_date')}"
    _need(all(key in item and item[key] is None for key in keys)
          and item.get("reference_basis") == "NOT_APPLICABLE_ANNOUNCEMENT_EXPLICITLY_NON_DIFFERENTIAL",
          "REFERENCE_NULL_NOT_APPLICABLE_UNPROVEN", f"{detail}:paired nulls and explicit non-differential basis required")
    field_evidence = item.get("field_evidence")
    evidence = field_evidence.get("reference_basis") if isinstance(field_evidence, dict) else None
    _need(isinstance(evidence, dict), "REFERENCE_NULL_NOT_APPLICABLE_UNPROVEN", f"{detail}:reference basis evidence missing")
    assert isinstance(evidence, dict)
    pages, basis = evidence.get("pages"), evidence.get("basis")
    _need(_sha(item.get("source_sha256")) and evidence.get("source_sha256") == item["source_sha256"]
          and isinstance(pages, list) and bool(pages) and all(type(page) is int and page > 0 for page in pages)
          and isinstance(basis, str) and bool(basis.strip()) and evidence.get("method") == "original_announcement_reading",
          "REFERENCE_NULL_NOT_APPLICABLE_UNPROVEN", f"{detail}:same-source announcement, pages, basis and method required")
    return {"status": item["reference_basis"], "calculation_source": "raw_actual_cash_and_stock_distribution",
            "issuer_reference_cash_div_tax": None, "issuer_reference_stk_div": None, "evidence": evidence}


def _approved_action_facts(payload: dict[str, Any], protocol: dict[str, Any], symbols: set[str]
                           ) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, Any]]:
    try:
        evidence, audit = _approved_fact_list(payload, protocol, symbols, "corporate_action_evidence",
                                             ("ts_code", "ex_date", "raw_row_sha256"))
        policy = _cash_precision_policy(protocol)
        precision: dict[str, Any] = {"policy": policy, "precision_adjustments": [], "alarms": []}
        if policy is not None:
            audit["cash_precision_preflight"] = precision
        facts: dict[str, dict[str, dict[str, Any]]] = {}
        seen_dates = set()
        for item in evidence:
            symbol, ex_day, digest = item["ts_code"], item["ex_date"], item["raw_row_sha256"]
            _day(ex_day, "corporate_action_evidence.ex_date")
            _need(_sha(digest), "INVALID_CORPORATE_ACTION_EVIDENCE", f"{symbol}:{ex_day}")
            _need((symbol, ex_day) not in seen_dates, "DUPLICATE_CORPORATE_ACTION_EVIDENCE", f"{symbol}:{ex_day}")
            seen_dates.add((symbol, ex_day))
            rows = payload["securities"][symbol].get("dividend")
            _need(isinstance(rows, list), "UNMATCHED_CORPORATE_ACTION_EVIDENCE", symbol)
            matches = [raw for raw in rows if isinstance(raw, dict) and _canonical_sha256(raw) == digest]
            _need(len(matches) == 1, "UNMATCHED_CORPORATE_ACTION_EVIDENCE", f"{symbol}:{ex_day}")
            raw = matches[0]
            _need(raw.get("ts_code") == symbol and raw.get("ex_date") == ex_day and raw.get("div_proc") == "实施",
                  "CORPORATE_ACTION_EVIDENCE_RAW_MISMATCH", f"{symbol}:{ex_day}")
            decision = _cash_precision_decision(raw, item, policy) if policy is not None else None
            if decision:
                precision["precision_adjustments" if decision["status"] == "ACCEPTED" else "alarms"].append(decision)
            values = {key: _number(item.get(key), f"action evidence:{key}")
                      for key in ("stk_div", "stk_bo_rate", "stk_co_rate")}
            if decision is None:
                values["cash_div_tax"] = _number(item.get("cash_div_tax"), "action evidence:cash_div_tax")
            _need(abs(values["stk_div"] - values["stk_bo_rate"] - values["stk_co_rate"]) <= Decimal("0.000000001"),
                  "STOCK_DIVIDEND_COMPONENT_MISMATCH", f"{symbol}:{ex_day}")
            for key, value in values.items():
                _need(key in raw, "CORPORATE_ACTION_EVIDENCE_RAW_MISMATCH", f"{symbol}:{ex_day}:{key}")
                if key in {"stk_bo_rate", "stk_co_rate"} and raw[key] is None:
                    # A zero total retains non-applicable nulls; positive totals need this exact proof.
                    _need(values["stk_div"] > 0 or value == 0,
                          "CORPORATE_ACTION_EVIDENCE_RAW_MISMATCH", f"{symbol}:{ex_day}:{key}")
                else:
                    _need(_number(raw[key], f"raw:{key}") == value,
                          "CORPORATE_ACTION_EVIDENCE_RAW_MISMATCH", f"{symbol}:{ex_day}:{key}")
            if _reference_null_applicability(item) is None:
                for key in ("reference_cash_div_tax", "reference_stk_div"):
                    if key in item:
                        _number(item[key], f"action evidence:{key}")
            if "bonus_share_taxable_value_per_share" in item:
                _number(item["bonus_share_taxable_value_per_share"], "bonus_share_taxable_value_per_share", positive=True)
            for key in ("share_premium_capital_reserve_non_taxable", "holding_period_inherits_original"):
                _need(key not in item or type(item[key]) is bool, "INVALID_CORPORATE_ACTION_EVIDENCE", key)
            lot_policy_keys = {
                "new_share_holding_period_basis", "new_share_acquisition_date",
                "holding_period_policy_source_sha256",
            }
            if lot_policy_keys.intersection(item):
                _need(lot_policy_keys.issubset(item)
                      and item["new_share_holding_period_basis"]
                          == "each_acquired_share_lot_from_acquisition_date_to_day_before_transfer"
                      and item["new_share_acquisition_date"] == raw.get("div_listdate")
                      and _sha(item["holding_period_policy_source_sha256"])
                      and values["stk_div"] > 0
                      and "holding_period_inherits_original" not in item,
                      "INVALID_NEW_SHARE_HOLDING_PERIOD_EVIDENCE", f"{symbol}:{ex_day}")
                _day(item["new_share_acquisition_date"], "new_share_acquisition_date")
            facts.setdefault(symbol, {})[digest] = {**item, "_cash_precision_adjustment": decision} if decision and decision["status"] == "ACCEPTED" else item
        return facts, audit
    except OutcomeBlocked as exc:
        raise StudyContractError(str(exc)) from None


def _approved_missing_suspension_rows(payload: dict[str, Any], protocol: dict[str, Any], symbols: set[str],
                                      interpreted: dict[str, list[dict[str, Any]]]
                                      ) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    try:
        evidence, audit = _approved_fact_list(payload, protocol, symbols, "missing_suspension_evidence",
                                             ("ts_code", "trade_date", "provider_response_sha256"))
        result = {symbol: list(rows) for symbol, rows in interpreted.items()}
        seen = set()
        for item in evidence:
            symbol, day = item["ts_code"], item["trade_date"]
            _day(day, "missing_suspension_evidence.trade_date")
            _need(item.get("suspend_type") == "S" and "suspend_timing" in item and item["suspend_timing"] is None
                  and item.get("absence_verified") is True and _sha(item.get("provider_response_sha256")),
                  "INVALID_MISSING_SUSPENSION_EVIDENCE", f"{symbol}:{day}")
            _need((symbol, day) not in seen, "DUPLICATE_MISSING_SUSPENSION_EVIDENCE", f"{symbol}:{day}")
            seen.add((symbol, day))
            security = payload["securities"][symbol]
            rows = security.get("suspend_d")
            _need(isinstance(rows, list) and all(isinstance(raw, dict) and raw.get("trade_date") != day for raw in rows),
                  "MISSING_SUSPENSION_EVIDENCE_NOT_ABSENT", f"{symbol}:{day}")
            _coverage(security, "suspend_d", day)
            result.setdefault(symbol, list(rows)).append({"ts_code": symbol, "trade_date": day,
                                                         "suspend_type": "S", "suspend_timing": None})
        return result, audit
    except OutcomeBlocked as exc:
        raise StudyContractError(str(exc)) from None


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _dividend_taxes(cash_gross: Decimal, bonus_taxable_notional: Decimal, tax_rate: Decimal) -> tuple[Decimal, Decimal]:
    """The existing cash/bonus cent-rounding rule, shared with precision audit."""
    return _money(cash_gross * tax_rate), _money(bonus_taxable_notional * tax_rate)


def _cash_precision_impact(adjustment: dict[str, Any], shares: Decimal, tax_rate: Decimal,
                            bonus_taxable_notional: Decimal, cumulative: Decimal) -> dict[str, Any]:
    with localcontext() as context:
        context.prec = 34
        raw_gross = shares * _number(adjustment["raw_cash_div_tax"], "raw_cash_div_tax")
        issuer_gross = shares * _number(adjustment["issuer_cash_div_tax"], "issuer_cash_div_tax")
        raw_rounded, issuer_rounded = _money(raw_gross), _money(issuer_gross)
        raw_cash_tax, raw_bonus_tax = _dividend_taxes(raw_rounded, bonus_taxable_notional, tax_rate)
        issuer_cash_tax, issuer_bonus_tax = _dividend_taxes(issuer_rounded, bonus_taxable_notional, tax_rate)
        raw_total_tax, issuer_total_tax = raw_cash_tax + raw_bonus_tax, issuer_cash_tax + issuer_bonus_tax
        impact = max(abs(issuer_gross - raw_gross), abs(issuer_rounded - raw_rounded)) + abs(issuer_total_tax - raw_total_tax)
        cumulative += impact
        cap = _number(adjustment["policy"]["max_cumulative_settlement_difference_cny"], "cash precision cumulative cap")
        return {**adjustment, "entitled_shares": _text(shares), "dividend_tax_rate": _text(tax_rate),
                "unchanged_bonus_taxable_notional_cny": _text(bonus_taxable_notional),
                "raw_unrounded_gross_cny": _text(raw_gross), "issuer_unrounded_gross_cny": _text(issuer_gross),
                "raw_rounded_gross_cny": _text(raw_rounded), "issuer_rounded_gross_cny": _text(issuer_rounded),
                "raw_cash_tax_cny": _text(raw_cash_tax), "issuer_cash_tax_cny": _text(issuer_cash_tax),
                "raw_bonus_tax_cny": _text(raw_bonus_tax), "issuer_bonus_tax_cny": _text(issuer_bonus_tax),
                "raw_total_dividend_tax_cny": _text(raw_total_tax), "issuer_total_dividend_tax_cny": _text(issuer_total_tax),
                "conservative_settlement_impact_cny": _text(impact), "cumulative_settlement_impact_cny": _text(cumulative),
                "settlement_status": "BLOCKED" if cumulative > cap else "ACCEPTED"}


def _cash_precision_settlement_alarm(record: dict[str, Any]) -> dict[str, Any]:
    return {"code": "CASH_PRECISION_CUMULATIVE_LIMIT_EXCEEDED", "ts_code": record["ts_code"],
            "ex_date": record["ex_date"], "cumulative_settlement_impact_cny": record["cumulative_settlement_impact_cny"],
            "limit_cny": record["policy"]["max_cumulative_settlement_difference_cny"],
            "raw_row_sha256": record["raw_row_sha256"], "source_sha256": record["source_sha256"]}


def _text(value: Decimal) -> str:
    return format(value, "f")


def _coverage(security: dict[str, Any], api: str, day: str) -> None:
    all_coverage = security.get("query_coverage")
    _need(isinstance(all_coverage, dict), "QUERY_COVERAGE_MISSING", api)
    assert isinstance(all_coverage, dict)
    coverage = all_coverage.get(api, {})
    _need(isinstance(coverage, dict), "QUERY_COVERAGE_MISSING", api)
    if api == "dividend":
        _need(coverage.get("complete_query") is True,
              "DIVIDEND_QUERY_INCOMPLETE", "a missing row is not proof of no action")
    else:
        _day(coverage.get("start_date"), f"{api}.coverage.start_date")
        _day(coverage.get("end_date"), f"{api}.coverage.end_date")
        _need(coverage["start_date"] <= day <= coverage["end_date"]
              and coverage.get("complete_query", True) is True,
              "QUERY_COVERAGE_MISSING", f"{api}:{day}")


def _index(rows: Any, symbol: str, api: str, *, multiple: bool = False) -> dict[str, Any]:
    _need(isinstance(rows, list), "RAW_ROWS_MISSING", f"{symbol}:{api}")
    result: dict[str, Any] = {}
    for row in rows:
        _need(isinstance(row, dict) and row.get("ts_code") == symbol,
              "RAW_SYMBOL_MISMATCH", f"{symbol}:{api}")
        day = row.get("trade_date")
        _day(day, f"{symbol}:{api}.trade_date")
        assert isinstance(day, str)
        if multiple:
            result.setdefault(day, []).append(row)
        else:
            _need(day not in result, "DUPLICATE_RAW_DAY", f"{symbol}:{api}:{day}")
            result[day] = row
    return result


def _suspension(rows: list[dict[str, Any]], day: str) -> tuple[bool, bool]:
    """Return (opening suspended, whole day suspended); null timing means full day."""
    opening = full_day = False
    has_full_resumption = has_suspension = False
    for row in rows:
        kind = row.get("suspend_type")
        _need(isinstance(kind, str) and kind in {"S", "R"}, "UNKNOWN_SUSPENSION_TYPE", f"{day}:{kind}")
        timing = row.get("suspend_timing")
        if kind == "R":
            _need(timing is None or timing == "", "INTRADAY_RESUMPTION_UNSUPPORTED", f"{day}:{timing}")
            has_full_resumption = True
            continue
        has_suspension = True
        if timing is None or timing == "":
            opening = full_day = True
            continue
        _need(isinstance(timing, str), "INVALID_SUSPENSION_TIMING", day)
        for interval in re.split(r"[,;，；]", timing):
            match = re.fullmatch(r"\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*-\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*", interval)
            _need(match is not None, "INVALID_SUSPENSION_TIMING", f"{day}:{timing}")
            assert match is not None
            try:
                left_parts, right_parts = [int(x) for x in match[1].split(":")], [int(x) for x in match[2].split(":")]
                left = time(left_parts[0], left_parts[1], left_parts[2] if len(left_parts) == 3 else 0)
                right = time(right_parts[0], right_parts[1], right_parts[2] if len(right_parts) == 3 else 0)
            except ValueError:
                raise OutcomeBlocked("INVALID_SUSPENSION_TIMING", f"{day}:{timing}") from None
            _need(left < right, "INVALID_SUSPENSION_TIMING", f"{day}:{timing}")
            opening |= left <= time(9, 30) < right
            full_day |= left <= time(9, 30) and right >= time(15)
    _need(not (has_suspension and has_full_resumption), "CONFLICTING_SUSPENSION_RECORDS", day)
    return opening, full_day


def _bar(row: Any, day: str) -> dict[str, Decimal]:
    _need(isinstance(row, dict), "DAILY_PATH_INCOMPLETE", day)
    for key in ("adjustflag", "adjustment", "price_basis"):
        if key in row:
            _need(str(row[key]).lower() in {"3", "raw", "unadjusted", "raw_unadjusted"},
                  "ADJUSTED_PRICE_NOT_EXECUTABLE", f"{day}:{key}")
    values = {key: _number(row.get(key), f"{day}:daily.{key}", positive=True)
              for key in ("open", "high", "low", "close", "pre_close", "vol")}
    _need(values["low"] <= values["open"] <= values["high"]
          and values["low"] <= values["close"] <= values["high"],
          "INVALID_OHLC", day)
    return values


def _open(security: dict[str, Any], indexed: dict[str, Any], day: str,
          side: str, tick: Decimal) -> tuple[Decimal | None, str | None]:
    _coverage(security, "daily", day)
    _coverage(security, "suspend_d", day)
    suspended, full_day = _suspension(indexed["suspend_d"].get(day, []), day)
    raw = indexed["daily"].get(day)
    if full_day and raw is not None:
        _need(_number(raw.get("vol"), f"{day}:daily.vol") == 0,
              "SUSPENSION_PRICE_CONFLICT", day)
    if suspended:
        return None, "OPEN_SUSPENDED"
    if raw is not None and _number(raw.get("vol"), f"{day}:daily.vol") == 0:
        return None, "ZERO_VOLUME"
    bar = _bar(raw, day)
    _coverage(security, "stk_limit", day)
    limits = indexed["stk_limit"].get(day)
    _need(isinstance(limits, dict), "LIMIT_ROW_MISSING", day)
    upper = _number(limits.get("up_limit"), f"{day}:up_limit", positive=True)
    lower = _number(limits.get("down_limit"), f"{day}:down_limit", positive=True)
    _need(lower < upper, "INVALID_PRICE_LIMITS", day)
    _need(lower - tick < bar["open"] < upper + tick,
          "OPEN_OUTSIDE_PRICE_LIMITS", day)
    if side == "BUY" and bar["open"] >= upper:
        return None, "OPEN_AT_UP_LIMIT"
    if side == "SELL" and bar["open"] <= lower:
        return None, "OPEN_AT_DOWN_LIMIT"
    return bar["open"], None


def _check_reported_volume(indexed: dict[str, Any], day: str, shares: Decimal, side: str) -> None:
    # Tushare daily.vol is in hands (100 shares); this is a necessary bound,
    # not a claim that the whole day's liquidity was available at the open.
    available_shares = _number(indexed["daily"][day].get("vol"), f"{day}:daily.vol", positive=True) * Decimal("100")
    _need(available_shares >= shares, "INSUFFICIENT_REPORTED_DAILY_VOLUME",
          f"{day}:{side}:available_shares={available_shares};required_shares={shares}")


def _non_implemented_dividend_policy(protocol: dict[str, Any]) -> dict[str, Any] | None:
    if "non_implemented_dividend_policy" not in protocol:
        return None
    policy = protocol["non_implemented_dividend_policy"]
    code = "INVALID_NON_IMPLEMENTED_DIVIDEND_POLICY"
    _need(isinstance(policy, dict) and set(policy) == {
        "schema_version", "allowed_stages", "required_null_fields", "action", "authorization_sha256"}, code, "exact policy fields required")
    assert isinstance(policy, dict)
    _need(policy.get("schema_version") == "NonImplementedDividendPolicy.v1"
          and policy.get("action") == "audit_only_do_not_accrue" and _sha(policy.get("authorization_sha256")), code, "schema/action/authorization")
    stages, fields = policy.get("allowed_stages"), policy.get("required_null_fields")
    _need(isinstance(stages, list) and bool(stages) and all(isinstance(stage, str) for stage in stages)
          and len(stages) == len(set(stages)) and set(stages) <= {"预披露", "股东提议", "停止实施", "未通过"}, code, "allowed_stages")
    _need(isinstance(fields, list) and all(isinstance(field, str) for field in fields) and len(fields) == 5
          and set(fields) == {"imp_ann_date", "record_date", "ex_date", "pay_date", "div_listdate"}, code, "required_null_fields")
    return policy


def _non_implemented_dividend_row(raw: dict[str, Any], policy: dict[str, Any] | None) -> dict[str, Any] | None:
    if policy is None or raw.get("div_proc") not in policy["allowed_stages"]:
        return None
    fields = policy["required_null_fields"]
    missing = [field for field in fields if field not in raw]
    non_null = [field for field in fields if field in raw and raw[field] is not None]
    return {"ts_code": raw.get("ts_code"), "div_proc": raw["div_proc"], "raw_row_sha256": _canonical_sha256(raw),
            "disposition": "BLOCKED" if missing or non_null else "AUDIT_ONLY_NO_ACCRUAL",
            "missing_fields": missing, "non_null_fields": non_null,
            "implementation_fields": {field: raw[field] for field in fields if field in raw}}


def _non_implemented_dividend_audit(payload: dict[str, Any], policy: dict[str, Any] | None,
                                  symbols: set[str]) -> dict[str, Any] | None:
    if policy is None:
        return None
    records, source_count = {}, 0
    for symbol in sorted(symbols):
        security = payload["securities"].get(symbol)
        rows = security.get("dividend") if isinstance(security, dict) else None
        for raw in rows if isinstance(rows, list) else []:
            if isinstance(raw, dict) and raw.get("ts_code") == symbol:
                record = _non_implemented_dividend_row(raw, policy)
                if record is not None:
                    source_count += 1
                    records[(symbol, record["raw_row_sha256"])] = record
    ordered = [records[key] for key in sorted(records)]
    return {"policy": policy, "policy_sha256": _canonical_sha256(policy), "raw_inputs_unchanged": True,
            "source_row_count": source_count, "distinct_row_count": len(ordered),
            "disposition_counts": dict(sorted(Counter(row["disposition"] for row in ordered).items())),
            "counting_basis": "distinct input (symbol, raw_row_sha256), not event or horizon occurrences", "rows": ordered}


def _pre_entry_share_gift_policy(protocol: dict[str, Any]) -> dict[str, Any] | None:
    if "pre_entry_share_gift_policy" not in protocol:
        return None
    policy = protocol["pre_entry_share_gift_policy"]
    code = "INVALID_PRE_ENTRY_SHARE_GIFT_POLICY"
    _need(isinstance(policy, dict) and set(policy) == {
        "schema_version", "approved_by", "outcome_only", "authorization_sha256", "approved_events"}, code, "exact policy fields required")
    assert isinstance(policy, dict)
    _need(policy.get("schema_version") == "PreEntryCompletedShareholderGiftPolicy.v1"
          and policy.get("approved_by") == "user" and policy.get("outcome_only") is True
          and _sha(policy.get("authorization_sha256")), code, "schema/approval/outcome scope")
    records = policy.get("approved_events")
    _need(isinstance(records, list) and bool(records), code, "explicit approved events required")
    assert isinstance(records, list)
    identities = []
    for record in records:
        _need(isinstance(record, dict) and set(record) == {
            "ts_code", "raw_row_sha256", "record_date", "completed_date", "source_publication_date",
            "source_document_sha256", "source_url", "action_type", "total_share_capital_unchanged"}, code, "exact event fields required")
        _need(isinstance(record.get("ts_code"), str)
              and re.fullmatch(r"(?:60\d{4}\.SH|00\d{4}\.SZ)", record["ts_code"]) is not None
              and _sha(record.get("raw_row_sha256")) and _sha(record.get("source_document_sha256"))
              and isinstance(record.get("source_url"), str)
              and re.fullmatch(r"https?://[^/\s]+/\S+", record["source_url"]) is not None
              and record.get("action_type") == "shareholder_performance_compensation_gift"
              and record.get("total_share_capital_unchanged") is True, code, "event identity/source/type")
        for key in ("record_date", "completed_date", "source_publication_date"):
            _day(record.get(key), f"pre_entry_share_gift_policy.{key}")
        _need(record["completed_date"] >= record["record_date"], code, "completion precedes registration")
        identities.append((record["ts_code"], record["raw_row_sha256"]))
    _need(len(identities) == len(set(identities)), code, "duplicate approved event")
    return policy


def _pre_entry_share_gift_row(raw: dict[str, Any], symbol: str, entry: str,
                             policy: dict[str, Any] | None) -> dict[str, Any] | None:
    """Classify only explicitly evidenced gifts fully completed before acquisition."""
    if policy is None or raw.get("ts_code") != symbol:
        return None
    proof = next((item for item in policy["approved_events"]
                  if item["ts_code"] == symbol and item["raw_row_sha256"] == _canonical_sha256(raw)), None)
    if proof is None or raw.get("div_proc") != "实施" or raw.get("record_date") != proof["record_date"]:
        return None
    try:
        if _number(raw.get("cash_div_tax"), "gift.cash_div_tax") != 0:
            return None
        _number(raw.get("stk_div"), "gift.stk_div", positive=True)
        if any(proof[key] >= entry for key in ("record_date", "completed_date", "source_publication_date")):
            return None
        listed = raw.get("div_listdate")
        if listed is not None:
            _day(listed, "gift.div_listdate")
            if not proof["completed_date"] <= listed < entry:
                return None
        # A conflicting explicit ex-date is never hidden by a missing-ex-date repair.
        if raw.get("ex_date") is not None:
            _day(raw["ex_date"], "gift.ex_date")
            if raw["ex_date"] >= entry:
                return None
    except OutcomeBlocked:
        return None  # Inapplicable/conflicting rows keep the original action validation.
    return {**proof, "div_listdate": listed, "disposition": "eligible_outside_holding_period"}


def _pre_entry_share_gift_audit(payload: dict[str, Any], protocol: dict[str, Any]) -> dict[str, Any] | None:
    policy = _pre_entry_share_gift_policy(protocol)
    if policy is None:
        return None
    sessions, rows = payload["calendar_sessions"], []
    for period in payload["periods"]:
        entry_index = sessions.index(period["as_of"]) + 1
        if entry_index >= len(sessions):
            continue
        entry = sessions[entry_index]
        for candidate in period["candidates"]:
            symbol = candidate["symbol"]
            security = payload["securities"].get(symbol)
            raw_rows = security.get("dividend") if isinstance(security, dict) else None
            for index, raw in enumerate(raw_rows if isinstance(raw_rows, list) else []):
                eligible = _pre_entry_share_gift_row(raw, symbol, entry, policy) if isinstance(raw, dict) else None
                if eligible is not None:
                    rows.append({"as_of": period["as_of"], "candidate_rank": _candidate_rank(candidate),
                                 "planned_entry_date": entry, "raw_row_index": index, **eligible})
    return {"policy_sha256": _canonical_sha256(policy), "authorization_sha256": policy["authorization_sha256"],
            "raw_inputs_unchanged": True, "eligible_period_candidate_raw_row_count": len(rows),
            "counting_basis": "period/candidate/raw row; eligibility only, not proof that an entry filled or _actions ran",
            "rows": rows}


def _actions(security: dict[str, Any], symbol: str, entry: str, exit_day: str,
             approved_facts: dict[str, dict[str, Any]],
             non_implemented_policy: dict[str, Any] | None = None,
             pre_entry_share_gift_policy: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    _coverage(security, "dividend", entry)
    rows = security.get("dividend")
    _need(isinstance(rows, list), "DIVIDEND_ROWS_MISSING", symbol)
    assert isinstance(rows, list)
    by_ex: dict[str, dict[str, Any]] = {}
    for raw in rows:
        _need(isinstance(raw, dict) and raw.get("ts_code") == symbol,
              "RAW_SYMBOL_MISMATCH", f"{symbol}:dividend")
        stage = raw.get("div_proc")
        if isinstance(stage, str) and stage in {"预案", "股东大会通过", "董事会预案", "取消", "不分配"}:
            continue
        non_implemented = _non_implemented_dividend_row(raw, non_implemented_policy)
        if non_implemented is not None:
            _need(non_implemented["disposition"] == "AUDIT_ONLY_NO_ACCRUAL", "NON_IMPLEMENTED_DIVIDEND_CONFLICT",
                  json.dumps(non_implemented, sort_keys=True))
            continue
        if _pre_entry_share_gift_row(raw, symbol, entry, pre_entry_share_gift_policy) is not None:
            continue
        record, ex_day = raw.get("record_date"), raw.get("ex_date")
        # Future/old dated actions cannot change an already closed event.
        if record and ex_day:
            _day(record, "dividend.record_date")
            _day(ex_day, "dividend.ex_date")
            if not (entry <= record < exit_day or entry <= ex_day <= exit_day):
                continue
        elif raw.get("ann_date") and _day(raw["ann_date"], "dividend.ann_date") > _day(exit_day, "exit"):
            continue
        _need(raw.get("div_proc") == "实施", "UNKNOWN_DIVIDEND_IMPLEMENTATION", symbol)
        _day(record, "dividend.record_date")
        _day(ex_day, "dividend.ex_date")
        assert isinstance(record, str) and isinstance(ex_day, str)
        _need(record < ex_day, "INVALID_CORPORATE_ACTION_DATES", symbol)
        proof = approved_facts.get(_canonical_sha256(raw), {})
        values: dict[str, Any] = {key: _number(raw.get(key), f"{symbol}:{ex_day}:{key}")
                                  for key in ("cash_div_tax", "stk_div")}
        raw_cash = values["cash_div_tax"]
        precision_adjustment = proof.get("_cash_precision_adjustment")
        if precision_adjustment:
            values["cash_div_tax"] = _number(proof["cash_div_tax"], "issuer.cash_div_tax")
        not_applicable_components = []
        for key in ("stk_bo_rate", "stk_co_rate"):
            _need(key in raw, "INVALID_NUMERIC_FIELD", f"{symbol}:{ex_day}:{key}")
            if values["stk_div"] == 0 and raw[key] is None:
                values[key] = None  # No stock action exists; preserve the source null.
                not_applicable_components.append(key)
            else:
                source_value = proof[key] if raw[key] is None and proof else raw[key]
                values[key] = _number(source_value, f"{symbol}:{ex_day}:{key}")
                _need(values["stk_div"] != 0 or values[key] == 0,
                      "STOCK_DIVIDEND_COMPONENT_MISMATCH", f"{symbol}:{ex_day}")
        if values["stk_div"] > 0:
            _need(abs(values["stk_div"] - values["stk_bo_rate"] - values["stk_co_rate"]) <= Decimal("0.000000001"),
                  "STOCK_DIVIDEND_COMPONENT_MISMATCH", f"{symbol}:{ex_day}")
        pay_day, list_day = raw.get("pay_date"), raw.get("div_listdate")
        if values["cash_div_tax"] > 0:
            _day(pay_day, "dividend.pay_date")
            assert isinstance(pay_day, str)
            _need(pay_day >= ex_day, "INVALID_CORPORATE_ACTION_DATES", symbol)
        if values["stk_div"] > 0:
            _day(list_day, "dividend.div_listdate")
            assert isinstance(list_day, str)
            _need(list_day >= ex_day, "INVALID_CORPORATE_ACTION_DATES", symbol)
        reference_applicability = _reference_null_applicability(proof)
        reference_cash = raw_cash if reference_applicability else proof.get("reference_cash_div_tax", raw_cash)
        reference_stock = values["stk_div"] if reference_applicability else proof.get("reference_stk_div", values["stk_div"])
        action = {**values, "record_date": record, "ex_date": ex_day,
                  "pay_date": pay_day, "div_listdate": list_day,
                  "ts_code": symbol, "evidence": proof,
                  "precision_adjustment": precision_adjustment,
                  "reference_cash_div_tax": _number(reference_cash, "reference_cash_div_tax"),
                  "reference_stk_div": _number(reference_stock, "reference_stk_div"),
                  "not_applicable_components": not_applicable_components}
        if reference_applicability is not None:
            action["reference_applicability"] = reference_applicability
        _need(ex_day not in by_ex or by_ex[ex_day] == action,
              "CONFLICTING_CORPORATE_ACTION", f"{symbol}:{ex_day}")
        by_ex[ex_day] = action
    return sorted(by_ex.values(), key=lambda row: row["ex_date"])


def _audit_path(security: dict[str, Any], indexed: dict[str, Any], sessions: list[str],
                entry_index: int, exit_index: int, actions: list[dict[str, Any]],
                tolerance: Decimal) -> None:
    entry = sessions[entry_index]
    previous_dates = [day for day, row in indexed["daily"].items()
                      if day < entry and _number(row.get("vol"), f"{day}:daily.vol") > 0]
    _need(bool(previous_dates), "PRE_ENTRY_CLOSE_MISSING", entry)
    previous_day = max(previous_dates)
    _coverage(security, "daily", previous_day)
    previous_close = _bar(indexed["daily"][previous_day], previous_day)["close"]
    _need(previous_day in sessions, "RAW_DAY_OUTSIDE_CALENDAR", previous_day)
    previous_index = sessions.index(previous_day)
    # Before entry, every omitted session must be an evidenced whole-day halt.
    for day in sessions[previous_index + 1:entry_index]:
        _coverage(security, "daily", day)
        _coverage(security, "suspend_d", day)
        _need(_suspension(indexed["suspend_d"].get(day, []), day)[1],
              "PRE_ENTRY_CLOSE_PATH_INCOMPLETE", day)
    ex_actions = {action["ex_date"]: action for action in actions}
    for day in sessions[entry_index:exit_index + 1]:
        _coverage(security, "daily", day)
        _coverage(security, "suspend_d", day)
        _, full_day = _suspension(indexed["suspend_d"].get(day, []), day)
        if full_day:
            raw = indexed["daily"].get(day)
            if raw is not None:
                _need(_number(raw.get("vol"), f"{day}:daily.vol") == 0,
                      "SUSPENSION_PRICE_CONFLICT", day)
            _need(day not in ex_actions, "ACTION_DURING_FULL_DAY_SUSPENSION", day)
            continue
        bar = _bar(indexed["daily"].get(day), day)
        expected = previous_close
        if day in ex_actions:
            action = ex_actions[day]
            expected = (previous_close - action["reference_cash_div_tax"]) / (ONE + action["reference_stk_div"])
            _need(expected > 0, "INVALID_EX_RIGHTS_REFERENCE", day)
        _need(abs(bar["pre_close"] - expected) <= tolerance,
              "UNEXPLAINED_REFERENCE_PRICE_CHANGE", f"{day}:expected={expected};raw={bar['pre_close']}")
        previous_close = bar["close"]


def _anniversary(start: date, months: int) -> date:
    absolute_month = start.year * 12 + start.month - 1 + months
    year, month = divmod(absolute_month, 12)
    month += 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def _dividend_tax_rate(entry: str, exit_day: str, protocol: dict[str, Any]) -> Decimal:
    start, end = _day(entry, "entry"), _day(exit_day, "exit")
    _need(start >= _day(protocol["dividend_tax_effective_from"], "dividend_tax_effective_from"),
          "DIVIDEND_TAX_SCHEDULE_UNCOVERED", entry)
    held_through = end - timedelta(days=1)
    if held_through <= _anniversary(start, 1) - timedelta(days=1):
        return _number(protocol["dividend_tax_rates"]["up_to_one_month"], "dividend_tax_rate")
    if held_through <= _anniversary(start, 12) - timedelta(days=1):
        return _number(protocol["dividend_tax_rates"]["up_to_one_year"], "dividend_tax_rate")
    return _number(protocol["dividend_tax_rates"]["over_one_year"], "dividend_tax_rate")


def _new_share_tax_lot(proof: dict[str, Any], action: dict[str, Any], entry: str,
                       shares: Decimal) -> dict[str, Any]:
    """Return the acquisition basis for one newly listed share lot.

    Unknown is retained rather than guessed. It only blocks if a later taxable
    distribution actually needs that lot's holding period.
    """
    if proof.get("new_share_holding_period_basis") \
            == "each_acquired_share_lot_from_acquisition_date_to_day_before_transfer":
        return {
            "shares": shares,
            "acquisition_date": proof["new_share_acquisition_date"],
            "acquisition_basis": proof["new_share_holding_period_basis"],
            "policy_source_sha256": proof["holding_period_policy_source_sha256"],
            "originating_ex_date": action["ex_date"],
        }
    if proof.get("holding_period_inherits_original") is True:
        return {
            "shares": shares, "acquisition_date": entry,
            "acquisition_basis": "approved_inheritance_of_original_entry_date",
            "policy_source_sha256": proof.get("source_sha256"),
            "originating_ex_date": action["ex_date"],
        }
    return {
        "shares": shares, "acquisition_date": None,
        "acquisition_basis": "unknown_not_used_until_later_taxable_distribution",
        "policy_source_sha256": None, "originating_ex_date": action["ex_date"],
    }


def _lot_dividend_taxes(lots: list[dict[str, Any]], before: Decimal,
                        cash_gross_per_share: Decimal, bonus_taxable_notional: Decimal,
                        exit_day: str, protocol: dict[str, Any]) -> tuple[Decimal, Decimal, list[dict[str, Any]], list[Decimal]]:
    """Compute withholding by acquisition lot while preserving cent rounding."""
    _need(sum((lot["shares"] for lot in lots), ZERO) == before,
          "SHARE_TAX_LOT_LEDGER_MISMATCH", f"expected={before}")
    cash_tax = bonus_tax = ZERO
    audits: list[dict[str, Any]] = []
    rates: list[Decimal] = []
    for lot in lots:
        acquisition_date = lot.get("acquisition_date")
        _need(isinstance(acquisition_date, str), "NEW_SHARE_DIVIDEND_HOLDING_BASIS_UNKNOWN",
              str(lot.get("originating_ex_date")))
        assert isinstance(acquisition_date, str)
        rate = _dividend_tax_rate(acquisition_date, exit_day, protocol)
        lot_cash = _money(lot["shares"] * cash_gross_per_share)
        lot_bonus = bonus_taxable_notional * lot["shares"] / before if bonus_taxable_notional else ZERO
        lot_cash_tax, lot_bonus_tax = _dividend_taxes(lot_cash, lot_bonus, rate)
        cash_tax += lot_cash_tax
        bonus_tax += lot_bonus_tax
        rates.append(rate)
        audits.append({
            "acquisition_date": acquisition_date,
            "acquisition_basis": lot["acquisition_basis"],
            "policy_source_sha256": lot.get("policy_source_sha256"),
            "originating_ex_date": lot.get("originating_ex_date"),
            "entitled_shares": _text(lot["shares"]),
            "dividend_tax_rate": _text(rate),
            "cash_gross_for_tax_cny": _text(lot_cash),
            "cash_dividend_tax_cny": _text(lot_cash_tax),
            "bonus_taxable_notional_cny": _text(lot_bonus),
            "bonus_share_tax_cny": _text(lot_bonus_tax),
        })
    return cash_tax, bonus_tax, audits, rates


def _settle_actions(actions: list[dict[str, Any]], entry: str, exit_day: str, shares: Decimal,
                    protocol: dict[str, Any], scenario: str | None = None) -> dict[str, Any]:
    gross = cash_tax_total = bonus_tax_total = received = receivable = ZERO
    records = []
    prior_share_listing = None
    tax_lots: list[dict[str, Any]] = [{
        "shares": shares, "acquisition_date": entry,
        "acquisition_basis": "executed_entry_date", "policy_source_sha256": None,
        "originating_ex_date": None,
    }]
    fractional_applied = False
    precision_adjustments = []
    precision_cumulative = ZERO
    for action in actions:
        if not (entry <= action["record_date"] < exit_day):
            continue
        _need(action["ex_date"] <= exit_day, "ENTITLEMENT_NOT_YET_EX_RIGHTS", action["ex_date"])
        _need(prior_share_listing is None or prior_share_listing <= action["record_date"],
              "OVERLAPPING_UNLISTED_SHARE_ENTITLEMENTS", action["ex_date"])
        before = shares
        cash = _money(before * action["cash_div_tax"])
        taxable_bonus = action["stk_div"] > 0 and action["stk_bo_rate"] > 0
        precision_adjustment = action.get("precision_adjustment")
        taxable_cash = cash > 0 or bool(precision_adjustment and _money(
            before * _number(precision_adjustment["raw_cash_div_tax"], "raw_cash_div_tax")) > 0)
        proof = action["evidence"]
        bonus_tax = bonus_basis = new_bonus_shares = new_reserve_shares = theoretical_new_shares = ZERO
        fractional_assumption = None
        if action["stk_div"] > 0:
            if taxable_bonus:
                _need("bonus_share_taxable_value_per_share" in proof,
                      "BONUS_SHARE_TAX_BASIS_UNKNOWN", action["ex_date"])
                bonus_basis = _number(proof["bonus_share_taxable_value_per_share"], "bonus share tax basis", positive=True)
            if action["stk_co_rate"] > 0:
                _need(proof.get("share_premium_capital_reserve_non_taxable") is True,
                      "CAPITAL_RESERVE_TAX_BASIS_UNKNOWN", action["ex_date"])
            theoretical_new_shares = before * Decimal(action["stk_div"])
            new_bonus_shares = before * Decimal(action["stk_bo_rate"])
            new_reserve_shares = before * Decimal(action["stk_co_rate"])
            if theoretical_new_shares != theoretical_new_shares.to_integral_value():
                allowed = protocol.get("fractional_share_policy", {}).get("allowed_actions", [])
                _need(scenario in FRACTIONAL_SCENARIOS
                      and {"ts_code": action["ts_code"], "ex_date": action["ex_date"]} in allowed,
                      "FRACTIONAL_SHARES_UNSUPPORTED", f"{action['ts_code']}:{action['ex_date']}")
                _need(new_reserve_shares == 0 and new_bonus_shares == theoretical_new_shares,
                      "FRACTIONAL_COMPONENT_ALLOCATION_UNSUPPORTED", action["ex_date"])
                new_bonus_shares = theoretical_new_shares.to_integral_value(
                    rounding=ROUND_FLOOR if scenario == "floor" else ROUND_CEILING)
                fractional_applied = True
                fractional_assumption = {"scenario": scenario, "theoretical_new_shares": _text(theoretical_new_shares),
                                         "assumed_allocated_bonus_shares": _text(new_bonus_shares),
                                         "actual_allocation_reconstructed": False}
            _need(new_bonus_shares == new_bonus_shares.to_integral_value()
                  and new_reserve_shares == new_reserve_shares.to_integral_value(),
                  "FRACTIONAL_COMPONENT_ALLOCATION_UNSUPPORTED", action["ex_date"])
            _need(action["div_listdate"] <= exit_day,
                  "NEW_SHARES_NOT_LISTED_AT_EXIT", action["div_listdate"])
            prior_share_listing = action["div_listdate"]
        bonus_notional = new_bonus_shares * bonus_basis
        tax_lot_audit: list[dict[str, Any]] = []
        tax_rates: list[Decimal] = []
        cash_tax = ZERO
        if taxable_cash or taxable_bonus:
            cash_tax, bonus_tax, tax_lot_audit, tax_rates = _lot_dividend_taxes(
                tax_lots, before, action["cash_div_tax"], bonus_notional, exit_day, protocol)
        unique_tax_rates = sorted(set(tax_rates))
        tax_rate = unique_tax_rates[0] if len(unique_tax_rates) == 1 else ZERO
        if precision_adjustment:
            _need(len(unique_tax_rates) == 1, "MIXED_LOT_CASH_PRECISION_UNSUPPORTED", action["ex_date"])
            precision_record = _cash_precision_impact(precision_adjustment, before, tax_rate,
                                                       bonus_notional, precision_cumulative)
            precision_adjustments.append(precision_record)
            precision_cumulative = Decimal(precision_record["cumulative_settlement_impact_cny"])
            if precision_record["settlement_status"] == "BLOCKED":
                alarm = _cash_precision_settlement_alarm(precision_record)
                raise OutcomeBlocked(alarm["code"], json.dumps(alarm, sort_keys=True), audit={
                    "precision_adjustments": precision_adjustments,
                    "precision_cumulative_settlement_difference_cny": _text(precision_cumulative), "precision_alarm": alarm,
                    "fractional_scenario_applied": fractional_applied})
        new_share_lot = None
        if action["stk_div"] > 0:
            new_share_lot = _new_share_tax_lot(
                proof, action, entry, new_bonus_shares + new_reserve_shares)
            tax_lots.append(new_share_lot)
            shares += new_bonus_shares + new_reserve_shares
        gross += cash
        cash_tax_total += cash_tax
        bonus_tax_total += bonus_tax
        if cash:
            if action["pay_date"] < exit_day:
                received += cash
            else:
                receivable += cash
        records.append({"record_date": action["record_date"], "ex_date": action["ex_date"],
                        "pay_date": action["pay_date"], "div_listdate": action["div_listdate"],
                        "entitled_shares": _text(before), "shares_after_action": _text(shares),
                        "cash_gross": _text(cash), "dividend_tax": _text(cash_tax + bonus_tax),
                        "cash_dividend_tax": _text(cash_tax), "bonus_share_tax": _text(bonus_tax),
                        "bonus_share_taxable_value_per_share": _text(bonus_basis) if taxable_bonus else None,
                        "bonus_shares_allocated": _text(new_bonus_shares), "reserve_shares_allocated": _text(new_reserve_shares),
                        "cash_div_tax_per_original_share": _text(action["cash_div_tax"]),
                        "stk_div_per_original_share": _text(action["stk_div"]),
                        "reference_cash_div_tax": _text(action["reference_cash_div_tax"]),
                        "reference_stk_div": _text(action["reference_stk_div"]),
                        "evidence_source_sha256": proof.get("source_sha256"), "raw_row_sha256": proof.get("raw_row_sha256"),
                        "fractional_share_assumption": fractional_assumption,
                        "dividend_tax_rate": _text(tax_rate) if len(unique_tax_rates) <= 1 else None,
                        "dividend_tax_lots": tax_lot_audit,
                        "new_share_acquisition_date": (
                            new_share_lot["acquisition_date"] if new_share_lot else None),
                        "new_share_holding_period_basis": (
                            new_share_lot["acquisition_basis"] if new_share_lot else None),
                        "holding_period_policy_source_sha256": (
                            new_share_lot["policy_source_sha256"] if new_share_lot else None),
                        "not_applicable_components": action["not_applicable_components"],
                        **({"reference_applicability": action["reference_applicability"]}
                           if "reference_applicability" in action else {})})
    return {"exit_shares": shares, "cash_gross": gross, "dividend_tax": cash_tax_total + bonus_tax_total,
            "cash_dividend_tax": cash_tax_total, "bonus_share_tax": bonus_tax_total,
            "cash_received_gross": received, "cash_receivable_gross": receivable,
            "actions": records, "fractional_scenario_applied": fractional_applied,
            "precision_adjustments": precision_adjustments, "precision_cumulative_settlement_difference_cny": _text(precision_cumulative)}


def _scheduled_rate(schedule: list[dict[str, Any]], day: str, label: str) -> Decimal:
    eligible = [row for row in schedule if row["effective_from"] <= day]
    _need(bool(eligible), "FEE_SCHEDULE_UNCOVERED", f"{label}:{day}")
    return _number(eligible[-1]["rate"], label)


def _fees(notional: Decimal, day: str, side: str, protocol: dict[str, Any]) -> dict[str, Decimal]:
    commission = _money(max(notional * _number(protocol["commission_rate"], "commission_rate"),
                            _number(protocol["minimum_commission"], "minimum_commission")))
    transfer = _money(notional * _scheduled_rate(protocol["transfer_fee_rates"], day, "transfer"))
    stamp = (_money(notional * _scheduled_rate(protocol["sell_stamp_tax_rates"], day, "stamp"))
             if side == "SELL" else ZERO)
    slippage = _money(notional * _number(protocol["slippage_bps"], "slippage_bps") / Decimal("10000"))
    return {"commission": commission, "transfer_fee": transfer, "stamp_tax": stamp,
            "slippage": slippage, "total": commission + transfer + stamp + slippage}


def _benchmark_return(indexed: dict[str, Any], entry: str, exit_day: str) -> Decimal:
    prices = []
    for day in (entry, exit_day):
        _need(day in indexed, "BENCHMARK_OPEN_MISSING", day)
        prices.append(_number(indexed[day].get("open"), f"{day}:benchmark.open", positive=True))
    return prices[1] / prices[0] - ONE


def affordable_lot_shares(budget: Decimal, price: Decimal, day: str,
                          protocol: dict[str, Any], lot_size: int = 100) -> Decimal:
    """Maximum whole-lot quantity including entry costs; no future inputs."""
    _need(budget.is_finite() and budget > 0 and price.is_finite() and price > 0
          and type(lot_size) is int and lot_size > 0, "INVALID_SIZING_INPUT", "positive budget/price/lot")
    low, high = 0, int(budget // (price * lot_size))
    while low < high:
        middle = (low + high + 1) // 2
        notional = price * middle * lot_size
        if notional + _fees(notional, day, "BUY", protocol)["total"] <= budget:
            low = middle
        else:
            high = middle - 1
    return Decimal(low * lot_size)


def _event(period: dict[str, Any], candidate: dict[str, Any], horizon: int,
           payload: dict[str, Any], protocol: dict[str, Any], sessions: list[str],
           benchmark: dict[str, Any], indices: dict[str, Any], scenario: str | None = None) -> dict[str, Any]:
    event: dict[str, Any] = {
        "as_of": period["as_of"], "freeze_at": period["freeze_at"],
        "candidate_output_sha256": period["candidate_output_sha256"],
        "symbol": candidate["symbol"], "candidate_rank": _candidate_rank(candidate),
        "horizon_sessions": horizon, "planned_entry_date": None,
        "planned_exit_date": None, "actual_entry_date": None,
        "actual_exit_date": None, "exit_delay_sessions": None,
        "shares_at_entry": str(protocol["shares_per_event"]),
        "status": "BLOCKED", "blocker": None, "entry_unavailable_reason": None,
        "exit_attempts": [], "gross_return": None, "net_return": None,
        "benchmark_return": None, "gross_excess_return": None, "net_excess_return": None,
    }
    if "name" in candidate:
        event["name"] = candidate["name"]
    if "cash_precision_policy" in protocol:
        event.update(precision_adjustments=[], precision_cumulative_settlement_difference_cny="0", precision_alarm=None)
    try:
        signal_index = sessions.index(period["as_of"])
        entry_index, exit_index = signal_index + 1, signal_index + horizon + 1
        _need(entry_index < len(sessions) and exit_index < len(sessions),
              "OUTCOME_CALENDAR_INCOMPLETE", f"{period['as_of']}:{horizon}")
        entry, planned_exit = sessions[entry_index], sessions[exit_index]
        event.update(planned_entry_date=entry, planned_exit_date=planned_exit)
        _need(planned_exit <= protocol["cutoff_date"], "OUTCOME_NOT_MATURE", planned_exit)
        symbol = candidate["symbol"]
        security = payload["securities"].get(symbol)
        _need(isinstance(security, dict), "SECURITY_OUTCOME_MISSING", symbol)
        if isinstance(indices[symbol], OutcomeBlocked):
            raise indices[symbol]
        indexed = indices[symbol]
        tick = _number(protocol["price_tick"], "price_tick", positive=True)
        entry_open, unavailable = _open(security, indexed, entry, "BUY", tick)
        budget = _number(protocol["event_notional_cny"], "event_notional_cny", positive=True) if "event_notional_cny" in protocol else None
        shares = Decimal(protocol["shares_per_event"])
        if budget is not None and not unavailable:
            assert entry_open is not None
            shares = affordable_lot_shares(budget, entry_open, entry, protocol)
            if not shares:
                unavailable = "INSUFFICIENT_CASH_FOR_100_SHARE_LOT_INCLUDING_COSTS"
        if unavailable:
            benchmark_return = _benchmark_return(benchmark, entry, planned_exit)
            event.update(status="ENTRY_NOT_EXECUTED_CASH", entry_unavailable_reason=unavailable,
                         gross_return="0", net_return="0", benchmark_return=_text(benchmark_return),
                         gross_excess_return=_text(-benchmark_return), net_excess_return=_text(-benchmark_return),
                         costs_total="0", corporate_actions=[], exit_shares="0")
            if budget is not None:
                event.update(shares_at_entry="0", initial_capital_including_entry_costs=_text(budget),
                             entry_cash_residual_cny=_text(budget), net_assets_at_exit_cny=_text(budget),
                             cash_at_exit_net_of_tax_provision_cny=_text(budget), dividend_receivable_cny="0",
                             gross_profit="0", net_profit="0")
            return event
        assert entry_open is not None
        event["shares_at_entry"] = _text(shares)
        _check_reported_volume(indexed, entry, shares, "BUY")
        event["actual_entry_date"] = entry
        settlement: dict[str, Any] | None = None
        exit_open = None
        for delay in range(protocol.get("maximum_exit_delay_sessions", 0) + 1):
            actual_index = exit_index + delay
            _need(actual_index < len(sessions) and sessions[actual_index] <= protocol["cutoff_date"],
                  "EXIT_DELAY_REACHES_CUTOFF", planned_exit)
            actual_exit = sessions[actual_index]
            exit_open, unavailable = _open(security, indexed, actual_exit, "SELL", tick)
            event["exit_attempts"].append({"date": actual_exit, "unavailable_reason": unavailable})
            if unavailable:
                continue
            actions = _actions(security, symbol, entry, actual_exit, indexed["corporate_action_evidence"],
                               protocol.get("non_implemented_dividend_policy"), protocol.get("pre_entry_share_gift_policy"))
            try:
                settlement = _settle_actions(actions, entry, actual_exit, shares, protocol, scenario)
            except OutcomeBlocked as exc:
                if exc.code == "NEW_SHARES_NOT_LISTED_AT_EXIT":
                    event["exit_attempts"][-1]["unavailable_reason"] = exc.code
                    continue
                raise
            event["fractional_scenario_applied"] = settlement["fractional_scenario_applied"]
            if "cash_precision_policy" in protocol:
                event.update(precision_adjustments=settlement["precision_adjustments"],
                             precision_cumulative_settlement_difference_cny=settlement["precision_cumulative_settlement_difference_cny"])
            _check_reported_volume(indexed, actual_exit, settlement["exit_shares"], "SELL")
            _audit_path(security, indexed, sessions, entry_index, actual_index, actions,
                        tick * _number(protocol["reference_price_tolerance_ticks"], "reference_price_tolerance_ticks"))
            event.update(actual_exit_date=actual_exit, exit_delay_sessions=delay)
            break
        _need(event["actual_exit_date"] is not None, "EXIT_NOT_EXECUTABLE_WITHIN_FROZEN_RULE", planned_exit)
        assert exit_open is not None and settlement is not None
        exit_day = event["actual_exit_date"]
        buy_notional, sell_notional = entry_open * shares, exit_open * settlement["exit_shares"]
        buy_fees, sell_fees = _fees(buy_notional, entry, "BUY", protocol), _fees(sell_notional, exit_day, "SELL", protocol)
        entry_debit = buy_notional + buy_fees["total"]
        initial_capital = budget if budget is not None else entry_debit
        costs = buy_fees["total"] + sell_fees["total"] + settlement["dividend_tax"]
        gross_profit = sell_notional + settlement["cash_gross"] - buy_notional
        net_profit = gross_profit - costs
        gross_return, net_return = gross_profit / (budget if budget is not None else buy_notional), net_profit / initial_capital
        benchmark_return = _benchmark_return(benchmark, entry, exit_day)
        event.update(
            status="COMPLETE", entry_open=_text(entry_open), exit_open=_text(exit_open),
            buy_notional=_text(buy_notional), sell_notional=_text(sell_notional),
            initial_capital_including_entry_costs=_text(initial_capital),
            gross_profit=_text(gross_profit), net_profit=_text(net_profit),
            gross_return=_text(gross_return), net_return=_text(net_return),
            benchmark_return=_text(benchmark_return),
            gross_excess_return=_text(gross_return - benchmark_return),
            net_excess_return=_text(net_return - benchmark_return),
            costs_total=_text(costs), buy_costs={key: _text(value) for key, value in buy_fees.items()},
            sell_costs={key: _text(value) for key, value in sell_fees.items()},
            cash_dividend_gross=_text(settlement["cash_gross"]),
            dividend_tax=_text(settlement["dividend_tax"]),
            cash_dividend_tax=_text(settlement["cash_dividend_tax"]),
            bonus_share_tax=_text(settlement["bonus_share_tax"]),
            cash_received_gross=_text(settlement["cash_received_gross"]),
            cash_receivable_gross=_text(settlement["cash_receivable_gross"]),
            exit_shares=_text(settlement["exit_shares"]), corporate_actions=settlement["actions"],
        )
        if budget is not None:
            residual = budget - entry_debit
            event.update(entry_cash_residual_cny=_text(residual),
                         cash_at_exit_net_of_tax_provision_cny=_text(residual + sell_notional - sell_fees["total"] + settlement["cash_received_gross"] - settlement["dividend_tax"]),
                         dividend_receivable_cny=_text(settlement["cash_receivable_gross"]),
                         net_assets_at_exit_cny=_text(budget + net_profit),
                         return_denominator="fixed_slot_budget_including_cash")
    except OutcomeBlocked as exc:
        event["blocker"] = {"code": exc.code, "detail": exc.detail}
        if exc.audit:
            event.update(exc.audit)
    except DecimalException:
        event["blocker"] = {"code": "NUMERICAL_ARITHMETIC_ERROR", "detail": "unrepresentable monetary arithmetic"}
    return event


def _scenario_intervals(scenarios: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {key: {"lower": _text(min(Decimal(values[key]) for values in scenarios.values())),
                  "upper": _text(max(Decimal(values[key]) for values in scenarios.values()))}
            for key in RETURN_METRICS}


def _merge_scenario_events(floor: dict[str, Any], ceil: dict[str, Any]) -> dict[str, Any]:
    if not (floor.get("fractional_scenario_applied") or ceil.get("fractional_scenario_applied")):
        return floor
    result = {key: value if value == ceil.get(key) else None for key, value in floor.items()}
    failures = [{"scenario": name, **row["blocker"]} for name, row in (("floor", floor), ("ceil", ceil))
                if row["status"] == "BLOCKED"]
    result.update(status="BLOCKED" if failures else "COMPLETE_INTERVAL",
                  blocker={"code": failures[0]["code"], "detail": failures[0]["detail"]} if failures else None,
                  scenario_results={"floor": floor, "ceil": ceil}, scenario_failures=failures,
                  interval_kind="explicit_floor_ceil_settlement_scenarios_not_confidence_interval",
                  actual_allocation_reconstructed=False,
                  return_intervals=None if failures else _scenario_intervals({"floor": floor, "ceil": ceil}))
    # No common point value may be mistaken for the real allocation result.
    result.update({key: None for key in RETURN_METRICS})
    return result


def _aggregate_returns(rows: list[dict[str, Any]], *, from_period_means: bool = False) -> dict[str, Any]:
    """Average each consistent scenario across every frozen slot/period first."""
    blocked = any(row["status"] == "BLOCKED" for row in rows)
    interval = any(row["status"] == "COMPLETE_INTERVAL" for row in rows)
    result: dict[str, Any] = {"status": "BLOCKED" if blocked else "COMPLETE_INTERVAL" if interval else "COMPLETE",
                              "means": None, "scenario_means": None, "mean_intervals": None}
    if blocked:
        return result
    means = {}
    for scenario in FRACTIONAL_SCENARIOS if interval else ("point",):
        values = []
        for row in rows:
            if row["status"] == "COMPLETE_INTERVAL":
                values.append(row["scenario_means" if from_period_means else "scenario_results"][scenario])
            else:
                values.append(row["means"] if from_period_means else row)
        means[scenario] = {key: _text(sum((Decimal(value[key]) for value in values), ZERO) / len(rows))
                           for key in RETURN_METRICS}
    if interval:
        result.update(scenario_means=means, mean_intervals=_scenario_intervals(means),
                      interval_kind="explicit_floor_ceil_settlement_scenarios_not_confidence_interval")
    else:
        result["means"] = means["point"]
    return result


def _summaries_from_events(events: list[dict[str, Any]], periods: list[dict[str, Any]],
                            horizon_sessions: list[int]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Shared by calculation and checkpoint validation; never reads price paths."""
    with localcontext() as context:
        context.prec = 34
        summaries = []
        for period in periods:
            for horizon in horizon_sessions:
                subset = [row for row in events if row["as_of"] == period["as_of"] and row["horizon_sessions"] == horizon]
                counts = Counter(row["status"] for row in subset)
                summaries.append({"as_of": period["as_of"], "horizon_sessions": horizon,
                                  "frozen_slot_count": len(subset), "status_counts": dict(sorted(counts.items())),
                                  **_aggregate_returns(subset)})
        horizons = []
        for horizon in horizon_sessions:
            rows = [row for row in summaries if row["horizon_sessions"] == horizon]
            aggregate = _aggregate_returns(rows, from_period_means=True)
            aggregate["period_equal_weight_means"] = aggregate.pop("means")
            horizons.append({"horizon_sessions": horizon, "frozen_period_count": len(rows), **aggregate})
    return summaries, horizons


def _precision_warning_summary(events: list[dict[str, Any]], preflight: dict[str, Any]) -> dict[str, Any]:
    affected = []
    warning_records = alarm_scenarios = alarm_events = 0
    for event in events:
        points = list(event["scenario_results"].values()) if "scenario_results" in event else [event]
        if any(point.get("precision_adjustments") for point in points):
            affected.append(event)
        warning_records += sum(len(point.get("precision_adjustments", [])) for point in points)
        alarm_scenarios += sum(point.get("precision_alarm") is not None for point in points)
        alarm_events += any(point.get("precision_alarm") is not None for point in points)
    return {"approved_source_adjustment_count": len(preflight["precision_adjustments"]),
            "source_symbol_count": len({item["ts_code"] for item in preflight["precision_adjustments"]}),
            "affected_event_count": len(affected), "affected_symbol_count": len({row["symbol"] for row in affected}),
            "settlement_warning_record_count": warning_records, "settlement_alarm_event_count": alarm_events,
            "settlement_alarm_scenario_count": alarm_scenarios,
            "counting_basis": "source=(symbol,ex_date,raw_hash); event=(freeze,symbol,horizon); settlement_records=count_each_point_or_floor_and_ceil_separately"}


def _validate(payload: Any, protocol: Any) -> list[str]:
    try:
        _need(isinstance(payload, dict) and isinstance(protocol, dict), "INVALID_CONTRACT", "objects required")
        constants = {
            "study_kind": "independent_candidate_events_not_portfolio",
            "stock_price_basis": "raw_unadjusted", "entry_rule": "T_PLUS_1_OPEN",
            "exit_rule": "T_PLUS_H_PLUS_1_OPEN", "slippage_model": "separate_notional_cost",
            "cash_dividend_rule": "entry_le_record_lt_exit_no_reinvestment",
            "dividend_tax_holding_period_convention": "acquisition_through_day_before_sale_calendar_anniversaries_clamped",
            "benchmark_kind": "price_index", "excess_definition": "arithmetic_return_difference",
            "unfilled_entry_rule": "retain_cash_slot_zero_return", "money_rounding": "ROUND_HALF_UP_CENT",
        }
        for key, value in constants.items():
            _need(protocol.get(key) == value, "UNSUPPORTED_PROTOCOL", key)
        _cash_precision_policy(protocol)
        _non_implemented_dividend_policy(protocol)
        _pre_entry_share_gift_policy(protocol)
        _need(protocol.get("benchmark_symbol") == "000300.SH", "UNSUPPORTED_PROTOCOL", "benchmark_symbol")
        _day(protocol.get("cutoff_date"), "cutoff_date")
        _day(protocol.get("dividend_tax_effective_from"), "dividend_tax_effective_from")
        for key in ("expected_candidates_per_period", "shares_per_event"):
            _need(type(protocol.get(key)) is int and protocol[key] > 0, "INVALID_PROTOCOL_NUMBER", key)
        _need(protocol["expected_candidates_per_period"] <= 30,
              "INVALID_PROTOCOL_NUMBER", "this study cannot expand the frozen Top30")
        _need(protocol["shares_per_event"] % 100 == 0, "INVALID_PROTOCOL_NUMBER", "shares_per_event must be a 100-share lot")
        if "event_notional_cny" in protocol:
            _number(protocol["event_notional_cny"], "event_notional_cny", positive=True)
        delay = protocol.get("maximum_exit_delay_sessions", 0)
        _need(type(delay) is int and 0 <= delay <= 5, "INVALID_PROTOCOL_NUMBER", "maximum_exit_delay_sessions")
        if "fractional_share_policy" in protocol:
            policy = protocol["fractional_share_policy"]
            _need(isinstance(policy, dict) and policy.get("mode") == "explicit_floor_ceil_scenario_interval",
                  "UNSUPPORTED_FRACTIONAL_SHARE_POLICY", "only explicit floor/ceil scenarios are supported")
            allowed = policy.get("allowed_actions")
            _need(isinstance(allowed, list) and bool(allowed), "INVALID_FRACTIONAL_SHARE_POLICY", "explicit actions required")
            assert isinstance(allowed, list)
            action_keys = []
            for item in allowed:
                _need(isinstance(item, dict) and set(item) == {"ts_code", "ex_date"}
                      and isinstance(item.get("ts_code"), str)
                      and re.fullmatch(r"(?:60\d{4}\.SH|00\d{4}\.SZ)", item["ts_code"]) is not None,
                      "INVALID_FRACTIONAL_SHARE_POLICY", "exact symbol and ex-date required")
                _day(item.get("ex_date"), "fractional_share_policy.ex_date")
                action_keys.append((item["ts_code"], item["ex_date"]))
            _need(len(set(action_keys)) == len(action_keys), "INVALID_FRACTIONAL_SHARE_POLICY", "duplicate action")
        for key in ("commission_rate", "minimum_commission", "slippage_bps", "reference_price_tolerance_ticks"):
            _number(protocol.get(key), key)
        _need(_number(protocol["commission_rate"], "commission_rate") < 1
              and _number(protocol["slippage_bps"], "slippage_bps") < 10000,
              "INVALID_PROTOCOL_NUMBER", "cost rates must be below notional")
        _number(protocol.get("price_tick"), "price_tick", positive=True)
        for key in ("sell_stamp_tax_rates", "transfer_fee_rates"):
            rows = protocol.get(key)
            _need(isinstance(rows, list) and bool(rows), "INVALID_FEE_SCHEDULE", key)
            assert isinstance(rows, list)
            dates = []
            for row in rows:
                _need(isinstance(row, dict), "INVALID_FEE_SCHEDULE", key)
                _day(row.get("effective_from"), key)
                _need(_number(row.get("rate"), key) < 1, "INVALID_FEE_SCHEDULE", key)
                dates.append(row["effective_from"])
            _need(dates == sorted(set(dates)), "INVALID_FEE_SCHEDULE", key)
        rates = protocol.get("dividend_tax_rates")
        _need(isinstance(rates, dict), "INVALID_TAX_SCHEDULE", "dividend_tax_rates")
        assert isinstance(rates, dict)
        for key in ("up_to_one_month", "up_to_one_year", "over_one_year"):
            _need(_number(rates.get(key), key) <= 1, "INVALID_TAX_SCHEDULE", key)
        horizons = protocol.get("horizons_sessions")
        _need(isinstance(horizons, list) and bool(horizons)
              and all(type(value) is int and value > 0 for value in horizons),
              "INVALID_HORIZONS", "positive session counts required")
        assert isinstance(horizons, list)
        _need(horizons == sorted(set(horizons)), "INVALID_HORIZONS", "unique sorted horizons required")
        sessions = payload.get("calendar_sessions")
        _need(isinstance(sessions, list) and bool(sessions), "INVALID_CALENDAR", "sessions required")
        assert isinstance(sessions, list)
        for day in sessions:
            _day(day, "calendar_sessions")
        _need(sessions == sorted(set(sessions)), "INVALID_CALENDAR", "sorted unique sessions required")
        periods = payload.get("periods")
        _need(isinstance(periods, list) and bool(periods), "INVALID_PERIODS", "periods required")
        assert isinstance(periods, list)
        as_of_dates = []
        for period in periods:
            _need(isinstance(period, dict), "INVALID_PERIOD", "period object required")
            as_of = period.get("as_of")
            _day(as_of, "as_of")
            _need(as_of in sessions and as_of <= protocol["cutoff_date"], "INVALID_PERIOD", "signal session/cutoff")
            as_of_dates.append(as_of)
            try:
                freeze = datetime.fromisoformat(period.get("freeze_at", ""))
            except (TypeError, ValueError):
                raise OutcomeBlocked("INVALID_FREEZE", str(as_of)) from None
            _need(freeze.utcoffset() == timedelta(hours=8)
                  and freeze.strftime("%Y%m%d") == as_of and freeze.time() >= time(15),
                  "INVALID_FREEZE", str(as_of))
            _need(_sha(period.get("candidate_output_sha256")), "CANDIDATE_IDENTITY_MISSING", str(as_of))
            candidates = period.get("candidates")
            _need(isinstance(candidates, list) and len(candidates) == protocol["expected_candidates_per_period"],
                  "CANDIDATE_COUNT_CHANGED", str(as_of))
            symbols = []
            for rank, candidate in enumerate(candidates, 1):
                allowed_candidate_keys = {
                    "symbol", "rank", "candidate_rank", "name", "upstream_status", "selected",
                    "reason", "requires_qualitative_review", "sort_values", "exemptions", "screen_record_sha256",
                }
                _need(isinstance(candidate, dict) and set(candidate) <= allowed_candidate_keys,
                      "UNEXPECTED_CANDIDATE_FIELDS", str(as_of))
                symbol = candidate.get("symbol")
                _need(isinstance(symbol, str) and re.fullmatch(r"(?:60\d{4}\.SH|00\d{4}\.SZ)", symbol) is not None,
                      "INVALID_CANDIDATE_SYMBOL", str(symbol))
                _need(type(_candidate_rank(candidate)) is int and _candidate_rank(candidate) == rank,
                      "CANDIDATE_ORDER_CHANGED", str(as_of))
                _need("rank" not in candidate or (type(candidate["rank"]) is int and candidate["rank"] == rank),
                      "CONFLICTING_CANDIDATE_RANK", str(as_of))
                _need("selected" not in candidate or candidate["selected"] is True,
                      "UNSELECTED_CANDIDATE", str(as_of))
                _need("upstream_status" not in candidate or candidate["upstream_status"] in {"PASS_STRICT", "REVIEW_EXEMPT"},
                      "INELIGIBLE_CANDIDATE", str(as_of))
                symbols.append(symbol)
            _need(len(set(symbols)) == len(symbols), "DUPLICATE_CANDIDATE", str(as_of))
        _need(as_of_dates == sorted(set(as_of_dates)), "INVALID_PERIODS", "sorted unique periods required")
        _need(isinstance(payload.get("securities"), dict), "INVALID_SECURITIES", "securities required")
        return sessions
    except OutcomeBlocked as exc:
        raise StudyContractError(str(exc)) from None


def run_study(payload: dict[str, Any], protocol: dict[str, Any]) -> dict[str, Any]:
    """Calculate every frozen slot; a blocked slot suppresses complete aggregates.

    This does not prove candidate PIT provenance. The caller's immutable release
    check is mandatory. Outcome data are deliberately later than the signal;
    they are never passed back to a candidate generator here.
    """
    sessions = _validate(payload, protocol)
    symbols = {row["symbol"] for period in payload["periods"] for row in period["candidates"]}
    suspension_rows, suspension_evidence_audit = _approved_suspension_rows(payload, protocol, symbols)
    suspension_rows, missing_suspension_evidence_audit = _approved_missing_suspension_rows(
        payload, protocol, symbols, suspension_rows)
    action_facts, corporate_action_evidence_audit = _approved_action_facts(payload, protocol, symbols)
    non_implemented_audit = _non_implemented_dividend_audit(payload, protocol.get("non_implemented_dividend_policy"), symbols)
    pre_entry_gift_audit = _pre_entry_share_gift_audit(payload, protocol)
    precision_preflight = corporate_action_evidence_audit.get("cash_precision_preflight")
    if precision_preflight and precision_preflight["alarms"]:
        raise StudyContractError("CASH_PRECISION_PREFLIGHT_BLOCKED: " + json.dumps(precision_preflight, sort_keys=True))
    indices: dict[str, Any] = {}
    for symbol in symbols:
        try:
            security = payload["securities"].get(symbol)
            _need(isinstance(security, dict), "SECURITY_OUTCOME_MISSING", symbol)
            conflicts = [row for row in non_implemented_audit["rows"] if row["ts_code"] == symbol and row["disposition"] == "BLOCKED"] if non_implemented_audit else []
            _need(not conflicts, "NON_IMPLEMENTED_DIVIDEND_CONFLICT", json.dumps(conflicts, sort_keys=True))
            indices[symbol] = {api: _index(suspension_rows.get(symbol, security.get(api)) if api == "suspend_d"
                                         else security.get(api), symbol, api, multiple=api == "suspend_d")
                               for api in ("daily", "stk_limit", "suspend_d")}
            indices[symbol]["corporate_action_evidence"] = action_facts.get(symbol, {})
        except OutcomeBlocked as exc:
            indices[symbol] = exc
    try:
        benchmark = _index(payload.get("benchmark_daily"), protocol["benchmark_symbol"], "benchmark_daily")
    except OutcomeBlocked as exc:
        raise StudyContractError(str(exc)) from None
    with localcontext() as context:
        context.prec = 34
        events = []
        scenario_names = FRACTIONAL_SCENARIOS if "fractional_share_policy" in protocol else (None,)
        for period in payload["periods"]:
            for horizon in protocol["horizons_sessions"]:
                for candidate in period["candidates"]:
                    evaluated = [_event(period, candidate, horizon, payload, protocol, sessions, benchmark, indices, scenario)
                                 for scenario in scenario_names]
                    events.append(_merge_scenario_events(*evaluated) if len(evaluated) == 2 else evaluated[0])
        counts = Counter(row["status"] for row in events)
        blockers = Counter(row["blocker"]["code"] for row in events if row["blocker"])
        summaries, horizons = _summaries_from_events(events, payload["periods"], protocol["horizons_sessions"])
    candidate_identity = [{"as_of": period["as_of"], "candidate_output_sha256": period["candidate_output_sha256"],
                           "members_in_order": [[row["symbol"], _candidate_rank(row)] for row in period["candidates"]]}
                          for period in payload["periods"]]
    result = {
        "schema_version": SCHEMA_VERSION,
        "status": "BLOCKED" if counts["BLOCKED"] else "COMPLETED_INTERVAL" if counts["COMPLETE_INTERVAL"] else "COMPLETED",
        "study_kind": "independent_candidate_events_not_portfolio", "candidate_membership_modified": False,
        "candidate_identity_sha256": hashlib.sha256(json.dumps(candidate_identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "frozen_period_count": len(payload["periods"]), "frozen_candidate_slots": sum(len(p["candidates"]) for p in payload["periods"]),
        "event_count": len(events), "status_counts": dict(sorted(counts.items())),
        "blocked_event_reason_counts": dict(sorted(blockers.items())),
        "entry_unavailable_reason_counts": dict(sorted(Counter(row["entry_unavailable_reason"] for row in events if row["entry_unavailable_reason"]).items())),
        "blocked_symbols": sorted({row["symbol"] for row in events if row["status"] == "BLOCKED"}),
        "events": events, "period_horizon_summaries": summaries, "horizon_summaries": horizons,
        "suspension_evidence_audit": suspension_evidence_audit,
        "missing_suspension_evidence_audit": missing_suspension_evidence_audit,
        "corporate_action_evidence_audit": corporate_action_evidence_audit,
        "limitations": [
            "Daily open is the first reported trade, not proof of an order-book fill.",
            ("Fixed-budget independent events include cash; they do not constitute a continuous-account NAV."
             if "event_notional_cny" in protocol else "Equal-weight independent 100-share-event returns are not a funded portfolio or NAV."),
            "The benchmark is a price index, without index dividends or tradable-product costs.",
            "Dividend receivables are not reinvested or discounted; tax is a calendar-boundary model.",
            "Raw pre_close continuity detects unexplained adjustments but is not an independent issuer action source.",
            "Candidate PIT identity and upstream release hashes must be verified by the caller.",
            "No overlapping-window significance, Alpha proof, Sharpe, or portfolio drawdown is inferred.",
            "Floor/ceil ranges, when authorized, are consistent whole-sample settlement scenarios, not confidence intervals or actual allocations.",
        ],
        "model_calls_made": 0, "network_calls_made": 0, "formal_purchase_enabled": False,
    }
    if precision_preflight is not None:
        result["cash_precision_audit"] = {"preflight": precision_preflight, "summary": _precision_warning_summary(events, precision_preflight)}
    if non_implemented_audit is not None:
        result["non_implemented_dividend_audit"] = non_implemented_audit
    if pre_entry_gift_audit is not None:
        result["pre_entry_share_gift_audit"] = pre_entry_gift_audit
    return result


def _release_check(condition: bool, message: str) -> None:
    if not condition:
        raise StudyContractError(message)


def _artifact_sha256(value: Any) -> str:
    try:
        return _canonical_sha256(value)
    except OutcomeBlocked:
        raise StudyContractError("artifact is not finite canonical JSON") from None


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        _release_check(key not in value, "duplicate JSON key in artifact")
        value[key] = item
    return value


def _bounded_file(path: Path, limit: int) -> bytes:
    _release_check(path.stat().st_size <= limit, f"oversized artifact: {path.name}")
    with path.open("rb") as stream:
        value = stream.read(limit + 1)
    _release_check(len(value) <= limit, f"artifact grew beyond limit: {path.name}")
    return value


def _read_artifact(path: Path) -> tuple[dict[str, Any], str]:
    """Hash exactly the compressed bytes read; bound decompression before parsing."""
    try:
        compressed = path.suffix == ".gz"
        stored = _bounded_file(path, MAX_COMPRESSED_BYTES if compressed else MAX_JSON_BYTES)
        file_sha = hashlib.sha256(stored).hexdigest()
        if compressed:
            with gzip.GzipFile(fileobj=io.BytesIO(stored), mode="rb") as stream:
                decoded = stream.read(MAX_JSON_BYTES + 1)
            _release_check(len(decoded) <= MAX_JSON_BYTES, f"decompressed artifact exceeds limit: {path.name}")
        else:
            decoded = stored
        value = json.loads(decoded, object_pairs_hook=_unique_json_object)
        _release_check(isinstance(value, dict), f"artifact must be an object: {path.name}")
        _artifact_sha256(value)  # Reject NaN/Infinity even if a JSON parser accepted them.
        return value, file_sha
    except (OSError, EOFError, ValueError, RecursionError, zlib.error) as exc:
        if isinstance(exc, StudyContractError):
            raise
        raise StudyContractError(f"invalid artifact encoding: {path.name}") from None


def _git_output(root: Path, *arguments: str) -> bytes:
    try:
        completed = subprocess.run(["git", "-C", str(root), *arguments],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   check=False, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        raise StudyContractError(f"git identity check failed: {arguments[0]}") from None
    _release_check(completed.returncode == 0, f"git identity check failed: {arguments[0]}")
    return completed.stdout


def _release_relative_path(release_path: Path, value: Any) -> Path:
    _release_check(isinstance(value, str) and bool(value) and not Path(value).is_absolute(),
                   "artifact paths must be explicitly release-relative")
    return (release_path.parent / value).resolve()


def _measurement_authorization(release_path: Path, release: dict[str, Any], data: dict[str, Any],
                               protocol: dict[str, Any]) -> dict[str, Any] | None:
    """Bind a measurement-only revision without re-exporting immutable source data."""
    recorded_protocol = data["lineage"].get("event_protocol_sha256")
    if "event_protocol_sha256" in data["lineage"]:
        _release_check(_sha(recorded_protocol), "invalid recorded source protocol hash")
    required = "non_implemented_dividend_policy" in protocol or (
        recorded_protocol is not None and recorded_protocol != _artifact_sha256(protocol))
    binding = release.get("measurement_authorization")
    if "measurement_authorization" not in release and not required:
        # Older/synthetic inputs may not record a protocol; do not invent equality or rewrite their lineage.
        return None
    _release_check(isinstance(binding, dict) and set(binding) == {"relative_path", "file_sha256", "authorization_sha256"},
                   "measurement authorization binding required for revised policies")
    assert isinstance(binding, dict)
    _release_check(_sha(binding["file_sha256"]) and _sha(binding["authorization_sha256"]), "invalid measurement authorization hashes")
    authorization_path = _release_relative_path(release_path, binding["relative_path"])
    authorization, file_sha = _read_artifact(authorization_path)
    digest = binding["authorization_sha256"]
    _release_check(file_sha == binding["file_sha256"] and authorization.get("authorization_sha256") == digest
                   and _artifact_sha256({key: value for key, value in authorization.items() if key != "authorization_sha256"}) == digest,
                   "measurement authorization file/canonical hash mismatch")
    _release_check(authorization.get("schema_version") == "AshareCandidateEventStudyMeasurementAuthorization.v1"
                   and authorization.get("approved_by") == "user" and authorization.get("outcome_only") is True
                   and authorization.get("candidate_owner_commit") == CANDIDATE_OWNER_COMMIT
                   and isinstance(authorization.get("user_message"), str) and bool(authorization["user_message"].strip()),
                   "measurement authorization identity or scope mismatch")
    baseline = authorization.get("baseline_release")
    baseline_rule = authorization.get("baseline_protocol")
    _release_check(isinstance(baseline, dict) and isinstance(baseline_rule, dict), "measurement baseline bindings required")
    assert isinstance(baseline, dict) and isinstance(baseline_rule, dict)
    for bound, kind in ((baseline, "release"), (baseline_rule, "protocol")):
        _release_check(set(bound) == {"relative_path", "file_sha256", f"{kind}_sha256"}
                       and _sha(bound["file_sha256"]) and _sha(bound[f"{kind}_sha256"]), "invalid measurement baseline hash binding")
    baseline_path = _release_relative_path(authorization_path, baseline["relative_path"])
    baseline_protocol_path = _release_relative_path(authorization_path, baseline_rule["relative_path"])
    old_release, old_release_file_sha = _read_artifact(baseline_path)
    old_protocol, old_protocol_file_sha = _read_artifact(baseline_protocol_path)
    old_protocol_sha = baseline_rule["protocol_sha256"]
    _release_check(old_release_file_sha == baseline["file_sha256"]
                   and old_release.get("release_sha256") == baseline["release_sha256"]
                   and _artifact_sha256({key: value for key, value in old_release.items() if key != "release_sha256"}) == baseline["release_sha256"],
                   "measurement baseline release hash mismatch")
    _release_check(old_protocol_file_sha == baseline_rule["file_sha256"] and "protocol_sha256" not in old_protocol
                   and _artifact_sha256(old_protocol) == old_protocol_sha, "measurement baseline protocol hash mismatch")
    old_rule_binding = old_release.get("protocol")
    _release_check(old_release.get("schema_version") == RELEASE_SCHEMA
                   and old_release.get("candidate_owner_commit") == CANDIDATE_OWNER_COMMIT
                   and old_release.get("paper_only") is True and old_release.get("formal_purchase_enabled") is False
                   and isinstance(old_rule_binding, dict), "measurement baseline identity mismatch")
    assert isinstance(old_rule_binding, dict)
    _release_check(old_rule_binding.get("file_sha256") == baseline_rule["file_sha256"]
                   and old_rule_binding.get("protocol_sha256") == old_protocol_sha
                   and _release_relative_path(baseline_path, old_rule_binding.get("relative_path")) == baseline_protocol_path,
                   "baseline release/protocol binding mismatch")
    _release_check(_artifact_sha256(release["input"]) == _artifact_sha256(authorization.get("input"))
                   == _artifact_sha256(old_release.get("input")), "measurement authorization cannot replace original input or receipts")
    _release_check(recorded_protocol == old_protocol_sha and protocol.get("previous_event_protocol_sha256") == old_protocol_sha
                   and release.get("supersedes_release_sha256") == baseline["release_sha256"], "measurement baseline lineage mismatch")
    policy_keys = {"cash_precision_policy", "non_implemented_dividend_policy"}
    approved = authorization.get("approved_policies")
    _release_check(isinstance(approved, dict) and set(approved) == policy_keys, "exact approved measurement policies required")
    assert isinstance(approved, dict)
    for key in sorted(policy_keys):
        current = protocol.get(key)
        _release_check(isinstance(current, dict) and current.get("authorization_sha256") == digest,
                       f"measurement policy authorization mismatch: {key}")
        assert isinstance(current, dict)
        _release_check(_artifact_sha256({field: value for field, value in current.items() if field != "authorization_sha256"})
                       == _artifact_sha256(approved[key]), f"measurement policy differs from authorization: {key}")
    old_cash = old_protocol.get("cash_precision_policy")
    _release_check(isinstance(old_cash, dict), "baseline cash precision policy required")
    assert isinstance(old_cash, dict)
    mutable_cash = {"max_absolute_per_share", "authorization_sha256"}
    _release_check(_artifact_sha256({key: value for key, value in old_cash.items() if key not in mutable_cash})
                   == _artifact_sha256({key: value for key, value in protocol["cash_precision_policy"].items() if key not in mutable_cash}),
                   "measurement revision cannot change relative, settlement or other cash precision rules")
    mutable_protocol = policy_keys | {"revision", "experiment_id", "previous_event_protocol_sha256"}
    _release_check(_artifact_sha256({key: value for key, value in old_protocol.items() if key not in mutable_protocol})
                   == _artifact_sha256({key: value for key, value in protocol.items() if key not in mutable_protocol}),
                   "measurement revision changed an unapproved protocol field")
    return binding


def validate_release(release_path: Path) -> dict[str, Any]:
    """Read-only identity/file/contract validation; never calculate returns."""
    release_path = release_path.resolve()
    release, _ = _read_artifact(release_path)
    release_sha = release.get("release_sha256")
    _release_check(_sha(release_sha) and release_sha == _artifact_sha256(
        {key: value for key, value in release.items() if key != "release_sha256"}), "release hash mismatch")
    assert isinstance(release_sha, str)
    _release_check(release.get("schema_version") == RELEASE_SCHEMA and release.get("paper_only") is True
                   and release.get("formal_purchase_enabled") is False, "unapproved release schema or purchase posture")
    execution = release.get("execution_fork")
    _release_check(isinstance(execution, dict), "execution_fork is required")
    assert isinstance(execution, dict)
    commit = execution.get("commit")
    origins = execution.get("accepted_origin_urls")
    _release_check(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit) is not None,
                   "execution commit must be a full git SHA")
    assert isinstance(commit, str)
    _release_check(execution.get("repository") == FORK_REPOSITORY
                   and execution.get("upstream_repository") == UPSTREAM_REPOSITORY
                   and execution.get("upstream_commit") == UPSTREAM_COMMIT
                   and isinstance(origins, list) and all(isinstance(item, str) for item in origins)
                   and len(origins) == 2 and set(origins) == ACCEPTED_ORIGIN_URLS,
                   "repository identity or accepted origins drifted")
    _release_check(release.get("candidate_owner_commit") == CANDIDATE_OWNER_COMMIT,
                   "candidate owner commit drifted; never regenerate historical candidates here")
    allowed = release.get("allowed_changes_since_candidate")
    code_hashes = release.get("code_files_sha256")
    _release_check(isinstance(allowed, list) and all(isinstance(item, str) for item in allowed)
                   and len(allowed) == 2 and set(allowed) == MEASUREMENT_CODE_FILES
                   and isinstance(code_hashes, dict) and set(code_hashes) == MEASUREMENT_CODE_FILES,
                   "only the two approved measurement files may differ from the candidate owner")
    assert isinstance(code_hashes, dict)
    root = Path(__file__).resolve().parents[1]
    _release_check(_git_output(root, "rev-parse", "HEAD").decode().strip() == commit, "execution HEAD mismatch")
    _release_check(_git_output(root, "config", "--get", "remote.origin.url").decode().strip() in ACCEPTED_ORIGIN_URLS,
                   "origin is not the approved Berkshire fork")
    for ancestor in (UPSTREAM_COMMIT, CANDIDATE_OWNER_COMMIT):
        _git_output(root, "merge-base", "--is-ancestor", ancestor, commit)
    _release_check(not _git_output(root, "status", "--porcelain=v1", "-z", "--untracked-files=no"),
                   "tracked fork working tree is not clean")
    changed = _git_output(root, "diff", "--name-only", "--no-renames", "-z", f"{CANDIDATE_OWNER_COMMIT}..{commit}", "--")
    _release_check(set(filter(None, changed.decode().split("\0"))) <= MEASUREMENT_CODE_FILES,
                   "unapproved changes since the frozen candidate owner")
    for relative in sorted(MEASUREMENT_CODE_FILES):
        expected = code_hashes[relative]
        current = _bounded_file(root / relative, MAX_COMPRESSED_BYTES)
        committed = _git_output(root, "show", f"{commit}:{relative}")
        _release_check(_sha(expected) and hashlib.sha256(current).hexdigest() == expected
                       and hashlib.sha256(committed).hexdigest() == expected,
                       f"working/committed code hash mismatch: {relative}")
    source = release.get("input")
    rule_file = release.get("protocol")
    _release_check(isinstance(source, dict) and isinstance(rule_file, dict), "input and protocol bindings are required")
    assert isinstance(source, dict) and isinstance(rule_file, dict)
    for binding, keys in ((source, ("file_sha256", "input_sha256", "raw_receipt_sha256", "candidate_receipt_sha256")),
                          (rule_file, ("file_sha256", "protocol_sha256"))):
        _release_check(all(_sha(binding.get(key)) for key in keys), "invalid input/protocol hash binding")
    data, data_file_sha = _read_artifact(_release_relative_path(release_path, source.get("relative_path")))
    protocol, protocol_file_sha = _read_artifact(_release_relative_path(release_path, rule_file.get("relative_path")))
    _release_check(data_file_sha == source["file_sha256"] and protocol_file_sha == rule_file["file_sha256"],
                   "input/protocol file hash mismatch")
    _release_check(data.get("input_sha256") == source["input_sha256"] == _artifact_sha256(
        {key: value for key, value in data.items() if key != "input_sha256"}), "input canonical hash mismatch")
    _release_check("protocol_sha256" not in protocol and _artifact_sha256(protocol) == rule_file["protocol_sha256"],
                   "protocol canonical hash mismatch; protocol must not contain a self-hash")
    lineage = data.get("lineage")
    _release_check(isinstance(lineage, dict), "input lineage is required")
    assert isinstance(lineage, dict)
    receipt = lineage.get("candidate_receipt")
    _release_check(lineage.get("candidate_owner_commit") == CANDIDATE_OWNER_COMMIT
                   and lineage.get("asv3_strategy_used") is False
                   and lineage.get("raw_receipt_sha256") == source["raw_receipt_sha256"]
                   and isinstance(receipt, dict) and receipt.get("receipt_sha256") == source["candidate_receipt_sha256"],
                   "input candidate/raw receipt lineage or strategy boundary mismatch")
    measurement_authorization = _measurement_authorization(release_path, release, data, protocol)
    _validate(data, protocol)
    symbols = {candidate["symbol"] for period in data["periods"] for candidate in period["candidates"]}
    suspension_rows, _ = _approved_suspension_rows(data, protocol, symbols)
    _approved_missing_suspension_rows(data, protocol, symbols, suspension_rows)
    _, action_audit = _approved_action_facts(data, protocol, symbols)
    non_implemented_audit = _non_implemented_dividend_audit(data, protocol.get("non_implemented_dividend_policy"), symbols)
    for key, actual in (("expected_period_count", len(data["periods"])),
                        ("expected_candidate_slots", sum(len(period["candidates"]) for period in data["periods"]))):
        _release_check(type(release.get(key)) is int and release[key] > 0 and release[key] == actual,
                       f"released sample count mismatch: {key}")
    result_path = _release_relative_path(release_path, release.get("output_directory")) / release_sha / "result.json"
    result_lineage = {
        "release_sha256": release_sha, "execution_fork": execution,
        "candidate_owner_commit": CANDIDATE_OWNER_COMMIT, "code_files_sha256": code_hashes,
        "input": source, "protocol": rule_file,
    }
    if measurement_authorization is not None:
        result_lineage["measurement_authorization"] = measurement_authorization
    return {"release": release, "input": data, "protocol": protocol,
            "result_path": result_path, "result_lineage": result_lineage,
            "non_implemented_dividend_audit": non_implemented_audit,
            "cash_precision_preflight": action_audit.get("cash_precision_preflight")}


def _write_result_exclusive(path: Path, result: dict[str, Any]) -> None:
    """Publish complete bytes atomically; never replace an earlier result."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=".result-", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(result, stream, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _preflight_alarm_result(context: dict[str, Any], *, execute: bool) -> dict[str, Any]:
    release = context["release"]
    non_implemented = context.get("non_implemented_dividend_audit")
    non_implemented_blocked = bool(non_implemented and non_implemented["disposition_counts"].get("BLOCKED"))
    path = context["result_path"].with_name("preflight-alarm.json")
    _release_check(not path.is_symlink(), "preflight alarm must not be a symlink")
    _release_check(not context["result_path"].exists() and not context["result_path"].is_symlink(),
                   "preflight alarm conflicts with an existing result; neither is overwritten")
    alarm = {"schema_version": "CandidateOutcomePreflightAlarm.v1" if non_implemented_blocked else "CashDividendPrecisionPreflightAlarm.v1", "status": "BLOCKED",
             "lineage": context["result_lineage"], "cash_precision_preflight": context["cash_precision_preflight"],
             "expected_period_count": release["expected_period_count"], "expected_candidate_slots": release["expected_candidate_slots"],
             "expected_event_count": release["expected_candidate_slots"] * len(context["protocol"]["horizons_sessions"]),
             "returns_computed": 0, "model_calls_made": 0, "network_calls_made": 0,
             "paper_only": True, "formal_purchase_enabled": False}
    if non_implemented is not None:
        alarm["non_implemented_dividend_audit"] = non_implemented
    alarm["alarm_sha256"] = _artifact_sha256(alarm)
    reused = path.exists()
    if execute and not reused:
        try:
            _write_result_exclusive(path, alarm)
        except FileExistsError:
            reused = True
    if path.exists():
        _release_check(not path.is_symlink(), "preflight alarm must not be a symlink")
        saved, _ = _read_artifact(path)
        _release_check(_artifact_sha256(saved) == _artifact_sha256(alarm), "saved preflight alarm mismatch; refusing overwrite")
    return {"status": "BLOCKED", "stage": "non_implemented_dividend_preflight" if non_implemented_blocked else "cash_precision_preflight", "release_sha256": release["release_sha256"],
            "alarm_sha256": alarm["alarm_sha256"], "alarm_path": str(path), "alarm_saved": path.exists(),
            "reused_existing_alarm": reused, "return_calculation_executed": False, "returns_computed": 0,
            "expected_period_count": alarm["expected_period_count"], "expected_candidate_slots": alarm["expected_candidate_slots"],
            "expected_event_count": alarm["expected_event_count"], "cash_precision_preflight": context["cash_precision_preflight"],
            "formal_purchase_enabled": False,
            **({"non_implemented_dividend_audit": non_implemented} if non_implemented is not None else {})}


def _validate_saved_point_event(row: dict[str, Any]) -> None:
    _release_check(isinstance(row.get("status"), str)
                   and row["status"] in {"COMPLETE", "ENTRY_NOT_EXECUTED_CASH", "BLOCKED"}
                   and all(key in row for key in RETURN_METRICS), "invalid saved event return fields")
    if row["status"] == "BLOCKED":
        blocker = row.get("blocker")
        _release_check(all(row[key] is None for key in RETURN_METRICS) and isinstance(blocker, dict)
                       and isinstance(blocker.get("code"), str) and isinstance(blocker.get("detail"), str),
                       "blocked saved event has valued returns or missing blocker")
        return
    _release_check(row.get("blocker") is None, "complete saved event has a blocker")
    for key in RETURN_METRICS:
        value = row[key]
        _release_check(isinstance(value, str), f"invalid saved event return: {key}")
        try:
            number = Decimal(value)
        except InvalidOperation:
            raise StudyContractError(f"invalid saved event return: {key}") from None
        _release_check(number.is_finite(), f"nonfinite saved event return: {key}")


def _validate_saved_precision_event(row: dict[str, Any], preflight: dict[str, Any], protocol: dict[str, Any]) -> None:
    _release_check(isinstance(row.get("symbol"), str) and isinstance(row.get("status"), str), "invalid saved precision event identity")
    records = row.get("precision_adjustments")
    _release_check(isinstance(records, list) and all(isinstance(item, dict) for item in records), "invalid saved precision records")
    assert isinstance(records, list)
    sources = {(item["ts_code"], item["ex_date"], item["raw_row_sha256"]): item for item in preflight["precision_adjustments"]}
    cumulative = ZERO
    identities = []
    alarm = None
    try:
        for record in records:
            _release_check(all(isinstance(record.get(key), str) for key in ("ts_code", "ex_date", "raw_row_sha256")),
                           "invalid saved precision source identity")
            identity = (record["ts_code"], record["ex_date"], record["raw_row_sha256"])
            _release_check(identity in sources and identity[0] == row["symbol"] and alarm is None,
                           "unapproved or post-alarm saved precision record")
            shares = _number(record.get("entitled_shares"), "precision entitled shares", positive=True)
            _release_check(shares == shares.to_integral_value(), "invalid saved precision share quantity")
            bonus_notional = _number(record.get("unchanged_bonus_taxable_notional_cny"), "bonus taxable notional")
            source = sources[identity]
            taxable = bonus_notional > 0 or any(_money(shares * _number(source[key], key)) > 0
                                                for key in ("raw_cash_div_tax", "issuer_cash_div_tax"))
            exit_day = row.get("actual_exit_date")
            if exit_day is None:
                attempts = row.get("exit_attempts")
                _release_check(isinstance(attempts, list) and bool(attempts) and isinstance(attempts[-1], dict),
                               "missing saved precision settlement date")
                assert isinstance(attempts, list)
                exit_day = attempts[-1].get("date")
            entry_day = row.get("actual_entry_date")
            _release_check(isinstance(entry_day, str) and isinstance(exit_day, str), "invalid saved precision holding dates")
            assert isinstance(entry_day, str) and isinstance(exit_day, str)
            tax_rate = _dividend_tax_rate(entry_day, exit_day, protocol) if taxable else ZERO
            expected = _cash_precision_impact(source, shares, tax_rate, bonus_notional, cumulative)
            _release_check(_artifact_sha256(record) == _artifact_sha256(expected), "saved precision settlement audit mismatch")
            cumulative = Decimal(expected["cumulative_settlement_impact_cny"])
            identities.append(identity)
            if expected["settlement_status"] == "BLOCKED":
                alarm = _cash_precision_settlement_alarm(expected)
        _release_check(identities == sorted(set(identities)), "duplicate or unordered saved precision records")
        _release_check(row.get("precision_cumulative_settlement_difference_cny") == _text(cumulative)
                       and row.get("precision_alarm") == alarm, "saved precision cumulative limit or alarm mismatch")
        if alarm:
            blocker = row.get("blocker")
            _release_check(row["status"] == "BLOCKED" and isinstance(blocker, dict) and blocker.get("code") == alarm["code"],
                           "saved precision cap breach is not blocked")
        if row["status"] in {"COMPLETE", "ENTRY_NOT_EXECUTED_CASH"}:
            actions = row.get("corporate_actions")
            _release_check(isinstance(actions, list) and all(isinstance(item, dict) for item in actions), "missing saved action audits")
            assert isinstance(actions, list)
            _release_check(all((action.get("ex_date") is None or isinstance(action.get("ex_date"), str))
                               and (action.get("raw_row_sha256") is None or isinstance(action.get("raw_row_sha256"), str))
                               for action in actions), "invalid saved precision action identity")
            adjusted_actions = [action for action in actions if (row["symbol"], action.get("ex_date"), action.get("raw_row_sha256")) in sources]
            _release_check([(row["symbol"], action["ex_date"], action["raw_row_sha256"]) for action in adjusted_actions] == identities,
                           "saved precision records omit or invent an entitled action")
            for action, record in zip(adjusted_actions, records):
                bonus_shares = _number(action.get("bonus_shares_allocated"), "bonus shares allocated")
                bonus_basis = _number(action.get("bonus_share_taxable_value_per_share"), "bonus share tax basis") if bonus_shares else ZERO
                _release_check(action.get("entitled_shares") == record["entitled_shares"]
                               and action.get("dividend_tax_rate") == record["dividend_tax_rate"]
                               and action.get("evidence_source_sha256") == record["source_sha256"]
                               and _number(action.get("cash_div_tax_per_original_share"), "cash_div_tax") == _number(record["issuer_cash_div_tax"], "issuer_cash_div_tax")
                               and bonus_shares * bonus_basis == Decimal(record["unchanged_bonus_taxable_notional_cny"]),
                               "saved precision amounts differ from actual holder action audit")
    except (OutcomeBlocked, DecimalException) as exc:
        raise StudyContractError(f"invalid saved precision audit: {exc}") from None


def _validate_saved_result(result: dict[str, Any], context: dict[str, Any]) -> None:
    _release_check(_sha(result.get("result_sha256")) and result["result_sha256"] == _artifact_sha256(
        {key: value for key, value in result.items() if key != "result_sha256"}), "saved result hash mismatch; refusing overwrite")
    _release_check(result.get("schema_version") == SCHEMA_VERSION and result.get("lineage") == context["result_lineage"]
                   and result.get("paper_only") is True and result.get("formal_purchase_enabled") is False
                   and result.get("model_calls_made") == 0 and result.get("network_calls_made") == 0,
                   "saved result identity mismatch; refusing overwrite")
    events = result.get("events")
    _release_check(isinstance(events, list) and all(isinstance(row, dict) for row in events), "invalid saved event rows")
    assert isinstance(events, list)
    non_implemented = context.get("non_implemented_dividend_audit")
    if non_implemented is not None:
        _release_check(_artifact_sha256(result.get("non_implemented_dividend_audit")) == _artifact_sha256(non_implemented),
                       "saved non-implemented dividend audit mismatch; refusing overwrite")
    else:
        _release_check("non_implemented_dividend_audit" not in result, "saved result includes an unapproved non-implemented dividend policy")
    pre_entry_gift_audit = _pre_entry_share_gift_audit(context["input"], context["protocol"])
    if pre_entry_gift_audit is not None:
        _release_check(_artifact_sha256(result.get("pre_entry_share_gift_audit")) == _artifact_sha256(pre_entry_gift_audit),
                       "saved pre-entry share gift audit mismatch; refusing overwrite")
    else:
        _release_check("pre_entry_share_gift_audit" not in result, "saved result includes an unapproved pre-entry share gift policy")
    if result.get("execution_error"):
        _release_check(result.get("status") == "BLOCKED" and not events and result.get("event_count") == 0,
                       "invalid saved execution error")
        return
    for key, count in (("frozen_period_count", len(context["input"]["periods"])),
                       ("frozen_candidate_slots", sum(len(period["candidates"]) for period in context["input"]["periods"]))):
        _release_check(type(result.get(key)) is int and result[key] == count, f"saved {key} mismatch")
    expected = [(period["as_of"], candidate["symbol"], _candidate_rank(candidate), horizon,
                 period["freeze_at"], period["candidate_output_sha256"])
                for period in context["input"]["periods"] for horizon in context["protocol"]["horizons_sessions"]
                for candidate in period["candidates"]]
    actual = [(row.get("as_of"), row.get("symbol"), row.get("candidate_rank"), row.get("horizon_sessions"),
               row.get("freeze_at"), row.get("candidate_output_sha256")) for row in events]
    _release_check(all(isinstance(row.get("status"), str) for row in events), "invalid saved event status")
    counts = Counter(row.get("status") for row in events)
    _release_check(actual == expected and type(result.get("event_count")) is int and result["event_count"] == len(expected)
                   and set(counts) <= {"COMPLETE", "COMPLETE_INTERVAL", "ENTRY_NOT_EXECUTED_CASH", "BLOCKED"}
                   and result.get("status_counts") == dict(counts), "saved event identities or counts mismatch")
    expected_status = "BLOCKED" if counts["BLOCKED"] else "COMPLETED_INTERVAL" if counts["COMPLETE_INTERVAL"] else "COMPLETED"
    _release_check(result.get("status") == expected_status, "saved result status mismatch")
    preflight = context.get("cash_precision_preflight")
    for row in events:
        precision_points = list(row["scenario_results"].values()) if isinstance(row.get("scenario_results"), dict) else [row]
        if preflight is not None:
            for point in precision_points:
                _release_check(isinstance(point, dict), "invalid saved precision event")
                _validate_saved_precision_event(point, preflight, context["protocol"])
        else:
            _release_check(all(isinstance(point, dict) and "precision_adjustments" not in point for point in precision_points),
                           "saved result includes an unapproved precision policy")
        if "scenario_results" not in row:
            _validate_saved_point_event(row)
            continue
        scenarios = row.get("scenario_results")
        _release_check(row["status"] in {"BLOCKED", "COMPLETE_INTERVAL"} and isinstance(scenarios, dict)
                       and set(scenarios) == set(FRACTIONAL_SCENARIOS)
                       and all(isinstance(value, dict) for value in scenarios.values()), "invalid saved scenario event")
        assert isinstance(scenarios, dict)
        for value in scenarios.values():
            _validate_saved_point_event(value)
        try:
            combined = _merge_scenario_events(scenarios["floor"], scenarios["ceil"])
        except DecimalException:
            raise StudyContractError("invalid saved scenario arithmetic") from None
        _release_check(_artifact_sha256(row) == _artifact_sha256(combined), "saved scenario event or interval mismatch")
    try:
        period_summaries, horizon_summaries = _summaries_from_events(
            events, context["input"]["periods"], context["protocol"]["horizons_sessions"])
    except DecimalException:
        raise StudyContractError("invalid saved return aggregate arithmetic") from None
    for key, expected_summaries in (("period_horizon_summaries", period_summaries), ("horizon_summaries", horizon_summaries)):
        saved = result.get(key)
        _release_check(isinstance(saved, list) and len(saved) == len(expected_summaries), f"saved {key} count mismatch")
        assert isinstance(saved, list)
        for stored, expected_summary in zip(saved, expected_summaries):
            _release_check(isinstance(stored, dict), f"invalid saved {key}")
            normalized = dict(stored)
            # Pre-interval point results omitted these two optional null fields.
            for optional in ("scenario_means", "mean_intervals"):
                if optional in expected_summary and expected_summary[optional] is None:
                    normalized.setdefault(optional, None)
            _release_check(_artifact_sha256(normalized) == _artifact_sha256(expected_summary), f"saved {key} values or denominators mismatch")
    if preflight is not None:
        expected_precision = {"preflight": preflight, "summary": _precision_warning_summary(events, preflight)}
        _release_check(result.get("cash_precision_audit") == expected_precision, "saved cash precision audit or warning counts mismatch")
    else:
        _release_check("cash_precision_audit" not in result, "saved result uses a precision policy absent from this release")


def run_release(release_path: Path, *, execute: bool = False) -> dict[str, Any]:
    """Default dry-run; execution is explicit and an existing result is immutable."""
    _release_check(type(execute) is bool, "execution flag must be an explicit boolean")
    context = validate_release(release_path)
    release, path = context["release"], context["result_path"]
    precision_preflight = context["cash_precision_preflight"]
    non_implemented = context.get("non_implemented_dividend_audit")
    if (precision_preflight and precision_preflight["alarms"]) or (non_implemented and non_implemented["disposition_counts"].get("BLOCKED")):
        return _preflight_alarm_result(context, execute=execute)
    _release_check(not path.with_name("preflight-alarm.json").exists(), "unexpected preflight alarm for this release; refusing result execution")
    existing = None
    if path.exists():
        _release_check(not path.is_symlink(), "result must not be a symlink")
        existing, _ = _read_artifact(path)
        _validate_saved_result(existing, context)
    if not execute:
        return {"status": "DRY_RUN_VALIDATED", "release_sha256": release["release_sha256"],
                "expected_period_count": release["expected_period_count"],
                "expected_candidate_slots": release["expected_candidate_slots"],
                "return_calculation_executed": False, "existing_result_status": existing.get("status") if existing else None,
                "result_path": str(path), "formal_purchase_enabled": False,
                **({"non_implemented_dividend_summary": {key: non_implemented[key] for key in
                   ("policy_sha256", "source_row_count", "distinct_row_count", "disposition_counts")}} if non_implemented is not None else {})}
    reused = existing is not None
    if existing is None:
        try:
            result = run_study(context["input"], context["protocol"])
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            result = {"schema_version": SCHEMA_VERSION, "status": "BLOCKED", "execution_error": f"{type(exc).__name__}: {exc}",
                      "expected_event_count": release["expected_candidate_slots"] * len(context["protocol"]["horizons_sessions"]),
                      "event_count": 0, "events": [], "status_counts": {}, "horizon_summaries": [],
                      "model_calls_made": 0, "network_calls_made": 0, "formal_purchase_enabled": False}
            if non_implemented is not None:
                result["non_implemented_dividend_audit"] = non_implemented
            pre_entry_gift_audit = _pre_entry_share_gift_audit(context["input"], context["protocol"])
            if pre_entry_gift_audit is not None:
                result["pre_entry_share_gift_audit"] = pre_entry_gift_audit
        result["lineage"], result["paper_only"] = context["result_lineage"], True
        result["result_sha256"] = _artifact_sha256(result)
        _validate_saved_result(result, context)
        try:
            _write_result_exclusive(path, result)
        except FileExistsError:
            concurrent, _ = _read_artifact(path)
            _validate_saved_result(concurrent, context)
            _release_check(concurrent["result_sha256"] == result["result_sha256"], "concurrent result conflicts; neither result was overwritten")
            reused = True
    else:
        result = existing
    summary = {"status": result["status"], "release_sha256": release["release_sha256"],
               "result_sha256": result["result_sha256"], "result_path": str(path), "reused_existing_result": reused,
               "return_calculation_executed": existing is None, "event_count": result["event_count"],
               "status_counts": result["status_counts"], "formal_purchase_enabled": False}
    if "cash_precision_audit" in result:
        summary["cash_precision_summary"] = result["cash_precision_audit"]["summary"]
    if non_implemented is not None:
        summary["non_implemented_dividend_summary"] = {key: non_implemented[key] for key in
            ("policy_sha256", "source_row_count", "distinct_row_count", "disposition_counts")}
    if result["status"] in {"COMPLETED", "COMPLETED_INTERVAL"}:
        summary["horizon_summaries"] = result["horizon_summaries"]
    else:
        summary["blocked_event_reason_counts"] = result.get("blocked_event_reason_counts", {})
        if result.get("execution_error"):
            summary["execution_error"] = result["execution_error"]
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Frozen Berkshire candidate event study; read-only validation unless --execute is supplied.")
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--execute", action="store_true", help="calculate and save this exact validated release once")
    args = parser.parse_args(argv)
    try:
        summary = run_release(args.release, execute=args.execute)
    except (StudyContractError, OSError) as exc:
        summary = {"status": "BLOCKED", "error": str(exc), "formal_purchase_enabled": False}
    print(json.dumps(summary, ensure_ascii=True, sort_keys=True, allow_nan=False))
    return 2 if summary["status"] == "BLOCKED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
