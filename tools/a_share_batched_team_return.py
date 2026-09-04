#!/usr/bin/env python3
"""Measure a frozen batched Berkshire team list with the native event engine.

The selected-security outcome queries are created only after ``frozen-top10``
exists.  This adapter never calls a model, reranks a company, fills an omitted
slot, or imports an ASV3 strategy.  Raw provider responses remain immutable and
the existing Berkshire event engine owns execution, costs and actions.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
from typing import Any, cast

import a_share_candidate_event_study as E
import a_share_top10_research as R
import a_share_top10_return_test as T


APIS = ("daily", "stk_limit", "suspend_d", "dividend")
FIELDS = {
    "daily": "ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount".split(","),
    "stk_limit": "ts_code,trade_date,pre_close,up_limit,down_limit".split(","),
    "suspend_d": "ts_code,trade_date,suspend_timing,suspend_type".split(","),
    "dividend": "ts_code,end_date,ann_date,div_proc,stk_div,stk_bo_rate,stk_co_rate,cash_div,cash_div_tax,record_date,ex_date,pay_date,div_listdate,imp_ann_date,base_date,base_share".split(","),
}
ALLOWED_ORIGINS = {"https://tuaremax.top", "https://api.tushare.pro"}


def save(path: Path, value: Any) -> None:
    if path.exists():
        R.require(R.parse_response(path.read_bytes()) == value, "IMMUTABLE_MEASUREMENT_ARTIFACT_CHANGED")
    else:
        R._write_new(path, value)


def _funded(row: dict[str, Any]) -> list[dict[str, Any]]:
    """Read current generic funding rows while preserving frozen v1 releases."""
    current = row.get("funded_selection")
    legacy = row.get("funded_top5")
    value = current if current is not None else legacy
    R.require(isinstance(value, list), "INVALID_FROZEN_FUNDED_SELECTION")
    if current is not None and legacy is not None:
        R.require(current == legacy, "FROZEN_FUNDED_SELECTION_ALIAS_DRIFT")
    return cast(list[dict[str, Any]], value)


def validate_frozen(value: dict[str, Any], capital: dict[str, Any]) -> list[dict[str, Any]]:
    R.require(value.get("schema") == "BerkshireBatchedTop10Freeze.v1", "FROZEN_TOP10_SCHEMA")
    expected_hash = value.get("release_sha256")
    unsigned = {key: item for key, item in value.items() if key != "release_sha256"}
    R.require(expected_hash == R.digest(unsigned), "FROZEN_TOP10_HASH_CHANGED")
    R.require(value.get("outcome_files_read") is False and value.get("formal_purchase_enabled") is False,
              "TOP10_WAS_NOT_FROZEN_BEFORE_OUTCOMES")
    R.require(value.get("architecture_id") == "BERKSHIRE_AGENT_RESEARCH_TOP10"
              and value.get("model_id") == "deepseek-v4-flash", "RESEARCH_IDENTITY_CHANGED")
    days_value = value.get("days")
    R.require(isinstance(days_value, list), "FREEZE_DATES_CHANGED")
    days = cast(list[dict[str, Any]], days_value)
    R.require([row.get("day") for row in days] == capital["freeze_dates"],
              "FREEZE_DATES_CHANGED")
    release_capacity = value.get("funded_capacity")
    if release_capacity is not None:
        R.require(release_capacity == capital["maximum_positions"],
                  "FROZEN_FUNDED_CAPACITY_CHANGED")
    for row in days:
        ordered_value = row.get("ordered_top10")
        R.require(isinstance(ordered_value, list),
                  "INVALID_FROZEN_LIST_SIZE")
        ordered = cast(list[dict[str, Any]], ordered_value)
        funded = _funded(row)
        R.require(len(funded) <= capital["maximum_positions"]
                  and len(ordered) <= capital["research_list_maximum_size"], "INVALID_FROZEN_LIST_SIZE")
        R.require(funded == ordered[:capital["maximum_positions"]], "FUNDED_LIST_NOT_FROZEN_PREFIX")
        for rank, item in enumerate(ordered, 1):
            R.require(item.get("rank") == rank
                      and isinstance(item.get("symbol"), str)
                      and isinstance(item.get("name"), str) and bool(item["name"].strip())
                      and item.get("status") in {"PRIORITY_RESEARCH", "WAIT_FOR_CATALYST"},
                      "FROZEN_RANKING_CHANGED")
    return days


def load_neutral_calendar(capital: dict[str, Any], project: Path) -> tuple[dict[str, Any], str]:
    binding = capital["neutral_calendar_and_benchmark_source"]
    path = project / binding["path"]
    value, file_sha = E._read_artifact(path)
    R.require(file_sha == binding["file_sha256"] and value.get("input_sha256") == E._canonical_sha256(
        {key: item for key, item in value.items() if key != "input_sha256"}), "NEUTRAL_SOURCE_CHANGED")
    R.require(value.get("lineage", {}).get("asv3_strategy_used") is False, "ASV3_STRATEGY_SOURCE_FORBIDDEN")
    sessions_value, benchmark_value = value.get("calendar_sessions"), value.get("benchmark_daily")
    R.require(isinstance(sessions_value, list) and isinstance(benchmark_value, list),
              "NEUTRAL_CALENDAR_INVALID")
    sessions = cast(list[str], sessions_value)
    benchmark = cast(list[dict[str, Any]], benchmark_value)
    R.require(sessions == sorted(set(sessions)), "NEUTRAL_CALENDAR_INVALID")
    return {"calendar_sessions": sessions, "benchmark_daily": benchmark}, file_sha


def build_tasks(days: list[dict[str, Any]], capital: dict[str, Any], sessions: list[str]) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    horizon = max(capital["measurement_horizons_trading_days"])
    delay = capital["maximum_exit_delay_trading_days"]
    for day in days:
        signal = day["day"]
        R.require(signal in sessions, "FREEZE_NOT_TRADING_SESSION")
        index = sessions.index(signal)
        R.require(index >= 8 and index + horizon + 1 + delay < len(sessions), "OUTCOME_CALENDAR_INCOMPLETE")
        start, end = sessions[index - 8], sessions[index + horizon + 1 + delay]
        for candidate in _funded(day):
            symbol = candidate["symbol"]
            for api in APIS:
                params = {"ts_code": symbol} if api == "dividend" else {
                    "ts_code": symbol, "start_date": start, "end_date": end,
                }
                tasks.append({"api_name": api, "params": params, "fields": FIELDS[api]})
    R.require(len(tasks) == sum(len(_funded(day)) for day in days) * len(APIS),
              "TASK_COUNT_CHANGED")
    R.require(len({R.digest(task) for task in tasks}) == len(tasks), "DUPLICATE_OUTCOME_TASK")
    return tasks


def prepare(run: Path, frozen_path: Path, capital_path: Path) -> dict[str, Any]:
    frozen = R.parse_response(frozen_path.read_bytes())
    capital = R.parse_response(capital_path.read_bytes())
    T.execution_protocol(capital, 1)
    days = validate_frozen(frozen, capital)
    neutral, neutral_sha = load_neutral_calendar(capital, R.ROOT.parent.parent)
    tasks = build_tasks(days, capital, neutral["calendar_sessions"])
    release = {
        "schema": "BerkshireBatchedTop10OutcomeTasks.v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "frozen_top10_path": str(frozen_path.relative_to(R.ROOT)),
        "frozen_top10_file_sha256": R.file_hash(frozen_path),
        "frozen_top10_release_sha256": frozen["release_sha256"],
        "capital_protocol_path": str(capital_path.relative_to(R.ROOT)),
        "capital_protocol_file_sha256": R.file_hash(capital_path),
        "neutral_calendar_source_file_sha256": neutral_sha,
        "tasks_sha256": R.digest(tasks),
        "task_count": len(tasks),
        "selected_security_count": sum(len(_funded(row)) for row in days),
        "provider_calls_before_prepare": 0,
        "model_calls": 0,
        "candidate_membership_changed": False,
        "outcomes_used_for_selection": False,
        "automatic_retry_allowed": False,
        "fallback_allowed": False,
        "formal_purchase_enabled": False,
    }
    run.mkdir(parents=True, exist_ok=True)
    save(run / "outcome-tasks.json", tasks)
    save(run / "outcome-task-release.json", release)
    return release


def _decode_receipt(directory: Path, expected: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    task_record = R.parse_response((directory / "task.json").read_bytes())
    origin = task_record.pop("origin", None)
    R.require(task_record.pop("token_saved", None) is False and task_record == expected
              and origin in ALLOWED_ORIGINS, "OUTCOME_TASK_BINDING_CHANGED")
    receipt = R.parse_response((directory / "receipt.json").read_bytes())
    raw = (directory / "response.raw").read_bytes()
    R.require(receipt.get("status") == "COLLECTED" and receipt.get("origin") == origin
              and receipt.get("row_count") is not None
              and receipt.get("response_sha256") == hashlib.sha256(raw).hexdigest(), "OUTCOME_RECEIPT_INVALID")
    response = json.loads(raw)
    R.require(response.get("code") == 0 and isinstance(response.get("data"), dict), "OUTCOME_RESPONSE_INVALID")
    fields, items = response["data"].get("fields"), response["data"].get("items")
    R.require(isinstance(fields, list) and isinstance(items, list) and set(expected["fields"]) <= set(fields)
              and len(items) == receipt["row_count"], "OUTCOME_RESPONSE_SHAPE")
    rows = [dict(zip(fields, values, strict=True)) for values in items]
    symbol, api = expected["params"]["ts_code"], expected["api_name"]
    R.require(all(row.get("ts_code") == symbol for row in rows), "OUTCOME_SYMBOL_CHANGED")
    if api != "dividend":
        start, end = expected["params"]["start_date"], expected["params"]["end_date"]
        R.require(all(start <= str(row.get("trade_date")) <= end for row in rows), "OUTCOME_DATE_OUT_OF_SCOPE")
        identities = [(row.get("trade_date"), row.get("suspend_type"), row.get("suspend_timing"))
                      if api == "suspend_d" else row.get("trade_date") for row in rows]
    else:
        identities = [E._canonical_sha256(row) for row in rows]
    R.require(len(identities) == len(set(identities)), "DUPLICATE_OUTCOME_ROW")
    return rows, {
        "task_sha256": R.digest(expected), "receipt_file_sha256": R.file_hash(directory / "receipt.json"),
        "response_file_sha256": R.file_hash(directory / "response.raw"), "row_count": len(rows),
        "source_class": receipt.get("source_class"), "origin": origin,
    }


def assemble(run: Path, capital: dict[str, Any]) -> dict[str, Any]:
    release = R.parse_response((run / "outcome-task-release.json").read_bytes())
    tasks = R.parse_response((run / "outcome-tasks.json").read_bytes())
    R.require(R.digest(tasks) == release["tasks_sha256"] and len(tasks) == release["task_count"], "OUTCOME_TASKS_CHANGED")
    by_hash: dict[str, Path] = {}
    for receipt_path in (run / "outcome-supplement").glob("*/receipt.json"):
        task = R.parse_response((receipt_path.parent / "task.json").read_bytes())
        projection = {key: task[key] for key in ("api_name", "params", "fields")}
        key = R.digest(projection)
        R.require(key not in by_hash, "DUPLICATE_OUTCOME_RECEIPT")
        by_hash[key] = receipt_path.parent
    R.require(set(by_hash) == {R.digest(task) for task in tasks}, "OUTCOME_COLLECTION_INCOMPLETE")
    securities: dict[str, dict[str, Any]] = {}
    receipts = []
    for task in tasks:
        rows, audit = _decode_receipt(by_hash[R.digest(task)], task)
        symbol, api = task["params"]["ts_code"], task["api_name"]
        security = securities.setdefault(symbol, {name: [] for name in APIS} | {"query_coverage": {}})
        R.require(not security[api], "MULTIPLE_FULL_SCOPE_TASKS_FOR_SECURITY_API")
        security[api] = rows
        if api == "dividend":
            security["query_coverage"][api] = {
                "complete_query": True, "all_provider_rows_retained": True,
                "provider_query_completeness_attested": False,
                "source_receipt_sha256": audit["receipt_file_sha256"],
            }
        else:
            security["query_coverage"][api] = {
                "start_date": task["params"]["start_date"], "end_date": task["params"]["end_date"],
                "complete_query": True, "source_receipt_sha256": audit["receipt_file_sha256"],
            }
        receipts.append({"symbol": symbol, "api_name": api, **audit})
    neutral, source_sha = load_neutral_calendar(capital, R.ROOT.parent.parent)
    return {
        **neutral, "securities": securities,
        "source_lineage": {
            "asv3_strategy_used": False, "selected_security_outcomes_collected_after_top10_freeze": True,
            "neutral_calendar_and_benchmark_file_sha256": source_sha,
            "raw_provider_receipts": receipts, "raw_rows_transformed": False,
        },
    }


def _aggregate(rows: list[dict[str, Any]], capital: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    with localcontext() as context:
        context.prec = 34
        for horizon in capital["measurement_horizons_trading_days"]:
            sample = [row for row in rows if row["horizon"] == horizon]
            if len(sample) != len(capital["freeze_dates"]) or any(row["status"] != "COMPLETE" for row in sample):
                result.append({"horizon": horizon, "status": "BLOCKED"})
                continue
            for field in ("net_return", "gross_return", "benchmark_return", "net_excess_return", "initial_stock_exposure"):
                values = [Decimal(row[field]) for row in sample]
                R.require(all(value.is_finite() for value in values), "NONFINITE_RETURN")
            result.append({
                "horizon": horizon, "status": "COMPLETE", "date_count": len(sample),
                "date_equal_mean_net_return": str(sum(Decimal(row["net_return"]) for row in sample) / len(sample)),
                "date_equal_mean_gross_return": str(sum(Decimal(row["gross_return"]) for row in sample) / len(sample)),
                "date_equal_mean_benchmark_return": str(sum(Decimal(row["benchmark_return"]) for row in sample) / len(sample)),
                "date_equal_mean_net_excess_return": str(sum(Decimal(row["net_excess_return"]) for row in sample) / len(sample)),
                "date_equal_mean_initial_stock_exposure": str(sum(Decimal(row["initial_stock_exposure"]) for row in sample) / len(sample)),
                "combined_net_profit_cny": str(sum(Decimal(row["net_profit_cny"]) for row in sample)),
                "combined_costs_cny": str(sum(Decimal(row["costs_total_cny"]) for row in sample)),
            })
    return result


def apply_outcome_evidence_protocol(protocol: dict[str, Any], payload: dict[str, Any],
                                    capital: dict[str, Any]) -> dict[str, Any]:
    """Bind exact selected-symbol subsets of previously approved outcome facts."""
    evidence = [item for security in payload["securities"].values()
                for item in security.get("corporate_action_evidence", [])]
    if not evidence:
        return protocol
    binding = capital.get("audited_corporate_action_evidence_source")
    R.require(isinstance(binding, dict)
              and binding.get("subset_derivation") == "exact selected-symbol subset of the approved complete evidence list"
              and isinstance(capital.get("cash_precision_policy"), dict),
              "OUTCOME_EVIDENCE_NOT_AUTHORIZED")
    evidence.sort(key=lambda item: (item["ts_code"], item["ex_date"], item["raw_row_sha256"]))
    protocol["approved_corporate_action_evidence_sha256"] = E._canonical_sha256(evidence)
    protocol["cash_precision_policy"] = capital["cash_precision_policy"]
    return protocol


def calculate(frozen: dict[str, Any], capital: dict[str, Any], outcomes: dict[str, Any],
              *, capital_protocol_file_sha256: str) -> dict[str, Any]:
    """Pure funded calculation shared by audited raw-source adapters."""
    T.execution_protocol(capital, 1)
    days = validate_frozen(frozen, capital)
    benchmark = E._index(outcomes["benchmark_daily"], "000300.SH", "benchmark_daily")
    sessions = outcomes["calendar_sessions"]
    rows: list[dict[str, Any]] = []
    for day in days:
        candidates = [{"symbol": item["symbol"], "name": item["name"], "candidate_rank": item["rank"]}
                      for item in _funded(day)]
        payload = {
            "periods": [{"as_of": day["day"], "freeze_at": day["freeze_at"],
                         "candidate_output_sha256": day["team_lead_raw_sha256"], "candidates": candidates}],
            "calendar_sessions": sessions, "benchmark_daily": outcomes["benchmark_daily"],
            "securities": {item["symbol"]: outcomes["securities"][item["symbol"]] for item in candidates},
        }
        events_by_horizon: dict[int, list[dict[str, Any]]] = {
            horizon: [] for horizon in capital["measurement_horizons_trading_days"]
        }
        if candidates:
            protocol = T.execution_protocol(capital, len(candidates))
            protocol["non_implemented_dividend_policy"] = capital["non_implemented_dividend_policy"]
            apply_outcome_evidence_protocol(protocol, payload, capital)
            study = E.run_study(payload, protocol)
            events_by_horizon = {
                horizon: [event for event in study["events"] if event["horizon_sessions"] == horizon]
                for horizon in capital["measurement_horizons_trading_days"]
            }
        for horizon in capital["measurement_horizons_trading_days"]:
            events = events_by_horizon[horizon]
            index = sessions.index(day["day"])
            entry, planned_exit = sessions[index + 1], sessions[index + horizon + 1]
            common_exit = max([planned_exit, *[event["actual_exit_date"] for event in events if event.get("actual_exit_date")]])
            benchmark_return = E._benchmark_return(benchmark, entry, common_exit)
            summary = T.cohort_summary(events, capital, benchmark_return=benchmark_return, common_exit=common_exit)
            rows.append({"date": day["day"], "horizon": horizon, "entry": entry,
                         "planned_exit": planned_exit, **summary})
    blockers = Counter(event["blocker"]["code"] for row in rows for event in row["events"] if event.get("blocker"))
    result = {
        "schema": "BerkshireBatchedTop10FundedReturns.v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "BLOCKED" if blockers else "COMPLETE",
        "rows": rows, "horizon_aggregates": _aggregate(rows, capital),
        "blocked_event_reason_counts": dict(sorted(blockers.items())),
        "frozen_top10_release_sha256": frozen["release_sha256"],
        "capital_protocol_file_sha256": capital_protocol_file_sha256,
        "outcome_source_sha256": R.digest(outcomes),
        "agent_calls_in_measurement": 0, "candidate_membership_modified": False,
        "independent_cohorts_not_continuous_nav": True, "formal_purchase_enabled": False,
    }
    return result


def measure(run: Path, frozen_path: Path, capital_path: Path) -> dict[str, Any]:
    frozen = R.parse_response(frozen_path.read_bytes())
    capital = R.parse_response(capital_path.read_bytes())
    release = R.parse_response((run / "outcome-task-release.json").read_bytes())
    R.require(release["frozen_top10_file_sha256"] == R.file_hash(frozen_path)
              and release["capital_protocol_file_sha256"] == R.file_hash(capital_path), "MEASUREMENT_BINDING_CHANGED")
    outcomes = assemble(run, capital)
    result = calculate(frozen, capital, outcomes, capital_protocol_file_sha256=R.file_hash(capital_path))
    save(run / "outcome-source.json", outcomes)
    save(run / "funded-returns.json", result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "measure"))
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--frozen-top10", type=Path, required=True)
    parser.add_argument("--capital-protocol", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            result = prepare(args.run_root.resolve(), args.frozen_top10.resolve(), args.capital_protocol.resolve())
        else:
            result = measure(args.run_root.resolve(), args.frozen_top10.resolve(), args.capital_protocol.resolve())
        print(json.dumps({key: value for key, value in result.items() if key != "rows"}, ensure_ascii=False))
        return 0 if result.get("status") != "BLOCKED" else 2
    except (R.ContractError, E.StudyContractError, FileNotFoundError, ValueError, KeyError) as exc:
        print(json.dumps({"status": "BLOCKED", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
