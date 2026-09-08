"""Source-bound paired inference, finite-neighborhood and CAGR validation."""
from collections import Counter,defaultdict
from datetime import datetime,timezone
from decimal import Decimal,localcontext
from itertools import combinations
from contextlib import redirect_stdout
from io import StringIO
import math
import numpy as np
from scipy.stats import norm,skew,kurtosis
from a_share_coverage_prepare import ROOT,FORK,OLD,WORK,REPORT,CONFIG,MAIN,sha
from a_share_portfolio_io import read_json,read_gzip_json,atomic_write_json,digest
from a_share_portfolio_run import write_csv
from a_share_fusion_analysis import circular_intervals,holm
from a_share_portfolio_validation_diagnostics import metrics
from financial_rigor import exact_calc

OLDREPORT=ROOT/'docs/evaluation/2026-09-07-berkshire-strategy-fusion-v2'


def cagr(start,end,left,right):
    elapsed=(datetime.strptime(end,'%Y%m%d')-datetime.strptime(start,'%Y%m%d')).days
    with localcontext() as ctx:
        ctx.prec=40
        ratio=Decimal(str(right))/Decimal(str(left))
        result=ratio**(Decimal('365.25')/Decimal(elapsed))-1
    return dict(start=start,end=end,start_value=str(left),end_value=str(right),elapsed_calendar_days=elapsed,
        total_return=float(ratio-1),calendar_CAGR=float(result))


def benchmark_audit():
    original=read_json(OLDREPORT/'results-summary.json');rows=[];bindings=[];calc_receipts=[]
    for name in ['C0','C1','C1_Q_MATCH']:
        st=next(r for r in original['accounts'] if r['arm_id']==name and r['slippage_bps']==10)
        path=FORK/st['result_path'];assert sha(path)==st['result_file_sha256']
        result=read_gzip_json(path);daily=result['daily'];nav=np.array([float(r['equity']) for r in daily])
        audit=cagr(daily[0]['day'],daily[-1]['day'],daily[0]['equity'],daily[-1]['equity'])
        assert abs(audit['calendar_CAGR']-st['annualized_return'])<1e-12
        assert abs(np.prod(nav[1:]/nav[:-1])-1-audit['total_return'])<1e-12
        log=StringIO()
        with redirect_stdout(log):exact=exact_calc(f"{daily[-1]['equity']}/{daily[0]['equity']}-1")
        assert abs(float(exact)-audit['total_return'])<1e-12
        calc_receipts.append(dict(id=name,output=log.getvalue()))
        rows.append(dict(id=name,kind='net_stock_account',**audit,session_CAGR_252=float((nav[-1]/nav[0])**(252/(len(nav)-1))-1),
            reported_CAGR=st['annualized_return'],reproduced=True))
        bindings.append(dict(path=str(path.relative_to(FORK)),sha256=sha(path)))
    bm=read_gzip_json(OLD/'benchmark-public/normalized-inputs.json.gz')
    for code in ['000300','H00300']:
        series=bm['indices'][code][:-1]
        rows.append(dict(id=code,kind='official_index',**cagr(series[0]['tradeDate'],series[-1]['tradeDate'],series[0]['close'],series[-1]['close'])))
    p=OLD/'benchmark-public/510300-reinvest-10bps.json.gz';r=read_gzip_json(p);daily=r['daily']
    rows.append(dict(id='ETF',kind='net_ETF_account',**cagr(daily[0]['day'],daily[-1]['day'],daily[0]['equity'],daily[-1]['equity'])))
    long=[]
    for code in ['000300','H00300']:
        parts=[WORK/'benchmark-long'/f'{code}-{label}.response' for label in ['base','2025end']]
        points={}
        for p in parts:
            receipt=read_json(p.with_suffix('.receipt.json'));assert sha(p)==receipt['sha256']
            raw=read_json(p);assert raw['code']=='200'
            for r in raw['data']:
                assert r['indexCode']==code and r['close']>0
                points[r['tradeDate']]=r['close']
            bindings.append(dict(path=str(p.relative_to(FORK)),sha256=sha(p),url=receipt['url']))
        for start,end in [('20041231','20251231'),('20051230','20251224')]:
            long.append(dict(id=code,**cagr(start,end,points[start],points[end])))
    atomic_write_json(REPORT/'annualization-audit.json',dict(status='PASS',same_period=rows,long_period=long,bindings=bindings,
        exact_calculator_receipts=calc_receipts,formula='(ending NAV / beginning NAV) ** (365.25 / elapsed calendar days) - 1',
        stock_dividends='Cash entitlement, withholding and corporate actions are in account NAV; not price-only stock returns.',
        official_2005_caveat='CSI historical H00300 has 2005 year-end equal to the price index. These long calculations preserve official source; no estimated dividend correction is applied.',
        no_guaranteed_market_return=True,script_sha256=sha(__file__)))
    write_csv(REPORT/'tables/benchmark-same-period.csv',rows);write_csv(REPORT/'tables/benchmark-long-period.csv',long)
    print('CAGR AUDIT',[(r['id'],round(r['calendar_CAGR']*100,4)) for r in rows],flush=True)
    print('LONG PERIOD',[(r['id'],r['start'],round(r['calendar_CAGR']*100,4)) for r in long],flush=True)


