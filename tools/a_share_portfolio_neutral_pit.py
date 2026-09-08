"""Source-bound neutral PIT parsing, copied unchanged into the approved fork.
No ASV3 runtime, scorer, candidate or account service is imported.
See config/a_share_portfolio_neutral_source_extraction.json for exact origins.
"""
from __future__ import annotations
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib, json, sqlite3
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo
def _date_key(value):
    text=str(value or '').replace('-', '')
    return text if len(text)==8 and text.isdigit() else ''

INPUT_SCHEMA = "AsharePITQualityScreenInput.v1"

MARKET = "A_SHARE_SH_SZ_MAINBOARD"

METRIC_SPECS: dict[str, tuple[str, str, str, str]] = {
    "roe_pct": ("fina_indicator", "roe_waa", "percent", "fina_indicator.roe_waa"),
    "revenue_cny": ("income", "revenue", "CNY", "income.revenue"),
    "operating_cost_cny": ("income", "oper_cost", "CNY", "income.oper_cost"),
    "net_profit_total_cny": ("income", "n_income", "CNY", "income.n_income"),
    "total_profit_cny": ("income", "total_profit", "CNY", "income.total_profit"),
    "interest_expense_cny": (
        "income",
        "fin_exp_int_exp",
        "CNY",
        "income.fin_exp_int_exp",
    ),
    "operating_cash_flow_cny": (
        "cashflow",
        "n_cashflow_act",
        "CNY",
        "cashflow.n_cashflow_act",
    ),
    "capital_expenditure_cash_paid_cny": (
        "cashflow",
        "c_pay_acq_const_fiolta",
        "CNY",
        "cashflow.c_pay_acq_const_fiolta",
    ),
}

LONG_WINDOW_METRICS = {"roe_pct", "revenue_cny", "net_profit_total_cny"}

FIVE_YEAR_METRICS = {
    "operating_cost_cny",
    "operating_cash_flow_cny",
    "capital_expenditure_cash_paid_cny",
}

ANCHOR_METRICS = {"total_profit_cny", "interest_expense_cny"}

SUPPLEMENT_GROUP = "upstream_berkshire_phase3_financial_supplement"

COMPANY_TYPE_MAP = {
    "1": "industrial",
    "2": "bank",
    "3": "insurance",
    "4": "other_financial",
}

class Phase3ExportError(RuntimeError):
    pass

def _json_default(value: Any) -> str:
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"unsupported canonical JSON value: {type(value).__name__}")

def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=_json_default,
    ).encode("utf-8")

def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()

def _selected_source_slice_task_row_set(
    used_rows: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    by_task: dict[str, set[str]] = {}
    for row in used_rows.values():
        by_task.setdefault(str(row["task_id"]), set()).add(str(row["row_id"]))
    task_row_sets = [
        {
            "task_id": task_id,
            "unique_row_count": len(row_ids),
            "row_ids_sha256": _sha256(sorted(row_ids)),
        }
        for task_id, row_ids in sorted(by_task.items())
    ]
    return {
        "used_task_count": len(task_row_sets),
        "unique_row_count": sum(
            int(item["unique_row_count"]) for item in task_row_sets
        ),
        "task_row_sets_sha256": _sha256(task_row_sets),
    }

def _record_hash(record: dict[str, Any]) -> dict[str, Any]:
    record.pop("payload_sha256", None)
    record["payload_sha256"] = _sha256(record)
    return record

def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None

def _decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"

def _iso_date(value: Any) -> str:
    key = _date_key(value)
    if not key:
        raise Phase3ExportError("invalid source date")
    return f"{key[:4]}-{key[4:6]}-{key[6:]}"

def _parse_payload(payload_json: str) -> dict[str, Any]:
    value = json.loads(payload_json, parse_float=Decimal, parse_int=Decimal)
    if not isinstance(value, dict):
        raise Phase3ExportError("source row payload is not an object")
    return value

def _source_row(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "row_id": str(row[0]),
        "task_id": str(row[1]),
        "task_group": str(row[2]),
        "api_name": str(row[3]),
        "symbol": str(row[4]),
        "record_date": str(row[5]) if row[5] is not None else None,
        "report_period": str(row[6]) if row[6] is not None else None,
        "observed_date": str(row[7]) if row[7] is not None else None,
        "retrieved_at": str(row[8]),
        "payload_json": str(row[9]),
        "response_sha256": str(row[10]),
        "task_status": str(row[11]),
    }

def _filter_allowed_source_rows(
    rows: Sequence[dict[str, Any]], allowed_task_ids: frozenset[str]
) -> list[dict[str, Any]]:
    return [row for row in rows if str(row["task_id"]) in allowed_task_ids]

def _query_symbol_api(
    connection: sqlite3.Connection,
    *,
    symbol: str,
    api_name: str,
    allowed_task_ids: frozenset[str],
) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        select s.row_id,s.task_id,s.task_group,s.api_name,s.symbol,
               s.record_date,s.report_period,s.observed_date,s.retrieved_at,
               s.payload_json,t.response_sha256,t.status
        from source_rows s indexed by source_rows_symbol_api_period
        join task_state t on t.task_id=s.task_id
        where s.symbol=? and s.api_name=? and t.status='completed'
        order by s.report_period,s.observed_date,s.row_id
        """,
        (symbol, api_name),
    ).fetchall()
    return _filter_allowed_source_rows(
        [_source_row(row) for row in rows], allowed_task_ids
    )

def _query_calendar_rows(
    connection: sqlite3.Connection,
    *,
    freeze_key: str,
    allowed_task_ids: frozenset[str],
) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        select s.row_id,s.task_id,s.task_group,s.api_name,s.symbol,
               s.record_date,s.report_period,s.observed_date,s.retrieved_at,
               s.payload_json,t.response_sha256,t.status
        from source_rows s indexed by source_rows_api_symbol_date
        join task_state t on t.task_id=s.task_id
        where s.api_name='trade_cal' and s.symbol='SSE'
          and s.record_date<=? and t.status='completed'
        order by s.record_date,s.row_id
        """,
        (freeze_key,),
    ).fetchall()
    return _filter_allowed_source_rows(
        [_source_row(row) for row in rows], allowed_task_ids
    )

