"""Freeze source-bound September experiment signals before account outcomes."""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

import numpy as np

import a_share_champion_learning_reconstruction as champion
import a_share_k3_universe_ablation as K
import a_share_portfolio_source_export as source
from a_share_portfolio_prepare import market_before
from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json, write_gzip_json
from a_share_fusion_signals import features, peer_returns, quality_rankings

FORK = Path(__file__).resolve().parents[1]
ROOT = FORK.parent.parent
WORK = FORK / 'local/strategy-fusion-20260907-v2'
REPORT = ROOT / 'docs/evaluation/2026-09-07-berkshire-strategy-fusion-v2'
CONFIG = FORK / 'config/a_share_strategy_fusion_20260907_v2.json'
BASE = FORK / 'local/ten-session-portfolio-20260905'
DB = ROOT / '.cache/asv3_quant/strategy_history.sqlite'


def sha(path):
    return hashlib.file_digest(Path(path).open('rb'), 'sha256').hexdigest()


def connection():
    c = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
    c.row_factory = sqlite3.Row
    return c


def is_a_mainboard(symbol):
    return (symbol.endswith('.SH') and symbol.startswith(('600','601','603','605'))) or (
        symbol.endswith('.SZ') and symbol.startswith(('000','001','002','003')))


def register_scope():
    assert not CONFIG.exists(), 'Registration is immutable'
    c, loaded = source._load_config()
    c['strategy_identity']['fork_commit'] = '8ae32dfab0eda6ee29a75a5903984260f1f0e274'
    identity = source._verify_current_strategy_identity(c)
    protected = [ROOT/'docs/prds/2026-08-31-berkshire-agent-top10-product-architecture.md',
        FORK/'config/a_share_trade_assistant_recommended_policy.json',
        FORK/'config/a_share_portfolio_parameter_search_20260906_v7.json']
    plans = [ROOT/'docs/evaluation/2026-09-06-berkshire-next-experiment-plan/experiment-registry.json',
             ROOT/'docs/evaluation/2026-09-06-berkshire-next-experiment-plan-v2/matrix-extension.json']
    cfg = {'schema': 'BerkshireStrategyFusionExecutionScope.v1',
        'registered_at': datetime.now(timezone.utc).isoformat(),
        'authorization': 'User: 好，那就根据之前的判断和计划，现在开始实施. Approved strategy families and comparisons, historical development only.',
        'source_scope_repair': 'Preflight v1 used generic main-board classification, which included B shares. V2 explicitly selects SH 600/601/603/605 and SZ 000/001/002/003 A-share codes. V1 input-only artifacts preserved; no account outcomes existed or informed this repair.',
        'historical_mainboard_codes': {'SH':['600','601','603','605'],'SZ':['000','001','002','003']},
        'identity': identity, 'plans': {str(p.relative_to(ROOT)): sha(p) for p in plans},
        'protected_files': {str(p.relative_to(ROOT)): sha(p) for p in protected},
        'start': '20200817', 'end': '20260317', 'liquidation_day': '20260318',
        'date_reason': 'Unchanged full account comparison interval, fixed before new strategy outcomes; no new dates selected by return.',
        'arms': ['C0','C1','C1_Q_MATCH','Q1','Q2','Q3','X1','X2','X3','X4','X4_MATCHED_INDUSTRY','J1','X4_MATCHED_BREADTH','J2','AV0','AV1'],
        'slippage_bps': [5,10], 'primary_slippage_bps': 10, 'stress_slippage_bps': [20],
        'Q_review_sessions': 20, 'Q_retain_rank': 20, 'Q_industry_cap': 2,
        'minimum_other_peers': 5, 'minimum_breadth_coverage': .95,
        'new_order_expiry': 'One next-session opening attempt. Unfilled entry expires; later new signal may submit again. Exit retries persist.',
        'A1_amount_definition': 'Median of positive amounts, recent 5 (minimum 4) / preceding 20 (minimum 15), inherited exact champion calculator; prior prose 均成交额 is clarified to median, not changed to an arithmetic mean.',
        'J1_peer_scope': 'Other valid same-day U_L members in the PIT industry; minimum five.',
        'AV_priority': 'same 120-session relative strength, liquidity descending and security ID as X4; the anchor episode is consumed on first valid signal even if no cash or fill.',
        'AV_execution_data': 'Raw unadjusted OHLC, same-day traded share volume and amount in CNY; units verified against raw ranges, no guessed conversion.',
        'price_convention': 'Old C0/C1 keep sealed engine/source. New homogeneous Q/X technical ratios use bound qfq values with scale-invariance checks; AV anchors use action-aware raw history. Account execution/valuation always raw.',
        'quality_daily_policy': 'Exact native qualification at each scan; never forward-fill old ten-session quality membership as daily quality.',
        'benchmark_gate': 'CSI300 price comparison is descriptive until total-return and investible ETF coverage passes; missing benchmarks prohibit architecture promotion, not source-valid stock diagnostic calculation.',
        'outcome_informed_development': True, 'real_orders': 0, 'model_calls': 0,
        'formal_purchase_enabled': False}
    atomic_write_json(CONFIG, cfg)
    atomic_write_json(REPORT/'execution-scope.json', cfg)
    print('SCOPE REGISTERED', digest(cfg), flush=True)


