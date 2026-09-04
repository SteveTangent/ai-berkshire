#!/usr/bin/env python3
"""Audit a frozen Berkshire Agent date set without outcomes, models or network."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, cast

import a_share_batched_team as B
import a_share_batched_team_return as Returns
import a_share_top10_research as R


PROJECT = R.ROOT.parent.parent
SCHEMA = "BerkshireTop10HistoryCoverageConfig.v1"
RESULT_SCHEMA = "BerkshireTop10HistoryCoverageAudit.v1"
ACTIVE_SCOPE_ARMS = frozenset((
    "L0_ALL_CURRENT_SMD",
    "P3_PIT_DEFENSIVE_ONLY",
    "K3_COMMON5_SEQUENTIAL_FUNNEL",
))
FINANCIAL_SLICE_SCHEMAS = frozenset((
    "BerkshireP3AgentFinancialSlice.v1",
    "BerkshireK3AgentFinancialSlice.v1",
))


def _compact_sha256(value: Any) -> str:
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _audit_digest(value: Mapping[str, Any]) -> str:
    """Hash reproducible audit content, not run-local creation metadata."""
    return R.digest({
        key: item for key, item in value.items()
        if key not in {"created_at", "audit_sha256"}
    })


def _project_path(relative: str, *, kind: str) -> Path:
    path = (PROJECT / relative).resolve()
    R.require(path.is_relative_to(PROJECT), kind + "_OUTSIDE_PROJECT")
    return path


def _load_config(path: Path) -> dict[str, Any]:
    path = path.resolve()
    R.require(path.is_file() and path.is_relative_to(R.ROOT / "config"),
              "HISTORY_COVERAGE_CONFIG_PATH")
    value = R.parse_response(path.read_bytes())
    R.require(value.get("schema") == SCHEMA and value.get("approved_by") == "user",
              "HISTORY_COVERAGE_CONFIG_NOT_APPROVED")
    expected = value.get("expected_date_count")
    R.require(type(expected) is int and 1 <= expected <= 252
              and value.get("active_scope_arm") in ACTIVE_SCOPE_ARMS
              and value.get("operational_scope_minimum") == 11
              and value.get("operational_scope_maximum") == 64
              and value.get("specialist_batch_maximum") in (12, 20, 32)
              and value.get("specialist_role_count") == 5
              and value.get("financial_calls_per_batch", 1) in (1, 2)
              and value.get("team_lead_calls_per_date") == 1
              and value.get("research_list_maximum") == 10,
              "HISTORY_COVERAGE_POLICY_CHANGED")
    R.require(value.get("safety") == {
        "outcomes_read_for_selection": False,
        "model_calls": 0,
        "network_calls": 0,
        "automatic_truncation": False,
        "asv3_strategy_runtime": False,
        "formal_purchase_enabled": False,
    }, "HISTORY_COVERAGE_SAFETY_CHANGED")
    return value


def _scope_periods(config: Mapping[str, Any]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    periods: dict[str, dict[str, Any]] = {}
    bindings = []
    for binding in config["scope_sources"]:
        path = _project_path(str(binding["path"]), kind="HISTORY_COVERAGE_SCOPE")
        R.require(R.file_hash(path) == binding["sha256"], "HISTORY_COVERAGE_SCOPE_CHANGED")
        value = B._read(path)
        if path.name == "completion-scopes-v2.json.gz":
            saved = value.get("output_sha256")
            unsigned = {key: item for key, item in value.items() if key != "output_sha256"}
            R.require(saved == _compact_sha256(unsigned),
                      "HISTORY_COVERAGE_COMPLETION_HASH")
        summary = value.get("summary", {})
        R.require(summary.get("returns_loaded") is False
                  and summary.get("model_calls_made") == summary.get("agent_calls_made") == 0,
                  "HISTORY_COVERAGE_SCOPE_USED_OUTCOMES")
        source_dates = []
        for raw in value.get("periods", []):
            row = cast(dict[str, Any], raw)
            day = str(row["date"])
            R.require(day not in periods, "HISTORY_COVERAGE_DUPLICATE_DATE")
            periods[day] = row
            source_dates.append(day)
        bindings.append({
            "path": str(path.relative_to(PROJECT)),
            "sha256": R.file_hash(path),
            "dates": source_dates,
        })
    return periods, bindings


def _price_gaps(company: Mapping[str, Any]) -> list[str]:
    gaps = []
    metrics = company.get("price_metrics")
    if not isinstance(metrics, Mapping):
        return ["price_metrics"]
    returns = metrics.get("returns")
    for horizon in ("20", "60", "120", "252"):
        if not isinstance(returns, Mapping) or returns.get(horizon) is None:
            gaps.append("returns." + horizon)
    for field in ("max_drawdown252", "downside_capture252", "benchmark_down_days252"):
        if metrics.get(field) is None:
            gaps.append(field)
    factor = company.get("factor_confirmation")
    macd = company.get("macd")
    if not isinstance(factor, Mapping) or not R.nonempty(factor.get("status")):
        gaps.append("factor_confirmation.status")
    if not isinstance(macd, Mapping) or not R.nonempty(macd.get("status")):
        gaps.append("macd.status")
    return gaps


def _financial_symbols(day: str, source: Mapping[str, Any]) -> set[str]:
    embedded = source.get("financial_evidence")
    if embedded is None:
        financial, _ = B._financial_records(day)
        return set(financial)
    R.require(isinstance(embedded, Mapping), "HISTORY_COVERAGE_FINANCIAL_SLICE_INVALID")
    body = dict(embedded)
    supplied = body.pop("output_sha256", None)
    records = embedded.get("records")
    R.require(
        supplied == R.digest(body)
        and embedded.get("schema_version") in FINANCIAL_SLICE_SCHEMAS
        and isinstance(records, list)
        and embedded.get("returns_loaded") is False
        and embedded.get("model_calls_made") == 0
        and embedded.get("agent_calls_made") == 0,
        "HISTORY_COVERAGE_FINANCIAL_SLICE_IDENTITY_INVALID",
    )
    symbols = {
        str(row.get("symbol")) for row in records if isinstance(row, Mapping)
    }
    R.require(len(symbols) == len(records), "HISTORY_COVERAGE_FINANCIAL_SLICE_DUPLICATE")
    return symbols


def audit(config_path: Path) -> dict[str, Any]:
    config = _load_config(config_path)
    periods, source_bindings = _scope_periods(config)
    release_binding = config["candidate_release"]
    release_path = _project_path(str(release_binding["path"]), kind="HISTORY_COVERAGE_RELEASE")
    R.require(R.file_hash(release_path) == release_binding["sha256"],
              "HISTORY_COVERAGE_RELEASE_CHANGED")
    release = B._read(release_path)
    dates = [str(row["date"]) for row in release["periods"]]
    R.require(len(dates) == config["expected_date_count"]
              and dates == sorted(set(dates)) and set(dates) == set(periods),
              "HISTORY_COVERAGE_DATE_SET")
    rows, all_price_gaps = [], []
    total_specialist_calls = 0
    for day in dates:
        source = periods[day]
        scopes = source["scopes"]
        R.require(scopes.get("active_scope_arm") == config["active_scope_arm"]
                  and scopes.get("returns_loaded") is False
                  and scopes.get("model_calls_made") == scopes.get("agent_calls_made") == 0,
                  "HISTORY_COVERAGE_SCOPE_NOT_PRE_OUTCOME")
        active = next(arm for arm in scopes["arms"]
                      if arm["arm_id"] == config["active_scope_arm"])
        symbols = list(active["research_symbols"])
        R.require(symbols == sorted(set(symbols))
                  and config["operational_scope_minimum"] <= len(symbols)
                  <= config["operational_scope_maximum"],
                  "HISTORY_COVERAGE_SCOPE_CAPACITY")
        companies = {str(row["symbol"]): row for row in active["companies"]}
        financial_symbols = _financial_symbols(day, source)
        R.require(set(symbols) <= set(companies) and set(symbols) <= financial_symbols,
                  "HISTORY_COVERAGE_COMPANY_EVIDENCE")
        sectors = {str(row["industry_code"]) for row in scopes["sectors"]}
        missing_sector = [symbol for symbol in symbols
                          if str(companies[symbol].get("industry_code")) not in sectors]
        R.require(not missing_sector, "HISTORY_COVERAGE_SECTOR_EVIDENCE")
        price_gaps = [{"symbol": symbol, "fields": _price_gaps(companies[symbol])}
                      for symbol in symbols if _price_gaps(companies[symbol])]
        all_price_gaps.extend({"date": day, **gap} for gap in price_gaps)
        batches = len(B._chunks(symbols, int(config["specialist_batch_maximum"])))
        specialist_calls = batches * (
            int(config["specialist_role_count"]) - 1
            + int(config.get("financial_calls_per_batch", 1))
        )
        total_specialist_calls += specialist_calls
        rows.append({
            "date": day,
            "freeze_at": source.get("freeze_at") or scopes.get("freeze_at"),
            "active_scope_count": len(symbols),
            "scope_status": active["research_scope_status"],
            "operational_capacity_review": len(symbols) > 60,
            "automatic_truncation": False,
            "financial_record_count": len(symbols),
            "sector_evidence_count": len(symbols),
            "price_alpha_complete_count": len(symbols) - len(price_gaps),
            "price_alpha_gap_count": len(price_gaps),
            "specialist_batches_per_role": batches,
            "estimated_specialist_calls": specialist_calls,
            "financial_calls_per_batch": int(
                config.get("financial_calls_per_batch", 1)
            ),
            "estimated_team_lead_calls": int(config["team_lead_calls_per_date"]),
            "agent_input_ready": not price_gaps,
        })
    capital_binding = config["capital_protocol_source"]
    capital_path = _project_path(str(capital_binding["path"]), kind="HISTORY_COVERAGE_CAPITAL")
    R.require(R.file_hash(capital_path) == capital_binding["sha256"],
              "HISTORY_COVERAGE_CAPITAL_CHANGED")
    capital = R.parse_response(capital_path.read_bytes())
    neutral, neutral_sha = Returns.load_neutral_calendar(capital, PROJECT)
    sessions = neutral["calendar_sessions"]
    horizon = max(config["measurement_horizons_trading_days"])
    delay = int(config["maximum_exit_delay_trading_days"])
    calendar_rows = []
    for day in dates:
        R.require(day in sessions, "HISTORY_COVERAGE_FREEZE_NOT_SESSION")
        index = sessions.index(day)
        ready = index >= 8 and index + horizon + 1 + delay < len(sessions)
        calendar_rows.append({
            "date": day,
            "ready": ready,
            "latest_required_session": sessions[index + horizon + 1 + delay] if ready else None,
        })
    model_input_ready = len(rows) == config["expected_date_count"] and not all_price_gaps and all(
        row["agent_input_ready"] for row in rows
    )
    total_leads = len(rows) * int(config["team_lead_calls_per_date"])
    result = {
        "schema": RESULT_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "config_path": str(config_path.resolve().relative_to(R.ROOT)),
        "config_sha256": R.file_hash(config_path),
        "architecture_id": R.ARCHITECTURE_ID,
        "dates": rows,
        "date_count": len(rows),
        "minimum_scope_count": min(row["active_scope_count"] for row in rows),
        "maximum_scope_count": max(row["active_scope_count"] for row in rows),
        "dates_requiring_operational_capacity_review": [
            row["date"] for row in rows if row["operational_capacity_review"]
        ],
        "scope_sources": source_bindings,
        "agent_input_ready_date_count": sum(row["agent_input_ready"] for row in rows),
        "agent_input_ready_for_all_dates": model_input_ready,
        "price_alpha_gaps": all_price_gaps,
        "accepted_non_numeric_evidence_gaps": [
            "NEWS_PROVIDER_DAILY_LIMIT", "KEY_ANNOUNCEMENT_ACCESS_UNVERIFIED"
        ],
        "estimated_paid_calls": {
            "specialists": total_specialist_calls,
            "team_leads": total_leads,
            "total": total_specialist_calls + total_leads,
            "maximum_concurrency": 2,
            "automatic_retry": False,
            "fallback": False,
        },
        "execution_calendar": {
            "ready_for_all_dates": all(row["ready"] for row in calendar_rows),
            "rows": calendar_rows,
            "source_sha256": neutral_sha,
            "last_session": sessions[-1],
            "benchmark_kind": "000300.SH price index, not total return",
        },
        "selected_security_outcome_rows": {
            "status": "PENDING_BY_DESIGN_UNTIL_TOP10_IS_FROZEN",
            "can_be_collected_from_public_provider_after_freeze": True,
            "outcomes_used_for_selection": False,
        },
        "outcomes_read_for_selection": False,
        "model_calls_made": 0,
        "network_calls_made": 0,
        "automatic_truncation": False,
        "asv3_strategy_runtime_used": False,
        "formal_purchase_enabled": False,
        "independent_alpha_claim_allowed": False,
    }
    result["audit_sha256"] = _audit_digest(result)
    output_path = _project_path(str(config["output"]), kind="HISTORY_COVERAGE_OUTPUT")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        saved = R.parse_response(output_path.read_bytes())
        saved_without_hash = {
            key: item for key, item in saved.items() if key != "audit_sha256"
        }
        R.require(saved.get("audit_sha256") in {
            _audit_digest(saved),
            R.digest(saved_without_hash),  # Immutable pre-fix audit compatibility.
        }, "HISTORY_COVERAGE_SAVED_AUDIT_HASH")
        for key, value in result.items():
            if key == "agent_input_ready_for_all_dates" and value is True \
                    and saved.get("agent_input_ready_for_all_20_dates") is True:
                continue  # Backward-compatible validation of the immutable 20-date audit.
            if key not in {"created_at", "audit_sha256"}:
                R.require(saved.get(key) == value, "HISTORY_COVERAGE_OUTPUT_CHANGED")
        result = saved
    else:
        R._write_new(output_path, result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = audit(args.config)
        print(json.dumps({
            "status": "READY" if result.get(
                "agent_input_ready_for_all_dates",
                result.get("agent_input_ready_for_all_20_dates", False),
            ) else "PAUSED",
            "date_count": result["date_count"],
            "agent_input_ready_date_count": result["agent_input_ready_date_count"],
            "minimum_scope_count": result["minimum_scope_count"],
            "maximum_scope_count": result["maximum_scope_count"],
            "capacity_review_dates": result["dates_requiring_operational_capacity_review"],
            "estimated_paid_calls": result["estimated_paid_calls"],
            "execution_calendar_ready": result["execution_calendar"]["ready_for_all_dates"],
            "selected_security_outcomes": result["selected_security_outcome_rows"]["status"],
            "outcomes_read_for_selection": False,
            "model_calls": 0,
        }, ensure_ascii=False, indent=2, sort_keys=True))
        ready = result.get(
            "agent_input_ready_for_all_dates",
            result.get("agent_input_ready_for_all_20_dates", False),
        )
        return 0 if ready else 2
    except (R.ContractError, OSError, ValueError) as exc:
        code = str(exc) if isinstance(exc, (R.ContractError, ValueError)) else type(exc).__name__
        print(json.dumps({"status": "PAUSED", "error": code,
                          "automatic_retry": False}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
