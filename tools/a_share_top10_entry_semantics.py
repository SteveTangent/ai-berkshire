#!/usr/bin/env python3
"""Freeze research priority and paper-entry posture as separate decisions.

This is an isolated Berkshire team-lead adapter.  It reuses immutable masked
specialist reports, sends no outcome data, and makes at most one new Flash
team-lead call per frozen date.  It does not add a score, a new agent, a
fallback model, an automatic retry, a position size, or a real order.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from typing import Any, Mapping, Sequence, cast
import urllib.request

import a_share_batched_team as B
import a_share_flash_host as H
import a_share_research_output as Output
import a_share_top10_research as R
from a_share_research_data import NoRedirect, load_credentials


CONFIG_SCHEMA = "BerkshireTop10EntrySemanticsConfig.v1"
PLAN_SCHEMA = "BerkshireTop10EntrySemanticsPlan.v1"
RESPONSE_SCHEMA = "BerkshireTop10EntrySemanticsResponse.v1"
FREEZE_SCHEMA = "BerkshireTop10EntrySemanticsFreeze.v1"
RESEARCH_STATUSES = frozenset(("PRIORITY_RESEARCH", "WAIT_FOR_CATALYST"))
ENTRY_POSTURES = frozenset(("BUILD_READY", "WAIT_FOR_TRIGGER", "AVOID_THIS_CYCLE"))


def _save(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    H._save_or_verify(path, value)


def _inside_fork(relative: str, *, kind: str) -> Path:
    path = (R.ROOT / relative).resolve()
    R.require(path.is_relative_to(R.ROOT), kind + "_OUTSIDE_FORK")
    return path


def _load_config(path: Path) -> dict[str, Any]:
    path = path.resolve()
    R.require(path.is_file() and path.is_relative_to(R.ROOT / "config"), "ENTRY_CONFIG_PATH")
    value = R.parse_response(path.read_bytes())
    R.require(value.get("schema") == CONFIG_SCHEMA and value.get("approved_by") == "user",
              "ENTRY_CONFIG_NOT_APPROVED")
    R.require(value.get("top_n") == 10, "ENTRY_TOP10_REQUIRED")
    R.require(value.get("arms") == ["RESEARCH_TOP10_EVENT", "BUILD_READY_TOP10"],
              "ENTRY_ARMS_CHANGED")
    agent = value.get("agent", {})
    R.require(agent.get("model") == H.MODEL and agent.get("new_specialist_calls") == 0
              and agent.get("maximum_new_team_lead_calls") == 2
              and agent.get("maximum_concurrency") <= 2
              and agent.get("retries") == 0 and agent.get("fallback") is False,
              "ENTRY_AGENT_POLICY")
    return value


def _source(config: Mapping[str, Any]) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    binding = cast(Mapping[str, Any], config["source"])
    root = _inside_fork(str(binding["root"]), kind="ENTRY_SOURCE")
    plan_path, frozen_path = root / "plan.json", root / "frozen-top10.json"
    R.require(R.file_hash(plan_path) == binding["plan_sha256"], "ENTRY_SOURCE_PLAN_CHANGED")
    R.require(R.file_hash(frozen_path) == binding["frozen_top10_sha256"],
              "ENTRY_SOURCE_FREEZE_CHANGED")
    plan, _ = B._load_plan(root)
    frozen = R.parse_response(frozen_path.read_bytes())
    R.require(frozen.get("release_sha256") == R.digest(
        {key: value for key, value in frozen.items() if key != "release_sha256"}),
        "ENTRY_SOURCE_FREEZE_CHANGED")
    dates = list(binding["dates"])
    R.require(plan.get("selected_dates") == dates
              and [row.get("day") for row in frozen.get("days", [])] == dates,
              "ENTRY_SOURCE_DATES_CHANGED")
    frozen_by_day = {row["day"]: row for row in frozen["days"]}
    for day in dates:
        day_binding = binding["dates"][day]
        merge_path = root / day / "merged-reports.json"
        request_path = root / day / "team-lead-request.json"
        R.require(R.file_hash(merge_path) == day_binding["merged_reports_sha256"]
                  and R.file_hash(request_path) == day_binding["team_lead_request_sha256"],
                  "ENTRY_SOURCE_RESEARCH_CHANGED")
        merge = R.parse_response(merge_path.read_bytes())
        request = R.parse_response(request_path.read_bytes())
        spec = R.parse_response((root / day / "full-input.json").read_bytes())
        R.require(request.get("request_hash") == R.digest(
            {key: value for key, value in request.items() if key != "request_hash"})
            and request.get("batch_merge", {}).get("sha256") == merge.get("merge_sha256")
            and request.get("response_schema") == Output.SCHEMA
            and request.get("top_n") == 10
            and frozen_by_day[day]["team_lead_request_sha256"] == request["request_hash"]
            and frozen_by_day[day]["full_input_sha256"] == R.digest(spec),
            "ENTRY_SOURCE_RESEARCH_CHANGED")
    identity = R.identity()
    R.require(identity["fork_commit"] == frozen["identity"]["fork_commit"],
              "ENTRY_FORK_IDENTITY_CHANGED")
    return root, plan, frozen


def _entry_request(source_request: Mapping[str, Any], *, source_file_sha256: str) -> dict[str, Any]:
    request = cast(dict[str, Any], copy.deepcopy(source_request))
    source_hash = request["request_hash"]
    R.require(source_hash == R.digest({key: value for key, value in request.items()
                                      if key != "request_hash"}),
              "ENTRY_SOURCE_REQUEST_CHANGED")
    overlay = (
        "研究优先级与纸面建仓资格是两个独立判断。research_status只表示研究名单中的优先级，"
        "不等于买入；paper_entry_posture只用于下一合法开盘的独立模拟事件，不是订单、仓位或投资建议。"
        "companies数组必须逐一覆盖comparison_scope中的全部公司，包括未进入ranking的公司；"
        "不得只返回入选公司。ranking中的每个入选公司必须同时给出两者："
        "BUILD_READY表示冻结证据已足以进入纸面建仓臂；"
        "WAIT_FOR_TRIGGER表示仍需一个可观察、可核验且不含确切日期的触发条件；"
        "AVOID_THIS_CYCLE表示本轮不进入纸面建仓臂。WAIT_FOR_CATALYST不得标为BUILD_READY。"
        "只有WAIT_FOR_TRIGGER填写entry_trigger，其他两类必须为null。不得读取、猜测或提及冻结日后的"
        "价格、收益、结果、股票身份或确切日历日期。最多10家，不足不补。"
    )
    request["contract"] += "\n\n## 研究名单与纸面建仓语义分离\n" + overlay
    request["fork_extension"] += " " + overlay
    request["response_schema"] = RESPONSE_SCHEMA
    request["response_format"]["schema"] = RESPONSE_SCHEMA
    request["response_format"]["ranking"] = [{
        "company_id": "SELECTED_COMPANY",
        "research_status": "PRIORITY_RESEARCH or WAIT_FOR_CATALYST",
        "paper_entry_posture": "BUILD_READY or WAIT_FOR_TRIGGER or AVOID_THIS_CYCLE",
        "entry_trigger": "non-empty observable trigger only for WAIT_FOR_TRIGGER; otherwise null",
        "reason": "同时解释研究排序和纸面建仓资格；不得引用未来结果",
    }]
    request["entry_semantics"] = {
        "schema": "BerkshireTop10EntrySemanticsContract.v1",
        "source_team_lead_request_sha256": source_hash,
        "source_team_lead_request_file_sha256": source_file_sha256,
        "research_arm": "all returned Top10 rows in immutable order",
        "paper_entry_arm": "BUILD_READY rows only; other slots remain cash without replacement",
        "companies_array_coverage": "every comparison_scope company exactly once, including non-ranked companies",
        "entry_timing": "earliest legal T+1 open in the later measurement stage",
        "provider_outcome_fields_included": False,
        "formal_purchase_enabled": False,
    }
    request["request_hash"] = R.digest({key: value for key, value in request.items()
                                        if key != "request_hash"})
    return request


def _reference_request(request: Mapping[str, Any]) -> dict[str, Any]:
    projected = cast(dict[str, Any], copy.deepcopy(request))
    projected["response_schema"] = Output.SCHEMA
    projected["response_format"]["schema"] = Output.SCHEMA
    projected["response_format"]["ranking"] = [{
        "company_id": "SELECTED_COMPANY",
        "status": "PRIORITY_RESEARCH or WAIT_FOR_CATALYST",
        "reason": "解释排序及等待理由；不超过top_n，可为空",
    }]
    return projected


def _entry_shape(value: Mapping[str, Any], request: Mapping[str, Any]) -> None:
    names = "schema role request_hash model_id companies ranking"
    if request.get("pending_exemptions"):
        names += " exemption_reviews"
    R.keys(value, names, "ENTRY_RESPONSE_SHAPE")
    R.require(value["schema"] == RESPONSE_SCHEMA and value["role"] == R.LEAD
              and value["request_hash"] == request["request_hash"]
              and value["model_id"] == request["model_id"],
              "ENTRY_RESPONSE_IDENTITY")
    ranking = value["ranking"]
    R.require(isinstance(ranking, list) and len(ranking) <= request["top_n"],
              "ENTRY_RANKING_SIZE")
    ids: list[str] = []
    for item in ranking:
        R.keys(item, "company_id research_status paper_entry_posture entry_trigger reason",
               "ENTRY_RANKING_SHAPE")
        R.require(item["company_id"] in request["comparison_scope"]
                  and item["research_status"] in RESEARCH_STATUSES
                  and item["paper_entry_posture"] in ENTRY_POSTURES
                  and R.nonempty(item["reason"]),
                  "ENTRY_RANKING_VALUE")
        posture, trigger = item["paper_entry_posture"], item["entry_trigger"]
        if posture == "WAIT_FOR_TRIGGER":
            R.require(R.nonempty(trigger), "ENTRY_TRIGGER_REQUIRED")
        else:
            R.require(trigger is None, "ENTRY_TRIGGER_MUST_BE_NULL")
        R.require(not (item["research_status"] == "WAIT_FOR_CATALYST"
                       and posture == "BUILD_READY"),
                  "WAIT_RESEARCH_CANNOT_BUILD")
        ids.append(item["company_id"])
    R.require(len(ids) == len(set(ids)), "ENTRY_RANKING_DUPLICATE")


def _reference_response(value: Mapping[str, Any]) -> dict[str, Any]:
    result = {
        "schema": Output.SCHEMA,
        "role": value["role"],
        "request_hash": value["request_hash"],
        "model_id": value["model_id"],
        "companies": copy.deepcopy(value["companies"]),
        "ranking": [{
            "company_id": item["company_id"],
            "status": item["research_status"],
            "reason": item["reason"],
        } for item in value["ranking"]],
    }
    if "exemption_reviews" in value:
        result["exemption_reviews"] = copy.deepcopy(value["exemption_reviews"])
    return result


def validate_entry_response(value: Mapping[str, Any], request: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Reuse the existing financial validator after a lossless semantic projection."""
    _entry_shape(value, request)
    reference_request = _reference_request(request)
    reference = _reference_response(value)
    normalized_reference, raw_changes = Output.normalize_response(
        reference, reference_request, Output.ledger(reference_request)
    )
    R.validate_response(normalized_reference, reference_request)
    normalized = cast(dict[str, Any], copy.deepcopy(value))
    normalized["companies"] = normalized_reference["companies"]
    for item, checked in zip(normalized["ranking"], normalized_reference["ranking"], strict=True):
        R.require(item["company_id"] == checked["company_id"], "ENTRY_PROJECTION_ORDER_CHANGED")
        item["reason"] = checked["reason"]
    if "exemption_reviews" in normalized_reference:
        normalized["exemption_reviews"] = normalized_reference["exemption_reviews"]
    _entry_shape(normalized, request)
    changes = cast(list[dict[str, Any]], raw_changes)
    return normalized, changes


