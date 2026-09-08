"""Isolated replay of failed accounts after issuer-backed source adjudication."""
from datetime import datetime,timezone
import argparse
import shutil
from a_share_coverage_prepare import WORK,REPORT,FORK,sha
from a_share_portfolio_io import read_json,read_gzip_json,atomic_write_json,write_gzip_json,digest
import a_share_coverage_run as runner


def folder(version):return WORK if version=='v1' else WORK/f'source-repair-{version}'


def adjudicate(data,repair):
    changes=[]
    for record in repair['records']:
        symbol=record['ts_code'];day=record['ex_date'];sec=data['securities'][symbol]
        rows=[r for r in sec['dividend'] if r['ex_date']==day]
        assert sorted(digest(r) for r in rows)==sorted(record['before_row_sha256s'])
        excluded=[r for r in rows if digest(r) in record['exclude_row_sha256s']]
        kept=[r for r in rows if digest(r) not in record['exclude_row_sha256s']]
        assert len(kept)==1 and len(excluded)==len(record['exclude_row_sha256s'])
        proof=record['evidence'];assert digest(kept[0])==proof['raw_row_sha256']
        existing=[e for e in sec.get('corporate_action_evidence',[]) if e['ex_date']==day]
        assert len(existing)<=1
        if existing:
            # Prior issuer proof is retained when economic fields agree. A new
            # duplicate-cleaning receipt cannot replace valid old evidence.
            for k in ['raw_row_sha256','cash_div_tax','stk_div','stk_bo_rate','stk_co_rate','reference_cash_div_tax','reference_stk_div']:
                if k in proof and k in existing[0]:
                    if k=='raw_row_sha256':assert proof[k]==existing[0][k]
                    else:assert runner.P.D(proof[k])==runner.P.D(existing[0][k]),(symbol,k,'ISSUER_CONFLICT')
        else:sec.setdefault('corporate_action_evidence',[]).append(proof)
        sec['dividend']=[r for r in sec['dividend'] if not (r['ex_date']==day and digest(r) in record['exclude_row_sha256s'])]
        changes.append(dict(symbol=symbol,ex_date=day,excluded_original_rows=excluded,kept_sha256=digest(kept[0]),
            existing_proof_retained=bool(existing),repair_record_sha256=digest(record)))
    return changes


def register(parent,version,repair):
    olddir=folder(parent);newdir=folder(version);assert not newdir.exists()
    old=read_json(olddir/'account-registration.json');path=olddir/'raw-inputs.json.gz'
    assert sha(path)==old['raw_file_sha256']
    data=read_gzip_json(path);assert data['payload_sha256']==old['raw_payload_sha256']==digest({k:v for k,v in data.items() if k!='payload_sha256'})
    fact=read_json(repair)
    for b in fact['source_files']:assert sha(FORK/b['path'])==b['sha256']
    changes=adjudicate(data,fact);assert changes
    data.pop('payload_sha256');data['source_lineage']['coverage_repair']=dict(parent_raw_sha256=sha(path),repair_path=str(repair.relative_to(FORK)),repair_sha256=sha(repair),changes=changes)
    data['payload_sha256']=digest(data);write_gzip_json(newdir/'raw-inputs.json.gz',data)
    shutil.copyfile(WORK/'signals.json.gz',newdir/'signals.json.gz')
    failed=sorted({read_json(p)['arm_id'] for p in (olddir/'failures').glob('*.json')})
    failed=[a for a in failed if not (olddir/'results'/f'{a}-10bps-statistics.json').exists()]
    reg={**old,'registered_at':datetime.now(timezone.utc).isoformat(),'parent_registration_sha256':sha(olddir/'account-registration.json'),
         'raw_file_sha256':sha(newdir/'raw-inputs.json.gz'),'raw_payload_sha256':data['payload_sha256'],
         'repair_binding':dict(path=str(repair.relative_to(FORK)),sha256=sha(repair)),
         'only_failed_arms':failed,'code_bindings':{**old['code_bindings'],str(FORK.joinpath('tools/a_share_coverage_repair.py').relative_to(FORK)):sha(__file__)}}
    atomic_write_json(newdir/'account-registration.json',reg)
    atomic_write_json(REPORT/f'source-repair-{version}-registration.json',reg)
    print('REPAIR REGISTERED',version,len(failed),'failed accounts',flush=True)


def run(version):
    base=folder(version);reg=read_json(base/'account-registration.json')
    p=FORK/reg['repair_binding']['path'];assert sha(p)==reg['repair_binding']['sha256']
    for b in read_json(p)['source_files']:assert sha(FORK/b['path'])==b['sha256']
    # Only filesystem output/input roots are rebound in this fresh process.
    # Policy, signals, sizing, fees and the original simulation code stay fixed.
    runner.WORK=base;runner.REPORT=REPORT/f'source-repair-{version}'
    runner.run(reg['only_failed_arms'])
    stats=[]
    for p in sorted(WORK.glob('source-repair-*/results/*statistics.json')):
        stats.append(dict(path=str(p.relative_to(FORK)),sha256=sha(p)))
    atomic_write_json(REPORT/'repair-completions.json',dict(statistics=stats,selection='All successful source-only repairs; no complete old account is replaced by performance selection.'))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['register','run']);p.add_argument('--parent',default='v1');p.add_argument('--version',required=True);p.add_argument('--repair');a=p.parse_args()
    register(a.parent,a.version,FORK/a.repair) if a.stage=='register' else run(a.version)
