"""Register and execute fixed cost/delay stresses; preserve failed paths separately."""
import argparse
from datetime import datetime,timezone
import time

import a_share_ten_session_portfolio as P
import a_share_candidate_event_study as E
from a_share_fusion_prepare import FORK,WORK,REPORT,CONFIG,sha
from a_share_fusion_analysis import load_accounts
from a_share_fusion_run import stats,frozen_signal_views
from a_share_fusion_account import simulate
from a_share_fusion_stress import simulate as delayed,simulate_legacy
from a_share_portfolio_parameter_search import load_inputs,simulate as original
from a_share_portfolio_io import read_json,read_gzip_json,write_gzip_json,atomic_write_json,digest

SETTINGS={'C0':{'review_sessions':10,'retain_rank':20,'industry_cap':None,'rebalance':'TARGET'},
          'C1':{'review_sessions':20,'retain_rank':20,'industry_cap':2,'rebalance':'KEEP_SHARES'}}


def register(version,arms,source_version=None):
    accounts,summaries,_=load_accounts();registrations={}
    for p in WORK.glob('account-registration-*.json'):registrations[digest(read_json(p))]=p
    inputs=[]
    for arm in arms:
        result=accounts[(arm,10)];st=summaries[(arm,10)]
        reg=registrations[result['registration_sha256']] if arm not in SETTINGS else None
        original_reg=reg
        if source_version:
            candidate=WORK/f'account-registration-{source_version}.json'
            if arm in read_json(candidate)['arms']:reg=candidate
        inputs.append({'arm':arm,'reference_path':st['result_path'],'reference_sha256':st['result_file_sha256'],
            'registration_path':str(reg.relative_to(FORK)) if reg else None,
            'registration_sha256':sha(reg) if reg else None,
            'original_main_registration':str(original_reg.relative_to(FORK)) if original_reg else None,
            'source_override_requires_complete_zero_delay_parity':reg!=original_reg})
    bindings={str(p.relative_to(FORK)):sha(p) for p in [FORK/'tools/a_share_fusion_stress.py',FORK/'tools/a_share_fusion_stress_run.py',FORK/'tests/test_a_share_fusion_stress.py']}
    value={'schema':'BerkshireFusionStressRegistration.v1','created_at':datetime.now(timezone.utc).isoformat(),
        'inputs':inputs,'code_bindings':bindings,'config_sha256':sha(CONFIG),
        'cases':[{'bps':20,'extra_sessions':0},{'bps':10,'extra_sessions':1},{'bps':10,'extra_sessions':2}],
        'C0_cost_only':True,'zero_delay_exact_account_parity_required':True,
        'delay_definition':'Signals remain causal/frozen. Delay new entries and first exit attempts by one/two additional trading sessions. Failed exits retry daily thereafter; failed new entries expire. Queued entries never top up now-held positions or override pending exits. Cash/capacity and all settlement rules remain enforced. Queues stop at fixed mark date; final next-open liquidation is a separate common comparison, not delayed strategy trading.',
        'scope':'Every completed arm receives identical fixed stress cases; no stress-driven parameter selection.',
        'formal_purchase_enabled':False,'outcome_informed_development':True}
    p=WORK/f'stress-registration-{version}.json';assert not p.exists();atomic_write_json(p,value)
    print('STRESS REGISTERED',version,len(arms),flush=True)


