"""One registered, outcome-informed turnover-buffer diagnostic.

Original eight arms and their executable files remain unchanged. The same
account engine is used; only selection-to-holding transition changes.
"""
from copy import copy, deepcopy
from datetime import datetime, timezone
import hashlib
from pathlib import Path

import a_share_candidate_event_study as E
import a_share_ten_session_portfolio as P
from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json, write_gzip_json
from a_share_portfolio_run import WORK, FORK, REPORT, statistics_for, write_csv


def targets_for(holdings, top10, top20):
    assert len(top10)<=10 and len(top20)<=20 and top10==top20[:len(top10)]
    kept=[s for s in top20 if s in holdings]
    assert len(kept)<=10
    admitted=[s for s in top10 if s not in kept][:10-len(kept)]
    return kept+admitted


def simulate(policy, arm, data, signals, frozen, facts, slippage):
    account=P.Account(policy,arm,data,signals,facts,slippage)
    calendar=data['calendar_sessions'];days=sorted(frozen)
    indexes=[calendar.index(day) for day in days]
    assert all(b-a==10 for a,b in zip(indexes,indexes[1:]))
    start,end=indexes[0],indexes[-1]+10
    targets=None;decisions=[]
    for day in calendar[start:end+1]:
        account.opening(day,targets);account.closing(day)
        targets=None
        if day in frozen:
            ranking=frozen[day][arm['selector']]
            selected=targets_for(account.holdings(),ranking[:10],ranking[:20])
            decisions.append({'day':day,'research_top10':ranking[:10],'retention_top20':ranking[:20],
                              'held_before_review':list(account.holdings()),'next_open_targets':selected})
            targets=account.review(day,selected)
    marked=deepcopy(account.daily[-1]);liquidation_day=calendar[end+1]
    liquidation=copy(account)
    for field in ('lots','distributions','orders','daily','action_audit','last','position_basis','promoted','pending','pending_reductions'):
        setattr(liquidation,field,deepcopy(getattr(account,field)))
    liquidation.pending=dict.fromkeys(liquidation.holdings(),'FINAL_LIQUIDATION')
    liquidation.opening(liquidation_day,None);liquidation.closing(liquidation_day)
    return P.plain({'schema':'BerkshireTenSessionAccount.v1','arm':arm,'status':'COMPLETE_HISTORICAL_SIMULATION',
        'slippage_bps':account.fees['slippage_bps'],'first_signal':days[0],'last_signal':days[-1],
        'last_mark':marked,'daily':account.daily,'orders':account.orders,'actions':account.action_audit,
        'review_decisions':decisions,'final_liquidation':{'day':liquidation_day,'nav':liquidation.daily[-1],
            'remaining_positions':liquidation.holdings(),'orders':liquidation.orders[len(account.orders):],
            'fully_executable':not liquidation.holdings()},
        'formal_purchase_enabled':False,'actual_brokerage_returns':False,'outcome_informed_development':True})


def run():
    registration=read_json(WORK/'retention-registration.json')
    assert hashlib.sha256(Path(__file__).read_bytes()).hexdigest()==registration['program_sha256']
    policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json')
    assert digest(policy)==registration['base_policy_sha256']
    candidates=read_gzip_json(WORK/'frozen-candidates.json.gz')
    assert candidates['content_sha256']==registration['frozen_candidates_sha256']
    data=read_gzip_json(WORK/'raw-outcomes.json.gz')
    assert data['payload_sha256']==registration['raw_data_sha256']
    frozen={p['date']:{'K3':next(a['audit_symbols'] for a in p['ablation']['arms'] if a['arm_id']=='B_K3_TOP10'),
                        'K1':next(a['audit_symbols'] for a in p['ablation']['arms'] if a['arm_id']=='B_K1_TOP10')} for p in candidates['periods']}
    evidence=sorted([e for sec in data['securities'].values() for e in sec.get('corporate_action_evidence',[])],key=lambda e:(e['ts_code'],e['ex_date'],e['raw_row_sha256']))
    protocol=P.protocol(policy)
    protocol['approved_corporate_action_evidence_sha256']=digest(evidence)
    protocol['cash_precision_policy']=read_json(FORK/'config/a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json')['cash_precision_policy']
    facts,audit=E._approved_action_facts(data,protocol,set(data['securities']))
    signals={s:P.causal_signals(rows) for s,rows in data['technical_daily'].items()}
    benchmark={r['trade_date']:r for r in data['benchmark_daily']}
    arms=[{'id':'I_K1_RETAIN20','selector':'K1','entry_filter':False,'trend_exit':False,'sizing':'FULL','reduce':False},
          {'id':'J_K3_RETAIN20','selector':'K3','entry_filter':False,'trend_exit':False,'sizing':'FULL','reduce':False}]
    for slippage in ('5','10'):
        version='retention-5bps-v1' if slippage=='5' else 'retention-10bps-v1'
        path=WORK/'results'/version;assert not path.exists();path.mkdir(parents=True)
        summaries=[];failures=[]
        for arm in arms:
            try:
                result=simulate(policy,arm,data,signals,frozen,facts,slippage)
                stats=statistics_for(result,sorted(frozen),benchmark)
                write_gzip_json(path/f"{arm['id']}.json.gz",result)
                atomic_write_json(path/f"{arm['id']}-statistics.json",stats)
                summaries.append(stats)
                for suffix,rows in [('daily-nav',result['daily']),('orders',result['orders']),('ten-session-returns',stats['ten_session_returns']),('review-decisions',result['review_decisions'])]:
                    write_csv(REPORT/version/f"{arm['id']}-{suffix}.csv",rows)
                print(version,arm['id'],{k:round(stats[k],6) for k in ('net_total_return','annualized_return','maximum_drawdown','average_exposure')},flush=True)
            except E.OutcomeBlocked as exc:
                failures.append({'arm_id':arm['id'],'status':'BLOCKED','reason':str(exc)});print(failures[-1],flush=True)
        report={'status':'COMPLETE' if not failures else 'BLOCKED_INCOMPLETE_COMPARISON',
                'version':version,'created_at':datetime.now(timezone.utc).isoformat(),'summaries':summaries,'failures':failures,
                'registration_sha256':digest(registration),'raw_data_sha256':data['payload_sha256'],
                'candidate_sha256':candidates['content_sha256'],'formal_purchase_enabled':False,
                'outcome_informed_development':True}
        atomic_write_json(path/'comparison.json',report);atomic_write_json(REPORT/version/'comparison.json',report)


if __name__=='__main__':run()
