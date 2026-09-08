"""Reuse an unchanged repaired raw input for a proven subset signal arm."""
import argparse
from datetime import datetime, timezone

from a_share_fusion_prepare import FORK, WORK, REPORT, CONFIG, sha
from a_share_portfolio_io import read_json, read_gzip_json, atomic_write_json, digest


def register(parent, version, arm, superset):
    pp = WORK / f'account-registration-{parent}.json'
    old = read_json(pp)
    assert old['config_sha256'] == sha(CONFIG)
    assert superset in old['arms'] and arm in read_json(CONFIG)['arms']
    for p, h in old['code_bindings'].items():
        assert sha(FORK / p) == h
    assert sha(FORK / old['data_path']) == old['data_file_sha256']
    fp = FORK / old['signal_path']
    assert sha(fp) == old['signal_file_sha256']
    frozen = read_gzip_json(fp)
    for p in frozen['periods']:
        assert arm in p['entries'] and superset in p['entries']
        assert set(p['entries'][arm]) <= set(p['entries'][superset]), (p['day'], arm, superset)
    new = {**old, 'registered_at': datetime.now(timezone.utc).isoformat(), 'arms': [arm],
           'parent_registration_sha256': sha(pp), 'source_reuse_proof': {
               'arm': arm, 'superset': superset, 'every_frozen_date_is_subset': True,
               'unchanged_raw_data_file': old['data_path'], 'unchanged_raw_data_sha256': old['data_file_sha256'],
               'use': 'Source-only extension for stress recovery; actual complete zero-delay parity against original main account remains mandatory.'}}
    new['code_bindings'] = {**old['code_bindings'], 'tools/a_share_fusion_stress_source.py': sha(__file__)}
    out = WORK / f'account-registration-{version}.json'
    assert not out.exists()
    atomic_write_json(out, new)
    atomic_write_json(REPORT / out.name, new)
    print('SUBSET SOURCE REGISTERED', arm, digest(new), flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    for name in ('parent', 'version', 'arm', 'superset'):
        p.add_argument('--' + name, required=True)
    a = p.parse_args()
    register(a.parent, a.version, a.arm, a.superset)
