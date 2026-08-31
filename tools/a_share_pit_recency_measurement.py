"""Thin, local measurement binding for the eight approved recency arms.

No selection, prices, costs, settlement rules, or statistics are implemented
here.  ``build_arm_input`` creates a NEW input, never edits an old release.
``measure_arm`` is dry-run by default and delegates every economic calculation
to the explicitly released candidate-event engine.  The caller owns artifact file hashes,
user authorization, immutable publication, and candidate/data-production receipts.

Release contract (all hashes use the engine's ASCII canonical JSON):
  schema_version=RELEASE_SCHEMA, arm_id, sample_mode (smoke2/pilot20),
  candidate_owner_commit, execution_fork={repository, commit,
    upstream_repository, upstream_commit},
  code_files_sha256={each path in CODE_FILES: SHA256},
  baseline_engine={commit, file_sha256}, baseline_protocol_sha256,
  source_input_sha256, candidate_artifacts_sha256, input_sha256,
  protocol_sha256, measurement_authorization_sha256,
  expected_periods=[YYYYMMDD,...], expected_candidate_slots,
  paper_only=true, formal_purchase_enabled=false, release_sha256.

Authorization contract:
  schema_version=AUTHORIZATION_SCHEMA, approved_by='user', outcome_only=true,
  candidate_owner_commit, source_input_sha256, approved_measurements=[{
    arm_id, sample_mode, input_sha256, candidate_artifacts_sha256,
    protocol_body_sha256}], authorization_sha256.
``protocol_body_sha256`` removes ONLY the nested policy authorization
hashes, not the policies, evidence sets, or any economic parameter.  This
avoids circular hashing and does not transplant an old authorization's scope.
Additional descriptive release/authorization fields are hash-bound too.
"""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import re
from typing import Any

from tools import a_share_candidate_event_study as E


RELEASE_SCHEMA = "AsharePITRecencyMeasurementRelease.v1"
AUTHORIZATION_SCHEMA = "AsharePITRecencyMeasurementAuthorization.v1"
INPUT_SCHEMA = "AsharePITRecencyMeasurementInput.v1"
ARM_IDS = frozenset(("ORIGINAL", "MEAN5", "EWMA5_H1", "EWMA5_H2", "EWMA5_H3",
                     "MEDIAN5", "LATEST1", "ANNUAL_REVIEW"))
SAMPLE_SIZES = {"smoke2": 2, "pilot20": 20}
ENGINE_PATH = "tools/a_share_candidate_event_study.py"
CODE_FILES = frozenset((ENGINE_PATH, "tools/a_share_pit_recency_measurement.py",
                        "tests/test_a_share_pit_recency_measurement.py"))
REVISION_CODE_FILES = CODE_FILES | {"tests/test_a_share_candidate_event_study.py"}
REVISION_SCHEMA = "BerkshirePreEntryGiftMeasurementRevision.v1"
POLICY_KEYS = ("cash_precision_policy", "non_implemented_dividend_policy", "pre_entry_share_gift_policy")
LOCAL_PLACEHOLDER_CODES = frozenset(("DAILY_PATH_INCOMPLETE", "LIMIT_ROW_MISSING", "PRE_ENTRY_CLOSE_MISSING",
                                    "DIVIDEND_ROWS_MISSING", "INVALID_DATE"))
EVIDENCE_ORDERS = {
    "suspension_evidence": ("ts_code", "trade_date", "raw_row_sha256"),
    "missing_suspension_evidence": ("ts_code", "trade_date", "provider_response_sha256"),
    "corporate_action_evidence": ("ts_code", "ex_date", "raw_row_sha256"),
}
_check = E._release_check
canonical_sha256 = E._artifact_sha256


def _self_hash(value: dict[str, Any], field: str) -> str:
    expected = canonical_sha256({key: item for key, item in value.items() if key != field})
    _check(E._sha(value.get(field)) and value[field] == expected, f"{field} mismatch")
    return expected


def protocol_body_sha256(protocol: dict[str, Any]) -> str:
    """All protocol content except outcome-policy authorization links."""
    body = copy.deepcopy(protocol)
    for key in POLICY_KEYS:
        if isinstance(body.get(key), dict):
            body[key].pop("authorization_sha256", None)
    return canonical_sha256(body)


