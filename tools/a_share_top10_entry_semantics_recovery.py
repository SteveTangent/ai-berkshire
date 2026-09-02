#!/usr/bin/env python3
"""Local-only recovery for optional WAIT_FOR_TRIGGER explanations.

The static BUILD_READY arm never executes a later trigger.  Therefore a
missing structured trigger may remain an explicit limitation while the row
stays cash.  This module never changes provider bytes, never turns WAIT into
BUILD_READY, never calls a model, and cannot authorize a trigger-based entry.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Mapping, cast

import a_share_flash_host as H
import a_share_research_output as Output
import a_share_top10_entry_semantics as Entry
import a_share_top10_research as R


POLICY = "BerkshireStaticEntryOptionalTriggerRecovery.v1"


def _relaxed_shape(value: Mapping[str, Any], request: Mapping[str, Any]) -> list[str]:
    names = "schema role request_hash model_id companies ranking"
    if request.get("pending_exemptions"):
        names += " exemption_reviews"
    R.keys(value, names, "ENTRY_RESPONSE_SHAPE")
    R.require(value["schema"] == Entry.RESPONSE_SCHEMA and value["role"] == R.LEAD
              and value["request_hash"] == request["request_hash"]
              and value["model_id"] == request["model_id"],
              "ENTRY_RESPONSE_IDENTITY")
    ranking = value["ranking"]
    R.require(isinstance(ranking, list) and len(ranking) <= request["top_n"],
              "ENTRY_RANKING_SIZE")
    ids, missing = [], []
    for item in ranking:
        R.keys(item, "company_id research_status paper_entry_posture entry_trigger reason",
               "ENTRY_RANKING_SHAPE")
        R.require(item["company_id"] in request["comparison_scope"]
                  and item["research_status"] in Entry.RESEARCH_STATUSES
                  and item["paper_entry_posture"] in Entry.ENTRY_POSTURES
                  and R.nonempty(item["reason"]),
                  "ENTRY_RANKING_VALUE")
        posture, trigger = item["paper_entry_posture"], item["entry_trigger"]
        if posture == "WAIT_FOR_TRIGGER":
            R.require(trigger is None or R.nonempty(trigger), "ENTRY_TRIGGER_INVALID")
            if trigger is None:
                missing.append(item["company_id"])
        else:
            R.require(trigger is None, "ENTRY_TRIGGER_MUST_BE_NULL")
        R.require(not (item["research_status"] == "WAIT_FOR_CATALYST"
                       and posture == "BUILD_READY"),
                  "WAIT_RESEARCH_CANNOT_BUILD")
        ids.append(item["company_id"])
    R.require(len(ids) == len(set(ids)), "ENTRY_RANKING_DUPLICATE")
    return missing


def validate(value: Mapping[str, Any], request: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    missing = _relaxed_shape(value, request)
    reference_request = Entry._reference_request(request)
    reference = Entry._reference_response(value)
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
    R.require(_relaxed_shape(normalized, request) == missing, "ENTRY_TRIGGER_RECOVERY_CHANGED")
    return normalized, cast(list[dict[str, Any]], raw_changes), missing


def revalidate(config_path: Path, day: str) -> dict[str, Any]:
    plan, _, run, _ = Entry._load_plan(config_path)
    R.require(day in plan["selected_dates"], "ENTRY_UNKNOWN_DATE")
    day_root = run / day
    request = R.parse_response((day_root / "team-lead-request.json").read_bytes())
    spec = R.parse_response((day_root / "full-input.json").read_bytes())
    raw_path = day_root / "team-lead.raw"
    R.require(raw_path.is_file(), "ENTRY_SAVED_RESPONSE_REQUIRED")
    H.check_prompt_identity(spec, raw_path.read_text(encoding="utf-8"))
    response = R.parse_response(raw_path.read_bytes())
    normalized, changes, missing = validate(response, request)
    provider = []
    for response_path in (day_root / "provider").glob("*/response.raw"):
        attempt = R.parse_response((response_path.parent / "attempt.json").read_bytes())
        if attempt.get("request_hash") == request["request_hash"] and attempt.get("role") == R.LEAD:
            provider.append(response_path)
    R.require(len(provider) == 1, "ENTRY_PROVIDER_RESPONSE_AMBIGUOUS")
    envelope = R.parse_response(provider[0].read_bytes())
    R.require(envelope.get("model") == H.MODEL
              and envelope.get("choices", [{}])[0].get("finish_reason") == "stop"
              and envelope.get("choices", [{}])[0].get("message", {}).get("content", "").encode()
              == raw_path.read_bytes(),
              "ENTRY_PROVIDER_RESPONSE_MISMATCH")
    usage = R.parse_response((provider[0].parent / "usage.json").read_bytes())
    normalized_path = day_root / (
        "team-lead.entry-normalized.optional-trigger." + R.file_hash(Output.__file__)[:12] + ".json"
    )
    Entry._save(normalized_path, normalized)
    audit = {
        "valid": True,
        "role": R.LEAD,
        "model_id": H.MODEL,
        "request_hash": request["request_hash"],
        "raw_sha256": R.file_hash(raw_path),
        "provider_response_sha256": R.file_hash(provider[0]),
        "normalized_response_path": normalized_path.name,
        "normalized_response_sha256": R.file_hash(normalized_path),
        "normalization_changes": changes,
        "usage": usage,
        "entry_validator_sha256": R.file_hash(Entry.__file__),
        "reference_validator_sha256": R.file_hash(R.__file__),
        "normalizer_sha256": R.file_hash(Output.__file__),
        "local_recovery_sha256": R.file_hash(__file__),
        "local_recovery_policy": POLICY,
        "missing_structured_entry_trigger_company_ids": missing,
        "missing_trigger_rows_remain_cash": True,
        "trigger_based_entry_authorized": False,
        "new_provider_calls": 0,
        "provider_bytes_changed": False,
        "batch_merge_sha256": request["batch_merge"]["sha256"],
    }
    Entry._save(day_root / "team-lead.audit.json", audit)
    Entry._resolve_pauses(run, day_root, audit)
    return {"status": "LOCALLY_REVALIDATED", "day": day,
            "missing_structured_triggers": len(missing), "new_model_calls": 0}


def freeze(config_path: Path) -> dict[str, Any]:
    plan, _, run, _ = Entry._load_plan(config_path)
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
        checked, _, missing = validate(response, request)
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
                "entry_trigger_structured": item["company_id"] not in missing,
                "reason": item["reason"],
            })
        build = Entry.arm_company_ids(ranking, "BUILD_READY_TOP10")
        days.append({
            "day": day,
            "freeze_at": spec["freeze_at"],
            "active_scope_count": len(spec["comparison_scope"]),
            "full_input_sha256": R.digest(spec),
            "team_lead_request_sha256": request["request_hash"],
            "team_lead_raw_sha256": R.file_hash(raw_path),
            "team_lead_response_sha256": R.file_hash(normalized_path),
            "ordered_top10": ranking,
            "research_top10_event_company_ids": Entry.arm_company_ids(
                ranking, "RESEARCH_TOP10_EVENT"
            ),
            "build_ready_top10_company_ids": build,
            "build_ready_count": len(build),
            "cash_slot_count": 10 - len(build),
            "missing_structured_entry_trigger_count": len(missing),
        })
    postures = {item["paper_entry_posture"] for row in days for item in row["ordered_top10"]}
    release = {
        "schema": Entry.FREEZE_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "architecture_id": R.ARCHITECTURE_ID,
        "model_id": H.MODEL,
        "days": days,
        "arms": ["RESEARCH_TOP10_EVENT", "BUILD_READY_TOP10"],
        "semantic_contrast_observed": len(postures) > 1,
        "observed_entry_postures": sorted(postures),
        "optional_trigger_recovery_policy": POLICY,
        "trigger_based_entry_authorized": False,
        "provider_prompt_outcome_fields_included": False,
        "outcome_files_read": False,
        "ranking_frozen_before_outcome_measurement": True,
        "top10_is_not_ten_orders": True,
        "unfilled_build_ready_slots_remain_cash": True,
        "formal_purchase_enabled": False,
        "identity": R.identity(),
    }
    release["release_sha256"] = R.digest(release)
    Entry._save(run / "frozen-top10-entry-semantics.json", release)
    return {"status": "FROZEN", "dates": len(days),
            "ranking_counts": {row["day"]: len(row["ordered_top10"]) for row in days},
            "build_ready_counts": {row["day"]: row["build_ready_count"] for row in days},
            "missing_structured_trigger_counts": {
                row["day"]: row["missing_structured_entry_trigger_count"] for row in days
            },
            "semantic_contrast_observed": release["semantic_contrast_observed"],
            "outcomes_read": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("revalidate", "freeze"))
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--day")
    args = parser.parse_args()
    try:
        if args.action == "revalidate":
            R.require(isinstance(args.day, str), "ENTRY_DATE_REQUIRED")
            result = revalidate(args.config, args.day)
        else:
            result = freeze(args.config)
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (R.ContractError, OSError, ValueError) as exc:
        code = str(exc) if isinstance(exc, (R.ContractError, ValueError)) else type(exc).__name__
        print(json.dumps({"status": "PAUSED", "error": code,
                          "automatic_retry": False}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
