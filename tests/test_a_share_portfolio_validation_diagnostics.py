import sys
from pathlib import Path
import math

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from a_share_portfolio_validation_diagnostics import metrics, paired_sharpe_bootstrap


def test_sharpe_uses_arithmetic_returns_and_sample_deviation():
    m = metrics(['20200101', '20200102', '20200103'], [100, 110, 99], [100, 105, 105])
    assert m['net_total_return'] == pytest.approx(-0.01)
    assert m['sharpe_rf0'] == pytest.approx(0, abs=1e-12)
    assert m['annualized_volatility'] == pytest.approx(math.sqrt(0.02 * 252))
    assert m['maximum_drawdown'] == pytest.approx(-0.1)
    assert m['sharpe_assumed_rf2pct'] < m['sharpe_rf0']


def test_sortino_includes_nonnegative_days_in_downside_denominator():
    r = [0.04, -0.02, 0]
    v = [100]
    for x in r:
        v.append(v[-1] * (1 + x))
    m = metrics(['20200101', '20200102', '20200103', '20200106'], v, [100, 101, 100, 102])
    expected = math.sqrt(252) * (0.02 / 3) / math.sqrt(0.0004 / 3)
    assert m['sortino_target0'] == pytest.approx(expected)


def test_zero_variance_ratios_are_undefined_and_benchmark_ir_is_undefined():
    days = ['20200101', '20200102', '20200103']
    m = metrics(days, [100, 100, 100], [100, 101, 102])
    assert m['sharpe_rf0'] is None and m['sortino_target0'] is None and m['calmar'] is None
    m = metrics(days, [100, 101, 102], [100, 101, 102])
    assert m['information_ratio_vs_price'] is None


@pytest.mark.parametrize('days,v,b', [
    (['20200101', '20200101', '20200103'], [100, 101, 102], [100, 101, 102]),
    (['20200101', '20200103', '20200102'], [100, 101, 102], [100, 101, 102]),
    (['20200101', '20200102', '20200103'], [100, float('nan'), 102], [100, 101, 102]),
    (['20200101', '20200102', '20200103'], [100, 0, 102], [100, 101, 102]),
    (['20200101', '20200102', '20200103'], [100, 101, 102], [100, 101]),
])
def test_invalid_series_are_not_silently_dropped(days, v, b):
    with pytest.raises(AssertionError):
        metrics(days, v, b)


def test_paired_bootstrap_uses_same_dates_and_is_reproducible():
    r = np.sin(np.arange(100)) * 0.01 + 0.0001
    a = paired_sharpe_bootstrap(r, r, 10, 50, 7)
    assert a['candidate_minus_baseline_sharpe_95_interval'] == [0, 0]
    assert a == paired_sharpe_bootstrap(r, r, 10, 50, 7)
