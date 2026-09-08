"""Replay the existing 78-date public-rule signals without rewriting evidence.

This is a new reproduction audit at the current approved fork revision, not an
attempt to rerun the original clean-checkout registration. The original policy,
signal implementation, loader and selection artifacts must retain exact hashes.
Only neutral records in the existing read-only database are queried. No returns,
models or orders are calculated by this program.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

FORK = Path(__file__).resolve().parents[1]
ROOT = FORK.parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(FORK / 'tools')]
import run_upstream_berkshire_champion_learning_strict78 as original
from a_share_portfolio_io import atomic_write_json

OUT = ROOT / 'docs/evaluation/2026-09-06-berkshire-next-experiment-plan'


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    assert not (OUT / 'champion-reproduction.json').exists(), 'Preserve completed reproduction evidence'
    manifest_path = ROOT / original.DEFAULT_MANIFEST
    manifest = original._read_object(manifest_path)
    body = dict(manifest)
    expected = body.pop('manifest_sha256')
    assert original._sha256(body) == expected
    identity = manifest['identity']
    assert identity['upstream_url'] == 'https://github.com/xbtlin/ai-berkshire'
    assert identity['upstream_commit'] == '58d09b1c825f3531ae3eace7d1216560511520b2'
    origin = subprocess.check_output(['git', '-C', str(FORK), 'remote', 'get-url', 'origin'], text=True).strip()
    assert origin == 'git@github.com:SteveTangent/ai-berkshire.git'
    head = subprocess.check_output(['git', '-C', str(FORK), 'rev-parse', 'HEAD'], text=True).strip()
    for revision in (identity['upstream_commit'], identity['fork_implementation_commit']):
        subprocess.run(['git', '-C', str(FORK), 'merge-base', '--is-ancestor', revision, head], check=True)
    for field in ('selector_policy', 'selector_tool', 'experiment_runner'):
        original._bound(identity[field])
    source = original._source_selection(manifest)
    saved = original._selection(manifest)
    saved_by_date = {p['date']: p for p in saved['periods']}
    policy = original._read_object(original._bound(identity['selector_policy']))
    checks = []
    database = ROOT / manifest['source']['market_database']
    connection = sqlite3.connect(f'file:{database.resolve()}?mode=ro', uri=True)
    connection.row_factory = sqlite3.Row
    try:
        for p in source['periods']:
            reproduced = original._build_period(p, connection, policy)
            previous = saved_by_date[p['date']]
            actual_hash = original._sha256(reproduced)
            saved_hash = original._sha256(previous)
            assert actual_hash == saved_hash, ('REPRODUCTION_MISMATCH', p['date'], actual_hash, saved_hash)
            checks.append({
                'date': p['date'], 'status': 'PASS', 'period_sha256': actual_hash,
                'input_sha256': reproduced['champion']['market_input_sha256'],
                'output_sha256': reproduced['champion']['output_sha256'],
                'signals': {a['arm_id']: a['natural_signal_count'] for a in reproduced['champion']['arms']},
            })
            if len(checks) % 10 == 0:
                print('Reproduced', len(checks), 'of', len(source['periods']), 'dates', flush=True)
    except Exception as exc:
        atomic_write_json(OUT / 'champion-reproduction-failure.json', {
            'status': 'FAILED', 'error': str(exc), 'completed_checks': checks,
            'old_files_overwritten': False,
        })
        raise
    finally:
        connection.close()
    assert len(checks) == 78
    atomic_write_json(OUT / 'champion-reproduction.json', {
        'schema': 'ChampionPublicRuleReproductionAudit.v1',
        'created_at': datetime.now(timezone.utc).isoformat(), 'status': 'PASS',
        'fork_head': head, 'fork_origin': origin, 'upstream_identity': identity,
        'reproduction_code_sha256': original._file_sha256(Path(__file__)),
        'source_manifest_file_sha256': original._file_sha256(manifest_path),
        'old_selection_content_sha256': saved['content_sha256'],
        'old_selection_file_sha256': original._file_sha256(original._selection_path(manifest)),
        'call_path': ['read-only neutral SQLite OHLC/amount + frozen PIT source membership',
                      'original _build_period -> approved fork build_champion_learning_reconstruction',
                      'compare full period, market input and output hashes with original frozen selections'],
        'checks': checks, 'rule_date_pairs_reproduced': 234,
        'benchmark_and_prices_reused_without_economic_transformation': True,
        'models_called': 0, 'orders_placed': 0, 'returns_recomputed': False,
        'limits': 'Reproduces the project public-rule adaptations, not private champion systems or competition returns.',
    })
    print('PASS: all 78 dates / 234 rule-date pairs exactly match the original frozen signals', flush=True)


if __name__ == '__main__':
    run()