def _authorization(config: Mapping[str, Any], specs: Sequence[Mapping[str, Any]],
                   requests: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    policy_path = R.ROOT / "config/a_share_top10_execution_policy.json"
    policy = R.parse_response(policy_path.read_bytes())
    R.require(policy.get("approved") is True and policy.get("per_call_user_approval_required") is False
              and policy.get("model_id") == H.MODEL and policy.get("endpoint") == H.ENDPOINT,
              "ENTRY_STANDING_POLICY_CHANGED")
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
        "output_contract": RESPONSE_SCHEMA,
        "request_hashes": sorted(request["request_hash"] for request in requests),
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
    }


def prepare(config_path: Path) -> dict[str, Any]:
    config = _load_config(config_path)
    source_root, source_plan, source_frozen = _source(config)
    run = _inside_fork(str(config["run_root"]), kind="ENTRY_RUN")
    R.require(run.is_relative_to(R.ROOT / "local") and not run.exists(),
              "ENTRY_RUN_ALREADY_EXISTS")
    run.mkdir(parents=True, mode=0o700)
    requests, specs, days = [], [], []
    for day in source_plan["selected_dates"]:
        source_day = source_root / day
        spec = R.parse_response((source_day / "full-input.json").read_bytes())
        merge = R.parse_response((source_day / "merged-reports.json").read_bytes())
        source_request_path = source_day / "team-lead-request.json"
        source_request = R.parse_response(source_request_path.read_bytes())
        request = _entry_request(source_request, source_file_sha256=R.file_hash(source_request_path))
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
            "source_request_file_sha256": R.file_hash(source_request_path),
            "entry_request_sha256": request["request_hash"],
            "provider_outcome_fields_included": False,
        })
    auth = _authorization(config, specs, requests)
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
        "top_n": 10,
        "arms": config["arms"],
        "days": days,
        "authorization_sha256": R.digest(auth),
        "adapter_sha256": R.file_hash(__file__),
        "identity": R.identity(),
        "new_specialist_calls": 0,
        "maximum_new_team_lead_calls": len(days),
        "provider_prompt_outcome_fields_included": False,
        "outcomes_read_by_this_pipeline": False,
        "formal_purchase_enabled": False,
    }
    _save(run / "plan.json", plan)
    return {"status": "PREPARED", "dates": len(days), "new_model_calls": 0}


