"""Frozen chronological selection and finite-family diagnostics for the grid."""
from __future__ import annotations
import argparse
import csv
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import statistics

import numpy as np

from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json
from a_share_portfolio_run import write_csv
from a_share_portfolio_analyze import block_interval
from a_share_portfolio_parameter_search import CONFIG, BASE_PARAMETERS, paths, parameter_id, load_inputs, store_run


def prefix_metrics(result,cutoff):
    rows=[r for r in result['daily'] if r['day']<=cutoff]
    assert len(rows)>1
    values=[float(r['equity']) for r in rows];peak=values[0];dd=0
    for v in values:peak=max(peak,v);dd=min(dd,v/peak-1)
    elapsed=(datetime.strptime(rows[-1]['day'],'%Y%m%d')-datetime.strptime(rows[0]['day'],'%Y%m%d')).days
    ret=values[-1]/values[0]-1;cagr=(1+ret)**(365.25/elapsed)-1
    return {'cutoff':cutoff,'last_consumed_day':rows[-1]['day'],'net_total_return':ret,'annualized_return':cagr,
        'maximum_drawdown':dd,'calmar':cagr/max(abs(dd),.01),
        'turnover':sum(float(o.get('notional',0)) for o in result['orders'] if o['day']<=cutoff),
        'trading_costs_cny':float(rows[-1]['trading_costs_cumulative'])}


def choose(metrics,parameters,rank_values):
    """Selection consumes only already-truncated metrics; no date/result access."""
    byid={parameter_id(p):p for p in parameters};ranked=[]
    for ident,p in byid.items():
        index=rank_values.index(p['retain_rank'])
        neighbor_ids=[parameter_id({**p,'retain_rank':r}) for r in rank_values[max(0,index-1):index+2]]
        worst=lambda key:min(metrics[key][str(b)]['calmar'] for b in (5,10))
        score=min(worst(ident),statistics.median(worst(n) for n in neighbor_ids))
        eligible=all(metrics[ident][str(b)]['net_total_return']>0 for b in (5,10)) and score>0
        ranked.append({'parameter_id':ident,'parameters':p,'score':score,'eligible':eligible,
            'own_worst_cost_calmar':worst(ident),'neighbor_ids':neighbor_ids,
            'high_cost_drawdown':metrics[ident]['10']['maximum_drawdown'],
            'high_cost_turnover':metrics[ident]['10']['turnover'],'metrics':metrics[ident]})
    ranked.sort(key=lambda r:(not r['eligible'],-r['score'],abs(r['high_cost_drawdown']),r['high_cost_turnover'],r['parameter_id']))
    chosen=next((r for r in ranked if r['eligible']),None)
    return chosen,ranked


def family_max_mean_test(paired,block_length,repetitions=3000,seed=20260906):
    """Joint centered circular block bootstrap of max mean across the family.

    This is an unstudentized finite-family test of paired mean returns. It is
    not a DSR, a test of the Calmar objective, or a claim about unseen regimes.
    """
    values=np.asarray(paired,float);n,k=values.shape
    means=values.mean(axis=0);observed=max(0.,float(means.max()));centered=values-means
    rng=np.random.default_rng(seed);maxima=[]
    for start in range(0,repetitions,100):
        count=min(100,repetitions-start)
        starts=rng.integers(0,n,size=(count,int(np.ceil(n/block_length))))
        indexes=(starts[:,:,None]+np.arange(block_length)[None,None,:])%n
        indexes=indexes.reshape(count,-1)[:,:n]
        maxima.extend(centered[indexes].mean(axis=1).max(axis=1))
    return {'hypotheses':k,'windows':n,'block_windows':block_length,'repetitions':repetitions,'seed':seed,
        'observed_maximum_mean_return_difference':observed,
        'family_p_value':(1+sum(v>=observed for v in maxima))/(repetitions+1),
        'scope':'This 120-setting family only; not all earlier project experimentation; unstudentized mean, not Calmar.'}


def export_gzip_csv(path,rows):
    iterator=iter(rows);first=next(iterator,None)
    if first is None:return
    with gzip.open(path,'wt',newline='') as handle:
        writer=csv.DictWriter(handle,fieldnames=list(first));writer.writeheader()
        def clean(r):return {k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in r.items()}
        writer.writerow(clean(first))
        for r in iterator:writer.writerow(clean(r))


