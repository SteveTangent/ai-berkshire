"""Render a source-bound first-batch report; never choose a winning run version."""
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import csv

from a_share_fusion_prepare import FORK, ROOT, WORK, REPORT, CONFIG, sha
from a_share_portfolio_io import read_json, read_gzip_json, atomic_write_json, digest
from a_share_portfolio_run import write_csv


ORDER = ['C0', 'C1', 'C1_Q_MATCH', 'Q1', 'Q2', 'Q3', 'X1', 'X2', 'X3', 'X4',
         'X4_MATCHED_INDUSTRY', 'J1', 'X4_MATCHED_BREADTH', 'J2', 'AV0', 'AV1']
NAMES = {
    'C0': '当前政策：K1，10日复核，Top20缓冲，目标差额再平衡',
    'C1': '低换手开发候选：K1，20日复核，Top20缓冲，行业最多2只，保留旧股数',
    'C1_Q_MATCH': 'C1的共同数据覆盖对照',
    'Q1': '质量池内行业相对短期回撤排序',
    'Q2': '质量池内行业相对中期趋势排序',
    'Q3': '质量池内趋势资格＋短期回撤排序',
    'X1': '质量与流动性共同池，10日观察技术机会',
    'X2': '质量与流动性共同池，每日观察技术机会',
    'X3': '流动性主板池，10日观察技术机会',
    'X4': '流动性主板池，每日观察技术机会',
    'X4_MATCHED_INDUSTRY': 'X4的行业参考覆盖对照',
    'J1': 'X4＋强行业新仓资格',
    'X4_MATCHED_BREADTH': 'X4的市场宽度覆盖对照',
    'J2': 'X4＋市场趋势与宽度新仓资格',
    'AV0': '客观事件锚点＋普通日均成交价回调',
    'AV1': '同锚点＋成交量加权均价回调',
}


def pct(x):
    return '—' if x is None else f'{float(x):+.2%}'


def num(x, places=2):
    return '—' if x is None else f'{float(x):,.{places}f}'


def probability(x):
    return f'{x:.5f}' if 0 < x < .001 else f'{x:.3f}'


def table(headers, rows):
    return '\n'.join(['|' + '|'.join(headers) + '|', '|' + '|'.join(['---'] * len(headers)) + '|'] +
                     ['|' + '|'.join(str(v).replace('\n', ' ') for v in row) + '|' for row in rows])


def csv_rows(name):
    with (REPORT / 'tables' / name).open() as f:
        return list(csv.DictReader(f))


def stress_results():
    """Use all successful cases; repeated repaired-source cases must agree."""
    found = {}
    bindings = []
    for path in sorted((WORK / 'stress-results').glob('*/*-statistics.json')):
        s = read_json(path)
        key = (s['arm_id'], s['slippage_bps'], s['extra_execution_sessions'])
        rp = FORK / s['result_path']
        assert sha(rp) == s['result_file_sha256']
        result = read_gzip_json(rp)
        if key in found:
            old = read_gzip_json(FORK / found[key]['result_path'])
            for field in ['daily', 'orders', 'actions', 'last_mark', 'final_liquidation',
                          'attributions', 'review_decisions']:
                assert old.get(field) == result.get(field), (key, field, 'COMPLETED_STRESS_DRIFT')
        else:
            found[key] = s
        bindings.append({'path': str(path.relative_to(FORK)), 'sha256': sha(path),
                         'result_path': s['result_path'], 'result_sha256': sha(rp), 'case': list(key)})
    return found, bindings


