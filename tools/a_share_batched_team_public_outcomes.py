#!/usr/bin/env python3
"""Credential-free BaoStock outcome source for a frozen Berkshire Top10.

BaoStock supplies unadjusted bars, trading status, ST status and implemented
corporate actions.  Main-board price limits are deterministically reconstructed
from the reported raw pre-close and the contemporaneous 10%/5% ST rule.  Raw
provider rows are saved before normalization.  No selection or model code runs.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import importlib
import json
from pathlib import Path
from typing import Any, cast

import a_share_batched_team_return as B
import a_share_candidate_event_study as E
import a_share_top10_research as R


SOURCE_ID = "baostock_python_query"
SOURCE_URL = "http://www.baostock.com"
HISTORY_FIELDS = "date,open,high,low,close,preclose,volume,amount,tradestatus,isST"


def _number(value: Any, label: str, *, allow_empty_zero: bool = False) -> Decimal:
    if allow_empty_zero and value in (None, ""):
        return Decimal(0)
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise R.ContractError("INVALID_PUBLIC_VALUE:" + label) from None
    R.require(result.is_finite(), "INVALID_PUBLIC_VALUE:" + label)
    return result


def _day(value: Any, label: str) -> str:
    text = str(value or "")[:10].replace("-", "")
    R.require(len(text) == 8 and text.isdigit(), "INVALID_PUBLIC_DATE:" + label)
    return text


def _code(symbol: str) -> str:
    code, suffix = symbol.split(".")
    R.require(suffix in {"SH", "SZ"} and code.startswith(("600", "601", "603", "605", "000", "001", "002", "003")),
              "PUBLIC_SOURCE_ONLY_SUPPORTS_MAINBOARD")
    return f"{suffix.lower()}.{code}"


def _snapshot(path: Path, value: dict[str, Any]) -> None:
    body = {key: item for key, item in value.items() if key != "payload_sha256"}
    value = {**body, "payload_sha256": R.digest(body)}
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    B.save(path, value)


def _load_snapshot(path: Path, expected_query: dict[str, Any]) -> dict[str, Any]:
    value = R.parse_response(path.read_bytes())
    digest = value.get("payload_sha256")
    R.require(digest == R.digest({key: item for key, item in value.items() if key != "payload_sha256"})
              and value.get("query") == expected_query and value.get("source_id") == SOURCE_ID
              and isinstance(value.get("rows"), list), "PUBLIC_SNAPSHOT_CHANGED")
    return value


def build_manifest(frozen: dict[str, Any], capital: dict[str, Any], sessions: list[str]) -> dict[str, Any]:
    days = B.validate_frozen(frozen, capital)
    scope = capital.get("outcome_security_scope", "funded_top5")
    R.require(scope in {"funded_top5", "ordered_top10"}, "INVALID_OUTCOME_SECURITY_SCOPE")
    horizon = max(capital["measurement_horizons_trading_days"])
    delay = capital["maximum_exit_delay_trading_days"]
    coverage: dict[str, tuple[str, str]] = {}
    selected_rows = 0
    for day in days:
        signal = day["day"]
        R.require(signal in sessions, "FREEZE_NOT_TRADING_SESSION")
        index = sessions.index(signal)
        R.require(index >= 8 and index + horizon + 1 + delay < len(sessions),
                  "OUTCOME_CALENDAR_INCOMPLETE")
        start, end = sessions[index - 8], sessions[index + horizon + 1 + delay]
        candidates = day[scope]
        selected_rows += len(candidates)
        for candidate in candidates:
            symbol = candidate["symbol"]
            previous = coverage.get(symbol)
            coverage[symbol] = (start, end) if previous is None else (
                min(previous[0], start), max(previous[1], end),
            )
    queries = []
    for symbol in sorted(coverage):
        start, end = coverage[symbol]
        queries.append({"kind": "unadjusted_history", "ts_code": symbol, "provider_code": _code(symbol),
                        "start_date": start, "end_date": end, "fields": HISTORY_FIELDS, "adjustflag": "3"})
        for year in range(int(start[:4]), int(end[:4]) + 1):
            queries.append({"kind": "implemented_dividends", "ts_code": symbol, "provider_code": _code(symbol),
                            "year": str(year), "year_type": "operate"})
    R.require(len({R.digest(query) for query in queries}) == len(queries), "DUPLICATE_PUBLIC_QUERY")
    return {
        "schema": "BerkshireBatchedTop10PublicOutcomeQueries.v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "frozen_top10_release_sha256": frozen["release_sha256"],
        "capital_protocol_sha256": R.digest(capital),
        "source_id": SOURCE_ID, "source_url": SOURCE_URL, "credential_required": False,
        "queries": queries, "query_count": len(queries), "queries_sha256": R.digest(queries),
        "security_scope": scope, "selected_row_count": selected_rows,
        "unique_security_count": len(coverage), "overlapping_symbol_ranges_coalesced": True,
        "raw_rows_saved_before_normalization": True,
        "price_limit_derivation": "mainboard preclose times 1.10/0.90; ST times 1.05/0.95; CNY0.01 ROUND_HALF_UP",
        "candidate_membership_changed": False, "outcomes_used_for_selection": False,
        "automatic_retry_allowed": False, "fallback_model_allowed": False,
        "model_calls": 0, "formal_purchase_enabled": False,
    }


def prepare(run: Path, frozen_path: Path, capital_path: Path) -> dict[str, Any]:
    frozen = R.parse_response(frozen_path.read_bytes())
    capital = R.parse_response(capital_path.read_bytes())
    neutral, _ = B.load_neutral_calendar(capital, R.ROOT.parent.parent)
    proposed = build_manifest(frozen, capital, neutral["calendar_sessions"])
    run.mkdir(parents=True, exist_ok=True)
    path = run / "public-outcome-query-manifest.json"
    if path.exists():
        saved = R.parse_response(path.read_bytes())
        for key in proposed:
            if key != "created_at":
                R.require(saved.get(key) == proposed[key], "PUBLIC_QUERY_MANIFEST_CHANGED")
        return saved
    B.save(path, proposed)
    return proposed


def _query_rows(result: Any, code: str) -> list[dict[str, Any]]:
    R.require(str(getattr(result, "error_code", "")) == "0", "PUBLIC_PROVIDER_QUERY_FAILED:" + code)
    rows = []
    while result.next():
        rows.append(dict(zip(result.fields, result.get_row_data(), strict=True)))
    return rows


def collect(run: Path) -> dict[str, Any]:
    manifest = R.parse_response((run / "public-outcome-query-manifest.json").read_bytes())
    R.require(manifest.get("queries_sha256") == R.digest(manifest.get("queries")), "PUBLIC_QUERY_MANIFEST_CHANGED")
    failure_path = run / "public-outcome-collection-failure.json"
    R.require(not failure_path.exists(), "PUBLIC_COLLECTION_FAILURE_REQUIRES_MANUAL_DECISION")
    bs = importlib.import_module("baostock")
    login = bs.login()
    R.require(str(login.error_code or "") == "0", "PUBLIC_PROVIDER_LOGIN_FAILED")
    completed = 0
    try:
        for query in manifest["queries"]:
            target = run / "public-outcomes" / (R.digest(query) + ".json")
            if target.exists():
                _load_snapshot(target, query)
                completed += 1
                continue
            try:
                if query["kind"] == "unadjusted_history":
                    response = bs.query_history_k_data_plus(
                        query["provider_code"], query["fields"],
                        start_date=f"{query['start_date'][:4]}-{query['start_date'][4:6]}-{query['start_date'][6:]}",
                        end_date=f"{query['end_date'][:4]}-{query['end_date'][4:6]}-{query['end_date'][6:]}",
                        frequency="d", adjustflag=query["adjustflag"],
                    )
                else:
                    response = bs.query_dividend_data(code=query["provider_code"], year=query["year"], yearType=query["year_type"])
                rows = _query_rows(response, R.digest(query))
                _snapshot(target, {
                    "schema": "BerkshirePublicOutcomeRawSnapshot.v1", "source_id": SOURCE_ID,
                    "source_url": SOURCE_URL, "package_version": getattr(bs, "__version__", "unknown"),
                    "fetched_at": datetime.now(timezone.utc).isoformat(), "query": query, "rows": rows,
                    "credential_sent": False, "provider_attempt": 1, "retry_used": False,
                })
                completed += 1
            except Exception as exc:
                failure = {
                    "schema": "BerkshirePublicOutcomeFailure.v1", "status": "PAUSED",
                    "failed_query_sha256": R.digest(query), "failed_query": query,
                    "error_class": type(exc).__name__, "completed_queries": completed,
                    "credential_sent": False, "retry_used": False, "formal_purchase_enabled": False,
                }
                B.save(failure_path, failure)
                raise R.ContractError("PUBLIC_COLLECTION_PAUSED:" + type(exc).__name__) from None
    finally:
        bs.logout()
    result = {
        "schema": "BerkshirePublicOutcomeCollectionReceipt.v1", "status": "COLLECTED",
        "query_count": len(manifest["queries"]), "completed_queries": completed,
        "manifest_sha256": R.digest(manifest), "credential_sent": False,
        "retry_used": False, "model_calls": 0, "formal_purchase_enabled": False,
    }
    B.save(run / "public-outcome-collection-receipt.json", result)
    return result


def _history_rows(snapshot: dict[str, Any], symbol: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    daily, limits, suspensions = [], [], []
    for raw in snapshot["rows"]:
        day, status = _day(raw.get("date"), "history.date"), str(raw.get("tradestatus"))
        R.require(status in {"0", "1"}, "UNKNOWN_PUBLIC_TRADE_STATUS")
        if status == "0":
            suspensions.append({"ts_code": symbol, "trade_date": day, "suspend_type": "S", "suspend_timing": None})
            continue
        values = {field: _number(raw.get(source), day + "." + source) for field, source in (
            ("open", "open"), ("high", "high"), ("low", "low"), ("close", "close"), ("pre_close", "preclose"),
        )}
        volume_shares = _number(raw.get("volume"), day + ".volume")
        R.require(volume_shares > 0 and all(value > 0 for value in values.values()), "INVALID_TRADED_PUBLIC_BAR")
        daily.append({
            "ts_code": symbol, "trade_date": day, **{key: str(value) for key, value in values.items()},
            "vol": str(volume_shares / Decimal(100)), "amount": str(_number(raw.get("amount"), day + ".amount")),
            "adjustment": "raw_unadjusted", "source": SOURCE_ID,
        })
        is_st = str(raw.get("isST"))
        R.require(is_st in {"0", "1"}, "UNKNOWN_PUBLIC_ST_STATUS")
        rate = Decimal("0.05") if is_st == "1" else Decimal("0.10")
        preclose = values["pre_close"]
        limits.append({
            "ts_code": symbol, "trade_date": day, "pre_close": str(preclose),
            "up_limit": str((preclose * (Decimal(1) + rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "down_limit": str((preclose * (Decimal(1) - rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "source": "deterministic_mainboard_exchange_rule_from_baostock_preclose_and_isST",
        })
    return daily, limits, suspensions


def _dividend_rows(
    snapshots: list[dict[str, Any]],
    symbol: str,
    duplicate_audit: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    rows = []
    for snapshot in snapshots:
        for raw in snapshot["rows"]:
            ex_date = _day(raw.get("dividOperateDate"), "dividend.operate")
            record = _day(raw.get("dividRegistDate"), "dividend.record")
            cash_gross = _number(raw.get("dividCashPsBeforeTax"), "dividend.cash", allow_empty_zero=True)
            stock = _number(raw.get("dividStocksPs"), "dividend.stock", allow_empty_zero=True)
            reserve = _number(raw.get("dividReserveToStockPs"), "dividend.reserve", allow_empty_zero=True)
            pay_raw = raw.get("dividPayDate")
            pay = _day(pay_raw, "dividend.pay") if pay_raw else None
            list_raw = raw.get("dividStockMarketDate")
            list_day = _day(list_raw, "dividend.stock_market") if list_raw else None
            rows.append({
                "ts_code": symbol, "end_date": ex_date, "ann_date": raw.get("dividPreNoticeDate") or ex_date,
                "div_proc": "实施", "stk_div": str(stock + reserve), "stk_bo_rate": str(stock),
                "stk_co_rate": str(reserve), "cash_div": raw.get("dividCashPsAfterTax") or None,
                "cash_div_tax": str(cash_gross), "record_date": record, "ex_date": ex_date,
                "pay_date": pay, "div_listdate": list_day, "imp_ann_date": ex_date,
                "base_date": None, "base_share": None,
            })
    unique: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    for row in rows:
        identity = E._canonical_sha256(row)
        if identity in unique:
            R.require(unique[identity] == row, "CONFLICTING_PUBLIC_DIVIDEND_IDENTITY")
        else:
            unique[identity] = row
        counts[identity] = counts.get(identity, 0) + 1
    if duplicate_audit is not None:
        duplicate_audit.extend({
            "ts_code": symbol,
            "normalized_row_sha256": identity,
            "provider_occurrences": count,
            "retained_rows": 1,
        } for identity, count in counts.items() if count > 1)
    return list(unique.values())


def _raw_dividend_sources(run: Path, manifest: dict[str, Any]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Rebuild the immutable provider-row index used by source-bound repairs."""
    result: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for query in manifest["queries"]:
        if query["kind"] != "implemented_dividends":
            continue
        path = run / "public-outcomes" / (R.digest(query) + ".json")
        snapshot = _load_snapshot(path, query)
        for raw in snapshot["rows"]:
            ex_date = _day(raw.get("dividOperateDate"), "dividend.operate")
            result.setdefault((query["ts_code"], ex_date), []).append({
                "source_id": SOURCE_ID, "query_sha256": R.digest(query),
                "snapshot_file_sha256": R.file_hash(path),
                "snapshot_payload_sha256": snapshot["payload_sha256"],
                "raw_row_sha256": R.digest(raw),
            })
    return result


