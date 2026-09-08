"""Registered coverage decomposition; unchanged Berkshire K1 calibration."""
from collections import Counter
from datetime import datetime, timezone
from itertools import product
import argparse
import subprocess

import numpy as np
import a_share_k3_universe_ablation as K
import a_share_portfolio_source_export as source
from a_share_fusion_prepare import ROOT, FORK, WORK as OLD, BASE, sha, connection
from a_share_portfolio_prepare import market_before
from a_share_fusion_signals import quality_rankings
from a_share_portfolio_io import read_json, read_gzip_json, write_gzip_json, atomic_write_json, digest

WORK = FORK/'local/common-coverage-20260907-v1'
REPORT = ROOT/'docs/evaluation/2026-09-07-berkshire-common-coverage-validation'
CONFIG = FORK/'config/a_share_common_coverage_validation_20260907_v1.json'
MAIN = 'P5_D20_R20'


def register():
    assert not CONFIG.exists() and not (WORK/'results').exists()
    cfg, _ = source._load_config()
    cfg['strategy_identity']['fork_commit'] = '8ae32dfab0eda6ee29a75a5903984260f1f0e274'
    identity = source._verify_current_strategy_identity(cfg)
    arms = []
    for peers, days, retain in product([3,5,7], [10,20,30], [15,20,30]):
        arms.append(dict(id=f'P{peers}_D{days}_R{retain}', selection=f'P{peers}',
                         review_sessions=days, retain_rank=retain, family='neighborhood'))
    for ident in ['FULL_K1','TECH_ONLY','PEER_ONLY','Q1_STRICT','Q2_RANK_STRICT','Q2_QUAL_STRICT','Q3_QUAL_STRICT']:
        arms.append(dict(id=ident, selection=ident, review_sessions=20, retain_rank=20, family='decomposition'))
    for family in ['RANDOM_SIZE','RANDOM_INDUSTRY']:
        for i in range(32):
            ident=f'{family}_{i:02d}'
            arms.append(dict(id=ident, selection=ident, review_sessions=20, retain_rank=20, family=family))
    pairs=[(MAIN,'C1'),(MAIN,'FULL_K1'),(MAIN,'H00300'),(MAIN,'ETF'),
           ('TECH_ONLY','FULL_K1'),('PEER_ONLY','FULL_K1'),(MAIN,'TECH_ONLY'),
           (MAIN,'PEER_ONLY'),(MAIN,'Q1_STRICT'),(MAIN,'Q2_RANK_STRICT'),
           ('Q2_QUAL_STRICT','Q2_RANK_STRICT'),('Q3_QUAL_STRICT','Q1_STRICT')]
    protected=[ROOT/'docs/prds/2026-08-31-berkshire-agent-top10-product-architecture.md',
               FORK/'config/a_share_trade_assistant_recommended_policy.json']
    body=dict(schema='BerkshireCoverageValidationScope.v1', registered_at=datetime.now(timezone.utc).isoformat(),
        authorization='User 2026-09-07: 按照你的下一轮开始实施; assess migration, annualization and entry readiness.',
        identity=identity, protected={str(p.relative_to(ROOT)):sha(p) for p in protected},
        start='20200817', end='20260317', liquidation_day='20260318', main_candidate=MAIN, arms=arms,
        primary_bps=10, extra_costs_for_main_and_full=[5,20], industry_cap=2, rebalance='KEEP_SHARES',
        technical_coverage='Traded signal close; finite return10, return60 and SMA60 in original frozen homogeneous features.',
        peer_coverage='Count OTHER technically valid native-quality companies in strictly prior-published PIT industry; not filtered K1 peers.',
        ranking='Calculate/calibrate full native K1 first; filter while preserving its order. Never recalibrate after coverage filtering.',
        Q1_STRICT='Original leave-one-out industry-relative R10 ascending, restricted to exact MAIN cohort.',
        Q2_RANK_STRICT='Industry-relative R60 descending on exact MAIN cohort, no positive-trend qualification.',
        Q2_QUAL_STRICT='Original R60>0 and close>SMA60 qualification within MAIN; relative R60 descending.',
        Q3_QUAL_STRICT='Same trend-qualified MAIN subset; relative R10 ascending.',
        random_controls=dict(seed=20260907, count_each=32, selection='Uniform same-date sample from full K1; preserve K1 order.',
            size='Match MAIN total count.', industry='Match MAIN per-industry counts exactly.',
            interpretation='Coverage-filter reference distribution, not model-selection candidates; duplicates disclosed; coarse empirical ranks.'),
        inference=dict(pairs=[dict(left=a,right=b) for a,b in pairs], blocks=[30,60], repetitions=5000, seed=20260907,
            statistic='252 * mean paired daily net simple returns, first artificial zero omitted.',
            correction='Holm across all 12 pairs separately per block; unavailable pairs remain with p=1.',
            cscv='8 contiguous blocks / all 70 four-block combinations, mean-return selection. Include MAIN, C0/C1, all 34 substantive variants and 11 previous challengers; deduplicate exact daily paths, retain identities.',
            dsr='Exploratory Sharpe deflation for actual current path count and 300/1000 trial assumptions; not lifetime search proof.',
            random_statistic='Fixed MAIN whole-account return percentile; two random families, no selecting their best account.'),
        migration='Research/paper only if exact replay and accounting pass, coverage mechanism interpretable and neighborhood not isolated peak. Keep MAIN fixed; no automatic winner replacement. Real-money readiness additionally needs fresh source-complete evidence, position limits and forward execution.',
        future='Any newly reconstructed dates already in the past remain development. No invented post-freeze returns.',
        rights_policy='Unchanged ledger; affected accounts remain blocked until explicit economic policy and source evidence are resolved.',
        outcome_informed_development=True, new_round_outcomes_observed=False, model_calls=0, real_orders=0, formal_purchase_enabled=False)
    assert len(arms)==98 and len(pairs)==12
    atomic_write_json(CONFIG,body);atomic_write_json(REPORT/'execution-scope.json',body)
    print('REGISTERED',len(arms),sha(CONFIG),flush=True)


