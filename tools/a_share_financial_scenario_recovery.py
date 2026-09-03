#!/usr/bin/env python3
"""Recover one diagnosed financial-scenario omission without blind retry."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Mapping, cast

import a_share_batched_team as B
import a_share_flash_host as H
import a_share_top10_research as R
from a_share_research_data import load_credentials


SCHEMA = "BerkshireFinancialScenarioRecovery.v1"


def _local(path: Path, *, parent: Path) -> Path:
    value = path.resolve()
    R.require(value.is_relative_to(parent.resolve()), "RECOVERY_PATH_OUTSIDE_BATCH")
    return value


def _latest_scenario_audit(run: Path) -> Path:
    paths = sorted(run.glob("fixed-financial/*/scenarios.audit.*.json"))
    R.require(bool(paths), "SCENARIO_FAILURE_AUDIT_MISSING")
    return paths[-1]


def prepare(batch_root: Path, run_dir: Path) -> dict[str, Any]:
    root = _local(batch_root, parent=R.ROOT / "local")
    run = _local(run_dir, parent=root)
    plan, old = B._load_plan(root)
    matches = [
        job for job in plan["jobs"]
        if (R.ROOT / job["run_dir"]).resolve() == run
        and job["role"] == "financial-analyst"
    ]
    R.require(len(matches) == 1, "RECOVERY_FINANCIAL_JOB_NOT_UNIQUE")
    req = R.request(run, "financial-analyst")
    _, spec, _ = R._load(run)
    R.require(req["response_schema"] == "BerkshireStructuredResearch.v3"
              and not (run / "financial-analyst.raw").exists(),
              "RECOVERY_REQUIRES_FAILED_ASSUMPTION_PHASE")
    original = run / "financial-analyst.scenarios.raw"
    audit_path = _latest_scenario_audit(run)
    audit = R.parse_response(audit_path.read_bytes())
    issues = audit.get("issues")
    R.require(original.is_file() and audit.get("raw_hash") == R.file_hash(original)
              and isinstance(issues, list) and bool(issues)
              and all(item.get("code") == "SCENARIO_ASSUMPTIONS_REQUIRED"
                      for item in issues),
              "RECOVERY_NOT_A_SCENARIO_OMISSION")
    original_plan = R.parse_response(original.read_bytes())
    affected = []
    inputs = H._financial_inputs(spec)
    for issue in issues:
        index = int(str(issue["path"]).split(".")[-1])
        company = original_plan["companies"][index]
        cid = str(company["company_id"])
        R.require(cid in req["comparison_scope"]
                  and inputs[cid].get("eps") is not None
                  and R.number(inputs[cid]["eps"]) > 0,
                  "RECOVERY_DIAGNOSIS_NOT_POSITIVE_EPS")
        affected.append(cid)
    R.require(len(affected) == len(set(affected)), "RECOVERY_AFFECTED_COMPANY_DUPLICATE")
    attempt = R.verify_provider_response(
        run, "financial-analyst", req, original.read_bytes()
    )
    call_id = str(attempt["call_id"])
    provider = run / "provider" / call_id
    source_paths = [
        original,
        audit_path,
        provider / "attempt.json",
        provider / "request.json",
        provider / "response.raw",
        provider / "usage.json",
    ]
    source_paths.extend(sorted(provider.glob("failure.*.json")))
    R.require(all(path.is_file() for path in source_paths),
              "RECOVERY_SOURCE_FILE_MISSING")
    recovery = {
        "schema": SCHEMA,
        "approved": True,
        "approved_by": "user",
        "authorization_record": (
            "Standing 2026-09-01 authorization: diagnose a substantive research "
            "failure, preserve it, and perform one same-model source-bound correction."
        ),
        "role": "financial-analyst",
        "run_dir": str(run.relative_to(R.ROOT)),
        "request_hash": req["request_hash"],
        "failed_call_id": call_id,
        "source_scenario_sha256": R.file_hash(original),
        "scenario_audit_path": str(audit_path.relative_to(run)),
        "scenario_audit_sha256": R.file_hash(audit_path),
        "affected_company_ids": affected,
        "instruction": (
            "The saved response marked positive-EPS companies "
            + ", ".join(affected)
            + " NOT_APPLICABLE because their current PE looked extreme. The frozen "
              "contract explicitly requires hypotheses for every positive-EPS company. "
              "Correct those rows and return the entire assumption object unchanged in scope."
        ),
        "source_files_sha256": {
            str(path.relative_to(run)): R.file_hash(path) for path in source_paths
        },
        "max_new_requests": 2,
        "additional_budget_requests": 1,
        "automatic_retry": False,
        "fallback": False,
        "outcomes_read": False,
    }
    old_path = root / "authorization.json"
    amended = {
        **old,
        "host_code_sha256": R.file_hash(H.__file__),
        "continuation_of": {
            "path": str(old_path.relative_to(R.ROOT)),
            "sha256": R.file_hash(old_path),
        },
        "financial_scenario_recovery": recovery,
        "max_requests": int(old["max_requests"]) + 1,
        "max_input_tokens": int(old["max_input_tokens"])
        + int(old["max_prompt_tokens"]),
        "max_output_tokens": int(old["max_output_tokens"])
        + int(old["max_completion_tokens"]),
    }
    H.validate_authorization(amended, spec)
    path = root / (
        "authorization.financial-scenario-recovery."
        + R.digest(recovery)[:12]
        + ".json"
    )
    B._save(path, amended)
    return {
        "status": "PREPARED",
        "authorization": str(path.relative_to(root)),
        "authorization_sha256": R.file_hash(path),
        "run_dir": recovery["run_dir"],
        "affected_company_ids": affected,
        "max_new_requests": 2,
        "additional_budget_requests": 1,
        "outcomes_read": False,
    }


def run(batch_root: Path, authorization_path: Path, credential_file: Path) -> dict[str, Any]:
    root = _local(batch_root, parent=R.ROOT / "local")
    auth_path = _local(authorization_path, parent=root)
    auth = R.parse_response(auth_path.read_bytes())
    recovery = cast(Mapping[str, Any], auth.get("financial_scenario_recovery"))
    R.require(recovery.get("schema") == SCHEMA, "SCENARIO_RECOVERY_AUTH_REQUIRED")
    run_dir = R.ROOT / str(recovery["run_dir"])
    _, spec, _ = R._load(run_dir)
    H.validate_authorization(auth, spec)
    values = load_credentials(credential_file, ("DEEPSEEK_API_KEY",))
    R.require(bool(values["DEEPSEEK_API_KEY"]), "MODEL_CREDENTIAL_MISSING")
    before = {
        path.parent.name for path in run_dir.glob("provider/*/attempt.json")
    }
    try:
        result = H.run_role(
            run_dir,
            "financial-analyst",
            auth,
            root / "reservations",
            values["DEEPSEEK_API_KEY"],
        )
    except R.ContractError as exc:
        if str(exc) != "MATERIAL_REVIEW_REQUIRED":
            raise
        audit = B._accept_structured_with_limitations(
            run_dir,
            "financial-analyst",
            root / "reservations",
            recovery=recovery,
        )
        result = {"role": "financial-analyst", "status": "VALIDATED",
                  "audit_sha256": R.digest(audit)}
    after = {
        path.parent.name for path in run_dir.glob("provider/*/attempt.json")
    }
    new_calls = sorted(after - before)
    R.require(len(new_calls) <= 2
              and "financial-analyst" in R.status(run_dir)["completed"],
              "SCENARIO_RECOVERY_DID_NOT_COMPLETE")
    return {
        "status": "RECOVERED",
        "run_dir": str(run_dir.relative_to(R.ROOT)),
        "new_model_calls": len(new_calls),
        "new_call_ids": new_calls,
        "original_response_preserved": True,
        "active_scenario_plan": H._financial_scenario_plan_path(run_dir).name,
        "result": result,
        "outcomes_read": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run"))
    parser.add_argument("--batch-root", required=True, type=Path)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--authorization", type=Path)
    parser.add_argument("--credential-file", type=Path,
                        default=R.ROOT.parent.parent / "config/api-keys.env")
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            R.require(args.run_dir is not None, "RECOVERY_RUN_DIR_REQUIRED")
            result = prepare(args.batch_root, args.run_dir)
        else:
            R.require(args.authorization is not None, "RECOVERY_AUTHORIZATION_REQUIRED")
            result = run(args.batch_root, args.authorization, args.credential_file)
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (R.ContractError, OSError, ValueError, TypeError, KeyError) as exc:
        code = str(exc) if isinstance(exc, R.ContractError) else type(exc).__name__
        print(json.dumps({"status": "PAUSED", "error": code,
                          "automatic_retry": False}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