def _load_plan(config_path: Path) -> tuple[dict[str, Any], dict[str, Any], Path, dict[str, Any]]:
    config = _load_config(config_path)
    run = _inside_fork(str(config["run_root"]), kind="ENTRY_RUN")
    plan = R.parse_response((run / "plan.json").read_bytes())
    auth = R.parse_response((run / "authorization.json").read_bytes())
    R.require(plan.get("schema") == PLAN_SCHEMA
              and plan.get("config_sha256") == R.file_hash(config_path)
              and plan.get("adapter_sha256") == R.file_hash(__file__)
              and plan.get("authorization_sha256") == R.digest(auth),
              "ENTRY_PLAN_CHANGED")
    source_root, _, source_frozen = _source(config)
    R.require(plan["source_plan_file_sha256"] == R.file_hash(source_root / "plan.json")
              and plan["source_frozen_top10_file_sha256"] == R.file_hash(source_root / "frozen-top10.json")
              and plan["source_frozen_top10_release_sha256"] == source_frozen["release_sha256"],
              "ENTRY_SOURCE_CHANGED_AFTER_PREPARE")
    return plan, auth, run, config


def _resolve_pauses(run: Path, day_root: Path, audit: Mapping[str, Any]) -> None:
    for reservation_root in run.glob("reservations*"):
        for path, record in H._pending_pauses(reservation_root):
            if record["run_dir"] != str(day_root.resolve()) or record["role"] != R.LEAD:
                continue
            R._write_new(path.with_suffix(".resolved"), {
                "resolved_by": "saved-entry-semantics-response-validation",
                "new_provider_calls": 0,
                "raw_sha256": audit["raw_sha256"],
                "audit_sha256": R.digest(audit),
            })