def _apply_audited_outcome_supplements(securities: dict[str, dict[str, Any]],
                                       raw_dividend_index: dict[tuple[str, str], list[dict[str, Any]]],
                                       capital: dict[str, Any]) -> dict[str, Any] | None:
    """Apply source-bound dividend corrections without touching prices or ranks."""
    binding_value = capital.get("audited_outcome_source_supplements")
    if binding_value is None:
        return None
    supported = {
        "replace_incomplete_cash_dividend_with_issuer_total",
        "attach_bonus_share_tax_basis_from_issuer",
        "attach_share_action_tax_treatment_from_issuer",
        "replace_misclassified_corporate_action_from_issuer",
        "attach_corporate_action_reference_values_from_issuer",
    }
    allowed_value = binding_value.get("allowed_operations") if isinstance(binding_value, dict) else None
    R.require(isinstance(binding_value, dict)
              and isinstance(allowed_value, list) and allowed_value
              and len(allowed_value) == len(set(allowed_value))
              and set(allowed_value).issubset(supported)
              and binding_value.get("raw_price_source_changed") is False
              and binding_value.get("candidate_membership_changed") is False
              and binding_value.get("asv3_strategy_used") is False,
              "INVALID_OUTCOME_SUPPLEMENT_BINDING")
    binding = cast(dict[str, Any], binding_value)
    allowed = cast(list[str], allowed_value)
    config_path = (R.ROOT / str(binding.get("path"))).resolve()
    R.require(config_path.is_relative_to(R.ROOT.resolve()), "OUTCOME_SUPPLEMENT_PATH_OUTSIDE_FORK")
    config = R.parse_response(config_path.read_bytes())
    unsigned = {key: item for key, item in config.items() if key != "payload_sha256"}
    R.require(R.file_hash(config_path) == binding.get("file_sha256")
              and config.get("payload_sha256") == R.digest(unsigned)
              and config.get("schema") == "BerkshireOutcomeSourceSupplements.v1"
              and config.get("status") == "APPROVED_SOURCE_BOUND_OUTCOME_ONLY"
              and config.get("allowed_operations") == allowed
              and config.get("raw_price_source_changed") is False
              and config.get("candidate_membership_changed") is False
              and config.get("asv3_strategy_used") is False,
              "OUTCOME_SUPPLEMENT_CONFIG_CHANGED")
    records_value = config.get("records")
    R.require(isinstance(records_value, list) and records_value,
              "OUTCOME_SUPPLEMENT_RECORDS_INVALID")
    holding_policy_value = config.get("new_share_holding_period_policy")
    holding_policy: dict[str, Any] | None = None
    if holding_policy_value is not None:
        R.require(isinstance(holding_policy_value, dict)
                  and holding_policy_value.get("source_url", "").startswith(
                      "https://tianjin.chinatax.gov.cn/")
                  and holding_policy_value.get("rule_number") == "财税〔2012〕85号"
                  and holding_policy_value.get("holding_period_basis")
                      == "each_acquired_share_lot_from_acquisition_date_to_day_before_transfer"
                  and holding_policy_value.get("included_acquisition") == "公积金转增股本"
                  and holding_policy_value.get("new_share_acquisition_date") == "div_listdate"
                  and holding_policy_value.get("fifo_on_transfer") is True,
                  "OUTCOME_SUPPLEMENT_HOLDING_PERIOD_POLICY_INVALID")
        holding_policy = cast(dict[str, Any], holding_policy_value)
        holding_path = (R.ROOT / str(holding_policy.get("path"))).resolve()
        R.require(holding_path.is_relative_to(R.ROOT.resolve())
                  and R.file_hash(holding_path) == holding_policy.get("file_sha256"),
                  "OUTCOME_SUPPLEMENT_HOLDING_PERIOD_FILE_CHANGED")
    records = cast(list[Any], records_value)
    applied: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for record_value in records:
        R.require(isinstance(record_value, dict) and record_value.get("operation") in allowed,
                  "OUTCOME_SUPPLEMENT_OPERATION_NOT_ALLOWED")
        record = cast(dict[str, Any], record_value)
        operation = record["operation"]
        symbol, ex_date = str(record.get("ts_code")), str(record.get("ex_date"))
        identity = (symbol, ex_date, operation)
        R.require(identity not in seen, "DUPLICATE_OUTCOME_SUPPLEMENT")
        seen.add(identity)
        sources = raw_dividend_index.get((symbol, ex_date), [])
        expected_source = record.get("provider_source")
        matching_sources = [source for source in sources if source == expected_source]
        R.require(isinstance(expected_source, dict) and len(matching_sources) == 1,
                  "OUTCOME_SUPPLEMENT_PROVIDER_SOURCE_CHANGED")
        source = matching_sources[0]
        security_value = securities.get(symbol)
        R.require(isinstance(security_value, dict), "OUTCOME_SUPPLEMENT_SYMBOL_MISSING")
        security = cast(dict[str, Any], security_value)
        rows_value = security.get("dividend")
        R.require(isinstance(rows_value, list), "OUTCOME_SUPPLEMENT_DIVIDEND_ROWS_INVALID")
        rows = cast(list[Any], rows_value)
        matches = [cast(dict[str, Any], row) for row in rows
                   if isinstance(row, dict) and row.get("ex_date") == ex_date]
        R.require(len(matches) == 1, "OUTCOME_SUPPLEMENT_ROW_NOT_UNIQUE")
        row = matches[0]
        before_sha = R.digest(row)
        R.require(before_sha == record.get("expected_normalized_row_sha256"),
                  "OUTCOME_SUPPLEMENT_NORMALIZED_ROW_CHANGED")
        issuer_value = record.get("issuer_evidence")
        R.require(isinstance(issuer_value, dict)
                  and issuer_value.get("source_url", "").startswith("https://static.cninfo.com.cn/")
                  and issuer_value.get("ex_date") == ex_date
                  and issuer_value.get("record_date") == row.get("record_date"),
                  "OUTCOME_SUPPLEMENT_ISSUER_EVIDENCE_INVALID")
        issuer = cast(dict[str, Any], issuer_value)
        issuer_path = (R.ROOT / str(issuer.get("path"))).resolve()
        R.require(issuer_path.is_relative_to(R.ROOT.resolve())
                  and R.file_hash(issuer_path) == issuer.get("file_sha256"),
                  "OUTCOME_SUPPLEMENT_ISSUER_FILE_CHANGED")
        if operation == "replace_misclassified_corporate_action_from_issuer":
            target_fields = [
                "cash_div", "cash_div_tax", "stk_div", "stk_bo_rate",
                "stk_co_rate", "pay_date", "div_listdate",
            ]
            expected = record.get("expected_values")
            replacements = record.get("replacement_values")
            R.require(record.get("target_fields") == target_fields
                      and isinstance(expected, dict) and isinstance(replacements, dict)
                      and list(expected) == target_fields and list(replacements) == target_fields
                      and all(row.get(field) == expected[field] for field in target_fields)
                      and issuer.get("pay_date") == replacements["pay_date"]
                      and issuer.get("div_listdate") == replacements["div_listdate"]
                      and issuer.get("distribution_source") == "capital_reserve_share_premium"
                      and issuer.get("differential_distribution") is True
                      and all(issuer.get(field) == replacements[field] for field in (
                          "cash_div_tax", "stk_div", "stk_bo_rate", "stk_co_rate")),
                      "OUTCOME_SUPPLEMENT_MISCLASSIFIED_ACTION_SOURCE_MISMATCH")
            expected = cast(dict[str, Any], expected)
            replacements = cast(dict[str, Any], replacements)
            before_cash = _number(expected["cash_div_tax"], "dividend.cash_div_tax", allow_empty_zero=True)
            before_stock = _number(expected["stk_div"], "dividend.stk_div", allow_empty_zero=True)
            after_cash = _number(replacements["cash_div_tax"], "issuer.cash_div_tax", allow_empty_zero=True)
            after_stock = _number(replacements["stk_div"], "issuer.stk_div", allow_empty_zero=True)
            after_bonus = _number(replacements["stk_bo_rate"], "issuer.stk_bo_rate", allow_empty_zero=True)
            after_reserve = _number(replacements["stk_co_rate"], "issuer.stk_co_rate", allow_empty_zero=True)
            R.require(before_cash > 0 and before_stock == 0 and after_cash == 0
                      and after_stock == after_reserve > 0 and after_bonus == 0,
                      "OUTCOME_SUPPLEMENT_MISCLASSIFICATION_SHAPE_INVALID")
            before_values = {field: row.get(field) for field in target_fields}
            row.update(cast(dict[str, Any], replacements))
            item = {
                "record_id": record.get("record_id"), "ts_code": symbol, "ex_date": ex_date,
                "operation": operation, "target_fields": target_fields,
                "before_values": before_values, "after_values": replacements,
                "before_row_sha256": before_sha, "after_row_sha256": R.digest(row),
                "provider_source": source,
                "issuer_source_url": issuer["source_url"], "issuer_file_sha256": issuer["file_sha256"],
            }
        elif operation == "replace_incomplete_cash_dividend_with_issuer_total":
            R.require(issuer.get("pay_date") == row.get("pay_date"),
                      "OUTCOME_SUPPLEMENT_ISSUER_EVIDENCE_INVALID")
            R.require(record.get("target_field") == "cash_div_tax"
                      and str(row.get("cash_div_tax")) == str(record.get("expected_value"))
                      and issuer.get("differential_distribution") is False,
                      "OUTCOME_SUPPLEMENT_NORMALIZED_ROW_CHANGED")
            ordinary = _number(issuer.get("ordinary_cash_div_tax"), "issuer.ordinary_cash_div_tax")
            special = _number(issuer.get("special_cash_div_tax"), "issuer.special_cash_div_tax")
            total = _number(issuer.get("total_cash_div_tax"), "issuer.total_cash_div_tax")
            replacement = _number(record.get("replacement_value"), "supplement.replacement_value")
            R.require(total == ordinary + special == replacement and special > 0,
                      "OUTCOME_SUPPLEMENT_ISSUER_TOTAL_MISMATCH")
            row["cash_div_tax"] = str(record["replacement_value"])
            item = {
                "record_id": record.get("record_id"), "ts_code": symbol, "ex_date": ex_date,
                "operation": operation, "target_field": "cash_div_tax",
                "before_value": record["expected_value"], "after_value": record["replacement_value"],
                "before_row_sha256": before_sha, "after_row_sha256": R.digest(row),
                "provider_source": source,
                "issuer_source_url": issuer["source_url"], "issuer_file_sha256": issuer["file_sha256"],
            }
        elif operation == "attach_bonus_share_tax_basis_from_issuer":
            R.require(issuer.get("pay_date") == row.get("pay_date"),
                      "OUTCOME_SUPPLEMENT_ISSUER_EVIDENCE_INVALID")
            R.require(record.get("target_field") == "bonus_share_taxable_value_per_share"
                      and issuer.get("distribution_source") == "undistributed_profit"
                      and issuer.get("div_listdate") == row.get("div_listdate")
                      and str(issuer.get("cash_div_tax")) == str(row.get("cash_div_tax"))
                      and str(issuer.get("stk_div")) == str(row.get("stk_div"))
                      and str(issuer.get("stk_bo_rate")) == str(row.get("stk_bo_rate"))
                      and str(issuer.get("stk_co_rate")) == str(row.get("stk_co_rate")),
                      "OUTCOME_SUPPLEMENT_BONUS_SOURCE_MISMATCH")
            tax_value = record.get("tax_rule_evidence")
            face_value = tax_value.get("issuer_face_value_derivation") \
                if isinstance(tax_value, dict) else None
            R.require(isinstance(tax_value, dict)
                      and tax_value.get("source_url", "").startswith("https://www.chinatax.gov.cn/")
                      and tax_value.get("rule_number") == "国税发〔1994〕089号"
                      and tax_value.get("taxable_income_basis") == "stock_face_value"
                      and str(tax_value.get("issuer_stock_face_value_cny")) == "1"
                      and isinstance(face_value, dict)
                      and face_value.get("issuer_file_sha256") == issuer.get("file_sha256"),
                      "OUTCOME_SUPPLEMENT_TAX_RULE_INVALID")
            tax = cast(dict[str, Any], tax_value)
            face = cast(dict[str, Any], face_value)
            tax_path = (R.ROOT / str(tax.get("path"))).resolve()
            R.require(tax_path.is_relative_to(R.ROOT.resolve())
                      and R.file_hash(tax_path) == tax.get("file_sha256"),
                      "OUTCOME_SUPPLEMENT_TAX_FILE_CHANGED")
            basis = _number(record.get("bonus_share_taxable_value_per_share"),
                            "supplement.bonus_share_taxable_value_per_share")
            transferred = _number(face.get("ordinary_stock_dividend_transferred_to_share_capital_cny"),
                                  "tax_rule.ordinary_stock_dividend_transferred_to_share_capital_cny")
            issued = _number(face.get("bonus_shares_issued"), "tax_rule.bonus_shares_issued")
            R.require(basis == Decimal("1") and transferred == issued > 0
                      and record.get("raw_row_sha256") == E._canonical_sha256(row),
                      "OUTCOME_SUPPLEMENT_BONUS_BASIS_MISMATCH")
            evidence = {
                "ts_code": symbol, "ex_date": ex_date,
                "raw_row_sha256": record["raw_row_sha256"],
                "source_sha256": issuer["file_sha256"],
                "cash_div_tax": row["cash_div_tax"], "stk_div": row["stk_div"],
                "stk_bo_rate": row["stk_bo_rate"], "stk_co_rate": row["stk_co_rate"],
                "bonus_share_taxable_value_per_share": str(record["bonus_share_taxable_value_per_share"]),
            }
            existing = security.setdefault("corporate_action_evidence", [])
            R.require(not any(item.get("ts_code") == symbol and item.get("ex_date") == ex_date
                              for item in existing), "DUPLICATE_CORPORATE_ACTION_EVIDENCE")
            existing.append(evidence)
            item = {
                "record_id": record.get("record_id"), "ts_code": symbol, "ex_date": ex_date,
                "operation": operation, "target_field": record["target_field"],
                "before_row_sha256": before_sha, "after_row_sha256": R.digest(row),
                "provider_source": source, "corporate_action_evidence": evidence,
                "corporate_action_evidence_sha256": E._canonical_sha256(evidence),
                "issuer_source_url": issuer["source_url"], "issuer_file_sha256": issuer["file_sha256"],
                "tax_rule_source_url": tax["source_url"], "tax_rule_file_sha256": tax["file_sha256"],
            }
        elif operation == "attach_corporate_action_reference_values_from_issuer":
            R.require(issuer.get("pay_date") == row.get("pay_date")
                      and record.get("target_fields") == [
                          "reference_cash_div_tax", "reference_stk_div"]
                      and record.get("raw_row_sha256") == E._canonical_sha256(row)
                      and issuer.get("differential_distribution") is True
                      and issuer.get("div_listdate") == row.get("div_listdate")
                      and _number(row.get("cash_div_tax"), "dividend.cash_div_tax") > 0
                      and _number(row.get("stk_div"), "dividend.stk_div", allow_empty_zero=True) == 0
                      and _number(row.get("stk_bo_rate"), "dividend.stk_bo_rate", allow_empty_zero=True) == 0
                      and _number(row.get("stk_co_rate"), "dividend.stk_co_rate", allow_empty_zero=True) == 0
                      and str(issuer.get("cash_div_tax")) == str(row.get("cash_div_tax"))
                      and str(issuer.get("stk_div")) == str(row.get("stk_div"))
                      and str(issuer.get("reference_cash_div_tax")) == str(
                          record.get("reference_cash_div_tax"))
                      and str(issuer.get("reference_stk_div")) == str(record.get("reference_stk_div")),
                      "OUTCOME_SUPPLEMENT_REFERENCE_ACTION_SOURCE_MISMATCH")
            reference_cash = _number(record.get("reference_cash_div_tax"),
                                     "supplement.reference_cash_div_tax", allow_empty_zero=True)
            reference_stock = _number(record.get("reference_stk_div"),
                                      "supplement.reference_stk_div", allow_empty_zero=True)
            raw_cash = _number(row.get("cash_div_tax"), "dividend.cash_div_tax")
            R.require(reference_cash >= 0 and reference_stock >= 0
                      and (reference_cash != raw_cash or reference_stock != 0),
                      "OUTCOME_SUPPLEMENT_REFERENCE_ACTION_NOT_DIFFERENTIAL")
            evidence = {
                "ts_code": symbol, "ex_date": ex_date,
                "raw_row_sha256": record["raw_row_sha256"],
                "source_sha256": issuer["file_sha256"],
                "cash_div_tax": row["cash_div_tax"], "stk_div": row["stk_div"],
                "stk_bo_rate": row["stk_bo_rate"], "stk_co_rate": row["stk_co_rate"],
                "reference_cash_div_tax": str(record["reference_cash_div_tax"]),
                "reference_stk_div": str(record["reference_stk_div"]),
            }
            existing = security.setdefault("corporate_action_evidence", [])
            R.require(not any(item.get("ts_code") == symbol and item.get("ex_date") == ex_date
                              for item in existing), "DUPLICATE_CORPORATE_ACTION_EVIDENCE")
            existing.append(evidence)
            item = {
                "record_id": record.get("record_id"), "ts_code": symbol, "ex_date": ex_date,
                "operation": operation, "target_fields": record["target_fields"],
                "before_row_sha256": before_sha, "after_row_sha256": R.digest(row),
                "provider_source": source, "corporate_action_evidence": evidence,
                "corporate_action_evidence_sha256": E._canonical_sha256(evidence),
                "issuer_source_url": issuer["source_url"], "issuer_file_sha256": issuer["file_sha256"],
            }
        else:
            R.require(issuer.get("pay_date") == row.get("pay_date"),
                      "OUTCOME_SUPPLEMENT_ISSUER_EVIDENCE_INVALID")
            bonus_rate = _number(row.get("stk_bo_rate"), "dividend.stk_bo_rate", allow_empty_zero=True)
            reserve_rate = _number(row.get("stk_co_rate"), "dividend.stk_co_rate", allow_empty_zero=True)
            stock_rate = _number(row.get("stk_div"), "dividend.stk_div", allow_empty_zero=True)
            expected_targets = []
            if bonus_rate > 0:
                expected_targets.append("bonus_share_taxable_value_per_share")
            if reserve_rate > 0:
                expected_targets.append("share_premium_capital_reserve_non_taxable")
            R.require(stock_rate == bonus_rate + reserve_rate > 0
                      and record.get("target_fields") == expected_targets
                      and record.get("raw_row_sha256") == E._canonical_sha256(row)
                      and issuer.get("div_listdate") == row.get("div_listdate")
                      and _number(issuer.get("cash_div_tax"), "issuer.cash_div_tax", allow_empty_zero=True)
                          == _number(row.get("cash_div_tax"), "dividend.cash_div_tax", allow_empty_zero=True)
                      and _number(issuer.get("stk_div"), "issuer.stk_div", allow_empty_zero=True) == stock_rate
                      and _number(issuer.get("stk_bo_rate"), "issuer.stk_bo_rate", allow_empty_zero=True) == bonus_rate
                      and _number(issuer.get("stk_co_rate"), "issuer.stk_co_rate", allow_empty_zero=True) == reserve_rate,
                      "OUTCOME_SUPPLEMENT_SHARE_ACTION_SOURCE_MISMATCH")
            evidence = {
                "ts_code": symbol, "ex_date": ex_date,
                "raw_row_sha256": record["raw_row_sha256"],
                "source_sha256": issuer["file_sha256"],
                "cash_div_tax": row["cash_div_tax"], "stk_div": row["stk_div"],
                "stk_bo_rate": row["stk_bo_rate"], "stk_co_rate": row["stk_co_rate"],
            }
            if holding_policy is not None:
                evidence.update({
                    "new_share_holding_period_basis": holding_policy["holding_period_basis"],
                    "new_share_acquisition_date": row["div_listdate"],
                    "holding_period_policy_source_sha256": holding_policy["file_sha256"],
                })
            differential = issuer.get("differential_distribution", False)
            if differential is True:
                reference_cash = _number(record.get("reference_cash_div_tax"),
                                         "supplement.reference_cash_div_tax", allow_empty_zero=True)
                reference_stock = _number(record.get("reference_stk_div"),
                                          "supplement.reference_stk_div", allow_empty_zero=True)
                R.require(str(issuer.get("reference_cash_div_tax")) == str(
                              record.get("reference_cash_div_tax"))
                          and str(issuer.get("reference_stk_div")) == str(
                              record.get("reference_stk_div"))
                          and reference_cash >= 0 and reference_stock >= 0
                          and (reference_cash != _number(row.get("cash_div_tax"),
                                                        "dividend.cash_div_tax", allow_empty_zero=True)
                               or reference_stock != stock_rate),
                          "OUTCOME_SUPPLEMENT_REFERENCE_ACTION_SOURCE_MISMATCH")
                evidence["reference_cash_div_tax"] = str(record["reference_cash_div_tax"])
                evidence["reference_stk_div"] = str(record["reference_stk_div"])
            else:
                R.require(differential in {False, None}
                          and record.get("reference_cash_div_tax") is None
                          and record.get("reference_stk_div") is None
                          and issuer.get("reference_cash_div_tax") is None
                          and issuer.get("reference_stk_div") is None,
                          "OUTCOME_SUPPLEMENT_UNEXPECTED_REFERENCE_ACTION")
            tax_rule_files = []
            if bonus_rate > 0:
                bonus_basis = _number(record.get("bonus_share_taxable_value_per_share"),
                                      "supplement.bonus_share_taxable_value_per_share")
                bonus_tax_value = record.get("bonus_tax_rule_evidence")
                face_value = record.get("issuer_face_value_evidence")
                R.require(bonus_basis == Decimal("1")
                          and isinstance(bonus_tax_value, dict)
                          and bonus_tax_value.get("source_url", "").startswith("https://www.chinatax.gov.cn/")
                          and bonus_tax_value.get("rule_number") == "国税发〔1994〕089号"
                          and bonus_tax_value.get("taxable_income_basis") == "stock_face_value"
                          and isinstance(face_value, dict)
                          and face_value.get("source_url", "").startswith("https://static.cninfo.com.cn/")
                          and str(face_value.get("stock_face_value_cny")) == "1"
                          and _number(issuer.get("bonus_shares_issued"),
                                      "issuer.bonus_shares_issued") > 0,
                          "OUTCOME_SUPPLEMENT_BONUS_TAX_EVIDENCE_INVALID")
                bonus_tax = cast(dict[str, Any], bonus_tax_value)
                face = cast(dict[str, Any], face_value)
                bonus_tax_path = (R.ROOT / str(bonus_tax.get("path"))).resolve()
                face_path = (R.ROOT / str(face.get("path"))).resolve()
                R.require(bonus_tax_path.is_relative_to(R.ROOT.resolve())
                          and face_path.is_relative_to(R.ROOT.resolve())
                          and R.file_hash(bonus_tax_path) == bonus_tax.get("file_sha256")
                          and R.file_hash(face_path) == face.get("file_sha256"),
                          "OUTCOME_SUPPLEMENT_BONUS_TAX_FILE_CHANGED")
                evidence["bonus_share_taxable_value_per_share"] = str(
                    record["bonus_share_taxable_value_per_share"])
                tax_rule_files.extend([bonus_tax["file_sha256"], face["file_sha256"]])
            else:
                R.require(record.get("bonus_share_taxable_value_per_share") is None
                          and record.get("bonus_tax_rule_evidence") is None
                          and record.get("issuer_face_value_evidence") is None,
                          "OUTCOME_SUPPLEMENT_UNEXPECTED_BONUS_EVIDENCE")
            if reserve_rate > 0:
                reserve_source_value = record.get("capital_reserve_source_evidence")
                reserve_tax_value = record.get("capital_reserve_tax_rule_evidence")
                clarification_value = reserve_tax_value.get("share_premium_scope_clarification") \
                    if isinstance(reserve_tax_value, dict) else None
                R.require(record.get("share_premium_capital_reserve_non_taxable") is True
                          and isinstance(reserve_source_value, dict)
                          and reserve_source_value.get("source_url", "").startswith("https://static.cninfo.com.cn/")
                          and reserve_source_value.get("distribution_source") == "capital_reserve_share_premium"
                          and isinstance(reserve_tax_value, dict)
                          and reserve_tax_value.get("source_url", "").startswith("https://fgk.chinatax.gov.cn/")
                          and reserve_tax_value.get("rule_number") == "国税发〔1997〕198号"
                          and reserve_tax_value.get("tax_treatment") == "not_personal_income"
                          and isinstance(clarification_value, dict)
                          and clarification_value.get("source_url", "").startswith("https://fgk.chinatax.gov.cn/")
                          and clarification_value.get("rule_number") == "国税函〔1998〕289号"
                          and clarification_value.get("eligible_capital_reserve_source") == "share_premium",
                          "OUTCOME_SUPPLEMENT_CAPITAL_RESERVE_EVIDENCE_INVALID")
                reserve_source = cast(dict[str, Any], reserve_source_value)
                reserve_tax = cast(dict[str, Any], reserve_tax_value)
                clarification = cast(dict[str, Any], clarification_value)
                reserve_source_path = (R.ROOT / str(reserve_source.get("path"))).resolve()
                reserve_tax_path = (R.ROOT / str(reserve_tax.get("path"))).resolve()
                clarification_path = (R.ROOT / str(clarification.get("path"))).resolve()
                issued = _number(reserve_source.get("capital_reserve_shares_issued"),
                                 "capital_reserve.capital_reserve_shares_issued")
                issuer_issued = _number(issuer.get("capital_reserve_shares_issued"),
                                        "issuer.capital_reserve_shares_issued")
                R.require(reserve_source_path.is_relative_to(R.ROOT.resolve())
                          and reserve_tax_path.is_relative_to(R.ROOT.resolve())
                          and clarification_path.is_relative_to(R.ROOT.resolve())
                          and R.file_hash(reserve_source_path) == reserve_source.get("file_sha256")
                          and R.file_hash(reserve_tax_path) == reserve_tax.get("file_sha256")
                          and R.file_hash(clarification_path) == clarification.get("file_sha256")
                          and issued == issuer_issued > 0,
                          "OUTCOME_SUPPLEMENT_CAPITAL_RESERVE_FILE_OR_AMOUNT_CHANGED")
                evidence["share_premium_capital_reserve_non_taxable"] = True
                tax_rule_files.extend([
                    reserve_source["file_sha256"], reserve_tax["file_sha256"],
                    clarification["file_sha256"],
                ])
            else:
                R.require(record.get("share_premium_capital_reserve_non_taxable") is None
                          and record.get("capital_reserve_source_evidence") is None
                          and record.get("capital_reserve_tax_rule_evidence") is None,
                          "OUTCOME_SUPPLEMENT_UNEXPECTED_CAPITAL_RESERVE_EVIDENCE")
            existing = security.setdefault("corporate_action_evidence", [])
            R.require(not any(item.get("ts_code") == symbol and item.get("ex_date") == ex_date
                              for item in existing), "DUPLICATE_CORPORATE_ACTION_EVIDENCE")
            existing.append(evidence)
            item = {
                "record_id": record.get("record_id"), "ts_code": symbol, "ex_date": ex_date,
                "operation": operation, "target_fields": expected_targets,
                "before_row_sha256": before_sha, "after_row_sha256": R.digest(row),
                "provider_source": source, "corporate_action_evidence": evidence,
                "corporate_action_evidence_sha256": E._canonical_sha256(evidence),
                "issuer_source_url": issuer["source_url"], "issuer_file_sha256": issuer["file_sha256"],
                "supporting_file_sha256": sorted(set(tax_rule_files)),
            }
        security.setdefault("outcome_source_supplement_audit", []).append(item)
        applied.append(item)
    return {
        "config_file_sha256": R.file_hash(config_path), "applied_records": applied,
        "new_share_holding_period_policy_sha256": (
            holding_policy["file_sha256"] if holding_policy is not None else None),
        "raw_price_source_changed": False, "candidate_membership_changed": False,
        "asv3_strategy_used": False,
    }


