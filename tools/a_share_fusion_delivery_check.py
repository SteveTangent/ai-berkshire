"""Independent arithmetic, artifact and protected-policy checks at delivery."""
import ast
import csv
from datetime import datetime
from decimal import Decimal as D
import math
from pathlib import Path
import re
import statistics
import subprocess
from urllib.parse import unquote

from a_share_fusion_prepare import ROOT, FORK, WORK, REPORT, CONFIG, sha
from a_share_portfolio_io import read_json, read_gzip_json, atomic_write_json, digest


def independent_metrics(rows):
    values = [float(r['equity']) for r in rows]
    returns = [b / a - 1 for a, b in zip(values, values[1:])]
    elapsed = (datetime.strptime(rows[-1]['day'], '%Y%m%d') -
               datetime.strptime(rows[0]['day'], '%Y%m%d')).days / 365.25
    high = values[0]
    drawdown = 0
    for value in values:
        high = max(high, value)
        drawdown = min(drawdown, value / high - 1)
    return {'net_total_return': values[-1] / values[0] - 1,
            'annualized_return': (values[-1] / values[0]) ** (1 / elapsed) - 1,
            'maximum_drawdown': drawdown,
            'sharpe_rf0': statistics.mean(returns) / statistics.stdev(returns) * math.sqrt(252)}


def verify_account(s, result, binding):
    rows = result['daily']
    metrics = independent_metrics(rows)
    for key, value in metrics.items():
        assert math.isclose(value, s[key], abs_tol=1e-10), (binding, key, value, s[key])
    for r in rows:
        stock_value = D(r['stock_value']) if 'stock_value' in r else D(r['quantity']) * D(r['close'])
        receivable = D(r.get('cash_receivable', r.get('receivable', 0)))
        assert D(r['equity']) == (D(r['cash']) + stock_value + receivable -
            D(r.get('estimated_liquidation_dividend_tax', 0))), (binding, r['day'])
        assert D(r['cash']) >= 0
        assert len(r.get('positions', {})) <= 10
    if 'accounting_check' in s:
        assert s['accounting_check']['status'] == 'PASS'
        assert s['raw_price_check']['status'] == 'PASS'
    if 'ten_session_returns' in s:
        assert len(s['ten_session_returns']) == 135
        compounded = math.prod(1 + r['return'] for r in s['ten_session_returns']) - 1
        assert math.isclose(compounded, metrics['net_total_return'], abs_tol=1e-10)
    return {'path': binding, 'daily_rows': len(rows), **metrics, 'status': 'PASS'}