def _economic_protocol(protocol: dict[str, Any]) -> dict[str, Any]:
    body = copy.deepcopy(protocol)
    for key in EVIDENCE_ORDERS:
        body.pop(f"approved_{key}_sha256", None)
    for key in ("revision", "experiment_id", "previous_event_protocol_sha256", "expected_period_count"):
        body.pop(key, None)
    for key in POLICY_KEYS:
        if isinstance(body.get(key), dict):
            body[key].pop("authorization_sha256", None)
    return body


def _validate_measurement_revision(protocol: dict[str, Any], baseline: dict[str, Any],
                                   release: dict[str, Any], authorization: dict[str, Any]) -> bool:
    """Allow only an explicit horizon amendment and the narrowly evidenced repair."""
    revision = authorization.get("measurement_revision")
    current, original = _economic_protocol(protocol), _economic_protocol(baseline)
    if revision is None:
        _check("measurement_revision_sha256" not in release and current == original, "economic protocol changed")
        return False
    _check(isinstance(revision, dict) and revision.get("schema_version") == REVISION_SCHEMA
           and revision.get("approved_by") == "user" and revision.get("outcome_only") is True
           and revision.get("candidate_membership_or_order_modified") is False
           and revision.get("source_values_modified") is False
           and revision.get("allowed_protocol_changes") == ["horizons_sessions", "pre_entry_share_gift_policy"],
           "unapproved measurement revision")
    _check(revision.get("candidate_owner_commit") == release["candidate_owner_commit"]
           and revision.get("baseline_engine") == release["baseline_engine"]
           and revision.get("baseline_protocol_sha256") == canonical_sha256(baseline)
           and release.get("measurement_revision_sha256") == canonical_sha256(revision), "measurement revision binding drift")
    _check(current.get("horizons_sessions") == revision.get("horizons_sessions")
           and current.get("pre_entry_share_gift_policy") == revision.get("pre_entry_share_gift_policy"),
           "unapproved horizon or pre-entry gift interpretation")
    _check(revision.get("placeholder_policy") == {
        "maximum_unresolved_companies": 1, "unknown_return": None,
        "complete_aggregate_when_missing": False, "second_company_or_structural_error": "STOP",
        "local_error_codes": sorted(LOCAL_PLACEHOLDER_CODES)}, "unapproved placeholder scope")
    current["horizons_sessions"] = original["horizons_sessions"]
    current.pop("pre_entry_share_gift_policy", None)
    _check(current == original, "economic protocol changed beyond the approved measurement revision")
    return True


