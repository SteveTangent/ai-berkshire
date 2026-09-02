"""Recovery orchestration only: no model, credentials or real securities."""
import json
from pathlib import Path
import sys
import tempfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_goal_pilot as G
import a_share_top10_research as R


def test_execution_context_cannot_escape_pilot(tmp_path):
    R._write_new(tmp_path / "active-execution.json", {"authorization_file":"../outside.json"})
    with pytest.raises(R.ContractError, match="EXECUTION_CONTEXT_OUTSIDE_PILOT"):
        G.execution_paths(tmp_path)


@pytest.mark.parametrize("role", [R.LEAD, R.QUANT])
def test_correction_preserves_paid_bytes_and_exact_request(monkeypatch, role):
    with tempfile.TemporaryDirectory(dir=R.ROOT / "local") as temporary:
        root = Path(temporary)
        run = root / "run"
        run.mkdir()
        original = b'{"ranking":[],"reason":"fictional failed report"}'
        (run / (role+".raw")).write_bytes(original)
        R._write_new(run / (role+".audit.1.json"), {"valid":False, "error":"TEST_CONTRADICTION"})
        R._write_new(run / "leader-request.json", {"request_hash":"unchanged"})
        monkeypatch.setattr(R, "request", lambda *args: {"request_hash":"unchanged"})
        notes = root / "notes.json"
        R._write_new(notes, {"instruction":"Resolve only the identified contradiction."})
        captured = []

        def fake_dispatch(root_arg, run_arg, dispatched_role, credentials, *, correction):
            assert root_arg == root and run_arg == run and dispatched_role == role
            assert not (run / (role+".raw")).exists()
            assert correction["role"] == role
            assert (R.ROOT / correction["source_raw_path"]).read_bytes() == original
            assert correction["request_hash"] == "unchanged" and correction["new_call_limit"] == 1
            assert correction["outcomes_read"] is False
            attempt = run / "provider" / "fake"
            attempt.mkdir(parents=True)
            R._write_new(attempt / "attempt.json", {"same_source_correction_hash":R.digest(correction)})
            captured.append(correction)
            return {"test_dispatch":True}

        monkeypatch.setattr(G, "run_role", fake_dispatch)
        assert G.correct_report(root, run, notes, root / "not-read.env", role) == {"test_dispatch":True}
        assert len(captured) == 1
        assert json.loads((run / "leader-request.json").read_text()) == {"request_hash":"unchanged"}
        with pytest.raises(R.ContractError, match="CORRECTION_ALREADY_DISPATCHED"):
            G.correct_report(root, run, notes, root / "not-read.env", role)


def test_correction_does_not_restart_two_phase_financial_role(tmp_path):
    with pytest.raises(R.ContractError, match="CORRECTION_ROLE_NOT_SUPPORTED"):
        G.correct_report(tmp_path, tmp_path, tmp_path / "not-read", tmp_path / "not-read.env", "financial-analyst")
