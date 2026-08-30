from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_pit_candidate_replay as replay
import a_share_pit_quality_screen as screen


class CandidateReplayTests(unittest.TestCase):
    def test_gzip_roundtrip_is_lossless_and_deterministic(self):
        payload = {"raw_value": "12.3400", "missing": None, "published_at": "2020-01-02", "label": "财务", "items": [1, 2, 3]}
        with tempfile.TemporaryDirectory() as temporary:
            first, second = (Path(temporary) / name for name in ("a.json.gz", "b.json.gz"))
            replay.write_gzip_json(first, payload)
            replay.write_gzip_json(second, payload)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(replay.load_json(first), payload)
            self.assertEqual(screen.canonical_sha256(replay.load_json(first)), screen.canonical_sha256(payload))
            with self.assertRaises(screen.InputContractError):
                replay.write_gzip_json(first, {"changed": True})

    def test_unapproved_release_path_is_rejected_before_read(self):
        with self.assertRaisesRegex(screen.InputContractError, "unapproved"):
            screen._load_phase3_release(Path.cwd(), "../arbitrary.json")

    def test_phase4_release_cannot_authorize_phase5(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            screen._write_json(root / screen.PHASE5_RELEASE_PATH, {
                "schema_version": screen.PHASE3_RELEASE_SCHEMA,
                "status": "APPROVED_FOR_PHASE4_SMOKE_ONLY",
                "strategy_adapter_sha256": "a" * 64, "entries": [],
                "release_sha256": "b" * 64,
            })
            with patch.object(screen, "_verify_committed_path"), self.assertRaisesRegex(screen.InputContractError, "purpose"):
                screen._load_phase3_release(root, screen.PHASE5_RELEASE_PATH)

    def test_phase5_release_checks_exact_content_hash(self):
        entry = {key: "b" * 64 for key in screen.PHASE3_RELEASE_ENTRY_KEYS}
        entry["freeze_at"] = "2022-01-10T15:30:00+08:00"
        release = {"schema_version": screen.PHASE3_RELEASE_SCHEMA, "status": "APPROVED_FOR_PHASE5_CANDIDATE_STUDY", "strategy_adapter_sha256": "a" * 64, "entries": [entry]}
        release["release_sha256"] = screen.canonical_sha256(release)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            screen._write_json(root / screen.PHASE5_RELEASE_PATH, release)
            with patch.object(screen, "_verify_committed_path"), patch.object(screen, "_file_sha256", return_value="a" * 64):
                self.assertEqual(screen._load_phase3_release(root, screen.PHASE5_RELEASE_PATH), release)
            with patch.object(screen, "_verify_committed_path"), patch.object(screen, "_file_sha256", return_value="c" * 64), self.assertRaises(screen.InputContractError):
                screen._load_phase3_release(root, screen.PHASE5_RELEASE_PATH)

    def test_transport_limit_is_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "large.json.gz"
            replay.write_gzip_json(path, {"payload": "x" * 100})
            with patch.object(replay, "MAX_JSON_BYTES", 20), self.assertRaises(screen.InputContractError):
                replay.load_json(path)


if __name__ == "__main__":
    unittest.main()
