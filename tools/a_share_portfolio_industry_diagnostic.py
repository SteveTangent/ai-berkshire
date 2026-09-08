"""Source-bound, outcome-informed stock/industry attribution and four controls.

No original policy or frozen candidate is changed. Account execution is delegated
to the previously audited fork engine. Industry comes from archived PIT snapshots.
"""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from copy import copy, deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
from pathlib import Path
import sqlite3
import statistics

import a_share_candidate_event_study as E
import a_share_ten_session_portfolio as P
import a_share_sector_leadership as S
from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json, write_gzip_json
from a_share_portfolio_prepare import market_before
from a_share_portfolio_retention import targets_for
from a_share_portfolio_run import FORK, ROOT, WORK as BASE, statistics_for, write_csv
from a_share_portfolio_verify import reconcile

WORK = FORK/'local/portfolio-industry-diagnostic-20260906'
REPORT = ROOT/'docs/evaluation/2026-09-06-berkshire-stock-industry-diagnostic'
D = Decimal
ZERO = D(0)
BASE_ARM = {'id':'I_K1_RETAIN20','selector':'K1','entry_filter':False,'trend_exit':False,'sizing':'FULL','reduce':False}
VARIANTS = [
    {'id':'I_K1_RETAIN20','industry_cap':None,'weight_rule':'FULL'},
    {'id':'K_INDUSTRY_CAP2','industry_cap':2,'weight_rule':'FULL'},
    {'id':'L_CONSTANT_HALF','industry_cap':None,'weight_rule':'HALF'},
    {'id':'M_RISK_OFF_HALF','industry_cap':None,'weight_rule':'RISK_OFF_HALF'},
    {'id':'N_CAP2_RISK_OFF_HALF','industry_cap':2,'weight_rule':'RISK_OFF_HALF'},
]


def capped_targets(holdings, top10, top20, industry, cap):
    if cap is None:
        return targets_for(holdings, top10, top20)
    assert top10 == top20[:len(top10)] and cap == 2
    priority = [s for s in top20 if s in holdings]
    priority += [s for s in top10 if s not in priority]
    selected=[]; counts=Counter()
    for symbol in priority:
        code=industry[symbol]['industry_code']
        assert code and code != 'UNKNOWN', (symbol, 'classification missing')
        if counts[code] < cap and len(selected) < 10:
            selected.append(symbol);counts[code]+=1
    return selected


