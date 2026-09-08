"""Descriptive adjusted-price ranking diagnostics; never an executable return."""
import argparse
from datetime import datetime, timezone
from collections import defaultdict

import numpy as np
from scipy.stats import spearmanr

from a_share_fusion_prepare import FORK, WORK, REPORT, CONFIG, sha
from a_share_portfolio_io import read_json, read_gzip_json, atomic_write_json, digest
from a_share_portfolio_run import write_csv

ARMS = ['C1_Q_MATCH', 'Q1', 'Q2', 'Q3']


def evaluate_ranking(ranking, close_path, symbol_index):
    """Keep original rank/group membership; missing labels do not rerank stocks."""
    valid = []
    missing = []
    for rank, symbol in enumerate(ranking):
        values = close_path[:, symbol_index[symbol]]
        if not np.all(np.isfinite(values) & (values > 0)):
            missing.append(symbol)
            continue
        value = float(values[-1] / values[0] - 1)
        valid.append((rank, value))
    if len(valid) >= 5 and np.std([v for _, v in valid]) > 0:
        ic = float(spearmanr([-r for r, _ in valid], [v for _, v in valid]).statistic)
    else:
        ic = None
    groups = defaultdict(list)
    for rank, value in valid:
        groups[min(4, rank * 5 // len(ranking))].append(value)
    return {'ranked_count': len(ranking), 'label_count': len(valid), 'missing_label_symbols': missing,
            'rank_ic_high_is_better': ic,
            'top10_mean_adjusted_price_return': float(np.mean([v for r, v in valid if r < 10]))
            if any(r < 10 for r, v in valid) else None,
            'quintiles': {str(g + 1): {'label_count': len(v), 'mean_adjusted_price_return': float(np.mean(v))}
                          for g, v in groups.items()}}


def register():
    p = WORK / 'signal-decay-protocol.json'
    assert not p.exists()
    atomic_write_json(p, {'schema': 'BerkshireSignalDecayDiagnostic.v1',
        'at': datetime.now(timezone.utc).isoformat(), 'arms': ARMS, 'horizons': list(range(10, 121, 10)),
        'primary_horizon': 20, 'review_dates': 'All135 original10-session frozen ranking dates.',
        'method': 'Contemporaneous rank versus close(t+h)/close(t)-1 on bound qfq comparable prices. Spearman higher rank is better, original-rank quintiles, top10 and paired common-date summaries. Equal date weighting. No price label for any unknown/intermediate missing bar, and no shortening horizon at sample end. Report right censoring and missing labels explicitly; never rerank by observed future labels.',
        'limitations': ['Gross comparable-price signal diagnostic only: no next-open fills, taxes, commissions, slippage or cash account.',
                       'Adjusted price return is not issuer-settled shareholder total return. Corporate-action net income belongs to the main ledger.',
                       'Overlapping10-to120-session horizons are not independent trades and are not compounded into account NAV.',
                       'Four full ranking arms only; sparse event arms and original truncatedTop40 are not misrepresented as full-universe rank IC.',
                       'Already observed development sample; no p-value or winner promotion from this diagnostic.'],
        'inputs': {str(x.relative_to(FORK)): sha(x) for x in [WORK / 'features.npz',
            WORK / 'market-manifest.json.gz', WORK / 'frozen-signals-industry-lag1-with-x2.json.gz']},
        'code_sha256': sha(__file__), 'config_sha256': sha(CONFIG),
        'test_sha256': sha(FORK / 'tests/test_a_share_fusion_signal_decay.py')})


def run():
    protocol = read_json(WORK / 'signal-decay-protocol.json')
    assert sha(__file__) == protocol['code_sha256'] and sha(CONFIG) == protocol['config_sha256']
    for p, h in protocol['inputs'].items():
        assert sha(FORK / p) == h
    meta = read_gzip_json(WORK / 'market-manifest.json.gz')
    frozen = read_gzip_json(WORK / 'frozen-signals-industry-lag1-with-x2.json.gz')
    with np.load(WORK / 'features.npz') as a:
        closes = a['close']
    si = {s: i for i, s in enumerate(meta['symbols'])}
    di = {d: i for i, d in enumerate(meta['sessions'])}
    end = read_json(CONFIG)['end']
    rows, groups, details = [], [], []
    for period in frozen['periods']:
        if 'Q1' not in period['entries']:
            continue
        day = period['day']
        start = di[day]
        for h in protocol['horizons']:
            target = start + h
            censored = target >= len(meta['sessions']) or meta['sessions'][target] > end
            for arm in ARMS:
                prefix = {'arm': arm, 'day': day, 'horizon_sessions': h,
                          'target_day': None if censored else meta['sessions'][target]}
                if censored:
                    rows.append({**prefix, 'status': 'RIGHT_CENSORED', 'ranked_count': len(period['entries'][arm])})
                    continue
                result = evaluate_ranking(period['entries'][arm], closes[start:target + 1], si)
                rows.append({**prefix, 'status': 'MEASURED',
                    **{k: v for k, v in result.items() if k not in ('quintiles', 'missing_label_symbols')},
                    'missing_label_count': len(result['missing_label_symbols'])})
                details.append({**prefix, 'missing_label_symbols': result['missing_label_symbols']})
                for q, values in result['quintiles'].items():
                    groups.append({**prefix, 'quintile_best1': int(q), **values})
    summary = []
    for arm in ARMS:
        for h in protocol['horizons']:
            allrows = [r for r in rows if r['arm'] == arm and r['horizon_sessions'] == h]
            complete = [r for r in allrows if r['status'] == 'MEASURED']
            ic = [r['rank_ic_high_is_better'] for r in complete if r['rank_ic_high_is_better'] is not None]
            top = [r['top10_mean_adjusted_price_return'] for r in complete if r['top10_mean_adjusted_price_return'] is not None]
            qs = {q: [r['mean_adjusted_price_return'] for r in groups
                       if r['arm'] == arm and r['horizon_sessions'] == h and r['quintile_best1'] == q]
                  for q in range(1, 6)}
            summary.append({'arm': arm, 'horizon_sessions': h, 'signal_dates': len(allrows),
                'measured_dates': len(complete), 'right_censored_dates': len(allrows) - len(complete),
                'valid_IC_dates': len(ic), 'mean_rank_IC': float(np.mean(ic)) if ic else None,
                'positive_rank_IC_date_fraction': float(np.mean(np.array(ic) > 0)) if ic else None,
                'mean_top10_adjusted_price_return': float(np.mean(top)) if top else None,
                'ranked_symbol_dates': sum(r['ranked_count'] for r in complete),
                'missing_label_symbol_dates': sum(r['missing_label_count'] for r in complete),
                **{f'quintile{q}_date_mean': float(np.mean(v)) if v else None for q, v in qs.items()}})
    comparisons = []
    for left, right in [('Q1', 'C1_Q_MATCH'), ('Q2', 'C1_Q_MATCH'), ('Q3', 'C1_Q_MATCH'), ('Q3', 'Q2')]:
        for h in protocol['horizons']:
            byarm = {a: {r['day']: r for r in rows if r['arm'] == a and r['horizon_sessions'] == h
                         and r['status'] == 'MEASURED' and r['top10_mean_adjusted_price_return'] is not None}
                     for a in (left, right)}
            dates = sorted(byarm[left].keys() & byarm[right].keys())
            delta = [byarm[left][d]['top10_mean_adjusted_price_return'] - byarm[right][d]['top10_mean_adjusted_price_return'] for d in dates]
            comparisons.append({'left': left, 'right': right, 'horizon_sessions': h,
                                'paired_dates': len(dates), 'paired_top10_gross_label_difference': float(np.mean(delta))})
    write_csv(REPORT / 'tables/signal-decay-by-date.csv', rows)
    write_csv(REPORT / 'tables/signal-decay-quintiles.csv', groups)
    write_csv(REPORT / 'tables/signal-decay-summary.csv', summary)
    write_csv(REPORT / 'tables/signal-decay-paired.csv', comparisons)
    atomic_write_json(REPORT / 'signal-decay-diagnostics.json', {'status': 'COMPLETE_GROSS_LABEL_DIAGNOSTIC',
        'protocol_sha256': digest(protocol), 'summary': summary, 'missing_labels': details,
        'limitations': protocol['limitations'], 'executable_event_backtest_completed': False})
    for r in summary:
        if r['horizon_sessions'] == 20:
            print('SIGNAL20', r['arm'], 'IC', r['mean_rank_IC'], 'TOP10_GROSS', r['mean_top10_adjusted_price_return'], flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('stage', choices=['register', 'run'])
    a = p.parse_args()
    register() if a.stage == 'register' else run()
