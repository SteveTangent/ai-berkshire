"""Freeze a complete ten-session candidate grid using the native quality/K1/K3 tools."""
from __future__ import annotations
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
from datetime import datetime, timezone

from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json, write_gzip_json
import a_share_portfolio_source_export as source
import a_share_k3_universe_ablation as selectors

ROOT = Path(__file__).resolve().parents[3]
FORK = Path(__file__).resolve().parents[1]
WORK = FORK / 'local/ten-session-portfolio-20260905'


def market_before(connection, day, symbols):
    benchmark = [dict(r) for r in reversed(list(connection.execute(
        'select trade_date,close from benchmark_bars where trade_date<=? order by trade_date desc limit 321', (day,))))]
    assert len(benchmark) == 321 and benchmark[-1]['trade_date'] == day
    stock = {}
    hasher = hashlib.sha256()
    def bind(prefix, values):
        hasher.update(json.dumps([prefix, *values], ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode()+b'\n')
    for r in benchmark:
        bind('B',[r['trade_date'],r['close']])
    for start in range(0,len(symbols),300):
        chunk = symbols[start:start+300]
        rows=connection.execute('select ts_code,trade_date,close,amount_cny,adjustment from strategy_bars indexed by sqlite_autoindex_strategy_bars_1 where ts_code in ('+','.join('?' for _ in chunk)+') and trade_date between ? and ? order by ts_code,trade_date',(*chunk,benchmark[0]['trade_date'],day))
        for r in rows:
            assert r['adjustment']=='qfq'
            item={k:r[k] for k in ('trade_date','close','amount_cny')}
            stock.setdefault(r['ts_code'],[]).append(item)
            bind('S',[r['ts_code'],item['trade_date'],item['close'],item['amount_cny'],'qfq'])
    return benchmark,stock,hasher.hexdigest()


def freeze():
    assert not (WORK/'results').exists(), 'Account outcomes already exist'
    parity=read_json(WORK/'source-parity.json')
    assert all(v['equal'] for v in parity.values())
    plan=read_json(WORK/'dataset-plan.json')
    old=read_gzip_json(ROOT/'docs/evaluation/2026-09-04-berkshire-k3-universe-ablation-development118/tables/selection.json.gz')
    assert digest({k:v for k,v in old.items() if k!='content_sha256'})==old['content_sha256']
    previous={p['date']:p for p in old['periods']}
    universes={p['date']:p for p in read_gzip_json(ROOT/'.cache/upstream_berkshire/candidate_validation_150/effective-universes-v1.json.gz')['dates']}
    snapshots=read_json(ROOT/'.cache/asv3_quant/pit_industry_snapshots.json')['snapshots']
    selector_policy=read_json(FORK/'config/a_share_post_screen_selector_ablation_policy.json')
    universe_policy=read_json(FORK/'config/a_share_k3_universe_ablation_policy.json')
    connection=sqlite3.connect(f'file:{ROOT}/.cache/asv3_quant/strategy_history.sqlite?mode=ro',uri=True)
    connection.row_factory=sqlite3.Row
    periods=[]
    for day in plan['dates']:
        if day in previous:
            item=deepcopy(previous[day])
            item['reuse_previous_input_only']=True
        else:
            out=WORK/'quality'/day
            status=read_json(out/'status.json')
            assert status['status']=='passed'
            screen=read_gzip_json(out/f"screen-{status['screen_output_sha256']}.json.gz")
            native=sorted(x['symbol'] for x in screen['results'] if x['status'] in ('PASS_STRICT','REVIEW_EXEMPT'))
            universe=universes[day]['eligible_symbols']
            snapshot=max((s for s in snapshots if s['available_from']<=day),key=lambda s:s['available_from'])
            industry={r['ts_code']:{'industry_code':r['industry_code'],'industry_name':r['industry_name']} for r in snapshot['records'] if r['ts_code'] in universe}
            benchmark,stock,market_sha=market_before(connection,day,universe)
            selected=selectors.build_universe_ablation(freeze_date=day,berkshire_symbols=native,universe_symbols=universe,
                    industry_by_symbol=industry,benchmark_bars=benchmark,stock_bars=stock,
                    selector_policy=selector_policy,universe_policy=universe_policy)
            c=selected['coverage']
            assert c['full_rankable_fraction']>=.90 and c['berkshire_rankable_fraction']>=.85,(day,c)
            item={'date':day,'freeze_at':screen['freeze_at'],'ablation':selected,
                  'input_sha256':status['input_sha256'],'screen_output_sha256':status['screen_output_sha256'],
                  'effective_universe_symbols_sha256':universes[day]['eligible_symbols_sha256'],
                  'industry_snapshot_available_from':snapshot['available_from'],
                  'industry_snapshot_source_sha256':digest(snapshot),'market_input_sha256':market_sha,
                  'reuse_previous_input_only':False}
            write_gzip_json(out/'candidate-freeze.json.gz',item)
            print('candidate freeze',day,len(native),flush=True)
        arms={x['arm_id']:x['selected_symbols'] for x in item['ablation']['arms']}
        assert len(arms['B_K3_TOP10'])==len(arms['B_K1_TOP10'])==10
        periods.append(item)
    connection.close()
    body={'schema':'BerkshireTenSessionFrozenCandidates.v1','created_at':datetime.now(timezone.utc).isoformat(),
          'periods':periods,'date_count':len(periods),'data_plan_sha256':digest(plan),
          'policy_sha256':plan['policy_sha256'],'source_parity_sha256':digest(parity),
          'new_account_outcomes_read':False,'model_calls':0,'asv3_runtime_used':False}
    body['content_sha256']=digest(body)
    write_gzip_json(WORK/'frozen-candidates.json.gz',body)
    print('FROZEN',len(periods),body['content_sha256'],flush=True)


def export_dates(parity_only=False):
    config, loaded = source._load_config()
    config['strategy_identity']['fork_commit'] = '8ae32dfab0eda6ee29a75a5903984260f1f0e274'
    dates = [x['date'] for x in loaded['effective_universes']['dates'] if x['date'] >= '20200817']
    scheduled = [d for d in loaded['schedule']['schedule']['dates'] if d >= '20200817']
    assert dates == scheduled, 'Incomplete ten-session source grid'
    existing = ROOT / '.cache/upstream_berkshire/candidate_validation_150/development118_v1'
    plan = {
        'schema': 'BerkshireTenSessionDatasetPlan.v1', 'dates': dates,
        'first_date': dates[0], 'last_date': dates[-1],
        'date_count': len(dates), 'exclusion_reason': 'Start after the last unresolved exact-date historical ST source gap, 20200803. Chosen before new account outcomes; no missing internal review dates permitted.',
        'former_lockbox_dates': [d for d in dates if d in loaded['schedule']['schedule']['groups']['final_lockbox']],
        'new_quality_exports_required': [d for d in dates if not (existing / d / 'status.json').exists()],
        'quality_policy': config['quality_evaluation_policy'],
        'policy_sha256': hashlib.sha256((FORK / 'config/a_share_ten_session_portfolio_policy.json').read_bytes()).hexdigest(),
    }
    atomic_write_json(WORK/'dataset-plan.json', plan)
    todo = ['20220110'] if parity_only else plan['new_quality_exports_required']
    for day in todo:
        out = WORK / ('parity-v2' if parity_only else 'quality') / day
        if (out / 'status.json').exists():
            print(day, 'cached', flush=True)
            continue
        cfg = deepcopy(config)
        cfg['test_date'] = day
        cfg['freeze_at'] = f'{day[:4]}-{day[4:6]}-{day[6:]}T15:30:00+08:00'
        cfg['manifest_sha256'] = digest({'policy': plan['policy_sha256'], 'day': day})
        if parity_only:
            cfg['manifest_sha256'] = read_json(existing/day/'status.json')['manifest_sha256']
        result = source.run_loaded(cfg, loaded, output_root=out.relative_to(ROOT), status_path=(out/'status.json').relative_to(ROOT), candidate_freeze_blocker='Portfolio freeze requires source parity and full-grid source acceptance')
        print(day, result['screen_status_counts'], flush=True)
    if parity_only:
        a = read_gzip_json(next((WORK/'parity-v2/20220110').glob('input-*.json.gz')))
        oldstatus = read_json(existing/'20220110/status.json')
        b = read_gzip_json(existing/'20220110'/f"input-{oldstatus['input_sha256']}.json.gz")
        fields=['companies','calendar_contract','universe_contract']
        comparison={k:{'equal':a[k]==b[k],'new_sha256':digest(a[k]),'old_sha256':digest(b[k])} for k in fields}
        atomic_write_json(WORK/'source-parity.json', comparison)
        assert all(x['equal'] for x in comparison.values()), comparison
        print('PARITY PASS: exact company facts, calendar and membership', flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--parity', action='store_true')
    parser.add_argument('--freeze', action='store_true')
    args=parser.parse_args()
    freeze() if args.freeze else export_dates(args.parity)
