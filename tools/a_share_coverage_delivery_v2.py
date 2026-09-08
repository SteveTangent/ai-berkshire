"""Corrected independent checker: explicitly verified suspensions may carry their last price.
The original checker and already completed benchmark accounts remain preserved.
"""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import re
import numpy as np
from a_share_coverage_prepare import ROOT,FORK,OLD,WORK,REPORT,CONFIG,MAIN,sha
from a_share_coverage_extension_v2 import EXT
from a_share_portfolio_io import read_json,read_gzip_json,atomic_write_json,write_gzip_json
from a_share_portfolio_run import write_csv
from a_share_portfolio_validation_diagnostics import metrics
from a_share_fusion_benchmark import etf_account

D=Decimal


def validate_and_attribute():
    main=read_json(REPORT/'analysis-results.json');ext=read_json(REPORT/'extension-results.json')
    assert main['complete_accounts']==102 and len(ext['summaries'])==6 and not ext['failures']
    expected={(r['arm_id'],r['slippage_bps']):r for r in main['accounts']}
    bindings=[b for b in main['bindings'] if (b['id'],b['bps']) in expected]
    assert len(bindings)==102
    bindings.extend(dict(id=r['arm_id'],bps=r['slippage_bps'],path=r['result_path'],sha256=r['result_file_sha256']) for r in ext['summaries'])
    expected.update({(r['arm_id'],r['slippage_bps']):r for r in ext['summaries']})
    checks=[];accounts={}
    import a_share_candidate_event_study as E
    suspensions={}
    for label,p in [('old',WORK/'raw-inputs.json.gz'),('new',EXT/'raw-account-inputs.json.gz')]:
        data=read_gzip_json(p);suspensions[label]={}
        for symbol,sec in data['securities'].items():
            grouped=defaultdict(list)
            for row in sec['suspend_d']:grouped[row['trade_date']].append(row)
            suspensions[label][symbol]=grouped
        del data
    for b in bindings:
        p=FORK/b['path'];assert sha(p)==b['sha256'];r=read_gzip_json(p);s=expected[(b['id'],b['bps'])];daily=r['daily']
        days=[v['day'] for v in daily];assert days==sorted(set(days))
        nav=np.array([float(v['equity']) for v in daily]);ret=nav[1:]/nav[:-1]-1
        elapsed=(datetime.strptime(days[-1],'%Y%m%d')-datetime.strptime(days[0],'%Y%m%d')).days
        computed=dict(net_total_return=float(D(daily[-1]['equity'])/D(daily[0]['equity'])-1),
            annualized_return=float((nav[-1]/nav[0])**(365.25/elapsed)-1),
            maximum_drawdown=float(np.min(nav/np.maximum.accumulate(nav)-1)),
            sharpe_rf0=float(ret.mean()/ret.std(ddof=1)*np.sqrt(252)))
        for k,v in computed.items():assert abs(v-s[k])<1e-10,(b['id'],k,v,s[k])
        assert abs(np.prod(1+ret)-1-computed['net_total_return'])<1e-10
        for d in daily:
            assert D(d['cash'])>=0 and len(d['positions'])<=10
            assert all(D(q)>0 for q in d['positions'].values())
            assert D(d['equity'])==D(d['cash'])+D(d['stock_value'])+D(d['cash_receivable'])-D(d['estimated_liquidation_dividend_tax'])
            for symbol in d['stale_symbols']:
                rows=suspensions['new' if b['id'].endswith('_NEW_START') else 'old'][symbol].get(d['day'],[])
                assert E._suspension(rows,d['day'])[1],(b['id'],d['day'],symbol,'UNVERIFIED_STALE_MARK')
        stats_path=p.with_name(p.name.replace('.json.gz','-statistics.json'));st=read_json(stats_path)
        assert st['accounting_check']['status']=='PASS' and st['raw_price_check']['status']=='PASS'
        assert abs(np.prod([1+w['return'] for w in st['ten_session_returns']])-1-computed['net_total_return'])<1e-10
        attribution=defaultdict(lambda:D(0))
        for a in r['attributions']:attribution[a['day']]+=D(a['pnl_cny'])
        prev=D(100000)
        for d in daily:assert attribution[d['day']]==D(d['equity'])-prev;prev=D(d['equity'])
        checks.append(dict(**b,status='PASS',daily_marks=len(daily),actual_reviews=len(r['review_decisions']),verified_suspension_mark_days=sum(bool(v['stale_symbols']) for v in daily),metrics_recomputed=computed,
            cash_positions_raw_prices_fees_attribution='PASS',statistics_file_sha256=sha(stats_path)))
        accounts[(b['id'],b['bps'])]=r
    scope=read_json(REPORT/'execution-scope.json')
    protected=[dict(path=p,expected_sha256=h,actual_sha256=sha(ROOT/p),unchanged=sha(ROOT/p)==h) for p,h in scope['protected'].items()]
    assert all(x['unchanged'] for x in protected)
    atomic_write_json(REPORT/'delivery-checks.json',dict(status='PASS',stock_accounts=108,historical_main=102,new_date=6,checks=checks,
        protected=protected,formal_purchase_enabled=False,real_orders=0,forward_samples=0,code_sha256=sha(__file__),
        notes=['Existing stats.review_count counts available signal snapshots; actual account reviews are independently counted here.',
               'Ten-session reports contain a shorter final interval where the fixed end date truncates a full interval.']))
    write_csv(REPORT/'tables/extension-accounts.csv',[dict(arm=r['arm_id'],bps=r['slippage_bps'],total_return=r['net_total_return'],
        maximum_drawdown=r['maximum_drawdown'],sharpe_rf0=r['sharpe_rf0'],average_exposure=r['average_exposure'],
        fees_cny=r['trading_costs_cny'],actual_reviews=len(accounts[(r['arm_id'],r['slippage_bps'])]['review_decisions']),
        liquidation_return=r['net_liquidation_return']) for r in ext['summaries']])
    for name in ('C0_NEW_START','C1_NEW_START','MAIN_NEW_START'):
        r=accounts[(name,10)];write_csv(REPORT/f'tables/{name}-daily.csv',r['daily']);st=next(s for s in ext['summaries'] if s['arm_id']==name and s['slippage_bps']==10)
        write_csv(REPORT/f'tables/{name}-ten-session.csv',st['ten_session_returns'])
    r=accounts[('MAIN_NEW_START',10)];snapshots=read_json(ROOT/'.cache/asv3_quant/pit_industry_snapshots.json')['snapshots']
    master=read_json(ROOT/'.cache/asv3_quant/historical_security_master.json');names={s['ts_code']:s['name'] for s in master['records']}
    industry_rows={s['available_from']:{v['ts_code']:v for v in s['records']} for s in snapshots}
    by_stock=defaultdict(lambda:D(0));by_sector=defaultdict(lambda:D(0));secstocks=defaultdict(set)
    for a in r['attributions']:
        snap=max(d for d in industry_rows if d<a['day']);m=industry_rows[snap][a['symbol']]
        sector=m.get('industry_name',m['industry_code']);pnl=D(a['pnl_cny'])
        by_stock[a['symbol']]+=pnl;by_sector[sector]+=pnl;secstocks[sector].add(a['symbol'])
    stocks=[dict(symbol=s,name=names.get(s,s),net_pnl_cny=float(v)) for s,v in sorted(by_stock.items(),key=lambda p:p[1])]
    sectors=[dict(industry=s,net_pnl_cny=float(v),touched_securities=len(secstocks[s]),losing_securities=sum(by_stock[n]<0 for n in secstocks[s])) for s,v in sorted(by_sector.items(),key=lambda p:p[1])]
    assert sum(by_stock.values())==sum(by_sector.values())==D(r['daily'][-1]['equity'])-100000
    atomic_write_json(REPORT/'extension-attribution.json',dict(stocks=stocks,industries=sectors,net_pnl_cny=str(sum(by_stock.values())),
        definition='Exact daily stock assets plus settlement cash flows, including fees and dividend tax; industry membership is the latest snapshot strictly available before the day. This is contribution accounting, not causal sector Alpha.',
        result_sha256=sha(FORK/next(b['path'] for b in bindings if b['id']=='MAIN_NEW_START' and b['bps']==10))))
    write_csv(REPORT/'tables/extension-stock-contributions.csv',stocks);write_csv(REPORT/'tables/extension-industry-contributions.csv',sectors)
    print('DELIVERY CHECKS',len(checks),'PASS; new main sectors',sectors[:5],flush=True)