def _attach_audited_corporate_actions(securities: dict[str, dict[str, Any]],
                                       capital: dict[str, Any]) -> dict[str, Any] | None:
    """Replace only dividend rows with an already-approved neutral evidence set.

    BaoStock remains the raw-price source.  The bound Tushare rows are required
    because issuer evidence hashes the exact raw dividend row, while several
    issuers publish a different cash amount for holder settlement and exchange
    reference-price calculation.
    """
    binding = capital.get("audited_corporate_action_evidence_source")
    if binding is None:
        return None
    R.require(isinstance(binding, dict)
              and binding.get("allowed_fields") == ["dividend", "query_coverage.dividend", "corporate_action_evidence"]
              and binding.get("raw_price_source_changed") is False
              and binding.get("asv3_strategy_used") is False,
              "INVALID_CORPORATE_ACTION_SOURCE_BINDING")
    path = R.ROOT.parent.parent / binding["path"]
    source, file_sha = E._read_artifact(path)
    R.require(file_sha == binding.get("file_sha256")
              and source.get("input_sha256") == E._canonical_sha256(
                  {key: item for key, item in source.items() if key != "input_sha256"})
              and source.get("lineage", {}).get("asv3_strategy_used") is False,
              "AUDITED_CORPORATE_ACTION_SOURCE_CHANGED")
    all_evidence = [item for security in source.get("securities", {}).values()
                    for item in security.get("corporate_action_evidence", [])]
    all_evidence.sort(key=lambda item: (item["ts_code"], item["ex_date"], item["raw_row_sha256"]))
    R.require(E._canonical_sha256(all_evidence) == binding.get("approved_complete_evidence_sha256"),
              "APPROVED_CORPORATE_ACTION_EVIDENCE_CHANGED")
    attached = []
    for symbol in sorted(securities):
        audited = source.get("securities", {}).get(symbol)
        evidence = audited.get("corporate_action_evidence", []) if isinstance(audited, dict) else []
        if not evidence:
            continue
        dividends = audited.get("dividend")
        coverage = audited.get("query_coverage", {}).get("dividend")
        R.require(isinstance(dividends, list) and isinstance(coverage, dict)
                  and coverage.get("complete_query") is True
                  and coverage.get("all_provider_rows_retained") is True,
                  "AUDITED_DIVIDEND_SOURCE_INCOMPLETE")
        securities[symbol]["dividend"] = dividends
        securities[symbol]["query_coverage"]["dividend"] = coverage
        securities[symbol]["corporate_action_evidence"] = evidence
        attached.append({"symbol": symbol, "evidence_count": len(evidence),
                         "evidence_sha256": E._canonical_sha256(sorted(
                             evidence, key=lambda item: (item["ts_code"], item["ex_date"], item["raw_row_sha256"])))})
    return {
        "source_file_sha256": file_sha,
        "approved_complete_evidence_sha256": binding["approved_complete_evidence_sha256"],
        "selected_symbol_attachments": attached,
        "raw_price_source_changed": False,
        "asv3_strategy_used": False,
    }