def local_placeholder_issues(run: dict[str, Any], revision: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """Isolate missing local outcomes, never core/preflight/precision errors or zeros.

    The caller must enforce the ONE-company budget across the entire batch,
    including persisted results on resume. Original results remain BLOCKED.
    """
    if revision is None or run.get("status") != "BLOCKED" or run.get("alarms"):
        return None
    result = run.get("result", {})
    if result.get("execution_error") or not result.get("events"):
        return None
    rows = [row for row in result["events"] if row.get("status") == "BLOCKED"]
    if not rows:
        return None
    for row in rows:
        blocker = row.get("blocker") or {}
        code, detail = blocker.get("code"), blocker.get("detail", "")
        if code not in LOCAL_PLACEHOLDER_CODES or (code == "INVALID_DATE" and not str(detail).startswith("dividend.")):
            return None
        if row.get("net_return") is not None or not isinstance(row.get("symbol"), str):
            return None
    return [{key: copy.deepcopy(row.get(key)) for key in ("as_of", "symbol", "horizon_sessions", "blocker", "net_return")}
            for row in rows]


def evidence_hashes(payload: dict[str, Any]) -> dict[str, str]:
    """Hash complete per-arm evidence lists; this function grants no approval."""
    hashes = {}
    for key, order in EVIDENCE_ORDERS.items():
        records = []
        for symbol, security in payload["securities"].items():
            _check(isinstance(security, dict), f"invalid security block: {symbol}")
            rows = security.get(key, [])
            _check(isinstance(rows, list), f"invalid evidence array: {symbol}:{key}")
            for row in rows:
                _check(isinstance(row, dict) and row.get("ts_code") == symbol
                       and all(isinstance(row.get(field), str) for field in order),
                       f"invalid evidence identity: {symbol}:{key}")
                records.append(row)
        hashes[f"approved_{key}_sha256"] = canonical_sha256(
            sorted(records, key=lambda row: tuple(row[field] for field in order)))
    return hashes


def _source_evidence_check(payload: dict[str, Any], protocol: dict[str, Any]) -> None:
    symbols = set(payload["securities"])
    interpreted, _ = E._approved_suspension_rows(payload, protocol, symbols)
    E._approved_missing_suspension_rows(payload, protocol, symbols, interpreted)
    _, audit = E._approved_action_facts(payload, protocol, symbols)
    _check(not audit.get("cash_precision_preflight", {}).get("alarms"),
           "source evidence has unresolved cash precision alarms")


def build_arm_input(source_payload: dict[str, Any], candidate_outputs: list[dict[str, Any]],
                    baseline_protocol: dict[str, Any], *, candidate_owner_commit: str,
                    sample_mode: str) -> dict[str, Any]:
    """Copy immutable source blocks and exact candidates; never choose/fill slots.

    The source contains the original 20 freeze dates, plus any newly collected
    securities. Missing selected securities remain absent for a BLOCKED data
    preflight, not silently removed from the frozen candidate denominator.
    ``required_evidence_sha256`` is a request for NEW scope binding, not approval.
    """
    _self_hash(source_payload, "input_sha256")
    _check(source_payload.get("lineage", {}).get("asv3_strategy_used") is False,
           "ASV3 strategy input is forbidden")
    _check(isinstance(candidate_owner_commit, str)
           and re.fullmatch(r"[0-9a-f]{40}", candidate_owner_commit) is not None,
           "new candidate owner must be a full git SHA")
    _check(sample_mode in SAMPLE_SIZES, "unsupported sample mode")
    source_periods = source_payload.get("periods")
    _check(isinstance(source_periods, list) and len(source_periods) == 20,
           "source must retain all 20 registered periods")
    assert isinstance(source_periods, list)
    _check(isinstance(candidate_outputs, list) and len(candidate_outputs) == SAMPLE_SIZES[sample_mode],
           "candidate period count differs from registered sample")
    _check(isinstance(source_payload.get("securities"), dict), "source securities missing")
    _source_evidence_check(source_payload, baseline_protocol)
    periods, bindings = [], []
    arm_id = None
    replay_release_sha = None
    for original, artifact in zip(source_periods, candidate_outputs):
        _check(isinstance(artifact, dict), "candidate artifact object required")
        _self_hash(artifact, "output_sha256")
        _check(artifact.get("schema_version") == "AsharePITRecencyCandidates.v1"
               and artifact.get("artifact_class") == "FORMAL"
               and artifact.get("arm_id") in ARM_IDS, "unsupported candidate artifact")
        _check(artifact.get("candidate_owner_commit") == candidate_owner_commit,
               "candidate artifact owner mismatch")
        _check(E._sha(artifact.get("replay_release_sha256")), "candidate replay release missing")
        replay_release_sha = replay_release_sha or artifact["replay_release_sha256"]
        _check(artifact["replay_release_sha256"] == replay_release_sha,
               "mixed candidate replay releases")
        arm_id = arm_id or artifact["arm_id"]
        _check(artifact["arm_id"] == arm_id, "mixed candidate arms")
        _check(artifact.get("freeze_at") == original["freeze_at"], "candidate freeze drift")
        candidates = artifact.get("candidates")
        _check(isinstance(candidates, list) and len(candidates) == 30,
               "BLOCKED: every registered period must have exactly 30 unchanged candidates")
        assert isinstance(candidates, list)
        _check(all(isinstance(row, dict) and isinstance(row.get("symbol"), str) for row in candidates),
               "invalid candidate objects")
        members = [row["symbol"] for row in candidates]
        _check(artifact.get("candidate_members_sha256") == canonical_sha256(sorted(members))
               and artifact.get("candidate_order_sha256") == canonical_sha256(members),
               "candidate membership/order hash mismatch")
        for key in ("input_sha256", "screen_output_sha256", "policy_sha256", "features_sha256"):
            _check(E._sha(artifact.get(key)), f"missing candidate provenance: {key}")
        periods.append({"as_of": original["as_of"], "freeze_at": original["freeze_at"],
                        "candidate_output_sha256": artifact["output_sha256"],
                        "candidates": copy.deepcopy(candidates)})
        bindings.append({"as_of": original["as_of"], "output_sha256": artifact["output_sha256"],
                         "candidate_objects_sha256": canonical_sha256(candidates),
                         "artifact_class": artifact["artifact_class"],
                         "candidate_owner_commit": artifact["candidate_owner_commit"],
                         "replay_release_sha256": artifact["replay_release_sha256"],
                         **{key: artifact[key] for key in ("input_sha256", "screen_output_sha256", "policy_sha256",
                                                          "features_sha256", "candidate_members_sha256", "candidate_order_sha256")}})
    symbols = {row["symbol"] for period in periods for row in period["candidates"]}
    result = {key: copy.deepcopy(source_payload[key]) for key in ("calendar_sessions", "benchmark_daily")}
    result.update(schema_version=INPUT_SCHEMA, artifact_class="TEST_ONLY", periods=periods,
                  securities={symbol: copy.deepcopy(source_payload["securities"][symbol])
                              for symbol in sorted(symbols) if symbol in source_payload["securities"]})
    result["lineage"] = {
        "asv3_strategy_used": False, "arm_id": arm_id, "sample_mode": sample_mode,
        "candidate_owner_commit": candidate_owner_commit, "source_input_sha256": source_payload["input_sha256"],
        "candidate_replay_release_sha256": replay_release_sha,
        "source_lineage": copy.deepcopy(source_payload["lineage"]),
        "candidate_artifacts_sha256": canonical_sha256(candidate_outputs), "candidate_artifacts": bindings,
        "source_security_blocks_sha256": {symbol: canonical_sha256(block) for symbol, block in result["securities"].items()},
        "required_evidence_sha256": evidence_hashes(result),
        "candidate_membership_or_order_modified": False, "source_values_modified": False,
    }
    E._validate(result, baseline_protocol)  # Contract only: no price path or return calculation.
    result["input_sha256"] = canonical_sha256(result)
    return result


def validate_arm_release(payload: dict[str, Any], protocol: dict[str, Any], release: dict[str, Any],
                         authorization: dict[str, Any], baseline_protocol: dict[str, Any], *,
                         repository_root: Path | None = None) -> dict[str, Any]:
    """Verify canonical artifacts and live fork identity, without computing returns.

    Caller must load these exact objects through its frozen file/receipt checks;
    this in-memory boundary does not invent file paths or generate authorizations.
    """
    _self_hash(payload, "input_sha256")
    release_sha = _self_hash(release, "release_sha256")
    auth_sha = _self_hash(authorization, "authorization_sha256")
    lineage = payload.get("lineage", {})
    _check(payload.get("schema_version") == INPUT_SCHEMA and lineage.get("asv3_strategy_used") is False,
           "not a new Berkshire recency input")
    _check(release.get("schema_version") == RELEASE_SCHEMA and release.get("paper_only") is True
           and release.get("formal_purchase_enabled") is False, "unapproved release or purchase posture")
    mode, arm = release.get("sample_mode"), release.get("arm_id")
    _check(mode in SAMPLE_SIZES and arm in ARM_IDS and lineage.get("sample_mode") == mode
           and lineage.get("arm_id") == arm, "release arm/sample mismatch")
    assert isinstance(mode, str)
    _check(type(protocol.get("expected_period_count")) is int
           and protocol["expected_period_count"] == SAMPLE_SIZES[mode], "protocol sample count mismatch")
    owner = release.get("candidate_owner_commit")
    _check(isinstance(owner, str) and re.fullmatch(r"[0-9a-f]{40}", owner) is not None
           and owner != E.CANDIDATE_OWNER_COMMIT and owner == lineage.get("candidate_owner_commit"),
           "new candidate owner missing; old candidate identity cannot be reused")
    replay_release_sha = lineage.get("candidate_replay_release_sha256")
    _check(E._sha(replay_release_sha), "candidate replay release identity missing")
    for key, expected in (("input_sha256", payload["input_sha256"]),
                          ("protocol_sha256", canonical_sha256(protocol)),
                          ("baseline_protocol_sha256", canonical_sha256(baseline_protocol)),
                          ("source_input_sha256", lineage.get("source_input_sha256")),
                          ("candidate_artifacts_sha256", lineage.get("candidate_artifacts_sha256")),
                          ("measurement_authorization_sha256", auth_sha)):
        _check(E._sha(expected) and release.get(key) == expected, f"release binding mismatch: {key}")
    revised = _validate_measurement_revision(protocol, baseline_protocol, release, authorization)
    _check(authorization.get("schema_version") == AUTHORIZATION_SCHEMA and authorization.get("approved_by") == "user"
           and authorization.get("outcome_only") is True and authorization.get("candidate_owner_commit") == owner
           and authorization.get("source_input_sha256") == lineage["source_input_sha256"],
           "measurement authorization has the wrong input/owner/scope")
    expected_measurement = {"arm_id": arm, "sample_mode": mode, "input_sha256": payload["input_sha256"],
                            "candidate_artifacts_sha256": lineage["candidate_artifacts_sha256"],
                            "protocol_body_sha256": protocol_body_sha256(protocol)}
    approved = authorization.get("approved_measurements")
    _check(isinstance(approved, list) and approved.count(expected_measurement) == 1,
           "this precise arm/input/protocol is not authorized")
    for key in POLICY_KEYS:
        if key in protocol:
            _check(protocol[key].get("authorization_sha256") == auth_sha, f"old authorization scope reused: {key}")
    _check(evidence_hashes(payload) == lineage.get("required_evidence_sha256"), "per-arm evidence drift")
    for key, digest in evidence_hashes(payload).items():
        _check(protocol.get(key) == digest, f"per-arm evidence not bound: {key}")
    E._validate(payload, protocol)
    periods = payload["periods"]
    _check(len(periods) == SAMPLE_SIZES[mode] and all(len(period["candidates"]) == 30 for period in periods)
           and release.get("expected_periods") == [period["as_of"] for period in periods]
           and type(release.get("expected_candidate_slots")) is int
           and release["expected_candidate_slots"] == len(periods) * 30, "registered denominator/date drift")
    _check(lineage.get("source_security_blocks_sha256") == {symbol: canonical_sha256(block)
           for symbol, block in payload["securities"].items()}, "immutable security blocks changed")
    bindings = lineage.get("candidate_artifacts")
    _check(isinstance(bindings, list) and len(bindings) == len(periods), "candidate receipt count mismatch")
    for period, binding in zip(periods, bindings):
        _check(isinstance(binding, dict) and binding.get("artifact_class") == "FORMAL"
               and binding.get("candidate_owner_commit") == owner
               and binding.get("replay_release_sha256") == replay_release_sha,
               "candidate publication identity drift")
        _check(binding.get("as_of") == period["as_of"] and binding.get("output_sha256") == period["candidate_output_sha256"]
               and binding.get("candidate_objects_sha256") == canonical_sha256(period["candidates"]),
               "candidate objects changed after freeze")
    execution, engine, hashes = release.get("execution_fork", {}), release.get("baseline_engine", {}), release.get("code_files_sha256")
    commit = execution.get("commit")
    _check(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit) is not None
           and execution.get("repository") == E.FORK_REPOSITORY
           and execution.get("upstream_repository") == E.UPSTREAM_REPOSITORY
           and execution.get("upstream_commit") == E.UPSTREAM_COMMIT, "fork execution identity mismatch")
    assert isinstance(commit, str)
    code_files = REVISION_CODE_FILES if revised else CODE_FILES
    _check(isinstance(hashes, dict) and set(hashes) == code_files, "measurement code hashes incomplete")
    root = (repository_root or Path(__file__).resolve().parents[1]).resolve()
    _check(E._git_output(root, "rev-parse", "HEAD").decode().strip() == commit, "execution HEAD mismatch")
    _check(E._git_output(root, "config", "--get", "remote.origin.url").decode().strip() in E.ACCEPTED_ORIGIN_URLS,
           "not the approved Berkshire fork")
    for ancestor in (E.UPSTREAM_COMMIT, owner, engine.get("commit")):
        _check(isinstance(ancestor, str) and re.fullmatch(r"[0-9a-f]{40}", ancestor) is not None, "invalid ancestor")
        assert isinstance(ancestor, str)
        E._git_output(root, "merge-base", "--is-ancestor", ancestor, commit)
    _check(not E._git_output(root, "status", "--porcelain=v1", "-z", "--untracked-files=no"), "tracked fork is dirty")
    changed = E._git_output(root, "diff", "--name-only", "--no-renames", "-z", f"{owner}..{commit}", "--")
    _check(set(filter(None, changed.decode().split("\0"))) <= (code_files if revised else code_files - {ENGINE_PATH}),
           "candidate code changed after frozen owner")
    assert isinstance(hashes, dict)
    for path in code_files:
        _check(E._sha(hashes[path]) and hashlib.sha256(E._bounded_file(root / path, E.MAX_COMPRESSED_BYTES)).hexdigest() == hashes[path]
               and hashlib.sha256(E._git_output(root, "show", f"{commit}:{path}")).hexdigest() == hashes[path],
               f"live/committed measurement code mismatch: {path}")
    _check(engine.get("file_sha256") == hashlib.sha256(E._git_output(root, "show", f"{engine['commit']}:{ENGINE_PATH}")).hexdigest(),
           "original economic engine reference drift")
    _check(revised or engine.get("file_sha256") == hashes[ENGINE_PATH],
           "economic engine differs from the original frozen implementation")
    return {"release": release, "input": payload, "protocol": protocol,
            "result_lineage": {"release_sha256": release_sha, "execution_fork": execution,
                               "candidate_owner_commit": owner, "input_sha256": payload["input_sha256"],
                               "candidate_replay_release_sha256": replay_release_sha,
                               "protocol_sha256": release["protocol_sha256"],
                               "measurement_authorization_sha256": auth_sha,
                               "source_input_sha256": lineage["source_input_sha256"],
                               "candidate_artifacts_sha256": lineage["candidate_artifacts_sha256"],
                               "arm_id": arm, "sample_mode": mode}}


