"""Registered finite parameter search on the unchanged Berkshire account engine.

All failures and completed accounts are retained. No outcome changes a frozen
candidate. The separate analysis program owns chronological model selection.
"""
from __future__ import annotations
import argparse
from collections import Counter
from copy import copy, deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
from itertools import product
from pathlib import Path
import re
import time

import a_share_candidate_event_study as E
import a_share_ten_session_portfolio as P
from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json, write_gzip_json
from a_share_portfolio_run import FORK, ROOT, WORK as BASE, statistics_for, write_csv
from a_share_portfolio_verify import reconcile
from a_share_portfolio_finalize import reprice_positions

CONFIG=FORK/'config/a_share_portfolio_parameter_search_20260906.json'
CONTEXT=FORK/'local/portfolio-industry-diagnostic-20260906/context.json.gz'
D=Decimal
BASE_PARAMETERS={'review_sessions':10,'retain_rank':20,'industry_cap':None,'rebalance':'TARGET'}
ARM={'id':'PARAMETER_SEARCH','selector':'K1','entry_filter':False,'trend_exit':False,'sizing':'FULL','reduce':False}


def raw_input(config):
    binding=config.get('raw_data_binding')
    if binding is None:
        return BASE/'raw-outcomes.json.gz','99a0ce1f53869e7c173790ceb6c32b3f0c418622616e2aa28113c0030ed776c2'
    path=(FORK/binding['path']).resolve()
    assert path.is_relative_to((FORK/'local').resolve())
    assert hashlib.sha256(path.read_bytes()).hexdigest()==binding['file_sha256']
    receipt=(FORK/binding['receipt_path']).resolve()
    assert receipt.is_relative_to((FORK/'local').resolve())
    assert hashlib.sha256(receipt.read_bytes()).hexdigest()==binding['receipt_file_sha256']
    for source in read_json(receipt)['source_files']:
        source_path=(FORK/source['path']).resolve()
        assert source_path.is_relative_to(FORK.resolve())
        assert hashlib.sha256(source_path.read_bytes()).hexdigest()==source['sha256']
    return path,binding['payload_sha256']


def paths(config):
    for key in ('experiment_id','report_directory'):
        assert re.fullmatch(r'[a-z0-9][a-z0-9_-]{1,100}',config[key])
    return FORK/'local'/config['experiment_id'],ROOT/'docs/evaluation'/config['report_directory']


def parameter_id(p):
    return f"D{p['review_sessions']:02}_R{p['retain_rank']:02}_C{p['industry_cap'] or 0}_{p['rebalance']}"


def grid(config):
    g=config['grid'];keys=['review_sessions','retain_rank','industry_cap','rebalance']
    result=[dict(zip(keys,values)) for values in product(*(g[k] for k in keys))]
    assert all(p['review_sessions'] in (10,20,30) and p['retain_rank'] in (10,15,20,30,40)
        and p['industry_cap'] in (None,2) and p['rebalance'] in ('TARGET','BAND_2PP','KEEP_SHARES','NO_LOSS_TOPUP') for p in result)
    assert len({parameter_id(p) for p in result})==len(result)
    return result


def select_targets(holdings,ranking,retain_rank,industry,cap):
    assert 10<=retain_rank<=40 and len(ranking)>=retain_rank and len(set(ranking))==len(ranking)
    priority=[s for s in ranking[:retain_rank] if s in holdings]
    priority += [s for s in ranking[:10] if s not in priority]
    selected=[];counts=Counter()
    for s in priority:
        code=industry[s]['industry_code']
        assert code and code!='UNKNOWN'
        if len(selected)<10 and (cap is None or counts[code]<cap):
            selected.append(s);counts[code]+=1
    return selected


