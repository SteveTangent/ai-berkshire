"""Replay approved recency candidates from immutable, already released PIT screens.

No outcomes, credentials, network, ASV3 strategy services, or economic execution
are read here. The original screen/Top30 remain the audit baseline.
"""
from __future__ import annotations

import argparse
import fcntl
import gzip
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any

import a_share_pit_quality_screen as screen
import a_share_pit_recency as recency

FORK = Path(__file__).resolve().parents[1]
SCHEMA = "AsharePITRecencyReplayRelease.v1"
UPSTREAM_REPOSITORY = "https://github.com/xbtlin/ai-berkshire.git"
CODE_PATHS = (
    "skills/quality-screen.md",
    "tools/a_share_pit_quality_screen.py",
    "tools/a_share_pit_top30.py",
    "config/a_share_pit_top30_policy.json",
    "tools/a_share_pit_recency.py",
    "config/a_share_pit_recency_policy.json",
    "tools/a_share_pit_recency_replay.py",
    "tests/test_a_share_pit_recency.py",
    "tests/test_a_share_pit_recency_replay.py",
)


def require(ok: bool, code: str) -> None:
    if not ok:
        raise screen.InputContractError(code)


def inside(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    require(path.is_relative_to(root.resolve()), "path_outside_project")
    return path


def read(path: Path) -> dict[str, Any]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as handle:
        value = json.load(handle)
    require(isinstance(value, dict), "expected_json_object")
    return value


def verify_hash(value: dict[str, Any], field: str) -> None:
    require(value.get(field) == screen.canonical_sha256({k: v for k, v in value.items() if k != field}), "invalid_" + field)


def write(path: Path, value: dict[str, Any], *, checkpoint: bool = False) -> None:
    """Atomic artifact writes; immutable outputs are never replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not checkpoint:
        require(read(path) == value, "immutable_output_conflict")
        return
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    if path.suffix == ".gz":
        raw = gzip.compress(raw, mtime=0)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".recency-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        if checkpoint:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def binding(root: Path, path: Path) -> dict[str, str]:
    return {"path": str(path.relative_to(root)), "file_sha256": screen._file_sha256(path)}


def prepare(root: Path, manifest_path: Path) -> dict[str, Any]:
    manifest = read(manifest_path)
    require(manifest.get("schema_version") == "UpstreamBerkshireRecencyExperiment.v1" and manifest.get("approved_by") == "user", "unapproved_recency_experiment")
    require(manifest.get("original_screen_unchanged") is True and manifest.get("maximum_candidates") == 30, "screen_or_capacity_scope_changed")
    for key in ("sector_affects_membership_or_rank", "quarterly_data_affects_this_annual_experiment", "automatic_retry_allowed", "fallback_allowed", "model_calls_allowed", "formal_purchase_enabled"):
        require(manifest.get(key) is False, "unapproved_scope_" + key)
    screen._verify_repository_lineage(FORK)
    for path in CODE_PATHS:
        screen._verify_committed_path(FORK, path)
    baseline = manifest["baseline_candidate_receipt"]
    receipt_path = inside(root, baseline["path"])
    require(screen._file_sha256(receipt_path) == baseline["file_sha256"], "baseline_receipt_drift")
    receipt = read(receipt_path)
    verify_hash(receipt, "receipt_sha256")
    require(receipt["fork_commit"] == manifest["baseline_candidate_owner_commit"], "baseline_owner_mismatch")
    require(manifest["upstream_commit"] == screen.LOCKED_UPSTREAM_COMMIT and manifest["upstream_repository"] == UPSTREAM_REPOSITORY and manifest["fork_repository"] == screen.APPROVED_FORK_REPOSITORY, "repository_identity_mismatch")
    require(receipt["adapter_sha256"] == screen._file_sha256(FORK / screen.ADAPTER_PATH), "original_adapter_changed")
    require(receipt["reducer_sha256"] == screen._file_sha256(FORK / "tools/a_share_pit_top30.py"), "original_reducer_changed")
    dates = manifest["dates"]
    require(dates == sorted(set(dates)) and len(dates) == receipt["candidate_period_count"], "date_set_mismatch")
    periods = []
    for date, entry in zip(dates, receipt["entries"], strict=True):
        require(entry["as_of"].replace("-", "") == date, "baseline_date_mismatch")
        export_path = inside(root, manifest["input_revision_root"] + "/" + date + "/export.json")
        export = read(export_path)
        require(export["input_sha256"] == entry["input_sha256"], "released_input_mismatch")
        artifacts = {item["path"]: item for item in export["artifact_files"]}
        input_binding = artifacts[export["input_path"]]
        screen_binding = next(item for item in entry["artifact_files"] if item["path"].endswith("/screen.json.gz"))
        top30_binding = next(item for item in entry["artifact_files"] if item["path"].endswith("/top30.json"))
        for item in (input_binding, screen_binding, top30_binding):
            require(screen._file_sha256(inside(root, item["path"])) == item["file_sha256"], "source_artifact_drift")
        periods.append({"date": date, "freeze_at": entry["freeze_at"], "input": input_binding, "screen": screen_binding, "baseline_top30": top30_binding, "input_sha256": entry["input_sha256"], "screen_output_sha256": entry["screen_output_sha256"], "baseline_output_sha256": entry["output_sha256"]})
    policy = recency.validate_policy(read(FORK / "config/a_share_pit_recency_policy.json"))
    body = {
        "schema_version": SCHEMA, "approved_by": "user", "scope": "ANNUAL_RECENCY_ONLY_NOT_FULL_ALPHA",
        "execution_commit": screen._git_head(FORK), "source_candidate_owner_commit": receipt["fork_commit"],
        "manifest": binding(root, manifest_path), "baseline_receipt": baseline,
        "code_sha256": {path: screen._file_sha256(FORK / path) for path in CODE_PATHS},
        "policy": policy, "periods": periods,
        "output_root": manifest["output_root"], "smoke_count": manifest["smoke_count"],
        "sample_posture": manifest["sample_posture"], "formal_purchase_enabled": False,
    }
    return {**body, "release_sha256": screen.canonical_sha256(body)}


def verify_checkpoint(root: Path, release: dict[str, Any], period: dict[str, Any], item: dict[str, Any], folder: Path) -> None:
    verify_hash(item, "receipt_sha256")
    require(item.get("release_sha256") == release["release_sha256"] and item.get("date") == period["date"]
            and item.get("freeze_at") == period["freeze_at"] and item.get("source_input_sha256") == period["input_sha256"]
            and item.get("original_candidates_exact") is True, "checkpoint_identity_drift")
    arm_ids = [arm["arm_id"] for arm in release["policy"]["arms"]]
    expected_paths = {str((folder / (arm + ".json")).relative_to(root)) for arm in arm_ids}
    expected_paths.add(str((folder / "features.json.gz").relative_to(root)))
    files = item.get("artifact_files", [])
    require(len(files) == len(expected_paths) and {entry["path"] for entry in files} == expected_paths, "checkpoint_artifact_inventory")
    require([arm.get("arm_id") for arm in item.get("arms", [])] == arm_ids, "checkpoint_arm_inventory")
    for artifact in files:
        require(screen._file_sha256(inside(root, artifact["path"])) == artifact["file_sha256"], "checkpoint_artifact_drift")
    features = read(folder / "features.json.gz")
    verify_hash(features, "output_sha256")
    require(features.get("schema_version") == recency.FEATURE_SCHEMA and features.get("input_sha256") == period["input_sha256"]
            and features.get("freeze_at") == period["freeze_at"]
            and features.get("screen_output_sha256") == period["screen_output_sha256"]
            and features.get("policy_sha256") == screen.canonical_sha256(release["policy"]), "checkpoint_feature_identity")
    for arm in item["arms"]:
        require(arm["path"] == str((folder / (arm["arm_id"] + ".json")).relative_to(root)), "checkpoint_arm_path")
        output = read(inside(root, arm["path"]))
        verify_hash(output, "output_sha256")
        require(output.get("schema_version") == recency.OUTPUT_SCHEMA and output.get("artifact_class") == "FORMAL"
                and output.get("candidate_owner_commit") == release["execution_commit"]
                and output.get("replay_release_sha256") == release["release_sha256"]
                and output.get("arm_id") == arm["arm_id"] and output.get("freeze_at") == period["freeze_at"]
                and output.get("input_sha256") == period["input_sha256"]
                and output.get("screen_output_sha256") == period["screen_output_sha256"]
                and output.get("policy_sha256") == features["policy_sha256"]
                and output.get("baseline_candidate_output_sha256") == period["baseline_output_sha256"]
                and output.get("features_sha256") == features["output_sha256"]
                and output.get("output_sha256") == arm["output_sha256"]
                and output.get("selected_count") == arm["selected_count"] == len(output.get("candidates", [])) == release["policy"]["maximum_candidates"], "checkpoint_arm_identity")
        symbols = [row["symbol"] for row in output["candidates"]]
        require(output.get("candidate_members_sha256") == screen.canonical_sha256(sorted(symbols))
                and output.get("candidate_order_sha256") == screen.canonical_sha256(symbols), "checkpoint_candidate_hashes")
        if arm["arm_id"] == "ORIGINAL":
            require(output["candidates"] == read(inside(root, period["baseline_top30"]["path"]))["candidates"], "checkpoint_original_drift")


def execute(root: Path, release: dict[str, Any], *, maximum_periods: int | None = None) -> dict[str, Any]:
    verify_hash(release, "release_sha256")
    require(release["schema_version"] == SCHEMA, "wrong_release_schema")
    manifest_path = inside(root, release["manifest"]["path"])
    require(release == prepare(root, manifest_path), "release_or_execution_identity_drift")
    require(maximum_periods is None or maximum_periods in (release["smoke_count"], len(release["periods"])), "unsupported_period_budget")
    directory = inside(root, release["output_root"]) / release["release_sha256"]
    directory.parent.mkdir(parents=True, exist_ok=True)
    with (directory.parent / "replay.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _execute_locked(root, release, directory, maximum_periods)


def _execute_locked(root: Path, release: dict[str, Any], directory: Path, maximum_periods: int | None) -> dict[str, Any]:
    require(not (directory / "blocked.json").exists(), "paused_experiment_requires_manual_resolution")
    baseline_policy = read(FORK / "config/a_share_pit_top30_policy.json")
    completed = []
    current_date = None
    try:
        for period in release["periods"][:maximum_periods]:
            current_date = period["date"]
            folder = directory / current_date
            receipt_path = folder / "receipt.json"
            if receipt_path.exists():
                item = read(receipt_path)
                verify_checkpoint(root, release, period, item, folder)
                completed.append(item)
                continue
            started = time.monotonic()
            payload = read(inside(root, period["input"]["path"]))
            original_screen = read(inside(root, period["screen"]["path"]))
            original_top30 = read(inside(root, period["baseline_top30"]["path"]))
            require(payload["payload_sha256"] == period["input_sha256"] and original_screen["output_sha256"] == period["screen_output_sha256"], "input_screen_identity_mismatch")
            verify_hash(original_screen, "output_sha256")
            verify_hash(original_top30, "output_sha256")
            require(original_top30["output_sha256"] == period["baseline_output_sha256"], "baseline_candidate_mismatch")
            features = recency.validate_and_build_features(payload, original_screen, release["policy"], baseline_policy, repository_root=FORK)
            del payload
            feature_path = folder / "features.json.gz"
            write(feature_path, features)
            files = [binding(root, feature_path)]
            arms = []
            for arm in release["policy"]["arms"]:
                arm_id = arm["arm_id"]
                result = recency.reduce_candidates(features, arm_id, release["policy"])
                require(result["selected_count"] == release["policy"]["maximum_candidates"], "registered_candidate_count_not_met")
                if arm_id == "ORIGINAL":
                    require(result["candidates"] == original_top30["candidates"], "original_candidates_not_reproduced")
                body = {k: v for k, v in result.items() if k != "output_sha256"}
                body.update({"artifact_class": "FORMAL", "candidate_owner_commit": release["execution_commit"], "replay_release_sha256": release["release_sha256"], "baseline_candidate_output_sha256": period["baseline_output_sha256"], "posture": "DEVELOPMENT_CANDIDATE_DIAGNOSTIC_NOT_FULL_ALPHA"})
                body["output_sha256"] = screen.canonical_sha256(body)
                output_path = folder / (arm_id + ".json")
                write(output_path, body)
                files.append(binding(root, output_path))
                arms.append({"arm_id": arm_id, "selected_count": body["selected_count"], "output_sha256": body["output_sha256"], "path": str(output_path.relative_to(root))})
            item = {"date": current_date, "freeze_at": period["freeze_at"], "release_sha256": release["release_sha256"], "source_input_sha256": period["input_sha256"], "original_candidates_exact": True, "arms": arms, "artifact_files": files, "elapsed_seconds": round(time.monotonic() - started, 3)}
            item["receipt_sha256"] = screen.canonical_sha256(item)
            verify_checkpoint(root, release, period, item, folder)
            write(receipt_path, item)
            completed.append(item)
            print(json.dumps({"status": "candidate_period_completed", "date": current_date, "arms": len(arms), "elapsed_seconds": item["elapsed_seconds"]}), flush=True)
            del features, original_screen, original_top30
        status = {"status": "candidates_ready" if len(completed) == len(release["periods"]) else "smoke_candidates_ready", "release_sha256": release["release_sha256"], "completed_periods": len(completed), "periods": completed, "model_calls": 0, "network_calls": 0, "return_calculations": 0}
        status["receipt_sha256"] = screen.canonical_sha256(status)
        write(directory / "progress.json", status, checkpoint=True)
        return status
    except Exception as exc:
        failure = {"status": "blocked", "date": current_date, "error_class": type(exc).__name__, "reason": str(exc) if isinstance(exc, screen.InputContractError) else "unexpected_local_execution_error", "release_sha256": release["release_sha256"], "completed_periods": len(completed), "automatic_retry_used": False, "fallback_used": False}
        write(directory / "blocked.json", failure)
        return failure


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--maximum-periods", type=int)
    args = parser.parse_args()
    root = args.project_root.resolve()
    try:
        require(not (args.prepare and args.execute), "prepare_and_execute_are_separate")
        if args.prepare:
            require(args.manifest is not None, "manifest_required")
            release = prepare(root, inside(root, str(args.manifest)))
            write(inside(root, str(args.release)), release)
            result = {"status": "release_prepared", "release_sha256": release["release_sha256"], "periods": len(release["periods"])}
        else:
            release = read(inside(root, str(args.release)))
            if not args.execute:
                require(release == prepare(root, inside(root, release["manifest"]["path"])), "release_or_execution_identity_drift")
            result = execute(root, release, maximum_periods=args.maximum_periods) if args.execute else {"status": "dry_run", "periods": len(release["periods"]), "release_sha256": release["release_sha256"], "network_calls": 0, "return_calculations": 0}
        print(json.dumps({k: v for k, v in result.items() if k != "periods"}, ensure_ascii=False))
        return 2 if result["status"] == "blocked" else 0
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"status": "blocked", "error_class": type(exc).__name__, "reason": str(exc) if isinstance(exc, screen.InputContractError) else "recency_replay_preflight_failed"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
