#!/usr/bin/env python3
"""Zero-call recovery for a capacity leader that returned only ranked companies.

The diagnostic request changes only the requested ranking capacity.  When the
new response contains a complete Top30 analysis/ranking but omits analyses for
the unranked scope, this tool reuses the already-validated same-evidence source
leader analyses for exactly those still-unranked companies.  The new ranking,
raw provider bytes and every source artifact stay unchanged and hash-bound.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Mapping, cast

import a_share_batched_team as B
import a_share_batched_team_capacity as C
import a_share_flash_host as H
import a_share_research_output as Output
import a_share_top10_research as R


SCHEMA = "BerkshireCapacityCoverageCompositionRecovery.v1"
REQUEST_OUTPUT_FIELDS = {
    "request_hash", "top_n", "contract", "fork_extension", "response_format",
    "capacity_diagnostic",
}


def _projection(request: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in request.items() if key not in REQUEST_OUTPUT_FIELDS}


def _compose(new_response: Mapping[str, Any], source_response: Mapping[str, Any],
             scope: list[str]) -> tuple[dict[str, Any], list[str]]:
    new_companies = {row["company_id"]: row for row in new_response["companies"]}
    source_companies = {row["company_id"]: row for row in source_response["companies"]}
    ranking_ids = [row["company_id"] for row in new_response["ranking"]]
    R.require(len(new_companies) == len(new_response["companies"])
              and len(source_companies) == len(source_response["companies"]),
              "CAPACITY_RECOVERY_DUPLICATE_COMPANY")
    R.require(set(new_companies) == set(ranking_ids),
              "CAPACITY_RECOVERY_REQUIRES_RANKED_ONLY_COVERAGE")
    R.require(set(source_companies) == set(scope) and set(new_companies) < set(scope),
              "CAPACITY_RECOVERY_SOURCE_COVERAGE")
    reused = [company_id for company_id in scope if company_id not in new_companies]
    result = dict(new_response)
    result["companies"] = [
        new_companies.get(company_id, source_companies[company_id]) for company_id in scope
    ]
    return result, reused


def recover(config_path: Path, day: str) -> dict[str, Any]:
    plan, auth, run, config = C._load_plan(config_path)
    R.require(day in plan["selected_dates"], "CAPACITY_RECOVERY_DATE")
    day_root = run / day
    raw_path = day_root / "team-lead.raw"
    audit_path = day_root / "team-lead.audit.json"
    R.require(raw_path.is_file() and not audit_path.exists(),
              "CAPACITY_RECOVERY_NOT_REQUIRED")
    request = R.parse_response((day_root / "team-lead-request.json").read_bytes())
    spec = R.parse_response((day_root / "full-input.json").read_bytes())
    source_root = R.ROOT / plan["source_root"]
    source_day = source_root / day
    source_request = R.parse_response((source_day / "team-lead-request.json").read_bytes())
    R.require(_projection(request) == _projection(source_request),
              "CAPACITY_RECOVERY_EVIDENCE_OR_REPORTS_CHANGED")
    source_audit = R.parse_response((source_day / "team-lead.audit.json").read_bytes())
    source_raw = source_day / "team-lead.raw"
    R.require(source_audit.get("valid") is True
              and source_audit.get("raw_sha256") == R.file_hash(source_raw),
              "CAPACITY_RECOVERY_SOURCE_AUDIT")
    source_response_path = source_raw
    if source_audit.get("normalized_response_sha256"):
        source_response_path = B._leader_normalized_response_path(source_day, source_audit)
        R.require(R.file_hash(source_response_path) == source_audit["normalized_response_sha256"],
                  "CAPACITY_RECOVERY_SOURCE_RESPONSE_CHANGED")
    source_response = R.parse_response(source_response_path.read_bytes())
    R.validate_response(source_response, source_request)

    raw_response = R.parse_response(raw_path.read_bytes())
    R.require(raw_response.get("request_hash") == request["request_hash"],
              "CAPACITY_RECOVERY_RAW_REQUEST")
    normalized, normalization_changes = Output.normalize_response(
        raw_response, request, Output.ledger(request)
    )
    composed, reused = _compose(normalized, source_response, list(spec["comparison_scope"]))
    R.validate_response(composed, request)
    R.require(composed["ranking"] == normalized["ranking"],
              "CAPACITY_RECOVERY_RANKING_CHANGED")

    recovery_code_hash = R.file_hash(__file__)
    normalized_path = day_root / (
        "team-lead.normalized.coverage-composed." + recovery_code_hash[:12] + ".json"
    )
    H._save_or_verify(normalized_path, composed)
    call_dirs = [path.parent for path in (day_root / "provider").glob("*/response.raw")]
    R.require(len(call_dirs) == 1, "CAPACITY_RECOVERY_PROVIDER_ATTEMPT_COUNT")
    call_dir = call_dirs[0]
    usage = R.parse_response((call_dir / "usage.json").read_bytes())
    record = {
        "schema": SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "day": day,
        "diagnosed_error": "COMPANY_COVERAGE",
        "cause": "The new leader returned analyses for exactly the ranked Top30 and omitted only the unranked scope.",
        "new_provider_calls": 0,
        "new_raw_response_sha256": R.file_hash(raw_path),
        "new_ranking_sha256": R.digest(normalized["ranking"]),
        "new_ranked_company_count": len(normalized["companies"]),
        "source_request_sha256": source_request["request_hash"],
        "source_response_path": str(source_response_path.relative_to(R.ROOT)),
        "source_response_sha256": R.file_hash(source_response_path),
        "source_company_count": len(source_response["companies"]),
        "reused_unranked_company_count": len(reused),
        "reused_unranked_company_ids_sha256": R.digest(reused),
        "composed_response_sha256": R.file_hash(normalized_path),
        "same_evidence_and_specialist_reports": True,
        "ranking_changed": False,
        "economic_inputs_changed": False,
        "provider_outcome_fields_added": False,
        "formal_purchase_enabled": False,
        "recovery_code_sha256": recovery_code_hash,
    }
    record["recovery_sha256"] = R.digest(record)
    record_path = day_root / "team-lead.coverage-composition-recovery.json"
    H._save_or_verify(record_path, record)
    display_policy = H.display_normalization_contract(auth, request)
    R.require(display_policy is not None, "CAPACITY_RECOVERY_DISPLAY_POLICY")
    checked_display_policy = cast(dict[str, Any], display_policy)
    audit = {
        "valid": True,
        "role": R.LEAD,
        "model_id": H.MODEL,
        "request_hash": request["request_hash"],
        "raw_sha256": R.file_hash(raw_path),
        "provider_response_sha256": R.file_hash(call_dir / "response.raw"),
        "usage": usage,
        "validator_sha256": R.file_hash(R.__file__),
        "batch_merge_sha256": request["batch_merge"]["sha256"],
        "display_normalization_policy": checked_display_policy["policy"],
        "normalized_response_path": normalized_path.name,
        "normalized_response_sha256": R.file_hash(normalized_path),
        "normalization_changes": normalization_changes,
        "normalizer_sha256": R.file_hash(Output.__file__),
        "source_output_sha256": checked_display_policy["source_output_hash"],
        "coverage_composition_recovery": {
            "path": str(record_path.relative_to(R.ROOT)),
            "sha256": R.file_hash(record_path),
            "new_provider_calls": 0,
            "ranking_changed": False,
        },
    }
    H._save_or_verify(audit_path, audit)
    B._resolve_lead_pauses(run, day_root, audit)
    return {
        "status": "RECOVERED_WITH_SAVED_SAME_EVIDENCE_RESEARCH",
        "day": day,
        "new_provider_calls": 0,
        "ranked_company_count": len(normalized["ranking"]),
        "reused_unranked_company_count": len(reused),
        "ranking_changed": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path,
                        default=R.ROOT / "config/a_share_batched_team_capacity_diagnostic.json")
    parser.add_argument("--day", required=True)
    args = parser.parse_args()
    try:
        value = recover(args.config.resolve(), args.day)
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (R.ContractError, OSError, ValueError, KeyError) as exc:
        code = str(exc) if isinstance(exc, (R.ContractError, ValueError)) else type(exc).__name__
        print(json.dumps({"status": "PAUSED", "error": code,
                          "automatic_retry": False, "fallback": False}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