def run():
    summary = read_json(REPORT / 'results-summary.json')
    accounts = {(a['arm_id'], a['slippage_bps']): a for a in summary['accounts']}
    assert set(accounts) == {(a, b) for a in ORDER for b in [5, 10]}, 'MAIN_BATCH_NOT_COMPLETE'
    stress, sb = stress_results()
    expected = {(a, b, d) for a in ORDER for b, d in [(20, 0), (10, 1), (10, 2)]
                if a != 'C0' or d == 0}
    gates = read_json(REPORT / 'final-stress-readiness.json')
    blocked_stress = {tuple(r['case']): r for r in gates['blocked']}
    assert set(stress) | set(blocked_stress) == expected
    assert not set(stress) & set(blocked_stress)
    assert summary['comparisons_completed'] == 24 and summary['comparisons_blocked'] == 0
    benchmark = read_json(REPORT / 'benchmark-results.json')
    assert benchmark['status'] == 'COMPLETE'
    benchmarks = {r['id']: r for r in benchmark['results']}
    x6 = read_json(REPORT / 'x6-results.json')
    assert x6['status'] == 'COMPLETE' and x6['always_long_whole_account_parity']
    etf = next(r for r in benchmark['results'] if r['id'] == '510300-reinvest-10bps')
    tri = benchmarks['H00300']
    primary = {a: accounts[a, 10] for a in ORDER}
    cycles = {r['arm']: r for r in read_json(REPORT / 'trade-cycle-diagnostics.json')['summaries']}
    risk = {r['arm']: r for r in read_json(REPORT / 'rolling-risk-diagnostics.json')['summary']}
    assert set(cycles) == set(ORDER) and set(ORDER) <= risk.keys()
    paired = read_json(REPORT / 'paired-inference.json')
    comparisons = [r for r in paired['complete'] if r['block_sessions'] == 30]
    assert len(comparisons) == 24
    overfit = read_json(REPORT / 'overfitting-diagnostics.json')
    execution = read_json(REPORT / 'execution-diagnostics.json')
    assert {r['arm'] for r in execution['summary']} == set(ORDER)
    av = read_json(REPORT / 'av-reference-v4-signal-readiness.json')
    assert av['status'] == 'COMPLETE'
    av_assessment = read_json(WORK / 'final-av-assessment.json')
    assert av_assessment['AV0_main_sha256'] == primary['AV0']['result_file_sha256']
    assert av_assessment['AV1_main_sha256'] == primary['AV1']['result_file_sha256']
    outputs = []
    daily, ten, annual = [], [], []
    for (arm, bps), s in accounts.items():
        path = FORK / s['result_path']
        assert sha(path) == s['result_file_sha256']
        result = read_gzip_json(path)
        assert len(result['daily']) == 1351
        assert len(s['ten_session_returns']) == 135
        daily.extend({'arm': arm, 'slippage_bps': bps, **r} for r in result['daily'])
        ten.extend({'arm': arm, 'slippage_bps': bps, **r} for r in s['ten_session_returns'])
        annual.extend({'arm': arm, 'slippage_bps': bps, **r} for r in s['calendar_year_returns'])
        outputs.append({'arm': arm, 'bps': bps, 'path': s['result_path'], 'sha256': sha(path)})
    write_csv(REPORT / 'tables/all-stock-daily.csv', daily)
    write_csv(REPORT / 'tables/all-stock-ten-session.csv', ten)
    write_csv(REPORT / 'tables/all-stock-annual.csv', annual)
    write_csv(REPORT / 'tables/stress-comparison.csv', [
        {'arm': a, 'slippage_bps': b, 'extra_execution_sessions': d,
         'status': 'COMPLETE', 'reason': '',
         **{k: stress[a, b, d][k] for k in ['net_total_return', 'annualized_return',
             'maximum_drawdown', 'sharpe_rf0', 'average_exposure', 'trading_costs_cny', 'result_path']}}
        for a, b, d in sorted(stress)] + [
        {'arm': a, 'slippage_bps': b, 'extra_execution_sessions': d,
         'status': 'BLOCKED', 'reason': blocked_stress[a, b, d]['reason'],
         **{k: None for k in ['net_total_return', 'annualized_return', 'maximum_drawdown',
             'sharpe_rf0', 'average_exposure', 'trading_costs_cny', 'result_path']}}
        for a, b, d in sorted(blocked_stress)])
    matrix = [
        ('主账户', 'C0/C1/C1_Q_MATCH/Q1–Q3/X1–X4及匹配组/J1/J2/AV0/AV1', '完成', '16臂×两档成本；旧对照完整重现'),
        ('独立ETF', 'X6月末10月均线；ETF持有与现金股息/再投资对照', '完成', 'X6五个情景，ETF四个账户；两条理论指数另列'),
        ('T01', '来源、历史成员、PIT、哈希与时间截断', '完成本批验收', '历史数据版本与未来当期数据仍需持续验收'),
        ('T02', '排序衰减、分组与多期限', '部分完成', '10至120交易日、间隔10日毛价格标签；净事件路径未完成'),
        ('T03', '连续账户及每10日收益', '完成', '逐日现金、股份、费用和公司行动对账'),
        ('T04', '夏普、Sortino、Calmar、回撤、尾部与滚动风险', '完成', '逐日收益；滚动窗口高度重叠'),
        ('T05', '行业/个股归因、Beta、暴露及随机对照', '部分完成', '归因及暴露完成；100个匹配随机种子、规模价值多因子回归未做'),
        ('T06', '平稳性与趋势/反转诊断', '完成描述性诊断', 'ADF/KPSS不等于价格均值回归或盈利认证'),
        ('T07', '过拟合与选择偏差', '部分完成', '预登记24配对、30/60日区块、Holm、探索PBO/DSR；无新时间样本外'),
        ('T08', '参数与稳定性', '部分完成', '旧v7参数搜索保留；本轮固定定义、跨年及成本延迟；未重新全面寻优'),
        ('T09', '交易执行', '主路径完成；存在配股门', '停牌、涨跌停、T+1、整手、税费；主动配股未定义；无竞价排队重建'),
        ('T10', '集中度与头部赢家依赖', '完成描述性诊断', '剔除赢家是影响量，不是可交易替代账户'),
        ('T11', '行业防御', '完成本批J1/J2', '新仓资格；不是自动清仓或行业金额上限组合'),
        ('T12', '退出、盈亏结构、盈利回吐', '部分完成', '完整经济持仓周期与每日净损益极值；未做盘中MFE/MAE、E1/E2'),
        ('T13', '压力、容量、起点', '部分完成', f'46个登记情景中{len(stress)}完成、{len(blocked_stress)}有明确未通过原因；大本金、竞价队列未做'),
        ('T14', '独立新日期和前向模拟', '未开始新日期', '现有全部历史归为开发；不能重贴样本外标签'),
        ('F01', '准备、突破确认、首次回踩的入场时序', '下一批', '先固定同一机会流，未触发留现金'),
        ('F02', '行业领袖J1', '完成', '当前具体规则不进入默认'),
        ('F03', '市场环境J2及J3交互', 'J2完成；J3未做', 'J2成本与延迟敏感，不直接组合'),
        ('F04', 'AV0/AV1客观锚点', '完成', '同源真实量价、公司行动截断、前缀核验'),
        ('F05', '盈利增长与经营现金流；Q4/X5基本面臂', '新增特征未验收', '已找到季度原始记录；需审计修订、PIT及季度/TTM口径后再登记'),
        ('F06', '极强动量紧旗', '未运行', '先审计可成交事件与尾部依赖'),
        ('F07', '日线短旗', '未运行', '低优先；没有分钟数据，不复刻日内系统'),
        ('F08', '结构止损或慢趋势退出', '下一批候选', '仅一条预选机会流；一次只改一个退出组件'),
        ('F09', '风险预算仓位', '后置', '依赖F08，须与等额及常量低仓位配对'),
        ('F10', '分批、盈利加仓、重入', '后置', '旧失败结果保留；没有新加减仓胜出证据'),
        ('F11', '滞后波动仓位管理', '未运行', '独立风险臂，不默认叠加'),
        ('F12/H1/H2', '不同收益来源的固定资金组合', '未运行', '缺两条各自有证据的收益来源；十只共享资金需重新回测'),
        ('数量', '固定排序下5/10/20只持股数对照', '未运行本批', '不能将十只限制当作低收益唯一原因'),
    ]
    write_csv(REPORT / 'tables/matrix-status.csv', [dict(zip(['id', 'test', 'status', 'meaning'], r)) for r in matrix])
    matrix_text = '**完整测试清单与实际状态**\n\n本表对照此前计划，完成的是首批有数据支撑的固定组件，并未运行十二个实验包的全部组合。\n\n' + table(['编号', '内容', '状态', '说明'], matrix) + '\n'
    (REPORT / 'MATRIX_STATUS.md').write_text(matrix_text)

    rows = []
    for arm in ORDER:
        a = primary[arm]
        rows.append([arm, NAMES[arm], pct(accounts[arm, 5]['net_total_return']), pct(a['net_total_return']),
                     pct(a['annualized_return']), num(a['sharpe_rf0'], 3), pct(a['maximum_drawdown']),
                     f"{a['average_exposure']:.1%}"])
    main_table = table(['实验臂', '规则', '5bps累计', '10bps累计', '10bps年化', '夏普', '最大回撤', '平均股票仓位'], rows)
    benchmark_table = table(['对照', '累计收益', '年化', '夏普', '最大回撤'], [
        [r['id'], pct(r['net_total_return']), pct(r['annualized_return']), num(r['sharpe_rf0'], 3), pct(r['maximum_drawdown'])]
        for r in benchmark['results'] if r['slippage_bps'] in [0, 10]])
    def stress_cell(a, b, d):
        return pct(stress[a, b, d]['net_total_return']) if (a, b, d) in stress else '未完成：配股规则'
    stress_table = table(['实验臂', '主情景10bps', '20bps', '额外延迟1日/10bps', '额外延迟2日/10bps'], [
        [a, pct(primary[a]['net_total_return']), stress_cell(a, 20, 0),
         '未登记' if a == 'C0' else stress_cell(a, 10, 1),
         '未登记' if a == 'C0' else stress_cell(a, 10, 2)] for a in ORDER])
    cycle_table = table(['实验臂', '已结束周期', '净胜率', '平均盈利/亏损 元', '盈亏比', 'Profit Factor', '每周期净期望 元', '中位持有交易日'], [
        [a, cycles[a]['closed_cycles'], f"{cycles[a]['net_win_fraction']:.1%}",
         f"{num(cycles[a]['average_net_gain_cny'])} / {num(cycles[a]['average_net_loss_cny'])}",
         num(cycles[a]['payoff_ratio']), num(cycles[a]['profit_factor'], 3),
         num(cycles[a]['net_expectancy_cny_per_closed_cycle']), num(cycles[a]['median_economic_sessions'], 1)]
        for a in ['C0', 'C1', 'C1_Q_MATCH', 'Q1', 'Q2', 'X4', 'J1', 'J2', 'AV0', 'AV1']])
    year_table = table(['实验臂', '2020*', '2021', '2022', '2023', '2024', '2025', '2026*'], [
        [a] + [pct(r['return']) for r in primary[a]['calendar_year_returns']]
        for a in ['C0', 'C1', 'C1_Q_MATCH', 'Q1', 'X4', 'J1', 'J2', 'AV0', 'AV1']])
    years = len(primary['C1']['calendar_year_returns'])
    assert years == 7
    rolling_table = table(['实验臂', '滚动252日最差', '中位', '最好', '负收益窗口比例', '滚动夏普中位数'], [
        [a, pct(risk[a]['min_252session_return']), pct(risk[a]['median_252session_return']),
         pct(risk[a]['max_252session_return']), f"{risk[a]['negative_252session_return_fraction']:.1%}",
         num(risk[a]['median_rolling_sharpe'], 3)]
        for a in ['C0', 'C1', 'C1_Q_MATCH', 'Q1', 'X4', 'J2', 'AV1', 'X6', 'ETF510300_REINVEST']])
    industry = csv_rows('industry-loss-diagnostics.csv')
    industry_selected = []
    for a in ['C1', 'C1_Q_MATCH', 'Q1', 'X4', 'J1', 'J2', 'AV1']:
        for r in sorted([r for r in industry if r['arm'] == a], key=lambda r: float(r['net_pnl_cny']))[:3]:
            industry_selected.append([a, r['industry_name'], num(r['net_pnl_cny']),
                f"{r['losing_stock_industry_pairs']} / {r['stock_industry_pairs']}",
                f"{float(r['losing_fraction']):.1%}", f"{float(r['average_net_economic_asset_weight']):.2%}"])
    industry_table = table(['实验臂', '亏损贡献前三行业', '净损益 元', '亏损证券行业组合数/总数', '亏损比例', '平均经济仓位'], industry_selected)
    stocks = csv_rows('stock-loss-diagnostics.csv')
    stock_table = table(['实验臂', '股票代码', '名称（取自主数据）', '全期净损益 元'], [
        [a, r['symbol'], r['name_as_master_retrieved'], num(r['net_pnl_cny'])]
        for a in ['C1', 'Q1', 'X4', 'J2', 'AV1']
        for r in sorted([r for r in stocks if r['arm'] == a], key=lambda r: float(r['net_pnl_cny']))[:3]])
    regime_rows = csv_rows('regime-diagnostics.csv')
    regime_table = table(['实验臂', '昨日市场状态', '交易日数', '日均收益（基点）', '日均相对全收益指数差（基点）', '平均仓位'], [
        [r['arm'], r['regime_previous_close'], r['sessions'], num(float(r['mean_daily_return']) * 10000),
         num(float(r['mean_daily_excess_vs_TR']) * 10000), f"{float(r['average_exposure']):.1%}"]
        for r in regime_rows if r['arm'] in ['C1', 'Q1', 'X4', 'J1', 'J2', 'AV1']])
    ids = ['Q1_vs_C1_Q_MATCH', 'Q2_vs_C1_Q_MATCH', 'Q3_vs_Q1', 'X2_vs_X1', 'X3_vs_X1',
           'X4_vs_X3', 'J1_vs_X4_MATCHED_INDUSTRY', 'J2_vs_X4_MATCHED_BREADTH',
           'AV0_vs_C1', 'AV1_vs_C1', 'AV1_vs_AV0']
    inf_table = table(['配对', '年化算术日均净差 pp', '95%区间 pp', '原始双侧p', 'Holm 24校正p'], [
        [r['id'], num(r['annualized_mean_net_difference'] * 100),
         f"[{num(r['ci95_lower'] * 100)}, {num(r['ci95_upper'] * 100)}]",
         probability(r['p_two_sided']), probability(r['p_holm_24'])] for r in comparisons if r['id'] in ids])
    decay = read_json(REPORT / 'signal-decay-diagnostics.json')
    decay_table = table(['排序', '20日平均Rank IC', '原始Top10毛价格标签均值'], [
        [r['arm'], num(r['mean_rank_IC'], 4), pct(r['mean_top10_adjusted_price_return'])]
        for r in decay['summary'] if r['horizon_sessions'] == 20])
    x6_table = table(['情景', '累计收益', '年化', '夏普', '最大回撤'], [
        [r['id'], pct(r['net_total_return']), pct(r['annualized_return']), num(r['sharpe_rf0'], 3), pct(r['maximum_drawdown'])]
        for r in x6['results']])
    infer_positive = [r['id'] for r in comparisons if r['ci95_lower'] > 0 and r['p_holm_24'] < .05]
    assert not infer_positive, ('RECOMMENDATION_REVIEW_NEEDED', infer_positive)
    text = f'''**Berkshire A股策略融合：首批回测、风险检验与架构建议**

报告日期：{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')}。历史账户截止：2026-03-17；统一次日清算观察：2026-03-18。全文的“收益”是实际运行并对账的历史模拟收益，不是券商实盘收益。已看过的历史全部属于开发样本。

**我的最终建议**

保留“原生 Berkshire 质量资格 → K1确定性排序 → 排名缓冲与明确的持仓规则 → 源数据绑定的连续账户”作为主骨架。五角色和负责人用于按需核实事实、解释风险、提出反证；当前没有足够收益证据支持让它们成为选股、加减仓的必经裁决层。K3与历史Agent结果继续保留。

本批没有发现可以直接替换默认架构的冠军组件。低换手K1候选C1在10bps下累计{pct(primary['C1']['net_total_return'])}、年化{pct(primary['C1']['annualized_return'])}、夏普{num(primary['C1']['sharpe_rf0'], 3)}；它值得进入新日期的固定前向比较，但尚不能称为最终盈利策略。当前生效政策仍是C0，未被本报告自动替换。C1的共同覆盖对照表现更高，但这来自候选范围变化，需要独立验证。

{av_assessment['report_paragraph']}

本轮建议固定的是研究、账户和职责架构；不固定“永久最优参数”，也不把相似的冠军指标全部叠加。正式购买门保持关闭，未生成当期十只建仓清单。

关于五角色，旧二十日期同资金试验中，60日平均净收益为K3原Top10的5.4472%、五角色与负责人的1.9978%；这是重叠固定持有期批次，不是本轮连续账户，差异也没有构成独立显著性证明。本轮没有新跑一条135日期Agent曲线。它支持“暂不增加强制依赖”，不能证明所有Agent研究都无用。[历史比较及身份说明](../2026-09-05-berkshire-ten-session-portfolio/FINAL_REPORT.md)

Common5的K1/K3排序足以承担当前可审计基线，但尚不足以覆盖一个盈利交易系统所需的所有环节。增加更多均线或冠军名称也没有自然补齐增长、估值、时机、持仓和执行；本批分别测试这些职责中的可观测部分，结果不支持将它们未经验证地合成一张“冠军总分”。

**1．已经完成的工作与收益口径**

|项目|实际范围|
|---|---|
|个股主比较|16个实验臂×5/10bps，共32个完整账户；其中C0/C1为原账户精确重现|
|个股压力|46个登记情景，{len(stress)}完成、{len(blocked_stress)}待配股规则；C0仅20bps，其余各20bps及额外1/2日延迟|
|ETF与指数|510300现金股息/再投资×两档成本，共4账户；X6月末趋势5情景；沪深300价格与全收益两条理论指数|
|时间|2020-08-17至2026-03-17，1351个日终净值、1350段相邻日收益；每账户135段非重叠十交易日收益|
|历史范围|3354个历史主板A股代码；逐日使用当时成员与资格，包含后来退出上市范围的代码|
|资金|初始100000元，最多10只个股，无杠杆，买入100股单位，现金收益按0；不足十只留现金|
|交易与账务|收盘决定，最早次日开盘尝试；原始未复权成交/估值、费用、停牌、涨跌停、T+1、公司行动与股息税|
|模型、真实订单|本批付费模型调用0，真实订单0|

累计收益约覆盖5.58年，不能读成单年收益。年化按真实日历间隔换算；夏普使用1350段逐日净收益、样本标准差与252年化因子，表中无风险利率为0，另保存假定2%无风险利率情景。2%是敏感性假设，不是逐日真实国债曲线。Sortino与Calmar见[机器结果](results-summary.json)，尾部指标见[滚动与尾部诊断](rolling-risk-diagnostics.json)。

主比较为单边10bps，即0.10%滑点，另外计佣金（2.5bps、每单最低5元）、适用日期的过户费和卖出印花税。股息税按持有期与经核验的分派类型入账。5/10/20bps分别重新计算现金和整手路径，不是对同一条净值事后扣常数。结束日的净值含仍持有股票与已取得的应收权益；3月18日清算收益单列，未混入主表。

每十日是**汇报和复核网格**，不意味着每十日必须全换。C0每10日复核；C1/Q系列每20日复核；X1/X3每10日发现新机会，其余事件臂每日发现机会；事件退出每日检查。X6按月末检查。这些差别都进入同一笔钱的连续账户。

“Top20持仓缓冲”是排名规则：Top10用于新入候选；已持有股票在复核时仍满足资格且排名在前20，可以继续保留。例如旧仓降到第15名仍可保留，第15名的空仓股票不会因此获得新买资格。退出仍要服从可成交约束。“前20名”与“每20交易日复核”是两个不同参数，缓冲不代表保证持有20天。

X与AV使用的流动性股票池U_L要求历史主板A股、上市至少253交易日、当日可交易且非ST、截至信号日的20日成交额中位数至少5000万元；每日合格规模约1313至2895只。它不涵盖创业板、科创板或所有新上市股票。质量系列另受原生财务资格约束，不能把本批结果泛化成整个A股市场的全部机会。

**2．全部主结果**

{main_table}

完整可下载：[32账户比较](tables/account-comparison.csv)、[4320段十日收益](tables/all-stock-ten-session.csv)、[全部年度收益](tables/all-stock-annual.csv)、[全部日终账本](tables/all-stock-daily.csv)。日终表中持仓字段保留结构化明细；逐笔成交与原始账户链接在[运行证据](delivery-evidence.json)。

![各实验每日净值]({REPORT / 'figures/nav-comparison.png'})

**3．是否超过沪深300：补齐股息后重新回答**

{benchmark_table}

在本段主情景中，C0的{pct(primary['C0']['net_total_return'])}低于沪深300全收益{pct(tri['net_total_return'])}，高于实际可交易ETF再投资账户{pct(etf['net_total_return'])}仅{num((primary['C0']['net_total_return'] - etf['net_total_return']) * 100)}个百分点。C1高于全收益指数{num((primary['C1']['net_total_return'] - tri['net_total_return']) * 100)}个百分点，但夏普和绝对年化仍不足以支持强盈利结论。这是这一段累计收益的比较，不是未来超额收益保证，也不是风险调整Alpha的显著性结论。

沪深300价格指数不含股息；H00300全收益指数含理论再投资；510300账户计实际支付日、现金、整手和费用。指数从起点收盘衡量，ETF最早次日开盘成交，因此两者差额还包括起点价格、跟踪与分派再投资差异，不能全部归为管理费。指数原始数据来自中证官方，ETF原始价格来自公开行情，分红日期与金额绑定基金发行人公告。[基准核验](total-return-source-validation.json)、[ETF完整结果](benchmark-results.json)。

**4．比较能够解释什么**

C0与C1的差额同时包含复核周期、行业只数和旧仓股数处理三项变化。本轮用它们作现有政策与既定低换手候选的系统对照；单项参数结论应回看[旧v7参数搜索](../2026-09-06-berkshire-parameter-search-v7/FINAL_REPORT.md)，不能把全部改善都叫缓冲收益。

C1_Q_MATCH是在完整原生K1排名中，保留与Q1/Q2/Q3共同具有技术及至少五个其他同行参考的证券，再排序取候选。它不是先截取原Top40后再删股票。桥接依次只改变原始数据、行业可用日、技术历史、共同覆盖；前三步仍为{pct(primary['C1']['net_total_return'])}，最后覆盖变化成为{pct(primary['C1_Q_MATCH']['net_total_return'])}。旧引擎与新引擎的最终账户完全一致。因此多出的收益不能解释为源修复、K1公式变强或行业因子已经有效。[完整桥接证据](baseline-bridge.json)

Q1与Q2不是给K1再加一项分数：Q1按行业相对10日收益由低到高，Q2要求行业相对60日收益为正且价格高于SMA60，再按相对60日收益从高到低；Q3在Q2资格下按短期相对回撤排序。三者使用同一20日/Top20/行业2只/保留股份的持仓政策。Q1仍盈利但回撤高于共同覆盖K1；Q2、Q3不支持把“中期趋势＋短期回撤”直接设为默认。

X1/X2与X3/X4构成股票池×观察频率对照。共同技术机会来自冻结的相对强度与基底准备状态，统一E0退出：相对于可比入场基准亏损8%的收盘触发，或连续两次有效收盘低于EMA20，最早次日尝试退出。它不是盘中保证成交在−8%。候选仍受资金、空位与待退出持仓限制。当前结果没有显示扩池和每日扫描自动带来盈利，且增加机会并不等于增加净优势。

这里的基底准备为固定日线代理：收盘>SMA50>SMA150、SMA50高于20日前、20日基底深度不超过20%、5日/20日高低范围不超过0.55、距离前20日最高价在−5%至0之间、近5日/此前20日有效成交额中位数比不超过0.85；120日相对指数与行业强度的保守值位于合格横截面至少第60百分位。准备状态并不要求已经确认向上突破，也不是完整VCP识别；F01正是为单独检验这个时序差别而保留。

J1只增加行业60日中位收益高于沪深300的新仓资格，对照为同同行覆盖X4；J2只增加沪深300>SMA200且市场宽度至少50%的新仓资格，对照为同宽度覆盖X4。二者不自动清空全部旧仓。J1本段更差；J2改善X4，但高度依赖环境和成交路径。行业防御至少包括行业配置上限、弱行业过滤、市场减仓等不同做法，本次只验证了明确定义的组件，不能笼统得出全部有效或全部无效。

AV0与AV1只改变锚点以来日均成交价的权重。相同锚点为突破此前60日最高收盘且成交额达到此前20日中位数两倍，生命周期20日，EMA9>21>50背景，首次靠近参考线0.5ATR14并收回其上才触发。AV1为累计成交金额/累计股数；AV0为同批有效日成交均价的等权平均。两者每个锚点只消耗一次首次信号，即使资金不足也不会事后重新挑更好的触发。已记录公司行动或当天可观察的除权参考价边界结束锚点，但不推断免费股份或现金。[修订后信号验收](av-reference-v4-signal-readiness.json)

这些是公开方法启发的、在批准fork内执行的日线规则适配。不是Minervini、J Law、Martin等人的完整私人系统，也不能由某一代理失败推导原交易者方法无效。

**5．成本和延迟成交压力**

{stress_table}

未完成格子不是零收益，也没有用截至失败日的部分净值补齐。AV延迟路径遇到陕西黑猫或国元证券配股，当前规则未定义主动认购；追加认购会改变现金与股份，不能伪装为免费送转。具体来源、所需现金示例与建议规则已单列，相关压力门尚未通过。[配股规则决策说明](RIGHTS_ISSUE_DECISION.md)、[逐情景状态与失败证据](final-stress-readiness.json)

延迟情景保持信号不变，将新入场和首次退出请求额外推后1/2交易日；卖出失败继续逐日重试，新买失败失效。预算、空位、税费和后续路径全部重算。表中每一个成功情景均先通过“额外延迟0日”与主账户的完整逐日、订单、权益和期末对账一致性。遇到公司行动缺口的失败记录保留，公告补证后新建输入版本；重复成功情景必须完全相同，不能选收益较高的版本。[全部压力情景](tables/stress-comparison.csv)

J2主情景为{pct(primary['J2']['net_total_return'])}，20bps为{pct(stress['J2', 20, 0]['net_total_return'])}，延迟1日为{pct(stress['J2', 10, 1]['net_total_return'])}，延迟2日为{pct(stress['J2', 10, 2]['net_total_return'])}。更晚成交偶然更好不构成自动改成延迟一天的理由；那会是看过结果后的新选参。Q1同样对执行路径敏感。少量历史好收益不能替代跨情景稳健性。

10万元订单相对日成交额较小；本批全部个股已成交订单中，订单金额/整日成交额最大为{max(r['maximum_notional_to_full_day_amount'] for r in execution['summary']):.3%}。这只支持日线量级检查，不证明开盘竞价容量、排队优先级或大资金可复制。也保存了交易前已知20日中位成交额口径；个别缺值明确单列。最长首次失败卖出到随后首次成功成交的附加等待为{max(r['longest_failed_exit_additional_sessions'] for r in execution['summary'])}交易日，期间亏损和仓位没有删除。[执行诊断](execution-diagnostics.json)

**6．亏损根因：选股边际、退出与换手共同作用**

{cycle_table}

上表按同一证券从首次成交暴露到股份清空且已赚取权益结清的完整经济周期计算。部分加减仓属于同一周期；未结束周期另按期末盯市，不混进已结束胜率。净期望已扣相关费用，不再重复扣费。持仓周期收益不能当作相互独立样本，周期金额也不是统一R风险单位。[全部周期及每日净损益极值](trade-cycle-diagnostics.json)

C1的净优势偏薄：胜率约46%，Profit Factor约1.13。X4虽然平均盈利单大于平均亏损单，但胜率约26%不足以支撑约2.23的盈亏比，完整周期仍为负期望。J2约29%胜率、约2.61盈亏比和较少无效入场把期望转正，仍伴随24个按退出顺序排列的连续亏损周期。这些结果指向“机会选择与持仓路径需要一起改善”，不能只把佣金调低就宣布修复。

C0主情景成交{primary['C0']['filled_orders']}笔、交易费用{num(primary['C0']['trading_costs_cny'])}元；C1成交{primary['C1']['filled_orders']}笔、费用{num(primary['C1']['trading_costs_cny'])}元。C1成本较低，收益较高，但仍需要避免把换手减少误当作单独的因果解释。保留旧股数也意味着盈利持仓权重可能漂移；“最多十只”不等于每只始终严格10%或每行业始终20%金额。

信号层补做了10、20、…、120交易日的Rank IC和原始排名分组诊断：

{decay_table}

这些是复权可比价格的毛标签，未加入次日开盘、不可成交、税费和现金；不能称为可实现总收益，更不能把重叠期限均值复利成账户。主20日结果显示短期回撤有一点横截面信息，但很薄；Q2的中期相对趋势在这组原生质量证券中方向不利。条件反转值得继续研究，但当前Q1/Q3账户没有胜出证据。[全部期限](tables/signal-decay-summary.csv)

**7．亏损股票与行业**

{industry_table}

这是行业的**账户净损益贡献**，不是行业指数涨跌，也不是行业内选股Alpha。亏损比例以证券—行业组合为单位，部分小行业只有很少证券，不能从高比例直接认定未来应永久拉黑。完整表保留盈利行业、暴露和净额相抵前亏损，避免只展示最差行业。

{stock_table}

证券名称来自检索时主数据，历史身份以代码和当时行业为准。这里的亏损包括多次进出、费用和持仓权益，不能读成单次买入跌幅。C1的主要亏损行业是家具、商务服务、电气；Q1更多损失落在房地产、汽车和零售；X4更多落在化工、批发和零售。损失分布会随规则变化，说明不存在一个已被本轮证实的通用行业黑名单。[全股票表](tables/stock-loss-diagnostics.csv)、[全行业表](tables/industry-loss-diagnostics.csv)

头部依赖也必须保留：C1从总损益中仅扣去最大五只盈利证券的贡献后变为−6.46%，共同覆盖K1变为+3.00%；J2变为−41.05%。这是对赢家依赖的影响诊断，不是可以事前排除这些股票的替代账户。趋势方法常需要少数大赢家，但本项目尚未证明可以持续识别和持有它们。[赢家依赖](tables/winner-dependence.csv)

**8．市场状态和“情绪”的关系**

{regime_table}

DOWN_TREND为此前收盘指数不高于SMA200；UP_BROAD为高于SMA200且宽度至少50%；UP_NARROW为指数趋势向上但宽度不足。分类只用前一收盘可知信息。日均值是状态条件描述，非连续状态日不能被拼成可交易择时净值。

X4在下行状态的平均日收益约−9.51基点，仍保持约75%仓位；J2该状态只约6.5%仓位，减少了这部分暴露。但J2在窄幅上涨状态仍弱、还可能错过反弹，所以它不是普遍有效的避险开关。行业J1也没有在普涨状态自动获益。此处“情绪”只由价格趋势与市场宽度代理，没有历史新闻、雪球情绪或投资者持仓数据的因果检验，不能把统计关系讲成某种主力行为解释。

**9．风险、平稳性、过拟合与跨年**

{year_table}

*2020从8月17日起，2026截至3月17日，均非完整年。每年连续衔接，年度相乘可复算总收益。不得挑其中较好一年与别人的全期回测比较。

{rolling_table}

每条序列有1099个相互高度重叠的252交易日窗口，只作描述，不能当作1099个独立年度。最大回撤基于逐日净值；仅每10日查看会漏掉中间损失。历史5%/1%尾部日收益与尾部均值已经保存，它们不限制未来极端损失。

![逐日最大回撤]({REPORT / 'figures/drawdown-comparison.png'})

{inf_table}

以上主检验预登记为同日净收益配对差，循环移动区块30交易日、5000次，另有60交易日敏感性和Holm 24项校正。配对矩阵保留共同初始现金日的零收益，共1351行；夏普等风险指标使用1350段相邻净值收益。列中的年化算术平均差与95%区间**不是CAGR差或累计收益差的区间**。本批没有组件通过校正后的正向增量门槛。[完整检验](paired-inference.json)

ADF/KPSS分别用于日收益与含趋势的对数净值；日收益拒绝单位根不等于股票价格均值回归，也不等于收益均值稳定或能盈利。KPSS边界p值按大于/小于界限披露，计算下溢的ADF显示0不解释成概率绝对为0。跨年与留一年剔除诊断只描述已见历史，不是重新获得的样本外。

当前挑战者家族的探索性CSCV/PBO为{overfit['current_family_pbo']:.1%}，8块中取4块训练，共70组合；它基于本批固定规则，不能代表项目一生的真实过拟合概率。此前已知至少259个历史参数账户，且还有更早尝试。近似DSR使用若干独立试验数假设、未校正序列依赖，与主均值指标不同，不能包装成“已通过过拟合测试”。关键缺口仍是未看过、事前冻结的连续新日期。[过拟合诊断](overfitting-diagnostics.json)、[平稳性](stationarity-diagnostics.json)

本轮还展示了PBO对备选家族的依赖：加入两个表现很差的AV臂后，其他入选策略在测试块中的相对名次会变高，PBO数值可随之降低，即使原策略一笔交易都没改变。因此不能把这一数字降低解读为策略突然更可靠。[固定路径的家族敏感性](pbo-family-sensitivity.json)

**10．跳出十只个股框架：ETF趋势对照**

{x6_table}

X6使用510300月末收盘与最近10个月末可比收盘均线，次日开盘买入或转现金；没有先看到九月行情再改入场日期。月线回看使用已发生分红的因果调整，账户仍按真实价格与权益核算。相同ETF账本在始终持有时与基金再投资基准逐日和逐笔完全一致。

本段X6主情景−18.22%，ETF持有再投资+6.36%。2024年9月底信号对应10月8日高开入场，随后回落，以及2023—2024反复进出，是具体不利路径的一部分；不能事后用额外延迟两日的较好结果替换它。Faber公开的月末10月均线是方法来源，本次是单一A股ETF适配，不是其多资产系统或USIC私人冠军算法。[作者原始说明](https://mebfaber.com/2016/09/14/episode-20-listener-qa/)

**11．70%以上收益与本项目能否直接比较**

我不会把所有高收益都判为虚假。真实比赛成绩、某个牛市年份、低容量集中账户、事后选出的最好回测，都可能呈现70%以上；首先需要核对起止时间、是否年化、投入资金、杠杆、现金流、最大回撤和全部失败尝试。USIC本身有不同资金与交易类别，规则并不与本项目十万元、最多十只、A股T+1、日线次日开盘完全相同；也不能推定每个冠军都使用杠杆。[比赛规则](https://financial-competitions.com/rules)、[核验与收益口径FAQ](https://financial-competitions.com/faq)

本项目十只上限确实约束机会、集中度和整手成本；固定频率调仓又会切断部分赢家。但“最多十只”本身不是已证明的根因：同一限制下不同排序、覆盖、退出和仓位政策的结果相差很大；本批ETF趋势也没有因为跳出个股池就变好。5/10/20只的独立对照仍待运行，不能把未测差额说成已知收益损失。

**12．推荐的职责架构与下一步**

```mermaid
flowchart TD
  S[带来源和可用时间的原始数据] --> V[PIT、成员和公司行动核验]
  V --> Q[原生Berkshire质量资格]
  Q --> K[固定K1排名与研究Top10]
  K --> P[既有持仓、缓冲、现金与确定性规则]
  P --> O[新建、保留、减持和退出计划]
  O --> E[下一可交易时点与账户约束]
  E --> L[逐日资金、股份和权益账本]
  L --> T[收益、风险、稳健性和前向评估]
  V --> R[按需公司研究与反证]
  R --> N[有证据的新假设另行登记]
  N --> T
```

这是对唯一[PRD v3.1](../../prds/2026-08-31-berkshire-agent-top10-product-architecture.md)职责的建议解释，不创建第二份生效架构。C0仍是当前研究/前向模拟默认；C1是下一轮最优先的低换手挑战者；C1_Q_MATCH只作为同覆盖归因控制，不直接被提升为新质量规则。J2保留为机会家族研究对照，Q1作为反转假设的已测参考，其余当前不进入默认。

{av_assessment['next_step_paragraph']}

|优先级|具体动作|验收与停止条件|
|---|---|---|
|1|核验并补齐2026-03-17之后的原生财务、历史成员和中性行情，冻结起点与政策|已经发生的日期仅作扩展开发；真正前向从政策冻结后的下一交易日开始。C0、C1与ETF使用同日起点；历史披露与修订必须有依据|
|2|固定C0/C1参数进入连续新日期模拟，每10交易日交付Top10、实际持仓、动作、费用和净值|前6次复核只验证操作；不设“跑6次盈利就证明Alpha”；不自动滚动重新寻优|
|3|有限检验一个机会流的退出适配F08，优先以J2为已登记参考，E0对E1或E2一次只改一项|新协议、同机会、同资金、同成本；不得拿本批好年份重选机会或沿用旧收益|
|4|优先审计并复用现有季度原始财报，再登记Q4价值与X5/F05增长对照|验收历史披露、修订、累计转单季与TTM、每股口径；经营现金流与净现金流不能互换；先覆盖匹配，再加入条件|
|5|同K1与同持仓政策下单测5/10/20只及本金容量|冻结只数以外参数；增加股票数或资金后重新计算整手、费用、现金和行业限制|
|6|只有至少两条不同收益来源各自有增量证据，再测F12固定资金组合、分批或风险仓位|共享现金、重复股票、总十只上限重新运行联合账户；不能平均两条旧净值充当组合回测|

现有证据不足以推荐任何新的盈利加仓或主动减仓组件。C0的目标差额可能给下跌旧仓补回权重；C1保持旧股数而不机械补仓，两者含义不同。面向你将来实际使用时，界面应分开显示“研究候选、当前持仓、可执行动作及原因”，Top10不能直接等于十张买单。

**13．数据修复、复现与未完成项**

AV所需{av['required_symbols']}只证券已完成原始量价与信号核验。真实成交量单位通过金额/股数落在同口径高低价之间检查，不猜测股与手。发现2019量价预热缺少同期公司行动后，在AV账户结果产生前，将预热起点修订为2020年完整权益覆盖起点，并保留原始脚本、旧信号及逐证券差异。[预热修复记录](av-warm-coverage-repair.json)

首次AV结果产生后，压力路径揭示分红表不包含全部配股等参考价变化。全量审计找到100只证券的105个非分红表参考价边界，若当天结束锚点并重标历史价格，会改变23组证券/实验臂触发记录。已据此重新冻结信号并重跑全部四个AV主账户；主表使用修订版，旧结果与旧压力记录保留且不参与选优。这是看过结果后的输入工程修正，仍属开发试验。账户没有凭该价格边界推断事件类型、现金或认购股份。[边界审计](av-reference-boundary-audit.json)、[修订前后版本记录](av-reference-v4-supersession.json)

对AV大幅亏损另查两个证券的485个交易日，另一公开源的开高低收与账户原始行情差异均不超过一分钱。这只是有目的的来源抽查，不是全市场独立复制。[原始价格交叉核查](av-loss-price-crosscheck.json)

新行业资格使用发布日期严格早于信号日的快照；原C0/C1保留封存的历史约定，再用桥接区分影响。动态历史成员不等于所有历史修订风险已消失，提供商历史数据仍保留其真实版本身份。

公司分派遇到实付现金与除权参考现金不同、股本溢价转增的税基、送股面值或重复占位记录时，逐项查发行人公告，保留原字节、失败及修复映射。后出的年报可以用于核实当年已经发生的结算事实，但没有提前输入选股信号。未获得依据的事件会停止相关路径，不按猜测完成账户。源修复不计作策略调参尝试，也不用于挑更高收益的成功版本。

全部主表账户绑定上游xbtlin/ai-berkshire提交58d09b1c825f3531ae3eace7d1216560511520b2、批准fork提交8ae32dfab0eda6ee29a75a5903984260f1f0e274及本批工具/输入哈希。新增工具是该fork中的未提交研究扩展，由逐文件哈希补充，不能只引用HEAD就声称执行的是未修改上游。没有调用ASV3排名或策略运行时；既有缓存仅作为带来源的中性原始输入。

初版范围说明误称剔除了B股，实际查明是302132.SZ创业板身份；更正单独保留，原登记不改写。[更正记录](preflight-erratum.json)。当前PRD进行了文档导航整理，原933行字节已存快照且哈希与登记原件一致；本实验没有改动当前推荐政策、v7参数政策或历史K3/Agent结果。[交付核验](DELIVERY_CHECKS.md)

本批完成不等于此前所有计划已经完成。Q4/X5新增特征尚未验收，100个匹配随机对照、多因子回归、盘中MFE/MAE、竞价容量、5/20只持股数、F01/F08之后的组合包以及独立新日期都明确列在[完整测试状态表](MATRIX_STATUS.md)。

财务数据结论需要更正范围：最初审计的两个新增因子库不能提供本区间可用的完整财务PIT，不能由此断言整个项目没有历史季度数据。进一步只读盘点原始来源账本，已找到收入、经营现金流/资本支出和扣非利润的季度记录；原生质量筛选的固定抽样导出则是年度数据。季度记录于2026年回溯取得，其中含不同update_flag，也有已作废截断任务的记录，不能直接按行数判断覆盖完整。公告日期字段本身不足以证明全部历史修订版本可用。下一步优先复用这些原始记录，完成逐版本可用时间、累计转单季/TTM、季度每股指标与覆盖匹配验收；不必先盲目购买或重抓一套数据库。本轮没有把未验收的季度转换接入账户。[数据门范围更正](FINANCIAL_DATA_CORRECTION.md)、[原生年度导出抽样](native-financial-slice-audit.json)、[季度原始记录字段与来源核查](native-quarterly-source-audit.json)

公开社区资料只提供研究线索：前轮雪球部分页面不可读，没有据此添加未经核验的参数；冠军方法与学术材料的原始来源、代理身份和反证见[矩阵与来源说明](../2026-09-06-berkshire-next-experiment-plan-v2/STRATEGY_FUSION_MATRIX.md)。本次结论以真实运行账本为依据，不把社区讨论热度当作收益证据。

自动审批曾拒绝向第三方镜像发送数据令牌的请求；令牌未发送。本批使用无需令牌的公开来源完成可执行项目。另已区分本地网络沙箱权限错误与提供商错误，未把未验证的权限失败写成提供商停服。[权限诊断](source-permission-diagnosis.json)
'''
    (REPORT / 'FINAL_REPORT.md').write_text(text)
    (REPORT / 'README.md').write_text(
        '**Berkshire策略融合首批交付**\n\n'
        f'已完成16个个股实验臂的两档成本主回测、{len(stress)}个个股压力情景，以及ETF与月末趋势对照；{len(blocked_stress)}个配股相关压力情景未通过。'
        '全部为2020-08-17至2026-03-17历史模拟，未证明稳定Alpha，未改变当前生效政策。\n\n'
        '- [最终报告与架构建议](FINAL_REPORT.md)\n'
        '- [完整测试清单与状态](MATRIX_STATUS.md)\n'
        '- [主账户收益比较](tables/account-comparison.csv)\n'
        '- [全部每十交易日收益](tables/all-stock-ten-session.csv)\n'
        '- [成本与延迟压力](tables/stress-comparison.csv)\n'
        '- [交付核验](DELIVERY_CHECKS.md)\n')
    atomic_write_json(REPORT / 'delivery-evidence.json', {
        'created_at': datetime.now().astimezone().isoformat(), 'report_script_sha256': sha(__file__),
        'config_sha256': sha(CONFIG), 'main_accounts': outputs, 'stress_runs': sb,
        'unique_main_accounts': len(accounts), 'unique_stock_stress_cases': len(stress),
        'planned_stock_stress_cases': len(expected), 'blocked_stress_cases': list(blocked_stress.values()),
        'source_summary_sha256': sha(REPORT / 'results-summary.json'),
        'benchmark_results_sha256': sha(REPORT / 'benchmark-results.json'),
        'x6_results_sha256': sha(REPORT / 'x6-results.json'),
        'av_assessment_sha256': sha(WORK / 'final-av-assessment.json'),
        'formal_purchase_enabled': False, 'policy_changed': False,
        'failed_main_attempts_retained': len(summary['failed_attempts']),
        'failed_stress_attempts_retained': len(list((WORK / 'stress-failures').glob('*/*.json'))),
        'tables': {p.name: sha(p) for p in [REPORT / 'tables/all-stock-daily.csv',
                  REPORT / 'tables/all-stock-ten-session.csv', REPORT / 'tables/all-stock-annual.csv',
                  REPORT / 'tables/stress-comparison.csv', REPORT / 'tables/matrix-status.csv']}})
    print('REPORT RENDERED', len(accounts), 'main', len(stress), 'stress', len(ten), 'ten-session rows', flush=True)


if __name__ == '__main__':
    run()
