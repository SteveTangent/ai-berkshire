from decimal import Decimal
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_goal_diagnostics as G
import a_share_goal_measure as M
from test_a_share_top10_return_test import capital


def test_outcome_adapter_requires_frozen_lists_first(tmp_path):
    with pytest.raises(M.R.ContractError, match="FREEZE_ALL_LISTS_BEFORE_OUTCOMES"):
        M.assemble(tmp_path, {"000001.SZ"})


def test_checkpoint_is_idempotent_but_not_overwritable(tmp_path):
    path = tmp_path / "result.json"
    M.save(path, {"value": 1})
    original = path.read_bytes()
    M.save(path, {"value": 1})
    assert path.read_bytes() == original
    with pytest.raises(M.R.ContractError, match="MEASUREMENT_CHECKPOINT_CHANGED"):
        M.save(path, {"value": 2})
    assert path.read_bytes() == original


@pytest.mark.parametrize("statuses,expected", [
    (["PRIORITY_RESEARCH", "WAIT_FOR_CATALYST"], "100"),
    (["WAIT_FOR_CATALYST", "WAIT_FOR_CATALYST"], "0"),
    (["PRIORITY_RESEARCH", "PRIORITY_RESEARCH"], "300"),
])
def test_wait_diagnostic_never_refills_or_redistributes_slots(statuses, expected):
    release = {"capital": capital(), "lists": [{"as_of": "20220110", "arm": "native_four",
        "candidates": [{"symbol": "000001.SZ"}, {"symbol": "000002.SZ"}],
        "ranking": [{"status": status} for status in statuses]}]}
    events = [{"symbol": symbol, "status": "COMPLETE", "net_profit": profit,
               "gross_profit": profit, "costs_total": "0", "buy_notional": "19000"}
              for symbol, profit in (("000001.SZ", "100"), ("000002.SZ", "200"))]
    baseline = {"rows": [{"date": "20220110", "arm": "native_four", "horizon": 30,
        "entry": "20220111", "planned_exit": "20220301", "common_liquidation_date": "20220301",
        "benchmark_return": "0.02", "events": events}]}
    row = G.wait_cash_rows(release, baseline)[0]
    assert Decimal(row["net_profit_cny"]) == Decimal(expected)
    assert Decimal(row["net_return"]) == Decimal(expected) / 100000
    assert Decimal(row["initial_stock_exposure"]) == Decimal("0.19") * statuses.count("PRIORITY_RESEARCH")
    assert row["unselected_cash_slots"] == 5 - statuses.count("PRIORITY_RESEARCH")