def _dispatch(run: Path, day: str, auth: Mapping[str, Any], token: str) -> dict[str, Any]:
    day_root = run / day
    spec = R.parse_response((day_root / "full-input.json").read_bytes())
    request = R.parse_response((day_root / "team-lead-request.json").read_bytes())
    H.validate_authorization(auth, spec)
    R.require(request["role"] == R.LEAD and request["model_id"] == H.MODEL
              and request["response_schema"] == RESPONSE_SCHEMA
              and request["request_hash"] in auth["request_hashes"],
              "ENTRY_LEADER_IDENTITY")
    R.require(request["request_hash"] == R.digest(
        {key: value for key, value in request.items() if key != "request_hash"}),
        "ENTRY_LEADER_REQUEST_CHANGED")
    raw_path, audit_path = day_root / "team-lead.raw", day_root / "team-lead.audit.json"
    if raw_path.exists() and audit_path.exists():
        audit = R.parse_response(audit_path.read_bytes())
        R.require(audit.get("valid") is True and audit.get("raw_sha256") == R.file_hash(raw_path),
                  "ENTRY_SAVED_AUDIT_INVALID")
        normalized = day_root / audit["normalized_response_path"]
        R.require(R.file_hash(normalized) == audit["normalized_response_sha256"],
                  "ENTRY_NORMALIZED_RESPONSE_CHANGED")
        return {"day": day, "status": "REUSED_VALIDATED", "new_requests": 0}
    messages = H.research_messages(request)
    H.check_prompt_identity(spec, H.compact_prompt(request))
    payload = H.provider_payload(messages, auth, final_round=True)
    call_id = R.digest({"request": request["request_hash"], "messages": messages, "round": 0})
    call_dir = day_root / "provider" / call_id
    prompt_bound = len(R.encoded({"messages": payload["messages"],
                                  "tools": payload.get("tools", [])})) + 1024
    replay = call_dir.exists()
    if replay:
        R.require((call_dir / "response.raw").is_file(), "AMBIGUOUS_PROVIDER_ATTEMPT_NO_RETRY")
        envelope_raw = (call_dir / "response.raw").read_bytes()
    else:
        reservation = H.reserve(run / "reservations", auth, call_id, prompt_bound)
        call_dir.mkdir(parents=True, mode=0o700)
        R._write_new(call_dir / "attempt.json", {
            **reservation,
            "request_hash": request["request_hash"],
            "role": R.LEAD,
            "round": 0,
            "model_id": H.MODEL,
            "endpoint": H.ENDPOINT,
            "host_code_sha256": R.file_hash(H.__file__),
            "adapter_code_sha256": R.file_hash(__file__),
            "batch_merge_sha256": request["batch_merge"]["sha256"],
        })
        R._write_new(call_dir / "request.json", payload)
        provider_request = urllib.request.Request(
            H.ENDPOINT,
            data=R.encoded(payload),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
            method="POST",
        )
        client = urllib.request.build_opener(NoRedirect())
        try:
            with client.open(provider_request, timeout=int(auth["response_timeout_seconds"])) as response:
                envelope_raw = response.read(4 * 1024 * 1024 + 1)
            R._write_new(call_dir / "response.raw", envelope_raw)
        except Exception as exc:
            code = str(exc) if isinstance(exc, R.ContractError) else type(exc).__name__
            R._write_new(call_dir / f"failure.{time.time_ns()}.json", {
                "error": code, "paused": True, "retry_allowed": False,
            })
            H._mark_paused(run / "reservations", day_root, R.LEAD, call_id, code)
            raise R.ContractError(code) from None
    try:
        R.require(len(envelope_raw) <= 4 * 1024 * 1024, "PROVIDER_RESPONSE_TOO_LARGE")
        envelope = R.parse_response(envelope_raw)
        R.require(envelope.get("model") == H.MODEL, "PROVIDER_MODEL_ID_MISMATCH")
        usage = envelope.get("usage", {})
        R.require(type(usage.get("prompt_tokens")) is int
                  and type(usage.get("completion_tokens")) is int,
                  "TOKEN_USAGE_MISSING")
        H._save_or_verify(call_dir / "usage.json", usage)
        choices = envelope.get("choices")
        R.require(isinstance(choices, list) and len(choices) == 1,
                  "PROVIDER_CHOICES_INVALID")
        choice = choices[0]
        R.require(choice.get("finish_reason") == "stop", "PROVIDER_OUTPUT_NOT_FINISHED")
        content = choice.get("message", {}).get("content")
        R.require(isinstance(content, str), "PROVIDER_CONTENT_MISSING")
        H._save_or_verify(raw_path, content.encode())
        H.check_prompt_identity(spec, content)
        parsed = R.parse_response(content.encode())
        normalized, changes = validate_entry_response(parsed, request)
        normalized_path = day_root / (
            "team-lead.entry-normalized." + R.file_hash(Output.__file__)[:12] + ".json"
        )
        _save(normalized_path, normalized)
        audit = {
            "valid": True,
            "role": R.LEAD,
            "model_id": H.MODEL,
            "request_hash": request["request_hash"],
            "raw_sha256": R.file_hash(raw_path),
            "provider_response_sha256": R.file_hash(call_dir / "response.raw"),
            "normalized_response_path": normalized_path.name,
            "normalized_response_sha256": R.file_hash(normalized_path),
            "normalization_changes": changes,
            "usage": usage,
            "entry_validator_sha256": R.file_hash(__file__),
            "reference_validator_sha256": R.file_hash(R.__file__),
            "normalizer_sha256": R.file_hash(Output.__file__),
            "batch_merge_sha256": request["batch_merge"]["sha256"],
        }
        _save(audit_path, audit)
        _resolve_pauses(run, day_root, audit)
        return {"day": day, "status": "VALIDATED", "new_requests": 0 if replay else 1,
                "usage": usage, "ranking_count": len(normalized["ranking"])}
    except Exception as exc:
        code = str(exc) if isinstance(exc, R.ContractError) else type(exc).__name__
        if not any(call_dir.glob("failure.*.json")):
            R._write_new(call_dir / f"failure.{time.time_ns()}.json", {
                "error": code, "paused": True, "retry_allowed": False,
            })
        H._mark_paused(run / "reservations", day_root, R.LEAD, call_id, code)
        raise R.ContractError(code) from None