def prepare():
    """Fill only missing market-state metadata, never mutate the candidate freeze."""
    assert not (WORK/'context.json.gz').exists()
    frozen=read_gzip_json(BASE/'frozen-candidates.json.gz')
    assert digest({k:v for k,v in frozen.items() if k!='content_sha256'})==frozen['content_sha256']
    snapshots=read_json(ROOT/'.cache/asv3_quant/pit_industry_snapshots.json')['snapshots']
    market_policy=read_json(FORK/'config/a_share_sector_leadership_policy.json')['market_regime']
    assert market_policy['breadth_window_sessions']==market_policy['trend_window_sessions']==60
    assert float(market_policy['breadth_midpoint'])==.5
    universes={r['date']:r for r in read_gzip_json(ROOT/'.cache/upstream_berkshire/candidate_validation_150/effective-universes-v1.json.gz')['dates']}
    con=sqlite3.connect(f'file:{ROOT}/.cache/asv3_quant/strategy_history.sqlite?mode=ro',uri=True)
    con.row_factory=sqlite3.Row
    periods=[]
    for p in frozen['periods']:
        day=p['date'];snap=max((s for s in snapshots if s['available_from']<=day),key=lambda s:s['available_from'])
        assert snap['available_from']==p['industry_snapshot_available_from']
        expected=snap['source_sha256'] if p['reuse_previous_input_only'] else digest(snap)
        assert expected==p['industry_snapshot_source_sha256']
        industry={r['ts_code']:{'industry_code':r['industry_code'],'industry_name':r['industry_name']} for r in snap['records']}
        ranking=next(a['audit_ranking'] for a in p['ablation']['arms'] if a['arm_id']=='B_K1_TOP10')
        for row in ranking:
            assert row['industry_code']==industry[row['symbol']]['industry_code'],(day,row['symbol'],'rank industry mismatch')
        if 'industry_by_selected_symbol' in p:
            for symbol, classification in p['industry_by_selected_symbol'].items():
                assert classification==industry[symbol],(day,symbol,'frozen classification mismatch')
        extra={}
        if p.get('market_regime'):
            regime=p['market_regime'];origin='unchanged original frozen market regime'
        else:
            u=universes[day]
            assert u['eligible_symbols_sha256']==p['effective_universe_symbols_sha256']
            bench, stocks, sha=market_before(con, day, u['eligible_symbols'])
            assert sha==p['market_input_sha256'],(day,'market source drift')
            sessions=[r['trade_date'] for r in bench];b=[r['close'] for r in bench]
            aligned={s:S._aligned(rows,sessions,day,s) for s,rows in stocks.items() if s in industry}
            known=[v for s,v in aligned.items() if v[-1] is not None and S._moving_average(v,60) is not None]
            breadth=sum(v[-1]>S._moving_average(v,60) for v in known)/len(known)
            ma=S._moving_average(b,60)
            regime='RISK_ON' if b[-1]>ma and breadth>=.5 else 'RISK_OFF' if b[-1]<ma and breadth<.5 else 'NEUTRAL'
            origin='same native MA60 and broad-market breadth rule; exact frozen market input hash verified'
            extra={'market_input_sha256_verified':sha,'breadth_above_ma60':breadth,'breadth_denominator':len(known)}
            print('Missing context reconstructed:',day,regime,flush=True)
        b=[dict(r) for r in reversed(list(con.execute('select trade_date,close from benchmark_bars where trade_date<=? order by trade_date desc limit 61',(day,))))]
        assert len(b)==61 and b[-1]['trade_date']==day
        periods.append({'day':day,'regime':regime,'regime_origin':origin,
            'benchmark_return60':b[-1]['close']/b[0]['close']-1,
            'benchmark_close_over_ma60':b[-1]['close']/statistics.mean(r['close'] for r in b[-60:])-1,
            'snapshot_available_from':snap['available_from'],'snapshot_digest':digest(snap),
            'official_source_sha256':snap['source_sha256'],'industry':industry,**extra})
    con.close()
    body={'source_candidate_sha256':frozen['content_sha256'],'periods':periods,
          'classification':'official CSRC two-digit PIT industry; name from the same snapshot',
          'market_state_is_sentiment_measure':False,'model_calls':0,'asv3_runtime_used':False}
    body['content_sha256']=digest(body)
    write_gzip_json(WORK/'context.json.gz',body)
    write_csv(REPORT/'market-state-inputs.csv',[{k:v for k,v in p.items() if k!='industry'} for p in periods])
    print('CONTEXT COMPLETE',len(periods),Counter(p['regime'] for p in periods),flush=True)


