"""Build a separate issuer-bound effective dataset; preserve original rows in receipts."""
import argparse
from copy import deepcopy
import hashlib
from pathlib import Path
from a_share_portfolio_io import atomic_write_json,digest,read_json,read_gzip_json,write_gzip_json
FORK=Path(__file__).resolve().parents[1]

def apply(spec_path):
    spec=read_json(spec_path);data=read_gzip_json(FORK/spec['input_path'])
    assert data['payload_sha256']==spec['input_payload_sha256'];before=deepcopy(data)
    output=FORK/spec['output_path'];receipt=FORK/spec['receipt_path']
    assert not output.exists() and not receipt.exists()
    for source in spec['source_files']:
        assert hashlib.sha256((FORK/source['path']).read_bytes()).hexdigest()==source['sha256']
    for record in spec['records']:
        sec=data['securities'][record['ts_code']]
        matches=[r for r in sec['dividend'] if digest(r)==record['raw_row_sha256']]
        assert len(matches)==1 and matches[0]['ex_date']==record['ex_date']
        if 'non_applicable_share_class_row_sha256' in record:
            excluded=record['non_applicable_share_class_row_sha256']
            reject=[r for r in sec['dividend'] if digest(r)==excluded]
            assert len(reject)==1 and reject[0]['ex_date']==record['ex_date'] and excluded!=record['raw_row_sha256']
            sec['dividend']=[r for r in sec['dividend'] if digest(r)!=excluded]
        if 'non_applicable_duplicate_row_sha256' in record:
            excluded=record['non_applicable_duplicate_row_sha256']
            reject=[r for r in sec['dividend'] if digest(r)==excluded]
            assert len(reject)==1 and reject[0]['cash_div_tax']=='0'
            assert {k:v for k,v in reject[0].items() if k!='cash_div_tax'}=={k:v for k,v in matches[0].items() if k!='cash_div_tax'}
            assert float(matches[0]['cash_div_tax'])>0 and record['source_reading']
            sec['dividend']=[r for r in sec['dividend'] if digest(r)!=excluded]
        if 'issuer_cash_replacement' in record:
            correction=record['issuer_cash_replacement']
            assert matches[0]['cash_div_tax']==correction['before']
            matches[0]['cash_div_tax']=correction['after']
        assert record['evidence']['raw_row_sha256']==digest(matches[0])
        assert not any(e['ex_date']==record['ex_date'] for e in sec.get('corporate_action_evidence',[]))
        sec.setdefault('corporate_action_evidence',[]).append(record['evidence'])
    restored=deepcopy(data)
    for record in spec['records']:
        sec=restored['securities'][record['ts_code']];old=before['securities'][record['ts_code']]
        sec['dividend']=old['dividend']
        if 'corporate_action_evidence' in old:sec['corporate_action_evidence']=old['corporate_action_evidence']
        else:sec.pop('corporate_action_evidence',None)
    assert restored==before
    rows_changed=any(any(k in r for k in ('issuer_cash_replacement','non_applicable_share_class_row_sha256','non_applicable_duplicate_row_sha256')) for r in spec['records'])
    data['source_lineage'][spec['amendment_id']]={'spec_sha256':digest(spec),'records':spec['records'],'source_files':spec['source_files'],
        'program_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),'prices_changed':False,'effective_dividend_rows_changed':rows_changed}
    data['payload_sha256']=digest({k:v for k,v in data.items() if k!='payload_sha256'})
    write_gzip_json(output,data)
    atomic_write_json(receipt,{'status':'SOURCE_FACTS_ATTACHED','input_payload_sha256':before['payload_sha256'],
        'output_payload_sha256':data['payload_sha256'],'output_file_sha256':hashlib.sha256(output.read_bytes()).hexdigest(),
        'source_files':spec['source_files'],'spec_sha256':digest(spec),'records':spec['records'],'prices_changed':False,'effective_dividend_rows_changed':rows_changed})
    print(data['payload_sha256'],flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('spec',type=Path);apply(p.parse_args().spec)
