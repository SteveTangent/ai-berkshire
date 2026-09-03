import json
from pathlib import Path
import sys
import tempfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import a_share_v3_return_validation as V


def test_combined_v3_freeze_preserves_all_constituent_dates_and_hashes(tmp_path):
    batches = sorted((ROOT / "local/berkshire-top10-history-team-v3-final").glob("batch-*/frozen-top10.json"))
    capital = ROOT / "config/a_share_top10_history_v3_capital_protocol.json"
    result = V.combine(batches, capital, tmp_path / "combined.json")
    expected = json.loads(capital.read_text())["freeze_dates"]
    assert [row["day"] for row in result["days"]] == expected
    assert len(result["source_batch_releases"]) == 4
    assert result["outcome_files_read"] is False
    assert result["formal_purchase_enabled"] is False
    assert result["release_sha256"] == V.R.digest({key: value for key, value in result.items()
                                                   if key != "release_sha256"})


def test_combined_freeze_records_commit_transitions_but_keeps_stable_identity_strict(tmp_path):
    originals = sorted((ROOT / "local/berkshire-top10-history-team-v3-final").glob("batch-*/frozen-top10.json"))
    capital = ROOT / "config/a_share_top10_history_v3_capital_protocol.json"
    with tempfile.TemporaryDirectory(dir=ROOT / "local") as temporary:
        batches = []
        for index, source in enumerate(originals):
            value = json.loads(source.read_text())
            if index == 2:
                value["identity"]["fork_commit"] = "a" * 40
            value["release_sha256"] = V.R.digest({key: item for key, item in value.items()
                                                   if key != "release_sha256"})
            path = Path(temporary) / f"batch-{index}.json"
            path.write_bytes(V.R.encoded(value))
            batches.append(path)
        result = V.combine(batches, capital, tmp_path / "combined-multi-commit.json")
        assert result["single_execution_commit"] is False
        assert result["execution_fork_commits"][-1] == "a" * 40
        assert "fork_commit" not in result["identity"]

        changed = json.loads(batches[2].read_text())
        changed["identity"]["entry_hash"] = "0" * 64
        changed["release_sha256"] = V.R.digest({key: item for key, item in changed.items()
                                                 if key != "release_sha256"})
        batches[2].write_bytes(V.R.encoded(changed))
        with pytest.raises(V.R.ContractError, match="V3_BATCH_STABLE_IDENTITY_CHANGED"):
            V.combine(batches, capital, tmp_path / "must-not-exist.json")


def test_robust_summary_keeps_mean_median_trim_and_deterministic_block_interval():
    policy = {"bootstrap_repetitions": 200, "moving_block_length_dates": 3}
    values = [float(value) for value in range(20)]
    first = V._summary(values, seed=7, bootstrap=policy)
    second = V._summary(values, seed=7, bootstrap=policy)
    assert first == second
    assert first["count"] == 20
    assert first["mean"] == first["median"] == first["trimmed_mean_10pct"] == 9.5
    assert first["moving_block_mean_95pct_ci"][0] < 9.5 < first["moving_block_mean_95pct_ci"][1]