def run(version):
    reg=read_json(WORK/f'stress-registration-{version}.json');cfg=read_json(CONFIG)
    assert reg['config_sha256']==sha(CONFIG)
    for p,h in reg['code_bindings'].items():assert sha(FORK/p)==h,p
    outcomes=[]
    for item in reg['inputs']:
        arm=item['arm'];rp=FORK/item['reference_path'];assert sha(rp)==item['reference_sha256']
        reference=read_gzip_json(rp)
        if arm in SETTINGS:
            x=load_inputs(FORK/'config/a_share_portfolio_parameter_search_20260906_v7.json')
            data,policy,days=x['data'],x['policy'],sorted(x['frozen'])
            execute=lambda bps,delay: original(x,SETTINGS[arm],bps) if delay==0 else simulate_legacy(x,SETTINGS[arm],bps,extra_sessions=delay)
            parity=original(x,SETTINGS[arm],10) if arm=='C0' else simulate_legacy(x,SETTINGS[arm],10,extra_sessions=0)
        else:
            source_reg=FORK/item['registration_path'];assert sha(source_reg)==item['registration_sha256']
            source=read_json(source_reg)
            for p,h in source['code_bindings'].items():assert sha(FORK/p)==h,p
            assert sha(FORK/source['data_path'])==source['data_file_sha256']
            data=read_gzip_json(FORK/source['data_path'])
            assert digest({k:v for k,v in data.items() if k!='payload_sha256'})==data['payload_sha256']==source['raw_payload_sha256']
            fp=FORK/source['signal_path'];assert sha(fp)==source['signal_file_sha256'];frozen=read_gzip_json(fp)
            policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json')
            evidence=sorted([e for s in data['securities'].values() for e in s.get('corporate_action_evidence',[])],key=lambda e:(e['ts_code'],e['ex_date'],e['raw_row_sha256']))
            protocol=P.protocol(policy);protocol['approved_corporate_action_evidence_sha256']=digest(evidence)
            protocol['cash_precision_policy']=read_json(FORK/'config/a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json')['cash_precision_policy']
            facts,_=E._approved_action_facts(data,protocol,set(data['securities']))
            signals=frozen_signal_views(data['securities'],source['feature_file_sha256'])
            days=[p['day'] for p in frozen['periods'] if 'Q1' in p['entries']]
            def execute(bps,delay):
                args=(arm,policy,data,signals,facts,frozen['periods'],bps,cfg['start'],cfg['end'],cfg['liquidation_day'])
                return simulate(*args) if delay==0 else delayed(*args,extra_sessions=delay)
            parity=delayed(arm,policy,data,signals,facts,frozen['periods'],10,cfg['start'],cfg['end'],cfg['liquidation_day'],extra_sessions=0)
        for key in ('daily','orders','actions','last_mark','final_liquidation','attributions','review_decisions'):
            assert parity.get(key)==reference.get(key),(arm,key,'ZERO_DELAY_PARITY_FAILED')
        for case in reg['cases']:
            if arm=='C0' and case['extra_sessions']:continue
            bps,delay=case['bps'],case['extra_sessions'];caseid=f'{arm}-{bps}bps-delay{delay}'
            output=WORK/'stress-results'/version/f'{caseid}.json.gz';st=output.with_name(f'{caseid}-statistics.json')
            if output.exists() and st.exists():outcomes.append(read_json(st));continue
            assert not output.exists() and not st.exists()
            try:
                result=execute(bps,delay);summary=stats(result,data,days,policy)
                result.update(stress_registration_sha256=digest(reg),extra_execution_sessions=delay)
                write_gzip_json(output,result)
                summary.update(arm_id=arm,slippage_bps=bps,extra_execution_sessions=delay,zero_delay_exact_parity=True,
                    result_path=str(output.relative_to(FORK)),result_file_sha256=sha(output))
                atomic_write_json(st,summary);outcomes.append(summary)
                print('STRESS COMPLETE',caseid,summary['net_total_return'],flush=True)
            except Exception as exc:
                failure={'arm_id':arm,**case,'status':'BLOCKED','reason':str(exc),'at':datetime.now(timezone.utc).isoformat(),'stress_registration_sha256':digest(reg)}
                p=WORK/'stress-failures'/version/f'{caseid}-{time.time_ns()}.json';atomic_write_json(p,failure)
                if hasattr(exc,'partial_account'):write_gzip_json(p.with_suffix('.partial.json.gz'),exc.partial_account)
                outcomes.append(failure);print('STRESS BLOCKED',caseid,str(exc),flush=True)
        atomic_write_json(REPORT/f'stress-{version}.json',{'registration_sha256':digest(reg),'outcomes':outcomes,'formal_purchase_enabled':False})


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['register','run']);p.add_argument('--version',required=True);p.add_argument('--arms')
    p.add_argument('--source-version')
    a=p.parse_args();register(a.version,a.arms.split(','),a.source_version) if a.stage=='register' else run(a.version)
