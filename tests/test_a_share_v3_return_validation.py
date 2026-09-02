import json
from pathlib import Path
import sys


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


def test_robust_summary_keeps_mean_median_trim_and_deterministic_block_interval():
    policy = {"bootstrap_repetitions": 200, "moving_block_length_dates": 3}
    values = [float(value) for value in range(20)]
    first = V._summary(values, seed=7, bootstrap=policy)
    second = V._summary(values, seed=7, bootstrap=policy)
    assert first == second
    assert first["count"] == 20
    assert first["mean"] == first["median"] == first["trimmed_mean_10pct"] == 9.5
    assert first["moving_block_mean_95pct_ci"][0] < 9.5 < first["moving_block_mean_95pct_ci"][1]