def run_leads(config_path: Path, credential_file: Path) -> dict[str, Any]:
    plan, auth, run, _ = _load_plan(config_path)
    values = load_credentials(credential_file, ("DEEPSEEK_API_KEY",))
    R.require(bool(values["DEEPSEEK_API_KEY"]), "MODEL_CREDENTIAL_MISSING")
    results = [_dispatch(run, day, auth, values["DEEPSEEK_API_KEY"])
               for day in plan["selected_dates"]]
    return {"status": "COMPLETE", "leaders": results,
            "new_model_calls": sum(row["new_requests"] for row in results)}


def arm_company_ids(ranking: Sequence[Mapping[str, Any]], arm: str) -> list[str]:
    R.require(arm in ("RESEARCH_TOP10_EVENT", "BUILD_READY_TOP10"), "ENTRY_UNKNOWN_ARM")
    rows = list(ranking) if arm == "RESEARCH_TOP10_EVENT" else [
        item for item in ranking if item["paper_entry_posture"] == "BUILD_READY"
    ]
    return [str(item["company_id"]) for item in rows]


def freeze(config_path: Path) -> dict[str, Any]:
    plan, _, run, _ = _load_plan(config_path)
    days = []
    for day in plan["selected_dates"]:
        day_root = run / day
        spec = R.parse_response((day_root / "full-input.json").read_bytes())
        request = R.parse_response((day_root / "team-lead-request.json").read_bytes())
        audit = R.parse_response((day_root / "team-lead.audit.json").read_bytes())
        raw_path = day_root / "team-lead.raw"
        normalized_path = day_root / audit["normalized_response_path"]
        R.require(audit.get("valid") is True and audit.get("raw_sha256") == R.file_hash(raw_path)
                  and audit.get("normalized_response_sha256") == R.file_hash(normalized_path),
                  "ENTRY_LEADER_NOT_VALIDATED")
        response = R.parse_response(normalized_path.read_bytes())
        checked, _ = validate_entry_response(response, request)
        R.require(checked == response, "ENTRY_NORMALIZED_RESPONSE_NOT_IDEMPOTENT")
        bundle = R.parse_response((R.ROOT / spec["data_manifest"]["path"]).read_bytes())
        ranking = []
        for rank, item in enumerate(response["ranking"], 1):
            identity = bundle["coverage_rows"][item["company_id"]]
            ranking.append({
                "rank": rank,
                "company_id": item["company_id"],
                "symbol": identity["symbol"],
                "name": identity["name"],
                "research_status": item["research_status"],
                "paper_entry_posture": item["paper_entry_posture"],
                "entry_trigger": item["entry_trigger"],
                "reason": item["reason"],
            })
        days.append({
            "day": day,
            "freeze_at": spec["freeze_at"],
            "active_scope_count": len(spec["comparison_scope"]),
            "full_input_sha256": R.digest(spec),
            "team_lead_request_sha256": request["request_hash"],
            "team_lead_raw_sha256": R.file_hash(raw_path),
            "team_lead_response_sha256": R.file_hash(normalized_path),
            "ordered_top10": ranking,
            "research_top10_event_company_ids": arm_company_ids(ranking, "RESEARCH_TOP10_EVENT"),
            "build_ready_top10_company_ids": arm_company_ids(ranking, "BUILD_READY_TOP10"),
            "build_ready_count": sum(item["paper_entry_posture"] == "BUILD_READY" for item in ranking),
            "cash_slot_count": 10 - sum(item["paper_entry_posture"] == "BUILD_READY" for item in ranking),
        })
    postures = {item["paper_entry_posture"] for day in days for item in day["ordered_top10"]}
    release = {
        "schema": FREEZE_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "architecture_id": R.ARCHITECTURE_ID,
        "model_id": H.MODEL,
        "days": days,
        "arms": ["RESEARCH_TOP10_EVENT", "BUILD_READY_TOP10"],
        "semantic_contrast_observed": len(postures) > 1,
        "observed_entry_postures": sorted(postures),
        "provider_prompt_outcome_fields_included": False,
        "outcome_files_read": False,
        "ranking_frozen_before_outcome_measurement": True,
        "top10_is_not_ten_orders": True,
        "unfilled_build_ready_slots_remain_cash": True,
        "formal_purchase_enabled": False,
        "identity": R.identity(),
    }
    release["release_sha256"] = R.digest(release)
    _save(run / "frozen-top10-entry-semantics.json", release)
    return {"status": "FROZEN", "dates": len(days),
            "ranking_counts": {row["day"]: len(row["ordered_top10"]) for row in days},
            "build_ready_counts": {row["day"]: row["build_ready_count"] for row in days},
            "semantic_contrast_observed": release["semantic_contrast_observed"],
            "outcomes_read": False}


def status(config_path: Path) -> dict[str, Any]:
    plan, _, run, _ = _load_plan(config_path)
    leaders = {}
    for day in plan["selected_dates"]:
        audit_path = run / day / "team-lead.audit.json"
        leaders[day] = {
            "raw": (run / day / "team-lead.raw").is_file(),
            "validated": audit_path.is_file(),
        }
    return {"status": "READY", "leaders": leaders,
            "frozen": (run / "frozen-top10-entry-semantics.json").is_file()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run-leads", "freeze", "status"))
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--credential-file", type=Path,
                        default=R.ROOT.parent.parent / "config/api-keys.env")
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            result = prepare(args.config)
        elif args.action == "run-leads":
            result = run_leads(args.config, args.credential_file)
        elif args.action == "freeze":
            result = freeze(args.config)
        else:
            result = status(args.config)
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (R.ContractError, OSError, ValueError) as exc:
        code = str(exc) if isinstance(exc, (R.ContractError, ValueError)) else type(exc).__name__
        print(json.dumps({"status": "PAUSED", "error": code,
                          "automatic_retry": False}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
