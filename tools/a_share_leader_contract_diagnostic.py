#!/usr/bin/env python3
"""One pre-registered leader-only experiment, reusing frozen five-role evidence."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path

import a_share_batched_team as Team
import a_share_top10_research as R
import a_share_structured_research as S
import a_share_flash_host as H
import a_share_leader_increment_gate as Gate
from a_share_research_data import load_credentials

PROJECT = R.ROOT.parent.parent
OLD = R.ROOT / "local/berkshire-top10-k3-agent-reserved20-v2"
RUN = R.ROOT / "local/berkshire-leader-increment-v1-20260905"
DOCS = PROJECT / "docs/evaluation/2026-09-05-berkshire-architecture-finalization"
POLICY = R.ROOT / "config/a_share_leader_increment_contract_v1.json"
PILOT = ["20200507", "20210210", "20241216", "20251030"]


def read(path):
    return R.parse_response(path.read_bytes())


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    Team._save(path, value)


def revised_request(original, instruction, reference_ids):
    R.require(len(reference_ids) == len(set(reference_ids)) == 10
              and set(reference_ids) <= set(original["comparison_scope"]), "REFERENCE_MEMBERSHIP_CHANGED")
    request = deepcopy(original)
    request["fork_extension"] += "\n\n" + instruction + "\nreference_company_ids=" + json.dumps(reference_ids)
    request.pop("request_hash")
    request["request_hash"] = R.digest(request)
    R.require(request["structured_contract_hash"] == S.contract(request), "STRUCTURED_SEMANTIC_CONTRACT_CHANGED")
    R.require({k for k in request if request[k] != original[k]} == {"fork_extension", "request_hash"},
              "UNPLANNED_INTERVENTION")
    return request


def prepare():
    target = RUN / "experiment-registration.json"
    if target.exists():
        return read(target)
    diagnostic = read(DOCS / "registration.json")
    policy = read(POLICY)
    specs, requests, sources = [], [], []
    reused_researcher_count = 0
    for day in diagnostic["dates"]:
        folders = list(OLD.glob(f"batch-*/{day}"))
        R.require(len(folders) == 1, "ORIGINAL_DAY_NOT_UNIQUE")
        folder = folders[0]
        spec = read(folder / "full-input.json")
        bundle = read(R.ROOT / spec["data_manifest"]["path"])
        original = read(folder / "team-lead-request.json")
        reused_researcher_count += sum(len(items) for items in read(folder / "merged-reports.json")["sources"].values())
        mapping = {v["symbol"]: cid for cid, v in bundle["coverage_rows"].items()}
        refs = [mapping[s] for s in diagnostic["selections"][day]["K3_DETERMINISTIC_TOP10"]]
        request = revised_request(original, policy["instruction"], refs)
        save(RUN / day / "full-input.json", spec)
        save(RUN / day / "team-lead-request.json", request)
        save(RUN / day / "reference-local.json", {"reference_company_ids": refs,
             "mapping_local_only": bundle["coverage_rows"], "original_request_path": str((folder / "team-lead-request.json").relative_to(R.ROOT)),
             "original_request_file_sha256": R.file_hash(folder / "team-lead-request.json"),
             "original_leader_raw_sha256": R.file_hash(folder / "team-lead.raw"),
             "facts_sha256": R.digest(request["facts"]), "reports_sha256": R.digest(request["reports"])})
        specs.append(spec); requests.append(request)
        sources.append({"day": day, "new_request_hash": request["request_hash"],
                        "old_request_hash": original["request_hash"],
                        "facts_unchanged": request["facts"] == original["facts"],
                        "five_reports_unchanged": request["reports"] == original["reports"],
                        "old_response_not_supplied": True})
    auth = Team._auth(RUN, specs, [r["request_hash"] for r in requests], len(specs), POLICY,
                      output_contract=S.SCHEMA, structured_contract_hashes=[r["structured_contract_hash"] for r in requests])
    auth["authorized_roles"] = [R.LEAD]
    auth["allow_derived_leader_requests"] = False
    save(RUN / "authorization.json", auth)
    registration = {"schema": "BerkshireLeaderIncrementDevelopmentExperiment.v1",
                    "created_at": datetime.now(timezone.utc).isoformat(), "policy_sha256": R.file_hash(POLICY),
                    "execution_code_sha256": R.file_hash(__file__),
                    "native_dispatch_code_sha256": R.file_hash(Team.__file__),
                    "authorization_sha256": R.file_hash(RUN / "authorization.json"),
                    "fork_identity": R.identity(), "dates": diagnostic["dates"], "pilot_dates": PILOT,
                    "pilot_selection_reason": "earliest, latest, and the only two original underfilled lists; engineering coverage, not return-based selection",
                    "sources": sources, "maximum_new_requests": 20, "workers": 2,
                    "paid_researchers_reused": reused_researcher_count, "candidate_count_per_date": 40,
                    "comparison": "A frozen K3 control; B immutable original leader; C single new contract, one draw per date.",
                    "primary": "60-session same-capital net C-A and C-B; gross membership diagnostic secondary",
                    "development_acceptance": "Do not promote if C-A mean <=0, C-B mean <=0, material truth fails, or any source/identity error. Positive means are only a development screen, never Alpha or noninferiority proof.",
                    "pilot_gate": "all four responses must pass source/shape/coverage and manual material review before remaining16; no pilot return measurements before all20 rankings freeze",
                    "champion_arm": "not activated; no new independent factor shown necessary by membership diagnosis",
                    "historical_holdout": "remain sealed unless candidate survives development and new validation protocol is frozen",
                    "outcome_informed_development": True, "formal_purchase_enabled": False}
    save(target, registration)
    save(DOCS / "leader-experiment-registration.json", registration)
    return {"prepared_dates": len(specs), "pilot_dates": PILOT, "max_calls": 20}


def dispatch(stage):
    registration = read(RUN / "experiment-registration.json")
    R.require(R.file_hash(POLICY) == registration["policy_sha256"]
              and R.file_hash(__file__) == registration["execution_code_sha256"]
              and R.file_hash(Team.__file__) == registration["native_dispatch_code_sha256"], "EXPERIMENT_CODE_CHANGED")
    auth = read(RUN / "authorization.json")
    R.require(R.file_hash(RUN / "authorization.json") == registration["authorization_sha256"], "AUTH_CHANGED")
    if stage == "remaining":
        gate = read(RUN / "pilot-material-review.json")
        R.require(gate["decision"] == "CONTINUE_SAME_FROZEN_CONTRACT"
                  and gate["reviewed_dates"] == PILOT and gate["returns_read"] is False, "PILOT_NOT_ACCEPTED")
    dates = PILOT if stage == "pilot" else [d for d in registration["dates"] if d not in PILOT]
    credentials = load_credentials(PROJECT / "config/api-keys.env", ["DEEPSEEK_API_KEY"])
    token = credentials.get("DEEPSEEK_API_KEY")
    if not isinstance(token, str) or not token:
        raise R.ContractError("DEEPSEEK_CREDENTIAL_MISSING")
    def run(day):
        req = read(RUN / day / "team-lead-request.json")
        R.require(req["request_hash"] in auth["request_hashes"]
                  and R.digest({k: v for k, v in req.items() if k != "request_hash"}) == req["request_hash"], "REQUEST_CHANGED")
        local = read(RUN / day / "reference-local.json")
        R.require(R.digest(req["facts"]) == local["facts_sha256"]
                  and R.digest(req["reports"]) == local["reports_sha256"], "EVIDENCE_CHANGED")
        result = Team._dispatch_structured_lead(RUN, day, auth, token, RUN / "reservations")
        checked = Gate.inspect(read(RUN / day / "team-lead.raw"), req, local["reference_company_ids"])
        save(RUN / day / ("increment-gate." + R.file_hash(Gate.__file__)[:12] + ".json"), checked)
        R.require(checked["passed"], "INCREMENT_CONTRACT_NOT_MET")
        return result
    with ThreadPoolExecutor(max_workers=2) as pool:
        iterator = iter(dates)
        pending = {pool.submit(run, day): day for day in [next(iterator), next(iterator)]}
        failed = False
        while pending:
            future = next(as_completed(pending))
            day = pending.pop(future)
            try:
                print(json.dumps(future.result(), ensure_ascii=False), flush=True)
            except Exception as exc:
                failed = True
                print(json.dumps({"day": day, "status": "PAUSED", "error": str(exc)}, ensure_ascii=False), flush=True)
            if not failed:
                next_day = next(iterator, None)
                if next_day:
                    pending[pool.submit(run, next_day)] = next_day
        R.require(not failed, "LEADER_BATCH_PAUSED_REVIEW_SAVED_RESPONSES_FIRST")


def freeze():
    registration = read(RUN / "experiment-registration.json")
    rows, usage = [], {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    for day in registration["dates"]:
        request = read(RUN / day / "team-lead-request.json")
        audit = read(RUN / day / "team-lead.audit.json")
        raw = read(RUN / day / "team-lead.raw")
        gate = Gate.inspect(raw, request, read(RUN / day / "reference-local.json")["reference_company_ids"])
        R.require(gate["passed"], "INVALID_LEADER_CANNOT_BE_FROZEN")
        R.require(audit["valid"] and audit["raw_sha256"] == R.file_hash(RUN / day / "team-lead.raw")
                  and S.inspect(raw, request)["machine_valid"], "LEADER_NOT_VALID")
        mapping = read(RUN / day / "reference-local.json")["mapping_local_only"]
        rows.append({"date": day, "request_hash": request["request_hash"],
                     "raw_sha256": audit["raw_sha256"],
                     "selected": [mapping[x["company_id"]]["symbol"] for x in raw["ranking"]],
                     "ranking": raw["ranking"]})
        for k in usage:
            usage[k] += audit["usage"].get(k, 0)
    result = {"schema": "BerkshireLeaderIncrementDiagnosticFreeze.v1", "rows": rows, "usage": usage,
              "original_five_reports_reused": True, "new_results_read_before_this_freeze": False,
              "previous_baseline_outcomes_known": True, "formal_purchase_enabled": False}
    result["release_sha256"] = R.digest(result)
    save(RUN / "frozen-lists.json", result)
    save(DOCS / "revised-leader-frozen-lists.json", result)
    return {"frozen_dates": len(rows), "usage": usage}


def review_saved():
    """Post-pilot local repair: no credential loading, provider, or outcome reads."""
    rows = []
    for day in PILOT:
        folder = RUN / day
        result = Gate.inspect(read(folder / "team-lead.raw"), read(folder / "team-lead-request.json"),
                              read(folder / "reference-local.json")["reference_company_ids"])
        rows.append({"date": day, "raw_sha256": R.file_hash(folder / "team-lead.raw"), "gate": result})
    result = {"schema": "BerkshireLeaderGateLocalRevalidation.v1", "rows": rows,
              "gate_code_sha256": R.file_hash(Gate.__file__), "host_revision_sha256": R.file_hash(__file__),
              "prior_paid_execution_sha256": read(RUN / "experiment-registration.json")["execution_code_sha256"],
              "post_pilot_validator_hardening": True, "new_model_calls": 0,
              "new_return_measurements": 0, "ranking_changed": False,
              "decision": "STOP_CONTRACT_FAILURE" if any(not r["gate"]["passed"] for r in rows) else "MANUAL_REVIEW_REQUIRED"}
    save(DOCS / "pilot-gate-revalidation-v3.json", result)
    return {"decision": result["decision"], "passed": sum(r["gate"]["passed"] for r in rows), "model_calls": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "pilot", "remaining", "freeze", "review"))
    args = parser.parse_args()
    result = (prepare() if args.action == "prepare" else freeze() if args.action == "freeze"
              else review_saved() if args.action == "review" else dispatch(args.action))
    if result is not None:
        print(json.dumps(result, ensure_ascii=False))