def _preflight(context: dict[str, Any]) -> list[dict[str, Any]]:
    payload, protocol = context["input"], context["protocol"]
    symbols = {row["symbol"] for period in payload["periods"] for row in period["candidates"]}
    interpreted, _ = E._approved_suspension_rows(payload, protocol, symbols)
    E._approved_missing_suspension_rows(payload, protocol, symbols, interpreted)
    _, actions = E._approved_action_facts(payload, protocol, symbols)
    context["cash_precision_preflight"] = actions.get("cash_precision_preflight")
    context["non_implemented_dividend_audit"] = E._non_implemented_dividend_audit(
        payload, protocol.get("non_implemented_dividend_policy"), symbols)
    alarms = copy.deepcopy((actions.get("cash_precision_preflight") or {}).get("alarms", []))
    if context["non_implemented_dividend_audit"]:
        alarms.extend(row for row in context["non_implemented_dividend_audit"]["rows"] if row["disposition"] == "BLOCKED")
    sessions = payload["calendar_sessions"]
    for period in payload["periods"]:
        index = sessions.index(period["as_of"])
        final_index = index + 1 + max(protocol["horizons_sessions"])
        if final_index >= len(sessions) or sessions[final_index] > protocol["cutoff_date"]:
            alarms.append({"as_of": period["as_of"], "code": "HORIZON_NOT_MATURE"})
            continue
        for candidate in period["candidates"]:
            symbol = candidate["symbol"]
            try:
                security = payload["securities"].get(symbol)
                E._need(isinstance(security, dict), "SECURITY_OUTCOME_MISSING", symbol)
                assert isinstance(security, dict)
                E._coverage(security, "dividend", period["as_of"])
                for api in ("daily", "stk_limit", "suspend_d"):
                    for day in (period["as_of"], sessions[final_index]):
                        E._coverage(security, api, day)
            except E.OutcomeBlocked as exc:
                alarms.append({"as_of": period["as_of"], "symbol": symbol, "code": exc.code, "detail": exc.detail})
    return alarms


