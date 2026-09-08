"""Reuse only accounts provably untouched by a later settlement amendment.

Ranks, economic inputs and execution code must be unchanged. Any held exposure
to an amended record/ex-date is excluded from reuse and must be simulated again.
"""
import argparse
from copy import deepcopy
import hashlib
from pathlib import Path
from a_share_portfolio_io import *
from a_share_portfolio_parameter_search import load_inputs,paths,parameter_id,BASE_PARAMETERS,BASE,FORK
from a_share_portfolio_run import statistics_for
from a_share_portfolio_verify import reconcile
from a_share_portfolio_finalize import reprice_positions


def changed_actions(old,new):
    assert set(old)==set(new)
    for k in old:
        if k not in ('payload_sha256','source_lineage','securities'):assert old[k]==new[k],k
    assert set(old['securities'])==set(new['securities'])
    changes=[]
    for s,oldsec in old['securities'].items():
        newsec=new['securities'][s]
        assert {k:v for k,v in oldsec.items() if k not in ('dividend','corporate_action_evidence')}=={k:v for k,v in newsec.items() if k not in ('dividend','corporate_action_evidence')},s
        dates={r['ex_date'] for sec in (oldsec,newsec) for r in sec['dividend'] if r.get('ex_date')}
        for ex in dates:
            records=lambda sec:{k:[r for r in sec.get(k,[]) if r.get('ex_date')==ex] for k in ('dividend','corporate_action_evidence')}
            if records(oldsec)!=records(newsec):
                starts=[r['record_date'] for sec in (oldsec,newsec) for r in sec['dividend'] if r.get('ex_date')==ex]
                changes.append({'symbol':s,'record':min(starts),'ex':ex})
    return changes


def unaffected(result,changes):
    rows=result['daily']+[result['final_liquidation']['nav']]
    for c in changes:
        if any(a['symbol']==c['symbol'] and a['ex']==c['ex'] for a in result['actions']):return False
        if any(c['record']<=r['day']<=c['ex'] and c['symbol'] in r['positions'] for r in rows):return False
    return True


def reuse(old_config,new_config):
    old=load_inputs(old_config);new=load_inputs(new_config)
    for key in ('parameters','frozen_candidates_sha256','base_policy_sha256','source_context_sha256','code_bindings'):
        assert old['registration'][key]==new['registration'][key],key
    assert old['config']['selection']==new['config']['selection']
    changes=changed_actions(old['data'],new['data']);records=[]
    for old_stats in sorted((old['work']/'results/grid').glob('*bps/phase0/*-statistics.json')):
        s=read_json(old_stats);relative=Path(s['result_path']);target=new['work']/relative;stats_target=target.with_name(target.name[:-8]+'-statistics.json')
        if target.exists():continue
        source=old['work']/relative;assert hashlib.sha256(source.read_bytes()).hexdigest()==s['result_file_sha256']
        result=read_gzip_json(source)
        if not unaffected(result,changes):
            records.append({'parameter_id':s['parameter_id'],'slippage_bps':s['slippage_bps'],'status':'RERUN_REQUIRED'});continue
        r=deepcopy(result);r['registration_sha256']=digest(new['registration'])
        r['source_equivalent_reuse']={'original_result_path':str(source),'original_file_sha256':s['result_file_sha256'],
            'original_registration_sha256':digest(old['registration']),'new_registration_sha256':digest(new['registration']),
            'amended_actions':changes,'proof':'No holding during amended record-through-ex interval and no entitlement to amended action; all other economic inputs unchanged.'}
        accounting=reconcile(r,new['data'],new['policy']);prices=reprice_positions(r,new['data'],new['quotes'])
        fresh=statistics_for(r,sorted(new['frozen']),new['benchmark'])
        for k,v in fresh.items():assert s[k]==v,(s['parameter_id'],k)
        write_gzip_json(target,r);newstats={**s,'registration_sha256':digest(new['registration']),
            'accounting_check':accounting,'raw_price_check':prices,'result_file_sha256':hashlib.sha256(target.read_bytes()).hexdigest(),
            'source_equivalent_reuse':r['source_equivalent_reuse']}
        atomic_write_json(stats_target,newstats);records.append({'parameter_id':s['parameter_id'],'slippage_bps':s['slippage_bps'],'status':'REUSED_AND_RECONCILED'})
    receipt={'status':'SOURCE_EQUIVALENCE_CHECKED','changes':changes,'accounts':records,
        'program_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    atomic_write_json(new['work']/f'reuse-from-{old["work"].name}.json',receipt)
    print('Source-equivalent account reuse',len(records),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('old_config',type=Path);p.add_argument('new_config',type=Path);a=p.parse_args();reuse(a.old_config,a.new_config)