def analyze(config_path=CONFIG):
    config=read_json(config_path);work,report=paths(config);registration=read_json(work/'registration.json')
    assert hashlib.sha256(Path(__file__).read_bytes()).hexdigest()==registration['code_bindings']['tools/a_share_portfolio_parameter_analysis.py']
    comparison=read_json(work/'grid-comparison.json')
    assert comparison['status']=='COMPLETE' and len(comparison['summaries'])==len(registration['parameters'])*2
    results={};stats={}
    for s in comparison['summaries']:
        ident=s['parameter_id'];bps=str(s['slippage_bps']);path=work/s['result_path']
        assert hashlib.sha256(path.read_bytes()).hexdigest()==s['result_file_sha256']
        results.setdefault(ident,{})[bps]=read_gzip_json(path);stats.setdefault(ident,{})[bps]=s
    full_cutoff=max(r['day'] for r in next(iter(next(iter(results.values())).values()))['daily'])
    choices={};ranking_tables=[]
    for cutoff in config['selection']['annual_training_cutoffs']+[full_cutoff]:
        metrics={ident:{bps:prefix_metrics(r,cutoff) for bps,r in costs.items()} for ident,costs in results.items()}
        chosen,ranked=choose(metrics,registration['parameters'],config['grid']['retain_rank'])
        choices[cutoff]={'chosen':chosen,'eligible_count':sum(r['eligible'] for r in ranked)}
        ranking_tables.extend({'training_cutoff':cutoff,'rank':i+1,**r} for i,r in enumerate(ranked))
    winner=max(stats,key=lambda ident:(stats[ident]['5']['net_total_return'],stats[ident]['5']['maximum_drawdown'],ident))
    shortlist={parameter_id(BASE_PARAMETERS):BASE_PARAMETERS,winner:stats[winner]['5']['parameters']}
    for item in choices.values():
        if item['chosen']:shortlist[item['chosen']['parameter_id']]=item['chosen']['parameters']
    assert len(shortlist)<=7
    selection={'schema':'BerkshireParameterSelection.v1','created_at':datetime.now(timezone.utc).isoformat(),
        'registration_sha256':digest(registration),'annual_and_full_choices':choices,
        'recommended_training_cutoff':'20251231','recommended':choices['20251231']['chosen'],
        'retrospective_max_return':winner,'shortlist':shortlist,'outcome_informed_development':True,
        'selection_data_status':'Algorithmically chronological prefixes within already-observed development history; not a new unseen market test.'}
    selection_path=work/'selection.json'
    if selection_path.exists():
        old=read_json(selection_path)
        assert {k:v for k,v in old.items() if k!='created_at'}=={k:v for k,v in selection.items() if k!='created_at'}
        selection=old
    else:atomic_write_json(selection_path,selection)
    atomic_write_json(report/'selection.json',selection);write_csv(report/'training-rankings.csv',ranking_tables)
    write_csv(report/'all-annual-returns.csv',[{'parameter_id':ident,'slippage_bps':bps,**r} for ident,costs in stats.items() for bps,s in costs.items() for r in s['calendar_year_returns']])
    write_csv(report/'all-ten-session-returns.csv',[{'parameter_id':ident,'slippage_bps':bps,**r} for ident,costs in stats.items() for bps,s in costs.items() for r in s['ten_session_returns']])
    export_gzip_csv(report/'all-daily-ledgers.csv.gz',({'parameter_id':ident,'slippage_bps':bps,**r} for ident,costs in results.items() for bps,result in costs.items() for r in result['daily']))
    export_gzip_csv(report/'all-filled-orders.csv.gz',({'parameter_id':ident,'slippage_bps':bps,**r} for ident,costs in results.items() for bps,result in costs.items() for r in result['orders'] if float(r['filled_qty'])>0))
    family=[];paired=[];base_id=parameter_id(BASE_PARAMETERS)
    for bps in ('5','10'):
        base_windows=stats[base_id][bps]['ten_session_returns']
        matrix=np.array([[w['return']-base_windows[i]['return'] for i,w in enumerate(costs[bps]['ten_session_returns'])] for costs in stats.values()]).T
        family.extend({'slippage_bps':bps,**family_max_mean_test(matrix,n)} for n in (3,6))
        for ident in shortlist:
            differences=[w['return']-b['return'] for w,b in zip(stats[ident][bps]['ten_session_returns'],base_windows)]
            paired.append({'parameter_id':ident,'slippage_bps':bps,'comparison':'minus original I',
                'block_intervals':[block_interval(differences,n,seed=20260906) for n in (3,6)]})
    atomic_write_json(report/'statistical-checks.json',{'family_tests':family,'shortlist_paired_intervals':paired,'parameter_count':len(stats)})
    for cutoff,item in choices.items():print('CHOSEN',cutoff,item['chosen']['parameter_id'] if item['chosen'] else 'CASH',flush=True)
    print('RETROSPECTIVE_MAX_RETURN',winner,stats[winner]['5']['net_total_return'],flush=True)
    print('FAMILY',family,flush=True)


def stress(config_path=CONFIG):
    inputs=load_inputs(config_path);selection=read_json(inputs['work']/'selection.json')
    assert selection['registration_sha256']==digest(inputs['registration'])
    summaries=[];failures=[]
    for ident,p in selection['shortlist'].items():
        s=store_run(inputs,p,20,group='stress');(failures if s['status']=='BLOCKED' else summaries).append(s)
        for phase in range(1,p['review_sessions']//10):
            for bps in (5,10):
                s=store_run(inputs,p,bps,phase=phase,group='phase');(failures if s['status']=='BLOCKED' else summaries).append(s)
        print('STRESS_COMPLETE',ident,flush=True)
    annual={str(int(cutoff[:4])+1):(item['chosen']['parameters'] if item['chosen'] else None)
            for cutoff,item in selection['annual_and_full_choices'].items() if cutoff in inputs['config']['selection']['annual_training_cutoffs']}
    for bps in (5,10,20):
        s=store_run(inputs,BASE_PARAMETERS,bps,annual_choices=annual,group='walk-forward',run_id='ANNUAL_WALK_FORWARD')
        (failures if s['status']=='BLOCKED' else summaries).append(s)
    output={'status':'COMPLETE' if not failures else 'BLOCKED','summaries':summaries,'failures':failures,
            'selection_sha256':digest(selection),'annual_parameter_choices':annual,'outcome_informed_development':True}
    atomic_write_json(inputs['work']/'stress-comparison.json',output);atomic_write_json(inputs['report']/'stress-comparison.json',output)
    write_csv(inputs['report']/'stress-summary.csv',[{k:v for k,v in s.items() if k not in ('calendar_year_returns','ten_session_returns','accounting_check','raw_price_check')} for s in summaries])
    print('STRESS_AND_WALK_FORWARD',output['status'],len(summaries),len(failures),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('stage',choices=['analyze','stress']);parser.add_argument('--config',type=Path,default=CONFIG)
    args=parser.parse_args();globals()[args.stage](args.config)
