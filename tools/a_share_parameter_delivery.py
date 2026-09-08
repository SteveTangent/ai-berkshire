"""Seal report, source amendments, and successful/failed attempt evidence."""
import argparse
from datetime import datetime,timezone
from pathlib import Path
import hashlib
import re
import shutil
import subprocess
from urllib.parse import unquote
from a_share_portfolio_io import atomic_write_json,read_json,digest
from a_share_portfolio_parameter_search import paths,FORK,ROOT,raw_input

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def run(config_path):
    config=read_json(config_path);work,report=paths(config);reg=read_json(work/'registration.json')
    grid=read_json(work/'grid-comparison.json');stress=read_json(work/'stress-comparison.json')
    assert grid['status']==stress['status']=='COMPLETE' and len(grid['summaries'])==240 and len(stress['summaries'])==19
    for s in grid['summaries']+stress['summaries']:
        assert sha(work/s['result_path'])==s['result_file_sha256']
        assert s['registration_sha256']==digest(reg)
    for path,h in reg['code_bindings'].items():assert sha(FORK/path)==h
    assert sha(report/'IMPLEMENTATION_PLAN.md')==reg['implementation_plan_sha256']
    audit=read_json(report/'report-audit.json')
    assert audit['verdict']=='PASS' and sha(report/'FINAL_REPORT.md')==audit['report_file_sha256']
    finaldata=raw_input(config)
    sourcework=FORK/'local/parameter-search-source-amendment-20260906'
    previous='99a0ce1f53869e7c173790ceb6c32b3f0c418622616e2aa28113c0030ed776c2'
    events=[]
    for version in range(2,8):
        receipt=read_json(sourcework/f'receipt-v{version}.json')
        assert receipt['input_payload_sha256']==previous
        assert sha(sourcework/f'raw-outcomes-amended-v{version}.json.gz')==receipt['output_file_sha256']
        for source in receipt['source_files']:assert sha(FORK/source['path'])==source['sha256']
        previous=receipt['output_payload_sha256'];events.extend(receipt['records'])
    assert previous==finaldata[1] and len(events)==11
    # Preserve bounded task logs, without copying unrelated logs or credentials.
    names=['berkshire-parameter-search-20260906.log','berkshire-parameter-search-v2-20260906.log',
        'berkshire-parameter-search-v4-20260906.log','berkshire-parameter-search-v7-20260906.log',
        'berkshire-parameter-analysis-v7.log','berkshire-parameter-stress-v7.log',
        'berkshire-parameter-attribution-v7.log','berkshire-parameter-risk-v7.log',
        'berkshire-parameter-plot-v7.log','berkshire-parameter-reuse-v7.log',
        'berkshire-parameter-report-v7.log','berkshire-parameter-report-audit-v7.log',
        'berkshire-parameter-final-tests.log','berkshire-phase-source-preflight-v4.log',
        'berkshire-phase-source-preflight-v5.log','berkshire-phase-source-preflight-v6.log',
        'berkshire-phase-source-preflight-v7.log','berkshire-source-preflight-v3.log',
        'berkshire-source-preflight-v4.log','berkshire-phase30-source-preflight-v4.log',
        'berkshire-amended-source-preflight.log']
    logs=report/'logs';logs.mkdir(exist_ok=True)
    for name in names:
        source=Path('/private/tmp')/name
        if source.exists():shutil.copyfile(source,logs/name)
    head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=FORK,text=True).strip()
    assert head=='8ae32dfab0eda6ee29a75a5903984260f1f0e274'
    upstream='58d09b1c825f3531ae3eace7d1216560511520b2'
    subprocess.run(['git','merge-base','--is-ancestor',upstream,head],cwd=FORK,check=True)
    origin=subprocess.check_output(['git','remote','get-url','origin'],cwd=FORK,text=True).strip()
    assert origin=='git@github.com:SteveTangent/ai-berkshire.git'
    atomic_write_json(report/'identity-verification.json',{'upstream_url':'https://github.com/xbtlin/ai-berkshire',
        'upstream_commit':upstream,'fork_origin':origin,'fork_head':head,'upstream_is_ancestor':True,
        'executable_call_path':['a_share_portfolio_parameter_search.run','load_inputs (pinned source/ranking/context)',
            'store_run -> simulate -> SearchAccount (native Account subclass)','opening/closing -> issuer-bound settlement',
            'reconcile + reprice_positions -> statistics_for','registered analysis.choose -> stress and continuous annual account'],
        'registered_execution_code_sha256':reg['code_bindings'],'registration_sha256':digest(reg),'model_calls':0,'real_orders':0})
    # Resolve local Markdown links; the manifest itself is produced below.
    links=[]
    for doc in report.glob('*.md'):
        for target in re.findall(r'\]\(([^)]+)\)',doc.read_text()):
            if target.startswith(('http://','https://','#','mailto:')):continue
            target=unquote(target.strip('<>').split('#',1)[0])
            p=Path(target) if target.startswith('/') else doc.parent/target
            if p.name=='delivery-manifest.json':continue
            assert p.exists(),(doc.name,target)
            links.append({'document':doc.name,'target':target,'status':'EXISTS'})
    atomic_write_json(report/'link-verification.json',{'status':'PASS','local_links':links})
    report_files={str(p.relative_to(report)):sha(p) for p in sorted(report.rglob('*')) if p.is_file() and p.name!='delivery-manifest.json'}
    work_files={str(p.relative_to(work)):sha(p) for p in sorted(work.rglob('*')) if p.is_file()}
    earlier={}
    for name in ('parameter-search-20260906','parameter-search-20260906-v2','parameter-search-20260906-v4'):
        folder=FORK/'local'/name
        earlier[name]={str(p.relative_to(folder)):sha(p) for p in sorted(folder.rglob('*')) if p.is_file()}
    source_files={str(p.relative_to(sourcework)):sha(p) for p in sorted(sourcework.rglob('*')) if p.is_file()}
    extra_code={str(p.relative_to(FORK)):sha(p) for p in sorted((FORK/'tools').glob('a_share_parameter_*.py'))}
    extra_code['tools/a_share_portfolio_parameter_report.py']=sha(FORK/'tools/a_share_portfolio_parameter_report.py')
    extra_code['tools/report_audit.py']=sha(FORK/'tools/report_audit.py')
    extra_code['tests/test_a_share_portfolio_parameter_search.py']=sha(FORK/'tests/test_a_share_portfolio_parameter_search.py')
    protected=read_json(report/'prior-delivery-integrity.json')
    output={'schema':'BerkshireParameterSearchDelivery.v1','created_at':datetime.now(timezone.utc).isoformat(),
        'status':'COMPLETE_DEVELOPMENT_COMPARISON','primary_settings':120,'primary_accounts':240,'extra_accounts':19,
        'report_files':report_files,'registered_work_artifacts':work_files,'source_amendment_artifacts':source_files,
        'preserved_earlier_attempt_artifacts':earlier,'registered_code_bindings':reg['code_bindings'],'additional_code':extra_code,
        'final_config_path':str(config_path.resolve()),'final_config_file_sha256':sha(config_path),
        'original_policy_unchanged':protected,'registration_sha256':digest(reg),
        'formal_purchase_enabled':False,'outcome_informed_development':True,'source_amendments':11,
        'note':'File checksums establish the delivered local versions, not future Alpha or universal provider accuracy. Earlier attempts and all their failures remain separate.'}
    atomic_write_json(report/'delivery-manifest.json',output)
    for path,h in read_json(report/'delivery-manifest.json')['report_files'].items():assert sha(report/path)==h,path
    print('SEALED',len(report_files),'report files',len(work_files),'work artifacts',len(source_files),'source artifacts',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);run(p.parse_args().config)