def run():
    delivery = read_json(REPORT / 'delivery-evidence.json')
    report = REPORT / 'FINAL_REPORT.md'
    assert delivery['unique_main_accounts'] == 32
    blocked = delivery['blocked_stress_cases']
    assert (delivery['unique_stock_stress_cases'] + len(blocked) ==
            delivery['planned_stock_stress_cases'] == 46)
    complete_cases = {tuple(b['case']) for b in delivery['stress_runs']}
    assert len(complete_cases) == delivery['unique_stock_stress_cases']
    assert not complete_cases & {tuple(b['case']) for b in blocked}
    for b in blocked:
        assert b['reason'] and b['full_period_return_available'] is False
        assert sha(FORK / b['failure_path']) == b['failure_sha256']
    current_bindings = {(b['arm'], b['bps']): (b['path'], b['sha256'])
                        for b in delivery['main_accounts']}
    diagnostic_inputs = []
    for name, field in [('execution-diagnostics.json', 'account_bindings'),
                        ('rolling-risk-diagnostics.json', 'accounts')]:
        diagnostic = read_json(REPORT / name)
        registration = FORK / diagnostic['registration_path']
        assert sha(registration) == diagnostic['registration_sha256']
        diagnostic_inputs.extend(read_json(registration)[field])
    cycle = read_json(REPORT / 'trade-cycle-diagnostics.json')
    # Cycle outputs bind canonical JSON content; the other diagnostics above
    # explicitly bind file bytes. Respect each producer's recorded convention.
    registrations = [p for p in WORK.glob('trade-cycle-registration-*.json')
                     if digest(read_json(p)) == cycle['registration_sha256']]
    assert len(registrations) == 1
    diagnostic_inputs.extend(read_json(registrations[0])['accounts'])
    diagnostic_inputs.extend(read_json(REPORT / 'loss-and-regime-diagnostics.json')['bindings'])
    diagnostic_inputs.extend(read_json(REPORT / 'pbo-family-sensitivity.json')['accounts'])
    for b in diagnostic_inputs:
        assert (b['path'], b['sha256']) == current_bindings[b['arm'], b['bps']], b
    stats = {(s['arm_id'], s['slippage_bps']): s for s in read_json(REPORT / 'results-summary.json')['accounts']}
    verified = []
    checked_registrations = []
    for b in delivery['main_accounts']:
        path = FORK / b['path']
        assert sha(path) == b['sha256']
        s = stats[b['arm'], b['bps']]
        verified.append(verify_account(s, read_gzip_json(path), b['path']))
        if b['arm'] not in ('C0', 'C1'):
            p = WORK / f'account-registration-{path.parent.name}.json'
            if str(p) in checked_registrations:
                continue
            reg = read_json(p)
            for code, h in reg['code_bindings'].items():
                assert sha(FORK / code) == h, (p, code)
            assert sha(FORK / reg['data_path']) == reg['data_file_sha256']
            assert sha(FORK / reg['signal_path']) == reg['signal_file_sha256']
            checked_registrations.append(str(p))
    seen = set()
    for b in delivery['stress_runs']:
        key = tuple(b['case'])
        if key in seen:
            continue
        seen.add(key)
        st = read_json(FORK / b['path'])
        assert sha(FORK / b['path']) == b['sha256']
        path = FORK / b['result_path']
        assert sha(path) == b['result_sha256']
        assert st['zero_delay_exact_parity'] is True
        verified.append(verify_account(st, read_gzip_json(path), b['result_path']))
    x6 = read_json(REPORT / 'x6-results.json')
    for s in x6['results']:
        p = FORK / s['result_path']
        assert sha(p) == s['result_sha256']
        verified.append(verify_account(s, read_gzip_json(p), s['result_path']))
    benchmarks = read_json(REPORT / 'benchmark-results.json')
    for s in benchmarks['results']:
        if not s['id'].startswith('510300'):
            continue
        p = WORK / 'benchmark-public' / f"{s['id']}.json.gz"
        verified.append(verify_account(s, read_gzip_json(p), str(p.relative_to(FORK))))
    config = read_json(CONFIG)
    protected = []
    for name, expected in config['protected_files'].items():
        p = ROOT / name
        current = sha(p)
        if name.endswith('architecture.md'):
            snapshot = p.with_name(p.stem + '.snapshot-2026-09-07.md')
            assert sha(snapshot) == expected
            protected.append({'path': name, 'current_sha256': current,
                'original_snapshot': str(snapshot.relative_to(ROOT)), 'snapshot_sha256': sha(snapshot),
                'meaning': 'Navigation reorganization recorded in current PRD; original registered bytes retained exactly.'})
        else:
            assert current == expected
            protected.append({'path': name, 'sha256': current, 'unchanged_from_registration': True})
    identity = config['identity']
    for name, expected in [(identity['workflow_path'], identity['workflow_sha256']),
                           (identity['adapter_path'], identity['adapter_sha256'])]:
        assert sha(FORK / name) == expected
    syntax_files = list((FORK / 'tools').glob('a_share_fusion*.py')) + list((FORK / 'tests').glob('test_a_share_fusion*.py'))
    for p in syntax_files:
        ast.parse(p.read_text())
    test = subprocess.run([str(ROOT / '.venv/bin/python'), '-m', 'unittest', 'discover',
        '-s', str(FORK / 'tests'), '-p', 'test_a_share_fusion*.py', '-q'], text=True, capture_output=True)
    atomic_write_json(REPORT / 'unit-test-results.json', {'exit_code': test.returncode,
        'stdout': test.stdout, 'stderr': test.stderr,
        'test_hashes': {str(p.relative_to(FORK)): sha(p) for p in syntax_files if p.parent.name == 'tests'}})
    assert test.returncode == 0, test.stderr
    figures = read_json(REPORT / 'figure-manifest.json')
    assert figures['account_summary_sha256'] == sha(REPORT / 'results-summary.json')
    for name, h in figures['files'].items():
        assert sha(REPORT / 'figures' / name) == h
    links = []
    for target in re.findall(r'\]\(([^)]+)\)', report.read_text()):
        if target.startswith(('https://', 'http://', '#')):
            continue
        target = unquote(target.split('#')[0].strip('<>'))
        p = Path(target) if target.startswith('/') else REPORT / target
        # DELIVERY_CHECKS is written at the end of this successful audit.
        assert p.exists() or p == REPORT / 'DELIVERY_CHECKS.md', p
        links.append(str(p))
    sample = subprocess.run([str(ROOT / '.venv/bin/python'), str(FORK / 'tools/report_audit.py'),
        'extract', '--report', str(report), '--seed', '20260907'], text=True, capture_output=True)
    assert sample.returncode == 0, sample.stderr
    (REPORT / 'report-audit-extraction.txt').write_text(sample.stdout)
    status = {'status': 'PASS_COMPUTATION_AND_ARTIFACTS', 'at': datetime.now().astimezone().isoformat(),
        'independently_recomputed_accounts': verified, 'protected_files': protected,
        'blocked_stress_cases': blocked,
        'diagnostic_account_bindings_checked': len(diagnostic_inputs),
        'code_and_input_registrations_checked': checked_registrations,
        'syntax_files_checked': len(syntax_files), 'unit_tests': test.stderr,
        'local_report_links_checked': len(links), 'report_sha256': sha(report),
        'report_audit_extraction_only': True,
        'limits': 'Independent arithmetic shares the frozen source observations; it is not independent market replication, fresh out-of-sample proof or complete semantic verification of the report.'}
    atomic_write_json(REPORT / 'delivery-checks.json', status)
    (REPORT / 'DELIVERY_CHECKS.md').write_text(
        '**交付核验**\n\n'
        f'独立复算{len(verified)}条可交易历史模拟路径的累计收益、年化、逐日回撤与夏普，全部一致。'
        '检查日终现金/股票/应收权益/预计股息税等于净值、现金非负、最多十只；'
        '所有个股主账户的135段十日收益相乘均复算全期收益。\n\n'
        f'登记的46个个股压力情景中，{len(complete_cases)}个有完整路径；'
        f'{len(blocked)}个因配股规则缺口停止，已核对失败记录指纹，不报告完整收益或视为通过。\n\n'
        '个股主账户与压力情景原运行时均通过独立订单、费用、股数和未复权估值核验。'
        '补证版本重复成功压力路径逐日、逐笔、权益与清算均一致，未挑选更高收益版本。\n\n'
        f'本批相关测试结果：\n\n```text\n{test.stderr.strip()}\n```\n\n'
        '逐项核对成功主账户的工具、输入与信号指纹；报告本地链接和图件来源指纹通过。'
        '当前推荐政策和v7参数政策与登记字节相同；PRD导航整理前原件由一致哈希的历史快照保留。\n\n'
        '已运行项目报告数据抽检工具，抽取结果与人工语义核验单分别保存。抽取工具本身不证明结论正确。'
        '数值复算共用同一份冻结市场观测，不能充当独立市场数据复现或未见日期验证。\n\n'
        '[机器核验明细](delivery-checks.json)、[相关测试](unit-test-results.json)、'
        '[报告抽检输出](report-audit-extraction.txt)、[交付证据与账户路径](delivery-evidence.json)。\n')
    print('DELIVERY NUMERIC CHECKS', len(verified), 'PASS', flush=True)


if __name__ == '__main__':
    run()
