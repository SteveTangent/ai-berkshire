"""Append-only descriptive validation of sealed portfolio accounts; no trading.

The protocol is registered before calculation, but all strategy histories were
already observed. Neither these diagnostics nor their intervals are fresh OOS.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import math
from pathlib import Path
import shutil
import warnings

import numpy as np
from statsmodels.stats.diagnostic import acorr_ljungbox
from statsmodels.tsa.stattools import adfuller, kpss

from a_share_portfolio_io import atomic_write_json, read_json, read_gzip_json
from a_share_portfolio_parameter_search import FORK, ROOT, paths, raw_input
from a_share_portfolio_run import write_csv

CONFIG = FORK / 'config/a_share_portfolio_parameter_search_20260906_v7.json'
OUT = ROOT / 'docs/evaluation/2026-09-06-berkshire-robustness-review'
BASE = 'D10_R20_C0_TARGET'
CANDIDATE = 'D20_R20_C2_KEEP_SHARES'
REFERENCES = [
    (BASE, 5, 0), (BASE, 10, 0),
    (CANDIDATE, 5, 0), (CANDIDATE, 10, 0),
    ('D10_R30_C2_KEEP_SHARES', 5, 0),
    ('ANNUAL_WALK_FORWARD', 5, 0),
    ('D30_R20_C0_KEEP_SHARES', 5, 2),
]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def account_key(ident, bps, phase):
    return f'{ident}|{bps:g}bps|phase{phase}'


def safe_ratio(a, b):
    return float(a / b) if b > 1e-14 else None


def validate_series(days, nav, benchmark):
    v = np.asarray(nav, dtype=float)
    b = np.asarray(benchmark, dtype=float)
    assert len(days) == len(v) == len(b) and len(v) >= 3
    assert list(days) == sorted(set(days)), 'Dates must be unique and ordered'
    assert np.all(np.isfinite(v)) and np.all(v > 0)
    assert np.all(np.isfinite(b)) and np.all(b > 0)
    for day in days:
        datetime.strptime(day, '%Y%m%d')
    return v, b


def metrics(days, nav, benchmark):
    v, b = validate_series(days, nav, benchmark)
    r = v[1:] / v[:-1] - 1
    br = b[1:] / b[:-1] - 1
    sd = np.std(r, ddof=1)
    rf = 1.02 ** (1 / 252) - 1
    active = r - br
    dd = np.min(v / np.maximum.accumulate(v) - 1)
    elapsed = (datetime.strptime(days[-1], '%Y%m%d') - datetime.strptime(days[0], '%Y%m%d')).days
    total = v[-1] / v[0] - 1
    cagr = (1 + total) ** (365.25 / elapsed) - 1
    return {
        'start': days[0], 'end': days[-1], 'daily_return_count': len(r),
        'net_total_return': float(total), 'annualized_return': float(cagr),
        'maximum_drawdown': float(dd), 'annualized_volatility': float(sd * np.sqrt(252)),
        'sharpe_rf0': safe_ratio(np.mean(r) * np.sqrt(252), sd),
        'sharpe_assumed_rf2pct': safe_ratio(np.mean(r - rf) * np.sqrt(252), sd),
        'sortino_target0': safe_ratio(np.mean(r) * np.sqrt(252), np.sqrt(np.mean(np.minimum(r, 0) ** 2))),
        'calmar': safe_ratio(cagr, abs(dd)),
        'information_ratio_vs_price': safe_ratio(np.mean(active) * np.sqrt(252), np.std(active, ddof=1)),
        'annualized_tracking_error_vs_price': float(np.std(active, ddof=1) * np.sqrt(252)),
        'beta_vs_price': safe_ratio(np.cov(r, br, ddof=1)[0, 1], np.var(br, ddof=1)),
        'daily_win_fraction': float(np.mean(r > 0)),
        'daily_lag1_autocorrelation': float(np.corrcoef(r[:-1], r[1:])[0, 1])
        if len(r) > 2 and min(np.std(r[:-1]), np.std(r[1:])) > 1e-14 else None,
    }


def stationarity(values, regression):
    """Diagnostics, not a stationarity certificate or a trading signal."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        a = adfuller(values, maxlag=20, regression=regression, autolag='AIC')
        k = kpss(values, regression=regression, nlags='auto')
    warning_text = [str(w.message) for w in caught]
    bound = 'interpolated'
    if any('greater than' in w for w in warning_text):
        bound = 'greater_than_reported_boundary'
    elif any('smaller than' in w for w in warning_text):
        bound = 'smaller_than_reported_boundary'
    return {
        'regression': regression, 'adf_statistic': float(a[0]), 'adf_pvalue': float(a[1]),
        'adf_lags': int(a[2]), 'adf_nobs': int(a[3]),
        'kpss_statistic': float(k[0]), 'kpss_pvalue': float(k[1]),
        'kpss_pvalue_interpretation': bound, 'kpss_lags': int(k[2]), 'warnings': warning_text,
    }