def register():
    assert not (WORK/'registration.json').exists()
    candidates=read_gzip_json(BASE/'frozen-candidates.json.gz')
    context=read_gzip_json(WORK/'context.json.gz')
    policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json')
    registration={'schema':'BerkshireIndustryDiagnosticRegistration.v1','created_at':datetime.now(timezone.utc).isoformat(),
        'identity':policy['identity'],'program_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'base_engine_sha256':hashlib.sha256((FORK/'tools/a_share_ten_session_portfolio.py').read_bytes()).hexdigest(),
        'base_policy_sha256':digest(policy),'frozen_candidates_sha256':candidates['content_sha256'],
        'raw_data_sha256':'99a0ce1f53869e7c173790ceb6c32b3f0c418622616e2aa28113c0030ed776c2',
        'context_sha256':context['content_sha256'],'variants':VARIANTS,'slippage_bps':['5','10'],
        'scope':'Four fixed outcome-informed development controls plus exact base replication; not an original P3 defensive-leader replication.',
        'industry_cap_rule':'Existing Top20 holdings in rank order first, then original Top10 new names; at most two target names per PIT CSRC industry. Do not substitute rank 11. Remaining allocation is cash. Pending exits may temporarily exceed a target cap; measure violations.',
        'risk_rule':'At each ten-session close review, use 5% single-name targets in RISK_OFF and 10% otherwise; next-session execution. Fixed half targets isolate lower exposure. No daily forced regime change.',
        'attribution':'Per-symbol change in marked stock plus dividend receivable minus contingent liquidation tax, plus net symbol cashflows, including actual fees and dividends. Sum must reconcile exactly with every daily NAV delta.',
        'information_cutoff':'Use industry/regime known at preceding review for subsequent returns; same-day close review applies no earlier than next session.',
        'outcome_informed_development':True,'parameter_search':False,'actual_brokerage_returns':False,
        'formal_purchase_enabled':False,'model_calls_allowed':False}
    atomic_write_json(WORK/'registration.json',registration);atomic_write_json(REPORT/'registration.json',registration)
    print('REGISTERED',digest(registration),flush=True)


def asset_by_symbol(account,day):
    assets=defaultdict(lambda:ZERO)
    for s,q in account.holdings().items():assets[s]+=q*account.last[s]
    next_day=(datetime.strptime(day,'%Y%m%d')+timedelta(days=1)).strftime('%Y%m%d')
    for ent in account.distributions:
        if not ent['activated']:continue
        if not ent['paid']:assets[ent['symbol']]+=ent['gross_cash']
        for part in ent['parts']:
            if part['remaining']:
                assets[ent['symbol']]-=E._money(part['remaining']*ent['taxbase']*E._dividend_tax_rate(part['acquired'],next_day,account.fees))
    return assets


