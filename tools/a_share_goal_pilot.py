#!/usr/bin/env python3
"""Continue the approved two-date pilot. No hidden retries or outcome peeking.

This is a thin CLI over the existing native host, not another strategy engine.
Local review notes are explicit evidence judgments, never generated approvals.
"""
import argparse
import fcntl
import json
from pathlib import Path

import a_share_flash_host as H
import a_share_structured_research as S
import a_share_top10_research as R
import a_share_top10_return_test as T
from a_share_research_data import load_credentials

POLICY = R.ROOT / "config/a_share_top10_execution_policy.json"


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    H._save_or_verify(path, value)


def prepare(root, source, business_source):
    policy = R.parse_response(POLICY.read_bytes())
    R.require(policy["approved"] and not policy["per_call_user_approval_required"], "STANDING_APPROVAL_REQUIRED")
    grant = {"path":str(POLICY.relative_to(R.ROOT)), "sha256":R.file_hash(POLICY)}
    root.mkdir(parents=True, exist_ok=True)
    # Rebind the already-approved display repair to the current local validator.
    old_audit = R._last_audit(business_source, "business-analyst")
    if old_audit is None:
        raise R.ContractError("BUSINESS_REUSE_AUDIT_MISSING")
    prior = R.parse_response((R.ROOT / old_audit["normalization_approval"]["path"]).read_bytes())
    prior.update(validator_hash=R.file_hash(R.__file__), standing_policy=grant,
                 authorization_record=policy["authorization_record"])
    approval_path = root / "reused-business-display-approval.json"
    save(approval_path, prior)
    audit = R.revalidate(business_source, "business-analyst", normalization_approval=approval_path)
    R.require(audit["valid"], audit["error"] or "BUSINESS_REUSE_FAILED")
    specs, requests, contracts, roots = [], [], set(), []
    days = policy["initial_experiment"]["freeze_dates"]
    for day in days:
        for arm in policy["initial_experiment"]["arms"]:
            source_run = source / day / arm
            _, spec, _ = R._load(source_run)
            run = root / day / arm
            reuse = {role:source_run for role in R.status(source_run)["completed"] if role in R.NATIVE_ROLES}
            if day == days[0]:
                reuse.setdefault("business-analyst", business_source)
            primary = root / day / "native_four"
            if arm == "with_alpha" and primary.exists():
                reuse.update({role:primary for role in R.status(primary)["completed"] if role in R.NATIVE_ROLES})
            if not run.exists():
                R.prepare(spec, run, reuse_native_from=reuse)
            for role, origin in reuse.items():
                H.reuse_native_role(origin, run, role)
            meta, frozen, reqs = R._load(run)
            R.require(frozen == spec, "PREPARED_SOURCE_CHANGED")
            specs.append(spec)
            for req in reqs.values():
                if req.get("response_schema") == S.SCHEMA:
                    requests.append(req["request_hash"])
                    contracts.add(req["structured_contract_hash"])
            contracts.add(R._make_request(spec, R.LEAD, meta["identity"], reports={})["structured_contract_hash"])
            roots.append({"run_dir":str(run.relative_to(R.ROOT)), "input_hash":R.digest(spec),
                          "requests_hash":meta["requests_hash"], "identity":meta["identity"]})
    allowance, prompt, completion = 20, 512000, 16384
    auth = {"schema":"BerkshireFlashAuthorization.v1", "approved":True, "approved_by":"user",
        "authorization_record":policy["authorization_record"], "standing_policy":grant,
        "model_id":policy["model_id"], "endpoint":policy["endpoint"],
        "freeze_times":sorted({s["freeze_at"] for s in specs}), "input_hashes":[R.digest(s) for s in specs],
        "authorized_roles":list(R.ROLES), "output_contract":S.SCHEMA,
        "request_hashes":requests, "structured_contract_hashes":sorted(contracts),
        "allow_derived_leader_requests":True, "host_code_sha256":R.file_hash(H.__file__),
        "research_code_sha256":R.file_hash(R.__file__), "max_requests":allowance,
        "max_input_tokens":allowance*prompt, "max_output_tokens":allowance*completion,
        "max_prompt_tokens":prompt, "max_completion_tokens":completion, "max_tool_rounds":0,
        "response_timeout_seconds":300, "max_cost_usd":None, "cost_ceiling_removed_by_user":True,
        "workers":1, "retries":0, "fallback":False}
    save(root / "authorization.json", auth)
    save(root / "release.json", {"schema":"BerkshireGoalPilotRelease.v1", "standing_policy":grant,
        "runs":roots, "capital_sha256":R.file_hash(R.ROOT / policy["initial_experiment"]["capital_protocol"]),
        "outcomes_read":False, "formal_purchase_enabled":False,
        "financial_recovery_reason":"Prior numerical growth assertion lacks same-period source support; retain old raw and calculations, regenerate this role under corrected source-view/prompt, do not replace all research."})
    return {"prepared_runs":len(roots), "new_model_calls":0,
            "completed_reused_roles":{str(p.parent.relative_to(root)):R.status(p.parent)["completed"] for p in root.glob("*/*/run.json")}}