def _query_snapshot_rows(
    connection: sqlite3.Connection,
    *,
    symbol: str,
    target: str,
    allowed_task_ids: frozenset[str],
    maximum_age_days: int = 31,
) -> list[dict[str, Any]]:
    lower = (
        datetime.strptime(target, "%Y%m%d").date()
        - timedelta(days=maximum_age_days)
    ).strftime("%Y%m%d")
    rows = connection.execute(
        """
        select s.row_id,s.task_id,s.task_group,s.api_name,s.symbol,
               s.record_date,s.report_period,s.observed_date,s.retrieved_at,
               s.payload_json,t.response_sha256,t.status
        from source_rows s indexed by source_rows_api_symbol_date
        join task_state t on t.task_id=s.task_id
        where s.api_name='daily_basic' and s.symbol=?
          and s.record_date between ? and ?
          and t.status='completed'
        order by s.record_date desc,s.row_id
        """,
        (symbol, lower, target),
    ).fetchall()
    filtered = _filter_allowed_source_rows(
        [_source_row(item) for item in rows], allowed_task_ids
    )
    if not filtered:
        return []
    record_date = max(str(row["record_date"]) for row in filtered)
    return [row for row in filtered if str(row["record_date"]) == record_date]

def _use_rows(used: dict[str, dict[str, Any]], rows: Sequence[Mapping[str, Any]]) -> None:
    for row in rows:
        row_id = str(row["row_id"])
        stored = dict(row)
        previous = used.setdefault(row_id, stored)
        if previous != stored:
            raise Phase3ExportError("source row identity collision")

def _receipt(kind: str, content: Mapping[str, Any]) -> dict[str, Any]:
    base = {"schema_version": "UpstreamBerkshirePITReceipt.v1", "kind": kind, **content}
    receipt_id = "ubp3rec_" + _sha256(base)[:24]
    return {"receipt_id": receipt_id, **base}

def _next_session(
    published_date: str, session_dates: Sequence[str], session_opens: Sequence[str]
) -> str | None:
    index = bisect_right(session_dates, published_date)
    return str(session_opens[index]) if index < len(session_opens) else None

def _date_availability(
    *,
    published_date: str,
    session_dates: Sequence[str],
    session_opens: Sequence[str],
    calendar_sha256: str,
    source: str,
    source_ref_id: str,
    source_document_sha256: str,
) -> dict[str, Any] | None:
    next_open = _next_session(published_date, session_dates, session_opens)
    if next_open is None:
        return None
    return {
        "published_at": published_date,
        "publication_time_precision": "date",
        "observed_at": next_open,
        "available_from": next_open,
        "next_trading_session_open": next_open,
        "calendar_sha256": calendar_sha256,
        "source": source,
        "source_ref_id": source_ref_id,
        "source_document_sha256": source_document_sha256,
        "validation_status": "passed",
    }

def _freeze_availability(
    *,
    freeze_at: str,
    calendar_sha256: str,
    source: str,
    source_ref_id: str,
    source_document_sha256: str,
) -> dict[str, Any]:
    return {
        "published_at": freeze_at,
        "publication_time_precision": "timestamp",
        "observed_at": freeze_at,
        "available_from": freeze_at,
        "calendar_sha256": calendar_sha256,
        "source": source,
        "source_ref_id": source_ref_id,
        "source_document_sha256": source_document_sha256,
        "validation_status": "passed",
    }