def paired_sharpe_bootstrap(left, right, block, repetitions, seed):
    """Circular contiguous blocks, paired dates; no IID trade shuffling."""
    assert len(left) == len(right) and 1 <= block <= len(left)
    rng = np.random.default_rng(seed)
    n = len(left)
    starts = rng.integers(0, n, size=(repetitions, math.ceil(n / block)))
    ix = ((starts[..., None] + np.arange(block)) % n).reshape(repetitions, -1)[:, :n]
    samples = []
    for r in (left, right):
        a = np.asarray(r)[ix]
        sd = a.std(axis=1, ddof=1)
        assert np.all(sd > 1e-14)
        samples.append(np.sqrt(252) * a.mean(axis=1) / sd)
    interval = lambda x: [float(v) for v in np.quantile(x, [0.025, 0.975])]
    return {'block_sessions': block, 'repetitions': repetitions, 'seed': seed,
            'baseline_sharpe_95_interval': interval(samples[0]),
            'candidate_sharpe_95_interval': interval(samples[1]),
            'candidate_minus_baseline_sharpe_95_interval': interval(samples[1] - samples[0])}


def register():
    assert not (OUT / 'protocol.json').exists(), 'Do not overwrite a registered diagnostic'
    config = read_json(CONFIG)
    work, old = paths(config)
    manifest = read_json(old / 'delivery-manifest.json')
    for rel, expected in manifest['report_files'].items():
        assert sha(old / rel) == expected, rel
    for rel, expected in manifest['registered_code_bindings'].items():
        assert sha(FORK / rel) == expected, rel
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'original').mkdir(exist_ok=True)
    for f in ('NEXT_STEPS.md', 'delivery-manifest.json'):
        shutil.copyfile(old / f, OUT / 'original' / f)
    protected = [CONFIG, ROOT / 'docs/prds/2026-08-31-berkshire-agent-top10-product-architecture.md',
                 FORK / 'config/a_share_trade_assistant_recommended_policy.json']
    atomic_write_json(OUT / 'protocol.json', {
        'schema': 'BerkshirePosthocValidation.v1', 'registered_at': datetime.now(timezone.utc).isoformat(),
        'status': 'POSTHOC_DIAGNOSTICS_ON_ALREADY_SEEN_DEVELOPMENT',
        'strategy_selection_changed': False, 'model_calls': 0, 'real_orders': 0,
        'call_path': ['sealed v7 account daily NAV', 'daily arithmetic returns',
                      'metrics / ADF + KPSS / Ljung-Box / paired block intervals'],
        'original_manifest_sha256': sha(old / 'delivery-manifest.json'),
        'old_next_steps_sha256': sha(old / 'NEXT_STEPS.md'),
        'config_sha256': sha(CONFIG), 'script_sha256': sha(__file__),
        'input_comparison_sha256': {f: sha(work / f) for f in ('grid-comparison.json', 'stress-comparison.json')},
        'protected_files': {str(p.relative_to(ROOT)): sha(p) for p in protected},
        'dependencies': {p: importlib.metadata.version(p) for p in ('numpy', 'scipy', 'statsmodels')},
        'references': REFERENCES, 'metrics_all_accounts': 259,
        'annualization': '252 sessions; daily sample standard deviation ddof=1; CAGR uses actual days/365.25',
        'risk_free': 'RF0 descriptive; constant effective annual 2% is a scenario, daily (1.02)^(1/252)-1, not observed historical RF',
        'sortino': 'Zero target; downside root mean square across ALL daily observations',
        'benchmark': 'CSI300 PRICE close on exactly the same dates, no fees; total-return comparison still missing',
        'windows': ['FULL', 'THROUGH_2022', 'FROM_2023'],
        'rolling': 'All complete 252-session return windows, one-session step, heavily overlapping; descriptive only',
        'stationarity': 'References + price benchmark; daily returns c and logNAV ct; ADF maxlag20/AIC, KPSS auto; descriptive p-values unadjusted',
        'serial_dependence': 'Ljung-Box lag20 on returns and demeaned squared returns, model_df0; not a structural-break test',
        'bootstrap': 'Paired circular 30/60-session blocks, 2000 replications, seed20260906; candidate vs I at5/10bps; unadjusted post-selection intervals',
        'limits': 'No single-stock unit-root/cointegration test, DSR, PBO, new strategy backtest, new dates, liquidity stress or live validation in this supplement',
    })
    print('Registered diagnostic protocol and preserved original document', flush=True)


