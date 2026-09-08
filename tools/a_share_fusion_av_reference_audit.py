"""Audit raw reference changes outside dividend records; never alter frozen AV."""
from decimal import Decimal as D

import numpy as np

from a_share_fusion_av import lifetime_history
from a_share_fusion_prepare import ROOT, FORK, WORK, REPORT, CONFIG, sha
from a_share_fusion_signals import anchored_signals
from a_share_portfolio_io import read_json, read_gzip_json, atomic_write_json, digest


def run():
    meta = read_gzip_json(WORK / 'market-manifest.json.gz')
    cfg = read_json(CONFIG)
    binding = {r['symbol']: r for r in read_json(WORK / 'security-assembly-latest.json')['ready']}
    discoveries = []
    for p in sorted((WORK / 'av-signals-v3').glob('*.json.gz')):
        symbol = p.name.split('.json.gz')[0]
        sec = read_gzip_json(FORK / binding[symbol]['path'])
        known = {r['ex_date'] for r in sec['dividend']}
        raw = read_gzip_json(WORK / 'raw-bars' / f'{symbol}.json.gz')
        previous = None
        changes = []
        for r in sorted(raw['rows'], key=lambda x: x['trade_date']):
            day = r['trade_date']
            if not '20200101' <= day <= cfg['end'] or int(r['trade_status']) != 1:
                continue
            if previous is not None and day not in known and abs(D(str(r['pre_close'])) - previous) > D('.01'):
                changes.append({'day': day, 'previous_traded_close': str(previous),
                                'raw_reference': str(r['pre_close']), 'raw_row_sha256': digest(r)})
            previous = D(str(r['close']))
        if changes:
            discoveries.append({'symbol': symbol, 'changes': changes,
                                'original_signal_sha256': sha(p), 'raw_sha256': sha(WORK / 'raw-bars' / f'{symbol}.json.gz')})
    days = meta['sessions']
    with np.load(WORK / 'features.npz') as f:
        ul, returns = f['universe'], f['return120']
    snapshots = read_json(ROOT / '.cache/asv3_quant/pit_industry_snapshots.json')['snapshots']
    eligible = {r['symbol']: set() for r in discoveries}
    ix = {s: i for i, s in enumerate(meta['symbols'])}
    for i, day in enumerate(days):
        if day > cfg['end']:
            break
        snap = max((p for p in snapshots if p['available_from'] < day), key=lambda p: p['available_from'])
        members = {r['ts_code'] for r in snap['records']}
        for symbol in eligible:
            j = ix[symbol]
            if ul[i, j] and np.isfinite(returns[i, j]) and symbol in members:
                eligible[symbol].add(day)
    changed = []
    for item in discoveries:
        symbol = item['symbol']
        old = read_gzip_json(WORK / 'av-signals-v3' / f'{symbol}.json.gz')
        assert digest(sorted(eligible[symbol])) == old['inputs']['eligible_days_sha256']
        raw = read_gzip_json(WORK / 'raw-bars' / f'{symbol}.json.gz')
        sec = read_gzip_json(FORK / binding[symbol]['path'])
        history = lifetime_history(meta['calendar'], raw['query'], cfg['end'],
            meta['records'][symbol].get('out_date', ''), coverage_start='20200101')
        known = {r['ex_date'] for r in sec['dividend']}
        new, _, gaps = anchored_signals(raw['rows'], history,
            sorted(known | {r['day'] for r in item['changes']}), eligible[symbol])
        assert not gaps
        for arm in new:
            before, after = old['signals'][arm], new[arm]
            if before != after:
                changed.append({'symbol': symbol, 'arm': arm,
                    'removed_days': sorted(before.keys() - after.keys()),
                    'added_days': sorted(after.keys() - before.keys()),
                    'changed_reference_days': sorted(d for d in before.keys() & after.keys() if before[d] != after[d])})
    out = {'status': 'REFERENCE_BOUNDARY_AUDIT_ONLY', 'script_sha256': sha(__file__),
           'original_AV_frozen_signal_sha256': sha(WORK / 'frozen-signals-industry-lag1-with-av.json.gz'),
           'symbols_with_non_dividend_reference_changes': discoveries, 'signal_differences': changed,
           'frozen_signals_changed': False, 'account_inputs_changed': False,
           'interpretation': 'A raw exchange-reference discontinuity is observable by that day close. It is not proof of its corporate-action type or a subscription instruction. This audit measures the consequences of ending the anchor/rebasing price history on those observed boundaries, without executing a revised strategy.'}
    atomic_write_json(REPORT / 'av-reference-boundary-audit.json', out)
    print('AV REFERENCE AUDIT', len(discoveries), 'symbols', len(changed), 'changed symbol/arm objects', flush=True)


if __name__ == '__main__':
    run()
