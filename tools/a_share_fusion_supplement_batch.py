"""Append one verified settlement supplement to a new immutable account input."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone

from a_share_fusion_prepare import FORK, WORK, REPORT, sha
from a_share_portfolio_io import read_json, read_gzip_json, atomic_write_json, write_gzip_json, digest


def register(parent, version, repair_path, arms):
    pp = WORK / f'account-registration-{parent}.json'
    old = read_json(pp)
    assert set(arms) <= set(old['arms'])
    for p, h in old['code_bindings'].items():
        assert sha(FORK / p) == h
    original = FORK / old['data_path']
    assert sha(original) == old['data_file_sha256']
    data = read_gzip_json(original)
    assert digest({k: v for k, v in data.items() if k != 'payload_sha256'}) == data['payload_sha256']
    repair = read_json(repair_path)
    for b in repair['source_files']:
        assert sha(FORK / b['path']) == b['sha256']
    audit = []
    for item in repair['records']:
        s, day = item['ts_code'], item['ex_date']
        if s not in data['securities']:
            continue
        sec = data['securities'][s]
        rows = [r for r in sec['dividend'] if r['ex_date'] == day]
        assert len(rows) == 1 and digest(rows[0]) == item['before_row_sha256']
        before = digest(rows[0])
        rows[0].update(item.get('replace_fields', {}))
        proof = deepcopy(item['evidence'])
        assert proof['raw_row_sha256'] == digest(rows[0])
        assert not any(e['ex_date'] == day for e in sec.get('corporate_action_evidence', []))
        sec.setdefault('corporate_action_evidence', []).append(proof)
        audit.append({'symbol': s, 'ex_date': day, 'before_row_sha256': before,
                      'after_row_sha256': digest(rows[0]), 'evidence_sha256': digest(proof)})
    assert audit
    binding = {'parent_file_sha256': sha(original), 'repair_path': str(repair_path.relative_to(FORK)),
               'repair_sha256': sha(repair_path), 'records': audit}
    data['source_lineage'].setdefault('incremental_issuer_supplements', []).append(binding)
    data.pop('payload_sha256')
    data['payload_sha256'] = digest(data)
    out = WORK / f'raw-accounts-{version}.json.gz'
    rp = WORK / f'account-registration-{version}.json'
    assert not out.exists() and not rp.exists()
    write_gzip_json(out, data)
    reg = {**old, 'registered_at': datetime.now(timezone.utc).isoformat(), 'arms': arms,
           'parent_registration_sha256': sha(pp), 'data_path': str(out.relative_to(FORK)),
           'data_file_sha256': sha(out), 'raw_payload_sha256': data['payload_sha256'],
           'incremental_supplement': binding}
    reg['code_bindings'] = {**old['code_bindings'], 'tools/a_share_fusion_supplement_batch.py': sha(__file__)}
    atomic_write_json(rp, reg)
    atomic_write_json(REPORT / rp.name, reg)
    print('SUPPLEMENTED SOURCE REGISTERED', version, len(audit), digest(reg), flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--parent', required=True)
    p.add_argument('--version', required=True)
    p.add_argument('--repair', required=True)
    p.add_argument('--arms', required=True)
    a = p.parse_args()
    register(a.parent, a.version, FORK / a.repair, a.arms.split(','))
