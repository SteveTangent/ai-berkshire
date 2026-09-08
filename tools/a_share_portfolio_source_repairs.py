"""Apply only source-bound settlement facts; never change a candidate or raw price."""
from __future__ import annotations
import hashlib
import argparse
from pathlib import Path
import shutil

from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json, write_gzip_json

FORK=Path(__file__).resolve().parents[1]
WORK=FORK/'local/ten-session-portfolio-20260905'


def apply(config_name='a_share_portfolio_company_action_supplements.json', input_version='v2', output_version='v3'):
    config=read_json(FORK/'config'/config_name)
    original=WORK/'raw-outcomes.json.gz'
    data=read_gzip_json(original)
    assert data['payload_sha256']==config['expected_input_payload_sha256']
    for binding in config['source_files']:
        assert hashlib.sha256((FORK/binding['path']).read_bytes()).hexdigest()==binding['file_sha256']
    price_before=digest({s:{k:sec[k] for k in ('daily','stk_limit','suspend_d')} for s,sec in data['securities'].items()})
    audit=[]
    for record in config['records']:
        sec=data['securities'][record['ts_code']]
        rows=[r for r in sec['dividend'] if r['ex_date']==record['ex_date']]
        assert len(rows)==1 and digest(rows[0])==record['raw_row_sha256']
        proof=record['evidence']
        assert proof['raw_row_sha256']==digest(rows[0]) and proof['ts_code']==record['ts_code']
        assert not any(e['ex_date']==record['ex_date'] for e in sec.get('corporate_action_evidence',[]))
        sec.setdefault('corporate_action_evidence',[]).append(proof)
        audit.append({'ts_code':record['ts_code'],'ex_date':record['ex_date'],
                      'raw_row_sha256':record['raw_row_sha256'],'evidence_sha256':digest(proof)})
    assert price_before==digest({s:{k:sec[k] for k in ('daily','stk_limit','suspend_d')} for s,sec in data['securities'].items()})
    data['source_lineage'][f'portfolio_company_action_supplements_{output_version}']={
        'config_sha256':digest(config),'records':audit,'raw_prices_changed':False,'raw_dividend_rows_changed':False,
        'candidate_membership_changed':False,'source_repair_program_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    data['payload_sha256']=digest({k:v for k,v in data.items() if k!='payload_sha256'})
    archive=WORK/f'raw-outcomes-{input_version}-before-issuer-supplements.json.gz'
    output=WORK/f'raw-outcomes-{output_version}-with-issuer-supplements.json.gz'
    receipt=WORK/f'company-action-supplement-{output_version}-receipt.json'
    assert not archive.exists() and not output.exists() and not receipt.exists()
    shutil.copyfile(original,archive)
    write_gzip_json(output,data)
    shutil.copyfile(output,original)
    atomic_write_json(receipt,{'status':'SOURCE_FACTS_ATTACHED','input_sha256':config['expected_input_payload_sha256'],
                     'output_sha256':data['payload_sha256'],'audit':audit,'raw_prices_changed':False,'raw_dividend_rows_changed':False})
    print('Settlement evidence attached',len(audit),data['payload_sha256'],flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',default='a_share_portfolio_company_action_supplements.json')
    parser.add_argument('--input-version',default='v2')
    parser.add_argument('--output-version',default='v3')
    args=parser.parse_args()
    apply(args.config,args.input_version,args.output_version)
