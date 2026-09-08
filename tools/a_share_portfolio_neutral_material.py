"""Unchanged neutral freeze assembly; explicit imports from the fork source parser."""
from __future__ import annotations
from typing import Any, Mapping
from a_share_portfolio_neutral_pit import (
    Phase3ExportError, _annual_anchor_and_type, _build_facts, _calendar_contract,
    _freeze_availability, _membership_records, _receipt, _record_hash,
    _security_record, _sha256, _share_snapshots)

def _unknown_annual_anchor(
    *,
    symbol: str,
    frozen: Mapping[str, Any],
    calendar_sha256: str,
    receipts: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    content = {
        "symbol": symbol,
        "as_of": frozen["as_of"],
        "available_annual_periods": [],
        "row_count": 0,
        "query_complete": False,
        "dependency_row_ids": [],
        "reason": "no_annual_income_available_at_freeze",
    }
    receipt = _receipt("annual_period_availability_index_unknown", content)
    receipts[receipt["receipt_id"]] = receipt
    query_receipt = {
        "symbol": symbol,
        "as_of": frozen["as_of"],
        "available_annual_periods": [],
        "row_count": 0,
        "query_complete": False,
    }
    return _record_hash(
        {
            "symbol": symbol,
            "as_of": frozen["as_of"],
            "required_annual_period_at_freeze": None,
            "selection_rule": "latest_annual_report_available_at_freeze",
            "availability_index_role": "audited_neutral_annual_period_index",
            "available_annual_periods": [],
            "row_count": 0,
            "query_complete": False,
            "query_result_sha256": _sha256(query_receipt),
            **_freeze_availability(
                freeze_at=str(frozen["freeze_at"]),
                calendar_sha256=calendar_sha256,
                source="phase4b:empty-annual-period-index-receipt",
                source_ref_id=receipt["receipt_id"],
                source_document_sha256=_sha256(receipt),
            ),
        }
    )

def _prepare_freeze_material(
    *,
    connection: Any,
    manifest: Mapping[str, Any],
    frozen: Mapping[str, Any],
    allowed_task_ids: frozenset[str],
) -> dict[str, Any]:
    used_rows: dict[str, dict[str, Any]] = {}
    receipts: dict[str, dict[str, Any]] = {}
    conflicts: list[dict[str, Any]] = []
    calendar, session_dates, session_opens = _calendar_contract(
        connection,
        freeze_at=str(frozen["freeze_at"]),
        allowed_task_ids=allowed_task_ids,
        used_rows=used_rows,
        receipts=receipts,
    )
    membership_records, universe, membership_sha = _membership_records(
        connection,
        manifest=manifest,
        frozen=frozen,
        allowed_task_ids=allowed_task_ids,
        used_rows=used_rows,
        receipts=receipts,
    )
    companies: list[dict[str, Any]] = []
    unknown_annual_symbols: list[str] = []
    for symbol_value in universe["screen_symbols"]:
        symbol = str(symbol_value)
        try:
            anchor, company_type, eligible_income = _annual_anchor_and_type(
                connection,
                symbol=symbol,
                frozen=frozen,
                allowed_task_ids=allowed_task_ids,
                calendar_sha256=calendar["sessions_sha256"],
                session_dates=session_dates,
                session_opens=session_opens,
                used_rows=used_rows,
                receipts=receipts,
                company_type_quarantine=manifest.get("company_type_quarantine"),
            )
        except Phase3ExportError as exc:
            if not str(exc).startswith("annual income availability index empty"):
                raise
            anchor = _unknown_annual_anchor(
                symbol=symbol,
                frozen=frozen,
                calendar_sha256=calendar["sessions_sha256"],
                receipts=receipts,
            )
            company_type = "unknown"
            eligible_income = []
            unknown_annual_symbols.append(symbol)
        security = _security_record(
            symbol=symbol,
            membership_record=membership_records[symbol],
            universe=universe,
            membership_sha=membership_sha,
            company_type=company_type,
            company_type_rows=eligible_income,
            frozen=frozen,
            calendar_sha256=calendar["sessions_sha256"],
            receipts=receipts,
        )
        required_period = anchor["required_annual_period_at_freeze"]
        facts = (
            _build_facts(
                connection,
                symbol=symbol,
                anchor_period=str(required_period),
                frozen=frozen,
                allowed_task_ids=allowed_task_ids,
                calendar_sha256=calendar["sessions_sha256"],
                session_dates=session_dates,
                session_opens=session_opens,
                used_rows=used_rows,
                conflicts=conflicts,
                allowed_periods=frozenset(
                    str(item) for item in anchor["available_annual_periods"]
                ),
            )
            if required_period is not None
            else []
        )
        snapshots = _share_snapshots(
            connection,
            symbol=symbol,
            frozen=frozen,
            allowed_task_ids=allowed_task_ids,
            calendar_sha256=calendar["sessions_sha256"],
            session_dates=session_dates,
            session_opens=session_opens,
            used_rows=used_rows,
            conflicts=conflicts,
        )
        companies.append(
            {
                "symbol": symbol,
                "security_master_record": security,
                "annual_period_anchor": anchor,
                "share_action_reconciliation_record": None,
                "facts": facts,
                "share_snapshots": snapshots,
                "corporate_actions": [],
            }
        )
    return {
        "calendar": calendar,
        "universe": universe,
        "companies": companies,
        "used_rows": used_rows,
        "receipts": receipts,
        "conflicts": conflicts,
        "unknown_annual_symbols": unknown_annual_symbols,
    }
