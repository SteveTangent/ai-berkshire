"""Independently verify new risk arithmetic and link an authorized doc amendment."""
from datetime import datetime, timezone
from decimal import Decimal
import math
import re
import statistics
import subprocess

from a_share_portfolio_io import read_json, read_gzip_json, atomic_write_json
from a_share_portfolio_parameter_search import raw_input, paths
from a_share_portfolio_validation_diagnostics import OUT, FORK, ROOT, CONFIG, sha
from report_audit import extract_data_points, render_verdict


def run():
    work, old = paths(read_json(CONFIG))
    protocol = read_json(OUT / 'protocol.json')
    original = read_json(OUT / 'original/delivery-manifest.json')
    assert sha(old / 'delivery-manifest.json') == protocol['original_manifest_sha256']
    assert sha(OUT / 'original/delivery-manifest.json') == protocol['original_manifest_sha256']
    for rel, expected in original['report_files'].items():
        p = OUT / 'original/NEXT_STEPS.md' if rel == 'NEXT_STEPS.md' else old / rel
        assert sha(p) == expected, p
    for rel, expected in original['registered_work_artifacts'].items():
        assert sha(work / rel) == expected, rel
    for rel, expected in {**original['registered_code_bindings'], **original['additional_code']}.items():
        assert sha(FORK / rel) == expected, rel
    for rel, expected in protocol['protected_files'].items():
        assert sha(ROOT / rel) == expected, rel
    for rel, expected in original['source_amendment_artifacts'].items():
        assert sha(FORK / 'local/parameter-search-source-amendment-20260906' / rel) == expected, rel

    raw, _ = raw_input(read_json(CONFIG))
    data = read_gzip_json(raw)
    bm = {r['trade_date']: Decimal(str(r['close'])) for r in data['benchmark_daily']}
    del data
    metrics = read_json(OUT / 'metrics.json')['accounts']
    assert len(metrics) == len({m['account'] for m in metrics}) == 259
    checks = []
    for m in metrics:
        p = ROOT / m['source_path']
        assert sha(p) == m['source_file_sha256']
        daily = read_gzip_json(p)['daily']
        v = [Decimal(r['equity']) for r in daily]
        r = [float((b - a) / a) for a, b in zip(v, v[1:])]
        bv = [bm[a['day']] for a in daily]
        br = [float((b - a) / a) for a, b in zip(bv, bv[1:])]
        mean, sd = statistics.mean(r), statistics.stdev(r)
        active = [a - b for a, b in zip(r, br)]
        test = {
            'sharpe_rf0': math.sqrt(252) * mean / sd,
            'sharpe_assumed_rf2pct': math.sqrt(252) * (mean - (1.02 ** (1 / 252) - 1)) / sd,
            'annualized_volatility': math.sqrt(252) * sd,
            'sortino_target0': math.sqrt(252) * mean / math.sqrt(math.fsum(min(x, 0) ** 2 for x in r) / len(r)),
            'information_ratio_vs_price': math.sqrt(252) * statistics.mean(active) / statistics.stdev(active),
            'annualized_tracking_error_vs_price': math.sqrt(252) * statistics.stdev(active),
            'beta_vs_price': statistics.covariance(r, br) / statistics.variance(br),
        }
        for field, value in test.items():
            assert abs(value - m[field]) < 1e-10, (m['account'], field, value, m[field])
        peak = v[0]
        drawdown = Decimal(0)
        for value in v:
            peak = max(peak, value)
            drawdown = min(drawdown, value / peak - 1)
        elapsed = (datetime.strptime(daily[-1]['day'], '%Y%m%d') - datetime.strptime(daily[0]['day'], '%Y%m%d')).days
        cagr = float(v[-1] / v[0]) ** (365.25 / elapsed) - 1
        assert abs(cagr / abs(float(drawdown)) - m['calmar']) < 1e-10
        checks.append({'account': m['account'], 'status': 'PASS', 'risk_metrics_verified': 8})
    atomic_write_json(OUT / 'independent-risk-metrics-verification.json', {
        'status': 'PASS', 'method': 'Decimal NAV differences, Python statistics and math; does not call metrics()',
        'tolerance': 1e-10, 'checks': checks,
    })

    sources = read_json(OUT / 'report-numeric-sources.json')
    points = extract_data_points((OUT / 'REVIEW.md').read_text())
    financial, metadata = [], []
    for point in points:
        if point['label'] in sources:
            s = sources[point['label']]
            assert point['reported_value'] == s['published_value'], point
            financial.append({**point, 'fetched_value': s['published_value'],
                              'unrounded_source_value': s['unrounded_value'], 'fetched_source': s['source']})
        else:
            assert point['label'] == '实用性 · 对应行动' and point['reported_value'] == 10
            metadata.append({**point, 'classification': 'Top10 product capacity, not measured performance'})
    assert len(financial) == len(sources) == 81
    verdict = render_verdict(financial, report_name=str(OUT / 'REVIEW.md'))
    assert verdict['verdict'] == 'PASS'
    atomic_write_json(OUT / 'report-audit.json', {
        **verdict, 'financial_facts_checked': len(financial), 'metadata_checked': metadata,
        'report_sha256': sha(OUT / 'REVIEW.md'), 'financial_points': financial,
        'limitations': 'Internal arithmetic and report consistency; not independent broker certification or proof of Alpha.',
    })

    scripts = [FORK / 'tools' / f'a_share_portfolio_validation_{s}.py' for s in ('diagnostics', 'report', 'audit')]
    scripts.append(FORK / 'tests/test_a_share_portfolio_validation_diagnostics.py')
    manifest = {
        'schema': 'BerkshireAuthorizedDocumentAmendment.v1', 'created_at': datetime.now(timezone.utc).isoformat(),
        'status': 'COMPLETE_POSTHOC_DIAGNOSTICS_AND_UPDATED_PLAN',
        'authorization': 'User explicitly requested adding stationarity, overfitting, robustness, stress, mean reversion, trend and Sharpe to NEXT_STEPS.md.',
        'original_manifest_sha256': protocol['original_manifest_sha256'],
        'amended_file': str((old / 'NEXT_STEPS.md').relative_to(ROOT)),
        'before_sha256': protocol['old_next_steps_sha256'], 'after_sha256': sha(old / 'NEXT_STEPS.md'),
        'original_report_files_preserved_or_snapshotted': len(original['report_files']),
        'original_work_artifacts_unchanged': len(original['registered_work_artifacts']),
        'original_source_amendment_artifacts_unchanged': len(original['source_amendment_artifacts']),
        'protected_files_unchanged': protocol['protected_files'],
        'fork_head': subprocess.check_output(['git', '-C', str(FORK), 'rev-parse', 'HEAD'], text=True).strip(),
        'fork_origin': subprocess.check_output(['git', '-C', str(FORK), 'remote', 'get-url', 'origin'], text=True).strip(),
        'pinned_upstream': read_json(old / 'identity-verification.json'),
        'additional_code_sha256': {str(p.relative_to(ROOT)): sha(p) for p in scripts},
        'account_returns_changed': False, 'selection_changed': False, 'formal_purchase_enabled': False,
        'model_calls': 0, 'real_orders': 0,
    }
    atomic_write_json(OUT / 'amendment-manifest.json', manifest)
    links = []
    for doc in [OUT / 'REVIEW.md', old / 'NEXT_STEPS.md']:
        for target in re.findall(r'\]\(([^)]+)\)', doc.read_text()):
            if target.startswith(('http://', 'https://', '#')):
                continue
            target = target.split('#')[0].strip('<>')
            resolved = (doc.parent / target).resolve()
            assert resolved.exists(), (doc, target)
            links.append({'document': str(doc.relative_to(ROOT)), 'target': target, 'status': 'PASS'})
    atomic_write_json(OUT / 'link-verification.json', links)
    manifest['supplement_files'] = {str(p.relative_to(OUT)): sha(p) for p in sorted(OUT.rglob('*'))
                                    if p.is_file() and p.name != 'amendment-manifest.json'}
    atomic_write_json(OUT / 'amendment-manifest.json', manifest)
    print('PASS: 259 independent risk calculations, 81 report facts, original evidence preserved,', len(links), 'local links')


if __name__ == '__main__':
    run()
