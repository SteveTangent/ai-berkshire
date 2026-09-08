"""Assemble only complete, source-bound securities; missing inputs stay visible."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import subprocess
import time

import a_share_batched_team_public_outcomes as public
from a_share_fusion_prepare import ROOT, FORK, WORK, REPORT, CONFIG, BASE, sha
from a_share_portfolio_io import read_json, read_gzip_json, write_gzip_json, atomic_write_json, digest
from a_share_fusion_evidence import apply_supplements


def known_actions():
    cfg=read_json(FORK/'config/a_share_portfolio_parameter_search_20260906_v7.json')
    path=FORK/cfg['raw_data_binding']['path']
    assert sha(path)==cfg['raw_data_binding']['file_sha256']
    data=read_gzip_json(path)
    assert data['payload_sha256']==cfg['raw_data_binding']['payload_sha256']
    actions={}
    for s,sec in data['securities'].items():
        for e in sec.get('corporate_action_evidence',[]):
            row=next(r for r in sec['dividend'] if digest(r)==e['raw_row_sha256'])
            actions[(s,e['ex_date'])]={'row':row,'evidence':e,'allowed_before':set()}
    def visit(value):
        if isinstance(value,dict):
            s=value.get('symbol',value.get('ts_code'));day=value.get('ex_date')
            if (s,day) in actions and value.get('before_row_sha256'):
                actions[(s,day)]['allowed_before'].add(value['before_row_sha256'])
            for item in value.values():visit(item)
        elif isinstance(value,list):
            for item in value:visit(item)
    visit(data['source_lineage'])
    return actions,{'v7_raw_file_sha256':sha(path),'new_share_holding_period_evidence_sha256':data['new_share_holding_period_evidence_sha256'],
                    'terminal_dates':data['terminal_dates']}


def assemble_securities():
    cfg=read_json(CONFIG);meta=read_gzip_json(WORK/'market-manifest.json.gz')
    manifest=read_json(WORK/'dividend-query-manifest.json')
    cache={(r['query']['ts_code'],r['query']['year']):r for r in manifest['cached']}
    actions,old_binding=known_actions()
    ready=[];missing=[];failures=[];unit_checks=0
    for i,s in enumerate(meta['symbols']):
        out=WORK/'securities-v1'/f'{s}.json.gz'
        if out.exists():
            ready.append({'symbol':s,'path':str(out.relative_to(FORK)),'sha256':sha(out)});continue
        raw_path=WORK/'raw-bars'/f'{s}.json.gz'
        if not raw_path.exists():missing.append({'symbol':s,'reason':'RAW_HISTORY_PENDING'});continue
        m=meta['records'][s]
        first=max(int(cfg['start'][:4]),int(m['list_date'][:4]))
        last=min(int(cfg['end'][:4]),int(m['out_date'][:4])) if m.get('out_date') else int(cfg['end'][:4])
        sources=[];dividends=[];pending=[]
        for year in range(first,last+1):
            key=(s,str(year));local=WORK/'dividends'/f'{s}-{year}.json.gz'
            if key in cache:
                binding=cache[key];path=FORK/binding['path'];assert sha(path)==binding['sha256']
                snap=public._load_snapshot(path,binding['query'])
            elif local.exists():
                path=local;snap=read_gzip_json(path);assert snap['complete_query'] is True
            else:pending.append(year);continue
            dividends.append(snap)
            sources.append({'path':str(path.relative_to(FORK)),'sha256':sha(path)})
        if pending:missing.append({'symbol':s,'reason':'DIVIDEND_YEARS_PENDING','years':pending});continue
        try:
            raw=read_gzip_json(raw_path);assert raw['complete_query'] is True
            raw_rows=[]
            for r in raw['rows']:
                row={'date':r['trade_date'],'tradestatus':str(r['trade_status']),'isST':str(r['is_st'])}
                for dst,src in [('open','open'),('high','high'),('low','low'),('close','close'),('preclose','pre_close'),('volume','volume'),('amount','amount_cny')]:
                    row[dst]=str(r[src]) if r[src] is not None else ''
                if r['trade_status']==1:
                    assert r['volume']>0 and r['amount_cny']>0,'INVALID_TRADED_VOLUME_AMOUNT'
                    assert r['low']-.01<=r['amount_cny']/r['volume']<=r['high']+.01,'RAW_AMOUNT_VOLUME_UNIT_CONFLICT'
                    unit_checks+=1
                raw_rows.append(row)
            daily,limits,suspensions=public._history_rows({'rows':raw_rows},s)
            duplicate=[]
            div=public._dividend_rows(dividends,s,duplicate)
            evidence=[];reused=[]
            for row in div:
                known=actions.get((s,row['ex_date']))
                if known and (digest(row)==digest(known['row']) or digest(row) in known['allowed_before']):
                    before=digest(row);row.clear();row.update(deepcopy(known['row']))
                    evidence.append(deepcopy(known['evidence']))
                    reused.append({'ex_date':row['ex_date'],'before_sha256':before,'after_sha256':digest(row),'proof_sha256':digest(known['evidence'])})
            q=raw['query']
            security={'daily':daily,'stk_limit':limits,'suspend_d':suspensions,'dividend':div,
                'corporate_action_evidence':evidence,
                'query_coverage':{api:{'complete_query':True,'start_date':q['start_date'],'end_date':cfg['liquidation_day']} for api in ('daily','stk_limit','suspend_d','dividend')},
                'source_lineage':{'raw_path':str(raw_path.relative_to(FORK)),'raw_sha256':sha(raw_path),
                    'dividend_sources':sources,'duplicate_dividend_audit':duplicate,'issuer_repairs_reused':reused,
                    'canonical_prior_source':old_binding['v7_raw_file_sha256']}}
            write_gzip_json(out,security)
            ready.append({'symbol':s,'path':str(out.relative_to(FORK)),'sha256':sha(out)})
        except Exception as exc:
            failures.append({'symbol':s,'error_class':type(exc).__name__,'reason':str(exc)})
        if (i+1)%500==0:print('assembly',i+1,'ready',len(ready),'pending',len(missing),'failures',len(failures),flush=True)
    body={'status':'COMPLETE' if not missing and not failures else 'INCOMPLETE','ready':ready,'pending':missing,'failures':failures,
        'old_binding':old_binding,'unit_checks_this_pass':unit_checks,'assembled_at':datetime.now(timezone.utc).isoformat(),
        'assembler_sha256':sha(__file__),'model_calls':0}
    atomic_write_json(WORK/f'security-assembly-{time.time_ns()}.json',body)
    atomic_write_json(WORK/'security-assembly-latest.json',body)
    print('ASSEMBLY',body['status'],'ready',len(ready),'pending',len(missing),'failures',len(failures),flush=True)


def extend_x2(industry_lag=False):
    suffix='-industry-lag1' if industry_lag else ''
    out=WORK/f'frozen-signals{suffix}-with-x2.json.gz'
    assert not out.exists()
    frozen=read_gzip_json(WORK/f'frozen-signals{suffix}.json.gz')
    quality=read_gzip_json(WORK/f'daily-quality{suffix}-complete.json.gz')
    assert quality['status']=='COMPLETE' and quality['frozen_signal_sha256']==frozen['content_sha256']
    rows={p['day']:p for p in quality['periods']}
    for p in frozen['periods']:
        eligible=set(rows[p['day']]['eligible'])
        p['entries']['X2']=[s for s in p['entries']['X4'] if s in eligible]
    frozen.pop('content_sha256')
    frozen.update({'X2_status':'EXACT_NATIVE_PIT_QUALITY_COMPLETE',
        'parent_signal_sha256':sha(WORK/f'frozen-signals{suffix}.json.gz'),'daily_quality_sha256':sha(WORK/f'daily-quality{suffix}-complete.json.gz')})
    frozen['content_sha256']=digest(frozen)
    write_gzip_json(out,frozen)
    print('X2 FROZEN',sum(len(p['entries']['X2']) for p in frozen['periods']),flush=True)


def register_accounts(version, arms):
    cfg=read_json(CONFIG)
    path=WORK/f'account-registration-{version}.json'
    assert not path.exists()
    source=read_json(WORK/'security-assembly-latest.json')
    bindings={r['symbol']:r for r in source['ready']}
    signal_path=WORK/('frozen-signals-industry-lag1-with-av.json.gz' if any(a.startswith('AV') for a in arms) else 'frozen-signals-industry-lag1-with-x2.json.gz')
    frozen=read_gzip_json(signal_path)
    needed=set()
    for p in frozen['periods']:
        for arm in arms:
            ss=p['entries'].get(arm,[])
            needed.update(ss[:20] if arm.startswith('Q') or arm=='C1_Q_MATCH' else ss)
    missing=sorted(needed-bindings.keys())
    if missing:
        atomic_write_json(REPORT/f'account-readiness-{version}.json',{'status':'WAITING_FOR_SOURCE','arms':arms,'required_symbols':len(needed),
            'missing_count':len(missing),'missing_symbols':missing,'attempted_at':datetime.now(timezone.utc).isoformat()})
        print('ACCOUNT INPUTS PENDING',len(missing),'/',len(needed),flush=True);return
    meta=read_gzip_json(WORK/'market-manifest.json.gz')
    securities={}
    for s in sorted(needed):
        b=bindings[s];p=FORK/b['path'];assert sha(p)==b['sha256'];securities[s]=read_gzip_json(p)
    data={'schema':'BerkshireFusionRawOutcomes.v1','calendar_sessions':meta['calendar'],'benchmark_daily':meta['benchmark'],
        'securities':securities,'new_share_holding_period_evidence_sha256':source['old_binding']['new_share_holding_period_evidence_sha256'],
        'terminal_dates':{s:source['old_binding']['terminal_dates'].get(s,m.get('out_date','').replace('-',''))
            for s,m in meta['records'].items() if s in needed and (s in source['old_binding']['terminal_dates'] or m.get('out_date'))},
        'source_lineage':{'security_bindings':[bindings[s] for s in sorted(needed)],'market_manifest_sha256':sha(WORK/'market-manifest.json.gz')},
        'technical_source':'frozen homogeneous qfq price features; never execution prices'}
    apply_supplements(data)
    data['payload_sha256']=digest(data)
    data_path=WORK/f'raw-accounts-{version}.json.gz';assert not data_path.exists()
    write_gzip_json(data_path,data)
    test=subprocess.run([str(ROOT/'.venv/bin/python'),'-m','unittest','discover','-s',str(FORK/'tests'),'-p','test_a_share_fusion.py','-q'],capture_output=True,text=True)
    assert test.returncode==0,test.stderr
    files=['a_share_fusion_account.py','a_share_fusion_signals.py','a_share_fusion_run.py','a_share_fusion_assemble.py','a_share_fusion_evidence.py',
        'a_share_ten_session_portfolio.py','a_share_candidate_event_study.py','a_share_portfolio_verify.py','a_share_portfolio_finalize.py','a_share_portfolio_run.py','a_share_portfolio_validation_diagnostics.py']
    reg={'schema':'BerkshireFusionAccountRegistration.v1','registered_at':datetime.now(timezone.utc).isoformat(),
        'config_sha256':sha(CONFIG),'arms':arms,'data_path':str(data_path.relative_to(FORK)),
        'raw_payload_sha256':data['payload_sha256'],'data_file_sha256':sha(data_path),
        'signal_path':str(signal_path.relative_to(FORK)),'signal_file_sha256':sha(signal_path),
        'feature_file_sha256':meta['feature_file_sha256'],'code_bindings':{f'tools/{f}':sha(FORK/'tools'/f) for f in files},
        'statistical_protocol_sha256':sha(WORK/'statistical-protocol.json'),
        'test_file_sha256':sha(FORK/'tests/test_a_share_fusion.py'),
        'engineering_tests':test.stderr,'new_account_results_computed':False,'outcome_informed_development':True,'model_calls':0,'formal_purchase_enabled':False}
    atomic_write_json(path,reg);atomic_write_json(REPORT/path.name,reg)
    print('ACCOUNT REGISTERED',version,len(arms),len(needed),digest(reg),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['securities','x2','x2_lag1','register']);p.add_argument('--version',default='q-v1')
    p.add_argument('--arms',default='C1_Q_MATCH,Q1,Q2,Q3')
    a=p.parse_args()
    if a.stage=='securities':assemble_securities()
    elif a.stage=='x2':extend_x2()
    elif a.stage=='x2_lag1':extend_x2(True)
    else:register_accounts(a.version,a.arms.split(','))