def cohorts():
    cfg=read_json(CONFIG);out=WORK/'signals.json.gz';assert not out.exists()
    meta=read_gzip_json(OLD/'market-manifest.json.gz')
    assert sha(OLD/'features.npz')==meta['feature_file_sha256']
    with np.load(OLD/'features.npz') as f:
        a={k:f[k] for k in ['traded','return10','return60','sma60','close']}
    symidx={s:i for i,s in enumerate(meta['symbols'])};dayidx={d:i for i,d in enumerate(meta['sessions'])}
    old=read_gzip_json(BASE/'frozen-candidates.json.gz')
    assert old['content_sha256']==digest({k:v for k,v in old.items() if k!='content_sha256'})
    prior=read_gzip_json(OLD/'frozen-signals-industry-lag1-with-x2.json.gz')
    prior={p['day']:p for p in prior['periods'] if 'C1_Q_MATCH' in p['entries']}
    snapshots=read_json(ROOT/'.cache/asv3_quant/pit_industry_snapshots.json')['snapshots']
    kpolicy=K.base.validate_policy(read_json(FORK/'config/a_share_post_screen_selector_ablation_policy.json'))
    c=connection();periods=[];audit=[];stock_audit=[]
    for p in old['periods']:
        day=p['date'];i=dayidx[day];native=p['ablation']['references']['berkshire_symbols']
        snap=max((s for s in snapshots if s['available_from']<day),key=lambda s:s['available_from'])
        industry={r['ts_code']:r['industry_code'] for r in snap['records']}
        feat={s:{k:float(v[i,symidx[s]]) for k,v in a.items()} for s in native if s in symidx}
        # Match the original implementation's boolean trade flag exactly; the
        # explicit finite test also rejects unknown/NaN flags.
        valid={s for s,r in feat.items() if r['traded']==1 and all(np.isfinite(r[k]) for k in ['return10','return60','sma60'])}
        counts=Counter(industry[s] for s in valid if industry.get(s) and industry[s]!='UNKNOWN')
        bm,stocks,mhash=market_before(c,day,native);ss=[r['trade_date'] for r in bm];bc=[r['close'] for r in bm]
        raw={}
        for s,rows in stocks.items():
            values,amounts=K.base._bars(rows,day,ss,s)
            metric=K.base._raw_metrics(values,amounts,ss,bc,kpolicy['history'])
            if metric is not None and s in industry:
                liq=K.base._median_amount(amounts,ss[-20:],15)
                if liq is not None:raw[s]={**metric,'industry_code':industry[s],'median_amount_20_cny':liq}
        ranking=[r['symbol'] for r in K.base._rank_rows(K.base.K1_ARM,K._calibrate(raw,native),kpolicy)]
        peer_count={s:counts[industry[s]]-int(s in valid) if industry.get(s) and industry[s]!='UNKNOWN' else -1 for s in ranking}
        entries={'FULL_K1':ranking,'TECH_ONLY':[s for s in ranking if s in valid],
                 'PEER_ONLY':[s for s in ranking if peer_count[s]>=5]}
        for threshold in [3,5,7]:entries[f'P{threshold}']=[s for s in ranking if s in valid and peer_count[s]>=threshold]
        main=entries['P5'];assert main==prior[day]['entries']['C1_Q_MATCH'],(day,'MAIN_SIGNAL_DRIFT')
        q,rel=quality_rankings(feat,native,industry);pool=set(main)
        entries.update(Q1_STRICT=[s for s in q['Q1'] if s in pool],
            Q2_RANK_STRICT=sorted(main,key=lambda s:(-rel[s]['R60'],s)),
            Q2_QUAL_STRICT=[s for s in q['Q2'] if s in pool],Q3_QUAL_STRICT=[s for s in q['Q3'] if s in pool])
        assert set(entries['Q1_STRICT'])==set(entries['Q2_RANK_STRICT'])==pool
        for family in ['RANDOM_SIZE','RANDOM_INDUSTRY']:
            for j in range(32):
                rng=np.random.default_rng([20260907,int(day),j,int(family=='RANDOM_INDUSTRY')])
                if family=='RANDOM_SIZE':chosen=set(rng.choice(ranking,size=len(main),replace=False))
                else:
                    chosen=set()
                    for g,n in sorted(Counter(industry[s] for s in main).items()):
                        group=[s for s in ranking if industry[s]==g]
                        chosen.update(rng.choice(group,size=n,replace=False))
                entries[f'{family}_{j:02d}']=[s for s in ranking if s in chosen]
        periods.append(dict(day=day,entries=entries,industry={s:industry[s] for s in ranking},snapshot_available_from=snap['available_from']))
        audit.append(dict(day=day,native_count=len(native),full_K1_count=len(ranking),technical_valid_count=len(entries['TECH_ONLY']),
            peer_only_count=len(entries['PEER_ONLY']),main_count=len(main),main_exact_original=True,
            threshold_counts={str(t):len(entries[f'P{t}']) for t in [3,5,7]},market_rows_sha256=mhash,native_sha256=digest(native)))
        for rank,s in enumerate(ranking,1):
            r=feat.get(s,{})
            stock_audit.append(dict(day=day,symbol=s,rank=rank,industry=industry[s],in_main=s in pool,
                technical_valid=s in valid,other_valid_peers=peer_count[s],traded=r.get('traded'),
                missing_features=[k for k in ['return10','return60','sma60'] if not np.isfinite(r.get(k,np.nan))],
                median_amount_20_cny=raw[s]['median_amount_20_cny'],list_date=meta['records'][s]['list_date'],
                market_cap_status='NOT_IN_FROZEN_K1_METRICS; liquidity is not market capitalization'))
        if len(periods)%15==0:print('FROZEN COHORT',len(periods),'/',len(old['periods']),day,flush=True)
    c.close()
    body=dict(schema='BerkshireCoverageSignals.v1',periods=periods,config_sha256=sha(CONFIG),
        original_signals_sha256=sha(OLD/'frozen-signals-industry-lag1-with-x2.json.gz'),
        original_native_sha256=sha(BASE/'frozen-candidates.json.gz'),feature_file_sha256=meta['feature_file_sha256'],
        code_sha256=sha(__file__),created_at=datetime.now(timezone.utc).isoformat(),new_account_outcomes_observed=False)
    body['content_sha256']=digest(body);write_gzip_json(out,body)
    write_gzip_json(WORK/'coverage-stock-audit.json.gz',stock_audit)
    atomic_write_json(REPORT/'coverage-signal-audit.json',dict(rows=audit,signal_sha256=sha(out),stock_audit_sha256=sha(WORK/'coverage-stock-audit.json.gz')))
    print('SIGNALS COMPLETE',len(periods),sha(out),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['register','cohorts']);a=p.parse_args();globals()[a.stage]()