def assemble(run: Path, capital: dict[str, Any]) -> dict[str, Any]:
    manifest = R.parse_response((run / "public-outcome-query-manifest.json").read_bytes())
    receipt = R.parse_response((run / "public-outcome-collection-receipt.json").read_bytes())
    R.require(receipt.get("status") == "COLLECTED" and receipt.get("manifest_sha256") == R.digest(manifest),
              "PUBLIC_COLLECTION_NOT_ACCEPTED")
    by_symbol: dict[str, dict[str, Any]] = {}
    snapshots = []
    raw_dividend_index: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for query in manifest["queries"]:
        path = run / "public-outcomes" / (R.digest(query) + ".json")
        snapshot = _load_snapshot(path, query)
        snapshots.append({"query_sha256": R.digest(query), "snapshot_sha256": R.file_hash(path),
                          "row_count": len(snapshot["rows"])})
        block = by_symbol.setdefault(query["ts_code"], {"history": None, "dividends": []})
        if query["kind"] == "unadjusted_history":
            R.require(block["history"] is None, "DUPLICATE_PUBLIC_HISTORY")
            block["history"] = snapshot
        else:
            block["dividends"].append(snapshot)
            for raw in snapshot["rows"]:
                ex_date = _day(raw.get("dividOperateDate"), "dividend.operate")
                key = (query["ts_code"], ex_date)
                raw_dividend_index.setdefault(key, []).append({
                    "source_id": SOURCE_ID, "query_sha256": R.digest(query),
                    "snapshot_file_sha256": R.file_hash(path),
                    "snapshot_payload_sha256": snapshot["payload_sha256"],
                    "raw_row_sha256": R.digest(raw),
                })
    securities = {}
    exact_duplicate_dividend_rows: list[dict[str, Any]] = []
    for symbol, source in by_symbol.items():
        R.require(source["history"] is not None, "PUBLIC_HISTORY_MISSING")
        query = source["history"]["query"]
        daily, limits, suspensions = _history_rows(source["history"], symbol)
        dividends = _dividend_rows(
            source["dividends"], symbol, exact_duplicate_dividend_rows
        )
        coverage = {api: {"complete_query": True, "start_date": query["start_date"], "end_date": query["end_date"]}
                    for api in ("daily", "stk_limit", "suspend_d")}
        coverage["dividend"] = {"complete_query": True, "all_provider_rows_retained": True,
                                "provider_query_completeness_attested": False,
                                "scope_years": sorted(snapshot["query"]["year"] for snapshot in source["dividends"])}
        securities[symbol] = {"daily": daily, "stk_limit": limits, "suspend_d": suspensions,
                              "dividend": dividends, "query_coverage": coverage}
    corporate_action_audit = _attach_audited_corporate_actions(securities, capital)
    outcome_supplement_audit = _apply_audited_outcome_supplements(
        securities, raw_dividend_index, capital)
    neutral, neutral_sha = B.load_neutral_calendar(capital, R.ROOT.parent.parent)
    return {
        **neutral, "securities": securities,
        "source_lineage": {
            "asv3_strategy_used": False, "source_id": SOURCE_ID, "source_url": SOURCE_URL,
            "credential_sent": False, "selected_security_outcomes_collected_after_top10_freeze": True,
            "raw_provider_snapshots": snapshots, "neutral_calendar_and_benchmark_file_sha256": neutral_sha,
            "audited_corporate_action_attachment": corporate_action_audit,
            "audited_outcome_source_supplements": outcome_supplement_audit,
            "exact_duplicate_dividend_rows_collapsed": exact_duplicate_dividend_rows,
            "normalizations": ["BaoStock adjustflag=3 is raw_unadjusted", "volume shares divided by 100 for Tushare-lot engine input"],
            "derived_fields": ["mainboard up_limit", "mainboard down_limit", "full-day suspension from tradestatus=0"],
        },
    }


