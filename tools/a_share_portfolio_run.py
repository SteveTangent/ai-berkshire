"""Run all preregistered portfolios and write full auditable result tables."""
from __future__ import annotations
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import statistics

import a_share_ten_session_portfolio as portfolio
import a_share_candidate_event_study as E
from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json, write_gzip_json

FORK=Path(__file__).resolve().parents[1]
WORK=FORK/'local/ten-session-portfolio-20260905'
ROOT=FORK.parent.parent
REPORT=ROOT/'docs/evaluation/2026-09-05-berkshire-ten-session-portfolio'


def statistics_for(result, review_days, benchmark):
    rows=result['daily']; nav=[float(r['equity']) for r in rows]
    first=nav[0];peak=first;max_dd=0.;peak_day=rows[0]['day'];worst_peak=peak_day;trough_day=peak_day
    for r,value in zip(rows,nav):
        if value>=peak:peak,peak_day=value,r['day']
        dd=value/peak-1
        if dd<max_dd:max_dd,worst_peak,trough_day=dd,peak_day,r['day']
    pre_trough_peak=max(float(r['equity']) for r in rows if r['day']<=trough_day)
    recovered=next((r['day'] for r in rows if r['day']>trough_day and float(r['equity'])>=pre_trough_peak),None)
    elapsed=(datetime.strptime(rows[-1]['day'],'%Y%m%d')-datetime.strptime(rows[0]['day'],'%Y%m%d')).days
    byday={r['day']:float(r['equity']) for r in rows}
    stops=review_days[1:]+[rows[-1]['day']]
    windows=[{'start':a,'end':b,'return':byday[b]/byday[a]-1,
              'benchmark_price_return':float(benchmark[b]['close'])/float(benchmark[a]['close'])-1} for a,b in zip(review_days,stops)]
    annual=[];lastnav=first;lastday=rows[0]['day']
    for year in sorted({r['day'][:4] for r in rows}):
        yr=[r for r in rows if r['day'].startswith(year)]
        end=float(yr[-1]['equity'])
        annual.append({'year':year,'start':lastday,'end':yr[-1]['day'],'return':end/lastnav-1,
                       'benchmark_price_return':float(benchmark[yr[-1]['day']]['close'])/float(benchmark[lastday]['close'])-1,
                       'partial_year':year in (rows[0]['day'][:4],rows[-1]['day'][:4])})
        lastnav,lastday=end,yr[-1]['day']
    filled=[o for o in result['orders'] if float(o['filled_qty'])>0]
    turnover=sum(float(o['notional']) for o in filled)
    daily_returns=[b/a-1 for a,b in zip(nav,nav[1:])]
    summary={'arm_id':result['arm']['id'],'status':result['status'],'start':rows[0]['day'],'end':rows[-1]['day'],
             'review_count':len(review_days),'ten_session_window_count':len(windows),'daily_marks':len(rows),
             'net_total_return':nav[-1]/first-1,'ending_nav_cny':nav[-1],
             'annualized_return':(nav[-1]/first)**(365.25/elapsed)-1,'maximum_drawdown':max_dd,
             'maximum_drawdown_peak':worst_peak,'maximum_drawdown_trough':trough_day,'recovery_day':recovered,
             'average_exposure':statistics.mean(float(r['stock_value'])/float(r['equity']) for r in rows[1:]),
             'annualized_daily_volatility':statistics.pstdev(daily_returns)*(252**.5),
             'turnover_both_sides_cny':turnover,'turnover_over_average_nav':turnover/statistics.mean(nav),
             'filled_orders':len(filled),'unfilled_orders':len(result['orders'])-len(filled),
             'trading_costs_cny':float(rows[-1]['trading_costs_cumulative']),
             'dividend_tax_paid_cny':float(rows[-1]['dividend_tax_paid']),
             'estimated_end_dividend_tax_liability_cny':float(rows[-1]['estimated_liquidation_dividend_tax']),
             'net_liquidation_return':float(result['final_liquidation']['nav']['equity'])/first-1,
             'liquidation_fully_executable':result['final_liquidation']['fully_executable'],
             'benchmark_price_index_return':float(benchmark[rows[-1]['day']]['close'])/float(benchmark[rows[0]['day']]['close'])-1,
             'ten_session_win_fraction':sum(w['return']>0 for w in windows)/len(windows),
             'ten_session_mean_return':statistics.mean(w['return'] for w in windows),
             'calendar_year_returns':annual,'ten_session_returns':windows}
    return summary


