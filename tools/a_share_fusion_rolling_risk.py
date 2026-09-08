"""Descriptive fixed252-session rolling risk on already completed account NAV."""
from datetime import datetime, timezone

import numpy as np

from a_share_fusion_analysis import load_accounts
from a_share_fusion_prepare import FORK, WORK, REPORT, sha
from a_share_portfolio_io import read_json, read_gzip_json, atomic_write_json, digest
from a_share_portfolio_run import write_csv


def run():
    accounts, _, bindings = load_accounts()
    series = {a: np.array([float(r['equity']) for r in result['daily']])
              for (a, b), result in accounts.items() if b == 10}
    days = [r['day'] for r in accounts[('C1', 10)]['daily']]
    benchmark = read_gzip_json(WORK / 'benchmark-public/normalized-inputs.json.gz')
    for name, key in [('CSI300_PRICE', '000300'), ('CSI300_TOTAL_RETURN', 'H00300')]:
        rows = benchmark['indices'][key][:-1]
        assert [r['tradeDate'] for r in rows] == days
        series[name] = np.array([r['close'] for r in rows])
    extra = [WORK / 'benchmark-public/510300-reinvest-10bps.json.gz',
             WORK / 'etf-trend-x6-v1/X6-10bps-delay0.json.gz']
    for name, p in zip(('ETF510300_REINVEST', 'X6'), extra):
        r = read_gzip_json(p)
        assert [x['day'] for x in r['daily']] == days
        series[name] = np.array([float(x['equity']) for x in r['daily']])
    registration = {'at': datetime.now(timezone.utc).isoformat(), 'accounts': bindings,
        'extra_inputs': {str(p.relative_to(FORK)): sha(p) for p in extra}, 'script_sha256': sha(__file__),
        'parent_statistical_protocol_sha256': sha(WORK / 'statistical-protocol.json'),
        'method': 'All complete252-session return windows, step1; Sharpe rf0 sample SD, annual factor252. Historical daily5percent/1percent empirical return quantiles and mean of observations below each quantile. No forecast distribution or independence assumption. Calendar-aligned benchmark and ETF inputs.',
        'limits': 'Rolling windows overlap heavily. Historical tail summaries do not bound future loss or replace capacity/execution stress.'}
    registration_path = WORK / f'rolling-risk-inputs-{digest(registration)}.json'
    atomic_write_json(registration_path, registration)
    rows, windows = [], []
    for name, nav in series.items():
        returns = nav[1:] / nav[:-1] - 1
        matrix = np.lib.stride_tricks.sliding_window_view(returns, 252)
        sd = matrix.std(axis=1, ddof=1)
        sharpes = np.divide(matrix.mean(axis=1) * np.sqrt(252), sd,
                            out=np.full(len(sd), np.nan), where=sd > 1e-14)
        compounded = np.prod(1 + matrix, axis=1) - 1
        for i, (sharpe, total) in enumerate(zip(sharpes, compounded)):
            windows.append({'arm': name, 'start': days[i], 'end': days[i + 252],
                            'return_sessions': 252, 'net_return': float(total),
                            'sharpe_rf0': float(sharpe) if np.isfinite(sharpe) else None})
        valid = sharpes[np.isfinite(sharpes)]
        row = {'arm': name, 'windows': len(matrix), 'undefined_sharpe_windows': len(matrix) - len(valid),
               'min_252session_return': float(compounded.min()), 'median_252session_return': float(np.median(compounded)),
               'max_252session_return': float(compounded.max()), 'negative_252session_return_fraction': float(np.mean(compounded < 0)),
               'min_rolling_sharpe': float(valid.min()) if len(valid) else None,
               'median_rolling_sharpe': float(np.median(valid)) if len(valid) else None,
               'max_rolling_sharpe': float(valid.max()) if len(valid) else None,
               'negative_rolling_sharpe_fraction': float(np.mean(valid < 0)) if len(valid) else None}
        for q in (.05, .01):
            threshold = np.quantile(returns, q)
            row[f'historical_daily_return_quantile_{q}'] = float(threshold)
            row[f'historical_daily_mean_below_quantile_{q}'] = float(returns[returns <= threshold].mean())
        rows.append(row)
    atomic_write_json(REPORT / 'rolling-risk-diagnostics.json', {'status': 'COMPLETE',
        'registration_path': str(registration_path.relative_to(FORK)), 'registration_sha256': sha(registration_path),
        'summary': rows, 'limits': registration['limits']})
    write_csv(REPORT / 'tables/rolling-risk-summary.csv', rows)
    write_csv(REPORT / 'tables/rolling-risk-windows.csv', windows)
    print('ROLLING RISK', len(rows), 'series', len(windows), 'overlapping windows', flush=True)


if __name__ == '__main__':
    run()
