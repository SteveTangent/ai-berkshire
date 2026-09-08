"""Descriptive and preregistered paired inference for completed accounts only."""
from collections import Counter, defaultdict
from datetime import datetime,timezone
from decimal import Decimal
from itertools import combinations
import math

import numpy as np
from scipy.stats import kurtosis,skew,norm

from a_share_fusion_prepare import ROOT,FORK,WORK,REPORT,sha
from a_share_portfolio_io import read_json,read_gzip_json,atomic_write_json,digest
from a_share_portfolio_run import write_csv
from a_share_portfolio_validation_diagnostics import stationarity


def holm(values):
    order=np.argsort(values);adjusted=np.empty(len(values));last=0.
    for i,j in enumerate(order):
        last=max(last,min(1.,(len(values)-i)*values[j]));adjusted[j]=last
    return adjusted


def circular_intervals(matrix,block,repetitions,seed):
    n,k=matrix.shape;rng=np.random.default_rng(seed)
    starts=rng.integers(0,n,size=(repetitions,math.ceil(n/block)))
    ix=((starts[...,None]+np.arange(block))%n).reshape(repetitions,-1)[:,:n]
    draws=np.column_stack([matrix[:,j][ix].mean(axis=1) for j in range(k)])
    point=matrix.mean(axis=0)
    null=draws-point
    p=(np.sum(np.abs(null)>=np.abs(point),axis=0)+1)/(repetitions+1)
    return point*252,np.quantile(draws,[.025,.975],axis=0)*252,p


def load_accounts():
    accounts={};summaries={};bindings=[]
    files=sorted((WORK/'controls').glob('*bps-statistics.json'))+sorted((WORK/'results').glob('*/*bps-statistics.json'))
    for p in files:
        st=read_json(p);resultpath=FORK/st['result_path'];assert sha(resultpath)==st['result_file_sha256']
        r=read_gzip_json(resultpath);key=(st['arm_id'],st['slippage_bps'])
        # Failed attempts remain separate. Two completed versions require an
        # explicit selection decision, never an automatic latest-winner choice.
        if key in accounts:raise AssertionError(f'DUPLICATE_COMPLETED_ARM_REQUIRES_EXPLICIT_SELECTION:{key}')
        accounts[key]=r;summaries[key]=st
        bindings.append({'arm':key[0],'bps':key[1],'path':str(resultpath.relative_to(FORK)),'sha256':sha(resultpath)})
    return accounts,summaries,bindings


