"""Read-only case studies and attribution of the registered industry-cap contrast."""
from collections import defaultdict
from decimal import Decimal
import statistics

from a_share_portfolio_industry_diagnostic import BASE, WORK, REPORT
from a_share_portfolio_io import atomic_write_json, read_json, read_gzip_json
from a_share_portfolio_run import write_csv
from a_share_portfolio_industry_analysis import group_rows, total

D=Decimal


def main():
    analysis=read_json(REPORT/'analysis.json')
    base=read_gzip_json(WORK/'base-attribution.json.gz')['rows']
    cap=read_gzip_json(WORK/'cap-attribution.json.gz')['rows']
    a=read_gzip_json(WORK/'results/5bps/I_K1_RETAIN20.json.gz')
    b=read_gzip_json(WORK/'results/5bps/K_INDUSTRY_CAP2.json.gz')
    diffs=[]
    for code in sorted({r['industry_code'] for r in base+cap}):
        left=[r for r in base if r['industry_code']==code];right=[r for r in cap if r['industry_code']==code]
        name=max({r['industry_name'] for r in left+right},key=lambda s:(len(s),s))
        diffs.append({'industry_code':code,'industry_name':name,'base_net_pnl_cny':float(total(left,'net_pnl_cny')),
                      'cap_net_pnl_cny':float(total(right,'net_pnl_cny')),
                      'cap_minus_base_pnl_cny':float(total(right,'net_pnl_cny')-total(left,'net_pnl_cny'))})
    diffs.sort(key=lambda r:r['cap_minus_base_pnl_cny'],reverse=True)
    assert total(cap,'net_pnl_cny')-total(base,'net_pnl_cny')==D(b['daily'][-1]['equity'])-D(a['daily'][-1]['equity'])
    nav={r['day']:D(r['equity']) for r in a['daily']}
    exposure=[]
    for day,rows in group_rows(base,lambda r:r['day']).items():
        for code,items in group_rows(rows,lambda r:r['industry_code']).items():
            count=sum(D(r['held_after'])>0 for r in items)
            if count:
                exposure.append({'day':day,'industry_code':code,'industry_name':items[0]['industry_name'],
                    'name_count':count,'nav_weight':float(total(items,'stock_value_cny')/nav[day]),
                    'symbols':[r['symbol'] for r in items if D(r['held_after'])>0]})
    exposure.sort(key=lambda r:r['nav_weight'],reverse=True)
    candidate={p['date']:next(a for a in p['ablation']['arms'] if a['arm_id']=='B_K1_TOP10') for p in read_gzip_json(BASE/'frozen-candidates.json.gz')['periods']}
    data=read_gzip_json(BASE/'raw-outcomes.json.gz');episodes=[]
    for symbol,items in group_rows(base,lambda r:r['symbol']).items():
        current=None
        for r in items:
            if D(r['held_before'])==0 and D(r['held_after'])>0:
                if current is not None:episodes.append(current)
                signal=r['signal_day'];rank=next(x for x in candidate[signal]['audit_ranking'] if x['symbol']==symbol)
                prior=[x for x in data['technical_daily'][symbol] if x['trade_date']<=signal and x.get('trade_status')!='0']
                assert prior[-1]['trade_date']==signal
                current={'symbol':symbol,'signal_day':signal,'entry_day':r['day'],'exit_day':None,
                    'industry_code':r['industry_code'],'industry_name':r['industry_name'],'regime_at_entry':r['regime'],
                    'rank_at_entry':rank['rank'],'industry_strength_percentile_at_entry':rank['industry_strength_percentile'],
                    'prior_60_available_bar_price_return':float(prior[-1]['close'])/float(prior[-61]['close'])-1 if len(prior)>=61 else None,
                    'held_sessions':0,'net_pnl_cny':D(0),'cost_cny':D(0)}
            assert current is not None,(symbol,r['day'],'unattributable position episode')
            current['net_pnl_cny']+=D(r['net_pnl_cny']);current['cost_cny']+=D(r['trading_cost_cny'])
            current['held_sessions']+=D(r['held_after'])>0
            if D(r['held_before'])>0 and D(r['held_after'])==0:current['exit_day']=r['day']
        if current is not None:episodes.append(current)
    assert sum((r['net_pnl_cny'] for r in episodes),D(0))==total(base,'net_pnl_cny')
    for r in episodes:r['net_pnl_cny']=float(r['net_pnl_cny']);r['cost_cny']=float(r['cost_cny'])
    cases=[]
    for stock in analysis['stock'][:10]+analysis['stock'][-5:]:
        symbol=stock['symbol'];items=[r for r in episodes if r['symbol']==symbol]
        orders=[o for o in a['orders'] if o['symbol']==symbol and D(o['filled_qty'])>0]
        cases.append({'symbol':symbol,'name':stock['name'],'net_pnl_cny':stock['net_pnl_cny'],'episodes':items,
            'orders':[{k:o[k] for k in ('day','side','filled_qty','price','notional','reason')} for o in orders]})
    closed=[r for r in episodes if r['exit_day']]
    summary={'episode_count':len(episodes),'closed_episode_count':len(closed),
        'median_held_sessions':statistics.median(r['held_sessions'] for r in episodes),
        'closed_net_losing_fraction':sum(r['net_pnl_cny']<0 for r in closed)/len(closed),
        'closed_mean_winner_pnl_cny':statistics.mean(r['net_pnl_cny'] for r in closed if r['net_pnl_cny']>0),
        'closed_mean_loser_pnl_cny':statistics.mean(r['net_pnl_cny'] for r in closed if r['net_pnl_cny']<0),
        'prior60_median_for_closed_losers':statistics.median(r['prior_60_available_bar_price_return'] for r in closed if r['net_pnl_cny']<0 and r['prior_60_available_bar_price_return'] is not None),
        'prior60_median_for_closed_winners':statistics.median(r['prior_60_available_bar_price_return'] for r in closed if r['net_pnl_cny']>0 and r['prior_60_available_bar_price_return'] is not None)}
    output={'status':'EXACT_ACCOUNT_ATTRIBUTION_DESCRIPTIVE_CASES','cap_minus_base_by_industry':diffs,'maximum_concentration':exposure[0],
        'sessions_with_at_least_three_industry_names':len({r['day'] for r in exposure if r['name_count']>=3}),
        'episode_summary':summary,'cases':cases,
        'limitations':'Company contribution is conditional on the actual selection and trading path, not company quality or a buy-and-hold return. Cap deltas include changed cash, fills, prices and position size along both paths; not an isolated single-industry causal effect. Historical displayed names can differ from then-current names.'}
    atomic_write_json(REPORT/'cases.json',output)
    write_csv(REPORT/'holding-episodes.csv',episodes)
    write_csv(REPORT/'industry-cap-attribution.csv',diffs)
    print('CONCENTRATION',exposure[0]);print('EPISODES',summary)
    print('CAP_GAIN_BY_INDUSTRY',diffs[:7]);print('CAP_LOSS_BY_INDUSTRY',diffs[-7:])
    for case in cases[:6]:print('CASE',case)


if __name__=='__main__':main()
