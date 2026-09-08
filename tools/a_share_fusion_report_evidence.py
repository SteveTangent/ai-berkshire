"""Bind final report assessments to completed paths and explicit incomplete cases."""
from datetime import datetime, timezone
from itertools import combinations

import numpy as np

from a_share_fusion_analysis import load_accounts
from a_share_fusion_prepare import FORK, WORK, REPORT, sha
from a_share_fusion_report import ORDER, stress_results
from a_share_portfolio_io import read_json, atomic_write_json


def run():
    accounts, summaries, bindings = load_accounts()
    completed, stress_bindings = stress_results()
    expected = {(a, b, d) for a in ORDER for b, d in [(20, 0), (10, 1), (10, 2)]
                if a != 'C0' or d == 0}
    failed = []
    for p in sorted((WORK / 'stress-failures/av-reference-v4').glob('*.json')):
        failure = read_json(p)
        case = (failure['arm_id'], failure['bps'], failure['extra_sessions'])
        assert failure['status'] == 'BLOCKED'
        assert 'UNEXPLAINED_REFERENCE_PRICE_CHANGE' in failure['reason']
        assert case not in completed
        failed.append({'case': list(case), 'status': 'BLOCKED_POLICY_AND_EVENT_VALIDATION',
            'reason': failure['reason'], 'full_period_return_available': False,
            'failure_path': str(p.relative_to(FORK)), 'failure_sha256': sha(p),
            'next_requirement': 'Explicit rights subscription/lapse policy; validated event and reference price.'})
    assert set(completed) | {tuple(f['case']) for f in failed} == expected
    assert len(failed) == len({tuple(f['case']) for f in failed})
    atomic_write_json(REPORT / 'final-stress-readiness.json', {
        'status': 'PARTIAL_WITH_EXPLICIT_POLICY_GATES' if failed else 'COMPLETE',
        'created_at': datetime.now(timezone.utc).isoformat(),
        'script_sha256': sha(__file__), 'planned_cases': len(expected),
        'unique_complete_cases': len(completed), 'blocked': failed,
        'successful_run_bindings': stress_bindings,
        'policy_decision_path': 'RIGHTS_ISSUE_DECISION.md',
        'partial_paths_used_as_full_returns': False})

    pbo_file = REPORT / 'pbo-family-sensitivity.json'
    old = pbo_file.read_bytes() if pbo_file.exists() else None
    if old is not None:
        archive = WORK / f'pbo-family-sensitivity-before-final-{sha(pbo_file)}.json'
        if not archive.exists():
            archive.write_bytes(old)
    arms = sorted(a for a, b in accounts if b == 10 and
                  a not in ('C0', 'C1', 'C1_Q_MATCH', 'X4_MATCHED_INDUSTRY', 'X4_MATCHED_BREADTH'))
    returns = {}
    for a in arms:
        nav = np.array([float(r['equity']) for r in accounts[a, 10]['daily']])
        returns[a] = nav / np.r_[100000., nav[:-1]] - 1
    analyses = []
    for family in [[a for a in arms if a not in ('AV0', 'AV1')], arms]:
        matrix = np.column_stack([returns[a] for a in family])
        folds = np.array_split(np.arange(len(matrix)), 8)
        ranks = []
        for train in combinations(range(8), 4):
            tr = np.concatenate([folds[i] for i in train])
            te = np.concatenate([folds[i] for i in range(8) if i not in train])
            selected = int(np.argmax(matrix[tr].mean(axis=0)))
            values = matrix[te].mean(axis=0)
            ranks.append(float((np.sum(values < values[selected]) +
                                .5 * np.sum(values == values[selected])) / len(family)))
        analyses.append({'arms': family, 'pbo': float(np.mean(np.array(ranks) <= .5)),
                         'combinations': len(ranks)})
    assert analyses[-1]['pbo'] == read_json(REPORT / 'overfitting-diagnostics.json')['current_family_pbo']
    atomic_write_json(pbo_file, {'status': 'DESCRIPTIVE_FAMILY_SENSITIVITY',
        'script_sha256': sha(__file__), 'accounts': bindings, 'analyses': analyses,
        'same_fixed_paths': True,
        'warning': 'Adding poor alternatives can improve relative test rank without changing any strategy path. This is not an improvement in independent validation.'})

    av0, av1 = summaries['AV0', 10], summaries['AV1', 10]
    paired = read_json(REPORT / 'paired-inference.json')
    comparisons = {r['id']: r for r in paired['complete'] if r['block_sessions'] == 30}
    comparison = comparisons['AV1_vs_AV0']
    assert av0['net_total_return'] < 0 and av1['net_total_return'] < 0
    assert comparison['ci95_lower'] < 0 < comparison['ci95_upper']
    assert all(comparisons[f'{a}_vs_C1']['ci95_upper'] < 0 and
               comparisons[f'{a}_vs_C1']['p_holm_24'] < .05 for a in ['AV0', 'AV1'])
    atomic_write_json(WORK / 'final-av-assessment.json', {
        'AV0_main_sha256': av0['result_file_sha256'],
        'AV1_main_sha256': av1['result_file_sha256'],
        'paired_inference_sha256': sha(REPORT / 'paired-inference.json'),
        'script_sha256': sha(__file__),
        'report_paragraph': (
            f"锚定均价回调的两个具体日线适配均失败：AV0累计{av0['net_total_return']:+.2%}，"
            f"AV1累计{av1['net_total_return']:+.2%}，与C1的配对净收益差显著为负。"
            'AV1相对AV0的加权改进区间仍跨越零，不能仅因少亏一些就认定锚定成交量加权均价有效。'
            f'这项结论只针对本批冻结的代理规则；另有{len(failed)}个延迟压力情景尚缺配股政策，未报完整收益。'),
        'next_step_paragraph': (
            'AV系列暂时降低优先级，不与K1或J2直接混合。若以后继续研究，应先解释首次回调'
            '为何频繁形成失败周期，重新登记入场与退出的单组件对照，并补完配股账户协议；'
            '不能在当前大亏结果上连续加过滤条件后继续沿用同一验证名义。'),
        'formal_purchase_enabled': False})
    print('FINAL REPORT EVIDENCE', len(accounts), 'main', len(completed), 'complete stress',
          len(failed), 'blocked', analyses, flush=True)


if __name__ == '__main__':
    run()