def measure(run: Path, frozen_path: Path, capital_path: Path) -> dict[str, Any]:
    frozen = R.parse_response(frozen_path.read_bytes())
    capital = R.parse_response(capital_path.read_bytes())
    outcomes = assemble(run, capital)
    result = B.calculate(frozen, capital, outcomes, capital_protocol_file_sha256=R.file_hash(capital_path))
    result["outcome_source_adapter"] = "credential_free_baostock_with_deterministic_mainboard_limits"
    B.save(run / "public-outcome-source.json", outcomes)
    B.save(run / "public-funded-returns.json", result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "collect", "measure"))
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--frozen-top10", type=Path)
    parser.add_argument("--capital-protocol", type=Path)
    args = parser.parse_args()
    try:
        run = args.run_root.resolve()
        if args.action == "prepare":
            if args.frozen_top10 is None or args.capital_protocol is None:
                raise R.ContractError("PATHS_REQUIRED")
            result = prepare(run, args.frozen_top10.resolve(), args.capital_protocol.resolve())
        elif args.action == "collect":
            result = collect(run)
        else:
            if args.frozen_top10 is None or args.capital_protocol is None:
                raise R.ContractError("PATHS_REQUIRED")
            result = measure(run, args.frozen_top10.resolve(), args.capital_protocol.resolve())
        print(json.dumps({key: value for key, value in result.items() if key != "rows"}, ensure_ascii=False))
        return 0 if result.get("status") not in {"BLOCKED", "PAUSED"} else 2
    except (R.ContractError, E.StudyContractError, FileNotFoundError, ValueError, KeyError) as exc:
        print(json.dumps({"status": "BLOCKED", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