def figures():
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import pandas as pd
    plt.rcParams.update({'font.family':'DejaVu Sans','axes.spines.top':False,'axes.spines.right':False,'font.size':10})
    out=REPORT/'figures';out.mkdir(exist_ok=True)
    oldreport=ROOT/'docs/evaluation/2026-09-07-berkshire-strategy-fusion-v2'
    old=read_json(oldreport/'results-summary.json');new=read_json(REPORT/'extension-results.json')
    fig,ax=plt.subplots(1,2,figsize=(13,4.4));palette={'C0':'#9b728d','C1':'#d69a2d','MAIN':'#107c78','CSI300 TR':'#374f74','ETF':'#8796a5'}
    for aliases,summary,a in [({'C0':'C0','C1':'C1','C1_Q_MATCH':'MAIN'},old['accounts'],ax[0]),
                              ({'C0_NEW_START':'C0','C1_NEW_START':'C1','MAIN_NEW_START':'MAIN'},new['summaries'],ax[1])]:
        for ident,label in aliases.items():
            s=next(s for s in summary if s['arm_id']==ident and s['slippage_bps']==10);r=read_gzip_json(FORK/s['result_path'])
            a.plot(pd.to_datetime([r['day'] for r in r['daily']]),[float(d['equity'])/1000 for d in r['daily']],label=label,color=palette[label],lw=1.5)
    for a,p in [(ax[0],oldreport/'tables/benchmark-H00300-daily.csv'),(ax[1],REPORT/'tables/extension-H00300-daily.csv')]:
        d=pd.read_csv(p,dtype={'day':str});col='normalized_equity' if 'normalized_equity' in d else 'equity'
        a.plot(pd.to_datetime(d['day']),d[col]/1000,label='CSI300 TR',color=palette['CSI300 TR'],lw=1.3)
        a.axhline(100,color='#aaaaaa',lw=.6);a.grid(alpha=.15);a.set_ylabel('Account equity (CNY thousands)');a.legend(frameon=False,ncol=2)
    ax[0].set_title('Original period | 2020-08-17 to 2026-03-17')
    ax[1].set_title('New-date fresh start | 2026-03-17 to 2026-08-13')
    fig.suptitle('Fixed K1 candidates | 10 bps slippage + stock taxes and fees',x=.08,ha='left',fontsize=13)
    fig.tight_layout();fig.savefig(out/'account-comparison.png',dpi=180);plt.close(fig)
    rows=read_json(REPORT/'analysis-results.json')['accounts'];fig,axs=plt.subplots(1,3,figsize=(11,3.3))
    for ax,peers in zip(axs,[3,5,7]):
        vals=np.array([[next(r['net_total_return']*100 for r in rows if r['arm_id']==f'P{peers}_D{day}_R{retain}' and r['slippage_bps']==10) for retain in [15,20,30]] for day in [10,20,30]])
        ax.imshow(vals,vmin=0,vmax=70,cmap='YlGnBu');ax.set_xticks(range(3),[15,20,30]);ax.set_yticks(range(3),[10,20,30]);ax.set_xlabel('Retain rank');ax.set_ylabel('Review sessions');ax.set_title(f'Minimum other peers: {peers}')
        for (i,j),v in np.ndenumerate(vals):ax.text(j,i,f'{v:.1f}%',ha='center',va='center',color='white' if v>38 else '#202f42')
        if peers==5:ax.add_patch(plt.Rectangle((.5,.5),1,1,fill=False,edgecolor='#e05d24',lw=3))
    fig.suptitle('27 parameter neighbours | cumulative net return | orange = fixed MAIN')
    fig.tight_layout();fig.savefig(out/'parameter-neighborhood.png',dpi=180);plt.close(fig)
    print('FIGURES COMPLETE',flush=True)


if __name__=='__main__':
    validate_and_attribute();figures()
