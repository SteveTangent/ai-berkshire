#!/usr/bin/env python3
"""One diagnostic Top30 leader ranking plus realistic 5/10/20/30 portfolios.

The formal product remains Berkshire Top10.  This adapter is deliberately
isolated: it reuses immutable masked specialist reports, makes at most one new
Flash team-lead call per frozen date, freezes the resulting diagnostic Top30,
then measures TopK prefixes with the existing raw-price event engine.  It does
not call specialists, add a score, rerank after outcomes, retry, fall back, or
place orders.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, localcontext
import json
from pathlib import Path
from typing import Any, Mapping, Sequence, cast

import a_share_batched_team as B
import a_share_batched_team_public_outcomes as P
import a_share_batched_team_return as Returns
import a_share_candidate_event_study as E
import a_share_flash_host as H
import a_share_research_output as Output
import a_share_top10_research as R
import a_share_top10_return_test as T
from a_share_research_data import load_credentials


CONFIG_SCHEMA = "BerkshireBatchedTeamCapacityDiagnosticConfig.v1"
PLAN_SCHEMA = "BerkshireBatchedTeamCapacityDiagnosticPlan.v1"
FREEZE_SCHEMA = "BerkshireBatchedTop30CapacityFreeze.v1"
RESULT_SCHEMA = "BerkshireBatchedCapacityFundedReturns.v1"


def _save(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    H._save_or_verify(path, value)


def _inside_fork(relative: str, *, kind: str) -> Path:
    path = (R.ROOT / relative).resolve()
    R.require(path.is_relative_to(R.ROOT), kind + "_OUTSIDE_FORK")
    return path


def _load_config(path: Path) -> dict[str, Any]:
    path = path.resolve()
    R.require(path.is_file() and path.is_relative_to(R.ROOT / "config"), "CAPACITY_CONFIG_PATH")
    value = R.parse_response(path.read_bytes())
    R.require(value.get("schema") == CONFIG_SCHEMA and value.get("approved_by") == "user",
              "CAPACITY_CONFIG_NOT_APPROVED")
    counts = value.get("position_counts")
    R.require(counts == sorted(set(counts or [])) == [5, 10, 20, 30], "CAPACITY_POSITION_COUNTS")
    R.require(value.get("selection_modes") == ["ALL_PREFIX", "PRIORITY_ONLY"],
              "CAPACITY_SELECTION_MODES")
    R.require(value.get("diagnostic_top_n") == 30, "CAPACITY_TOP_N")
    agent = value.get("agent", {})
    R.require(agent.get("model") == H.MODEL and agent.get("new_specialist_calls") == 0
              and agent.get("maximum_new_team_lead_calls") == 2
              and agent.get("retries") == 0 and agent.get("fallback") is False,
              "CAPACITY_AGENT_POLICY")
    return value


def _source(config: Mapping[str, Any]) -> tuple[Path, dict[str, Any], dict[str, Any], dict[str, Any]]:
    source_config = cast(Mapping[str, Any], config["source"])
    root = _inside_fork(str(source_config["root"]), kind="CAPACITY_SOURCE")
    plan_path, frozen_path = root / "plan.json", root / "frozen-top10.json"
    R.require(R.file_hash(plan_path) == source_config["plan_sha256"], "CAPACITY_SOURCE_PLAN_CHANGED")
    R.require(R.file_hash(frozen_path) == source_config["frozen_top10_sha256"],
              "CAPACITY_SOURCE_FREEZE_CHANGED")
    plan, _ = B._load_plan(root)
    frozen = R.parse_response(frozen_path.read_bytes())
    R.require(frozen.get("release_sha256") == R.digest(
        {key: value for key, value in frozen.items() if key != "release_sha256"}),
        "CAPACITY_SOURCE_FREEZE_CHANGED")
    capital_path = _inside_fork(str(config["capital_protocol"]), kind="CAPACITY_CAPITAL")
    capital = R.parse_response(capital_path.read_bytes())
    Returns.validate_frozen(frozen, capital)
    dates = list(source_config["dates"])
    R.require(plan.get("selected_dates") == dates
              and [row.get("day") for row in frozen.get("days", [])] == dates,
              "CAPACITY_SOURCE_DATES_CHANGED")
    frozen_by_day = {row["day"]: row for row in frozen["days"]}
    for day in dates:
        binding = source_config["dates"][day]
        merge_path = root / day / "merged-reports.json"
        request_path = root / day / "team-lead-request.json"
        R.require(R.file_hash(merge_path) == binding["merged_reports_sha256"]
                  and R.file_hash(request_path) == binding["team_lead_request_sha256"],
                  "CAPACITY_SOURCE_RESEARCH_CHANGED")
        merge = R.parse_response(merge_path.read_bytes())
        request = R.parse_response(request_path.read_bytes())
        spec = R.parse_response((root / day / "full-input.json").read_bytes())
        R.require(request.get("request_hash") == R.digest(
            {key: value for key, value in request.items() if key != "request_hash"})
            and request.get("batch_merge", {}).get("sha256") == merge.get("merge_sha256")
            and frozen_by_day[day]["team_lead_request_sha256"] == request["request_hash"]
            and frozen_by_day[day]["full_input_sha256"] == R.digest(spec),
            "CAPACITY_SOURCE_RESEARCH_CHANGED")
        bundle = R.parse_response((R.ROOT / spec["data_manifest"]["path"]).read_bytes())
        eligibility = bundle.get("native_eligibility", {})
        R.require(len(spec["comparison_scope"]) >= config["diagnostic_top_n"]
                  and sum(row.get("status") == "PASS_STRICT" for row in eligibility.values())
                  >= config["diagnostic_top_n"], "CAPACITY_SOURCE_TOO_SMALL")
    identity = R.identity()
    R.require(identity["fork_commit"] == frozen["identity"]["fork_commit"],
              "CAPACITY_FORK_IDENTITY_CHANGED")
    return root, plan, frozen, capital


def _diagnostic_request(source_request: Mapping[str, Any], source_merge: Mapping[str, Any],
                        *, source_root: Path, day: str, top_n: int) -> dict[str, Any]:
    request = json.loads(json.dumps(source_request, ensure_ascii=False))
    source_hash = request["request_hash"]
    R.require(source_hash == R.digest({key: value for key, value in request.items()
                                      if key != "request_hash"}),
              "CAPACITY_SOURCE_REQUEST_CHANGED")
    overlay = (
        "一次性容量开发诊断覆盖：正式产品仍只发布前10研究名单，本请求不修改该架构。"
        f"为隔离比较5/10/20/30个实际持仓容量，请在同一证据和同一排序逻辑下输出恰好{top_n}家公司；"
        "WAIT_FOR_CATALYST可以进入排序但必须说明，不能用它补写成买入结论。"
        "不要读取、猜测或提及冻结日后的价格、收益、结果或已知公司身份。排序完成后正式名单仍仅取前10。"
    )
    request["top_n"] = top_n
    request["contract"] = request["contract"] + "\n\n## 一次性容量诊断覆盖\n" + overlay
    request["fork_extension"] = request["fork_extension"].replace(
        "最后最多10家", f"本次容量开发诊断恰好输出{top_n}家"
    ) + " " + overlay
    request["response_format"]["ranking"][0]["reason"] = (
        f"解释排序及等待理由；本容量诊断恰好{top_n}家"
    )
    request["capacity_diagnostic"] = {
        "schema": "BerkshireTeamLeadCapacityOverlay.v1",
        "formal_top10_unchanged": True,
        "diagnostic_top_n": top_n,
        "position_prefixes_to_measure": [5, 10, 20, 30],
        "source_team_lead_request_sha256": source_hash,
        "source_merge_sha256": source_merge["merge_sha256"],
        "source_root_sha256": R.digest({
            "root": str(source_root.relative_to(R.ROOT)), "day": day,
        }),
        "provider_outcome_fields_included": False,
        "formal_purchase_enabled": False,
    }
    request["request_hash"] = R.digest({key: value for key, value in request.items()
                                        if key != "request_hash"})
    return request


def _authorization(config: Mapping[str, Any], specs: Sequence[Mapping[str, Any]],
                   requests: Sequence[Mapping[str, Any]], snapshot: Path) -> dict[str, Any]:
    policy_path = R.ROOT / "config/a_share_top10_execution_policy.json"
    policy = R.parse_response(policy_path.read_bytes())
    R.require(policy.get("approved") is True and policy.get("per_call_user_approval_required") is False
              and policy.get("model_id") == H.MODEL and policy.get("endpoint") == H.ENDPOINT,
              "CAPACITY_STANDING_POLICY_CHANGED")
    maximum = int(config["agent"]["maximum_new_team_lead_calls"])
    prompt, completion = 1_000_000, 16_384
    return {
        "schema": "BerkshireFlashAuthorization.v1",
        "approved": True,
        "approved_by": "user",
        "authorization_record": policy["authorization_record"],
        "standing_policy": {
            "path": str(policy_path.relative_to(R.ROOT)),
            "sha256": R.file_hash(policy_path),
        },
        "model_id": H.MODEL,
        "endpoint": H.ENDPOINT,
        "freeze_times": sorted({str(spec["freeze_at"]) for spec in specs}),
        "input_hashes": sorted({R.digest(spec) for spec in specs}),
        "authorized_roles": [R.LEAD],
        "output_contract": Output.SCHEMA,
        "request_hashes": sorted(request["request_hash"] for request in requests),
        "allow_derived_leader_requests": True,
        "host_code_sha256": R.file_hash(H.__file__),
        "research_code_sha256": R.file_hash(R.__file__),
        "max_requests": maximum,
        "max_input_tokens": maximum * prompt,
        "max_output_tokens": maximum * completion,
        "max_prompt_tokens": prompt,
        "max_completion_tokens": completion,
        "max_tool_rounds": 0,
        "response_timeout_seconds": 300,
        "max_cost_usd": None,
        "cost_ceiling_removed_by_user": True,
        "workers": min(2, int(config["agent"]["maximum_concurrency"])),
        "retries": 0,
        "fallback": False,
        "display_normalization": {
            "policy": Output.NORMALIZATION_POLICY,
            "source_output_snapshot": str(snapshot.relative_to(R.ROOT)),
            "source_output_hash": R.file_hash(snapshot),
            "normalizer_hash": R.file_hash(Output.__file__),
        },
    }


def prepare(config_path: Path) -> dict[str, Any]:
    config = _load_config(config_path)
    source_root, source_plan, source_frozen, _ = _source(config)
    run = _inside_fork(str(config["run_root"]), kind="CAPACITY_RUN")
    R.require(run.is_relative_to(R.ROOT / "local") and not run.exists(),
              "CAPACITY_RUN_ALREADY_EXISTS")
    run.mkdir(parents=True, mode=0o700)
    source_snapshot = source_root / "executed-code-lead/a_share_research_output.py"
    snapshot = run / "executed-code-lead/a_share_research_output.py"
    _save(snapshot, source_snapshot.read_bytes())
    requests, specs, days = [], [], []
    for day in source_plan["selected_dates"]:
        source_day = source_root / day
        spec = R.parse_response((source_day / "full-input.json").read_bytes())
        merge = R.parse_response((source_day / "merged-reports.json").read_bytes())
        source_request = R.parse_response((source_day / "team-lead-request.json").read_bytes())
        request = _diagnostic_request(
            source_request, merge, source_root=source_root, day=day,
            top_n=int(config["diagnostic_top_n"]),
        )
        H.check_prompt_identity(spec, H.compact_prompt(request))
        _save(run / day / "full-input.json", spec)
        _save(run / day / "merged-reports.json", merge)
        _save(run / day / "team-lead-request.json", request)
        specs.append(spec)
        requests.append(request)
        days.append({
            "day": day,
            "freeze_at": spec["freeze_at"],
            "comparison_scope_count": len(spec["comparison_scope"]),
            "full_input_sha256": R.digest(spec),
            "source_merge_file_sha256": R.file_hash(source_day / "merged-reports.json"),
            "source_request_file_sha256": R.file_hash(source_day / "team-lead-request.json"),
            "diagnostic_request_sha256": request["request_hash"],
            "provider_outcome_fields_included": False,
        })
    auth = _authorization(config, specs, requests, snapshot)
    _save(run / "authorization.json", auth)
    plan = {
        "schema": PLAN_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "config_path": str(config_path.resolve().relative_to(R.ROOT)),
        "config_sha256": R.file_hash(config_path),
        "source_root": str(source_root.relative_to(R.ROOT)),
        "source_plan_file_sha256": R.file_hash(source_root / "plan.json"),
        "source_frozen_top10_file_sha256": R.file_hash(source_root / "frozen-top10.json"),
        "source_frozen_top10_release_sha256": source_frozen["release_sha256"],
        "selected_dates": list(source_plan["selected_dates"]),
        "diagnostic_top_n": config["diagnostic_top_n"],
        "position_counts": config["position_counts"],
        "selection_modes": config["selection_modes"],
        "days": days,
        "authorization_sha256": R.digest(auth),
        "capacity_adapter_sha256": R.file_hash(__file__),
        "identity": R.identity(),
        "new_specialist_calls": 0,
        "maximum_new_team_lead_calls": len(days),
        "provider_prompt_outcome_fields_included": False,
        "outcome_informed_development_diagnostic": True,
        "formal_architecture_top10_unchanged": True,
        "formal_purchase_enabled": False,
    }
    _save(run / "plan.json", plan)
    return {"status": "PREPARED", "dates": len(days), "new_model_calls": 0,
            "diagnostic_top_n": config["diagnostic_top_n"]}


def _load_plan(config_path: Path) -> tuple[dict[str, Any], dict[str, Any], Path, dict[str, Any]]:
    config = _load_config(config_path)
    run = _inside_fork(str(config["run_root"]), kind="CAPACITY_RUN")
    plan = R.parse_response((run / "plan.json").read_bytes())
    auth = R.parse_response((run / "authorization.json").read_bytes())
    R.require(plan.get("schema") == PLAN_SCHEMA
              and plan.get("config_sha256") == R.file_hash(config_path)
              and plan.get("capacity_adapter_sha256") == R.file_hash(__file__)
              and plan.get("authorization_sha256") == R.digest(auth),
              "CAPACITY_PLAN_CHANGED")
    source_root, _, source_frozen, _ = _source(config)
    R.require(plan["source_plan_file_sha256"] == R.file_hash(source_root / "plan.json")
              and plan["source_frozen_top10_file_sha256"] == R.file_hash(source_root / "frozen-top10.json")
              and plan["source_frozen_top10_release_sha256"] == source_frozen["release_sha256"],
              "CAPACITY_SOURCE_CHANGED_AFTER_PREPARE")
    return plan, auth, run, config


def run_leads(config_path: Path, credential_file: Path) -> dict[str, Any]:
    plan, auth, run, _ = _load_plan(config_path)
    values = load_credentials(credential_file, ("DEEPSEEK_API_KEY",))
    R.require(bool(values["DEEPSEEK_API_KEY"]), "MODEL_CREDENTIAL_MISSING")
    results = []
    for day in plan["selected_dates"]:
        results.append(B._dispatch_lead(
            run, day, auth, values["DEEPSEEK_API_KEY"], run / "reservations"
        ))
    return {"status": "COMPLETE", "leaders": results,
            "new_model_calls": sum(row["new_requests"] for row in results)}


def _validated_freeze(value: Mapping[str, Any], config: Mapping[str, Any]) -> list[dict[str, Any]]:
    R.require(value.get("schema") == FREEZE_SCHEMA, "CAPACITY_FREEZE_SCHEMA")
    R.require(value.get("release_sha256") == R.digest(
        {key: item for key, item in value.items() if key != "release_sha256"}),
        "CAPACITY_FREEZE_CHANGED")
    R.require(value.get("formal_architecture_top10_unchanged") is True
              and value.get("formal_purchase_enabled") is False
              and value.get("provider_prompt_outcome_fields_included") is False,
              "CAPACITY_FREEZE_IDENTITY")
    raw_days = value.get("days")
    R.require(isinstance(raw_days, list), "CAPACITY_FREEZE_DATES")
    days = cast(list[dict[str, Any]], raw_days)
    R.require([row.get("day") for row in days] == list(config["source"]["dates"]),
              "CAPACITY_FREEZE_DATES")
    for day in days:
        raw_ranking = day.get("ordered_top30")
        R.require(isinstance(raw_ranking, list) and len(raw_ranking) == config["diagnostic_top_n"],
                  "CAPACITY_FREEZE_RANKING_SIZE")
        ranking = cast(list[dict[str, Any]], raw_ranking)
        for rank, item in enumerate(ranking, 1):
            R.require(item.get("rank") == rank and item.get("symbol") == item.get("name")
                      and item.get("status") in {"PRIORITY_RESEARCH", "WAIT_FOR_CATALYST"},
                      "CAPACITY_FREEZE_RANKING_CHANGED")
    return days


def freeze(config_path: Path) -> dict[str, Any]:
    plan, _, run, config = _load_plan(config_path)
    days = []
    for day in plan["selected_dates"]:
        day_root = run / day
        spec = R.parse_response((day_root / "full-input.json").read_bytes())
        request = R.parse_response((day_root / "team-lead-request.json").read_bytes())
        raw_path = day_root / "team-lead.raw"
        audit = R.parse_response((day_root / "team-lead.audit.json").read_bytes())
        R.require(audit.get("valid") is True and audit.get("raw_sha256") == R.file_hash(raw_path),
                  "CAPACITY_LEADER_NOT_VALIDATED")
        response_path = raw_path
        if audit.get("normalized_response_sha256"):
            response_path = B._leader_normalized_response_path(day_root, audit)
            R.require(R.file_hash(response_path) == audit["normalized_response_sha256"],
                      "CAPACITY_NORMALIZED_RESPONSE_CHANGED")
        response = R.parse_response(response_path.read_bytes())
        R.validate_response(response, request)
        R.require(len(response["ranking"]) == config["diagnostic_top_n"],
                  "CAPACITY_LEADER_DID_NOT_RETURN_TOP30")
        bundle = R.parse_response((R.ROOT / spec["data_manifest"]["path"]).read_bytes())
        ranking = []
        for rank, row in enumerate(response["ranking"], 1):
            identity = bundle["coverage_rows"][row["company_id"]]
            R.require("{{" not in row["reason"] and "}}" not in row["reason"],
                      "CAPACITY_UNRESOLVED_DISPLAY_REFERENCE")
            ranking.append({
                "rank": rank,
                "company_id": row["company_id"],
                "symbol": identity["symbol"],
                "name": identity["symbol"],
                "status": row["status"],
                "reason": row["reason"],
            })
        days.append({
            "day": day,
            "freeze_at": spec["freeze_at"],
            "active_scope_count": len(spec["comparison_scope"]),
            "full_input_sha256": R.digest(spec),
            "team_lead_request_sha256": request["request_hash"],
            "team_lead_raw_sha256": R.file_hash(raw_path),
            "team_lead_response_sha256": R.file_hash(response_path),
            "ordered_top30": ranking,
            "formal_top10": ranking[:10],
        })
    release = {
        "schema": FREEZE_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "architecture_id": R.ARCHITECTURE_ID,
        "model_id": H.MODEL,
        "days": days,
        "formal_architecture_top10_unchanged": True,
        "provider_prompt_outcome_fields_included": False,
        "ranking_frozen_before_capacity_measurement": True,
        "outcome_informed_development_diagnostic": True,
        "independent_alpha_claim_allowed": False,
        "formal_purchase_enabled": False,
        "identity": R.identity(),
    }
    release["release_sha256"] = R.digest(release)
    _save(run / "frozen-top30-capacity.json", release)
    return {"status": "FROZEN", "dates": len(days),
            "ranking_counts": {row["day"]: len(row["ordered_top30"]) for row in days}}


def _public_queries(days: Sequence[Mapping[str, Any]], capital: Mapping[str, Any],
                    sessions: Sequence[str]) -> list[dict[str, Any]]:
    horizon = int(max(capital["measurement_horizons_trading_days"]))
    delay = int(capital["maximum_exit_delay_trading_days"])
    windows: dict[str, tuple[str, str]] = {}
    for day in days:
        signal = str(day["day"])
        R.require(signal in sessions, "CAPACITY_FREEZE_NOT_TRADING_SESSION")
        index = int(sessions.index(signal))
        R.require(index >= 8 and index + horizon + 1 + delay < len(sessions),
                  "CAPACITY_OUTCOME_CALENDAR_INCOMPLETE")
        start, end = sessions[index - 8], sessions[index + horizon + 1 + delay]
        for item in day["ordered_top30"]:
            symbol = item["symbol"]
            prior = windows.get(symbol)
            windows[symbol] = (start, end) if prior is None else (min(prior[0], start), max(prior[1], end))
    queries = []
    for symbol in sorted(windows):
        start, end = windows[symbol]
        provider_code = P._code(symbol)
        queries.append({
            "kind": "unadjusted_history", "ts_code": symbol, "provider_code": provider_code,
            "start_date": start, "end_date": end, "fields": P.HISTORY_FIELDS, "adjustflag": "3",
        })
        for year in range(int(start[:4]), int(end[:4]) + 1):
            queries.append({
                "kind": "implemented_dividends", "ts_code": symbol, "provider_code": provider_code,
                "year": str(year), "year_type": "operate",
            })
    R.require(len({R.digest(query) for query in queries}) == len(queries),
              "CAPACITY_DUPLICATE_PUBLIC_QUERY")
    return queries


def prepare_outcomes(config_path: Path) -> dict[str, Any]:
    _, _, run, config = _load_plan(config_path)
    frozen_path = run / "frozen-top30-capacity.json"
    frozen = R.parse_response(frozen_path.read_bytes())
    days = _validated_freeze(frozen, config)
    capital_path = _inside_fork(str(config["capital_protocol"]), kind="CAPACITY_CAPITAL")
    capital = R.parse_response(capital_path.read_bytes())
    neutral, _ = Returns.load_neutral_calendar(capital, R.ROOT.parent.parent)
    queries = _public_queries(days, capital, neutral["calendar_sessions"])
    manifest = {
        "schema": "BerkshireBatchedCapacityPublicOutcomeQueries.v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "frozen_capacity_release_sha256": frozen["release_sha256"],
        "capital_protocol_sha256": R.digest(capital),
        "source_id": P.SOURCE_ID,
        "source_url": P.SOURCE_URL,
        "credential_required": False,
        "queries": queries,
        "query_count": len(queries),
        "queries_sha256": R.digest(queries),
        "unique_security_count": len({query["ts_code"] for query in queries}),
        "raw_rows_saved_before_normalization": True,
        "ranking_frozen_before_query_plan": True,
        "provider_prompt_outcome_fields_included": False,
        "outcome_informed_development_diagnostic": True,
        "automatic_retry_allowed": False,
        "fallback_model_allowed": False,
        "model_calls": 0,
        "formal_purchase_enabled": False,
    }
    path = run / "public-outcome-query-manifest.json"
    if path.exists():
        saved = R.parse_response(path.read_bytes())
        for key, value in manifest.items():
            if key != "created_at":
                R.require(saved.get(key) == value, "CAPACITY_PUBLIC_MANIFEST_CHANGED")
        return saved
    _save(path, manifest)
    return manifest


def _slot_budget(total: Decimal, count: int) -> Decimal:
    R.require(total.is_finite() and total > 0 and count in {5, 10, 20, 30},
              "CAPACITY_INVALID_SLOT_BUDGET")
    return (total / Decimal(count)).quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def _selected(prefix: Sequence[Mapping[str, Any]], mode: str) -> list[dict[str, Any]]:
    R.require(mode in {"ALL_PREFIX", "PRIORITY_ONLY"}, "CAPACITY_SELECTION_MODE")
    rows = list(prefix) if mode == "ALL_PREFIX" else [
        item for item in prefix if item["status"] == "PRIORITY_RESEARCH"
    ]
    return [{"symbol": item["symbol"], "name": item["name"],
             "candidate_rank": item["rank"]} for item in rows]


def _protocol(capital: Mapping[str, Any], *, count: int, selected_count: int) -> dict[str, Any]:
    rules = T.execution_protocol(capital, max(1, selected_count))
    rules["expected_candidates_per_period"] = selected_count
    rules["event_notional_cny"] = str(_slot_budget(Decimal(capital["initial_capital_cny"]), count))
    rules["non_implemented_dividend_policy"] = capital["non_implemented_dividend_policy"]
    return rules


def _cohort(events: list[dict[str, Any]], capital: Mapping[str, Any], *, count: int,
            benchmark_return: Decimal, common_exit: str) -> dict[str, Any]:
    dynamic_capital = dict(capital)
    dynamic_capital["maximum_positions"] = count
    summary = T.cohort_summary(events, dynamic_capital,
                               benchmark_return=benchmark_return, common_exit=common_exit)
    total = Decimal(capital["initial_capital_cny"])
    turnover = sum((Decimal(event.get("buy_notional", "0"))
                    + Decimal(event.get("sell_notional", "0")) for event in events), Decimal(0))
    summary.update({
        "position_count_limit": count,
        "slot_budget_cny": str(_slot_budget(total, count)),
        "slot_rounding_residual_cash_cny": str(total - _slot_budget(total, count) * count),
        "executed_position_count": sum(event.get("status") == "COMPLETE" for event in events),
        "unfilled_entry_count": sum(event.get("status") == "ENTRY_NOT_EXECUTED_CASH" for event in events),
        "blocked_event_count": sum(event.get("status") not in {"COMPLETE", "ENTRY_NOT_EXECUTED_CASH"}
                                   for event in events),
        "round_trip_turnover": str(turnover / total),
    })
    return summary


def _aggregate(rows: Sequence[Mapping[str, Any]], config: Mapping[str, Any]) -> list[dict[str, Any]]:
    result = []
    with localcontext() as context:
        context.prec = 34
        for count in config["position_counts"]:
            for mode in config["selection_modes"]:
                for horizon in config["execution"]["horizons_trading_days"]:
                    sample = [row for row in rows if row["position_count_limit"] == count
                              and row["selection_mode"] == mode and row["horizon"] == horizon]
                    if len(sample) != len(config["source"]["dates"]) or any(
                            row["status"] != "COMPLETE" for row in sample):
                        result.append({"position_count_limit": count, "selection_mode": mode,
                                       "horizon": horizon, "status": "BLOCKED"})
                        continue
                    fields = ("net_return", "gross_return", "benchmark_return", "net_excess_return",
                              "initial_stock_exposure", "round_trip_turnover")
                    aggregate = {
                        "position_count_limit": count,
                        "selection_mode": mode,
                        "horizon": horizon,
                        "status": "COMPLETE",
                        "date_count": len(sample),
                    }
                    for field in fields:
                        aggregate["date_equal_mean_" + field] = str(
                            sum((Decimal(row[field]) for row in sample), Decimal(0)) / len(sample)
                        )
                    aggregate["combined_net_profit_cny"] = str(sum(
                        (Decimal(row["net_profit_cny"]) for row in sample), Decimal(0)
                    ))
                    aggregate["combined_costs_cny"] = str(sum(
                        (Decimal(row["costs_total_cny"]) for row in sample), Decimal(0)
                    ))
                    aggregate["combined_unfilled_entries"] = sum(
                        int(row["unfilled_entry_count"]) for row in sample
                    )
                    result.append(aggregate)
    return result


def measure(config_path: Path) -> dict[str, Any]:
    _, _, run, config = _load_plan(config_path)
    frozen = R.parse_response((run / "frozen-top30-capacity.json").read_bytes())
    days = _validated_freeze(frozen, config)
    capital_path = _inside_fork(str(config["capital_protocol"]), kind="CAPACITY_CAPITAL")
    capital = R.parse_response(capital_path.read_bytes())
    outcomes = P.assemble(run, capital)
    sessions = outcomes["calendar_sessions"]
    benchmark = E._index(outcomes["benchmark_daily"], "000300.SH", "benchmark_daily")
    groups: dict[tuple[str, int, str], list[dict[str, Any]]] = {}
    for day in days:
        for count in config["position_counts"]:
            prefix = day["ordered_top30"][:count]
            for mode in config["selection_modes"]:
                selected = _selected(prefix, mode)
                if not selected:
                    groups[(day["day"], count, mode)] = []
                    continue
                payload = {
                    "periods": [{
                        "as_of": day["day"], "freeze_at": day["freeze_at"],
                        "candidate_output_sha256": day["team_lead_raw_sha256"],
                        "candidates": selected,
                    }],
                    "calendar_sessions": sessions,
                    "benchmark_daily": outcomes["benchmark_daily"],
                    "securities": {item["symbol"]: outcomes["securities"][item["symbol"]]
                                   for item in selected},
                }
                groups[(day["day"], count, mode)] = E.run_study(
                    payload, _protocol(capital, count=count, selected_count=len(selected))
                )["events"]
    rows = []
    for day in days:
        index = sessions.index(day["day"])
        for horizon in config["execution"]["horizons_trading_days"]:
            entry, planned_exit = sessions[index + 1], sessions[index + horizon + 1]
            scoped = {
                (count, mode): [event for event in groups[(day["day"], count, mode)]
                                if event["horizon_sessions"] == horizon]
                for count in config["position_counts"] for mode in config["selection_modes"]
            }
            common_exit = max([planned_exit, *[
                event["actual_exit_date"] for events in scoped.values() for event in events
                if event.get("actual_exit_date")
            ]])
            benchmark_return = E._benchmark_return(benchmark, entry, common_exit)
            for (count, mode), events in scoped.items():
                prefix = day["ordered_top30"][:count]
                summary = _cohort(events, capital, count=count,
                                  benchmark_return=benchmark_return, common_exit=common_exit)
                rows.append({
                    "date": day["day"], "horizon": horizon, "entry": entry,
                    "planned_exit": planned_exit, "selection_mode": mode,
                    "prefix_count": count,
                    "priority_count_in_prefix": sum(item["status"] == "PRIORITY_RESEARCH"
                                                    for item in prefix),
                    **summary,
                })
    blockers = Counter(event["blocker"]["code"] for row in rows for event in row["events"]
                       if event.get("blocker"))
    result = {
        "schema": RESULT_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "BLOCKED" if blockers else "COMPLETE",
        "rows": rows,
        "horizon_aggregates": _aggregate(rows, config),
        "blocked_event_reason_counts": dict(sorted(blockers.items())),
        "frozen_capacity_release_sha256": frozen["release_sha256"],
        "capital_protocol_file_sha256": R.file_hash(capital_path),
        "outcome_source_sha256": R.digest(outcomes),
        "agent_calls_in_measurement": 0,
        "candidate_membership_modified_after_freeze": False,
        "independent_cohorts_not_continuous_nav": True,
        "outcome_informed_development_diagnostic": True,
        "independent_alpha_claim_allowed": False,
        "formal_architecture_top10_unchanged": True,
        "formal_purchase_enabled": False,
    }
    _save(run / "public-outcome-source.json", outcomes)
    _save(run / "capacity-funded-returns.json", result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=(
        "prepare", "run-leads", "freeze", "prepare-outcomes", "collect-outcomes", "measure",
    ))
    parser.add_argument("--config", type=Path,
                        default=R.ROOT / "config/a_share_batched_team_capacity_diagnostic.json")
    parser.add_argument("--credential-file", type=Path,
                        default=R.ROOT.parent.parent / "config/api-keys.env")
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            result = prepare(args.config.resolve())
        elif args.action == "run-leads":
            result = run_leads(args.config.resolve(), args.credential_file.resolve())
        elif args.action == "freeze":
            result = freeze(args.config.resolve())
        elif args.action == "prepare-outcomes":
            result = prepare_outcomes(args.config.resolve())
        elif args.action == "collect-outcomes":
            _, _, run, _ = _load_plan(args.config.resolve())
            result = P.collect(run)
        else:
            result = measure(args.config.resolve())
        print(json.dumps({key: value for key, value in result.items() if key != "rows"},
                         ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if result.get("status") not in {"BLOCKED", "PAUSED"} else 2
    except (R.ContractError, E.StudyContractError, OSError, ValueError, KeyError) as exc:
        code = str(exc) if isinstance(exc, (R.ContractError, E.StudyContractError, ValueError)) else type(exc).__name__
        print(json.dumps({"status": "PAUSED", "error": code, "automatic_retry": False,
                          "fallback": False}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