def execution_paths(root):
    pointer = root / "active-execution.json"
    settings = R.parse_response(pointer.read_bytes()) if pointer.exists() else {}
    auth = (root / settings.get("authorization_file", "authorization.json")).resolve()
    reservation = (root / settings.get("reservation_subdirectory", "dispatch-reservations")).resolve()
    R.require(auth.is_relative_to(root) and reservation.is_relative_to(root), "EXECUTION_CONTEXT_OUTSIDE_PILOT")
    return auth, reservation


def run_role(root, run, role, credentials, *, correction=None):
    auth_path, reservation = execution_paths(root)
    auth = R.parse_response(auth_path.read_bytes())
    _, spec, _ = R._load(run)
    H.validate_authorization(auth, spec)
    reservation.mkdir(parents=True, exist_ok=True)
    with (reservation / "batch.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        values = load_credentials(credentials, ("DEEPSEEK_API_KEY",))
        R.require(bool(values["DEEPSEEK_API_KEY"]), "MODEL_CREDENTIAL_MISSING")
        try:
            return H.run_role(run, role, auth, reservation, values["DEEPSEEK_API_KEY"], correction=correction)
        except R.ContractError as exc:
            if str(exc) != "MATERIAL_REVIEW_REQUIRED":
                raise
            return {"role":role, "state":"RESPONSE_SAVED_READY_FOR_LOCAL_REVIEW", "new_authorization_required":False}


def correct_report(root, run, notes, credentials, role):
    """One diagnosed same-source correction; never discard a paid response."""
    R.require(role in (R.LEAD, R.QUANT), "CORRECTION_ROLE_NOT_SUPPORTED")
    R.require(notes.is_file(), "CORRECTION_NOTES_REQUIRED")
    raw = run / (role + ".raw")
    prefix = "leader" if role == R.LEAD else role
    instruction = R.parse_response(notes.read_bytes())["instruction"]
    if not raw.exists():
        # Resume a local preparation failure only. A provider attempt needs
        # its own outcome diagnosis, never an automatic second request.
        staged = [R.parse_response(p.read_bytes()) for p in run.glob(prefix+"-correction.*.json")]
        matching = [c for c in staged if c["instruction"] == instruction]
        R.require(len(matching) == 1, "FAILED_LEADER_REQUIRED")
        record = matching[0]
        attempted = any(R.parse_response(p.read_bytes()).get("same_source_correction_hash") == R.digest(record)
                        for p in run.glob("provider/*/attempt.json"))
        R.require(not attempted, "CORRECTION_ALREADY_DISPATCHED_NO_BLIND_RETRY")
        return run_role(root, run, role, credentials, correction=record)
    audit = R._last_audit(run, role)
    R.require(audit is not None and audit.get("valid") is False and raw.is_file(), "FAILED_LEADER_REQUIRED")
    req = R.parse_response((run / "leader-request.json").read_bytes()) if role == R.LEAD else R.request(run, role)
    raw_hash = R.file_hash(raw)
    archived = run / (role + ".superseded." + raw_hash + ".raw")
    record = {"schema":"BerkshireSameSourceCorrection.v1", "role":role, "request_hash":req["request_hash"],
        "source_raw_path":str(archived.relative_to(R.ROOT)), "source_raw_sha256":raw_hash,
        "source_audit_sha256":R.digest(audit), "instruction":instruction,
        "new_call_limit":1, "outcomes_read":False}
    save(run / (prefix+"-correction." + R.digest(record) + ".json"), record)
    R.require(not archived.exists(), "CORRECTION_ALREADY_STAGED_NO_BLIND_RETRY")
    raw.rename(archived)
    return run_role(root, run, role, credentials, correction=record)


def correct_leader(root, run, notes, credentials):
    return correct_report(root, run, notes, credentials, R.LEAD)


def review(root, run, role, notes):
    req = R.request(run, role) if role != R.LEAD else R.parse_response((run / "leader-request.json").read_bytes())
    audit = R._last_audit(run, role)
    if audit is None:
        raise R.ContractError("REVIEW_REQUIRES_SAVED_RESPONSE")
    R.require(audit.get("machine_valid") is True, "REPAIR_MACHINE_ERRORS_FIRST")
    record = S.review_template(audit["raw_hash"], req, audit["rendered_report"])
    record.update(reviewer="Codex local source-bound research review", checks=R.parse_response(notes.read_bytes())["checks"])
    path = run / (role+".material-review."+R.digest(record)+".json")
    save(path, record)
    checked = R.revalidate(run, role, material_review=path)
    R.require(checked["valid"], checked["error"] or "MATERIAL_REVIEW_FAILED")
    _, reservation = execution_paths(root)
    H._resolve_local_revalidation(reservation, run, role)
    return {"role":role, "state":"REVIEWED", "new_model_calls":0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run-role", "correct-leader", "correct-role", "review", "share", "status", "freeze"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--business-source", type=Path)
    parser.add_argument("--day")
    parser.add_argument("--arm", default="native_four", choices=("native_four", "with_alpha"))
    parser.add_argument("--role", choices=R.ROLES)
    parser.add_argument("--notes", type=Path)
    parser.add_argument("--credential-file", type=Path, default=R.ROOT.parent.parent / "config/api-keys.env")
    args = parser.parse_args()
    root = args.root.resolve()
    R.require(root.is_relative_to(R.ROOT / "local"), "PILOT_OUTSIDE_NATIVE_LOCAL")
    run = root / (args.day or "") / args.arm
    if args.action == "prepare":
        value = prepare(root, args.source.resolve(), args.business_source.resolve())
    elif args.action == "run-role":
        value = run_role(root, run, args.role, args.credential_file)
    elif args.action == "correct-leader":
        value = correct_leader(root, run, args.notes, args.credential_file)
    elif args.action == "correct-role":
        value = correct_report(root, run, args.notes, args.credential_file, args.role)
    elif args.action == "review":
        value = review(root, run, args.role, args.notes)
    elif args.action == "share":
        value = H.reuse_native_role(root / args.day / "native_four", root / args.day / "with_alpha", args.role)
    elif args.action == "freeze":
        policy = R.parse_response(POLICY.read_bytes())
        release = T.freeze_lists(root, R.ROOT / policy["initial_experiment"]["capital_protocol"], root / "frozen-lists.json")
        value = {"frozen_lists":len(release["lists"]), "outcomes_read":False}
    else:
        value = {str(p.parent.relative_to(root)):R.status(p.parent) for p in root.glob("*/*/run.json")}
    print(json.dumps(value, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (R.ContractError, OSError) as error:
        # Never echo credential-bearing request objects or environment values.
        print(json.dumps({"error":str(error) if isinstance(error, R.ContractError) else type(error).__name__}))
        raise SystemExit(1)
