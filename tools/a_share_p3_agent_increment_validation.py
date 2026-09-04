#!/usr/bin/env python3
"""Same-date all-P3 control and funded Top10 measurement, with zero model calls.

The P3 membership and Agent Top10 are both immutable inputs.  The all-P3 arm
is an equal-security event baseline, not a fundable 35-stock CNY100k account.
Only the Agent Top10 arm is also measured as a CNY100k, ten-slot cohort.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import csv
from datetime import datetime, timezone
from decimal import Decimal
import io
import json
import math
from pathlib import Path
from statistics import median
from typing import Any, Iterable, Mapping, cast

import a_share_batched_team_public_outcomes as Public
import a_share_batched_team_return as Returns
import a_share_candidate_event_study as Events
import a_share_top10_research as R
import a_share_top10_return_test as Capital
import a_share_v3_return_validation as V3


PROJECT = R.ROOT.parent.parent
CONFIG_SCHEMA = "BerkshireP3AgentIncrementTop10Config.v1"
RESULT_SCHEMA = "BerkshireP3AgentIncrementTop10Validation.v1"
P3_ARM = "P3_PIT_DEFENSIVE_ONLY"


def _project_path(value: str, code: str) -> Path:
    path = (PROJECT / value).resolve()
    R.require(path.is_relative_to(PROJECT), code + "_OUTSIDE_PROJECT")
    return path


def _bound(binding: Mapping[str, Any], code: str) -> tuple[dict[str, Any], Path]:
    path = _project_path(str(binding["path"]), code)
    value, sha = Events._read_artifact(path)
    R.require(sha == binding["sha256"], code + "_CHANGED")
    return value, path


def _load_config(path: Path) -> dict[str, Any]:
    path = path.resolve()
    R.require(path.is_file() and path.is_relative_to(R.ROOT / "config"), "P3_INCREMENT_CONFIG_PATH")
    config = R.parse_response(path.read_bytes())
    overrides = config.get("funded_protocol_overrides")
    supplement = config.get("same_date_p3_outcome_supplements")
    R.require(config.get("schema") == CONFIG_SCHEMA and config.get("approved_by") == "user"
              and overrides == {
                  "maximum_positions": 10,
                  "selection": "first_up_to_ten_in_immutable_team_lead_order",
                  "slot_budget_cny_including_entry_costs": "10000",
              }
              and config.get("measurement_horizons_trading_days") == [30, 60, 90, 120]
              and config.get("primary_horizons_trading_days") == [30, 90]
              and config.get("agent_calls") == 0 and config.get("rerank") is False
              and config.get("top5_primary_or_secondary_arm") is False
              and isinstance(supplement, dict)
              and supplement.get("allowed_operations") == [
                  "replace_misclassified_corporate_action_from_issuer",
                  "attach_corporate_action_reference_values_from_issuer",
                  "attach_share_action_tax_treatment_from_issuer",
              ]
              and supplement.get("raw_price_source_changed") is False
              and supplement.get("candidate_membership_changed") is False
              and supplement.get("asv3_strategy_used") is False
              and config.get("formal_purchase_enabled") is False,
              "P3_INCREMENT_CONFIG_INVALID")
    run = _project_path(str(config["run_root"]), "P3_INCREMENT_RUN")
    R.require(run.is_relative_to(R.ROOT / "local"), "P3_INCREMENT_RUN_OUTSIDE_FORK_LOCAL")
    return config


def _resolved_capital(config: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], Path]:
    base, path = _bound(cast(Mapping[str, Any], config["base_capital_protocol"]), "BASE_CAPITAL")
    resolved = deepcopy(base)
    resolved.update(cast(Mapping[str, Any], config["funded_protocol_overrides"]))
    resolved["status"] = "DERIVED_TOP10_SAME_DATE_P3_CONTROL"
    resolved["outcome_security_scope"] = "ordered_top10"
    resolved["net_return"] = (
        "(cash_after_all_costs_and_liquidation_minus_100000)/100000; "
        "ten equal CNY10000 slots, including unselected and residual cash"
    )
    resolved["limitations"] = list(resolved["limitations"]) + [
        "Top10 is the sole funded capacity in this validation; the historical Top5 result is not another arm.",
        "All-P3 is a date-equal mean of independently funded CNY10000 security events, not a simultaneously fundable account.",
    ]
    Capital.execution_protocol(resolved, 10)
    return base, resolved, path


def _p3_days(config: Mapping[str, Any], base_capital: dict[str, Any]) -> tuple[
    dict[str, Any], list[dict[str, Any]], Path, Path
]:
    frozen, frozen_path = _bound(cast(Mapping[str, Any], config["frozen_agent_top10"]), "FROZEN_TOP10")
    frozen_days = Returns.validate_frozen(frozen, base_capital)
    source, source_path = _bound(cast(Mapping[str, Any], config["p3_scope_source"]), "P3_SCOPE_SOURCE")
    periods = source.get("periods")
    summary = source.get("summary")
    R.require(isinstance(periods, list) and isinstance(summary, dict)
              and summary.get("active_scope_arm") == P3_ARM
              and summary.get("period_count") == len(periods) == len(frozen_days) == 20
              and summary.get("returns_loaded") is False
              and summary.get("model_calls_made") == summary.get("agent_calls_made") == 0,
              "P3_SCOPE_SOURCE_INVALID")
    period_rows = cast(list[Any], periods)
    source_by_day = {str(row.get("date")): row for row in period_rows if isinstance(row, dict)}
    R.require(len(source_by_day) == len(period_rows), "P3_SCOPE_DATE_DUPLICATE")
    rows = []
    for frozen_day in frozen_days:
        day = str(frozen_day["day"])
        period = cast(dict[str, Any], source_by_day.get(day))
        R.require(isinstance(period, dict), "P3_SCOPE_DATE_MISSING")
        period_body = {key: value for key, value in period.items() if key != "output_sha256"}
        scopes = cast(dict[str, Any], period.get("scopes"))
        scope_body = {key: value for key, value in scopes.items() if key != "output_sha256"}
        R.require(period.get("output_sha256") == R.digest(period_body)
                  and scopes.get("output_sha256") == R.digest(scope_body)
                  and scopes.get("active_scope_arm") == P3_ARM
                  and scopes.get("p3_membership_changed") is False
                  and scopes.get("returns_loaded") is False
                  and scopes.get("model_calls_made") == scopes.get("agent_calls_made") == 0,
                  "P3_SCOPE_PERIOD_INVALID")
        active = next((arm for arm in scopes["arms"] if arm.get("arm_id") == P3_ARM), None)
        R.require(isinstance(active, dict), "P3_SCOPE_ARM_MISSING")
        active_arm = cast(dict[str, Any], active)
        symbols = list(active_arm["research_symbols"])
        companies = {str(item["symbol"]): item for item in active_arm["companies"]}
        R.require(symbols == sorted(set(symbols)) and 11 <= len(symbols) <= 64
                  and set(symbols) == set(companies)
                  and len(symbols) == frozen_day["active_scope_count"],
                  "P3_SCOPE_MEMBERSHIP_CHANGED")
        top10 = list(frozen_day["ordered_top10"])
        R.require({item["symbol"] for item in top10} <= set(symbols), "AGENT_TOP10_NOT_SUBSET_OF_P3")
        rows.append({
            "day": day,
            "freeze_at": period["freeze_at"],
            "p3_scope_sha256": scopes["output_sha256"],
            "ordered_p3": [{"symbol": symbol, "name": symbol, "candidate_rank": rank}
                           for rank, symbol in enumerate(symbols, 1)],
            "agent_top10": [{"symbol": item["symbol"], "name": item["name"],
                              "candidate_rank": item["rank"]} for item in top10],
            "team_lead_raw_sha256": frozen_day["team_lead_raw_sha256"],
        })
    R.require([row["day"] for row in rows] == base_capital["freeze_dates"], "P3_SCOPE_DATE_ORDER_CHANGED")
    return frozen, rows, frozen_path, source_path


def _coverage_ranges(days: list[dict[str, Any]], capital: Mapping[str, Any], sessions: list[str]) -> dict[str, tuple[str, str]]:
    horizon = max(capital["measurement_horizons_trading_days"])
    delay = int(capital["maximum_exit_delay_trading_days"])
    result: dict[str, tuple[str, str]] = {}
    for day in days:
        R.require(day["day"] in sessions, "P3_FREEZE_NOT_SESSION")
        index = sessions.index(day["day"])
        R.require(index >= 8 and index + horizon + 1 + delay < len(sessions), "P3_OUTCOME_CALENDAR_INCOMPLETE")
        span = sessions[index - 8], sessions[index + horizon + 1 + delay]
        for item in day["ordered_p3"]:
            prior = result.get(item["symbol"])
            result[item["symbol"]] = span if prior is None else (
                min(prior[0], span[0]), max(prior[1], span[1])
            )
    return result


def _fully_covered(security: Mapping[str, Any], start: str, end: str) -> bool:
    coverage = security.get("query_coverage")
    if not isinstance(coverage, Mapping):
        return False
    for api in ("daily", "stk_limit", "suspend_d"):
        row = coverage.get(api)
        if not isinstance(row, Mapping) or row.get("start_date", "99999999") > start or row.get("end_date", "") < end:
            return False
    dividend = coverage.get("dividend")
    if not isinstance(dividend, Mapping) or dividend.get("complete_query") is not True:
        return False
    years = dividend.get("scope_years")
    return years is None or set(map(str, years)) >= {str(year) for year in range(int(start[:4]), int(end[:4]) + 1)}


def _query_manifest(config: Mapping[str, Any], days: list[dict[str, Any]], capital: dict[str, Any],
                    sessions: list[str], existing: dict[str, Any], frozen: dict[str, Any],
                    source_path: Path) -> dict[str, Any]:
    coverage = _coverage_ranges(days, capital, sessions)
    reusable, collect = [], []
    for symbol, span in sorted(coverage.items()):
        security = existing.get("securities", {}).get(symbol)
        (reusable if isinstance(security, dict) and _fully_covered(security, *span) else collect).append(symbol)
    queries = []
    for symbol in collect:
        start, end = coverage[symbol]
        queries.append({"kind": "unadjusted_history", "ts_code": symbol,
                        "provider_code": Public._code(symbol), "start_date": start,
                        "end_date": end, "fields": Public.HISTORY_FIELDS, "adjustflag": "3"})
        for year in range(int(start[:4]), int(end[:4]) + 1):
            queries.append({"kind": "implemented_dividends", "ts_code": symbol,
                            "provider_code": Public._code(symbol), "year": str(year),
                            "year_type": "operate"})
    R.require(len(set(reusable) | set(collect)) == len(coverage)
              and not (set(reusable) & set(collect))
              and len({R.digest(query) for query in queries}) == len(queries),
              "P3_OUTCOME_QUERY_SCOPE_INVALID")
    return {
        "schema": "BerkshireP3SameDatePublicOutcomeQueries.v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "frozen_top10_release_sha256": frozen["release_sha256"],
        "p3_scope_source_file_sha256": R.file_hash(source_path),
        "capital_protocol_sha256": R.digest(capital),
        "source_id": Public.SOURCE_ID, "source_url": Public.SOURCE_URL,
        "credential_required": False, "queries": queries, "query_count": len(queries),
        "queries_sha256": R.digest(queries), "security_scope": "all_same_date_P3",
        "selected_row_count": sum(len(day["ordered_p3"]) for day in days),
        "unique_security_count": len(coverage), "reused_fully_covered_symbols": reusable,
        "collected_or_expanded_symbols": collect,
        "required_coverage": {symbol: {"start_date": span[0], "end_date": span[1]}
                              for symbol, span in sorted(coverage.items())},
        "overlapping_symbol_ranges_coalesced": True,
        "raw_rows_saved_before_normalization": True,
        "candidate_membership_changed": False, "outcomes_used_for_selection": False,
        "automatic_retry_allowed": False, "fallback_model_allowed": False,
        "model_calls": 0, "formal_purchase_enabled": False,
    }


def prepare(config_path: Path) -> dict[str, Any]:
    config = _load_config(config_path)
    base, capital, capital_path = _resolved_capital(config)
    frozen, days, frozen_path, source_path = _p3_days(config, base)
    existing, existing_path = _bound(cast(Mapping[str, Any], config["existing_audited_outcomes"]), "EXISTING_OUTCOMES")
    neutral, neutral_sha = Returns.load_neutral_calendar(capital, PROJECT)
    R.require(existing["calendar_sessions"] == neutral["calendar_sessions"]
              and existing["benchmark_daily"] == neutral["benchmark_daily"],
              "EXISTING_NEUTRAL_SOURCE_CHANGED")
    run = _project_path(str(config["run_root"]), "P3_INCREMENT_RUN")
    run.mkdir(parents=True, exist_ok=True)
    release = {
        "schema": "BerkshireP3AgentSameDateScopeRelease.v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "days": days,
        "source_p3_path": str(source_path.relative_to(PROJECT)),
        "source_p3_file_sha256": R.file_hash(source_path),
        "frozen_agent_top10_path": str(frozen_path.relative_to(PROJECT)),
        "frozen_agent_top10_file_sha256": R.file_hash(frozen_path),
        "frozen_agent_top10_release_sha256": frozen["release_sha256"],
        "base_capital_path": str(capital_path.relative_to(PROJECT)),
        "base_capital_file_sha256": R.file_hash(capital_path),
        "resolved_top10_capital": capital,
        "resolved_top10_capital_sha256": R.digest(capital),
        "p3_membership_was_frozen_before_outcomes": True,
        "this_exact_derived_view_created_after_some_outcomes_were_known": True,
        "derivation_is_identity_only_without_selection_or_rerank": True,
        "agent_calls": 0, "outcome_files_read_for_selection": False,
        "formal_purchase_enabled": False,
    }
    release["release_sha256"] = R.digest(release)
    Returns.save(run / "same-date-scope-release.json", release)
    manifest = _query_manifest(config, days, capital, neutral["calendar_sessions"], existing, frozen, source_path)
    Returns.save(run / "public-outcome-query-manifest.json", manifest)
    readiness = {
        "status": "PREPARED", "date_count": len(days),
        "p3_memberships": manifest["selected_row_count"],
        "unique_p3_securities": manifest["unique_security_count"],
        "reused_fully_covered_securities": len(manifest["reused_fully_covered_symbols"]),
        "securities_requiring_collection_or_expansion": len(manifest["collected_or_expanded_symbols"]),
        "public_query_count": manifest["query_count"],
        "existing_outcome_source_path": str(existing_path.relative_to(PROJECT)),
        "neutral_source_sha256": neutral_sha, "agent_calls": 0,
        "formal_purchase_enabled": False,
    }
    Returns.save(run / "preparation.json", readiness)
    return readiness


def _rows_by_day(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    return {str(row[key]): row for row in rows}


def _merge_repaired_security(new: dict[str, Any], old: dict[str, Any], records: list[dict[str, Any]]) -> list[str]:
    for api, key in (("daily", "trade_date"), ("stk_limit", "trade_date"), ("suspend_d", "trade_date")):
        a, b = _rows_by_day(new[api], key), _rows_by_day(old[api], key)
        for day in set(a) & set(b):
            R.require(a[day] == b[day], "REUSED_PUBLIC_PRICE_OVERLAP_CHANGED")
    applied = []
    for record in records:
        ex_date = str(record["ex_date"])
        current = [row for row in new["dividend"] if row.get("ex_date") == ex_date]
        saved = [row for row in old["dividend"] if row.get("ex_date") == ex_date]
        R.require(len(current) == len(saved) == 1
                  and R.digest(current[0]) == record["expected_normalized_row_sha256"],
                  "REUSED_OUTCOME_REPAIR_SOURCE_CHANGED")
        new["dividend"][new["dividend"].index(current[0])] = deepcopy(saved[0])
        evidence = [row for row in old.get("corporate_action_evidence", [])
                    if row.get("ex_date") == ex_date]
        if evidence:
            target = new.setdefault("corporate_action_evidence", [])
            target.extend(deepcopy(row) for row in evidence if row not in target)
        audits = [row for row in old.get("outcome_source_supplement_audit", [])
                  if row.get("record_id") == record["record_id"]]
        R.require(len(audits) == 1, "REUSED_OUTCOME_REPAIR_AUDIT_MISSING")
        new.setdefault("outcome_source_supplement_audit", []).append(deepcopy(audits[0]))
        applied.append(record["record_id"])
    return applied


def _combined_outcomes(config: Mapping[str, Any], run: Path, capital: dict[str, Any],
                       release: dict[str, Any]) -> dict[str, Any]:
    existing, existing_path = _bound(cast(Mapping[str, Any], config["existing_audited_outcomes"]), "EXISTING_OUTCOMES")
    base_capital, _ = _bound(cast(Mapping[str, Any], config["base_capital_protocol"]), "BASE_CAPITAL")
    collection_capital = deepcopy(capital)
    collection_capital.pop("audited_outcome_source_supplements", None)
    collected = Public.assemble(run, collection_capital)
    R.require(existing["calendar_sessions"] == collected["calendar_sessions"]
              and existing["benchmark_daily"] == collected["benchmark_daily"],
              "PUBLIC_OUTCOME_NEUTRAL_MISMATCH")
    manifest = R.parse_response((run / "public-outcome-query-manifest.json").read_bytes())
    all_symbols = {item["symbol"] for day in release["days"] for item in day["ordered_p3"]}
    new_supplement = config.get("same_date_p3_outcome_supplements")
    R.require(isinstance(new_supplement, dict), "P3_OUTCOME_SUPPLEMENT_MISSING")
    supplement_binding = cast(dict[str, Any], new_supplement)
    new_records_path = (R.ROOT / str(supplement_binding["path"])).resolve()
    new_records_value = R.parse_response(new_records_path.read_bytes())
    new_records = cast(list[dict[str, Any]], new_records_value["records"])
    collected_symbols = set(manifest["collected_or_expanded_symbols"])
    R.require({row["ts_code"] for row in new_records} <= collected_symbols,
              "P3_OUTCOME_SUPPLEMENT_SYMBOL_NOT_COLLECTED")
    new_repair_audit = Public._apply_audited_outcome_supplements(
        collected["securities"], Public._raw_dividend_sources(run, manifest),
        {"audited_outcome_source_supplements": supplement_binding})
    R.require(isinstance(new_repair_audit, dict)
              and len(new_repair_audit["applied_records"]) == len(new_records),
              "P3_OUTCOME_SUPPLEMENT_NOT_FULLY_APPLIED")
    old_records: list[dict[str, Any]] = []
    old_supplement = base_capital.get("audited_outcome_source_supplements")
    if isinstance(old_supplement, dict):
        supplement_path = (R.ROOT / str(old_supplement["path"])).resolve()
        R.require(supplement_path.is_relative_to(R.ROOT)
                  and R.file_hash(supplement_path) == old_supplement["file_sha256"],
                  "OUTCOME_SUPPLEMENT_CONFIG_CHANGED")
        supplement_value = R.parse_response(supplement_path.read_bytes())
        old_records = cast(list[dict[str, Any]], supplement_value["records"])
    repaired = []
    securities = {}
    for symbol in sorted(all_symbols):
        if symbol in collected_symbols:
            security = deepcopy(collected["securities"][symbol])
            if symbol in existing["securities"]:
                repaired.extend(_merge_repaired_security(
                    security, existing["securities"][symbol],
                    [row for row in old_records if row["ts_code"] == symbol],
                ))
            securities[symbol] = security
        else:
            securities[symbol] = existing["securities"][symbol]
        required = manifest["required_coverage"][symbol]
        R.require(_fully_covered(securities[symbol], required["start_date"], required["end_date"]),
                  "FINAL_P3_OUTCOME_COVERAGE_INCOMPLETE")
    result = {
        "calendar_sessions": collected["calendar_sessions"],
        "benchmark_daily": collected["benchmark_daily"],
        "securities": securities,
        "source_lineage": {
            "asv3_strategy_used": False,
            "existing_audited_outcome_source_file_sha256": R.file_hash(existing_path),
            "new_public_collection_sha256": R.digest(collected),
            "reused_fully_covered_symbols": manifest["reused_fully_covered_symbols"],
            "collected_or_expanded_symbols": manifest["collected_or_expanded_symbols"],
            "reused_source_bound_outcome_repairs": repaired,
            "same_date_p3_outcome_repairs": new_repair_audit,
            "candidate_membership_changed": False, "agent_calls": 0,
        },
    }
    supplement_identity = str(new_records_value["payload_sha256"])
    R.require(len(supplement_identity) == 64, "P3_OUTCOME_SUPPLEMENT_IDENTITY_INVALID")
    artifact = run / f"combined-public-outcome-source-repaired-{supplement_identity[:12]}.json"
    result["source_lineage"]["immutable_combined_artifact"] = artifact.name
    Returns.save(artifact, result)
    return result


def _protocol(capital: dict[str, Any], count: int, payload: dict[str, Any]) -> dict[str, Any]:
    protocol = Capital.execution_protocol(capital, count)
    protocol["non_implemented_dividend_policy"] = capital["non_implemented_dividend_policy"]
    Returns.apply_outcome_evidence_protocol(protocol, payload, capital)
    return protocol


def _events(day: dict[str, Any], field: str, outcomes: dict[str, Any], capital: dict[str, Any]) -> list[dict[str, Any]]:
    candidates = day[field]
    source_hash = day["team_lead_raw_sha256"] if field == "agent_top10" else day["p3_scope_sha256"]
    # The inherited event engine intentionally caps one transport batch at 30.
    # Events are independent, so chunking a larger P3 scope changes neither its
    # membership nor any calculation; it only satisfies that local batch limit.
    batches = [candidates[index:index + 30] for index in range(0, len(candidates), 30)]
    result = []
    for batch in batches:
        original_ordinals = {item["symbol"]: item["candidate_rank"] for item in batch}
        transport_batch = batch if field == "agent_top10" else [
            {**item, "candidate_rank": rank} for rank, item in enumerate(batch, 1)
        ]
        payload = {
            "periods": [{"as_of": day["day"], "freeze_at": day["freeze_at"],
                         "candidate_output_sha256": source_hash, "candidates": transport_batch}],
            "calendar_sessions": outcomes["calendar_sessions"],
            "benchmark_daily": outcomes["benchmark_daily"],
            "securities": {item["symbol"]: outcomes["securities"][item["symbol"]]
                           for item in transport_batch},
        }
        events = Events.run_study(
            payload, _protocol(capital, len(transport_batch), payload)
        )["events"]
        if field != "agent_top10":
            for event in events:
                event["candidate_rank"] = original_ordinals[event["symbol"]]
        result.extend(events)
    return result


def _value(event: Mapping[str, Any], field: str) -> float:
    value = event.get(field)
    R.require(value is not None, "P3_INCREMENT_EVENT_INCOMPLETE")
    return float(Decimal(str(value)))


def _summary(values: list[float], capital: Mapping[str, Any], seed: int) -> dict[str, Any]:
    return V3._summary(values, seed=seed, bootstrap=capital["research_list_diagnostic"])


def _analyse(release: dict[str, Any], outcomes: dict[str, Any], capital: dict[str, Any]) -> dict[str, Any]:
    sessions = outcomes["calendar_sessions"]
    benchmark = Events._index(outcomes["benchmark_daily"], "000300.SH", "benchmark_daily")
    all_events: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for day in release["days"]:
        all_events[(day["day"], "p3")] = _events(day, "ordered_p3", outcomes, capital)
        all_events[(day["day"], "top10")] = _events(day, "agent_top10", outcomes, capital)
    allowed = {"COMPLETE", "ENTRY_NOT_EXECUTED_CASH"}
    blockers = Counter(event.get("blocker", {}).get("code", event.get("status"))
                       for values in all_events.values() for event in values
                       if event.get("status") not in allowed)
    R.require(not blockers, "P3_INCREMENT_MEASUREMENT_BLOCKED:" + json.dumps(blockers, sort_keys=True))
    rows, security_rows = [], []
    for day in release["days"]:
        index = sessions.index(day["day"])
        top10_symbols = {item["symbol"] for item in day["agent_top10"]}
        for horizon in capital["measurement_horizons_trading_days"]:
            p3 = [event for event in all_events[(day["day"], "p3")] if event["horizon_sessions"] == horizon]
            top10 = [event for event in all_events[(day["day"], "top10")] if event["horizon_sessions"] == horizon]
            remainder = [event for event in p3 if event["symbol"] not in top10_symbols]
            R.require(top10 and remainder and {e["symbol"] for e in top10} <= {e["symbol"] for e in p3},
                      "P3_INCREMENT_GROUP_INVALID")
            p3_mean = sum(_value(event, "net_return") for event in p3) / len(p3)
            top10_mean = sum(_value(event, "net_return") for event in top10) / len(top10)
            remainder_mean = sum(_value(event, "net_return") for event in remainder) / len(remainder)
            planned = sessions[index + horizon + 1]
            common_exit = max([planned, *[event["actual_exit_date"] for event in top10 if event.get("actual_exit_date")]])
            benchmark_return = Events._benchmark_return(benchmark, sessions[index + 1], common_exit)
            funded = Capital.cohort_summary(top10, capital, benchmark_return=benchmark_return,
                                            common_exit=common_exit)
            R.require(funded["status"] == "COMPLETE", "TOP10_FUNDED_COHORT_BLOCKED")
            rows.append({
                "date": day["day"], "horizon": horizon,
                "p3_count": len(p3), "agent_top10_count": len(top10),
                "p3_date_equal_mean_net_return": p3_mean,
                "agent_top10_date_equal_mean_net_return": top10_mean,
                "agent_top10_minus_all_p3": top10_mean - p3_mean,
                "p3_remainder_mean_net_return": remainder_mean,
                "agent_top10_minus_p3_remainder": top10_mean - remainder_mean,
                "top10_funded_net_return": float(Decimal(funded["net_return"])),
                "benchmark_return": float(benchmark_return),
                "top10_funded_net_excess_return": float(Decimal(funded["net_excess_return"])),
                "top10_initial_stock_exposure": float(Decimal(funded["initial_stock_exposure"])),
                "top10_selected_slots": funded["selected_slots"],
                "top10_unselected_cash_slots": funded["unselected_cash_slots"],
                "top10_costs_cny": float(Decimal(funded["costs_total_cny"])),
            })
            for group, events in (("ALL_P3", p3), ("AGENT_TOP10", top10)):
                for event in events:
                    security_rows.append({
                        "date": day["day"], "horizon": horizon, "group": group,
                        "symbol": event["symbol"], "ordinal": event["candidate_rank"],
                        "status": event["status"], "net_return": _value(event, "net_return"),
                        "net_excess_return": _value(event, "net_excess_return"),
                        "costs_cny": float(Decimal(str(event.get("costs_total", "0")))),
                    })
    horizon_summary = {}
    for horizon in capital["measurement_horizons_trading_days"]:
        sample = [row for row in rows if row["horizon"] == horizon]
        block = {}
        fields = (
            "p3_date_equal_mean_net_return", "agent_top10_date_equal_mean_net_return",
            "agent_top10_minus_all_p3", "agent_top10_minus_p3_remainder",
            "top10_funded_net_return", "top10_funded_net_excess_return",
            "top10_initial_stock_exposure",
        )
        for offset, field in enumerate(fields):
            block[field] = _summary([row[field] for row in sample], capital, 20260904 + horizon * 10 + offset)
        block.update({
            "date_count": len(sample),
            "agent_top10_beats_all_p3_rate": sum(row["agent_top10_minus_all_p3"] > 0 for row in sample) / len(sample),
            "top10_funded_beats_CSI300_rate": sum(row["top10_funded_net_excess_return"] > 0 for row in sample) / len(sample),
            "mean_benchmark_return": sum(row["benchmark_return"] for row in sample) / len(sample),
            "total_top10_costs_cny": sum(row["top10_costs_cny"] for row in sample),
            "mean_top10_selected_slots": sum(row["top10_selected_slots"] for row in sample) / len(sample),
        })
        horizon_summary[str(horizon)] = block
    return {
        "schema": RESULT_SCHEMA, "status": "COMPLETE",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "date_count": len(release["days"]),
        "p3_membership_count": sum(len(day["ordered_p3"]) for day in release["days"]),
        "agent_top10_membership_count": sum(len(day["agent_top10"]) for day in release["days"]),
        "funded_primary": "AGENT_TOP10_CNY100000_TEN_EQUAL_SLOTS",
        "all_p3_control": "DATE_EQUAL_MEAN_OF_INDEPENDENT_CNY10000_SECURITY_EVENTS_NOT_PORTFOLIO",
        "p3_event_engine_batch_maximum": 30,
        "p3_event_engine_batching_changes_membership_or_results": False,
        "horizon_summary": horizon_summary, "per_date_rows": rows,
        "per_security_rows": security_rows,
        "same_date_scope_release_sha256": release["release_sha256"],
        "outcome_source_sha256": R.digest(outcomes),
        "model_calls_in_measurement": 0, "top5_arm_run": False,
        "independent_overlapping_cohorts_not_continuous_nav": True,
        "statistical_claim": "restricted_development_diagnostic_not_alpha_proof",
        "formal_purchase_enabled": False,
    }


def _csv(rows: Iterable[dict[str, Any]], fields: list[str]) -> str:
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
    writer.writeheader(); writer.writerows(rows)
    return output.getvalue()


def _save_text(path: Path, value: str) -> None:
    raw = value.encode("utf-8")
    if path.exists():
        R.require(path.read_bytes() == raw, "P3_INCREMENT_REPORT_CHANGED")
    else:
        R._write_new(path, raw)


def _pct(value: Any) -> str:
    return f"{float(value) * 100:.2f}%"


def _markdown(result: Mapping[str, Any]) -> str:
    lines = [
        "# P3 全范围 vs Berkshire Agent Top10：同日增量验证", "",
        "> 零新增模型调用。P3 与 Agent Top10 均来自原已冻结名单；这是20日受限历史诊断，不是Alpha证明。", "",
        "| 持有期 | 全部P3事件均值 | Agent Top10事件均值 | Top10-P3增量 | 增量为正日期 | Top10十槽账户净收益 | 沪深300 | 账户超额 | 初始仓位 |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for horizon, block in result["horizon_summary"].items():
        lines.append(
            f"| {horizon}日 | {_pct(block['p3_date_equal_mean_net_return']['mean'])} | "
            f"{_pct(block['agent_top10_date_equal_mean_net_return']['mean'])} | "
            f"{_pct(block['agent_top10_minus_all_p3']['mean'])} | "
            f"{_pct(block['agent_top10_beats_all_p3_rate'])} | "
            f"{_pct(block['top10_funded_net_return']['mean'])} | "
            f"{_pct(block['mean_benchmark_return'])} | "
            f"{_pct(block['top10_funded_net_excess_return']['mean'])} | "
            f"{_pct(block['top10_initial_stock_exposure']['mean'])} |"
        )
    lines += [
        "", "## 解释边界", "",
        "- Agent增量比较的是每个相同冻结日中，负责人Top10的股票事件均值减去全部P3股票事件均值；两组使用相同T+1开盘、成本、公司行动与持有期。",
        "- 10万元账户只用于Agent Top10：最多10只，每只预留1万元，100股整数手；买不成或名单不足的槽位保留现金。",
        "- 全部P3平均每期约35只，不能伪装成10万元可同时持有的账户，因此只作为选股基线，不报告其账户收益。",
        "- Top5不再作为本次实验臂；既有Top5结果只保留为历史审计，不用于选择本次参数。",
        "- 沪深300仍是价格指数，不含分红；窗口重叠且仅20日，置信区间跨零时不得声称稳定Alpha。",
    ]
    return "\n".join(lines) + "\n"


def measure(config_path: Path) -> dict[str, Any]:
    config = _load_config(config_path)
    base, capital, _ = _resolved_capital(config)
    _, days, _, _ = _p3_days(config, base)
    run = _project_path(str(config["run_root"]), "P3_INCREMENT_RUN")
    release = R.parse_response((run / "same-date-scope-release.json").read_bytes())
    R.require(release.get("release_sha256") == R.digest({key: value for key, value in release.items()
                                                        if key != "release_sha256"})
              and release["days"] == days and release["resolved_top10_capital_sha256"] == R.digest(capital),
              "P3_INCREMENT_RELEASE_CHANGED")
    outcomes = _combined_outcomes(config, run, capital, release)
    result = _analyse(release, outcomes, capital)
    result_path = run / "p3-agent-increment-top10.json"
    if result_path.exists():
        saved = R.parse_response(result_path.read_bytes())
        R.require(saved.get("schema") == RESULT_SCHEMA
                  and isinstance(saved.get("created_at"), str),
                  "P3_INCREMENT_SAVED_RESULT_INVALID")
        result["created_at"] = saved["created_at"]
    Returns.save(result_path, result)
    _save_text(run / "per-date.csv", _csv(result["per_date_rows"], [
        "date", "horizon", "p3_count", "agent_top10_count",
        "p3_date_equal_mean_net_return", "agent_top10_date_equal_mean_net_return",
        "agent_top10_minus_all_p3", "p3_remainder_mean_net_return",
        "agent_top10_minus_p3_remainder", "top10_funded_net_return",
        "benchmark_return", "top10_funded_net_excess_return", "top10_initial_stock_exposure",
        "top10_selected_slots", "top10_unselected_cash_slots", "top10_costs_cny",
    ]))
    _save_text(run / "per-security.csv", _csv(result["per_security_rows"], [
        "date", "horizon", "group", "symbol", "ordinal", "status",
        "net_return", "net_excess_return", "costs_cny",
    ]))
    _save_text(run / "README.md", _markdown(result))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "collect", "measure"))
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    try:
        config = _load_config(args.config)
        if args.action == "prepare":
            result = prepare(args.config)
        elif args.action == "collect":
            result = Public.collect(_project_path(str(config["run_root"]), "P3_INCREMENT_RUN"))
        else:
            result = measure(args.config)
        print(json.dumps({key: value for key, value in result.items()
                          if key not in {"per_date_rows", "per_security_rows"}},
                         ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (R.ContractError, Events.StudyContractError, OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"status": "BLOCKED", "error": str(exc) if isinstance(exc, ValueError)
                          else type(exc).__name__, "agent_calls": 0}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
