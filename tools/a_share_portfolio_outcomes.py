"""Source collection and settlement-evidence reuse for frozen portfolio candidates."""
from __future__ import annotations
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import shutil
import sqlite3
import subprocess

from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json, write_gzip_json
import a_share_batched_team_public_outcomes as public
import a_share_candidate_event_study as E

ROOT=Path(__file__).resolve().parents[3]
FORK=Path(__file__).resolve().parents[1]
WORK=FORK/'local/ten-session-portfolio-20260905'


def prepare():
    frozen=read_gzip_json(WORK/'frozen-candidates.json.gz')
    assert digest({k:v for k,v in frozen.items() if k!='content_sha256'})==frozen['content_sha256']
    assert not (WORK/'results').exists()
    db=sqlite3.connect(f'file:{ROOT}/.cache/asv3_quant/strategy_history.sqlite?mode=ro',uri=True)
    calendar=[x[0] for x in db.execute('select trade_date from benchmark_bars order by trade_date')]
    last=frozen['periods'][-1]['date']; end=calendar[calendar.index(last)+12]
    earliest={}
    for p in frozen['periods']:
        for arm in p['ablation']['arms']:
            if arm['arm_id'] not in ('B_K3_TOP10','B_K1_TOP10'):continue
            for s in arm['selected_symbols']:
                earliest[s]=min(earliest.get(s,p['date']),p['date'])
    queries=[]
    for s,first in sorted(earliest.items()):
        start=calendar[calendar.index(first)-8]
        queries.append({'kind':'unadjusted_history','ts_code':s,'provider_code':public._code(s),
                        'start_date':start,'end_date':end,'fields':public.HISTORY_FIELDS,'adjustflag':'3'})
        for year in range(int(start[:4]),int(end[:4])+1):
            queries.append({'kind':'implemented_dividends','ts_code':s,'provider_code':public._code(s),'year':str(year),'year_type':'operate'})
    test=subprocess.run([str(ROOT/'.venv/bin/python'),'-m','unittest','discover','-s',str(FORK/'tests'),'-p','test_a_share_ten_session_portfolio.py','-q'],capture_output=True,text=True)
    assert test.returncode==0,test.stderr
    source_paths=list((FORK/'tools').glob('a_share_portfolio*.py'))+[FORK/'tools/a_share_ten_session_portfolio.py',FORK/'tests/test_a_share_ten_session_portfolio.py',FORK/'config/a_share_ten_session_portfolio_policy.json',FORK/'tools/a_share_candidate_event_study.py',FORK/'tools/a_share_k3_universe_ablation.py',FORK/'tools/a_share_post_screen_selector_ablation.py',FORK/'tools/a_share_batched_team_public_outcomes.py']
    registration={'schema':'BerkshireTenSessionAccountRegistration.v1','created_at':datetime.now(timezone.utc).isoformat(),
        'frozen_candidates_sha256':frozen['content_sha256'],'freeze_file_sha256':hashlib.sha256((WORK/'frozen-candidates.json.gz').read_bytes()).hexdigest(),
        'code_bindings':{str(p.relative_to(FORK)):hashlib.sha256(p.read_bytes()).hexdigest() for p in source_paths},
        'engineering_tests':test.stderr,'engineering_passed_before_new_outcomes':True,
        'source_parity':read_json(WORK/'source-parity.json'),
        'opening_former_random_lockbox':{'dates':read_json(WORK/'dataset-plan.json')['former_lockbox_dates'],
            'authorization':'2026-09-05 latest user approved expanded ten-session historical backtests',
            'meaning':'New account development comparison on a complete historical grid; NOT a chronological unseen sample'},
        'new_account_outcomes_read':False,'model_calls':0,'formal_purchase_enabled':False}
    atomic_write_json(WORK/'registration.json',registration)
    manifest={'schema':'BerkshireTenSessionPublicQueries.v1','created_at':datetime.now(timezone.utc).isoformat(),
              'source_id':public.SOURCE_ID,'queries':queries,'query_count':len(queries),'queries_sha256':public.R.digest(queries),
              'registration_sha256':digest(registration),'unique_security_count':len(earliest),
              'calendar_sessions':calendar,'first_signal':frozen['periods'][0]['date'],'last_signal':last,
              'query_end':end,'scope':'First appearance through final ten-session mark and liquidation buffer',
              'model_calls':0,'formal_purchase_enabled':False}
    atomic_write_json(WORK/'public-outcome-query-manifest.json',manifest)
    wanted={public.R.digest(q):q for q in queries}
    target=WORK/'public-outcomes';target.mkdir(parents=True,exist_ok=True)
    reused=[]
    for path in (FORK/'local').glob('**/public-outcomes/*.json'):
        if path.parent==target or path.stem not in wanted or (target/path.name).exists():continue
        public._load_snapshot(path,wanted[path.stem])
        shutil.copyfile(path,target/path.name)
        reused.append({'path':str(path.relative_to(FORK)),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'query_sha256':path.stem})
    atomic_write_json(WORK/'cached-provider-snapshot-reuse.json',reused)
    print({'queries':len(queries),'symbols':len(earliest),'reused':len(reused),'new_queries':len(queries)-len(reused)},flush=True)