def market():
    cfg = read_json(CONFIG)
    assert not (WORK/'features.npz').exists()
    c = connection()
    calendar = [r[0] for r in c.execute('select trade_date from benchmark_bars order by trade_date')]
    sessions = [d for d in calendar if cfg['start'] <= d <= cfg['liquidation_day']]
    history = [d for d in calendar if d <= cfg['liquidation_day']]
    master_path = ROOT/'.cache/asv3_quant/historical_security_master.json'
    master = read_json(master_path)
    records = [r for r in master['records'] if r['board']=='main'
        and is_a_mainboard(r['ts_code']) and r['list_date'].replace('-','') <= cfg['end']
        and (not r.get('out_date') or r['out_date'].replace('-','') >= cfg['start'])]
    symbols = sorted(r['ts_code'] for r in records)
    assert len(symbols) == len(set(symbols))
    records = {r['ts_code']: r for r in records}
    fields = ['close','traded','is_st','amount','volume','return10','return60','return120',
        'sma50','sma60','sma150','sma200','sma50_lag20','ema9','ema20','ema21','ema50',
        'exit','liquidity20','amount_ratio','pivot_gap','base_depth','compression','base_ready']
    arrays = {k: np.full((len(sessions), len(symbols)), np.nan) for k in fields}
    universe = np.zeros((len(sessions), len(symbols)), dtype=bool)
    membership = universe.copy()
    coverage, missing = [], []
    select = 'trade_date,open,high,low,close,volume,amount_cny,trade_status,is_st,adjustment,source'
    for j, s in enumerate(symbols):
        rows = [dict(r) for r in c.execute(f'select {select} from strategy_bars where ts_code=? and trade_date<=? order by trade_date', (s,cfg['liquidation_day']))]
        if not rows:
            missing.append(s)
            continue
        assert all(r['adjustment']=='qfq' and r['source']=='baostock.query_history_k_data_plus' for r in rows)
        frame = features(rows, history).loc[sessions]
        for key in fields:
            arrays[key][:,j] = frame[key].to_numpy(dtype=float)
        listed = records[s]['list_date'].replace('-','')
        terminal = records[s].get('out_date','').replace('-','')
        age = np.array([bisect_left(calendar,d)-bisect_left(calendar,listed)+1 for d in sessions])
        member = np.array([d>=listed and (not terminal or d<terminal) for d in sessions])
        membership[:,j] = member & (age>=253)
        universe[:,j] = (membership[:,j] & frame.traded & frame.is_st.eq(0) & frame.liquidity20.ge(50_000_000)).to_numpy()
        coverage.append({'symbol':s,'source_rows':len(rows),'rows_sha256':digest(rows),
            'first':rows[0]['trade_date'],'last':rows[-1]['trade_date'],
            'unknown_status_member_days':int(np.sum(membership[:,j]&frame.is_st.isna())),
            'eligible_days':int(universe[:,j].sum())})
        if (j+1)%250==0:
            print('market',j+1,'/',len(symbols),flush=True)
    benchmark = [dict(r) for r in c.execute('select trade_date,open,close from benchmark_bars order by trade_date')]
    arrays['universe'] = universe
    arrays['historical_membership_age253'] = membership
    WORK.mkdir(parents=True,exist_ok=True)
    np.savez_compressed(WORK/'features.npz', **arrays)
    body = {'schema':'BerkshireFusionMarketInput.v1','sessions':sessions,'symbols':symbols,
        'calendar':calendar,'benchmark':benchmark,'benchmark_sha256':digest(benchmark),
        'master_sha256':sha(master_path),'source_table':'strategy_bars, neutral provider rows only',
        'source_path':str(DB.relative_to(ROOT)), 'records':records,'symbol_coverage':coverage,
        'missing_symbols':missing,'feature_file_sha256':sha(WORK/'features.npz'),
        'config_sha256':sha(CONFIG),'signal_code_sha256':sha(FORK/'tools/a_share_fusion_signals.py'),
        'prepare_code_sha256':sha(__file__), 'model_calls':0,'asv3_runtime_used':False}
    write_gzip_json(WORK/'market-manifest.json.gz',body)
    atomic_write_json(REPORT/'market-preflight.json', {k:v for k,v in body.items() if k not in ('records','symbol_coverage','benchmark','calendar','sessions','symbols')}
        | {'symbols':len(symbols),'session_count':len(sessions),'U_L_min':int(universe.sum(axis=1).min()),
           'U_L_max':int(universe.sum(axis=1).max()),'unknown_status_member_days':sum(r['unknown_status_member_days'] for r in coverage)})
    c.close()
    print('MARKET FROZEN',len(symbols),len(sessions),'missing',len(missing),flush=True)


