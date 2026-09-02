#!/usr/bin/env python3
"""Strict point-in-time A-share adapter for AI Berkshire's quality screen.

This is an exclusion screen, not a ranker.  It consumes an immutable bundle of
already-normalized annual facts and emits only PASS_STRICT, REVIEW_EXEMPT,
REJECT, or UNKNOWN.  It never downloads data, calls a model, fills missing
values, or selects a Top-N list.

The canonical thresholds and exemptions live in ``skills/quality-screen.md``.
This tool makes the arithmetic and historical-availability rules explicit for
A-share replay while preserving that upstream workflow.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


INPUT_SCHEMA = "AsharePITQualityScreenInput.v1"
OUTPUT_SCHEMA = "AsharePITQualityScreenResult.v2"
TEST_OUTPUT_SCHEMA = "AsharePITQualityScreenTestResult.v2"
PHASE3_ATTESTATION_SCHEMA = "AsharePITPhase3Attestation.v1"
PHASE3_RELEASE_SCHEMA = "AsharePITPhase3Release.v1"
PHASE3_RELEASE_PATH = "config/a_share_pit_phase3_release.json"
PHASE5_RELEASE_PATH = "config/a_share_pit_phase5_release.json"
TOOL_VERSION = "ai-berkshire.a-share-pit-quality-screen.3"
CANONICAL_WORKFLOW = "skills/quality-screen.md"
ADAPTER_PATH = "tools/a_share_pit_quality_screen.py"
CANONICAL_WORKFLOW_SHA256 = "94d6c9fc5b1741a3f4d1738add3261a5cb6295880730f8a87ba0abbf64eb56fc"
LOCKED_UPSTREAM_COMMIT = "58d09b1c825f3531ae3eace7d1216560511520b2"
APPROVED_FORK_REPOSITORY = "https://github.com/SteveTangent/ai-berkshire.git"
APPROVED_FORK_ORIGIN_URLS = {
    APPROVED_FORK_REPOSITORY,
    "git@github.com:SteveTangent/ai-berkshire.git",
    "ssh://git@github.com/SteveTangent/ai-berkshire.git",
}
ALLOWED_STATUSES = ("PASS_STRICT", "REVIEW_EXEMPT", "REJECT", "UNKNOWN")
PHASE3_ATTESTATION_KEYS = {
    "schema_version",
    "status",
    "freeze_at",
    "manifest_sha256",
    "selected_source_slice_row_set_receipt_sha256",
    "input_sha256",
    "source_slice_sha256",
    "acceptance_sha256",
    "timestamp_violation_count",
    "future_row_count",
    "historical_identity_mismatch_count",
    "unquarantined_conflict_count",
    "double_source_severe_difference_count",
    "attestation_sha256",
}
PHASE3_ZERO_COUNT_KEYS = (
    "timestamp_violation_count",
    "future_row_count",
    "historical_identity_mismatch_count",
    "unquarantined_conflict_count",
    "double_source_severe_difference_count",
)
PHASE3_RELEASE_KEYS = {
    "schema_version",
    "status",
    "strategy_adapter_sha256",
    "entries",
    "release_sha256",
}
PHASE3_RELEASE_ENTRY_KEYS = {
    "freeze_at",
    "manifest_sha256",
    "selected_source_slice_row_set_receipt_sha256",
    "input_sha256",
    "source_slice_sha256",
    "acceptance_sha256",
    "attestation_sha256",
}
FORBIDDEN_STRATEGY_KEYS = {
    "strategy_rank",
    "rank",
    "score",
    "candidate_order",
    "top_n",
    "portfolio_action",
    "future_return",
    "asv3_score",
    "qlib_score",
    "v11_score",
    "council_action",
    "model_decision",
}
AVAILABILITY_KEYS = {
    "published_at",
    "publication_time_precision",
    "observed_at",
    "available_from",
    "next_trading_session_open",
    "calendar_sha256",
}
PROVENANCE_KEYS = {
    "source",
    "source_ref_id",
    "source_document_sha256",
    "payload_sha256",
    "validation_status",
}
INPUT_KEYS = {
    "schema_version",
    "payload_sha256",
    "freeze_at",
    "market",
    "strategy_identity",
    "source_contract",
    "calendar_contract",
    "universe_contract",
    "companies",
}
SOURCE_CONTRACT_KEYS = {
    "provider",
    "provider_role",
    "ledger_sha256",
    "selected_source_slice_row_set_receipt_sha256",
    "annual_anchor_query_complete_scope",
    "foundation_full_ledger_row_set_attested",
    "provider_query_completeness_attested",
}
STRATEGY_IDENTITY_KEYS = {
    "upstream_repository",
    "upstream_commit",
    "fork_repository",
    "fork_commit",
    "workflow_path",
    "workflow_sha256",
    "adapter_path",
    "adapter_sha256",
}
CALENDAR_CONTRACT_KEYS = {
    "exchange_calendar",
    "timezone",
    "as_of",
    "session_opens",
    "sessions_sha256",
    "slice_complete",
    "slice_receipt_sha256",
    "source_role",
    "source",
    "source_ref_id",
    "source_document_sha256",
    "payload_sha256",
}
UNIVERSE_CONTRACT_KEYS = {
    "universe_id",
    "market",
    "as_of",
    "historical_membership_required",
    "scope_kind",
    "member_symbols",
    "screen_symbols",
    "member_count",
    "screen_count",
    "members_sha256",
    "screen_sha256",
    "membership_source_sha256",
    "payload_sha256",
}
COMPANY_KEYS = {
    "symbol",
    "security_master_record",
    "annual_period_anchor",
    "share_action_reconciliation_record",
    "facts",
    "share_snapshots",
    "corporate_actions",
}
SECURITY_MASTER_KEYS = {
    "symbol",
    "name",
    "market",
    "company_type",
    "listing_date",
    "delisting_date",
    "as_of",
    "universe_id",
    "member_at_freeze",
    "members_sha256",
    "membership_source_sha256",
} | AVAILABILITY_KEYS | PROVENANCE_KEYS
ANNUAL_ANCHOR_KEYS = {
    "symbol",
    "as_of",
    "required_annual_period_at_freeze",
    "selection_rule",
    "availability_index_role",
    "available_annual_periods",
    "row_count",
    "query_complete",
    "query_result_sha256",
} | AVAILABILITY_KEYS | PROVENANCE_KEYS
FACT_KEYS = {
    "symbol",
    "fact_id",
    "metric",
    "report_period",
    "report_type",
    "statement_scope",
    "unit",
    "value",
    "raw_value",
    "raw_unit",
    "source_field",
    "normalization_multiplier",
    "normalized_unit",
    "revision",
    "supersedes_fact_id",
    "supersedes_payload_sha256",
} | AVAILABILITY_KEYS | PROVENANCE_KEYS
ACTION_KEYS = {
    "symbol",
    "action_id",
    "action_type",
    "effective_date",
    "share_multiplier",
} | AVAILABILITY_KEYS | PROVENANCE_KEYS
SHARE_SNAPSHOT_KEYS = {
    "symbol",
    "snapshot_id",
    "as_of_date",
    "total_shares",
    "raw_value",
    "raw_unit",
    "source_field",
    "normalization_multiplier",
    "normalized_unit",
} | AVAILABILITY_KEYS | PROVENANCE_KEYS
RECONCILIATION_KEYS = {
    "symbol",
    "as_of",
    "lineage_complete",
    "reconciliation_status",
    "action_payload_sha256s",
    "snapshot_ids",
    "snapshot_payload_sha256s",
    "coverage_start_date",
    "coverage_end_date",
} | AVAILABILITY_KEYS | PROVENANCE_KEYS
ALLOWED_METRICS = {
    "revenue_cny",
    "operating_cost_cny",
    "parent_net_profit_cny",
    "net_profit_total_cny",
    "total_profit_cny",
    "ebit_cny",
    "interest_expense_cny",
    "operating_cash_flow_cny",
    "capital_expenditure_cash_paid_cny",
    "parent_equity_cny",
    "roe_pct",
}
SOURCE_FIELDS_BY_METRIC = {
    "revenue_cny": {"income.revenue"},
    "operating_cost_cny": {"income.oper_cost"},
    "parent_net_profit_cny": {"income.n_income_attr_p"},
    "net_profit_total_cny": {"income.n_income"},
    "total_profit_cny": {"income.total_profit"},
    "ebit_cny": {"fina_indicator.ebit", "income.ebit"},
    "interest_expense_cny": {
        "income.fin_exp_int_exp",
        "fina_indicator.interst_income",
    },
    "operating_cash_flow_cny": {"cashflow.n_cashflow_act"},
    "capital_expenditure_cash_paid_cny": {
        "cashflow.c_pay_acq_const_fiolta"
    },
    "parent_equity_cny": {"balancesheet.total_hldr_eqy_exc_min_int"},
    "roe_pct": {
        "fina_indicator.roe_waa",
        "annual_report.weighted_average_roe",
    },
}
FINANCIAL_INTEREST_NA = {"bank", "insurance"}
NEUTRAL_SHARE_ACTIONS = {"bonus_issue", "stock_dividend", "stock_split"}
MERGER_SHARE_ACTIONS = {"merger_share_issue"}
NORMALIZATION_MULTIPLIERS = {
    ("CNY", "CNY"): Decimal("1"),
    ("thousand_CNY", "CNY"): Decimal("1000"),
    ("ten_thousand_CNY", "CNY"): Decimal("10000"),
    ("million_CNY", "CNY"): Decimal("1000000"),
    ("percent", "percent"): Decimal("1"),
    ("shares", "shares"): Decimal("1"),
    ("ten_thousand_shares", "shares"): Decimal("10000"),
}
_ZERO = Decimal("0")
_ONE = Decimal("1")
_HUNDRED = Decimal("100")
_DISPLAY_QUANTUM = Decimal("0.000001")
MAX_SHARE_SNAPSHOT_STALENESS_DAYS = 31


class InputContractError(ValueError):
    """Raised when an input bundle violates identity or PIT invariants."""


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    ).encode("utf-8")


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_head(repository_root: Path) -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repository_root,
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise InputContractError("cannot resolve the locked fork HEAD") from exc
    return _require_git_commit(completed.stdout.strip(), "fork HEAD")


def _git_blob_sha256_at(
    repository_root: Path, commit: str, repository_path: str
) -> str:
    try:
        completed = subprocess.run(
            ["git", "show", f"{commit}:{repository_path}"],
            cwd=repository_root,
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise InputContractError(
            f"required identity path is not committed at {commit}: {repository_path}"
        ) from exc
    return hashlib.sha256(completed.stdout).hexdigest()


def _git_blob_sha256(repository_root: Path, repository_path: str) -> str:
    return _git_blob_sha256_at(repository_root, "HEAD", repository_path)


def _git_commit_is_ancestor(
    repository_root: Path, ancestor: str, descendant: str
) -> bool:
    try:
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor, descendant],
            cwd=repository_root,
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 1:
            return False
        raise InputContractError("cannot verify fork commit ancestry") from exc
    except OSError as exc:
        raise InputContractError("cannot verify fork commit ancestry") from exc
    return True


def _verify_committed_path(repository_root: Path, repository_path: str) -> None:
    working_path = repository_root / repository_path
    if not working_path.is_file() or _file_sha256(working_path) != _git_blob_sha256(
        repository_root, repository_path
    ):
        raise InputContractError(
            f"identity path differs from committed HEAD: {repository_path}"
        )
    try:
        completed = subprocess.run(
            [
                "git",
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
                "--",
                repository_path,
            ],
            cwd=repository_root,
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise InputContractError("cannot verify committed identity path") from exc
    if completed.stdout.strip():
        raise InputContractError(
            f"identity path is dirty or untracked: {repository_path}"
        )


def _verify_identity_paths_committed(repository_root: Path) -> None:
    for repository_path in (CANONICAL_WORKFLOW, ADAPTER_PATH):
        _verify_committed_path(repository_root, repository_path)


def _verify_repository_lineage(
    repository_root: Path,
    *,
    expected_base_commit: str = LOCKED_UPSTREAM_COMMIT,
    approved_origin_urls: Sequence[str] = tuple(sorted(APPROVED_FORK_ORIGIN_URLS)),
) -> None:
    expected_base = _require_git_commit(
        expected_base_commit, "expected upstream base commit"
    )
    approved = {str(item) for item in approved_origin_urls if str(item)}
    if not approved:
        raise InputContractError("approved fork origin URL set is empty")
    try:
        origin = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=repository_root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise InputContractError("cannot resolve fork origin URL") from exc
    if origin not in approved:
        raise InputContractError("origin URL is not an approved AI Berkshire fork")
    try:
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", expected_base, "HEAD"],
            cwd=repository_root,
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise InputContractError(
            "locked upstream commit is not an ancestor of fork HEAD"
        ) from exc


def _validate_record_hash(record: Mapping[str, Any], label: str) -> str:
    supplied = _require_sha256(record.get("payload_sha256"), f"{label}.payload_sha256")
    expected = canonical_sha256(
        {key: value for key, value in record.items() if key != "payload_sha256"}
    )
    if supplied != expected:
        raise InputContractError(f"{label}.payload_sha256 does not match its record")
    return supplied


def _require_mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise InputContractError(f"{label} must be an object")
    return dict(value)


def _validate_allowed_keys(
    record: Mapping[str, Any], allowed: set[str], label: str
) -> None:
    unknown = sorted(str(key) for key in record if str(key) not in allowed)
    if unknown:
        raise InputContractError(f"{label} contains unknown fields: {unknown}")


def _reject_strategy_contamination(value: Any, path: str = "input") -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            key_text = str(key)
            if _is_forbidden_strategy_key(key_text):
                raise InputContractError(
                    f"{path}.{key_text} is forbidden strategy contamination"
                )
            _reject_strategy_contamination(nested, f"{path}.{key_text}")
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            _reject_strategy_contamination(nested, f"{path}[{index}]")


def _is_forbidden_strategy_key(key: str) -> bool:
    normalized = key.casefold()
    if normalized in FORBIDDEN_STRATEGY_KEYS:
        return True
    if normalized.startswith(
        ("asv3_", "qlib_", "v11_", "czsc_", "council_", "agent_", "model_")
    ):
        return True
    if (
        normalized.endswith("_score")
        or "rank" in normalized
        or "percentile" in normalized
        or normalized.startswith("candidate_")
        or normalized.endswith("_gate")
    ):
        return True
    if ("future" in normalized or "forward" in normalized) and (
        "return" in normalized or "price" in normalized
    ):
        return True
    return normalized in {"target_weight", "position_weight", "holding_weight"}


def _require_sha256(value: Any, label: str) -> str:
    text = str(value or "").lower()
    if len(text) != 64 or any(ch not in "0123456789abcdef" for ch in text):
        raise InputContractError(f"{label} must be a lowercase SHA256")
    return text


def _require_git_commit(value: Any, label: str) -> str:
    text = str(value or "").lower()
    if len(text) not in {40, 64} or any(ch not in "0123456789abcdef" for ch in text):
        raise InputContractError(f"{label} must be a full git object id")
    return text


def _sorted_unique_symbols(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise InputContractError(f"{label} must be a non-empty array")
    symbols = [str(item or "") for item in value]
    if (
        any(not _is_mainboard_symbol(item) for item in symbols)
        or symbols != sorted(set(symbols))
    ):
        raise InputContractError(
            f"{label} must contain sorted, unique, non-empty Shanghai/Shenzhen mainboard symbols"
        )
    return symbols


def _is_mainboard_symbol(symbol: str) -> bool:
    if len(symbol) != 9 or not symbol[:6].isdigit():
        return False
    prefix = symbol[:3]
    suffix = symbol[6:]
    return (
        suffix == ".SH" and prefix in {"600", "601", "603", "605"}
    ) or (
        suffix == ".SZ" and prefix in {"000", "001", "002", "003"}
    )


def _aware_datetime(value: Any, label: str) -> datetime:
    text = str(value or "")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise InputContractError(f"{label} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise InputContractError(f"{label} must include an explicit timezone")
    if parsed.utcoffset() != timedelta(hours=8):
        raise InputContractError(f"{label} must use the China market +08:00 offset")
    return parsed


def _calendar_date(value: Any, label: str) -> date:
    text = str(value or "")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise InputContractError(f"{label} must be YYYY-MM-DD") from exc


def _published_time(value: Any, precision: Any, label: str) -> tuple[date, datetime | None]:
    text = str(value or "")
    if str(precision or "") == "date":
        return _calendar_date(text, label), None
    if str(precision or "") != "timestamp":
        raise InputContractError(f"{label} precision must be date or timestamp")
    parsed = _aware_datetime(text, label)
    return parsed.date(), parsed


def _decimal(value: Any, label: str) -> Decimal:
    if not isinstance(value, str):
        raise InputContractError(f"{label} must be encoded as a decimal string")
    try:
        parsed = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise InputContractError(f"{label} must be a finite decimal") from exc
    if not parsed.is_finite():
        raise InputContractError(f"{label} must be a finite decimal")
    return parsed


def _display(value: Decimal | None) -> str | None:
    if value is None:
        return None
    rounded = value.quantize(_DISPLAY_QUANTUM, rounding=ROUND_HALF_EVEN)
    text = format(rounded, "f").rstrip("0").rstrip(".")
    return text if text not in {"", "-0"} else "0"


def _validate_normalized_value(
    record: Mapping[str, Any],
    *,
    normalized_value: Decimal,
    normalized_unit: str,
    label: str,
) -> None:
    raw_value = _decimal(record.get("raw_value"), f"{label}.raw_value")
    raw_unit = str(record.get("raw_unit") or "")
    source_field = str(record.get("source_field") or "")
    if not raw_unit or not source_field:
        raise InputContractError(f"{label} requires raw_unit and source_field")
    multiplier = _decimal(
        record.get("normalization_multiplier"),
        f"{label}.normalization_multiplier",
    )
    if multiplier <= 0:
        raise InputContractError(f"{label}.normalization_multiplier must be positive")
    expected_multiplier = NORMALIZATION_MULTIPLIERS.get(
        (raw_unit, normalized_unit)
    )
    if expected_multiplier is None or multiplier != expected_multiplier:
        raise InputContractError(
            f"{label} has an unsupported raw_unit/normalized_unit/multiplier mapping"
        )
    if raw_value * multiplier != normalized_value:
        raise InputContractError(
            f"{label} raw_value × normalization_multiplier does not equal normalized value"
        )
    if record.get("normalized_unit") != normalized_unit:
        raise InputContractError(f"{label}.normalized_unit must be {normalized_unit}")


def _year(period: str) -> int:
    parsed = _calendar_date(period, "report_period")
    if parsed.month != 12 or parsed.day != 31:
        raise InputContractError("only annual 12-31 report periods are accepted")
    return parsed.year


def _validate_calendar_contract(
    raw: Any, *, freeze_at: datetime
) -> tuple[dict[str, Any], tuple[datetime, ...], str]:
    label = "calendar_contract"
    contract = _require_mapping(raw, label)
    _validate_allowed_keys(contract, CALENDAR_CONTRACT_KEYS, label)
    _validate_record_hash(contract, label)
    if contract.get("exchange_calendar") != "SSE_SZSE_COMMON":
        raise InputContractError(
            "calendar_contract.exchange_calendar must be SSE_SZSE_COMMON"
        )
    if contract.get("timezone") != "Asia/Shanghai":
        raise InputContractError("calendar_contract.timezone must be Asia/Shanghai")
    as_of = _calendar_date(contract.get("as_of"), "calendar_contract.as_of")
    if as_of != freeze_at.date():
        raise InputContractError("calendar_contract.as_of must equal freeze_at date")
    raw_sessions = contract.get("session_opens")
    if not isinstance(raw_sessions, list) or not raw_sessions:
        raise InputContractError("calendar_contract.session_opens must be non-empty")
    sessions = tuple(
        _aware_datetime(value, f"calendar_contract.session_opens[{index}]")
        for index, value in enumerate(raw_sessions)
    )
    if list(sessions) != sorted(set(sessions)):
        raise InputContractError(
            "calendar_contract.session_opens must be unique and strictly sorted"
        )
    if any(
        item.weekday() >= 5
        or (item.hour, item.minute, item.second, item.microsecond)
        != (9, 30, 0, 0)
        for item in sessions
    ):
        raise InputContractError(
            "calendar_contract sessions must be Monday-Friday opens at 09:30"
        )
    if any(item.date() > freeze_at.date() for item in sessions):
        raise InputContractError("calendar_contract contains a session after freeze_at")
    sessions_sha256 = _require_sha256(
        contract.get("sessions_sha256"), "calendar_contract.sessions_sha256"
    )
    if sessions_sha256 != canonical_sha256(raw_sessions):
        raise InputContractError(
            "calendar_contract.sessions_sha256 does not match session_opens"
        )
    if contract.get("slice_complete") is not True:
        raise InputContractError(
            "calendar_contract official slice completeness is not proven"
        )
    if contract.get("source_role") != "audited_official_exchange_calendar_slice":
        raise InputContractError("calendar_contract.source_role is invalid")
    receipt_sha256 = _require_sha256(
        contract.get("slice_receipt_sha256"),
        "calendar_contract.slice_receipt_sha256",
    )
    receipt = {
        "exchange_calendar": contract.get("exchange_calendar"),
        "timezone": contract.get("timezone"),
        "as_of": contract.get("as_of"),
        "session_opens": raw_sessions,
        "sessions_sha256": sessions_sha256,
        "slice_complete": True,
    }
    if receipt_sha256 != canonical_sha256(receipt):
        raise InputContractError(
            "calendar_contract.slice_receipt_sha256 does not match calendar slice"
        )
    if not str(contract.get("source") or "") or not str(
        contract.get("source_ref_id") or ""
    ):
        raise InputContractError("calendar_contract requires source and source_ref_id")
    _require_sha256(
        contract.get("source_document_sha256"),
        "calendar_contract.source_document_sha256",
    )
    return contract, sessions, sessions_sha256


def _validate_availability(
    record: Mapping[str, Any],
    *,
    freeze_at: datetime,
    label: str,
    calendar_sessions: Sequence[datetime],
    calendar_sha256: str,
) -> tuple[datetime, datetime]:
    published_date, published_timestamp = _published_time(
        record.get("published_at"),
        record.get("publication_time_precision"),
        f"{label}.published_at",
    )
    observed_at = _aware_datetime(record.get("observed_at"), f"{label}.observed_at")
    available_from = _aware_datetime(
        record.get("available_from"), f"{label}.available_from"
    )
    if (
        _require_sha256(record.get("calendar_sha256"), f"{label}.calendar_sha256")
        != calendar_sha256
    ):
        raise InputContractError(f"{label}.calendar_sha256 does not match frozen calendar")
    if published_timestamp is None:
        # The validated calendar is strictly sorted in one market timezone.
        next_index = bisect_right(calendar_sessions, published_date, key=datetime.date)
        if next_index == len(calendar_sessions):
            raise InputContractError(
                f"{label} has no next session in the frozen calendar slice"
            )
        next_open = calendar_sessions[next_index]
        claimed_next_open = _aware_datetime(
            record.get("next_trading_session_open"),
            f"{label}.next_trading_session_open",
        )
        if claimed_next_open != next_open:
            raise InputContractError(
                f"{label}.next_trading_session_open does not match frozen calendar"
            )
        if available_from.date() <= published_date:
            raise InputContractError(
                f"{label} with date-only publication cannot be available the same day"
            )
        if available_from != next_open:
            raise InputContractError(
                f"{label}.available_from must equal the frozen next trading-session open"
            )
    else:
        if observed_at < published_timestamp or available_from < published_timestamp:
            raise InputContractError(f"{label} predates its publication timestamp")
    if available_from < observed_at:
        raise InputContractError(f"{label}.available_from predates observed_at")
    if observed_at > freeze_at or available_from > freeze_at:
        raise InputContractError(f"{label} is not observable at freeze_at")
    return observed_at, available_from


def _validate_fact(
    raw: Any,
    *,
    freeze_at: datetime,
    company_index: int,
    fact_index: int,
    expected_symbol: str,
    calendar_sessions: Sequence[datetime],
    calendar_sha256: str,
) -> dict[str, Any]:
    label = f"companies[{company_index}].facts[{fact_index}]"
    fact = _require_mapping(raw, label)
    _validate_allowed_keys(fact, FACT_KEYS, label)
    payload_sha256 = _validate_record_hash(fact, label)
    if str(fact.get("symbol") or "") != expected_symbol:
        raise InputContractError(f"{label}.symbol does not match company symbol")
    fact_id = str(fact.get("fact_id") or "")
    if not fact_id:
        raise InputContractError(f"{label}.fact_id is required")
    metric = str(fact.get("metric") or "")
    if metric not in ALLOWED_METRICS:
        raise InputContractError(f"{label}.metric is unsupported: {metric}")
    if str(fact.get("source_field") or "") not in SOURCE_FIELDS_BY_METRIC[metric]:
        raise InputContractError(
            f"{label}.source_field is not allowed for metric {metric}"
        )
    report_period = str(fact.get("report_period") or "")
    report_year = _year(report_period)
    report_period_date = _calendar_date(report_period, f"{label}.report_period")
    if date(report_year, 12, 31) > freeze_at.date():
        raise InputContractError(f"{label}.report_period is later than freeze_at")
    if fact.get("report_type") != "annual":
        raise InputContractError(f"{label}.report_type must be annual")
    if fact.get("statement_scope") != "consolidated":
        raise InputContractError(f"{label}.statement_scope must be consolidated")
    unit = str(fact.get("unit") or "")
    expected_unit = "percent" if metric == "roe_pct" else "CNY"
    if unit != expected_unit:
        raise InputContractError(f"{label}.unit must be {expected_unit}")
    value = _decimal(fact.get("value"), f"{label}.value")
    _validate_normalized_value(
        fact,
        normalized_value=value,
        normalized_unit=expected_unit,
        label=label,
    )
    published_date, _ = _published_time(
        fact.get("published_at"),
        fact.get("publication_time_precision"),
        f"{label}.published_at",
    )
    if published_date <= report_period_date:
        raise InputContractError(
            f"{label}.published_at must be after annual report_period end"
        )
    observed_at, available_from = _validate_availability(
        fact,
        freeze_at=freeze_at,
        label=label,
        calendar_sessions=calendar_sessions,
        calendar_sha256=calendar_sha256,
    )
    if (
        observed_at.date() < report_period_date
        or available_from.date() < report_period_date
    ):
        raise InputContractError(f"{label} is observable before report_period end")
    revision_value = fact.get("revision")
    if isinstance(revision_value, bool) or not isinstance(revision_value, int):
        raise InputContractError(f"{label}.revision must be a positive JSON integer")
    revision = revision_value
    if revision <= 0:
        raise InputContractError(f"{label}.revision must be positive")
    _require_sha256(fact.get("source_document_sha256"), f"{label}.source_document_sha256")
    if not str(fact.get("source") or "") or not str(fact.get("source_ref_id") or ""):
        raise InputContractError(f"{label} requires source and source_ref_id")
    validation_status = str(fact.get("validation_status") or "")
    if validation_status not in {"passed", "warning", "quarantined"}:
        raise InputContractError(f"{label}.validation_status is invalid")
    fact.update(
        {
            "fact_id": fact_id,
            "metric": metric,
            "report_period": report_period,
            "revision": revision,
            "value_decimal": value,
            "validation_status": validation_status,
            "record_payload_sha256": payload_sha256,
        }
    )
    return fact


def _validate_action(
    raw: Any,
    *,
    freeze_at: datetime,
    company_index: int,
    action_index: int,
    expected_symbol: str,
    calendar_sessions: Sequence[datetime],
    calendar_sha256: str,
) -> dict[str, Any]:
    label = f"companies[{company_index}].corporate_actions[{action_index}]"
    action = _require_mapping(raw, label)
    _validate_allowed_keys(action, ACTION_KEYS, label)
    _validate_record_hash(action, label)
    if str(action.get("symbol") or "") != expected_symbol:
        raise InputContractError(f"{label}.symbol does not match company symbol")
    action_id = str(action.get("action_id") or "")
    action_type = str(action.get("action_type") or "")
    if not action_id or action_type not in NEUTRAL_SHARE_ACTIONS | MERGER_SHARE_ACTIONS | {
        "rights_issue",
        "private_placement",
        "public_offering",
        "repurchase",
        "other",
    }:
        raise InputContractError(f"{label} has an invalid identity or action_type")
    effective_date = _calendar_date(action.get("effective_date"), f"{label}.effective_date")
    _validate_availability(
        action,
        freeze_at=freeze_at,
        label=label,
        calendar_sessions=calendar_sessions,
        calendar_sha256=calendar_sha256,
    )
    multiplier = _decimal(action.get("share_multiplier", "1"), f"{label}.share_multiplier")
    if multiplier <= 0:
        raise InputContractError(f"{label}.share_multiplier must be positive")
    _require_sha256(action.get("source_document_sha256"), f"{label}.source_document_sha256")
    if not str(action.get("source") or "") or not str(action.get("source_ref_id") or ""):
        raise InputContractError(f"{label} requires source and source_ref_id")
    if action.get("validation_status") != "passed":
        raise InputContractError(f"{label}.validation_status must be passed")
    action.update(
        {
            "action_id": action_id,
            "action_type": action_type,
            "effective_date_value": effective_date,
            "share_multiplier_decimal": multiplier,
        }
    )
    return action


def _validate_share_snapshot(
    raw: Any,
    *,
    freeze_at: datetime,
    company_index: int,
    snapshot_index: int,
    expected_symbol: str,
    calendar_sessions: Sequence[datetime],
    calendar_sha256: str,
) -> dict[str, Any]:
    label = f"companies[{company_index}].share_snapshots[{snapshot_index}]"
    snapshot = _require_mapping(raw, label)
    _validate_allowed_keys(snapshot, SHARE_SNAPSHOT_KEYS, label)
    _validate_record_hash(snapshot, label)
    if str(snapshot.get("symbol") or "") != expected_symbol:
        raise InputContractError(f"{label}.symbol does not match company symbol")
    snapshot_id = str(snapshot.get("snapshot_id") or "")
    if not snapshot_id:
        raise InputContractError(f"{label}.snapshot_id is required")
    as_of_date = _calendar_date(snapshot.get("as_of_date"), f"{label}.as_of_date")
    if as_of_date > freeze_at.date():
        raise InputContractError(f"{label}.as_of_date is later than freeze_at")
    total_shares = _decimal(snapshot.get("total_shares"), f"{label}.total_shares")
    if total_shares <= 0:
        raise InputContractError(f"{label}.total_shares must be positive")
    if snapshot.get("source_field") != "daily_basic.total_share":
        raise InputContractError(
            f"{label}.source_field must be daily_basic.total_share"
        )
    _validate_normalized_value(
        snapshot,
        normalized_value=total_shares,
        normalized_unit="shares",
        label=label,
    )
    published_date, published_timestamp = _published_time(
        snapshot.get("published_at"),
        snapshot.get("publication_time_precision"),
        f"{label}.published_at",
    )
    if published_date < as_of_date:
        raise InputContractError(f"{label}.published_at predates as_of_date")
    if as_of_date not in {item.date() for item in calendar_sessions}:
        raise InputContractError(
            f"{label}.as_of_date is not a frozen exchange-calendar session"
        )
    observed_at, available_from = _validate_availability(
        snapshot,
        freeze_at=freeze_at,
        label=label,
        calendar_sessions=calendar_sessions,
        calendar_sha256=calendar_sha256,
    )
    if observed_at.date() < as_of_date or available_from.date() < as_of_date:
        raise InputContractError(f"{label} is observable before as_of_date")
    market_close = datetime.combine(
        as_of_date,
        datetime.min.time(),
        tzinfo=freeze_at.tzinfo,
    ) + timedelta(hours=15)
    if published_timestamp is not None and any(
        item.date() == as_of_date and item < market_close
        for item in (published_timestamp, observed_at, available_from)
    ):
        raise InputContractError(
            f"{label} same-day daily_basic timestamps must not precede 15:00+08:00"
        )
    _require_sha256(snapshot.get("source_document_sha256"), f"{label}.source_document_sha256")
    if not str(snapshot.get("source") or "") or not str(snapshot.get("source_ref_id") or ""):
        raise InputContractError(f"{label} requires source and source_ref_id")
    if snapshot.get("validation_status") != "passed":
        raise InputContractError(f"{label}.validation_status must be passed")
    snapshot.update(
        {
            "snapshot_id": snapshot_id,
            "as_of_date_value": as_of_date,
            "total_shares_decimal": total_shares,
        }
    )
    return snapshot


def _validate_security_master_record(
    raw: Any,
    *,
    freeze_at: datetime,
    company_index: int,
    expected_symbol: str,
    universe: Mapping[str, Any],
    calendar_sessions: Sequence[datetime],
    calendar_sha256: str,
) -> dict[str, Any]:
    label = f"companies[{company_index}].security_master_record"
    record = _require_mapping(raw, label)
    _validate_allowed_keys(record, SECURITY_MASTER_KEYS, label)
    _validate_record_hash(record, label)
    if str(record.get("symbol") or "") != expected_symbol:
        raise InputContractError(f"{label}.symbol does not match company symbol")
    if record.get("market") != "A_SHARE_SH_SZ_MAINBOARD":
        raise InputContractError(f"{label}.market is invalid")
    if _calendar_date(record.get("as_of"), f"{label}.as_of") != freeze_at.date():
        raise InputContractError(f"{label}.as_of must equal freeze_at date")
    if record.get("universe_id") != universe.get("universe_id"):
        raise InputContractError(f"{label}.universe_id does not match universe_contract")
    if expected_symbol not in universe["member_symbols_validated"]:
        raise InputContractError(f"{label}.symbol is not in frozen member_symbols")
    if (
        _require_sha256(record.get("members_sha256"), f"{label}.members_sha256")
        != universe.get("members_sha256")
        or _require_sha256(
            record.get("membership_source_sha256"),
            f"{label}.membership_source_sha256",
        )
        != universe.get("membership_source_sha256")
    ):
        raise InputContractError(f"{label} is not bound to the frozen universe evidence")
    if record.get("member_at_freeze") is not True:
        raise InputContractError(f"{label}.member_at_freeze must be true")
    if not str(record.get("name") or "").strip():
        raise InputContractError(f"{label}.name must be non-empty")
    company_type = str(record.get("company_type") or "")
    if company_type not in {
        "industrial",
        "bank",
        "insurance",
        "other_financial",
        "unknown",
    }:
        raise InputContractError(f"{label}.company_type is invalid")
    listing_date = _calendar_date(record.get("listing_date"), f"{label}.listing_date")
    if listing_date > freeze_at.date():
        raise InputContractError(f"{label} was not listed at freeze_at")
    delisting_raw = record.get("delisting_date")
    delisting_date = (
        _calendar_date(delisting_raw, f"{label}.delisting_date")
        if delisting_raw not in {None, ""}
        else None
    )
    if delisting_date is not None and delisting_date < freeze_at.date():
        raise InputContractError(f"{label} was delisted before freeze_at")
    if delisting_date is not None and delisting_date > freeze_at.date():
        raise InputContractError(
            f"{label}.delisting_date after freeze_at is forbidden for an active member"
        )
    _validate_availability(
        record,
        freeze_at=freeze_at,
        label=label,
        calendar_sessions=calendar_sessions,
        calendar_sha256=calendar_sha256,
    )
    if record.get("validation_status") != "passed":
        raise InputContractError(f"{label}.validation_status must be passed")
    if not str(record.get("source") or "") or not str(record.get("source_ref_id") or ""):
        raise InputContractError(f"{label} requires source and source_ref_id")
    _require_sha256(record.get("source_document_sha256"), f"{label}.source_document_sha256")
    record.update(
        {
            "company_type_value": company_type,
            "listing_date_value": listing_date,
            "delisting_date_value": delisting_date,
        }
    )
    return record


def _validate_annual_period_anchor(
    raw: Any,
    *,
    freeze_at: datetime,
    company_index: int,
    expected_symbol: str,
    calendar_sessions: Sequence[datetime],
    calendar_sha256: str,
) -> dict[str, Any]:
    label = f"companies[{company_index}].annual_period_anchor"
    record = _require_mapping(raw, label)
    _validate_allowed_keys(record, ANNUAL_ANCHOR_KEYS, label)
    _validate_record_hash(record, label)
    if str(record.get("symbol") or "") != expected_symbol:
        raise InputContractError(f"{label}.symbol does not match company symbol")
    if _calendar_date(record.get("as_of"), f"{label}.as_of") != freeze_at.date():
        raise InputContractError(f"{label}.as_of must equal freeze_at date")
    if record.get("selection_rule") != "latest_annual_report_available_at_freeze":
        raise InputContractError(f"{label}.selection_rule is invalid")
    if record.get("availability_index_role") != "audited_neutral_annual_period_index":
        raise InputContractError(f"{label}.availability_index_role is invalid")
    query_complete = record.get("query_complete")
    if not isinstance(query_complete, bool):
        raise InputContractError(f"{label}.query_complete must be a JSON boolean")
    raw_periods = record.get("available_annual_periods")
    if not isinstance(raw_periods, list):
        raise InputContractError(f"{label}.available_annual_periods must be an array")
    periods = [str(item or "") for item in raw_periods]
    if periods != sorted(set(periods)):
        raise InputContractError(
            f"{label}.available_annual_periods must be sorted and unique"
        )
    for period in periods:
        period_year = _year(period)
        if date(period_year, 12, 31) > freeze_at.date():
            raise InputContractError(f"{label} availability index contains a future period")
    row_count = record.get("row_count")
    if isinstance(row_count, bool) or not isinstance(row_count, int):
        raise InputContractError(f"{label}.row_count must be a JSON integer")
    if row_count != len(periods):
        raise InputContractError(f"{label}.row_count does not match available periods")
    query_result_sha256 = _require_sha256(
        record.get("query_result_sha256"), f"{label}.query_result_sha256"
    )
    query_receipt = {
        "symbol": expected_symbol,
        "as_of": record.get("as_of"),
        "available_annual_periods": periods,
        "row_count": row_count,
        "query_complete": query_complete,
    }
    if query_result_sha256 != canonical_sha256(query_receipt):
        raise InputContractError(f"{label}.query_result_sha256 does not match receipt")
    claimed_period = record.get("required_annual_period_at_freeze")
    required_period = periods[-1] if query_complete and periods else None
    if query_complete and not periods:
        raise InputContractError(
            f"{label} complete availability index cannot be empty"
        )
    if claimed_period != required_period:
        raise InputContractError(
            f"{label}.required_annual_period_at_freeze must equal the availability-index maximum"
        )
    required_year = _year(required_period) if required_period is not None else None
    _validate_availability(
        record,
        freeze_at=freeze_at,
        label=label,
        calendar_sessions=calendar_sessions,
        calendar_sha256=calendar_sha256,
    )
    if record.get("validation_status") != "passed":
        raise InputContractError(f"{label}.validation_status must be passed")
    if not str(record.get("source") or "") or not str(record.get("source_ref_id") or ""):
        raise InputContractError(f"{label} requires source and source_ref_id")
    _require_sha256(record.get("source_document_sha256"), f"{label}.source_document_sha256")
    record.update(
        {
            "required_annual_year": required_year,
            "availability_index_complete": query_complete,
            "available_annual_periods_validated": periods,
        }
    )
    return record


def _validate_share_action_reconciliation_record(
    raw: Any,
    *,
    freeze_at: datetime,
    company_index: int,
    expected_symbol: str,
    actions: Sequence[Mapping[str, Any]],
    snapshots: Sequence[Mapping[str, Any]],
    calendar_sessions: Sequence[datetime],
    calendar_sha256: str,
) -> dict[str, Any] | None:
    if raw is None:
        return None
    label = f"companies[{company_index}].share_action_reconciliation_record"
    record = _require_mapping(raw, label)
    _validate_allowed_keys(record, RECONCILIATION_KEYS, label)
    _validate_record_hash(record, label)
    if str(record.get("symbol") or "") != expected_symbol:
        raise InputContractError(f"{label}.symbol does not match company symbol")
    if _calendar_date(record.get("as_of"), f"{label}.as_of") != freeze_at.date():
        raise InputContractError(f"{label}.as_of must equal freeze_at date")
    if record.get("lineage_complete") is not True:
        raise InputContractError(f"{label}.lineage_complete must be true")
    if record.get("reconciliation_status") != "passed":
        raise InputContractError(f"{label}.reconciliation_status must be passed")
    action_hashes = record.get("action_payload_sha256s")
    expected_action_hashes = sorted(str(item["payload_sha256"]) for item in actions)
    if (
        not isinstance(action_hashes, list)
        or any(
            not isinstance(item, str)
            or _require_sha256(item, f"{label}.action_payload_sha256s") != item
            for item in action_hashes
        )
        or action_hashes != sorted(set(action_hashes))
        or action_hashes != expected_action_hashes
    ):
        raise InputContractError(
            f"{label}.action_payload_sha256s must exactly match validated actions"
        )
    snapshot_ids = record.get("snapshot_ids")
    expected_snapshot_ids = sorted(str(item["snapshot_id"]) for item in snapshots)
    if (
        not isinstance(snapshot_ids, list)
        or any(not isinstance(item, str) or not item for item in snapshot_ids)
        or snapshot_ids != sorted(set(snapshot_ids))
        or snapshot_ids != expected_snapshot_ids
    ):
        raise InputContractError(
            f"{label}.snapshot_ids must exactly match validated snapshots"
        )
    snapshot_hashes = record.get("snapshot_payload_sha256s")
    expected_snapshot_hashes = sorted(
        str(item["payload_sha256"]) for item in snapshots
    )
    if (
        not isinstance(snapshot_hashes, list)
        or any(
            not isinstance(item, str)
            or _require_sha256(item, f"{label}.snapshot_payload_sha256s") != item
            for item in snapshot_hashes
        )
        or snapshot_hashes != sorted(set(snapshot_hashes))
        or snapshot_hashes != expected_snapshot_hashes
    ):
        raise InputContractError(
            f"{label}.snapshot_payload_sha256s must exactly match validated snapshots"
        )
    expected_start = (
        min(item["as_of_date_value"] for item in snapshots).isoformat()
        if snapshots
        else None
    )
    expected_end = (
        max(item["as_of_date_value"] for item in snapshots).isoformat()
        if snapshots
        else None
    )
    if (
        record.get("coverage_start_date") != expected_start
        or record.get("coverage_end_date") != expected_end
    ):
        raise InputContractError(
            f"{label} coverage dates must exactly match validated snapshots"
        )
    _validate_availability(
        record,
        freeze_at=freeze_at,
        label=label,
        calendar_sessions=calendar_sessions,
        calendar_sha256=calendar_sha256,
    )
    if record.get("validation_status") != "passed":
        raise InputContractError(f"{label}.validation_status must be passed")
    if not str(record.get("source") or "") or not str(record.get("source_ref_id") or ""):
        raise InputContractError(f"{label} requires source and source_ref_id")
    _require_sha256(record.get("source_document_sha256"), f"{label}.source_document_sha256")
    return record


def _validate_lineage(facts: Sequence[Mapping[str, Any]], symbol: str) -> None:
    grouped: defaultdict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    ids: set[str] = set()
    for fact in facts:
        fact_id = str(fact["fact_id"])
        if fact_id in ids:
            raise InputContractError(f"duplicate fact_id for {symbol}: {fact_id}")
        ids.add(fact_id)
        grouped[(str(fact["metric"]), str(fact["report_period"]))].append(fact)
    for key, versions in grouped.items():
        ordered = sorted(versions, key=lambda item: int(item["revision"]))
        revisions = [int(item["revision"]) for item in ordered]
        if revisions != list(range(1, len(ordered) + 1)):
            raise InputContractError(f"non-contiguous revision lineage for {symbol} {key}")
        for index, item in enumerate(ordered):
            expected = None if index == 0 else str(ordered[index - 1]["fact_id"])
            actual = item.get("supersedes_fact_id")
            if (str(actual) if actual is not None else None) != expected:
                raise InputContractError(f"broken supersedes lineage for {symbol} {key}")
            expected_payload = (
                None if index == 0 else str(ordered[index - 1]["payload_sha256"])
            )
            actual_payload = item.get("supersedes_payload_sha256")
            if (
                str(actual_payload) if actual_payload is not None else None
            ) != expected_payload:
                raise InputContractError(
                    f"broken predecessor payload lineage for {symbol} {key}"
                )
            if index == 0:
                continue
            predecessor = ordered[index - 1]
            precision = str(item.get("publication_time_precision") or "")
            if precision != str(predecessor.get("publication_time_precision") or ""):
                raise InputContractError(
                    f"mixed publication precision in revision lineage for {symbol} {key}"
                )
            current_date, current_timestamp = _published_time(
                item.get("published_at"), precision, "revision.published_at"
            )
            previous_date, previous_timestamp = _published_time(
                predecessor.get("published_at"),
                precision,
                "revision.predecessor.published_at",
            )
            current_publication = current_timestamp or current_date
            previous_publication = previous_timestamp or previous_date
            if current_publication <= previous_publication:
                raise InputContractError(
                    f"revision publication time does not increase for {symbol} {key}"
                )
            for timestamp_field in ("observed_at", "available_from"):
                current = _aware_datetime(
                    item.get(timestamp_field), f"revision.{timestamp_field}"
                )
                previous = _aware_datetime(
                    predecessor.get(timestamp_field),
                    f"revision.predecessor.{timestamp_field}",
                )
                if current <= previous:
                    raise InputContractError(
                        f"revision {timestamp_field} does not increase for {symbol} {key}"
                    )


def validate_input(
    payload: Any,
    *,
    repository_root: Path,
    allow_uncommitted_adapter: bool = False,
) -> dict[str, Any]:
    package = _require_mapping(payload, "input")
    _validate_allowed_keys(package, INPUT_KEYS, "input")
    if package.get("schema_version") != INPUT_SCHEMA:
        raise InputContractError(f"schema_version must be {INPUT_SCHEMA}")
    _reject_strategy_contamination(package)
    supplied_payload_sha256 = _require_sha256(package.get("payload_sha256"), "payload_sha256")
    unhashed = {key: value for key, value in package.items() if key != "payload_sha256"}
    if canonical_sha256(unhashed) != supplied_payload_sha256:
        raise InputContractError("payload_sha256 does not match canonical input content")
    freeze_at = _aware_datetime(package.get("freeze_at"), "freeze_at")
    if package.get("market") != "A_SHARE_SH_SZ_MAINBOARD":
        raise InputContractError("market must be A_SHARE_SH_SZ_MAINBOARD")
    _, calendar_sessions, calendar_sha256 = _validate_calendar_contract(
        package.get("calendar_contract"), freeze_at=freeze_at
    )
    source = _require_mapping(package.get("source_contract"), "source_contract")
    _validate_allowed_keys(source, SOURCE_CONTRACT_KEYS, "source_contract")
    if not str(source.get("provider") or ""):
        raise InputContractError("source_contract.provider is required")
    if source.get("provider_role") != "neutral_pit_source":
        raise InputContractError(
            "source_contract.provider_role must be neutral_pit_source"
        )
    _require_sha256(source.get("ledger_sha256"), "source_contract.ledger_sha256")
    _require_sha256(
        source.get("selected_source_slice_row_set_receipt_sha256"),
        "source_contract.selected_source_slice_row_set_receipt_sha256",
    )
    if (
        source.get("annual_anchor_query_complete_scope")
        != "selected_source_slice_as_frozen_by_this_receipt"
        or source.get("foundation_full_ledger_row_set_attested") is not False
        or source.get("provider_query_completeness_attested") is not False
    ):
        raise InputContractError(
            "source_contract must limit completeness to the frozen selected source slice"
        )
    identity = _require_mapping(package.get("strategy_identity"), "strategy_identity")
    _validate_allowed_keys(identity, STRATEGY_IDENTITY_KEYS, "strategy_identity")
    actual_fork_commit = _git_head(repository_root)
    adapter_path = repository_root / ADAPTER_PATH
    if not adapter_path.is_file():
        raise InputContractError(f"A-share adapter missing: {adapter_path}")
    actual_adapter_sha256 = _file_sha256(adapter_path)
    claimed_fork_commit = _require_git_commit(
        identity.get("fork_commit"), "strategy_identity.fork_commit"
    )
    claimed_adapter_matches = bool(
        (
            allow_uncommitted_adapter
            and claimed_fork_commit == actual_fork_commit
        )
        or (
            _git_commit_is_ancestor(
                repository_root, claimed_fork_commit, actual_fork_commit
            )
            and _git_blob_sha256_at(
                repository_root, claimed_fork_commit, ADAPTER_PATH
            )
            == actual_adapter_sha256
        )
    )
    if (
        identity.get("upstream_repository") != "https://github.com/xbtlin/ai-berkshire.git"
        or _require_git_commit(
            identity.get("upstream_commit"), "strategy_identity.upstream_commit"
        )
        != LOCKED_UPSTREAM_COMMIT
        or identity.get("fork_repository") != APPROVED_FORK_REPOSITORY
        or not claimed_adapter_matches
        or identity.get("workflow_path") != CANONICAL_WORKFLOW
        or _require_sha256(
            identity.get("workflow_sha256"), "strategy_identity.workflow_sha256"
        )
        != CANONICAL_WORKFLOW_SHA256
        or identity.get("adapter_path") != ADAPTER_PATH
        or _require_sha256(
            identity.get("adapter_sha256"), "strategy_identity.adapter_sha256"
        )
        != actual_adapter_sha256
    ):
        raise InputContractError(
            "strategy_identity does not match the locked upstream, approved fork lineage, workflow, and adapter"
        )
    universe = _require_mapping(package.get("universe_contract"), "universe_contract")
    _validate_allowed_keys(universe, UNIVERSE_CONTRACT_KEYS, "universe_contract")
    _validate_record_hash(universe, "universe_contract")
    if (
        universe.get("market") != "A_SHARE_SH_SZ_MAINBOARD"
        or universe.get("historical_membership_required") is not True
        or not str(universe.get("universe_id") or "")
    ):
        raise InputContractError("universe_contract must freeze the historical mainboard membership")
    if _calendar_date(universe.get("as_of"), "universe_contract.as_of") != freeze_at.date():
        raise InputContractError("universe_contract.as_of must equal freeze_at date")
    scope_kind = str(universe.get("scope_kind") or "")
    if scope_kind not in {"fixed_pilot", "full_market"}:
        raise InputContractError(
            "universe_contract.scope_kind must be fixed_pilot or full_market"
        )
    member_symbols = _sorted_unique_symbols(
        universe.get("member_symbols"), "universe_contract.member_symbols"
    )
    screen_symbols = _sorted_unique_symbols(
        universe.get("screen_symbols"), "universe_contract.screen_symbols"
    )
    if not set(screen_symbols).issubset(member_symbols):
        raise InputContractError(
            "universe_contract.screen_symbols must be a subset of member_symbols"
        )
    if scope_kind == "full_market" and screen_symbols != member_symbols:
        raise InputContractError(
            "full_market universe must screen every frozen member symbol"
        )
    member_count = universe.get("member_count")
    screen_count = universe.get("screen_count")
    if (
        isinstance(member_count, bool)
        or not isinstance(member_count, int)
        or isinstance(screen_count, bool)
        or not isinstance(screen_count, int)
    ):
        raise InputContractError("universe_contract counts must be JSON integers")
    if member_count != len(member_symbols) or screen_count != len(screen_symbols):
        raise InputContractError("universe_contract counts do not match symbol lists")
    members_sha256 = _require_sha256(
        universe.get("members_sha256"), "universe_contract.members_sha256"
    )
    screen_sha256 = _require_sha256(
        universe.get("screen_sha256"), "universe_contract.screen_sha256"
    )
    if members_sha256 != canonical_sha256(member_symbols):
        raise InputContractError(
            "universe_contract.members_sha256 does not match member_symbols"
        )
    if screen_sha256 != canonical_sha256(screen_symbols):
        raise InputContractError(
            "universe_contract.screen_sha256 does not match screen_symbols"
        )
    _require_sha256(
        universe.get("membership_source_sha256"),
        "universe_contract.membership_source_sha256",
    )
    universe.update(
        {
            "member_symbols_validated": member_symbols,
            "screen_symbols_validated": screen_symbols,
        }
    )
    raw_companies = package.get("companies")
    if not isinstance(raw_companies, list) or not raw_companies:
        raise InputContractError("companies must be a non-empty array")
    companies: list[dict[str, Any]] = []
    symbols: set[str] = set()
    for company_index, raw_company in enumerate(raw_companies):
        label = f"companies[{company_index}]"
        company = _require_mapping(raw_company, label)
        _validate_allowed_keys(company, COMPANY_KEYS, label)
        forbidden = {
            "rank",
            "score",
            "strategy_rank",
            "candidate_order",
            "top_n",
            "portfolio_action",
            "company_type",
            "listing_date",
            "member_at_freeze",
            "name",
            "share_action_lineage_complete",
            "share_action_reconciliation_status",
        }
        contaminated = sorted(forbidden & set(company))
        if contaminated:
            raise InputContractError(f"{label} contains strategy contamination: {contaminated}")
        symbol = str(company.get("symbol") or "")
        if not symbol or symbol in symbols:
            raise InputContractError(f"{label}.symbol is missing or duplicated")
        symbols.add(symbol)
        security = _validate_security_master_record(
            company.get("security_master_record"),
            freeze_at=freeze_at,
            company_index=company_index,
            expected_symbol=symbol,
            universe=universe,
            calendar_sessions=calendar_sessions,
            calendar_sha256=calendar_sha256,
        )
        anchor = _validate_annual_period_anchor(
            company.get("annual_period_anchor"),
            freeze_at=freeze_at,
            company_index=company_index,
            expected_symbol=symbol,
            calendar_sessions=calendar_sessions,
            calendar_sha256=calendar_sha256,
        )
        facts_raw = company.get("facts")
        if not isinstance(facts_raw, list):
            raise InputContractError(f"{label}.facts must be an array")
        facts = [
            _validate_fact(
                item,
                freeze_at=freeze_at,
                company_index=company_index,
                fact_index=fact_index,
                expected_symbol=symbol,
                calendar_sessions=calendar_sessions,
                calendar_sha256=calendar_sha256,
            )
            for fact_index, item in enumerate(facts_raw)
        ]
        indexed_periods = set(anchor["available_annual_periods_validated"])
        if any(str(fact["report_period"]) not in indexed_periods for fact in facts):
            raise InputContractError(
                f"{label} contains annual facts absent from the availability index"
            )
        if anchor["required_annual_year"] is not None and any(
            _year(str(fact["report_period"]))
            > int(anchor["required_annual_year"])
            for fact in facts
        ):
            raise InputContractError(
                f"{label}.annual_period_anchor is stale relative to supplied annual facts"
            )
        _validate_lineage(facts, symbol)
        actions_raw = company.get("corporate_actions") or []
        if not isinstance(actions_raw, list):
            raise InputContractError(f"{label}.corporate_actions must be an array")
        actions = [
            _validate_action(
                item,
                freeze_at=freeze_at,
                company_index=company_index,
                action_index=action_index,
                expected_symbol=symbol,
                calendar_sessions=calendar_sessions,
                calendar_sha256=calendar_sha256,
            )
            for action_index, item in enumerate(actions_raw)
        ]
        if len({str(item["action_id"]) for item in actions}) != len(actions):
            raise InputContractError(f"{label} contains duplicate corporate actions")
        economic_action_keys = [
            (item["effective_date_value"], str(item["action_type"]))
            for item in actions
        ]
        if len(set(economic_action_keys)) != len(economic_action_keys):
            raise InputContractError(
                f"{label} contains duplicate same-day same-type economic actions"
            )
        snapshots_raw = company.get("share_snapshots") or []
        if not isinstance(snapshots_raw, list):
            raise InputContractError(f"{label}.share_snapshots must be an array")
        snapshots = [
            _validate_share_snapshot(
                item,
                freeze_at=freeze_at,
                company_index=company_index,
                snapshot_index=snapshot_index,
                expected_symbol=symbol,
                calendar_sessions=calendar_sessions,
                calendar_sha256=calendar_sha256,
            )
            for snapshot_index, item in enumerate(snapshots_raw)
        ]
        if len({str(item["snapshot_id"]) for item in snapshots}) != len(snapshots):
            raise InputContractError(f"{label} contains duplicate share snapshots")
        snapshot_dates = [item["as_of_date_value"] for item in snapshots]
        if len(set(snapshot_dates)) != len(snapshot_dates):
            raise InputContractError(
                f"{label} contains conflicting or duplicate share snapshots for one date"
            )
        reconciliation = _validate_share_action_reconciliation_record(
            company.get("share_action_reconciliation_record"),
            freeze_at=freeze_at,
            company_index=company_index,
            expected_symbol=symbol,
            actions=actions,
            snapshots=snapshots,
            calendar_sessions=calendar_sessions,
            calendar_sha256=calendar_sha256,
        )
        company.update(
            {
                "symbol": symbol,
                "name": str(security.get("name") or ""),
                "company_type": security["company_type_value"],
                "listing_date_value": security["listing_date_value"],
                "required_annual_year": anchor["required_annual_year"],
                "annual_anchor_complete": anchor["availability_index_complete"],
                "security_master_validated": security,
                "annual_period_anchor_validated": anchor,
                "share_action_reconciliation_validated": reconciliation,
                "facts_validated": facts,
                "actions_validated": actions,
                "share_snapshots_validated": snapshots,
            }
        )
        companies.append(company)
    if sorted(symbols) != screen_symbols:
        raise InputContractError(
            "companies must exactly match universe_contract.screen_symbols"
        )
    package["freeze_at_value"] = freeze_at
    package["calendar_sessions_validated"] = calendar_sessions
    package["companies_validated"] = companies
    return package


def _selected_facts(
    facts: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, dict[int, Decimal]], dict[str, list[str]]]:
    grouped: defaultdict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for fact in facts:
        grouped[(str(fact["metric"]), str(fact["report_period"]))].append(fact)
    values: defaultdict[str, dict[int, Decimal]] = defaultdict(dict)
    blocked: defaultdict[str, list[str]] = defaultdict(list)
    for (metric, period), versions in grouped.items():
        latest = max(versions, key=lambda item: int(item["revision"]))
        year = _year(period)
        if latest["validation_status"] != "passed":
            blocked[metric].append(period)
            continue
        values[metric][year] = latest["value_decimal"]  # type: ignore[assignment]
    return dict(values), {key: sorted(value) for key, value in blocked.items()}


def _latest_consecutive_years(
    values: Mapping[str, Mapping[int, Decimal]],
    required: Iterable[str],
    count: int,
    *,
    end_year: int,
) -> list[int] | None:
    required_names = tuple(required)
    if not required_names:
        return None
    common = set(values.get(required_names[0], {}))
    for name in required_names[1:]:
        common &= set(values.get(name, {}))
    years = list(range(end_year - count + 1, end_year + 1))
    return years if all(year in common for year in years) else None


def _latest_consecutive_available_years(
    values: Mapping[str, Mapping[int, Decimal]],
    required: Iterable[str],
    *,
    minimum: int,
    maximum: int,
    end_year: int,
) -> list[int] | None:
    required_names = tuple(required)
    common = set(values.get(required_names[0], {}))
    for name in required_names[1:]:
        common &= set(values.get(name, {}))
    if end_year not in common:
        return None
    start = end_year
    while start - 1 in common and end_year - start + 1 < maximum:
        start -= 1
    years = list(range(start, end_year + 1))
    return years if len(years) >= minimum else None


def _check(
    index: int,
    metric: str,
    *,
    status: str,
    value: Decimal | None,
    unit: str,
    threshold: str,
    periods: Sequence[int | str] = (),
    reason: str,
) -> dict[str, Any]:
    return {
        "index": index,
        "metric": metric,
        "status": status,
        "value": _display(value),
        "unit": unit,
        "threshold": threshold,
        "periods": [str(year) for year in periods],
        "reason": reason,
    }


def _average(items: Sequence[Decimal]) -> Decimal:
    return sum(items, _ZERO) / Decimal(len(items))


def _roe_check(
    values: Mapping[str, Mapping[int, Decimal]],
    *,
    listed_under_ten_years: bool,
    required_annual_year: int,
    annual_count: int | None = None,
) -> tuple[dict[str, Any], list[Decimal]]:
    direct_years = (
        _latest_consecutive_available_years(
            values,
            ("roe_pct",),
            minimum=5,
            maximum=9,
            end_year=required_annual_year,
        )
        if listed_under_ten_years
        else _latest_consecutive_years(
            values, ("roe_pct",), 10, end_year=required_annual_year
        )
    )
    if annual_count is not None:
        direct_years = _latest_consecutive_years(
            values, ("roe_pct",), annual_count, end_year=required_annual_year
        )
    if not direct_years:
        return (
            _check(
                1,
                "ten_year_average_roe",
                status="UNKNOWN",
                value=None,
                unit="percent",
                threshold=">=8",
                reason="direct disclosed annual ROE is unavailable for the anchored window; formula fallback is forbidden",
            ),
            [],
        )
    observations = [values["roe_pct"][year] for year in direct_years]
    result = _average(observations)
    return (
        _check(
            1,
            "ten_year_average_roe",
            status="PASS" if result >= Decimal("8") else "FAIL",
            value=result,
            unit="percent",
            threshold=">=8",
            periods=direct_years or (),
            reason="arithmetic mean of annual ROE observations in the upstream-required window",
        ),
        observations,
    )


def _five_year_fcf_check(
    values: Mapping[str, Mapping[int, Decimal]], *, required_annual_year: int,
    annual_count: int = 5,
) -> dict[str, Any]:
    years = _latest_consecutive_years(
        values,
        ("operating_cash_flow_cny", "capital_expenditure_cash_paid_cny"),
        annual_count,
        end_year=required_annual_year,
    )
    if not years:
        return _check(
            2,
            "five_year_cumulative_free_cash_flow",
            status="UNKNOWN",
            value=None,
            unit="CNY",
            threshold=">=0",
            reason=f"{annual_count} required consecutive annual CFO and capex observations are unavailable",
        )
    capex = [values["capital_expenditure_cash_paid_cny"][year] for year in years]
    if any(item < 0 for item in capex):
        return _check(
            2,
            "five_year_cumulative_free_cash_flow",
            status="UNKNOWN",
            value=None,
            unit="CNY",
            threshold=">=0",
            periods=years,
            reason="capital expenditure cash paid must use a non-negative outflow convention",
        )
    result = sum(
        (
            values["operating_cash_flow_cny"][year]
            - values["capital_expenditure_cash_paid_cny"][year]
            for year in years
        ),
        _ZERO,
    )
    return _check(
        2,
        "five_year_cumulative_free_cash_flow",
        status="PASS" if result >= 0 else "FAIL",
        value=result,
        unit="CNY",
        threshold=">=0",
        periods=years,
        reason="sum of annual operating cash flow minus cash paid for long-lived assets",
    )


def _interest_check(
    values: Mapping[str, Mapping[int, Decimal]],
    blocked: Mapping[str, Sequence[str]],
    company_type: str,
    *,
    required_annual_year: int,
    ebit_basis: str = "provided_or_profit_plus_interest",
) -> dict[str, Any]:
    if ebit_basis not in {"provided_or_profit_plus_interest", "profit_plus_disclosed_interest"}:
        raise InputContractError("unknown EBIT input basis")
    if company_type == "unknown":
        return _check(
            3,
            "interest_coverage",
            status="UNKNOWN",
            value=None,
            unit="times",
            threshold=">=2",
            reason="company statement type is unavailable at the freeze time",
        )
    if company_type in FINANCIAL_INTEREST_NA:
        return _check(
            3,
            "interest_coverage",
            status="N/A",
            value=None,
            unit="times",
            threshold=">=2",
            reason="upstream quality-screen excludes banks and insurers from this metric",
        )
    required_period = f"{required_annual_year}-12-31"
    blocked_required = {
        metric
        for metric in (
            "ebit_cny",
            "interest_expense_cny",
            "total_profit_cny",
        )
        if required_period in blocked.get(metric, ())
    }
    if ("ebit_cny" in blocked_required and ebit_basis == "provided_or_profit_plus_interest") or "interest_expense_cny" in blocked_required:
        return _check(
            3,
            "interest_coverage",
            status="UNKNOWN",
            value=None,
            unit="times",
            threshold=">=2",
            periods=(required_annual_year,),
            reason="the anchored annual direct EBIT or interest record is blocked",
        )
    if ebit_basis == "provided_or_profit_plus_interest" and required_annual_year in values.get("ebit_cny", {}):
        years = _latest_consecutive_years(
            values,
            ("ebit_cny", "interest_expense_cny"),
            1,
            end_year=required_annual_year,
        )
        ebit_metric = "ebit_cny"
    else:
        if "total_profit_cny" in blocked_required:
            return _check(
                3,
                "interest_coverage",
                status="UNKNOWN",
                value=None,
                unit="times",
                threshold=">=2",
                periods=(required_annual_year,),
                reason="the anchored annual total-profit record for the declared EBIT basis is blocked",
            )
        years = _latest_consecutive_years(
            values,
            ("total_profit_cny", "interest_expense_cny"),
            1,
            end_year=required_annual_year,
        )
        ebit_metric = ""
    if not years:
        return _check(
            3,
            "interest_coverage",
            status="UNKNOWN",
            value=None,
            unit="times",
            threshold=">=2",
            reason="latest annual total profit and interest expense are unavailable",
        )
    year = years[-1]
    interest = values["interest_expense_cny"][year]
    if interest < 0:
        return _check(
            3,
            "interest_coverage",
            status="UNKNOWN",
            value=None,
            unit="times",
            threshold=">=2",
            periods=years,
            reason="negative interest expense has ambiguous net-interest semantics",
        )
    ebit = (
        values[ebit_metric][year]
        if ebit_metric
        else values["total_profit_cny"][year] + interest
    )
    if interest == 0:
        return _check(
            3,
            "interest_coverage",
            status="PASS" if ebit > 0 else "FAIL",
            value=None,
            unit="times",
            threshold=">=2",
            periods=years,
            reason=(
                "validated interest expense is zero and annual EBIT is positive"
                if ebit > 0
                else "zero interest expense cannot rescue non-positive annual EBIT"
            ),
        )
    result = ebit / interest
    return _check(
        3,
        "interest_coverage",
        status="PASS" if result >= Decimal("2") else "FAIL",
        value=result,
        unit="times",
        threshold=">=2",
        periods=years,
        reason="latest annual EBIT divided by positive gross interest expense",
    )


def _margin_series(
    values: Mapping[str, Mapping[int, Decimal]],
    *,
    count: int,
    gross: bool,
    required_annual_year: int,
) -> tuple[list[int] | None, list[Decimal]]:
    required = (
        ("revenue_cny", "operating_cost_cny")
        if gross
        else ("revenue_cny", "net_profit_total_cny")
    )
    years = _latest_consecutive_years(
        values, required, count, end_year=required_annual_year
    )
    if not years:
        return None, []
    output: list[Decimal] = []
    for year in years:
        revenue = values["revenue_cny"][year]
        if revenue <= 0:
            return years, []
        numerator = (
            revenue - values["operating_cost_cny"][year]
            if gross
            else values["net_profit_total_cny"][year]
        )
        output.append(numerator / revenue * _HUNDRED)
    return years, output


def _gross_margin_check(
    values: Mapping[str, Mapping[int, Decimal]], *, required_annual_year: int,
    annual_count: int = 5,
) -> tuple[dict[str, Any], list[Decimal]]:
    years, observations = _margin_series(
        values,
        count=annual_count,
        gross=True,
        required_annual_year=required_annual_year,
    )
    if not years or not observations:
        return (
            _check(
                4,
                "five_year_average_gross_margin",
                status="UNKNOWN",
                value=None,
                unit="percent",
                threshold=">=15",
                periods=years or (),
                reason=f"{annual_count} required consecutive annual positive-revenue gross margins are unavailable",
            ),
            [],
        )
    result = _average(observations)
    return (
        _check(
            4,
            "five_year_average_gross_margin",
            status="PASS" if result >= Decimal("15") else "FAIL",
            value=result,
            unit="percent",
            threshold=">=15",
            periods=years,
            reason=f"arithmetic mean of {annual_count} annual gross margins",
        ),
        observations,
    )


def _cash_conversion_check(
    values: Mapping[str, Mapping[int, Decimal]], *, required_annual_year: int,
    annual_count: int = 5,
) -> tuple[dict[str, Any], list[Decimal]]:
    years = _latest_consecutive_years(
        values,
        ("operating_cash_flow_cny", "net_profit_total_cny"),
        annual_count,
        end_year=required_annual_year,
    )
    if not years:
        return (
            _check(
                5,
                "five_year_average_ocf_to_net_profit",
                status="UNKNOWN",
                value=None,
                unit="times",
                threshold=">=0.7",
                reason=f"{annual_count} required consecutive annual CFO and net-profit observations are unavailable",
            ),
            [],
        )
    if any(values["net_profit_total_cny"][year] == 0 for year in years):
        return (
            _check(
                5,
                "five_year_average_ocf_to_net_profit",
                status="UNKNOWN",
                value=None,
                unit="times",
                threshold=">=0.7",
                periods=years,
                reason="an annual net-profit denominator is zero",
            ),
            [],
        )
    observations = [
        values["operating_cash_flow_cny"][year]
        / values["net_profit_total_cny"][year]
        for year in years
    ]
    result = _average(observations)
    return (
        _check(
            5,
            "five_year_average_ocf_to_net_profit",
            status="PASS" if result >= Decimal("0.7") else "FAIL",
            value=result,
            unit="times",
            threshold=">=0.7",
            periods=years,
            reason=f"arithmetic mean of {annual_count} annual CFO/net-profit ratios",
        ),
        observations,
    )


def _net_margin_check(
    values: Mapping[str, Mapping[int, Decimal]],
    *,
    listed_under_ten_years: bool,
    required_annual_year: int,
    annual_count: int | None = None,
) -> tuple[dict[str, Any], list[Decimal]]:
    if annual_count is not None:
        years, observations = _margin_series(
            values, count=annual_count, gross=False,
            required_annual_year=required_annual_year,
        )
    elif listed_under_ten_years:
        years = _latest_consecutive_available_years(
            values,
            ("revenue_cny", "net_profit_total_cny"),
            minimum=5,
            maximum=9,
            end_year=required_annual_year,
        )
        observations = []
        if years:
            for year in years:
                revenue = values["revenue_cny"][year]
                if revenue <= 0:
                    observations = []
                    break
                observations.append(values["net_profit_total_cny"][year] / revenue * _HUNDRED)
    else:
        years, observations = _margin_series(
            values,
            count=10,
            gross=False,
            required_annual_year=required_annual_year,
        )
    if not years or not observations:
        return (
            _check(
                6,
                "ten_year_average_net_margin",
                status="UNKNOWN",
                value=None,
                unit="percent",
                threshold=">=5",
                periods=years or (),
                reason="the required consecutive annual net-margin window is unavailable; missing old-company history is not a short-listing exemption",
            ),
            [],
        )
    result = _average(observations)
    return (
        _check(
            6,
            "ten_year_average_net_margin",
            status="PASS" if result >= Decimal("5") else "FAIL",
            value=result,
            unit="percent",
            threshold=">=5",
            periods=years,
            reason="arithmetic mean of annual consolidated-net-profit margins in the upstream-required window",
        ),
        observations,
    )


def _dilution_check(
    snapshots: Sequence[Mapping[str, Any]],
    actions: Sequence[Mapping[str, Any]],
    *,
    lineage_complete: bool,
    freeze_at: datetime,
    listing_date: date | None = None,
) -> dict[str, Any]:
    if not snapshots:
        return _check(
            7,
            "five_year_adjusted_share_dilution",
            status="UNKNOWN",
            value=None,
            unit="percent",
            threshold="<=20",
            reason="point-in-time total-share snapshots are unavailable",
        )
    end_snapshot = max(snapshots, key=lambda item: item["as_of_date_value"])
    end_date = end_snapshot["as_of_date_value"]
    if (freeze_at.date() - end_date).days > MAX_SHARE_SNAPSHOT_STALENESS_DAYS:
        return _check(
            7,
            "five_year_adjusted_share_dilution",
            status="UNKNOWN",
            value=None,
            unit="percent",
            threshold="<=20",
            periods=(end_date.isoformat(), freeze_at.date().isoformat()),
            reason=f"latest share snapshot is more than {MAX_SHARE_SNAPSHOT_STALENESS_DAYS} days before freeze_at",
        )
    try:
        target_start = end_date.replace(year=end_date.year - 5)
    except ValueError:
        target_start = end_date.replace(year=end_date.year - 5, day=28)
    short_listing = listing_date is not None and listing_date > target_start
    if short_listing and listing_date is not None:
        target_start = listing_date
    eligible_starts = [
        item for item in snapshots
        if (target_start <= item["as_of_date_value"] <= end_date
            if short_listing else item["as_of_date_value"] <= target_start)
    ]
    if not eligible_starts:
        return _check(
            7,
            "five_year_adjusted_share_dilution",
            status="UNKNOWN",
            value=None,
            unit="percent",
            threshold="<=20",
            periods=(target_start.isoformat(), end_date.isoformat()),
            reason="the five-year starting share snapshot is unavailable",
        )
    # IPO window starts with the first post-listing snapshot, not pre-IPO
    # private shares and not an arbitrary recent snapshot hiding dilution.
    start_snapshot = (min if short_listing else max)(
        eligible_starts, key=lambda item: item["as_of_date_value"]
    )
    start_date = start_snapshot["as_of_date_value"]
    if abs((target_start - start_date).days) > 31:
        return _check(
            7,
            "five_year_adjusted_share_dilution",
            status="UNKNOWN",
            value=None,
            unit="percent",
            threshold="<=20",
            periods=(start_date.isoformat(), end_date.isoformat()),
            reason="the starting share snapshot is more than 31 days from the five-year anchor",
        )
    raw_change = (
        end_snapshot["total_shares_decimal"]
        / start_snapshot["total_shares_decimal"]
        - _ONE
    ) * _HUNDRED
    if raw_change <= Decimal("20"):
        return _check(
            7,
            "five_year_adjusted_share_dilution",
            status="PASS",
            value=raw_change,
            unit="percent",
            threshold="<=20",
            periods=(start_date.isoformat(), end_date.isoformat()),
            reason="raw five-year share expansion is already at or below the exclusion threshold",
        )
    if not lineage_complete:
        return _check(
            7,
            "five_year_adjusted_share_dilution",
            status="UNKNOWN",
            value=None,
            unit="percent",
            threshold="<=20",
            periods=(start_date.isoformat(), end_date.isoformat()),
            reason="raw dilution exceeds 20% and corporate-action reconciliation is incomplete",
        )
    neutral_multiplier = _ONE
    merger_present = False
    for action in actions:
        effective = action["effective_date_value"]
        if not start_date < effective <= end_date:
            continue
        action_type = str(action["action_type"])
        if action_type in NEUTRAL_SHARE_ACTIONS:
            neutral_multiplier *= action["share_multiplier_decimal"]
        elif action_type in MERGER_SHARE_ACTIONS:
            merger_present = True
    adjusted_base = start_snapshot["total_shares_decimal"] * neutral_multiplier
    if adjusted_base <= 0:
        return _check(
            7,
            "five_year_adjusted_share_dilution",
            status="UNKNOWN",
            value=None,
            unit="percent",
            threshold="<=20",
            periods=(start_date.isoformat(), end_date.isoformat()),
            reason="corporate-action-adjusted base shares are non-positive",
        )
    result = (end_snapshot["total_shares_decimal"] / adjusted_base - _ONE) * _HUNDRED
    status = (
        "PASS"
        if result <= Decimal("20")
        else "UNKNOWN"
        if merger_present
        else "FAIL"
    )
    reason = (
        "dilution exceeds 20% and merger-attributable shares are not quantitatively reconciled"
        if status == "UNKNOWN"
        else "five-year share change after neutral split/bonus adjustment"
    )
    return _check(
        7,
        "five_year_adjusted_share_dilution",
        status=status,
        value=result,
        unit="percent",
        threshold="<=20",
        periods=(start_date.isoformat(), end_date.isoformat()),
        reason=reason,
    )


def _apply_exemptions(
    company: Mapping[str, Any],
    checks: list[dict[str, Any]],
    *,
    freeze_at: datetime,
    values: Mapping[str, Mapping[int, Decimal]],
    roe_observations: Sequence[Decimal],
    gross_observations: Sequence[Decimal],
    cash_conversion_observations: Sequence[Decimal],
    net_margin_observations: Sequence[Decimal],
) -> list[dict[str, Any]]:
    by_index = {int(item["index"]): item for item in checks}
    exemptions: list[dict[str, Any]] = []
    gross_average = _average(list(gross_observations)) if gross_observations else None

    # A: listed <10 years, five-year gross margin >30%, latest two annual CFO >0.
    if by_index[1]["status"] == "FAIL" and gross_average is not None:
        listed_days = (freeze_at.date() - company["listing_date_value"]).days
        required_year = int(company["required_annual_year"])
        cfo_years = [required_year - 1, required_year]
        if (
            listed_days < 3652
            and gross_average > Decimal("30")
            and all(
                year in values.get("operating_cash_flow_cny", {})
                and values["operating_cash_flow_cny"][year] > 0
                for year in cfo_years
            )
        ):
            by_index[1]["status"] = "EXEMPT_REVIEW"
            exemptions.append(
                {
                    "id": "A",
                    "applies_to": [1],
                    "status": "REVIEW_REQUIRED",
                    "reason": "listed under ten years, gross margin above 30%, and latest two annual CFO values are positive",
                }
            )

    # B is review-only, but still requires objective quantitative evidence:
    # latest two margins >=5%, or a strict three-year rise.
    if by_index[6]["status"] == "FAIL" and gross_average is not None and gross_average > Decimal("30"):
        latest = list(net_margin_observations[-3:])
        two_above = len(latest) >= 2 and all(item >= Decimal("5") for item in latest[-2:])
        strict_uptrend = (
            len(latest) == 3 and latest[0] < latest[1] < latest[2]
        )
        if two_above or strict_uptrend:
            by_index[6]["status"] = "EXEMPT_REVIEW"
            exemptions.append(
                {
                    "id": "B",
                    "applies_to": [6],
                    "status": "REVIEW_REQUIRED",
                    "reason": (
                        "gross margin is above 30% and the latest two net margins are at least 5%"
                        if two_above
                        else "gross margin is above 30% and the latest three net margins form a strict uptrend; qualitative review remains required"
                    ),
                }
            )

    # C contains a qualitative business-model condition.  The tool identifies
    # only the quantitative preconditions and leaves classification to review.
    if (
        (by_index[4]["status"] == "FAIL" or by_index[6]["status"] == "FAIL")
        and roe_observations
        and _average(list(roe_observations)) > Decimal("20")
        and cash_conversion_observations
        and _average(list(cash_conversion_observations)) > Decimal("1")
    ):
        applied = []
        for index in (4, 6):
            if by_index[index]["status"] == "FAIL":
                by_index[index]["status"] = "EXEMPT_REVIEW"
                applied.append(index)
        exemptions.append(
            {
                "id": "C",
                "applies_to": applied,
                "status": "REVIEW_REQUIRED",
                "reason": "quantitative preconditions hold; a reviewer must still confirm membership/platform/high-turnover business-model semantics",
            }
        )
    return exemptions


def evaluate_company(
    company: Mapping[str, Any], *, freeze_at: datetime,
    history_policy: str = "frozen_legacy_minimum_five",
    ebit_basis: str = "provided_or_profit_plus_interest",
) -> dict[str, Any]:
    if history_policy not in {"frozen_legacy_minimum_five", "native_available_listing_history"}:
        raise InputContractError("unknown history policy")
    native_history = history_policy == "native_available_listing_history"
    facts = company["facts_validated"]
    values, blocked = _selected_facts(facts)
    listing_year = company["listing_date_value"].year
    values = {
        metric: {year: value for year, value in annual.items() if year >= listing_year}
        for metric, annual in values.items()
    }
    if not company["annual_anchor_complete"]:
        values = {}
    listed_under_ten_years = (
        freeze_at.date() - company["listing_date_value"]
    ).days < 3652
    required_annual_year = (
        int(company["required_annual_year"])
        if company["required_annual_year"] is not None
        else freeze_at.year - 1
    )
    listing_periods = max(0, required_annual_year - listing_year + 1)
    long_count = min(10, listing_periods) if native_history else None
    short_count = min(5, listing_periods) if native_history else 5
    roe, roe_observations = _roe_check(
        values,
        listed_under_ten_years=listed_under_ten_years,
        required_annual_year=required_annual_year,
        annual_count=long_count,
    )
    fcf = _five_year_fcf_check(
        values, required_annual_year=required_annual_year, annual_count=short_count
    )
    interest = _interest_check(
        values,
        blocked,
        str(company["company_type"]),
        required_annual_year=required_annual_year,
        ebit_basis=ebit_basis,
    )
    interest["ebit_input_basis"] = ebit_basis
    gross, gross_observations = _gross_margin_check(
        values, required_annual_year=required_annual_year, annual_count=short_count
    )
    cash_conversion, cash_conversion_observations = _cash_conversion_check(
        values, required_annual_year=required_annual_year, annual_count=short_count
    )
    net_margin, net_margin_observations = _net_margin_check(
        values,
        listed_under_ten_years=listed_under_ten_years,
        required_annual_year=required_annual_year,
        annual_count=long_count,
    )
    dilution = _dilution_check(
        company["share_snapshots_validated"],
        company["actions_validated"],
        lineage_complete=company["share_action_reconciliation_validated"] is not None,
        freeze_at=freeze_at,
        listing_date=company["listing_date_value"] if native_history else None,
    )
    checks = [roe, fcf, interest, gross, cash_conversion, net_margin, dilution]
    if native_history:
        for check in checks:
            target_years = 10 if check["index"] in (1, 6) else 5
            check["window_limited"] = (
                listing_periods < target_years if check["index"] in (1, 2, 4, 5, 6)
                else (freeze_at.date() - company["listing_date_value"]).days < 1826
                if check["index"] == 7 else False
            )
    exemptions = _apply_exemptions(
        company,
        checks,
        freeze_at=freeze_at,
        values=values,
        roe_observations=roe_observations,
        gross_observations=gross_observations,
        cash_conversion_observations=cash_conversion_observations,
        net_margin_observations=net_margin_observations,
    )
    statuses = {str(item["status"]) for item in checks}
    if "FAIL" in statuses:
        status = "REJECT"
    elif "UNKNOWN" in statuses:
        status = "UNKNOWN"
    elif "EXEMPT_REVIEW" in statuses:
        status = "REVIEW_EXEMPT"
    else:
        status = "PASS_STRICT"
    return {
        "symbol": company["symbol"],
        "name": str(company.get("name") or ""),
        "company_type": company["company_type"],
        "required_annual_period_at_freeze": company[
            "annual_period_anchor_validated"
        ]["required_annual_period_at_freeze"],
        "status": status,
        "strategy_rank": None,
        "history_policy": history_policy,
        "checks": checks,
        "exemptions": exemptions,
        "blocked_fact_periods": blocked,
        "fact_count": len(facts),
        "corporate_action_count": len(company["actions_validated"]),
        "share_snapshot_count": len(company["share_snapshots_validated"]),
        "source_ids": sorted(
            {
                str(item["source_ref_id"])
                for item in (
                    [
                        company["security_master_validated"],
                        company["annual_period_anchor_validated"],
                    ]
                    + (
                        [company["share_action_reconciliation_validated"]]
                        if company["share_action_reconciliation_validated"]
                        is not None
                        else []
                    )
                    + list(facts)
                    + list(company["actions_validated"])
                    + list(company["share_snapshots_validated"])
                )
            }
        ),
    }


def _load_phase3_release(
    repository_root: Path, release_path: str = PHASE3_RELEASE_PATH
) -> dict[str, Any]:
    allowed_releases = {
        PHASE3_RELEASE_PATH: "APPROVED_FOR_PHASE4_SMOKE_ONLY",
        PHASE5_RELEASE_PATH: "APPROVED_FOR_PHASE5_CANDIDATE_STUDY",
    }
    if release_path not in allowed_releases:
        raise InputContractError("unapproved data release path")
    _verify_committed_path(repository_root, release_path)
    try:
        with (repository_root / release_path).open(
            "r", encoding="utf-8"
        ) as handle:
            release = _require_mapping(json.load(handle), "phase3_release")
    except (OSError, json.JSONDecodeError) as exc:
        raise InputContractError("cannot read committed Phase 3 release") from exc
    _validate_allowed_keys(release, PHASE3_RELEASE_KEYS, "phase3_release")
    if release.get("schema_version") != PHASE3_RELEASE_SCHEMA:
        raise InputContractError(
            f"phase3_release.schema_version must be {PHASE3_RELEASE_SCHEMA}"
        )
    if release.get("status") != allowed_releases[release_path]:
        raise InputContractError(
            "data release status does not authorize this experiment purpose"
        )
    if (
        _require_sha256(
            release.get("strategy_adapter_sha256"),
            "phase3_release.strategy_adapter_sha256",
        )
        != _file_sha256(repository_root / ADAPTER_PATH)
    ):
        raise InputContractError("phase3_release does not bind the active adapter")
    entries_value = release.get("entries")
    if not isinstance(entries_value, list) or not entries_value:
        raise InputContractError("phase3_release.entries must be a non-empty array")
    entries: list[dict[str, Any]] = []
    for index, value in enumerate(entries_value):
        entry = _require_mapping(value, f"phase3_release.entries[{index}]")
        _validate_allowed_keys(
            entry,
            PHASE3_RELEASE_ENTRY_KEYS,
            f"phase3_release.entries[{index}]",
        )
        _aware_datetime(entry.get("freeze_at"), f"phase3_release.entries[{index}].freeze_at")
        for key in PHASE3_RELEASE_ENTRY_KEYS - {"freeze_at"}:
            _require_sha256(
                entry.get(key), f"phase3_release.entries[{index}].{key}"
            )
        entries.append(entry)
    freeze_times = [str(entry["freeze_at"]) for entry in entries]
    if freeze_times != sorted(set(freeze_times)):
        raise InputContractError(
            "phase3_release.entries must be sorted by unique freeze_at"
        )
    supplied_hash = _require_sha256(
        release.get("release_sha256"), "phase3_release.release_sha256"
    )
    if supplied_hash != canonical_sha256(
        {key: value for key, value in release.items() if key != "release_sha256"}
    ):
        raise InputContractError(
            "phase3_release.release_sha256 does not match canonical content"
        )
    return {**release, "entries": entries}


def _validate_phase3_attestation(
    value: Any,
    *,
    input_sha256: str,
    source_ledger_sha256: str,
    selected_source_slice_row_set_receipt_sha256: str,
    freeze_at: str,
    approved_release: Mapping[str, Any] | None,
) -> dict[str, Any]:
    attestation = _require_mapping(value, "phase3_attestation")
    _validate_allowed_keys(
        attestation, PHASE3_ATTESTATION_KEYS, "phase3_attestation"
    )
    if attestation.get("schema_version") != PHASE3_ATTESTATION_SCHEMA:
        raise InputContractError(
            f"phase3_attestation.schema_version must be {PHASE3_ATTESTATION_SCHEMA}"
        )
    if attestation.get("status") != "PASSED":
        raise InputContractError("phase3_attestation.status must be PASSED")
    if str(attestation.get("freeze_at") or "") != freeze_at:
        raise InputContractError("phase3_attestation.freeze_at does not match input")
    if (
        _require_sha256(
            attestation.get("input_sha256"), "phase3_attestation.input_sha256"
        )
        != input_sha256
    ):
        raise InputContractError("phase3_attestation.input_sha256 does not match input")
    if (
        _require_sha256(
            attestation.get("source_slice_sha256"),
            "phase3_attestation.source_slice_sha256",
        )
        != _require_sha256(source_ledger_sha256, "source_contract.ledger_sha256")
    ):
        raise InputContractError(
            "phase3_attestation.source_slice_sha256 does not match input ledger"
        )
    for key in (
        "manifest_sha256",
        "acceptance_sha256",
    ):
        _require_sha256(attestation.get(key), f"phase3_attestation.{key}")
    if (
        _require_sha256(
            attestation.get("selected_source_slice_row_set_receipt_sha256"),
            "phase3_attestation.selected_source_slice_row_set_receipt_sha256",
        )
        != _require_sha256(
            selected_source_slice_row_set_receipt_sha256,
            "source_contract.selected_source_slice_row_set_receipt_sha256",
        )
    ):
        raise InputContractError(
            "phase3_attestation selected source-slice row-set receipt does not match input"
        )
    for key in PHASE3_ZERO_COUNT_KEYS:
        count = attestation.get(key)
        if isinstance(count, bool) or not isinstance(count, int) or count != 0:
            raise InputContractError(f"phase3_attestation.{key} must be integer zero")
    supplied_hash = _require_sha256(
        attestation.get("attestation_sha256"),
        "phase3_attestation.attestation_sha256",
    )
    canonical = canonical_sha256(
        {key: item for key, item in attestation.items() if key != "attestation_sha256"}
    )
    if supplied_hash != canonical:
        raise InputContractError(
            "phase3_attestation.attestation_sha256 does not match canonical content"
        )
    if approved_release is not None:
        approved_entry = {
            key: attestation[key] for key in PHASE3_RELEASE_ENTRY_KEYS
        }
        if approved_entry not in approved_release["entries"]:
            raise InputContractError(
                "phase3_attestation is not in the committed Phase 3 release"
            )
    return dict(attestation)


def run_screen(
    payload: Any,
    *,
    repository_root: Path | None = None,
    require_committed_identity: bool = True,
    phase3_attestation: Any | None = None,
    release_path: str = PHASE3_RELEASE_PATH,
) -> dict[str, Any]:
    root = repository_root or Path(__file__).resolve().parents[1]
    if require_committed_identity:
        _verify_identity_paths_committed(root)
        _verify_repository_lineage(root)
    workflow_path = root / CANONICAL_WORKFLOW
    if not workflow_path.is_file():
        raise InputContractError(f"canonical workflow missing: {workflow_path}")
    workflow_sha256 = _file_sha256(workflow_path)
    if workflow_sha256 != CANONICAL_WORKFLOW_SHA256:
        raise InputContractError("canonical quality-screen workflow drifted from the locked identity")
    package = validate_input(
        payload,
        repository_root=root,
        allow_uncommitted_adapter=not require_committed_identity,
    )
    approved_release = (
        _load_phase3_release(root, release_path)
        if require_committed_identity and phase3_attestation is not None
        else None
    )
    validated_attestation = (
        _validate_phase3_attestation(
            phase3_attestation,
            input_sha256=str(package["payload_sha256"]),
            source_ledger_sha256=str(package["source_contract"]["ledger_sha256"]),
            selected_source_slice_row_set_receipt_sha256=str(
                package["source_contract"][
                    "selected_source_slice_row_set_receipt_sha256"
                ]
            ),
            freeze_at=str(package["freeze_at"]),
            approved_release=approved_release,
        )
        if phase3_attestation is not None
        else None
    )
    results = sorted(
        (
            evaluate_company(company, freeze_at=package["freeze_at_value"])
            for company in package["companies_validated"]
        ),
        key=lambda item: str(item["symbol"]),
    )
    counts = {status: 0 for status in ALLOWED_STATUSES}
    for item in results:
        counts[str(item["status"])] += 1
    clean_input = {
        key: value
        for key, value in package.items()
        if key
        not in {
            "freeze_at_value",
            "calendar_sessions_validated",
            "companies_validated",
        }
    }
    formally_released = bool(require_committed_identity and validated_attestation)
    output: dict[str, Any] = {
        "schema_version": (
            OUTPUT_SCHEMA if require_committed_identity else TEST_OUTPUT_SCHEMA
        ),
        "artifact_class": (
            "FORMAL" if require_committed_identity else "TEST_ONLY"
        ),
        "data_attestation_status": (
            "PASSED"
            if formally_released
            else "VALID_TEST_ONLY"
            if validated_attestation
            else "EXTERNAL_PHASE3_REQUIRED"
        ),
        "release_status": (
            "RELEASED_FOR_PHASE5_CANDIDATE_STUDY"
            if formally_released and release_path == PHASE5_RELEASE_PATH
            else
            "RELEASED_FOR_PHASE4_SMOKE_ONLY"
            if formally_released
            else "BLOCKED_TEST_ONLY_IDENTITY"
            if validated_attestation
            else "BLOCKED_PENDING_PHASE3_ATTESTATION"
        ),
        "eligible_for_phase4": formally_released,
        "tool_version": TOOL_VERSION,
        "freeze_at": str(package["freeze_at"]),
        "market": package["market"],
        "posture": "RESEARCH_TRIAGE_NOT_INVESTMENT_RECOMMENDATION",
        "candidate_owner": "xbtlin/ai-berkshire quality-screen plus A-share PIT adapter",
        "ranking_policy": "none",
        "strategy_rank": None,
        "workflow": {
            "path": CANONICAL_WORKFLOW,
            "sha256": workflow_sha256,
        },
        "adapter_sha256": _file_sha256(Path(__file__).resolve()),
        "input_sha256": clean_input["payload_sha256"],
        "strategy_identity": clean_input["strategy_identity"],
        "calendar_contract": clean_input["calendar_contract"],
        "universe_contract": clean_input["universe_contract"],
        "source_contract": clean_input["source_contract"],
        "phase3_attestation": validated_attestation,
        "phase3_release": (
            {
                "path": release_path,
                "release_sha256": approved_release["release_sha256"],
            }
            if formally_released and approved_release
            else None
        ),
        "summary": {"company_count": len(results), "status_counts": counts},
        "results": results,
    }
    if release_path == PHASE5_RELEASE_PATH:
        output["eligible_for_phase5"] = formally_released
    output["output_sha256"] = canonical_sha256(output)
    return output


def _load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path: Path, payload: Any) -> None:
    if path.exists():
        raise InputContractError(f"output already exists; refusing overwrite: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        handle = temporary.open("x", encoding="utf-8")
    except FileExistsError as exc:
        raise InputContractError(
            f"temporary output already exists; refusing overwrite: {temporary}"
        ) from exc
    try:
        with handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError as exc:
            raise InputContractError(
                f"output already exists; refusing overwrite: {path}"
            ) from exc
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--phase3-attestation", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.output.exists():
            raise InputContractError(
                f"output already exists; refusing evaluation: {args.output}"
            )
        result = run_screen(
            _load_json(args.input),
            require_committed_identity=True,
            phase3_attestation=(
                _load_json(args.phase3_attestation)
                if args.phase3_attestation is not None
                else None
            ),
        )
        _write_json(args.output, result)
    except (OSError, json.JSONDecodeError, InputContractError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "status": "completed",
                "output": str(args.output),
                "summary": result["summary"],
                "output_sha256": result["output_sha256"],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