def simulate(policy,variant,data,signals,frozen,facts,slippage,context,attribute=False):
    arm={**BASE_ARM,'id':variant['id']}
    account=P.Account(policy,arm,data,signals,facts,slippage)
    calendar=data['calendar_sessions'];days=sorted(frozen)
    indexes=[calendar.index(day) for day in days]
    assert all(b-a==10 for a,b in zip(indexes,indexes[1:]))
    start,end=indexes[0],indexes[-1]+10
    targets=None;decisions=[];attribution=[];industry_exposure=[]
    previous_assets={};active_context=None;previous_nav=D(policy['capital']['initial_cny'])
    for day in calendar[start:end+1]:
        order_start=len(account.orders)
        pre_distributions=[(ent['activated'],ent['paid'],ent['deferred_sale_tax']) for ent in account.distributions] if attribute else []
        previous_holdings=account.holdings()
        account.opening(day,targets);account.closing(day)
        if attribute:
            cashflows=defaultdict(lambda:ZERO);expenses=defaultdict(lambda:ZERO);buys=defaultdict(lambda:ZERO);sells=defaultdict(lambda:ZERO)
            for o in account.orders[order_start:]:
                if not o['filled_qty']:continue
                s=o['symbol'];sign=1 if o['side']=='BUY' else -1
                cashflows[s]-=sign*o['notional']+o['fees']['total']+o['dividend_tax']
                expenses[s]+=o['fees']['total']
                (buys if sign==1 else sells)[s]+=o['notional']
            for i,ent in enumerate(account.distributions):
                active,paid,deferred=pre_distributions[i] if i<len(pre_distributions) else (False,False,ZERO)
                if ent['paid'] and not paid:cashflows[ent['symbol']]+=ent['gross_cash']
                if ent['activated'] and not active:cashflows[ent['symbol']]-=deferred
            assets=asset_by_symbol(account,day);pnl_sum=ZERO
            for s in sorted(set(assets)|set(previous_assets)|set(cashflows)):
                pnl=assets.get(s,ZERO)-previous_assets.get(s,ZERO)+cashflows.get(s,ZERO)
                if not(pnl or assets.get(s) or previous_assets.get(s) or buys[s] or sells[s]):continue
                assert active_context is not None
                ind=active_context['industry'].get(s)
                assert ind is not None,(s,day,'PIT industry unavailable')
                attribution.append({'day':day,'signal_day':active_context['day'],'regime':active_context['regime'],
                    'symbol':s,**ind,'net_pnl_cny':pnl,'trading_cost_cny':expenses[s],
                    'buy_notional_cny':buys[s],'sell_notional_cny':sells[s],
                    'stock_value_cny':account.holdings().get(s,ZERO)*account.last.get(s,ZERO),
                    'held_before':previous_holdings.get(s,ZERO),'held_after':account.holdings().get(s,ZERO)})
                pnl_sum+=pnl
            assert pnl_sum==account.daily[-1]['equity']-previous_nav,(day,pnl_sum,account.daily[-1]['equity']-previous_nav)
            previous_assets=dict(assets)
            previous_nav=account.daily[-1]['equity']
        if active_context is not None:
            byind=defaultdict(lambda:ZERO);count=Counter()
            for s,q in account.holdings().items():
                code=active_context['industry'][s]['industry_code']
                byind[code]+=q*account.last[s];count[code]+=1
            industry_exposure.append({'day':day,'signal_day':active_context['day'],
                'maximum_industry_name_count':max(count.values(),default=0),
                'maximum_industry_nav_weight':max(byind.values(),default=ZERO)/account.daily[-1]['equity']})
        targets=None
        if day in frozen:
            active_context=context[day]
            ranking=frozen[day]
            selected=capped_targets(account.holdings(),ranking[:10],ranking[:20],active_context['industry'],variant['industry_cap'])
            decisions.append({'day':day,'research_top10':ranking[:10],'retention_top20':ranking[:20],
                              'held_before_review':list(account.holdings()),'next_open_targets':selected})
            targets=account.review(day,selected)
            if variant['weight_rule']=='HALF' or (variant['weight_rule']=='RISK_OFF_HALF' and active_context['regime']=='RISK_OFF'):
                weights,reasons=targets;targets=({s:D('.05') for s in weights},reasons)
    marked=deepcopy(account.daily[-1]);liquidation_day=calendar[end+1]
    liquidation=copy(account)
    for field in ('lots','distributions','orders','daily','action_audit','last','position_basis','promoted','pending','pending_reductions'):
        setattr(liquidation,field,deepcopy(getattr(account,field)))
    liquidation.pending=dict.fromkeys(liquidation.holdings(),'FINAL_LIQUIDATION')
    liquidation.opening(liquidation_day,None);liquidation.closing(liquidation_day)
    result=P.plain({'schema':'BerkshireTenSessionAccount.v1','arm':arm,'status':'COMPLETE_HISTORICAL_SIMULATION',
        'slippage_bps':account.fees['slippage_bps'],'first_signal':days[0],'last_signal':days[-1],
        'last_mark':marked,'daily':account.daily,'orders':account.orders,'actions':account.action_audit,
        'review_decisions':decisions,'final_liquidation':{'day':liquidation_day,'nav':liquidation.daily[-1],
            'remaining_positions':liquidation.holdings(),'orders':liquidation.orders[len(account.orders):],
            'fully_executable':not liquidation.holdings()},
        'formal_purchase_enabled':False,'actual_brokerage_returns':False,'outcome_informed_development':True})
    return result,P.plain(attribution),P.plain(industry_exposure)