def _calendar_contract(
    connection: sqlite3.Connection,
    *,
    freeze_at: str,
    allowed_task_ids: frozenset[str],
    used_rows: dict[str, dict[str, Any]],
    receipts: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[str], list[str]]:
    freeze_key = _date_key(freeze_at[:10])
    rows = _query_calendar_rows(
        connection,
        freeze_key=freeze_key,
        allowed_task_ids=allowed_task_ids,
    )
    by_date: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_date.setdefault(str(row["record_date"]), []).append(row)
    start = date(1991, 1, 1)
    end = datetime.strptime(freeze_key, "%Y%m%d").date()
    expected_count = (end - start).days + 1
    if len(by_date) != expected_count:
        raise Phase3ExportError("exchange calendar slice is incomplete")
    session_opens: list[str] = []
    calendar_dependencies: list[dict[str, Any]] = []
    for key in sorted(by_date):
        values = {
            (
                str(_parse_payload(row["payload_json"]).get("exchange") or ""),
                str(_parse_payload(row["payload_json"]).get("is_open") or "0"),
            )
            for row in by_date[key]
        }
        if len(values) != 1 or next(iter(values))[0] != "SSE":
            raise Phase3ExportError("exchange calendar contains a same-day conflict")
        is_open = next(iter(values))[1] == "1"
        if is_open:
            session_opens.append(f"{_iso_date(key)}T09:30:00+08:00")
        _use_rows(used_rows, by_date[key])
        calendar_dependencies.extend(
            {
                "row_id": row["row_id"],
                "task_id": row["task_id"],
                "response_sha256": row["response_sha256"],
            }
            for row in by_date[key]
        )
    sessions_sha256 = _sha256(session_opens)
    receipt = _receipt(
        "exchange_calendar_slice",
        {
            "as_of": freeze_at[:10],
            "range_start": start.isoformat(),
            "range_end": end.isoformat(),
            "calendar_day_count": expected_count,
            "session_count": len(session_opens),
            "sessions_sha256": sessions_sha256,
            "dependencies": calendar_dependencies,
        },
    )
    receipts[receipt["receipt_id"]] = receipt
    receipt_sha = _sha256(receipt)
    slice_receipt = {
        "exchange_calendar": "SSE_SZSE_COMMON",
        "timezone": "Asia/Shanghai",
        "as_of": freeze_at[:10],
        "session_opens": session_opens,
        "sessions_sha256": sessions_sha256,
        "slice_complete": True,
    }
    contract = _record_hash(
        {
            **slice_receipt,
            "slice_receipt_sha256": _sha256(slice_receipt),
            "source_role": "audited_official_exchange_calendar_slice",
            "source": "tushare_mirror:SSE.trade_cal:user_attested",
            "source_ref_id": receipt["receipt_id"],
            "source_document_sha256": receipt_sha,
        }
    )
    session_dates = [value[:10] for value in session_opens]
    return contract, session_dates, session_opens

def _membership_records(
    connection: sqlite3.Connection,
    *,
    manifest: Mapping[str, Any],
    frozen: Mapping[str, Any],
    allowed_task_ids: frozenset[str],
    used_rows: dict[str, dict[str, Any]],
    receipts: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any], str]:
    records: dict[str, dict[str, Any]] = {}
    dependencies: list[dict[str, Any]] = []
    for sample in manifest["fixed_sample"]["records"]:
        symbol = str(sample["symbol"])
        rows = _query_symbol_api(
            connection,
            symbol=symbol,
            api_name="stock_basic",
            allowed_task_ids=allowed_task_ids,
        )
        if not rows:
            raise Phase3ExportError(f"stock_basic evidence missing for {symbol}")
        payloads = [_parse_payload(row["payload_json"]) for row in rows]
        economic = {
            (
                _date_key(payload.get("list_date")),
                _date_key(payload.get("delist_date")) or None,
                str(payload.get("market") or ""),
                str(payload.get("exchange") or ""),
            )
            for payload in payloads
        }
        if len(economic) != 1:
            raise Phase3ExportError(f"stock_basic identity conflict for {symbol}")
        list_date, delist_date, market, exchange = next(iter(economic))
        if market != "主板" or exchange not in {"SSE", "SZSE"}:
            raise Phase3ExportError(f"non-mainboard identity in fixed sample: {symbol}")
        records[symbol] = {
            "listing_date": list_date,
            "delisting_date": delist_date,
            "source_rows": rows,
        }
        _use_rows(used_rows, rows)
        dependencies.extend(
            {
                "symbol": symbol,
                "row_id": row["row_id"],
                "task_id": row["task_id"],
                "response_sha256": row["response_sha256"],
            }
            for row in rows
        )
    member_symbols = sorted(str(item) for item in frozen["expected_member_symbols"])
    nonmembers = sorted(str(item) for item in frozen["expected_nonmembers"])
    freeze_key = _date_key(frozen["as_of"])
    for symbol in member_symbols:
        record = records[symbol]
        if record["listing_date"] > freeze_key or (
            record["delisting_date"] and record["delisting_date"] < freeze_key
        ):
            raise Phase3ExportError(f"historical member boundary mismatch for {symbol}")
    for symbol in nonmembers:
        record = records[symbol]
        if record["listing_date"] <= freeze_key and (
            not record["delisting_date"] or record["delisting_date"] >= freeze_key
        ):
            raise Phase3ExportError(f"historical nonmember boundary mismatch for {symbol}")
    scope_kind = str(
        (manifest.get("universe_contract") or {}).get("scope_kind")
        or "fixed_pilot"
    )
    if scope_kind not in {"fixed_pilot", "full_market"}:
        raise Phase3ExportError("historical universe scope is invalid")
    membership_receipt = _receipt(
        (
            "historical_full_market_membership"
            if scope_kind == "full_market"
            else "historical_fixed_pilot_membership"
        ),
        {
            "as_of": str(frozen["as_of"]),
            "manifest_sha256": manifest["manifest_sha256"],
            "member_symbols": member_symbols,
            "negative_boundary_symbols": nonmembers,
            "dependencies": dependencies,
        },
    )
    receipts[membership_receipt["receipt_id"]] = membership_receipt
    membership_sha = _sha256(membership_receipt)
    universe_id = (
        f"upstream-berkshire-mainboard-{freeze_key}"
        if scope_kind == "full_market"
        else f"upstream-berkshire-fixed20-{freeze_key}"
    )
    members_sha = _sha256(member_symbols)
    universe = _record_hash(
        {
            "universe_id": universe_id,
            "market": MARKET,
            "as_of": str(frozen["as_of"]),
            "historical_membership_required": True,
            "scope_kind": scope_kind,
            "member_symbols": member_symbols,
            "screen_symbols": member_symbols,
            "member_count": len(member_symbols),
            "screen_count": len(member_symbols),
            "members_sha256": members_sha,
            "screen_sha256": members_sha,
            "membership_source_sha256": membership_sha,
        }
    )
    return records, universe, membership_sha