def cohorts(industry_lag=False):
    cfg = read_json(CONFIG)
    output_path=WORK/('frozen-signals-industry-lag1.json.gz' if industry_lag else 'frozen-signals.json.gz')
    assert not output_path.exists()
    meta = read_gzip_json(WORK/'market-manifest.json.gz')
    assert sha(WORK/'features.npz') == meta['feature_file_sha256']
    a = dict(np.load(WORK/'features.npz'))
    symbols, sessions = meta['symbols'], meta['sessions']
    symidx = {s:i for i,s in enumerate(symbols)}
    old = read_gzip_json(BASE/'frozen-candidates.json.gz')
    assert old['content_sha256']==digest({k:v for k,v in old.items() if k!='content_sha256'})
    frozen = {p['date']:p for p in old['periods']}
    snapshots = read_json(ROOT/'.cache/asv3_quant/pit_industry_snapshots.json')['snapshots']
    bench = {r['trade_date']:r['close'] for r in meta['benchmark']}
    cal = meta['calendar']
    kpolicy = K.base.validate_policy(read_json(FORK/'config/a_share_post_screen_selector_ablation_policy.json'))
    c = connection()
    output, input_hashes = [], []
    for i, day in enumerate(sessions):
        if day > cfg['end']:break
        snapshot = max((s for s in snapshots if s['available_from']<day or (not industry_lag and s['available_from']==day)), key=lambda s:s['available_from'])
        industry = {r['ts_code']:r['industry_code'] for r in snapshot['records']}
        ul = [symbols[j] for j in np.flatnonzero(a['universe'][i])]
        ret120 = {s:float(a['return120'][i,symidx[s]]) for s in ul}
        # X's original industry median includes each stock, inherited from A1;
        # Q and J1 explicitly use leave-one-out medians as separately registered.
        groups = {}
        for s,v in ret120.items():
            if s in industry and np.isfinite(v):groups.setdefault(industry[s],[]).append(v)
        medians = {g:float(np.median(v)) for g,v in groups.items()}
        ci = cal.index(day)
        b120 = bench[day]/bench[cal[ci-120]]-1
        rs = {s:min(v-b120,v-medians[industry[s]]) for s,v in ret120.items()
              if np.isfinite(v) and industry.get(s) in medians}
        percentile = champion._percentiles(rs)
        priority = lambda s:(-percentile[s],-a['liquidity20'][i,symidx[s]],s)
        ready = sorted((s for s in percentile if percentile[s]>=.60 and a['base_ready'][i,symidx[s]]==1),key=priority)
        r60 = {s:float(a['return60'][i,symidx[s]]) for s in ul}
        peers = peer_returns(r60,industry)
        b60 = bench[day]/bench[cal[ci-60]]-1
        breadth_valid = [s for s in ul if np.isfinite(a['sma50'][i,symidx[s]])]
        fraction = len(breadth_valid)/len(ul) if ul else 0
        breadth = sum(a['close'][i,symidx[s]]>a['sma50'][i,symidx[s]] for s in breadth_valid)/len(breadth_valid) if breadth_valid else None
        good_breadth = fraction>=cfg['minimum_breadth_coverage']
        market_gate = good_breadth and bench[day]>np.mean([bench[d] for d in cal[ci-199:ci+1]]) and breadth>=.5
        entries = {'X4':ready,'X4_MATCHED_INDUSTRY':[s for s in ready if s in peers],
            'J1':[s for s in ready if s in peers and peers[s]>b60],
            'X4_MATCHED_BREADTH':ready if good_breadth else [],'J2':ready if market_gate else []}
        if day in frozen:
            native = frozen[day]['ablation']['references']['berkshire_symbols']
            entries['X1'] = [s for s in ready if s in native]
            entries['X3'] = ready
            qfeatures = {s:{k:float(a[k][i,symidx[s]]) for k in ('close','traded','return10','return60','sma60')}
                         for s in native if s in symidx}
            q, rel = quality_rankings(qfeatures,native,industry)
            # Rebuild full K1, prove the original Top40, then filter for the
            # common Q coverage. Truncating the old Top40 is not this control.
            bm, stocks, market_hash = market_before(c,day,native)
            ss = [r['trade_date'] for r in bm];bc = [r['close'] for r in bm]
            raw = {}
            for s, rows in stocks.items():
                values,amounts = K.base._bars(rows,day,ss,s)
                metric = K.base._raw_metrics(values,amounts,ss,bc,kpolicy['history'])
                if metric is not None and s in industry:
                    liq = K.base._median_amount(amounts,ss[-20:],15)
                    if liq is not None:
                        raw[s] = {**metric,'industry_code':industry[s],'median_amount_20_cny':liq}
            calibrated = K._calibrate(raw,native)
            ranking = [r['symbol'] for r in K.base._rank_rows(K.base.K1_ARM,calibrated,kpolicy)]
            original = next(x['audit_symbols'] for x in frozen[day]['ablation']['arms'] if x['arm_id']=='B_K1_TOP10')
            if industry_lag:
                prior_snapshot=max((s for s in snapshots if s['available_from']<=day),key=lambda s:s['available_from'])
                prior_industry={r['ts_code']:r['industry_code'] for r in prior_snapshot['records']}
                # The old control is checked under its original availability
                # convention; the challenger uses yesterday-known industries.
                if prior_snapshot['available_from']!=snapshot['available_from']:
                    old_raw={s:{**r,'industry_code':prior_industry[s]} for s,r in raw.items() if s in prior_industry}
                    old_rank=[r['symbol'] for r in K.base._rank_rows(K.base.K1_ARM,K._calibrate(old_raw,native),kpolicy)]
                else:old_rank=ranking
            else:old_rank=ranking
            assert old_rank[:40]==original,(day,'K1_FULL_REPRODUCTION_DRIFT')
            entries.update(q)
            entries['C1_Q_MATCH'] = [s for s in ranking if s in rel]
            input_hashes.append({'day':day,'native_count':len(native),'native_sha256':digest(native),
                'full_K1_reproduces_Top40':True,'full_K1_count':len(ranking),'market_sha256':market_hash,
                'Q_common_count':len(rel),'Q_trend_count':len(q['Q2'])})
        output.append({'day':day,'entries':entries,'industry':{s:industry[s] for s in set(sum(entries.values(),[])) if s in industry},
            'U_L_count':len(ul),'rs_denominator':len(rs),'industry_snapshot_available_from':snapshot['available_from'],
            'breadth':breadth,'breadth_valid_fraction':fraction,'market_entry_allowed':bool(market_gate)})
        if i%200==0:print('cohort',day,i,'/',len(sessions),flush=True)
    body = {'schema':'BerkshireFusionFrozenSignals.v1','created_at':datetime.now(timezone.utc).isoformat(),
        'periods':output,'old_candidate_content_sha256':old['content_sha256'],
        'market_manifest_sha256':sha(WORK/'market-manifest.json.gz'), 'config_sha256':sha(CONFIG),
        'signal_code_sha256':sha(FORK/'tools/a_share_fusion_signals.py'),'prepare_code_sha256':sha(__file__),
        'quality_inputs':input_hashes,'new_account_outcomes_computed':False,
        'X2_status':'PENDING_EXACT_DAILY_NATIVE_QUALITY', 'AV_status':'PENDING_RAW_VOLUME_AND_ACTION_COVERAGE',
        'industry_available_rule':'publication_date_strictly_before_signal_date' if industry_lag else 'legacy_publication_date_lte_signal_date'}
    if industry_lag:
        previous=read_gzip_json(WORK/'frozen-signals.json.gz')
        changes=[]
        for before,after in zip(previous['periods'],output):
            assert before['day']==after['day']
            if before['entries']!=after['entries'] or before['industry']!=after['industry']:
                changes.append({'day':after['day'],'before_snapshot':before['industry_snapshot_available_from'],
                    'after_snapshot':after['industry_snapshot_available_from'],
                    'entry_changes':{arm:{'before':before['entries'].get(arm,[]),'after':after['entries'].get(arm,[])}
                        for arm in after['entries'] if before['entries'].get(arm)!=after['entries'][arm]},
                    'industry_changes':{s:[before['industry'].get(s),after['industry'].get(s)]
                        for s in before['industry'].keys()|after['industry'].keys() if before['industry'].get(s)!=after['industry'].get(s)}})
        body['parent_signal_sha256']=sha(WORK/'frozen-signals.json.gz')
        atomic_write_json(REPORT/'industry-availability-audit.json',{'status':'CONSERVATIVE_INPUT_FROZEN_BEFORE_NEW_OUTCOMES',
            'reason':'Date-only publications become available from the following exchange session; original controls retain sealed historical convention.',
            'changed_days':changes,'new_account_outcomes_computed':False,'old_signal_sha256':body['parent_signal_sha256']})
    body['content_sha256'] = digest(body)
    write_gzip_json(output_path,body)
    atomic_write_json(REPORT/('signal-coverage-industry-lag1.json' if industry_lag else 'signal-coverage.json'),{'config_sha256':sha(CONFIG),'signal_file_sha256':sha(output_path),
        'quality_inputs':input_hashes,'entry_counts':dict(Counter({arm:sum(len(p['entries'].get(arm,[])) for p in output)
        for arm in set(arm for p in output for arm in p['entries'])})),
        'quality_dates':len(input_hashes),'daily_scan_dates':len(output),'X2_status':body['X2_status'],'AV_status':body['AV_status']})
    c.close()
    print('SIGNALS FROZEN',body['content_sha256'],flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('stage',choices=['register_scope','market','cohorts','cohorts_lag1'])
    stage=parser.parse_args().stage
    if stage=='cohorts_lag1':cohorts(True)
    else:globals()[stage]()
