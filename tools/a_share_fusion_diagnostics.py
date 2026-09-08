"""Source-bound loss concentration, benchmark opportunity cost and lagged regimes."""
from collections import defaultdict
from decimal import Decimal as D

import numpy as np
from statsmodels.stats.diagnostic import acorr_ljungbox

from a_share_fusion_analysis import load_accounts
from a_share_fusion_prepare import ROOT,FORK,WORK,REPORT,sha
from a_share_portfolio_io import read_json,read_gzip_json,atomic_write_json
from a_share_portfolio_run import write_csv


def run():
    accounts,summaries,bindings=load_accounts()
    for receipt in read_json(REPORT/'control-attribution-parity.json'):
        p=FORK/receipt['instrumented_path'];assert sha(p)==receipt['instrumented_sha256']
        original=accounts[(receipt['arm'],10)];instrumented=read_gzip_json(p)
        assert original['daily']==instrumented['daily'] and original['orders']==instrumented['orders']
        accounts[(receipt['arm'],10)]=instrumented
    meta=read_gzip_json(WORK/'market-manifest.json.gz');master=meta['records'];cal=meta['calendar']
    benchmark=read_gzip_json(WORK/'benchmark-public/normalized-inputs.json.gz')
    tr={r['tradeDate']:float(r['close']) for r in benchmark['indices']['H00300']}
    price={r['trade_date']:float(r['close']) for r in meta['benchmark']}
    days=[r['day'] for r in accounts[('C1',10)]['daily']]
    b=np.array([tr[d] for d in days]);br=b/np.r_[b[0],b[:-1]]-1
    snapshots=read_json(ROOT/'.cache/asv3_quant/pit_industry_snapshots.json')['snapshots']
    sectors={d:{r['ts_code']:r for r in max((p for p in snapshots if p['available_from']<d),key=lambda p:p['available_from'])['records']} for d in days}
    frozen={p['day']:p for p in read_gzip_json(WORK/'frozen-signals-industry-lag1-with-x2.json.gz')['periods']}
    regimes=[]
    for i,d in enumerate(days):
        if i==0:regimes.append('INITIAL_CASH_DAY');continue
        prior=days[i-1];ix=cal.index(prior)
        up=price[prior]>np.mean([price[t] for t in cal[ix-199:ix+1]])
        regimes.append('UP_BROAD' if up and frozen[prior]['breadth']>=.5 else 'UP_NARROW' if up else 'DOWN_TREND')
    regimes=np.array(regimes);industry_rows=[];stock_rows=[];regime_rows=[];risk=[];concentration=[];all_returns={}
    for (arm,bps),result in sorted(accounts.items()):
        if bps!=10:continue
        nav=np.array([float(r['equity']) for r in result['daily']]);ret=nav/np.r_[nav[0],nav[:-1]]-1
        all_returns[arm]=ret
        exposure=np.array([float(r['stock_value'])/float(r['equity']) for r in result['daily']])
        aligned_exposure=np.r_[0,exposure[:-1]]
        proxy=np.cumprod(1+aligned_exposure*br)
        active=ret-br
        risk.append({'arm':arm,'net_return':nav[-1]/nav[0]-1,'total_return_index_return':b[-1]/b[0]-1,
            'cumulative_return_gap_vs_total_return_index':nav[-1]/nav[0]-b[-1]/b[0],
            'information_ratio_vs_total_return':float(active.mean()/active.std(ddof=1)*np.sqrt(252)),
            'tracking_error_vs_total_return':float(active.std(ddof=1)*np.sqrt(252)),
            'beta_vs_total_return':float(np.cov(ret,br,ddof=1)[0,1]/np.var(br,ddof=1)),
            'lagged_exposure_matched_index_proxy_return':float(proxy[-1]-1),
            'gap_vs_exposure_proxy':float(nav[-1]/nav[0]-proxy[-1]),
            'proxy_is_tradable_or_net_of_fees':False})
        for regime in sorted(set(regimes)):
            if regime=='INITIAL_CASH_DAY':continue
            mask=regimes==regime
            regime_rows.append({'arm':arm,'regime_previous_close':regime,'sessions':int(mask.sum()),
                'mean_daily_return':float(ret[mask].mean()),'mean_daily_excess_vs_TR':float((ret-br)[mask].mean()),
                'average_exposure':float(exposure[mask].mean()),'positive_day_fraction':float((ret[mask]>0).mean()),
                'compounded_noncontiguous_days_diagnostic':float(np.prod(1+ret[mask])-1)})
        stock=defaultdict(lambda:D(0));industry_stock=defaultdict(lambda:D(0));weights=defaultdict(float)
        eq={d:D(r['equity']) for d,r in zip(days,result['daily'])};names={}
        for r in result['attributions']:
            d,s=r['day'],r['symbol'];sector=sectors[d].get(s,{'industry_code':'UNKNOWN','industry_name':'未知'})
            g=sector['industry_code'];names[g]=sector['industry_name'];value=D(r['pnl_cny'])
            stock[s]+=value;industry_stock[(g,s)]+=value
            weights[g]+=float(D(r['asset_end_cny'])/eq[d])/len(days)
        assert sum(stock.values())==D(result['last_mark']['equity'])-D(100000)
        gross_losses=sum(-p for p in stock.values() if p<0)
        for s,p in sorted(stock.items(),key=lambda x:x[1]):
            stock_rows.append({'arm':arm,'symbol':s,'name_as_master_retrieved':master[s]['name'],
                'net_pnl_cny':str(p),'initial_capital_contribution':float(p/100000),
                'share_of_stock_lifetime_losses':float(-p/gross_losses) if p<0 and gross_losses else 0})
        for g in sorted(names):
            values=[v for (sector,s),v in industry_stock.items() if sector==g]
            amount=sum(values,D(0));den=len(values)
            industry_rows.append({'arm':arm,'industry_code':g,'industry_name':names[g],
                'net_pnl_cny':str(amount),'initial_capital_contribution':float(amount/100000),
                'stock_industry_pairs':den,'losing_stock_industry_pairs':sum(v<0 for v in values),
                'losing_fraction':sum(v<0 for v in values)/den,
                'average_net_economic_asset_weight':weights[g],
                'losses_before_cross_stock_netting_cny':str(sum(-v for v in values if v<0))})
        positive=sorted((p for p in stock.values() if p>0),reverse=True)
        total=D(result['last_mark']['equity'])/100000-1
        concentration.append({'arm':arm,'distinct_stocks':len(stock),'losing_stocks':sum(p<0 for p in stock.values()),
            'stock_lifetime_win_fraction':sum(p>0 for p in stock.values())/len(stock),
            'stock_lifetime_profit_factor':float(sum(positive)/gross_losses) if gross_losses else None,
            'return_without_largest_positive_stock_contribution':float(total-sum(positive[:1])/100000),
            'return_without_top5_positive_stock_contributions':float(total-sum(positive[:5])/100000),
            'counterfactual_is_tradable':False})
    dependence=[]
    for a,r in all_returns.items():
        for label,values in [('daily_returns',r[1:]),('squared_daily_returns',r[1:]**2)]:
            lb=acorr_ljungbox(values,lags=[10,20],return_df=True)
            dependence.extend({'arm':a,'series':label,'lag':int(i),'statistic':float(v.lb_stat),
                'pvalue_uncorrected_descriptive':float(v.lb_pvalue)} for i,v in lb.iterrows())
    correlation=[{'left':a,'right':b,'daily_return_correlation':float(np.corrcoef(r,s)[0,1]),
        'both_negative_fraction':float(np.mean((r<0)&(s<0)))} for a,r in all_returns.items() for b,s in all_returns.items() if a<b]
    for name,rows in [('industry-loss-diagnostics',industry_rows),('stock-loss-diagnostics',stock_rows),
        ('regime-diagnostics',regime_rows),('benchmark-active-risk',risk),('winner-dependence',concentration),
        ('return-dependence',dependence),('strategy-correlations',correlation)]:
        write_csv(REPORT/'tables'/f'{name}.csv',rows)
    atomic_write_json(REPORT/'loss-and-regime-diagnostics.json',{'script_sha256':sha(__file__),
        'bindings':bindings,'benchmark_sha256':sha(WORK/'benchmark-public/normalized-inputs.json.gz'),
        'risk':risk,'concentration':concentration,
        'industry_contribution_reconciles':True,'all_regimes_known_by_previous_close':True,
        'limitations':['Industry PnL and economic weights are attribution, not sector returns or Brinson selection Alpha.',
            'Winning/losing units are stock lifetime or stock-industry lifetime contributions, not independent round-trip trades.',
            'Regime paths concatenate noncontiguous days only as a diagnostic, not an investable account.',
            'Removing winners and matching realized lagged exposure are influence/opportunity-cost diagnostics, not new trading policies.',
            'ADF/KPSS and Ljung-Box are descriptive diagnostics; no stable Alpha or mean-reversion certificate.']})
    print('LOSS AND REGIME DIAGNOSTICS',len(all_returns),'accounts',flush=True)


if __name__=='__main__':run()