def _eligible_financial_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    freeze_at: str,
    session_dates: Sequence[str],
    session_opens: Sequence[str],
    require_supplement: bool,
) -> list[tuple[dict[str, Any], dict[str, Any], str]]:
    eligible: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    for row in rows:
        if require_supplement and row["task_group"] != SUPPLEMENT_GROUP:
            continue
        payload = _parse_payload(str(row["payload_json"]))
        period = _date_key(payload.get("end_date"))
        published = _date_key(payload.get("f_ann_date") or payload.get("ann_date"))
        if not period.endswith("1231") or not published:
            continue
        report_type = str(payload.get("report_type") or "1")
        if report_type != "1":
            continue
        published_iso = _iso_date(published)
        next_open = _next_session(published_iso, session_dates, session_opens)
        if next_open is None or next_open > freeze_at:
            continue
        eligible.append((dict(row), payload, next_open))
    return eligible

def _annual_anchor_and_type(
    connection: sqlite3.Connection,
    *,
    symbol: str,
    frozen: Mapping[str, Any],
    allowed_task_ids: frozenset[str],
    calendar_sha256: str,
    session_dates: Sequence[str],
    session_opens: Sequence[str],
    used_rows: dict[str, dict[str, Any]],
    receipts: dict[str, dict[str, Any]],
    company_type_quarantine: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], str, list[tuple[dict[str, Any], dict[str, Any], str]]]:
    rows = _query_symbol_api(
        connection,
        symbol=symbol,
        api_name="income",
        allowed_task_ids=allowed_task_ids,
    )
    eligible = _eligible_financial_rows(
        rows,
        freeze_at=str(frozen["freeze_at"]),
        session_dates=session_dates,
        session_opens=session_opens,
        require_supplement=True,
    )
    if not eligible:
        raise Phase3ExportError(f"annual income availability index empty for {symbol}")
    periods = sorted({_iso_date(payload["end_date"]) for _row, payload, _open in eligible})
    required_period = periods[-1]
    latest_period_key = _date_key(required_period)
    latest_rows = [item for item in eligible if _date_key(item[1]["end_date"]) == latest_period_key]
    latest_available = max(item[2] for item in latest_rows)
    type_values = {
        str(payload.get("comp_type") or "")
        for _row, payload, available in latest_rows
        if available == latest_available
    }
    quarantine_policy = company_type_quarantine or {}
    approved_codes = quarantine_policy.get("raw_codes_by_symbol", {}).get(symbol)
    ambiguous = len(type_values) != 1 or next(iter(type_values)) not in COMPANY_TYPE_MAP
    allow_new_types = quarantine_policy.get("allow_additional_company_type_issues") is True
    if approved_codes is not None or (ambiguous and allow_new_types):
        if approved_codes is not None and not allow_new_types and (not type_values or not type_values.issubset(set(approved_codes))):
            raise Phase3ExportError(f"company type outside approved quarantine for {symbol}")
        # A data-quality exception is not a new economic classification. In
        # particular, a lone historical 2 must not silently grant a bank exemption.
        company_type = "unknown"
        quarantine = _receipt("company_type_pending_evidence", {
            "symbol": symbol, "as_of": frozen["as_of"],
            "report_period": required_period, "raw_comp_types": sorted(type_values),
            "reason": "user_approved_unverified_company_type_mapping",
            "source_issue": "conflicting_codes" if len(type_values) > 1 else "unmapped_or_missing_code" if ambiguous else "previously_unverified_mapping",
            "input_revision_sha256": quarantine_policy["revision_sha256"],
            "replacement": "unknown", "historical_member_removed": False,
            "dependency_row_ids": sorted(row["row_id"] for row, _payload, available in latest_rows if available == latest_available),
        })
        receipts[quarantine["receipt_id"]] = quarantine
    else:
        if ambiguous:
            raise Phase3ExportError(f"company type is ambiguous for {symbol}")
        company_type = COMPANY_TYPE_MAP[next(iter(type_values))]
    _use_rows(used_rows, [row for row, _payload, _open in eligible])
    receipt = _receipt(
        "annual_period_availability_index",
        {
            "symbol": symbol,
            "as_of": frozen["as_of"],
            "available_annual_periods": periods,
            "row_count": len(periods),
            "query_complete": True,
            "dependency_row_ids": sorted(row["row_id"] for row, _payload, _open in eligible),
        },
    )
    receipts[receipt["receipt_id"]] = receipt
    query_receipt = {
        "symbol": symbol,
        "as_of": frozen["as_of"],
        "available_annual_periods": periods,
        "row_count": len(periods),
        "query_complete": True,
    }
    anchor = _record_hash(
        {
            "symbol": symbol,
            "as_of": frozen["as_of"],
            "required_annual_period_at_freeze": required_period,
            "selection_rule": "latest_annual_report_available_at_freeze",
            "availability_index_role": "audited_neutral_annual_period_index",
            "available_annual_periods": periods,
            "row_count": len(periods),
            "query_complete": True,
            "query_result_sha256": _sha256(query_receipt),
            **_freeze_availability(
                freeze_at=str(frozen["freeze_at"]),
                calendar_sha256=calendar_sha256,
                source="phase3:annual-period-index-receipt",
                source_ref_id=receipt["receipt_id"],
                source_document_sha256=_sha256(receipt),
            ),
        }
    )
    return anchor, company_type, eligible

