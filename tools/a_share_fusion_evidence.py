"""Preserve public issuer documents and apply exact-hash settlement supplements."""
from copy import deepcopy
from datetime import datetime,timezone
from io import BytesIO
import json
from pathlib import Path
import sys

import requests
from pypdf import PdfReader

from a_share_fusion_prepare import FORK,WORK,REPORT,sha
from a_share_portfolio_io import read_json,read_gzip_json,write_gzip_json,atomic_write_json,digest


def fetch(url,name):
    assert Path(name).name==name
    out=WORK/'issuer-evidence'/name
    if not out.exists():
        response=requests.get(url,timeout=45,headers={'User-Agent':'Mozilla/5.0'},allow_redirects=True)
        response.raise_for_status();assert len(response.content)<30_000_000
        out.parent.mkdir(parents=True,exist_ok=True);out.write_bytes(response.content)
        atomic_write_json(out.with_suffix(out.suffix+'.receipt.json'),{'url':url,'final_url':response.url,
            'sha256':sha(out),'fetched_at':datetime.now(timezone.utc).isoformat(),'credentials_sent':False})
    if out.read_bytes().startswith(b'%PDF'):
        pages=[p.extract_text() for p in PdfReader(BytesIO(out.read_bytes())).pages]
        text='\n'.join(f'PAGE {i+1}\n{p}' for i,p in enumerate(pages))
        out.with_suffix('.txt').write_text(text)
        print(name,'pages',len(pages),'sha256',sha(out),flush=True)
        for i,p in enumerate(pages):
            for term in ('溢价','不扣税','不扣缴','1.3','权益','转增'):
                if term in p:
                    loc=p.find(term);print('PAGE',i+1,p[max(0,loc-100):loc+220].replace('\n',' '));break
    else:print(name,'bytes',out.stat().st_size,'sha256',sha(out),flush=True)


def apply_supplements(data):
    audit=[]
    for path in sorted((WORK/'issuer-supplements').glob('*.json')):
        config=read_json(path)
        for b in config['source_files']:assert sha(FORK/b['path'])==b['sha256']
        for record in config['records']:
            s=record['ts_code'];day=record['ex_date']
            if s not in data['securities']:continue
            sec=data['securities'][s];rows=[r for r in sec['dividend'] if r['ex_date']==day]
            assert len(rows)==1 and digest(rows[0])==record['before_row_sha256'],(s,day,'SUPPLEMENT_INPUT_MISMATCH')
            before=digest(rows[0]);rows[0].update(record.get('replace_fields',{}))
            evidence=record['evidence'];assert evidence['raw_row_sha256']==digest(rows[0])
            assert not any(e['ex_date']==day for e in sec.get('corporate_action_evidence',[]))
            sec.setdefault('corporate_action_evidence',[]).append(deepcopy(evidence))
            audit.append({'symbol':s,'ex_date':day,'before_row_sha256':before,'after_row_sha256':digest(rows[0]),
                'evidence_sha256':digest(evidence),'supplement_path':str(path.relative_to(FORK)),'supplement_sha256':sha(path)})
    data['source_lineage']['fusion_issuer_supplements']=audit
    return audit


if __name__=='__main__':
    assert sys.argv[1]=='fetch'
    fetch(sys.argv[2],sys.argv[3])