def measure_arm(payload: dict[str, Any], protocol: dict[str, Any], release: dict[str, Any],
                authorization: dict[str, Any], baseline_protocol: dict[str, Any], *,
                repository_root: Path | None = None, execute: bool = False,
                existing_result: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate first; dry-run by default. Caller persists the returned audit.

    A trusted coverage failure has zero calculated returns and the original
    denominator. A saved result is structurally revalidated, never re-priced.
    """
    context = validate_arm_release(payload, protocol, release, authorization, baseline_protocol,
                                   repository_root=repository_root)
    response = {"schema_version": "AsharePITRecencyMeasurementRun.v1", "arm_id": release["arm_id"],
                "sample_mode": release["sample_mode"], "release_sha256": release["release_sha256"],
                "expected_period_count": len(payload["periods"]), "expected_candidate_slots": release["expected_candidate_slots"],
                "expected_event_count": release["expected_candidate_slots"] * len(protocol["horizons_sessions"]),
                "returns_computed": 0, "events_evaluated": 0, "reused_existing_result": False,
                "model_calls_made": 0, "network_calls_made": 0, "formal_purchase_enabled": False}
    try:
        alarms = _preflight(context)
    except (E.StudyContractError, E.OutcomeBlocked) as exc:
        alarms = [{"code": "EVIDENCE_PREFLIGHT_BLOCKED", "detail": str(exc)}]
    if alarms:
        return {**response, "status": "BLOCKED", "alarms": alarms}
    if existing_result is not None:
        E._validate_saved_result(existing_result, context)
        return {**response, "status": existing_result["status"], "reused_existing_result": True,
                "result": copy.deepcopy(existing_result)}
    if not execute:
        return {**response, "status": "DRY_RUN_VERIFIED"}
    try:
        result = E.run_study(payload, protocol)
    except E.StudyContractError as exc:
        # The engine raises contract failures before constructing any events;
        # individual outcome failures are already retained in its event result.
        return {**response, "status": "BLOCKED", "alarms": [{"code": "ENGINE_CONTRACT_BLOCKED", "detail": str(exc)}]}
    result.update(lineage=context["result_lineage"], paper_only=True)
    result["result_sha256"] = canonical_sha256(result)
    E._validate_saved_result(result, context)
    return {**response, "status": result["status"], "events_evaluated": result["event_count"],
            "returns_computed": sum(row["status"] != "BLOCKED" for row in result["events"]), "result": result}


def economic_results_sha256(result: dict[str, Any]) -> str:
    """Exact economic projection, ignoring only candidate/wrapper identities.

    Used for the rank-only negative control, not for checking release identity.
    Preserve every economic event/audit value and sort by event identity so a
    mere candidate reordering cannot look like a change in equal-weight returns.
    """
    def without_identity(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: without_identity(item) for key, item in value.items()
                    if key not in {"candidate_rank", "candidate_output_sha256", "authorization_sha256"}}
        if isinstance(value, list):
            return [without_identity(item) for item in value]
        return value
    body = {key: copy.deepcopy(result[key]) for key in (
        "status", "frozen_period_count", "frozen_candidate_slots", "event_count", "status_counts",
        "blocked_event_reason_counts", "entry_unavailable_reason_counts", "blocked_symbols",
        "period_horizon_summaries", "horizon_summaries")}
    body["events"] = sorted((without_identity(row) for row in result["events"]),
                            key=lambda row: (row["as_of"], row["horizon_sessions"], row["symbol"]))
    return canonical_sha256(body)


def reproduce_baseline(payload: dict[str, Any], protocol: dict[str, Any],
                       reference_result: dict[str, Any], *, execute: bool = False) -> dict[str, Any]:
    """TEST_ONLY exact old-input replay; parent verifies the archived release.

    Unlike the rank control, this requires full equality after stripping just
    the old wrapper's lineage, paper_only, and result hash. No price path runs
    unless execute=True. Use the ORIGINAL old input, not the new expanded input.
    """
    _self_hash(payload, "input_sha256")
    _self_hash(reference_result, "result_sha256")
    old_lineage = reference_result.get("lineage", {})
    _check(old_lineage.get("input", {}).get("input_sha256") == payload["input_sha256"]
           and old_lineage.get("protocol", {}).get("protocol_sha256") == canonical_sha256(protocol),
           "archived baseline input/protocol binding mismatch")
    E._validate(payload, protocol)
    if not execute:
        return {"status": "DRY_RUN_VERIFIED", "artifact_class": "TEST_ONLY", "returns_computed": 0}
    result = E.run_study(payload, protocol)
    original = {key: value for key, value in reference_result.items() if key not in {"lineage", "paper_only", "result_sha256"}}
    _check(canonical_sha256(result) == canonical_sha256(original), "baseline exact reproduction failed")
    return {"status": "EXACT_REPRODUCTION", "artifact_class": "TEST_ONLY", "returns_computed": result["event_count"],
            "pure_result_sha256": canonical_sha256(result), "economic_results_sha256": economic_results_sha256(result)}