def assemble():
    manifest=read_json(WORK/'public-outcome-query-manifest.json')
    receipt=read_json(WORK/'public-outcome-collection-receipt.json')
    assert receipt['status']=='COLLECTED' and receipt['manifest_sha256']==public.R.digest(manifest)
    blocks={}
    for q in manifest['queries']:
        snap=public._load_snapshot(WORK/'public-outcomes'/f'{public.R.digest(q)}.json',q)
        block=blocks.setdefault(q['ts_code'],{'history':None,'dividends':[]})
        if q['kind']=='unadjusted_history':block['history']=snap
        else:block['dividends'].append(snap)
    securities={}
    duplicate_audit=[]
    for symbol,block in blocks.items():
        daily,limits,suspensions=public._history_rows(block['history'],symbol)
        q=block['history']['query']
        securities[symbol]={'daily':daily,'stk_limit':limits,'suspend_d':suspensions,
                'dividend':public._dividend_rows(block['dividends'],symbol,duplicate_audit),
                'query_coverage':{api:{'complete_query':True,'start_date':q['start_date'],'end_date':q['end_date']} for api in ('daily','stk_limit','suspend_d','dividend')}}
    # Reuse previously verified issuer repairs only when the exact normalized
    # provider row or the recorded before-repair row fingerprint matches.
    prior_paths=[
        FORK/'local/berkshire-top10-k3-agent-reserved20-v2/return-validation-v2/public-outcome-source.json',
        FORK/'local/berkshire-top10-p3-agent-reserved20/p3-agent-increment-top10-v1/combined-public-outcome-source-repaired-3adbef05d498.json',
        FORK/'local/berkshire-architecture-diagnostic-20260905/new-public-outcome-source-repaired-v1.json',
    ]
    reused=[]
    for path in prior_paths:
        previous=read_json(path)
        for symbol, oldsec in previous['securities'].items():
            if symbol not in securities:continue
            sec=securities[symbol]
            audits=oldsec.get('outcome_source_supplement_audit',[])
            for evidence in oldsec.get('corporate_action_evidence',[]):
                oldrows=[r for r in oldsec['dividend'] if r.get('ex_date')==evidence['ex_date'] and digest(r)==evidence['raw_row_sha256']]
                if len(oldrows)!=1:continue
                newrows=[r for r in sec['dividend'] if r.get('ex_date')==evidence['ex_date']]
                if len(newrows)!=1:continue
                newrow,oldrow=newrows[0],oldrows[0]
                matched=digest(newrow)==digest(oldrow)
                if not matched:
                    matched=any(a.get('before_row_sha256')==public.R.digest(newrow) and a.get('ex_date')==evidence['ex_date'] for a in audits)
                if not matched:continue
                newrow.clear();newrow.update(deepcopy(oldrow))
                facts=sec.setdefault('corporate_action_evidence',[])
                facts[:]=[e for e in facts if e['ex_date']!=evidence['ex_date']]
                facts.append(deepcopy(evidence))
                reused.append({'symbol':symbol,'ex_date':evidence['ex_date'],'source_path':str(path.relative_to(FORK)),
                               'source_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'evidence_sha256':digest(evidence),'row_sha256':digest(oldrow)})
    rule=read_json(FORK/'config/a_share_architecture_control_outcome_supplements.json')['new_share_holding_period_policy']
    assert hashlib.sha256((FORK/rule['path']).read_bytes()).hexdigest()==rule['file_sha256']
    db=sqlite3.connect(f'file:{ROOT}/.cache/asv3_quant/strategy_history.sqlite?mode=ro',uri=True)
    db.row_factory=sqlite3.Row
    master_path=ROOT/'.cache/asv3_quant/historical_security_master.json'
    master=read_json(master_path)
    terminals={r['ts_code']:r['out_date'].replace('-','') for r in master['records'] if r.get('out_date') and r['ts_code'] in securities}
    # Known exchange-termination evidence corrects the provider's last-listing date.
    if '600705.SH' in securities:terminals['600705.SH']='20250527'
    benchmark=[dict(r) for r in db.execute('select trade_date,open,close from benchmark_bars order by trade_date')]
    technical={}
    for symbol in securities:
        technical[symbol]=[dict(r) for r in db.execute('select trade_date,close,amount_cny,trade_status from strategy_bars where ts_code=? and trade_date<=? and adjustment=? order by trade_date',(symbol,manifest['query_end'],'qfq'))]
    data={'schema':'BerkshireTenSessionRawOutcomes.v1','calendar_sessions':manifest['calendar_sessions'],
          'securities':securities,'benchmark_daily':benchmark,'technical_daily':technical,
          'source_lineage':{'public_query_manifest_sha256':digest(manifest),'prior_issuer_facts_reused':reused,
                           'duplicate_dividend_audit':duplicate_audit,'asv3_runtime_used':False,
                           'terminal_date_source_sha256':hashlib.sha256(master_path.read_bytes()).hexdigest()},
          'new_share_holding_period_evidence_sha256':rule['file_sha256'],
          'terminal_dates':terminals}
    data['payload_sha256']=digest(data)
    write_gzip_json(WORK/'raw-outcomes.json.gz',data)
    print({'assembled_symbols':len(securities),'reused_issuer_facts':len(reused),'data_sha256':data['payload_sha256']},flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['prepare','collect','assemble'])
    action=parser.parse_args().action
    if action=='prepare':prepare()
    elif action=='collect':print(public.collect(WORK),flush=True)
    else:assemble()
