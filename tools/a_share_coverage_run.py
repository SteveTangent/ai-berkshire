"""Parameterized coverage accounts with the frozen fork's settlement engine."""
from copy import copy, deepcopy
from datetime import datetime, timezone
import argparse
import time
import subprocess

import a_share_candidate_event_study as E
import a_share_ten_session_portfolio as P
from a_share_portfolio_parameter_search import SearchAccount
from a_share_fusion_account import ARM, asset_values, settlement_cashflows
from a_share_fusion_signals import buffered_targets
from a_share_fusion_run import stats, frozen_signal_views
from a_share_fusion_evidence import apply_supplements
from a_share_coverage_prepare import ROOT,FORK,OLD,WORK,REPORT,CONFIG,MAIN,sha
from a_share_portfolio_io import read_json,read_gzip_json,write_gzip_json,atomic_write_json,digest
from a_share_portfolio_run import write_csv


def simulate(spec, policy, data, signals, facts, periods, bps, cfg):
    params={k:spec[k] for k in ['review_sessions','retain_rank']}
    params.update(industry_cap=cfg['industry_cap'],rebalance=cfg['rebalance'])
    assert params['review_sessions'] in (10,20,30) and params['retain_rank'] in (15,20,30)
    account=SearchAccount(policy,{**ARM,'id':spec['id']},data,signals,facts,str(bps))
    reviews={p['day']:p for p in periods[::params['review_sessions']//10]}
    previous_assets={};previous_equity=P.D(policy['capital']['initial_cny'])
    targets=None;decisions=[];attributions=[]
    for day in data['calendar_sessions']:
        if day<cfg['start']:continue
        if day>cfg['end']:break
        cashflows=settlement_cashflows(account,day);order_start=len(account.orders)
        try:
            account.opening(day,targets);account.closing(day)
        except Exception as exc:
            exc.partial_account=P.plain(dict(day=day,daily=account.daily,orders=account.orders,
                actions=account.action_audit,status='INCOMPLETE_NOT_A_COMPARABLE_RETURN'))
            raise
        for o in account.orders[order_start:]:
            if o['filled_qty']:
                cashflows[o['symbol']]+=(o['notional'] if o['side']=='SELL' else -o['notional'])-o['fees']['total']-o['dividend_tax']
        assets=asset_values(account,day)
        pnl={s:assets.get(s,P.D(0))-previous_assets.get(s,P.D(0))+cashflows.get(s,P.D(0))
             for s in assets.keys()|previous_assets.keys()|cashflows.keys()}
        assert sum(pnl.values(),P.D(0))==account.daily[-1]['equity']-previous_equity,(day,'ATTRIBUTION_RECONCILIATION')
        attributions.extend(dict(day=day,symbol=s,pnl_cny=v,asset_end_cny=assets.get(s,P.D(0)),cashflow_cny=cashflows.get(s,P.D(0))) for s,v in sorted(pnl.items()))
        previous_assets=dict(assets);previous_equity=account.daily[-1]['equity'];targets=None
        if day==cfg['end'] or day not in reviews:continue
        period=reviews[day];ranking=period['entries'][spec['selection']]
        selected=buffered_targets(account.holdings(),ranking,period['industry'],retain=params['retain_rank'],cap=params['industry_cap'])
        targets=account.review_parameters(day,selected,params)
        decisions.append(dict(day=day,opportunities=ranking,held_before_review=list(account.holdings()),next_open_targets=selected,pending_exits=dict(account.pending)))
    marked=deepcopy(account.daily[-1]);liq=copy(account)
    for field in ('lots','distributions','orders','daily','action_audit','last','position_basis','promoted','pending','pending_reductions','_seen_record_actions'):
        setattr(liq,field,deepcopy(getattr(account,field)))
    liq.pending=dict.fromkeys(liq.holdings(),'FINAL_LIQUIDATION')
    liq.opening(cfg['liquidation_day'],None);liq.closing(cfg['liquidation_day'])
    return P.plain(dict(schema='BerkshireCoverageAccount.v1',arm=account.arm,parameters=params,
        status='COMPLETE_HISTORICAL_SIMULATION',slippage_bps=account.fees['slippage_bps'],
        first_signal=cfg['start'],last_signal=decisions[-1]['day'] if decisions else None,last_mark=marked,
        daily=account.daily,orders=account.orders,actions=account.action_audit,attributions=attributions,review_decisions=decisions,
        final_liquidation=dict(day=cfg['liquidation_day'],nav=liq.daily[-1],remaining_positions=liq.holdings(),
            orders=liq.orders[len(account.orders):],fully_executable=not liq.holdings()),
        formal_purchase_enabled=False,actual_brokerage_returns=False,outcome_informed_development=True))


def register():
    cfg=read_json(CONFIG);frozen=read_gzip_json(WORK/'signals.json.gz')
    assert frozen['config_sha256']==sha(CONFIG)
    out=WORK/'account-registration.json';assert not out.exists()
    needed=set()
    for spec in cfg['arms']:
        for p in frozen['periods'][::spec['review_sessions']//10]:needed.update(p['entries'][spec['selection']][:spec['retain_rank']])
    parent_path=OLD/'account-registration-av-reference-v4.json';parent=read_json(parent_path)
    rawpath=FORK/parent['data_path'];assert sha(rawpath)==parent['data_file_sha256']
    data=read_gzip_json(rawpath)
    assert data['payload_sha256']==parent['raw_payload_sha256']==digest({k:v for k,v in data.items() if k!='payload_sha256'})
    data.pop('payload_sha256');data['securities']={s:v for s,v in data['securities'].items() if s in needed}
    missing=needed-data['securities'].keys()
    assembly=read_json(OLD/'security-assembly-latest.json');bindings={r['symbol']:r for r in assembly['ready']}
    extra=dict(securities={},source_lineage={})
    for s in sorted(missing):
        binding=bindings[s];path=FORK/binding['path'];assert sha(path)==binding['sha256']
        extra['securities'][s]=read_gzip_json(path)
    apply_supplements(extra)
    # The three adjudicated duplicate rows are present in the parent already;
    # require any newly needed security not to introduce such a duplicate.
    for s,v in extra['securities'].items():
        days=[r['ex_date'] for r in v['dividend']]
        assert len(days)==len(set(days)),(s,'NEW_DUPLICATE_ACTION_REQUIRES_SOURCE_ADJUDICATION')
    data['securities'].update(extra['securities']);assert set(data['securities'])==needed
    data['source_lineage']=dict(parent_registration_path=str(parent_path.relative_to(FORK)),parent_registration_sha256=sha(parent_path),
        parent_raw_file_sha256=sha(rawpath),parent_raw_payload_sha256=parent['raw_payload_sha256'],
        transformation='Subset only; all bound values and adjudicated actions retained unchanged.',
        added_security_bindings=[bindings[s] for s in sorted(missing)],added_supplements=extra['source_lineage'])
    data['payload_sha256']=digest(data);path=WORK/'raw-inputs.json.gz';assert not path.exists();write_gzip_json(path,data)
    files=['a_share_coverage_prepare.py','a_share_coverage_run.py','a_share_fusion_account.py','a_share_fusion_signals.py',
           'a_share_fusion_run.py','a_share_portfolio_parameter_search.py','a_share_ten_session_portfolio.py',
           'a_share_candidate_event_study.py','a_share_portfolio_verify.py','a_share_portfolio_finalize.py',
           'a_share_portfolio_run.py','a_share_portfolio_validation_diagnostics.py']
    test=subprocess.run([str(ROOT/'.venv/bin/python'),'-m','unittest','discover','-s',str(FORK/'tests'),'-p','test_a_share_fusion.py','-q'],capture_output=True,text=True)
    assert test.returncode==0,test.stderr
    body=dict(registered_at=datetime.now(timezone.utc).isoformat(),config_sha256=sha(CONFIG),signal_sha256=sha(WORK/'signals.json.gz'),
        raw_file_sha256=sha(path),raw_payload_sha256=data['payload_sha256'],feature_file_sha256=frozen['feature_file_sha256'],
        securities=len(needed),extra_securities=sorted(missing),code_bindings={str((FORK/'tools'/f).relative_to(FORK)):sha(FORK/'tools'/f) for f in files},
        policy_bindings={f'config/{p}':sha(FORK/'config'/p) for p in ['a_share_ten_session_portfolio_policy.json',
            'a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json','a_share_post_screen_selector_ablation_policy.json']},
        engineering_tests=test.stderr,test_sha256=sha(FORK/'tests/test_a_share_fusion.py'),new_round_outcomes_observed=False)
    atomic_write_json(out,body);atomic_write_json(REPORT/'account-registration.json',body)
    print('ACCOUNT INPUTS REGISTERED',len(needed),'extra',len(missing),sha(out),flush=True)


def run(only=None):
    cfg=read_json(CONFIG);reg=read_json(WORK/'account-registration.json')
    assert sha(CONFIG)==reg['config_sha256'] and sha(WORK/'signals.json.gz')==reg['signal_sha256']
    for p,h in reg['code_bindings'].items():assert sha(FORK/p)==h,p
    for p,h in reg['policy_bindings'].items():assert sha(FORK/p)==h,p
    assert sha(WORK/'raw-inputs.json.gz')==reg['raw_file_sha256']
    data=read_gzip_json(WORK/'raw-inputs.json.gz');assert data['payload_sha256']==reg['raw_payload_sha256']==digest({k:v for k,v in data.items() if k!='payload_sha256'})
    frozen=read_gzip_json(WORK/'signals.json.gz');policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json')
    evidence=sorted([e for sec in data['securities'].values() for e in sec.get('corporate_action_evidence',[])],key=lambda e:(e['ts_code'],e['ex_date'],e['raw_row_sha256']))
    protocol=P.protocol(policy);protocol['approved_corporate_action_evidence_sha256']=digest(evidence)
    protocol['cash_precision_policy']=read_json(FORK/'config/a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json')['cash_precision_policy']
    facts,audit=E._approved_action_facts(data,protocol,set(data['securities']))
    signals=frozen_signal_views(data['securities'],reg['feature_file_sha256']);report_days=[p['day'] for p in frozen['periods']]
    specs=sorted(cfg['arms'],key=lambda s:(s['id']!=MAIN,s['id']!='FULL_K1',s['id']))
    for spec in specs:
        arm=spec['id']
        if only and arm not in only:continue
        costs=[10]+cfg['extra_costs_for_main_and_full'] if arm in (MAIN,'FULL_K1') else [10]
        for bps in costs:
            path=WORK/'results'/f'{arm}-{bps}bps.json.gz';stpath=path.with_name(f'{arm}-{bps}bps-statistics.json')
            if path.exists() and stpath.exists():assert sha(path)==read_json(stpath)['result_file_sha256'];continue
            assert not path.exists() and not stpath.exists()
            try:
                result=simulate(spec,policy,data,signals,facts,frozen['periods'],bps,cfg)
                parity=None
                if arm==MAIN and bps in (5,10):
                    original=read_gzip_json(OLD/f'results/q-v2/C1_Q_MATCH-{bps}bps.json.gz')
                    parity={k:result[k]==original[k] for k in ('daily','orders','actions','attributions','review_decisions','last_mark','final_liquidation')}
                    assert all(parity.values()),('MAIN_EXACT_REPLAY_FAILED',parity)
                summary=stats(result,data,report_days,policy)
                result['registration_sha256']=sha(WORK/'account-registration.json');write_gzip_json(path,result)
                summary.update(arm_id=arm,family=spec['family'],parameters={k:spec[k] for k in ['review_sessions','retain_rank']},
                    slippage_bps=bps,result_path=str(path.relative_to(FORK)),result_file_sha256=sha(path),exact_original_parity=parity,
                    registration_sha256=sha(WORK/'account-registration.json'))
                atomic_write_json(stpath,summary)
                write_csv(REPORT/'tables'/f'{arm}-{bps}bps-ten-session.csv',summary['ten_session_returns'])
                print('COMPLETE',arm,bps,round(summary['net_total_return']*100,5),round(summary['sharpe_rf0'],5),flush=True)
            except Exception as exc:
                failure=dict(arm_id=arm,bps=bps,error=type(exc).__name__,reason=str(exc),at=datetime.now(timezone.utc).isoformat(),
                    registration_sha256=sha(WORK/'account-registration.json'),status='BLOCKED_NO_COMPARABLE_RETURN')
                dest=WORK/'failures'/f'{arm}-{bps}bps-{time.time_ns()}.json';atomic_write_json(dest,failure)
                if hasattr(exc,'partial_account'):write_gzip_json(dest.with_suffix('.json.gz'),exc.partial_account)
                print('BLOCKED',arm,bps,str(exc),flush=True)
    atomic_write_json(REPORT/'run-evidence.json',dict(registration_sha256=sha(WORK/'account-registration.json'),action_evidence_audit=audit,
        complete=[dict(path=str(p.relative_to(FORK)),sha256=sha(p)) for p in sorted((WORK/'results').glob('*statistics.json'))],
        failures=[dict(path=str(p.relative_to(FORK)),**read_json(p)) for p in sorted((WORK/'failures').glob('*.json'))],model_calls=0,real_orders=0))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['register','run']);p.add_argument('--only');a=p.parse_args()
    register() if a.stage=='register' else run(a.only.split(',') if a.only else None)
