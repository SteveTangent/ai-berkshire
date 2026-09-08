"""New source-bound registration for an adjudicated duplicate, originals retained."""
import argparse
from copy import deepcopy
from datetime import datetime,timezone

from a_share_fusion_prepare import FORK,WORK,REPORT,sha
from a_share_portfolio_io import read_json,read_gzip_json,atomic_write_json,write_gzip_json,digest


def adjudicate(data,repair):
    audit=[]
    for item in repair['records']:
        symbol,day=item['ts_code'],item['ex_date']
        if symbol not in data['securities']:continue
        sec=data['securities'][symbol];rows=[r for r in sec['dividend'] if r['ex_date']==day]
        actual=sorted(digest(r) for r in rows)
        assert actual==sorted(item['before_row_sha256s']),(symbol,day,'DUPLICATE_SOURCE_MISMATCH')
        excluded=[r for r in rows if digest(r) in item['exclude_row_sha256s']]
        assert len(excluded)==len(item['exclude_row_sha256s'])
        sec['dividend']=[r for r in sec['dividend'] if not (r['ex_date']==day and digest(r) in item['exclude_row_sha256s'])]
        kept=[r for r in sec['dividend'] if r['ex_date']==day];assert len(kept)==1
        proof=deepcopy(item['evidence']);assert proof['raw_row_sha256']==digest(kept[0])
        assert not any(e['ex_date']==day for e in sec.get('corporate_action_evidence',[]))
        sec.setdefault('corporate_action_evidence',[]).append(proof)
        audit.append({'symbol':symbol,'ex_date':day,'excluded_original_rows':excluded,
            'kept_row_sha256':digest(kept[0]),'adjudication_sha256':digest(item)})
    return audit


def register(parent,version,repair_path,arms):
    pp=WORK/f'account-registration-{parent}.json';old=read_json(pp)
    assert set(arms)<=set(old['arms'])
    for p,h in old['code_bindings'].items():assert sha(FORK/p)==h
    original=FORK/old['data_path'];assert sha(original)==old['data_file_sha256']
    data=read_gzip_json(original);assert digest({k:v for k,v in data.items() if k!='payload_sha256'})==data['payload_sha256']
    repair=read_json(repair_path)
    for b in repair['source_files']:assert sha(FORK/b['path'])==b['sha256']
    audit=adjudicate(data,repair);assert audit
    data.pop('payload_sha256');data['source_lineage']['duplicate_adjudications']={
        'parent_file_sha256':sha(original),'repair_path':str(repair_path.relative_to(FORK)),
        'repair_sha256':sha(repair_path),'records':audit}
    data['payload_sha256']=digest(data)
    out=WORK/f'raw-accounts-{version}.json.gz';rp=WORK/f'account-registration-{version}.json'
    assert not out.exists() and not rp.exists();write_gzip_json(out,data)
    reg={**old,'registered_at':datetime.now(timezone.utc).isoformat(),'arms':arms,
        'parent_registration_sha256':sha(pp),'data_path':str(out.relative_to(FORK)),
        'data_file_sha256':sha(out),'raw_payload_sha256':data['payload_sha256'],
        'adjudication':data['source_lineage']['duplicate_adjudications']}
    reg['code_bindings']={**old['code_bindings'],'tools/a_share_fusion_repair_batch.py':sha(__file__)}
    atomic_write_json(rp,reg);atomic_write_json(REPORT/rp.name,reg)
    print('ADJUDICATED SOURCE REGISTERED',version,len(audit),digest(reg),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--parent',required=True);p.add_argument('--version',required=True)
    p.add_argument('--repair',required=True);p.add_argument('--arms',required=True);a=p.parse_args()
    register(a.parent,a.version,FORK/a.repair,a.arms.split(','))