def run():
    registration=read_json(WORK/'registration.json')
    assert registration['program_sha256']==hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    assert registration['base_engine_sha256']==hashlib.sha256((FORK/'tools/a_share_ten_session_portfolio.py').read_bytes()).hexdigest()
    policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json')
    assert digest(policy)==registration['base_policy_sha256']
    candidates=read_gzip_json(BASE/'frozen-candidates.json.gz');data=read_gzip_json(BASE/'raw-outcomes.json.gz')
    assert candidates['content_sha256']==registration['frozen_candidates_sha256']
    assert data['payload_sha256']==registration['raw_data_sha256']==digest({k:v for k,v in data.items() if k!='payload_sha256'})
    sidecar=read_gzip_json(WORK/'context.json.gz')
    assert sidecar['content_sha256']==registration['context_sha256']==digest({k:v for k,v in sidecar.items() if k!='content_sha256'})
    context={p['day']:p for p in sidecar['periods']}
    frozen={p['date']:next(a['audit_symbols'] for a in p['ablation']['arms'] if a['arm_id']=='B_K1_TOP10') for p in candidates['periods']}
    evidence=sorted([e for sec in data['securities'].values() for e in sec.get('corporate_action_evidence',[])],key=lambda e:(e['ts_code'],e['ex_date'],e['raw_row_sha256']))
    protocol=P.protocol(policy);protocol['approved_corporate_action_evidence_sha256']=digest(evidence)
    protocol['cash_precision_policy']=read_json(FORK/'config/a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json')['cash_precision_policy']
    facts,audit=E._approved_action_facts(data,protocol,set(data['securities']))
    signals={s:P.causal_signals(rows) for s,rows in data['technical_daily'].items()}
    benchmark={r['trade_date']:r for r in data['benchmark_daily']}
    assert not (WORK/'results').exists()
    (WORK/'results').mkdir(parents=True)
    checks=[];summaries=[]
    for slip in registration['slippage_bps']:
        for variant in registration['variants']:
            arm=variant['id'];path=WORK/'results'/f'{slip}bps';path.mkdir(exist_ok=True)
            result,attrib,exposure=simulate(policy,variant,data,signals,frozen,facts,slip,context,attribute=(slip=='5' and arm==BASE_ARM['id']))
            if arm==BASE_ARM['id']:
                saved=read_gzip_json(BASE/'results'/f'retention-{slip}bps-v1'/f'{arm}.json.gz')
                assert result==saved,('base replay differs',slip)
            stats=statistics_for(result,sorted(frozen),benchmark)
            checks.append({'arm_id':arm,'slippage_bps':slip,**reconcile(result,data,policy)})
            stats['maximum_industry_name_count']=max(x['maximum_industry_name_count'] for x in exposure)
            stats['maximum_industry_nav_weight']=max(float(x['maximum_industry_nav_weight']) for x in exposure)
            stats['sessions_over_two_names_in_one_industry']=sum(x['maximum_industry_name_count']>2 for x in exposure)
            stats['mean_maximum_industry_nav_weight']=statistics.mean(float(x['maximum_industry_nav_weight']) for x in exposure)
            stats['slippage_bps']=slip;summaries.append(stats)
            write_gzip_json(path/f'{arm}.json.gz',result)
            atomic_write_json(path/f'{arm}-statistics.json',stats)
            for suffix,rows in [('daily-nav',result['daily']),('orders',result['orders']),('ten-session-returns',stats['ten_session_returns']),('industry-exposure',exposure),('review-decisions',result['review_decisions'])]:
                write_csv(REPORT/f'{slip}bps'/f'{arm}-{suffix}.csv',rows)
            if attrib:
                write_gzip_json(WORK/'base-attribution.json.gz',{'rows':attrib})
                write_csv(REPORT/'base-stock-daily-attribution.csv',attrib)
            print(slip,arm,{k:round(stats[k],6) for k in ('net_total_return','annualized_return','maximum_drawdown','average_exposure')},flush=True)
    comparison={'status':'COMPLETE','summaries':summaries,'verification':checks,
                'base_replay_exact_at_both_costs':True,'attribution_reconciled_daily_nav_deltas':1351,
                'registration_sha256':digest(registration),'outcome_informed_development':True,'formal_purchase_enabled':False}
    atomic_write_json(WORK/'comparison.json',comparison);atomic_write_json(REPORT/'comparison.json',comparison)
    write_csv(REPORT/'comparison.csv',[{k:v for k,v in s.items() if k not in ('calendar_year_returns','ten_session_returns')} for s in summaries])
    print('COMPLETE: ten accounts, exact base replay, daily accounting reconciliation.',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('stage',choices=['prepare','register','run'])
    args=parser.parse_args();globals()[args.stage]()
