"""Observed fills, unfilled exits and liquidity participation; no capacity claim."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal as D

import numpy as np

from a_share_fusion_analysis import load_accounts
from a_share_fusion_prepare import FORK, WORK, REPORT, sha
from a_share_portfolio_io import read_gzip_json, atomic_write_json, digest
from a_share_portfolio_run import write_csv


def run():
    accounts, _, bindings = load_accounts()
    meta = read_gzip_json(WORK / 'market-manifest.json.gz')
    assert sha(WORK / 'features.npz') == meta['feature_file_sha256']
    si = {s: i for i, s in enumerate(meta['symbols'])}
    di = {d: i for i, d in enumerate(meta['sessions'])}
    with np.load(WORK / 'features.npz') as a:
        liquidity = a['liquidity20']
    symbols = sorted({o['symbol'] for (arm, bps), r in accounts.items() if bps == 10 for o in r['orders']})
    quotes, source_bindings = {}, []
    for s in symbols:
        p = WORK / 'securities-v1' / f'{s}.json.gz'
        rows = read_gzip_json(p)['daily']
        quotes[s] = {r['trade_date']: r for r in rows}
        source_bindings.append({'path': str(p.relative_to(FORK)), 'sha256': sha(p)})
    reg = {'at': datetime.now(timezone.utc).isoformat(), 'account_bindings': bindings,
        'source_bindings': source_bindings, 'script_sha256': sha(__file__),
        'feature_sha256': meta['feature_file_sha256'],
        'method': 'Observed filled order notional divided by previous-close known20-session median traded amount, and separately by actual full-day amount. Actual unfilled order reasons and failed-exit-to-fill sessions. Main100000CNY account and before separate final liquidation only.',
        'limit': 'Daily amount participation cannot prove opening-auction capacity or queue priority. No larger-AUM, impact-function, order-book or intraday execution simulation is claimed.'}
    rp = WORK / f'execution-diagnostic-inputs-{digest(reg)}.json'
    atomic_write_json(rp, reg)
    detailed, summary, exits = [], [], []
    for (arm, bps), result in sorted(accounts.items()):
        if bps != 10:
            continue
        failures = Counter()
        pending = {}
        ratios, prior_ratios = [], []
        filled = 0
        for o in result['orders']:
            day, s = o['day'], o['symbol']
            if D(o.get('filled_qty', '0')) <= 0:
                failures[f"{o['side']}:{o.get('failure')}"] += 1
                if o['side'] == 'SELL':
                    pending.setdefault(s, day)
                continue
            filled += 1
            if o['side'] == 'SELL' and s in pending:
                start = pending.pop(s)
                exits.append({'arm': arm, 'symbol': s, 'first_failed_exit': start, 'filled_exit': day,
                              'additional_sessions': di[day] - di[start], 'status': 'FILLED_AFTER_FAILURE'})
            q = quotes[s][day]
            amount = D(q['amount'])
            assert amount > 0
            median = float(liquidity[di[day] - 1, si[s]]) if di[day] else float('nan')
            actual = float(D(o['notional']) / amount)
            prior = float(D(o['notional'])) / median if np.isfinite(median) and median > 0 else None
            ratios.append(actual)
            if prior is not None:
                prior_ratios.append(prior)
            detailed.append({'arm': arm, 'day': day, 'symbol': s, 'side': o['side'],
                             'notional_cny': o['notional'], 'fraction_actual_full_day_amount': actual,
                             'fraction_prior20_session_median_amount': prior})
        for s, start in pending.items():
            exits.append({'arm': arm, 'symbol': s, 'first_failed_exit': start, 'filled_exit': None,
                          'additional_sessions': di[result['last_mark']['day']] - di[start], 'status': 'STILL_UNFILLED_AT_MARK'})
        summary.append({'arm': arm, 'filled_orders': filled, 'unfilled_order_attempts': sum(failures.values()),
            'unfilled_by_side_reason': dict(failures), 'observed_fill_fraction': filled / len(result['orders']),
            'p95_notional_to_full_day_amount': float(np.quantile(ratios, .95)),
            'maximum_notional_to_full_day_amount': float(max(ratios)),
            'p95_notional_to_prior20_median_amount': float(np.quantile(prior_ratios, .95)),
            'maximum_notional_to_prior20_median_amount': float(max(prior_ratios)),
            'prior20_median_missing_filled_orders': filled - len(prior_ratios),
            'longest_failed_exit_additional_sessions': max([r['additional_sessions'] for r in exits if r['arm'] == arm], default=0)})
    atomic_write_json(REPORT / 'execution-diagnostics.json', {'status': 'COMPLETE_DESCRIPTIVE',
        'registration_path': str(rp.relative_to(FORK)), 'registration_sha256': sha(rp),
        'summary': summary, 'limits': reg['limit'], 'large_AUM_backtest_completed': False})
    write_csv(REPORT / 'tables/order-participation.csv', detailed)
    write_csv(REPORT / 'tables/exit-delay-diagnostics.csv', exits)
    write_csv(REPORT / 'tables/execution-diagnostic-summary.csv', summary)
    print('EXECUTION DIAGNOSTICS', len(summary), 'accounts', len(detailed), 'fills', flush=True)


if __name__ == '__main__':
    run()