def run():
    protocol = read_json(OUT / 'protocol.json')
    accepted_code = protocol['script_sha256']
    if (OUT / 'code-repair-receipt.json').exists():
        repair = read_json(OUT / 'code-repair-receipt.json')
        assert repair['original_sha256'] == accepted_code
        assert sha(OUT / 'attempts/diagnostics-initial.py') == accepted_code
        accepted_code = repair['corrected_sha256']
    assert sha(__file__) == accepted_code
    assert sha(CONFIG) == protocol['config_sha256']
    assert not (OUT / 'metrics.json').exists(), 'Use a new version instead of replacing diagnostic results'
    work, _ = paths(read_json(CONFIG))
    summaries = []
    for f, expected in protocol['input_comparison_sha256'].items():
        assert sha(work / f) == expected
        summaries.extend(read_json(work / f)['summaries'])
    assert len(summaries) == 259
    raw, _ = raw_input(read_json(CONFIG))
    data = read_gzip_json(raw)
    quotes = {r['trade_date']: float(r['close']) for r in data['benchmark_daily']}
    assert len(quotes) == len(data['benchmark_daily'])
    del data
    refs = {account_key(*a) for a in REFERENCES}
    all_rows, annual, rolling, checks, series = [], [], [], [], {}
    common_days = None
    for s in summaries:
        path = work / s['result_path']
        assert sha(path) == s['result_file_sha256'], path
        result = read_gzip_json(path)
        days = [r['day'] for r in result['daily']]
        nav = np.array([float(r['equity']) for r in result['daily']])
        if common_days is None:
            common_days = days
        assert days == common_days and len(days) == 1351
        assert days[0] == '20200817' and days[-1] == '20260317'
        benchmark = np.array([quotes[d] for d in days])  # Missing data must fail, never silently forward-fill.
        key = account_key(s['parameter_id'], s['slippage_bps'], s['phase_grid_offset'])
        info = {'account': key, 'parameter_id': s['parameter_id'], 'slippage_bps': s['slippage_bps'],
                'phase_grid_offset': s['phase_grid_offset'], 'source_path': str(path.relative_to(ROOT)),
                'source_file_sha256': s['result_file_sha256']}
        m = metrics(days, nav, benchmark)
        for field in ('net_total_return', 'annualized_return', 'maximum_drawdown'):
            assert abs(m[field] - s[field]) < 1e-10, (key, field)
        # Legacy export used population SD; new Sharpe uses the registered sample SD.
        legacy_volatility = m['annualized_volatility'] * np.sqrt((len(days) - 2) / (len(days) - 1))
        assert abs(legacy_volatility - s['annualized_daily_volatility']) < 1e-10
        all_rows.append({**info, **m})
        for year in sorted({d[:4] for d in days[1:]}):
            ix = [i for i, d in enumerate(days) if i > 0 and d[:4] == year]
            a, z = ix[0] - 1, ix[-1] + 1
            annual.append({'account': key, 'year': year, 'partial_year': year in ('2020', '2026'),
                           **metrics(days[a:z], nav[a:z], benchmark[a:z])})
        r = nav[1:] / nav[:-1] - 1
        windows = np.lib.stride_tricks.sliding_window_view(r, 252)
        stdev = windows.std(axis=1, ddof=1)
        sh = np.sqrt(252) * windows.mean(axis=1) / stdev
        rolling.append({'account': key, 'windows': len(sh), 'window_returns': 252,
                        'min_sharpe_rf0': float(sh.min()), 'median_sharpe_rf0': float(np.median(sh)),
                        'max_sharpe_rf0': float(sh.max()), 'negative_sharpe_fraction': float(np.mean(sh < 0))})
        checks.append({'account': key, 'status': 'PASS', 'aligned_daily_returns': 1350})
        if key in refs:
            series[key] = (days, nav, benchmark)
    assert len(series) == len(refs)
    series['CSI300_PRICE'] = (common_days, benchmark, benchmark)
    bm_metrics = metrics(common_days, benchmark, benchmark)
    atomic_write_json(OUT / 'metrics.json', {'accounts': all_rows, 'benchmark': bm_metrics})
    write_csv(OUT / 'risk-metrics-all-259.csv', all_rows)
    write_csv(OUT / 'annual-risk-metrics.csv', annual)
    write_csv(OUT / 'rolling-252-summary.csv', rolling)
    diagnostics = []
    for key, (days, nav, benchmark) in series.items():
        split = next(i for i, d in enumerate(days) if d >= '20230101')
        for window, a, z in [('FULL', 0, len(days)), ('THROUGH_2022', 0, split), ('FROM_2023', split - 1, len(days))]:
            v = nav[a:z]
            r = v[1:] / v[:-1] - 1
            serial = acorr_ljungbox(r, lags=[20], model_df=0, return_df=True).iloc[0]
            sq = acorr_ljungbox((r - r.mean()) ** 2, lags=[20], model_df=0, return_df=True).iloc[0]
            diagnostics.append({
                'account': key, 'window': window, **metrics(days[a:z], v, benchmark[a:z]),
                'returns_stationarity': stationarity(r, 'c'),
                'log_nav_trend_stationarity': stationarity(np.log(v), 'ct'),
                'ljung_box_returns_lag20_pvalue': float(serial['lb_pvalue']),
                'ljung_box_squared_returns_lag20_pvalue': float(sq['lb_pvalue']),
            })
    atomic_write_json(OUT / 'stationarity-and-dependence.json', diagnostics)
    bootstrap = []
    for bps in (5, 10):
        a = series[account_key(BASE, bps, 0)][1]
        b = series[account_key(CANDIDATE, bps, 0)][1]
        for block in (30, 60):
            bootstrap.append({'slippage_bps': bps,
                              **paired_sharpe_bootstrap(a[1:] / a[:-1] - 1, b[1:] / b[:-1] - 1,
                                                       block, 2000, 20260906)})
    atomic_write_json(OUT / 'paired-sharpe-intervals.json', bootstrap)
    atomic_write_json(OUT / 'calculation-checks.json', {
        'status': 'PASS', 'accounts': checks, 'daily_return_count_each': 1350,
        'preserved_nav_and_costs': True, 'source_raw_sha256': sha(raw),
        'original_return_cagr_drawdown_reproduced': True,
        'legacy_population_volatility_reproduced_after_ddof_conversion': True,
        'stationarity_account_windows': len(diagnostics), 'bootstrap_cases': len(bootstrap),
        'original_protocol_sha256': sha(OUT / 'protocol.json'),
    })
    print('Computed 259 account risk summaries, 24 account-window diagnostics, 4 paired intervals', flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('stage', choices=['register', 'run'])
    globals()[p.parse_args().stage]()