class SearchAccount(P.Account):
    def review_parameters(self,day,selected,parameters):
        weights,reasons=super().review(day,selected)
        mode=parameters['rebalance'];held=self.holdings()
        for s in list(weights):
            if s not in held:continue
            keep=(mode=='KEEP_SHARES')
            if mode=='BAND_2PP':
                actual_weight=held[s]*self.last[s]/self.daily[-1]['equity']
                keep=abs(actual_weight-D('.10'))<=D('.02')
            if keep:
                weights.pop(s);reasons.pop(s)
            elif mode=='NO_LOSS_TOPUP' and D(str(self.signals[s][day]['close']))<=self.position_basis[s]:
                reasons[s]='NO_AVERAGE_DOWN'
        return weights,reasons


def register(config_path=CONFIG):
    config=read_json(config_path);work,report=paths(config)
    _,raw_sha256=raw_input(config)
    assert not (work/'registration.json').exists()
    candidates=read_gzip_json(BASE/'frozen-candidates.json.gz');ctx=read_gzip_json(CONTEXT)
    assert candidates['content_sha256']==digest({k:v for k,v in candidates.items() if k!='content_sha256'})
    assert ctx['source_candidate_sha256']==candidates['content_sha256']
    policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json')
    sources=[Path(__file__),FORK/'tools/a_share_ten_session_portfolio.py',FORK/'tools/a_share_candidate_event_study.py',
             FORK/'tools/a_share_portfolio_run.py',FORK/'tools/a_share_portfolio_verify.py',FORK/'tools/a_share_portfolio_finalize.py',
             FORK/'tools/a_share_portfolio_parameter_analysis.py']
    reg={'schema':'BerkshireParameterSearchRegistration.v1','created_at':datetime.now(timezone.utc).isoformat(),
        'config':config,'config_sha256':digest(config),'parameters':grid(config),
        'identity':policy['identity'],'base_policy_sha256':digest(policy),
        'frozen_candidates_sha256':candidates['content_sha256'],'raw_data_sha256':raw_sha256,
        'source_context_sha256':ctx['content_sha256'],
        'code_bindings':{str(p.relative_to(FORK)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
        'implementation_plan_sha256':hashlib.sha256((report/'IMPLEMENTATION_PLAN.md').read_bytes()).hexdigest(),
        'outcome_informed_development':True,'model_calls':0,'formal_purchase_enabled':False}
    atomic_write_json(work/'registration.json',reg);atomic_write_json(report/'registration.json',reg)
    print('REGISTERED',len(reg['parameters']),'settings',digest(reg),flush=True)


def load_inputs(config_path=CONFIG):
    config=read_json(config_path);work,report=paths(config);reg=read_json(work/'registration.json')
    assert digest(config)==reg['config_sha256']
    for path,sha in reg['code_bindings'].items():assert hashlib.sha256((FORK/path).read_bytes()).hexdigest()==sha,path
    policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json');assert digest(policy)==reg['base_policy_sha256']
    raw_path,raw_sha256=raw_input(config)
    candidates=read_gzip_json(BASE/'frozen-candidates.json.gz');data=read_gzip_json(raw_path);ctx=read_gzip_json(CONTEXT)
    assert candidates['content_sha256']==reg['frozen_candidates_sha256']
    assert data['payload_sha256']==raw_sha256==reg['raw_data_sha256']==digest({k:v for k,v in data.items() if k!='payload_sha256'})
    assert ctx['content_sha256']==reg['source_context_sha256']==digest({k:v for k,v in ctx.items() if k!='content_sha256'})
    evidence=sorted([e for sec in data['securities'].values() for e in sec.get('corporate_action_evidence',[])],key=lambda e:(e['ts_code'],e['ex_date'],e['raw_row_sha256']))
    protocol=P.protocol(policy);protocol['approved_corporate_action_evidence_sha256']=digest(evidence)
    protocol['cash_precision_policy']=read_json(FORK/'config/a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json')['cash_precision_policy']
    facts,_=E._approved_action_facts(data,protocol,set(data['securities']))
    signals={s:P.causal_signals(rows) for s,rows in data['technical_daily'].items()}
    frozen={p['date']:next(a['audit_symbols'] for a in p['ablation']['arms'] if a['arm_id']=='B_K1_TOP10') for p in candidates['periods']}
    context={p['day']:p for p in ctx['periods']}
    quotes={s:{r['trade_date']:D(r['close']) for r in sec['daily']} for s,sec in data['securities'].items()}
    return {'config':config,'work':work,'report':report,'registration':reg,'policy':policy,'data':data,'facts':facts,
            'signals':signals,'frozen':frozen,'context':context,'quotes':quotes,
            'benchmark':{r['trade_date']:r for r in data['benchmark_daily']}}


def simulate(inputs,parameters,slippage,phase=0,annual_choices=None):
    data=inputs['data'];frozen=inputs['frozen'];days=sorted(frozen);calendar=data['calendar_sessions']
    indexes=[calendar.index(d) for d in days];assert all(b-a==10 for a,b in zip(indexes,indexes[1:]))
    start,end=indexes[0],indexes[-1]+10;grid_index={d:i for i,d in enumerate(days)}
    account=SearchAccount(inputs['policy'],dict(ARM),data,inputs['signals'],inputs['facts'],str(slippage))
    targets=None;decisions=[];current=dict(parameters) if parameters else None;applied_year=None
    for day in calendar[start:end+1]:
        account.opening(day,targets);account.closing(day);targets=None
        if day not in frozen:continue
        if annual_choices is not None and day[:4]!=applied_year:
            year=day[:4];applied_year=year
            if year in annual_choices:current=annual_choices[year]
        if current is None:
            # No training-eligible policy: liquidate at the next open, retain
            # failed executions, and keep cash until a later annual choice.
            targets=account.review_parameters(day,[],BASE_PARAMETERS)
            continue
        stride=current['review_sessions']//10;i=grid_index[day]
        if i<phase or (i-phase)%stride:continue
        assert inputs['context'][day]['snapshot_available_from']<=day
        selected=select_targets(account.holdings(),frozen[day],current['retain_rank'],inputs['context'][day]['industry'],current['industry_cap'])
        decisions.append({'day':day,'parameters':dict(current),'research_top10':frozen[day][:10],
            'retention_ranking':frozen[day][:current['retain_rank']], 'held_before_review':list(account.holdings()),
            'next_open_targets':selected})
        targets=account.review_parameters(day,selected,current)
    marked=deepcopy(account.daily[-1]);liqday=calendar[end+1];liq=copy(account)
    for field in ('lots','distributions','orders','daily','action_audit','last','position_basis','promoted','pending','pending_reductions'):
        setattr(liq,field,deepcopy(getattr(account,field)))
    liq.pending=dict.fromkeys(liq.holdings(),'FINAL_LIQUIDATION');liq.opening(liqday,None);liq.closing(liqday)
    return P.plain({'schema':'BerkshireParameterSearchAccount.v1','arm':account.arm,'parameters':parameters,'phase_grid_offset':phase,
        'annual_choices':annual_choices,'status':'COMPLETE_HISTORICAL_SIMULATION','slippage_bps':account.fees['slippage_bps'],
        'first_signal':days[0],'last_signal':days[-1],'last_mark':marked,'daily':account.daily,'orders':account.orders,
        'actions':account.action_audit,'review_decisions':decisions,'final_liquidation':{'day':liqday,'nav':liq.daily[-1],
            'remaining_positions':liq.holdings(),'orders':liq.orders[len(account.orders):],'fully_executable':not liq.holdings()},
        'formal_purchase_enabled':False,'actual_brokerage_returns':False,'outcome_informed_development':True,
        'registration_sha256':digest(inputs['registration'])})


def store_run(inputs,parameters,slippage,phase=0,annual_choices=None,group='grid',run_id=None):
    ident=run_id or parameter_id(parameters)
    folder=inputs['work']/'results'/group/f'{slippage}bps'/f'phase{phase}'
    path=folder/f'{ident}.json.gz';stats_path=folder/f'{ident}-statistics.json'
    if path.exists() and stats_path.exists():
        stats=read_json(stats_path)
        assert stats['registration_sha256']==digest(inputs['registration'])
        assert stats['result_file_sha256']==hashlib.sha256(path.read_bytes()).hexdigest()
        return stats
    assert not path.exists() and not stats_path.exists(),'Partial successful output needs diagnosis, not overwrite'
    try:
        result=simulate(inputs,parameters,slippage,phase,annual_choices)
        checks=reconcile(result,inputs['data'],inputs['policy'])
        prices=reprice_positions(result,inputs['data'],inputs['quotes'])
        # Explicitly prove two unmodified policies against their sealed accounts.
        reference=None
        if group=='grid' and parameters==BASE_PARAMETERS:reference=BASE/'results'/f'retention-{slippage}bps-v1/I_K1_RETAIN20.json.gz'
        if group=='grid' and parameters=={**BASE_PARAMETERS,'industry_cap':2}:
            reference=FORK/'local/portfolio-industry-diagnostic-20260906/results'/f'{slippage}bps/K_INDUSTRY_CAP2.json.gz'
        if reference:
            old=read_gzip_json(reference)
            for key in ('daily','orders','actions','last_mark','final_liquidation'):assert result[key]==old[key],(ident,key)
        stats=statistics_for(result,sorted(inputs['frozen']),inputs['benchmark'])
        stats.update({'parameter_id':ident,'parameters':parameters,'phase_grid_offset':phase,'slippage_bps':slippage,
            'actual_review_count':len(result['review_decisions']),'registration_sha256':digest(inputs['registration']),
            'accounting_check':checks,'raw_price_check':prices,'sealed_reference_equal':str(reference) if reference else None})
        write_gzip_json(path,result)
        stats['result_file_sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
        stats['result_path']=str(path.relative_to(inputs['work']))
        atomic_write_json(stats_path,stats)
        return stats
    except (E.OutcomeBlocked,AssertionError,KeyError) as exc:
        failure={'status':'BLOCKED','parameters':parameters,'slippage_bps':slippage,'phase':phase,'type':type(exc).__name__,'reason':str(exc),
                 'created_at':datetime.now(timezone.utc).isoformat(),'registration_sha256':digest(inputs['registration'])}
        failure_path=inputs['work']/'failures'/f'{ident}-{slippage}bps-phase{phase}-{time.time_ns()}.json'
        atomic_write_json(failure_path,failure);print('BLOCKED',ident,slippage,str(exc),flush=True)
        return failure


def run(config_path=CONFIG):
    inputs=load_inputs(config_path);summaries=[];failures=[];start=time.monotonic()
    for i,p in enumerate(inputs['registration']['parameters'],1):
        for slip in inputs['config']['primary_slippage_bps']:
            result=store_run(inputs,p,slip)
            (failures if result['status']=='BLOCKED' else summaries).append(result)
        print('Progress',i,'/',len(inputs['registration']['parameters']),parameter_id(p),'elapsed_s',round(time.monotonic()-start),flush=True)
    output={'status':'COMPLETE' if not failures else 'BLOCKED_INCOMPLETE_GRID','summaries':summaries,'failures':failures,
            'registration_sha256':digest(inputs['registration']),'outcome_informed_development':True,'formal_purchase_enabled':False}
    atomic_write_json(inputs['work']/'grid-comparison.json',output);atomic_write_json(inputs['report']/'grid-comparison.json',output)
    write_csv(inputs['report']/'all-parameters.csv',[{k:v for k,v in s.items() if k not in ('calendar_year_returns','ten_session_returns','accounting_check','raw_price_check')} for s in summaries])
    print(output['status'],len(summaries),'accounts',len(failures),'failures',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('stage',choices=['register','run']);parser.add_argument('--config',type=Path,default=CONFIG)
    args=parser.parse_args();globals()[args.stage](args.config)
