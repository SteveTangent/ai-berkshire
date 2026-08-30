"""Replay release/checkpoint contracts using synthetic PIT records only."""
import copy
from contextlib import redirect_stdout
from datetime import date, timedelta
import fcntl
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import a_share_pit_quality_screen as S
import a_share_pit_recency as R
import a_share_pit_recency_replay as W
import a_share_pit_top30 as B
import test_a_share_pit_recency as C


def hashed(body, field="output_sha256"):
    value = copy.deepcopy(body)
    value.pop(field, None)
    value[field] = S.canonical_sha256(value)
    return value


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        # Working-copy tests must not pretend these new files are committed.
        # Only the git-release boundary is mocked; PIT validation and reduction run.
        self.committed = mock.patch.object(S, "_verify_committed_path")
        self.lineage = mock.patch.object(S, "_verify_repository_lineage")
        self.committed.start()
        self.lineage.start()
        self.addCleanup(self.committed.stop)
        self.addCleanup(self.lineage.stop)
        self.manifest_path = self.root / "manifest.json"
        self.release = self.make_release()
        self.directory = self.root / self.release["output_root"] / self.release["release_sha256"]

    def make_release(self):
        entries, dates = [], []
        for offset in range(3):
            day = (date(2025, 5, 6) + timedelta(days=offset)).isoformat()
            compact = day.replace("-", "")
            dates.append(compact)
            payload = C.raw_input(30)
            payload["freeze_at"] = day + "T15:30:00+08:00"
            payload["calendar_contract"]["as_of"] = day
            universe = payload["universe_contract"]
            universe.update({"as_of": day, "universe_id": "fixture-mainboard-" + compact})
            for company in payload["companies"]:
                company["security_master_record"]["universe_id"] = universe["universe_id"]
                for name in ("security_master_record", "annual_period_anchor", "share_action_reconciliation_record"):
                    company[name].update({
                        "as_of": day, "published_at": day + "T14:00:00+08:00",
                        "observed_at": day + "T14:30:00+08:00",
                        "available_from": day + "T14:30:00+08:00",
                    })
            _, source = C.prepared(payload)
            original = hashed(B.reduce_screen_result(source, C.baseline_policy()))
            folder = self.root / "source" / compact
            input_path, screen_path, original_path = folder / "input.json.gz", folder / "screen.json.gz", folder / "top30.json"
            for path, value in ((input_path, payload), (screen_path, source), (original_path, original)):
                W.write(path, value)
            source_files = [W.binding(self.root, path) for path in (input_path, screen_path, original_path)]
            W.write(self.root / "exports" / compact / "export.json", {
                "input_sha256": payload["payload_sha256"],
                "input_path": source_files[0]["path"], "artifact_files": [source_files[0]],
            })
            entries.append({
                "as_of": day, "freeze_at": payload["freeze_at"],
                "input_sha256": payload["payload_sha256"],
                "screen_output_sha256": source["output_sha256"],
                "output_sha256": original["output_sha256"], "artifact_files": source_files,
            })
        receipt_path = self.root / "baseline-receipt.json"
        W.write(receipt_path, hashed({
            "fork_commit": S._git_head(ROOT),
            "adapter_sha256": S._file_sha256(ROOT / S.ADAPTER_PATH),
            "reducer_sha256": S._file_sha256(ROOT / "tools/a_share_pit_top30.py"),
            "candidate_period_count": len(entries), "entries": entries,
        }, "receipt_sha256"))
        manifest = {
            "schema_version": "UpstreamBerkshireRecencyExperiment.v1", "approved_by": "user",
            "original_screen_unchanged": True, "maximum_candidates": 30,
            "sector_affects_membership_or_rank": False,
            "quarterly_data_affects_this_annual_experiment": False,
            "automatic_retry_allowed": False, "fallback_allowed": False,
            "model_calls_allowed": False, "formal_purchase_enabled": False,
            "baseline_candidate_receipt": W.binding(self.root, receipt_path),
            "baseline_candidate_owner_commit": S._git_head(ROOT),
            "upstream_repository": W.UPSTREAM_REPOSITORY,
            "upstream_commit": S.LOCKED_UPSTREAM_COMMIT,
            "fork_repository": S.APPROVED_FORK_REPOSITORY,
            "dates": dates, "input_revision_root": "exports", "output_root": "outputs",
            "smoke_count": 2, "sample_posture": "SYNTHETIC_TEST_ONLY",
        }
        W.write(self.manifest_path, manifest)
        return W.prepare(self.root, self.manifest_path)

    def run_replay(self, maximum_periods=None):
        with redirect_stdout(io.StringIO()):
            return W.execute(self.root, self.release, maximum_periods=maximum_periods)

    def first_checkpoint(self):
        result = self.run_replay(2)
        self.assertEqual(result["status"], "smoke_candidates_ready")
        period = self.release["periods"][0]
        folder = self.directory / period["date"]
        return period, folder, W.read(folder / "receipt.json")

    def replace_arm(self, folder, receipt, arm_id, value):
        """Simulate a self-hashed but semantically wrong cached artifact."""
        path = folder / (arm_id + ".json")
        value = hashed(value)
        W.write(path, value, checkpoint=True)
        result = copy.deepcopy(receipt)
        relative = str(path.relative_to(self.root))
        for item in result["artifact_files"]:
            if item["path"] == relative:
                item["file_sha256"] = S._file_sha256(path)
        for arm in result["arms"]:
            if arm["arm_id"] == arm_id:
                arm["output_sha256"] = value["output_sha256"]
                arm["selected_count"] = value["selected_count"]
        return hashed(result, "receipt_sha256")

    def test_prepare_binds_policy_code_and_complete_original_sources(self):
        W.verify_hash(self.release, "release_sha256")
        self.assertEqual(self.release["policy"], C.policy())
        self.assertEqual([arm["arm_id"] for arm in self.release["policy"]["arms"]], list(R.ARM_IDS))
        self.assertEqual(set(self.release["code_sha256"]), set(W.CODE_PATHS))
        self.assertIn("tests/test_a_share_pit_recency_replay.py", self.release["code_sha256"])
        self.assertEqual(len(self.release["periods"]), 3)

    def test_smoke_is_first_two_then_full_resumes_without_recomputing_cached_features(self):
        smoke = self.run_replay(2)
        self.assertEqual(smoke["completed_periods"], 2)
        self.assertEqual([item["date"] for item in smoke["periods"]], [item["date"] for item in self.release["periods"][:2]])
        self.assertFalse((self.directory / self.release["periods"][2]["date"]).exists())
        with mock.patch.object(R, "validate_and_build_features", wraps=R.validate_and_build_features) as builder:
            full = self.run_replay()
        builder.assert_called_once()
        self.assertEqual(full["status"], "candidates_ready")
        self.assertEqual(full["completed_periods"], 3)
        for item in full["periods"]:
            self.assertEqual(len(item["arms"]), 8)
            self.assertEqual(len(item["artifact_files"]), 9)
            self.assertTrue(item["original_candidates_exact"])
        with mock.patch.object(R, "validate_and_build_features", side_effect=AssertionError("must reuse")), mock.patch.object(R, "reduce_candidates", side_effect=AssertionError("must reuse")):
            self.assertEqual(self.run_replay()["completed_periods"], 3)

    def test_missing_duplicate_or_empty_cache_inventory_never_counts_as_completed(self):
        period, folder, item = self.first_checkpoint()
        for field in ("artifact_files", "arms"):
            for replacement in ([], item[field][:-1], item[field][:-1] + [item[field][0]]):
                broken = copy.deepcopy(item)
                broken[field] = replacement
                broken = hashed(broken, "receipt_sha256")
                with self.subTest(field=field, count=len(replacement)), self.assertRaisesRegex(S.InputContractError, "inventory"):
                    W.verify_checkpoint(self.root, self.release, period, broken, folder)

    def test_incomplete_on_disk_cache_stops_and_persists_failure_without_retry(self):
        period, folder, item = self.first_checkpoint()
        item["arms"] = []
        W.write(folder / "receipt.json", hashed(item, "receipt_sha256"), checkpoint=True)
        result = self.run_replay()
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["completed_periods"], 0)
        self.assertEqual(result["date"], period["date"])
        self.assertFalse(result["automatic_retry_used"])
        self.assertFalse(result["fallback_used"])
        self.assertEqual(W.read(self.directory / "blocked.json"), result)
        with self.assertRaisesRegex(S.InputContractError, "manual_resolution"):
            self.run_replay()

    def test_checkpoint_input_freeze_date_and_exactness_are_bound(self):
        period, folder, item = self.first_checkpoint()
        for key, value in (("release_sha256", "0" * 64), ("source_input_sha256", "1" * 64), ("freeze_at", "2025-05-07T15:30:00+08:00"), ("date", "20250507"), ("original_candidates_exact", False)):
            broken = copy.deepcopy(item)
            broken[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(S.InputContractError, "identity_drift"):
                W.verify_checkpoint(self.root, self.release, period, hashed(broken, "receipt_sha256"), folder)

    def test_rehashed_arm_cannot_drift_owner_source_schema_or_candidate_hashes(self):
        period, folder, item = self.first_checkpoint()
        original = W.read(folder / "MEAN5.json")
        for key, value in (
            ("candidate_owner_commit", "0" * 40), ("replay_release_sha256", "0" * 64),
            ("input_sha256", "0" * 64), ("features_sha256", "0" * 64),
            ("screen_output_sha256", "0" * 64), ("policy_sha256", "0" * 64),
            ("baseline_candidate_output_sha256", "0" * 64),
            ("candidate_members_sha256", "0" * 64), ("candidate_order_sha256", "0" * 64),
            ("schema_version", "wrong"), ("artifact_class", "TEST_ONLY"),
            ("freeze_at", "2025-05-07T15:30:00+08:00"), ("arm_id", "LATEST1"),
        ):
            changed = copy.deepcopy(original)
            changed[key] = value
            receipt = self.replace_arm(folder, item, "MEAN5", changed)
            with self.subTest(key=key), self.assertRaises(S.InputContractError):
                W.verify_checkpoint(self.root, self.release, period, receipt, folder)

    def test_original_cached_candidate_order_must_match_frozen_original(self):
        period, folder, item = self.first_checkpoint()
        output = W.read(folder / "ORIGINAL.json")
        output["candidates"].reverse()
        output["candidate_order_sha256"] = S.canonical_sha256([row["symbol"] for row in output["candidates"]])
        receipt = self.replace_arm(folder, item, "ORIGINAL", output)
        with self.assertRaisesRegex(S.InputContractError, "original_drift"):
            W.verify_checkpoint(self.root, self.release, period, receipt, folder)

    def test_fresh_original_mismatch_is_blocked_not_published(self):
        reduce_candidates = R.reduce_candidates
        def changed(features, arm_id, policy):
            result = reduce_candidates(features, arm_id, policy)
            if arm_id == "ORIGINAL":
                result["candidates"] = list(reversed(result["candidates"]))
            return result
        with mock.patch.object(R, "reduce_candidates", side_effect=changed):
            result = self.run_replay(2)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["reason"], "original_candidates_not_reproduced")
        first = self.directory / self.release["periods"][0]["date"]
        self.assertFalse((first / "receipt.json").exists())
        self.assertFalse((first / "ORIGINAL.json").exists())

    def test_default_cli_dry_run_validates_and_never_executes(self):
        release_path = self.root / "release.json"
        W.write(release_path, self.release)
        args = ["replay", "--project-root", str(self.root), "--release", "release.json"]
        for changed in (False, True):
            if changed:
                broken = copy.deepcopy(self.release)
                broken["release_sha256"] = "0" * 64
                W.write(release_path, broken, checkpoint=True)
            captured = io.StringIO()
            with self.subTest(changed=changed), mock.patch.object(sys, "argv", args), mock.patch.object(W, "execute", side_effect=AssertionError("dry-run must not execute")), redirect_stdout(captured):
                code = W.main()
            result = json.loads(captured.getvalue())
            self.assertEqual(code, 2 if changed else 0)
            self.assertEqual(result["status"], "blocked" if changed else "dry_run")
        self.assertFalse(self.directory.exists())

    def test_source_and_release_identity_drift_stop_before_execution(self):
        broken = hashed({**self.release, "execution_commit": "0" * 40}, "release_sha256")
        with self.assertRaisesRegex(S.InputContractError, "identity_drift"):
            W.execute(self.root, broken)
        period = self.release["periods"][0]
        path = self.root / period["input"]["path"]
        W.write(path, {"damaged": True}, checkpoint=True)
        with self.assertRaisesRegex(S.InputContractError, "source_artifact_drift"):
            self.run_replay()
        self.assertFalse(self.directory.exists())

    def test_prepare_validates_policy_before_creating_release(self):
        broken = C.policy()
        broken["arms"][0]["arm_id"] = "UNREGISTERED"
        read = W.read
        def supplied(path):
            return broken if path == W.FORK / R.POLICY_PATH else read(path)
        with mock.patch.object(W, "read", side_effect=supplied), self.assertRaises(S.InputContractError):
            W.prepare(self.root, self.manifest_path)

    def test_only_registered_smoke_or_full_sample_budgets_are_accepted(self):
        for maximum in (0, 1, -1, 4, 100):
            with self.subTest(maximum=maximum), self.assertRaisesRegex(S.InputContractError, "unsupported_period_budget"):
                self.run_replay(maximum)
        with mock.patch.object(W, "_execute_locked", return_value={"status": "stub"}) as execute:
            for maximum in (2, 3, None):
                self.assertEqual(self.run_replay(maximum)["status"], "stub")
            self.assertEqual(execute.call_count, 3)

    def test_atomic_outputs_are_immutable_but_checkpoint_updates_are_explicit(self):
        for name in ("artifact.json", "artifact.json.gz"):
            path = self.root / name
            W.write(path, {"value": 1})
            before = S._file_sha256(path)
            W.write(path, {"value": 1})
            self.assertEqual(S._file_sha256(path), before)
            with self.assertRaisesRegex(S.InputContractError, "immutable_output_conflict"):
                W.write(path, {"value": 2})
            self.assertEqual(S._file_sha256(path), before)
            W.write(path, {"value": 2}, checkpoint=True)
            self.assertEqual(W.read(path), {"value": 2})
        self.assertFalse(list(self.root.glob(".recency-*")))

    def test_concurrent_execution_is_rejected_before_any_candidate_calculation(self):
        lock_path = self.directory.parent / "replay.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a") as lock, mock.patch.object(W, "_execute_locked", side_effect=AssertionError("must not run")):
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.run_replay(2)


if __name__ == "__main__":
    unittest.main()