def run():
    cfg=read_json(CONFIG);specs={s['id']:s for s in cfg['arms']}
    saved=[read_json(p) for p in sorted((WORK/'results').glob('*statistics.json'))]
    # Source-only repaired completions are explicitly registered, not chosen
    # by returns. Each replaces only a failed (never complete) original path.
    repairs=REPORT/'repair-completions.json'
    if repairs.exists():
        rr=read_json(repairs)
        for b in rr['statistics']:
            path=FORK/b['path'];assert sha(path)==b['sha256'];s=read_json(path)
            assert not any(x['arm_id']==s['arm_id'] and x['slippage_bps']==s['slippage_bps'] for x in saved)
            saved.append(s)
    accounts={};summaries={};bindings=[];days=None
    for st in saved:
        path=FORK/st['result_path'];assert sha(path)==st['result_file_sha256'];result=read_gzip_json(path)
        key=(st['arm_id'],st['slippage_bps']);assert key not in accounts
        accounts[key]=result;summaries[key]=st
        bindings.append(dict(id=key[0],bps=key[1],path=str(path.relative_to(FORK)),sha256=sha(path)))
        dd=[r['day'] for r in result['daily']]
        if days is None:days=dd
        assert dd==days
    old=read_json(OLDREPORT/'results-summary.json')
    for st in old['accounts']:
        if st['slippage_bps']!=10 or st['arm_id'] in ['C1_Q_MATCH','X4_MATCHED_BREADTH','X4_MATCHED_INDUSTRY']:continue
        path=FORK/st['result_path'];assert sha(path)==st['result_file_sha256'];r=read_gzip_json(path)
        assert [v['day'] for v in r['daily']]==days
        accounts[(st['arm_id'],10)]=r
        bindings.append(dict(id=st['arm_id'],bps=10,path=str(path.relative_to(FORK)),sha256=sha(path)))
    navs={a:np.array([float(r['equity']) for r in result['daily']]) for (a,b),result in accounts.items() if b==10}
    bm=read_gzip_json(OLD/'benchmark-public/normalized-inputs.json.gz')
    tr={r['tradeDate']:r['close'] for r in bm['indices']['H00300']};navs['H00300']=np.array([tr[d] for d in days])
    etf=read_gzip_json(OLD/'benchmark-public/510300-reinvest-10bps.json.gz');assert [r['day'] for r in etf['daily']]==days
    navs['ETF']=np.array([float(r['equity']) for r in etf['daily']])
    returns={a:n[1:]/n[:-1]-1 for a,n in navs.items()}
    primary=cfg['inference'];ready=[];unavailable=[]
    for pair in primary['pairs']:
        (ready if pair['left'] in returns and pair['right'] in returns else unavailable).append(pair)
    matrix=np.column_stack([returns[p['left']]-returns[p['right']] for p in ready]);inference=[]
    for block in primary['blocks']:
        point,interval,ps=circular_intervals(matrix,block,primary['repetitions'],primary['seed'])
        corrected=holm(list(ps)+[1.]*len(unavailable))[:len(ps)]
        for j,p in enumerate(ready):inference.append(dict(**p,block=block,annualized_mean_difference=float(point[j]),
            ci95_low=float(interval[0,j]),ci95_high=float(interval[1,j]),p_raw=float(ps[j]),p_holm12=float(corrected[j])))
    atomic_write_json(REPORT/'paired-inference.json',dict(config_sha256=sha(CONFIG),rows=inference,unavailable=unavailable,
        family_size=12,development_only=True,initial_zero_omitted=True))
    write_csv(REPORT/'tables/paired-inference.csv',inference)
    grid=[s for (a,b),s in summaries.items() if b==10 and specs[a]['family']=='neighborhood']
    main=summaries[(MAIN,10)];baseline=next(s for s in old['accounts'] if s['arm_id']=='C1' and s['slippage_bps']==10)
    neighborhood=dict(expected=27,complete=len(grid),positive=sum(s['net_total_return']>0 for s in grid),
        above_C1=sum(s['net_total_return']>baseline['net_total_return'] for s in grid),
        total_return_range=[min(s['net_total_return'] for s in grid),max(s['net_total_return'] for s in grid)],
        median_total_return=float(np.median([s['net_total_return'] for s in grid])),
        main_rank_among_complete=1+sum(s['net_total_return']>main['net_total_return'] for s in grid),
        automatic_winner_replacement=False)
    random=[]
    for family in ['RANDOM_SIZE','RANDOM_INDUSTRY']:
        values=[s for (a,b),s in summaries.items() if b==10 and specs[a]['family']==family]
        unique={digest(navs[s['arm_id']].tolist()) for s in values}
        ge=sum(s['net_total_return']>=main['net_total_return']-1e-12 for s in values)
        missing=32-len(values)
        random.append(dict(family=family,expected=32,complete=len(values),unique_daily_paths=len(unique),
            identical_main=sum(np.array_equal(navs[s['arm_id']],navs[MAIN]) for s in values),
            mean=float(np.mean([s['net_total_return'] for s in values])) if values else None,
            median=float(np.median([s['net_total_return'] for s in values])) if values else None,
            minimum=min((s['net_total_return'] for s in values),default=None),maximum=max((s['net_total_return'] for s in values),default=None),
            at_least_main=ge,empirical_one_sided_tail=(1+ge)/33 if not missing and len(unique)>1 else None,
            tail_bounds_if_missing=[(1+ge)/33,(1+ge+missing)/33],
            interpretation='Industry matching can reproduce the original deterministic cohort exactly; duplicate paths are not independent evidence.'))
    atomic_write_json(REPORT/'neighborhood-and-random.json',dict(neighborhood=neighborhood,random=random))
    # Explore selection on substantive candidates only; never count 32 identical
    # industry replicas as 32 independent strategies.
    candidates=sorted([a for a in returns if a in ['C0','C1','AV0','AV1','J1','J2','Q1','Q2','Q3','X1','X2','X3','X4']
                       or a in specs and specs[a]['family'] not in ['RANDOM_SIZE','RANDOM_INDUSTRY']])
    groups=defaultdict(list)
    for a in candidates:groups[digest(navs[a].tolist())].append(a)
    aliases=list(groups.values());names=[MAIN if MAIN in v else v[0] for v in aliases]
    retmat=np.column_stack([returns[a] for a in names]);folds=np.array_split(np.arange(len(days)-1),8)
    ranks=[];wins=Counter()
    for train in combinations(range(8),4):
        tri=np.concatenate([folds[i] for i in train]);tei=np.concatenate([folds[i] for i in range(8) if i not in train])
        winner=int(np.argmax(retmat[tri].mean(axis=0)));wins[names[winner]]+=1
        vals=retmat[tei].mean(axis=0);rank=(np.sum(vals<vals[winner])+.5*np.sum(vals==vals[winner]))/len(names);ranks.append(float(rank))
    sr=retmat.mean(axis=0)/retmat.std(axis=0,ddof=1);spread=float(sr.std(ddof=1));dsr=[]
    for n in sorted({len(names),300,1000}):
        expected=spread*((1-np.euler_gamma)*norm.ppf(1-1/n)+np.euler_gamma*norm.ppf(1-1/(n*math.e)))
        for j,a in enumerate(names):
            denom=1-skew(retmat[:,j],bias=False)*sr[j]+(kurtosis(retmat[:,j],fisher=False,bias=False)-1)/4*sr[j]**2
            dsr.append(dict(arm=a,assumed_independent_trials=n,approximate_DSR=float(norm.cdf((sr[j]-expected)*math.sqrt((len(days)-2)/denom))),serial_dependence_adjusted=False))
    atomic_write_json(REPORT/'overfitting-diagnostics.json',dict(status='EXPLORATORY_NOT_LIFETIME_OVERFITTING_PROOF',
        expected_alias_candidates=47,complete_alias_candidates=len(candidates),unique_paths=len(names),aliases=aliases,
        MAIN_included=True,CSCV_blocks=8,combinations=len(ranks),PBO=float(np.mean(np.array(ranks)<=.5)),winner_counts=dict(wins),
        DSR_sensitivity=dsr,prior_parameter_accounts_observed=259,missing_candidates=[a for a,s in specs.items() if s['family'] not in ['RANDOM_SIZE','RANDOM_INDUSTRY'] and a not in returns]))
    yr=np.array([d[:4] for d in days[1:]]);years=[]
    for a,r in returns.items():
        if a in specs and specs[a]['family'].startswith('RANDOM'):continue
        for y in sorted(set(yr)):
            mask=yr==y
            years.append(dict(arm=a,year=y,partial_year=y in ['2020','2026'],return_net=float(np.prod(1+r[mask])-1),
                annualized_mean_difference_vs_C1=float((r[mask]-returns['C1'][mask]).mean()*252),
                leave_this_year_out_mean_difference_vs_C1=float((r[~mask]-returns['C1'][~mask]).mean()*252)))
    write_csv(REPORT/'tables/calendar-years.csv',years)
    columns=['arm_id','slippage_bps','family','net_total_return','annualized_return','sharpe_rf0','maximum_drawdown',
        'calmar','average_exposure','trading_costs_cny','filled_orders','net_liquidation_return','liquidation_fully_executable']
    rows=[{k:s.get(k) for k in columns} for s in saved]
    for row,s in zip(rows,saved):row.update(s['parameters'])
    write_csv(REPORT/'tables/all-accounts.csv',rows)
    atomic_write_json(REPORT/'analysis-results.json',dict(created_at=datetime.now(timezone.utc).isoformat(),config_sha256=sha(CONFIG),
        complete_accounts=len(saved),expected_accounts=102,accounts=rows,bindings=bindings,neighborhood=neighborhood,random=random,
        script_sha256=sha(__file__),formal_purchase_enabled=False,model_calls=0,real_orders=0))
    print('ANALYSIS COMPLETE',len(saved),'accounts',len(ready),'pairs','PBO',float(np.mean(np.array(ranks)<=.5)),flush=True)


if __name__=='__main__':
    import sys
    benchmark_audit() if '--benchmark' in sys.argv else run()
