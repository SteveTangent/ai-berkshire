"""Independently reconcile exported cash, shares, fees and comparative artifacts.

This reads completed outcomes. It does not select parameters or rerun selection.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
from pathlib import Path
import statistics
import subprocess

from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json
from a_share_portfolio_run import WORK, REPORT, FORK, write_csv

D=Decimal
ZERO=D(0)


def money(x):
    return x.quantize(D('.01'), rounding=ROUND_HALF_UP)


def reconcile(result, data, policy):
    cash=D(policy['capital']['initial_cny'])
    positions=defaultdict(lambda:ZERO)
    orders=defaultdict(list)
    for order in result['orders']:
        orders[order['day']].append(order)
    actions=[]
    for action in result['actions']:
        raw=next(r for r in data['securities'][action['symbol']]['dividend'] if r['ex_date']==action['ex'])
        proof=next((r for r in data['securities'][action['symbol']].get('corporate_action_evidence',[]) if r['ex_date']==action['ex']),{})
        actions.append({**action, 'pay':proof.get('pay_date',raw['pay_date']), 'activated':False,'paid':False})
    fills=0;fee_total=ZERO;tax_total=ZERO
    costs=policy['costs']
    for row in result['daily']:
        day=row['day']
        for action in actions:
            if not action['activated'] and action['ex']<=day:
                positions[action['symbol']]+=D(action['new_shares']);action['activated']=True
            if action['activated'] and not action['paid'] and D(action['gross_cash']) and action['pay']<=day:
                cash+=D(action['gross_cash']);action['paid']=True
        for order in orders[day]:
            qty=D(order['filled_qty'])
            if not qty: continue
            fills+=1;side=order['side'];sign=1 if side=='BUY' else -1
            assert qty==qty.to_integral_value()
            if side=='BUY':assert qty%100==0
            value=money(qty*D(order['price']))
            assert value==D(order['notional'])
            fees={
                'commission':money(max(value*D(costs['commission_rate']),D(costs['minimum_commission_cny']))),
                'transfer_fee':money(value*D(costs['transfer_fee_before_20220429' if day<'20220429' else 'transfer_fee_from_20220429'])),
                'stamp_tax':money(value*D(costs['sell_stamp_duty_before_20230828' if day<'20230828' else 'sell_stamp_duty_from_20230828'])) if side=='SELL' else ZERO,
                'slippage':money(value*D(result['slippage_bps'])/10000),
            }
            fees['total']=sum(fees.values(),ZERO)
            assert fees=={k:D(v) for k,v in order['fees'].items()}
            tax=D(order['dividend_tax'])
            cash-=sign*value+fees['total']+tax
            positions[order['symbol']]+=sign*qty
            fee_total+=fees['total'];tax_total+=tax
            assert cash==D(order['cash_after']),(day,order['symbol'],'cash_after')
        held={s:q for s,q in positions.items() if q}
        assert all(q>0 for q in held.values()) and len(held)<=10
        assert held=={s:D(q) for s,q in row['positions'].items()},(day,'share balance')
        assert cash==D(row['cash']),(day,'cash balance',cash,row['cash'])
        assert cash>=0 and fee_total==D(row['trading_costs_cumulative'])
        assert tax_total==D(row['dividend_tax_paid']),(day,'tax cash balance')
        receivable=sum((D(a['gross_cash']) for a in actions if a['activated'] and not a['paid']),ZERO)
        assert receivable==D(row['cash_receivable'])
        assert cash+D(row['stock_value'])+receivable-D(row['estimated_liquidation_dividend_tax'])==D(row['equity'])
    windows=result['daily']
    return {'status':'PASS','daily_cash_and_share_balances':len(windows),'independently_repriced_orders':fills,
            'fees_recomputed_from_policy':str(fee_total),'actual_dividend_tax_reconciled':str(tax_total),
            'entitlement_records':len(actions),'negative_cash_days':0,'excess_position_days':0}


def extra_metrics(result, stats):
    rows=result['daily'];initial=float(rows[0]['equity'])
    previous=[r for r in rows if r['day']<'20240101'][-1]
    middle=float(previous['equity']);last=float(rows[-1]['equity'])
    def segment(chosen,start_value):
        peak=start_value;dd=0
        for r in chosen:
            value=float(r['equity']);peak=max(peak,value);dd=min(dd,value/peak-1)
        return {'net_return':float(chosen[-1]['equity'])/start_value-1,'maximum_drawdown_from_segment_start':dd,
                'ending_date':chosen[-1]['day']}
    filled=[o for o in result['orders'] if float(o['filled_qty'])>0]
    return {'arm_id':result['arm']['id'],
            'segments':{'2020_to_2023':segment([r for r in rows if r['day']<'20240101'],initial),
                        '2024_to_2026':segment([r for r in rows if r['day']>previous['day']],middle)},
            'average_position_count':statistics.mean(len(r['positions']) for r in rows[1:]),
            'fully_cash_sessions':sum(not r['positions'] for r in rows[1:]),
            'zero_return_ten_session_windows':sum(r['return']==0 for r in stats['ten_session_returns']),
            'filled_order_reasons':dict(Counter(o['reason'] for o in filled)),
            'filled_buy_reasons':dict(Counter(o['reason'] for o in filled if o['side']=='BUY')),
            'filled_sell_reasons':dict(Counter(o['reason'] for o in filled if o['side']=='SELL')),
            'unfilled_order_reasons':dict(Counter(o.get('failure') for o in result['orders'] if not float(o['filled_qty']))),
            'expense_components_cny':{k:round(sum(float(o['fees'][k]) for o in filled),2) for k in ('commission','transfer_fee','stamp_tax','slippage')},
            'observed_path_pnl_before_trading_expenses_cny':round(last-initial+stats['trading_costs_cny'],2),
            'expense_attribution_warning':'Adding paid expenses describes the observed trade path; it is not a self-financing zero-cost strategy backtest.'}


def verify():
    data=read_gzip_json(WORK/'raw-outcomes.json.gz')
    policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json')
    candidates=read_gzip_json(WORK/'frozen-candidates.json.gz')
    registration=read_json(WORK/'registration.json')
    assert candidates['content_sha256']==registration['frozen_candidates_sha256']
    assert hashlib.sha256((WORK/'frozen-candidates.json.gz').read_bytes()).hexdigest()==registration['freeze_file_sha256']
    assert data['payload_sha256']==digest({k:v for k,v in data.items() if k!='payload_sha256'})
    verification={'created_at':datetime.now(timezone.utc).isoformat(),'status':'PASS','candidate_freeze_unchanged':True,
                  'source_payload_sha256':data['payload_sha256'],'versions':{},'fresh_tests':[],'source_only_repair_parity':[]}
    for version in ('v4','cost10bps-v4'):
        comparison=read_json(WORK/'results'/version/'comparison.json')
        assert comparison['status']=='COMPLETE' and len(comparison['summaries'])==8
        assert comparison['raw_data_sha256']==data['payload_sha256']
        assert comparison['candidates_sha256']==candidates['content_sha256']
        for path,sha in comparison['code_bindings'].items():
            assert hashlib.sha256((FORK/path).read_bytes()).hexdigest()==sha
        checked=[];metrics=[]
        for stats in comparison['summaries']:
            result=read_gzip_json(WORK/'results'/version/f"{stats['arm_id']}.json.gz")
            checked.append({'arm_id':stats['arm_id'],**reconcile(result,data,policy)})
            product=1.
            for w in stats['ten_session_returns']:product*=1+w['return']
            assert abs(product-1-stats['net_total_return'])<1e-12
            assert len(result['daily'])==1351 and len(stats['ten_session_returns'])==135
            metrics.append(extra_metrics(result,stats))
        verification['versions'][version]=checked
        atomic_write_json(REPORT/version/'diagnostics.json',{'status':'DESCRIPTIVE_DEVELOPMENT_ANALYSIS','metrics':metrics})
    for old,arms in [('v2',['C_K3_ENTRY','E_K3_ENTRY_EXIT']),('v3',[x['arm_id'] for x in read_json(WORK/'results/v3/comparison.json')['summaries']])]:
        for arm in arms:
            a=read_gzip_json(WORK/'results'/old/f'{arm}.json.gz');b=read_gzip_json(WORK/'results/v4'/f'{arm}.json.gz')
            assert a==b,(old,arm,'source-only repair changed unaffected result')
            verification['source_only_repair_parity'].append({'prior':old,'arm_id':arm,'result_unchanged':True})
    all_codes={};transitions=[];overlap=[]
    for period in candidates['periods']:
        all_codes[period['date']]={a['arm_id']:a['selected_symbols'] for a in period['ablation']['arms'] if a['arm_id'] in ('B_K1_TOP10','B_K3_TOP10')}
    days=sorted(all_codes)
    for day in days:overlap.append(len(set(all_codes[day]['B_K1_TOP10'])&set(all_codes[day]['B_K3_TOP10'])))
    for arm in ('B_K1_TOP10','B_K3_TOP10'):
        for first,second in zip(days,days[1:]):
            a,b=set(all_codes[first][arm]),set(all_codes[second][arm])
            transitions.append({'selector':arm,'previous':first,'date':second,'retained_names':len(a&b),'entered_names':len(b-a),'removed_names':len(a-b)})
    write_csv(REPORT/'candidate-transitions.csv',transitions)
    verification['candidate_diagnostics']={'mean_same_date_K1_K3_overlap':statistics.mean(overlap),
        'mean_names_retained_next_review':{arm:statistics.mean(x['retained_names'] for x in transitions if x['selector']==arm) for arm in ('B_K1_TOP10','B_K3_TOP10')}}
    g=read_gzip_json(WORK/'results/v4/G_K3_PYRAMID.json.gz');h=read_gzip_json(WORK/'results/v4/H_K3_PYRAMID_REDUCE.json.gz')
    verification['reduction_observation']={k:g[k]==h[k] for k in ('daily','orders','actions','final_liquidation')}
    test_files=['test_a_share_ten_session_portfolio.py','test_a_share_candidate_event_study.py','test_a_share_batched_team_public_outcomes.py']
    command=[str(FORK.parent.parent/'.venv/bin/python'),'-m','pytest',*[str(FORK/'tests'/f) for f in test_files],'-q']
    completed=subprocess.run(command,capture_output=True,text=True)
    verification['fresh_tests'].append({'test_files':test_files,'exit_code':completed.returncode,'output':completed.stdout+completed.stderr})
    assert completed.returncode==0,completed.stdout+completed.stderr
    verification['additional_code_bindings']={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(__file__),FORK/'tools/a_share_portfolio_analyze.py',FORK/'tools/a_share_portfolio_source_repairs.py')}
    atomic_write_json(REPORT/'verification.json',verification)
    print('PASS: 16 accounts, 21616 daily cash/share balances, all fixed candidates unchanged; '+completed.stdout.strip(),flush=True)


if __name__=='__main__':verify()