def _fact_period_allowed(metric: str, year: int, anchor_year: int) -> bool:
    if metric in LONG_WINDOW_METRICS:
        return anchor_year - 9 <= year <= anchor_year
    if metric in FIVE_YEAR_METRICS:
        return anchor_year - 4 <= year <= anchor_year
    return metric in ANCHOR_METRICS and year == anchor_year

def _build_facts(
    connection: sqlite3.Connection,
    *,
    symbol: str,
    anchor_period: str,
    frozen: Mapping[str, Any],
    allowed_task_ids: frozenset[str],
    calendar_sha256: str,
    session_dates: Sequence[str],
    session_opens: Sequence[str],
    used_rows: dict[str, dict[str, Any]],
    conflicts: list[dict[str, Any]],
    allowed_periods: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    anchor_year = int(anchor_period[:4])
    api_rows = {
        api_name: _query_symbol_api(
            connection,
            symbol=symbol,
            api_name=api_name,
            allowed_task_ids=allowed_task_ids,
        )
        for api_name in {spec[0] for spec in METRIC_SPECS.values()}
    }
    facts: list[dict[str, Any]] = []
    for metric, (api_name, field, raw_unit, source_field) in METRIC_SPECS.items():
        eligible = _eligible_financial_rows(
            api_rows[api_name],
            freeze_at=str(frozen["freeze_at"]),
            session_dates=session_dates,
            session_opens=session_opens,
            require_supplement=api_name in {"income", "fina_indicator"},
        )
        candidates: dict[
            tuple[str, str], list[tuple[dict[str, Any], Decimal | None, str]]
        ] = {}
        for row, payload, available in eligible:
            period = _iso_date(payload["end_date"])
            if allowed_periods is not None and period not in allowed_periods:
                continue
            year = int(period[:4])
            if not _fact_period_allowed(metric, year, anchor_year):
                continue
            value = _decimal(payload.get(field))
            if field not in payload:
                continue
            published = _iso_date(payload.get("f_ann_date") or payload.get("ann_date"))
            candidates.setdefault((period, published), []).append((row, value, available))
        blocked_periods: set[str] = set()
        collapsed: list[tuple[str, str, str, dict[str, Any], Decimal]] = []
        for (period, published), versions in sorted(candidates.items()):
            values = {value for _row, value, _available in versions}
            _use_rows(used_rows, [row for row, _value, _available in versions])
            if len(values) > 1:
                blocked_periods.add(period)
                conflicts.append(
                    {
                        "symbol": symbol,
                        "metric": metric,
                        "report_period": period,
                        "published_at": published,
                        "policy": "quarantine_entire_metric_period",
                        "source_row_ids": sorted(row["row_id"] for row, _value, _available in versions),
                    }
                )
                continue
            if values == {None}:
                continue
            selected = min(
                (item for item in versions if item[1] is not None),
                key=lambda item: str(item[0]["row_id"]),
            )
            assert selected[1] is not None
            collapsed.append((period, published, selected[2], selected[0], selected[1]))
        collapsed = [item for item in collapsed if item[0] not in blocked_periods]
        by_period: dict[str, list[tuple[str, str, dict[str, Any], Decimal]]] = {}
        for period, published, available, row, value in collapsed:
            by_period.setdefault(period, []).append((published, available, row, value))
        for period, versions in sorted(by_period.items()):
            by_available: dict[str, list[tuple[str, dict[str, Any], Decimal]]] = {}
            for published, available, row, value in versions:
                by_available.setdefault(available, []).append((published, row, value))
            observable_versions = [
                max(items, key=lambda item: (item[0], str(item[1]["row_id"])))
                + (available,)
                for available, items in sorted(by_available.items())
            ]
            predecessor_id: str | None = None
            predecessor_hash: str | None = None
            for revision, (published, row, value, available) in enumerate(
                observable_versions, start=1
            ):
                fact_id = "ubp3fact_" + _sha256(
                    {
                        "symbol": symbol,
                        "metric": metric,
                        "report_period": period,
                        "published_at": published,
                        "source_row_id": row["row_id"],
                    }
                )[:24]
                fact = {
                    "symbol": symbol,
                    "fact_id": fact_id,
                    "metric": metric,
                    "report_period": period,
                    "report_type": "annual",
                    "statement_scope": "consolidated",
                    "unit": raw_unit,
                    "value": _decimal_text(value),
                    "raw_value": _decimal_text(value),
                    "raw_unit": raw_unit,
                    "source_field": source_field,
                    "normalization_multiplier": "1",
                    "normalized_unit": raw_unit,
                    "published_at": published,
                    "publication_time_precision": "date",
                    "observed_at": available,
                    "available_from": available,
                    "next_trading_session_open": available,
                    "calendar_sha256": calendar_sha256,
                    "revision": revision,
                    "supersedes_fact_id": predecessor_id,
                    "supersedes_payload_sha256": predecessor_hash,
                    "source": f"tushare-pit-ledger:{api_name}",
                    "source_ref_id": row["row_id"],
                    "source_document_sha256": row["response_sha256"],
                    "validation_status": "passed",
                }
                _record_hash(fact)
                predecessor_id = fact_id
                predecessor_hash = str(fact["payload_sha256"])
                facts.append(fact)
    return sorted(
        facts,
        key=lambda item: (
            str(item["metric"]),
            str(item["report_period"]),
            int(item["revision"]),
        ),
    )

def _security_record(
    *,
    symbol: str,
    membership_record: Mapping[str, Any],
    universe: Mapping[str, Any],
    membership_sha: str,
    company_type: str,
    company_type_rows: Sequence[tuple[dict[str, Any], dict[str, Any], str]],
    frozen: Mapping[str, Any],
    calendar_sha256: str,
    receipts: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    dependencies = sorted(
        {str(row["row_id"]) for row in membership_record["source_rows"]}
        | {str(row["row_id"]) for row, _payload, _open in company_type_rows}
    )
    receipt = _receipt(
        "security_master_at_freeze",
        {
            "symbol": symbol,
            "as_of": frozen["as_of"],
            "listing_date": _iso_date(membership_record["listing_date"]),
            "delisting_date_at_freeze": None,
            "company_type": company_type,
            "dependency_row_ids": dependencies,
            "membership_source_sha256": membership_sha,
        },
    )
    receipts[receipt["receipt_id"]] = receipt
    return _record_hash(
        {
            "symbol": symbol,
            "name": symbol,
            "market": MARKET,
            "company_type": company_type,
            "listing_date": _iso_date(membership_record["listing_date"]),
            "delisting_date": None,
            "as_of": frozen["as_of"],
            "universe_id": universe["universe_id"],
            "member_at_freeze": True,
            "members_sha256": universe["members_sha256"],
            "membership_source_sha256": membership_sha,
            **_freeze_availability(
                freeze_at=str(frozen["freeze_at"]),
                calendar_sha256=calendar_sha256,
                source="phase3:security-master-receipt",
                source_ref_id=receipt["receipt_id"],
                source_document_sha256=_sha256(receipt),
            ),
        }
    )

def _share_snapshot(
    *,
    symbol: str,
    rows: Sequence[Mapping[str, Any]],
    calendar_sha256: str,
    session_dates: Sequence[str],
    session_opens: Sequence[str],
    used_rows: dict[str, dict[str, Any]],
    conflicts: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not rows:
        return None
    payloads = [(dict(row), _parse_payload(str(row["payload_json"]))) for row in rows]
    values = {_decimal(payload.get("total_share")) for _row, payload in payloads}
    if None in values or len(values) != 1:
        _use_rows(used_rows, rows)
        conflicts.append(
            {
                "symbol": symbol,
                "metric": "total_shares",
                "as_of_date": _iso_date(rows[0]["record_date"]),
                "policy": "quarantine_entire_snapshot_date",
                "source_row_ids": sorted(str(row["row_id"]) for row in rows),
            }
        )
        return None
    raw_value = next(value for value in values if value is not None)
    record_date = _iso_date(rows[0]["record_date"])
    selected = min(rows, key=lambda item: str(item["row_id"]))
    availability = _date_availability(
        published_date=record_date,
        session_dates=session_dates,
        session_opens=session_opens,
        calendar_sha256=calendar_sha256,
        source="tushare-pit-ledger:daily_basic",
        source_ref_id=str(selected["row_id"]),
        source_document_sha256=str(selected["response_sha256"]),
    )
    if availability is None:
        return None
    _use_rows(used_rows, rows)
    normalized = raw_value * Decimal("10000")
    snapshot_id = "ubp3snap_" + _sha256(
        {"symbol": symbol, "as_of_date": record_date, "row_id": selected["row_id"]}
    )[:24]
    return _record_hash(
        {
            "symbol": symbol,
            "snapshot_id": snapshot_id,
            "as_of_date": record_date,
            "total_shares": _decimal_text(normalized),
            "raw_value": _decimal_text(raw_value),
            "raw_unit": "ten_thousand_shares",
            "source_field": "daily_basic.total_share",
            "normalization_multiplier": "10000",
            "normalized_unit": "shares",
            **availability,
        }
    )

def _share_snapshots(
    connection: sqlite3.Connection,
    *,
    symbol: str,
    frozen: Mapping[str, Any],
    allowed_task_ids: frozenset[str],
    calendar_sha256: str,
    session_dates: Sequence[str],
    session_opens: Sequence[str],
    used_rows: dict[str, dict[str, Any]],
    conflicts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    as_of = datetime.strptime(_date_key(frozen["as_of"]), "%Y%m%d").date()
    end_snapshot = _share_snapshot(
        symbol=symbol,
        rows=_query_snapshot_rows(
            connection,
            symbol=symbol,
            target=as_of.strftime("%Y%m%d"),
            allowed_task_ids=allowed_task_ids,
        ),
        calendar_sha256=calendar_sha256,
        session_dates=session_dates,
        session_opens=session_opens,
        used_rows=used_rows,
        conflicts=conflicts,
    )
    if end_snapshot is None:
        return []
    end_date = date.fromisoformat(str(end_snapshot["as_of_date"]))
    try:
        start = end_date.replace(year=end_date.year - 5)
    except ValueError:
        start = end_date.replace(year=end_date.year - 5, day=28)
    start_snapshot = _share_snapshot(
        symbol=symbol,
        rows=_query_snapshot_rows(
            connection,
            symbol=symbol,
            target=start.strftime("%Y%m%d"),
            allowed_task_ids=allowed_task_ids,
        ),
        calendar_sha256=calendar_sha256,
        session_dates=session_dates,
        session_opens=session_opens,
        used_rows=used_rows,
        conflicts=conflicts,
    )
    snapshots = {str(end_snapshot["as_of_date"]): end_snapshot}
    if start_snapshot is not None:
        snapshots[str(start_snapshot["as_of_date"])] = start_snapshot
    return [snapshots[key] for key in sorted(snapshots)]

def _task_receipts(
    connection: sqlite3.Connection, used_rows: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    task_ids = sorted({str(row["task_id"]) for row in used_rows.values()})
    receipts: list[dict[str, Any]] = []
    for task_id in task_ids:
        row = connection.execute(
            """
            select task_id,schema_version,task_group,api_name,params_json,
                   fields_json,status,attempt_count,provider_row_count,
                   retained_row_count,response_sha256,started_at,completed_at
            from task_state where task_id=?
            """,
            (task_id,),
        ).fetchone()
        if row is None or row[6] != "completed":
            raise Phase3ExportError("used source row is not bound to a completed task")
        receipts.append(
            {
                "task_id": str(row[0]),
                "schema_version": str(row[1]),
                "task_group": str(row[2]),
                "api_name": str(row[3]),
                "params_json": str(row[4]),
                "fields_json": str(row[5]),
                "status": str(row[6]),
                "attempt_count": int(row[7]),
                "provider_row_count": int(row[8]) if row[8] is not None else None,
                "retained_row_count": int(row[9]) if row[9] is not None else None,
                "response_sha256": str(row[10]),
                "started_at": str(row[11]),
                "completed_at": str(row[12]),
            }
        )
    return receipts

def _source_coordinates(
    api_name: str, payload: Mapping[str, Any]
) -> tuple[str, str | None, str | None, str | None]:
    if api_name == "trade_cal":
        return "SSE", _date_key(payload.get("cal_date")) or None, None, None
    symbol = str(payload.get("ts_code") or "")
    if api_name in {"income", "cashflow", "balancesheet", "fina_indicator"}:
        return (
            symbol,
            None,
            _date_key(payload.get("end_date")) or None,
            _date_key(payload.get("f_ann_date") or payload.get("ann_date")) or None,
        )
    if api_name == "dividend":
        return (
            symbol,
            _date_key(payload.get("record_date") or payload.get("ex_date")) or None,
            _date_key(payload.get("end_date")) or None,
            _date_key(payload.get("imp_ann_date") or payload.get("ann_date")) or None,
        )
    return symbol, _date_key(payload.get("trade_date")) or None, None, None

def _validate_source_row_integrity(
    *,
    manifest: Mapping[str, Any],
    used_rows: Mapping[str, Mapping[str, Any]],
    task_receipts: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    receipts = {str(item["task_id"]): item for item in task_receipts}
    endpoint = str(manifest["source_identity"]["endpoint_origin"])
    versions = {
        "foundation_v0_without_task_id": 0,
        "foundation_v1_with_task_id": 0,
        "phase3_v1_with_task_id": 0,
    }
    derived_bindings: list[dict[str, Any]] = []
    for row in used_rows.values():
        task_id = str(row["task_id"])
        receipt = receipts.get(task_id)
        if receipt is None:
            raise Phase3ExportError("source row task receipt is missing")
        task_api = str(receipt["api_name"])
        source_api = str(row["api_name"])
        expected_source_api = (
            task_api.removesuffix("_vip") if task_api.endswith("_vip") else task_api
        )
        if (
            str(row["task_group"]) != str(receipt["task_group"])
            or source_api != expected_source_api
        ):
            raise Phase3ExportError("source row task identity mismatch")
        try:
            payload = json.loads(str(row["payload_json"]))
            if not isinstance(payload, dict):
                raise TypeError("payload is not an object")
            _canonical_bytes(payload)
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise Phase3ExportError("source row payload is invalid") from exc
        params = json.loads(str(receipt["params_json"]))
        if not isinstance(params, dict):
            raise Phase3ExportError("source row task params are invalid")
        fields = json.loads(str(receipt["fields_json"]))
        if not isinstance(fields, list) or set(payload) != {
            str(item) for item in fields
        }:
            raise Phase3ExportError("source row fields do not match task scope")
        requested_symbols = {
            item for item in str(params.get("ts_code") or "").split(",") if item
        }
        if requested_symbols and str(payload.get("ts_code") or "") not in requested_symbols:
            raise Phase3ExportError("source row symbol is outside task scope")
        scoped_date = _date_key(
            payload.get("end_date")
            if source_api
            in {"income", "cashflow", "balancesheet", "fina_indicator"}
            else payload.get("trade_date")
            or payload.get("cal_date")
            or payload.get("end_date")
        )
        exact_date = _date_key(params.get("trade_date") or params.get("period"))
        start_date = _date_key(params.get("start_date"))
        end_date = _date_key(params.get("end_date"))
        if exact_date and scoped_date != exact_date:
            raise Phase3ExportError("source row date is outside task scope")
        if start_date and end_date and not start_date <= scoped_date <= end_date:
            raise Phase3ExportError("source row date is outside task scope")
        if params.get("list_status") is not None and str(
            payload.get("list_status") or ""
        ) != str(params["list_status"]):
            raise Phase3ExportError("source row list status is outside task scope")
        if params.get("exchange") is not None and str(
            payload.get("exchange") or ""
        ) != str(params["exchange"]):
            raise Phase3ExportError("source row exchange is outside task scope")
        if str(row["retrieved_at"]) != str(receipt["completed_at"]):
            raise Phase3ExportError("source row retrieval receipt mismatch")
        schema = str(receipt["schema_version"])
        if schema == "TusharePITBulkIngestion.v1":
            identity_v0 = {
                "source_origin": endpoint,
                "api_name": task_api,
                "payload": payload,
            }
            identity_v1 = {**identity_v0, "task_id": task_id}
            allowed_row_ids = {
                "tpfr_" + _sha256(identity_v0)[:24]: "foundation_v0_without_task_id",
                "tpfr_" + _sha256(identity_v1)[:24]: "foundation_v1_with_task_id",
            }
        elif schema == "UpstreamBerkshirePITPhase3Collection.v1":
            identity = {
                "endpoint_origin": endpoint,
                "api_name": task_api,
                "task_id": task_id,
                "payload": payload,
            }
            allowed_row_ids = {
                "ubp3r_" + _sha256(identity)[:24]: "phase3_v1_with_task_id"
            }
        else:
            raise Phase3ExportError("source row task schema is not allowed")
        identity_version = allowed_row_ids.get(str(row["row_id"]))
        if identity_version is None:
            raise Phase3ExportError("source row content hash mismatch")
        versions[identity_version] += 1
        expected_coordinates = _source_coordinates(source_api, payload)
        actual_coordinates = (
            str(row["symbol"]),
            str(row["record_date"]) if row["record_date"] is not None else None,
            str(row["report_period"]) if row["report_period"] is not None else None,
            str(row["observed_date"]) if row["observed_date"] is not None else None,
        )
        if actual_coordinates != expected_coordinates:
            raise Phase3ExportError("source row coordinates do not match payload")
        derived_bindings.append(
            {
                "identity_version": identity_version,
                "task_id": task_id,
                "row_id": row["row_id"],
                "payload_sha256": _sha256(payload),
                "response_sha256": receipt["response_sha256"],
                "retrieved_at": row["retrieved_at"],
            }
        )
    return {
        **versions,
        "derived_binding_count": len(derived_bindings),
        "derived_binding_set_sha256": _sha256(
            sorted(derived_bindings, key=lambda item: str(item["row_id"]))
        ),
    }
