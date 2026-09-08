"""Descriptive analysis of sealed industry-control outputs; no strategy tuning."""
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
import statistics

import numpy as np

from a_share_portfolio_io import atomic_write_json, read_json, read_gzip_json
from a_share_portfolio_run import write_csv
from a_share_portfolio_industry_diagnostic import WORK, REPORT, BASE, ROOT
from a_share_portfolio_analyze import block_interval

D=Decimal


def group_rows(rows, key):
    result=defaultdict(list)
    for r in rows:result[key(r)].append(r)
    return result


def total(rows,field):
    return sum((D(r[field]) for r in rows),D(0))


def main():
    comparison=read_json(WORK/'comparison.json');assert comparison['status']=='COMPLETE'
    rows=read_gzip_json(WORK/'base-attribution.json.gz')['rows']
    result=read_gzip_json(WORK/'results/5bps/I_K1_RETAIN20.json.gz')
    base=next(s for s in comparison['summaries'] if s['arm_id']=='I_K1_RETAIN20' and s['slippage_bps']=='5')
    context={p['day']:p for p in read_gzip_json(WORK/'context.json.gz')['periods']}
    names={r['ts_code']:r['name'] for r in read_json(ROOT/'.cache/asv3_quant/historical_security_master.json')['records']}
    industry_aliases={code:sorted({r['industry_name'] for r in rs}) for code,rs in group_rows(rows,lambda r:r['industry_code']).items()}
    # Aggregation uses the frozen code, not spelling/PDF truncation variants of
    # the label. Different historical codes (including 85/86) remain separate.
    industry_names={code:max(labels,key=lambda s:(len(s),s)) for code,labels in industry_aliases.items()}
    bystock=group_rows(rows,lambda r:r['symbol']);stocks=[]
    for symbol,items in bystock.items():
        episodes=[];active=None
        for r in items:
            if D(r['held_after'])>0:
                if active is None:active={'entry_day':r['day'],'marked_held_sessions':0,'end_day':r['day'],'closed':False}
                active['marked_held_sessions']+=1;active['end_day']=r['day']
            elif active is not None:
                active['closed']=True;active['end_day']=r['day'];episodes.append(active);active=None
        if active is not None:episodes.append(active)
        stocks.append({'symbol':symbol,'name':names.get(symbol,symbol),
            'industry_names':' / '.join(sorted({industry_names[r['industry_code']] for r in items})),
            'net_pnl_cny':float(total(items,'net_pnl_cny')),
            'trading_cost_cny':float(total(items,'trading_cost_cny')),
            'observed_path_before_trading_cost_pnl_cny':float(total(items,'net_pnl_cny')+total(items,'trading_cost_cny')),
            'buy_notional_cny':float(total(items,'buy_notional_cny')),
            'sell_notional_cny':float(total(items,'sell_notional_cny')),
            'stock_capital_days_cny':float(total(items,'stock_value_cny')),
            'held_sessions':sum(D(r['stock_value_cny'])>0 for r in items),
            'position_episode_count':len(episodes),'completed_episodes':sum(e['closed'] for e in episodes),
            'mean_episode_held_sessions':statistics.mean(e['marked_held_sessions'] for e in episodes) if episodes else 0,
            'first_entry':episodes[0]['entry_day'] if episodes else None,'last_exit_or_mark':episodes[-1]['end_day'] if episodes else None,
            'annual_pnl_cny':{yr:float(total(rs,'net_pnl_cny')) for yr,rs in group_rows(items,lambda r:r['day'][:4]).items()}})
    stocks.sort(key=lambda x:x['net_pnl_cny'])
    sectors=[];capital_days=total(rows,'stock_value_cny')
    for code,items in group_rows(rows,lambda r:r['industry_code']).items():
        name=industry_names[code]
        symbol_pnls=[total(rs,'net_pnl_cny') for rs in group_rows(items,lambda r:r['symbol']).values()]
        invested=total(items,'stock_value_cny')
        sectors.append({'industry_code':code,'industry_name':name,'source_label_aliases':industry_aliases[code],'net_pnl_cny':float(total(items,'net_pnl_cny')),
            'trading_cost_cny':float(total(items,'trading_cost_cny')),
            'stock_count':len(symbol_pnls),'losing_stock_count':sum(p<0 for p in symbol_pnls),
            'losing_stock_fraction':sum(p<0 for p in symbol_pnls)/len(symbol_pnls),
            'gross_losing_stock_pnl_cny':float(sum((p for p in symbol_pnls if p<0),D(0))),
            'gross_winning_stock_pnl_cny':float(sum((p for p in symbol_pnls if p>0),D(0))),
            'stock_capital_days_cny':float(invested),'share_of_invested_capital_days':float(invested/capital_days),
            'net_pnl_per_252_capital_days':float(total(items,'net_pnl_cny')/invested*252) if invested else None,
            'annual_pnl_cny':{yr:float(total(rs,'net_pnl_cny')) for yr,rs in group_rows(items,lambda r:r['day'][:4]).items()}})
    sectors.sort(key=lambda x:x['net_pnl_cny'])
    stockyear=[{'symbol':s['symbol'],'name':s['name'],'industry_names':s['industry_names'],'year':yr,'net_pnl_cny':p} for s in stocks for yr,p in s['annual_pnl_cny'].items()]
    sectoryear=[{'industry_code':s['industry_code'],'industry_name':s['industry_name'],'year':yr,'net_pnl_cny':p} for s in sectors for yr,p in s['annual_pnl_cny'].items()]
    drawdown_rows=[r for r in rows if base['maximum_drawdown_peak']<r['day']<=base['maximum_drawdown_trough']]
    drawdown_sectors=sorted([{'industry_code':code,'industry_name':industry_names[code],'net_pnl_cny':float(total(rs,'net_pnl_cny'))} for code,rs in group_rows(drawdown_rows,lambda r:r['industry_code']).items()],key=lambda r:r['net_pnl_cny'])
    regime=[]
    windows=base['ten_session_returns']
    for state in ('RISK_OFF','NEUTRAL','RISK_ON'):
        chosen=[w for w in windows if context[w['start']]['regime']==state]
        regime.append({'state':state,'window_count':len(chosen),'mean_account_return':statistics.mean(w['return'] for w in chosen),
            'mean_benchmark_price_return':statistics.mean(w['benchmark_price_return'] for w in chosen),
            'mean_excess_return':statistics.mean(w['return']-w['benchmark_price_return'] for w in chosen),
            'positive_fraction':sum(w['return']>0 for w in chosen)/len(chosen),
            'account_pnl_cny':float(total([r for r in rows if r['regime']==state],'net_pnl_cny'))})
    data=read_gzip_json(BASE/'raw-outcomes.json.gz');benchmark={r['trade_date']:float(r['close']) for r in data['benchmark_daily']}
    daily=result['daily'];account_r=np.array([float(b['equity'])/float(a['equity'])-1 for a,b in zip(daily,daily[1:])]);bench_r=np.array([benchmark[b['day']]/benchmark[a['day']]-1 for a,b in zip(daily,daily[1:])])
    regression={'daily_correlation_with_price_benchmark':float(np.corrcoef(account_r,bench_r)[0,1]),
        'daily_beta_to_price_benchmark':float(np.cov(account_r,bench_r,ddof=0)[0,1]/np.var(bench_r)),
        'arithmetic_upside_capture':float(account_r[bench_r>0].sum()/bench_r[bench_r>0].sum()),
        'arithmetic_downside_capture':float(account_r[bench_r<0].sum()/bench_r[bench_r<0].sum()),
        'capture_definition':'Arithmetic sums on benchmark-positive/negative days; not compounded regime returns, correlation is descriptive, not causal.'}
    pairs=[]
    for slip in ('5','10'):
        choices={s['arm_id']:s for s in comparison['summaries'] if s['slippage_bps']==slip}
        for left,right in [('I_K1_RETAIN20','CSI300_PRICE'),('K_INDUSTRY_CAP2','I_K1_RETAIN20'),('L_CONSTANT_HALF','I_K1_RETAIN20'),('M_RISK_OFF_HALF','I_K1_RETAIN20'),('N_CAP2_RISK_OFF_HALF','I_K1_RETAIN20'),('M_RISK_OFF_HALF','L_CONSTANT_HALF')]:
            a=choices[left]
            b=[w['benchmark_price_return'] for w in a['ten_session_returns']] if right=='CSI300_PRICE' else [w['return'] for w in choices[right]['ten_session_returns']]
            diffs=[w['return']-r for w,r in zip(a['ten_session_returns'],b)]
            pairs.append({'slippage_bps':slip,'comparison':left+' minus '+right,'ten_session_positive_fraction':sum(v>0 for v in diffs)/len(diffs),
                'block_intervals':[block_interval(diffs,n,seed=20260906) for n in (3,6)]})
    aggregate={'stock_count':len(stocks),'losing_stock_count':sum(s['net_pnl_cny']<0 for s in stocks),
        'losing_stock_fraction':sum(s['net_pnl_cny']<0 for s in stocks)/len(stocks),
        'losing_before_trading_cost_count':sum(s['observed_path_before_trading_cost_pnl_cny']<0 for s in stocks),
        'positive_before_cost_but_negative_net_count':sum(s['observed_path_before_trading_cost_pnl_cny']>0 and s['net_pnl_cny']<0 for s in stocks),
        'total_net_pnl_cny':float(total(rows,'net_pnl_cny')),'total_trading_cost_cny':float(total(rows,'trading_cost_cny')),
        'observed_path_before_cost_pnl_cny':float(total(rows,'net_pnl_cny')+total(rows,'trading_cost_cny')),
        'gross_negative_stock_pnl_cny':sum(s['net_pnl_cny'] for s in stocks if s['net_pnl_cny']<0),
        'gross_positive_stock_pnl_cny':sum(s['net_pnl_cny'] for s in stocks if s['net_pnl_cny']>0),
        'worst_ten_pnl_cny':sum(s['net_pnl_cny'] for s in stocks[:10]),'best_ten_pnl_cny':sum(s['net_pnl_cny'] for s in stocks[-10:]),
        'industry_count':len(sectors),'negative_industry_count':sum(s['net_pnl_cny']<0 for s in sectors),
        'position_episode_count':sum(s['position_episode_count'] for s in stocks),
        'mean_marked_held_sessions_per_episode':sum(s['held_sessions'] for s in stocks)/sum(s['position_episode_count'] for s in stocks)}
    assert total(rows,'net_pnl_cny')==D(daily[-1]['equity'])-D(daily[0]['equity'])
    assert total(rows,'trading_cost_cny')==D(daily[-1]['trading_costs_cumulative'])
    assert abs(sum(s['net_pnl_cny'] for s in sectors)-aggregate['total_net_pnl_cny'])<1e-7
    analysis={'status':'DESCRIPTIVE_OUTCOME_INFORMED_DEVELOPMENT','aggregate':aggregate,'regime':regime,'regression':regression,
        'drawdown':{'peak':base['maximum_drawdown_peak'],'trough':base['maximum_drawdown_trough'],'industry_contributions':drawdown_sectors},
        'stock':stocks,'industry':sectors,'paired_statistics':pairs,
        'warnings':['Stock net PnL is a contribution in CNY, not an investable per-stock return.','Industry aggregation follows historical frozen codes; spelling aliases under the same code are combined. Different historical codes remain separate.','Industry net PnL is account attribution, not benchmark-sector allocation/selection attribution.','Names are display-only master data; sector classification is PIT.','Observed-path pre-fee PnL is not a zero-cost counterfactual account.','All dates and tests are development; intervals are exploratory and not multiplicity-adjusted.']}
    atomic_write_json(REPORT/'analysis.json',analysis)
    for filename,items in [('stock-attribution.csv',stocks),('industry-attribution.csv',sectors),('stock-year-attribution.csv',stockyear),('industry-year-attribution.csv',sectoryear),('market-state-returns.csv',regime),('drawdown-industry-attribution.csv',drawdown_sectors)]:write_csv(REPORT/filename,items)
    print('AGGREGATE',aggregate,flush=True)
    print('WORST_STOCKS',stocks[:12],flush=True)
    print('WORST_INDUSTRIES',sectors[:12],flush=True)
    print('REGIME',regime,'REGRESSION',regression,flush=True)


if __name__=='__main__':main()