def write_csv(path, rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    if not rows:return
    fields=list(dict.fromkeys(k for r in rows for k in r))
    with path.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
        writer.writerows({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in r.items()} for r in rows)


def run(version,slippage=None):
    policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json')
    registration=read_json(WORK/'registration.json')
    candidates=read_gzip_json(WORK/'frozen-candidates.json.gz')
    assert candidates['content_sha256']==registration['frozen_candidates_sha256']
    bindings={path:hashlib.sha256((FORK/path).read_bytes()).hexdigest() for path in registration['code_bindings']}
    drift={p:{'frozen':registration['code_bindings'][p],'current':v} for p,v in bindings.items() if v!=registration['code_bindings'][p]}
    if drift:
        amendment=read_json(WORK/f'engineering-amendment-{version}.json')
        assert amendment['changes']==drift and amendment['return_based_policy_tuning'] is False
    out=WORK/'results'/version
    assert not out.exists(),'Immutable run output already exists'
    out.mkdir(parents=True)
    data=read_gzip_json(WORK/'raw-outcomes.json.gz')
    assert data['payload_sha256']==digest({k:v for k,v in data.items() if k!='payload_sha256'})
    frozen={p['date']:{'K3':next(a['selected_symbols'] for a in p['ablation']['arms'] if a['arm_id']=='B_K3_TOP10'),
                       'K1':next(a['selected_symbols'] for a in p['ablation']['arms'] if a['arm_id']=='B_K1_TOP10')} for p in candidates['periods']}
    signals={s:portfolio.causal_signals(rows) for s,rows in data['technical_daily'].items()}
    evidence=[e for sec in data['securities'].values() for e in sec.get('corporate_action_evidence',[])]
    evidence.sort(key=lambda e:(e['ts_code'],e['ex_date'],e['raw_row_sha256']))
    protocol=portfolio.protocol(policy,slippage)
    if evidence:
        protocol['approved_corporate_action_evidence_sha256']=digest(evidence)
        protocol['cash_precision_policy']=read_json(FORK/'config/a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json')['cash_precision_policy']
    facts,audit=E._approved_action_facts(data,protocol,set(data['securities']))
    atomic_write_json(out/'corporate-action-evidence-audit.json',audit)
    summary=[];failures=[]
    benchmark={r['trade_date']:r for r in data['benchmark_daily']}
    for arm in policy['arms']:
        try:
            result=portfolio.simulate(policy,arm,data,signals,frozen,facts,slippage)
            write_gzip_json(out/f"{arm['id']}.json.gz",result)
            stats=statistics_for(result,sorted(frozen),benchmark)
            atomic_write_json(out/f"{arm['id']}-statistics.json",stats)
            summary.append(stats)
            print(arm['id'],'COMPLETE', {k:round(stats[k],6) for k in ('net_total_return','annualized_return','maximum_drawdown','average_exposure')},flush=True)
            write_csv(REPORT/version/f"{arm['id']}-daily-nav.csv",result['daily'])
            write_csv(REPORT/version/f"{arm['id']}-orders.csv",result['orders'])
            write_csv(REPORT/version/f"{arm['id']}-ten-session-returns.csv",stats['ten_session_returns'])
        except E.OutcomeBlocked as exc:
            failure={'arm_id':arm['id'],'status':'BLOCKED','reason':str(exc)}
            failures.append(failure);print(failure,flush=True)
    report={'schema':'BerkshireTenSessionPortfolioComparison.v1','version':version,'created_at':datetime.now(timezone.utc).isoformat(),
            'status':'COMPLETE' if not failures else 'BLOCKED_INCOMPLETE_COMPARISON',
            'raw_data_sha256':data['payload_sha256'],'candidates_sha256':candidates['content_sha256'],
            'code_bindings':bindings,'policy_sha256':digest(policy),'slippage_bps':slippage or policy['costs']['slippage_bps_per_side'],
            'summaries':summary,'failures':failures,'formal_purchase_enabled':False}
    atomic_write_json(out/'comparison.json',report)
    atomic_write_json(REPORT/version/'comparison.json',report)
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--version',required=True);parser.add_argument('--slippage')
    args=parser.parse_args();run(args.version,args.slippage)