def run():
    protocol=read_json(WORK/'statistical-protocol.json')
    accounts,summaries,bindings=load_accounts()
    days=[r['day'] for r in accounts[('C1',10)]['daily']]
    returns={}
    for key,r in accounts.items():
        assert [p['day'] for p in r['daily']]==days
        nav=np.array([float(p['equity']) for p in r['daily']])
        returns[key]=nav/np.r_[100000.,nav[:-1]]-1
    comparisons=protocol['comparisons'];complete=[];unavailable=[]
    for c in comparisons:
        missing=[a for a in c['weights'] if (a,10) not in returns]
        if missing:unavailable.append({**c,'status':'BLOCKED_NO_COMPARABLE_COMPLETE_ACCOUNT','missing_arms':missing})
        else:complete.append(c)
    matrix=np.column_stack([sum((returns[(a,10)]*w for a,w in c['weights'].items()),np.zeros(len(days))) for c in complete]) if complete else np.empty((len(days),0))
    inference=[]
    for block in protocol['bootstrap']['block_lengths']:
        if not complete:break
        point,interval,p=circular_intervals(matrix,block,protocol['bootstrap']['repetitions'],protocol['bootstrap']['seed'])
        adjusted=holm(list(p)+[1.]*len(unavailable))[:len(p)]
        for j,c in enumerate(complete):
            inference.append({**c,'block_sessions':block,'annualized_mean_net_difference':point[j],
                'ci95_lower':interval[0,j],'ci95_upper':interval[1,j],'p_two_sided':p[j],'p_holm_24':adjusted[j],
                'status':'DEVELOPMENT_DIAGNOSTIC','family_size':24})
    atomic_write_json(REPORT/'paired-inference.json',{'protocol_sha256':sha(WORK/'statistical-protocol.json'),
        'complete':inference,'unavailable':unavailable,'all_history_is_development':True})
    write_csv(REPORT/'tables/paired-inference.csv',inference)
    stability=[];diagnostics=[];stock_rows=[];industry_rows=[]
    snapshots=read_json(ROOT/'.cache/asv3_quant/pit_industry_snapshots.json')['snapshots']
    industries={d:{r['ts_code']:r['industry_code'] for r in max((s for s in snapshots if s['available_from']<d),key=lambda s:s['available_from'])['records']} for d in days}
    years=sorted({d[:4] for d in days});year_array=np.array([d[:4] for d in days])
    for (arm,bps),r in accounts.items():
        if bps!=10:continue
        ret=returns[(arm,bps)];nav=np.array([float(p['equity']) for p in r['daily']])
        diagnostics.append({'arm':arm,'daily_returns':stationarity(ret[1:],'c'),'log_nav':stationarity(np.log(nav),'ct')})
        for year in years:
            mask=year_array==year
            stability.append({'arm':arm,'year':year,'sessions':int(mask.sum()),'net_return':float(np.prod(1+ret[mask])-1),
                'mean_net_difference_vs_C1_annualized':float((ret[mask]-returns[('C1',10)][mask]).mean()*252),
                'leave_this_year_out_difference_annualized':float((ret[~mask]-returns[('C1',10)][~mask]).mean()*252)})
        stock=defaultdict(lambda:Decimal(0));sectors=defaultdict(lambda:Decimal(0))
        for v in r.get('attributions',[]):
            amount=Decimal(v['pnl_cny']);stock[v['symbol']]+=amount
            sectors[industries[v['day']].get(v['symbol'],'UNKNOWN')]+=amount
        if stock:
            assert sum(stock.values())==Decimal(r['last_mark']['equity'])-Decimal(100000)
            stock_rows.extend({'arm':arm,'symbol':s,'net_pnl_cny':str(p),'contribution_to_initial_capital':float(p/100000)} for s,p in sorted(stock.items(),key=lambda v:v[1]))
            industry_rows.extend({'arm':arm,'industry_code':g,'net_pnl_cny':str(p),'contribution_to_initial_capital':float(p/100000)} for g,p in sorted(sectors.items(),key=lambda v:v[1]))
    write_csv(REPORT/'tables/year-stability.csv',stability)
    write_csv(REPORT/'tables/stock-attribution.csv',stock_rows)
    write_csv(REPORT/'tables/industry-attribution.csv',industry_rows)
    atomic_write_json(REPORT/'stationarity-diagnostics.json',diagnostics)
    # Exploratory current-family selection diagnostics. They are explicitly
    # not an audit of every model/parameter tried across the project's history.
    armnames=sorted(a for a,b in returns if b==10 and a not in ('C0','C1','C1_Q_MATCH','X4_MATCHED_INDUSTRY','X4_MATCHED_BREADTH'))
    selection={'status':'INSUFFICIENT_COMPLETED_ARMS','historical_trials_known_lower_bound':259,
        'limitation':'Current fixed-rule development paths only; not independent out-of-sample or the true lifetime search PBO/DSR.'}
    if len(armnames)>=3:
        retmat=np.column_stack([returns[(a,10)] for a in armnames]);folds=np.array_split(np.arange(len(days)),8)
        ranks=[];wins=Counter()
        for train in combinations(range(8),4):
            tr=np.concatenate([folds[i] for i in train]);te=np.concatenate([folds[i] for i in range(8) if i not in train])
            selected=int(np.argmax(retmat[tr].mean(axis=0)));wins[armnames[selected]]+=1
            vals=retmat[te].mean(axis=0);rank=(np.sum(vals<vals[selected])+.5*np.sum(vals==vals[selected]))/len(armnames)
            ranks.append(float(rank))
        sr=retmat.mean(axis=0)/retmat.std(axis=0,ddof=1);dispersion=float(np.std(sr,ddof=1));dsr=[]
        for n in sorted({len(armnames),50,100,300}):
            expected_max=dispersion*((1-np.euler_gamma)*norm.ppf(1-1/n)+np.euler_gamma*norm.ppf(1-1/(n*math.e)))
            for j,arm in enumerate(armnames):
                sk=float(skew(retmat[:,j],bias=False));ku=float(kurtosis(retmat[:,j],fisher=False,bias=False))
                denom=1-sk*sr[j]+(ku-1)/4*sr[j]**2
                probability=float(norm.cdf((sr[j]-expected_max)*math.sqrt((len(days)-1)/denom))) if denom>0 else None
                dsr.append({'arm':arm,'assumed_independent_trials':n,'approximate_dsr_probability':probability,
                    'serial_dependence_adjusted':False,'selection_metric_mismatch':'DSR examines Sharpe; paired tests above examine the actual mean-return criterion.'})
        selection.update({'status':'EXPLORATORY_ONLY','arms':armnames,'cscv_blocks':8,'combinations':len(ranks),
            'current_family_pbo':float(np.mean(np.array(ranks)<=.5)),'winner_counts':dict(wins),'test_rank_quantiles':np.quantile(ranks,[0,.25,.5,.75,1]).tolist(),
            'deflated_sharpe_sensitivity':dsr})
    atomic_write_json(REPORT/'overfitting-diagnostics.json',selection)
    attempts=[]
    for p in sorted((WORK/'failures').glob('*/*.json')):attempts.append({'path':str(p.relative_to(FORK)),**read_json(p)})
    summary={'status':'DEVELOPMENT_RESULTS_WITH_VISIBLE_GATES','created_at':datetime.now(timezone.utc).isoformat(),
        'accounts':[summaries[k] for k in sorted(summaries)],'bindings':bindings,'failed_attempts':attempts,
        'comparisons_completed':len(complete),'comparisons_blocked':len(unavailable),'formal_purchase_enabled':False,
        'total_return_benchmark':'COMPLETE' if (REPORT/'benchmark-results.json').exists() else 'PENDING',
        'ETF_benchmark':'COMPLETE' if (REPORT/'benchmark-results.json').exists() else 'PENDING',
        'benchmark_result_sha256':sha(REPORT/'benchmark-results.json') if (REPORT/'benchmark-results.json').exists() else None,
        'script_sha256':sha(__file__)}
    atomic_write_json(REPORT/'results-summary.json',summary)
    columns=['arm_id','slippage_bps','net_total_return','annualized_return','sharpe_rf0','maximum_drawdown','calmar',
        'average_exposure','trading_costs_cny','dividend_tax_paid_cny','filled_orders','unfilled_orders','net_liquidation_return','liquidation_fully_executable']
    write_csv(REPORT/'tables/account-comparison.csv',[{k:s.get(k) for k in columns} for s in summary['accounts']])
    print('ANALYSIS COMPLETE',len(accounts),'accounts',len(complete),'registered comparisons; blocked',len(unavailable),flush=True)


if __name__=='__main__':run()
