"""Render the risk supplement from computed, source-bound diagnostics."""
import csv
from pathlib import Path

from a_share_portfolio_io import read_json, atomic_write_json
from a_share_portfolio_validation_diagnostics import OUT, ROOT, BASE, CANDIDATE, account_key


def run():
    data = read_json(OUT / 'metrics.json')
    accounts = {r['account']: r for r in data['accounts']}
    accounts['CSI300_PRICE'] = data['benchmark']
    values = {}

    def table(headers, rows, source):
        lines = ['|' + '|'.join(headers) + '|', '|' + '|'.join(['---'] * len(headers)) + '|']
        for label, cells in rows:
            rendered = []
            for header, (value, style) in zip(headers[1:], cells):
                cell = format(value, style)
                rendered.append(cell)
                values[label + ' · ' + header] = {
                    'unrounded_value': value,
                    'published_value': float(cell.rstrip('%')),
                    'source': source,
                    'format': style,
                }
            lines.append('|' + '|'.join([label] + rendered) + '|')
        return '\n'.join(lines)

    specs = [
        ('原I／五基点', account_key(BASE, 5, 0)),
        ('低换手候选／五基点', account_key(CANDIDATE, 5, 0)),
        ('低换手候选／十基点', account_key(CANDIDATE, 10, 0)),
        ('主网格收益最高／五基点', account_key('D10_R30_C2_KEEP_SHARES', 5, 0)),
        ('连续逐年选参／五基点', account_key('ANNUAL_WALK_FORWARD', 5, 0)),
        ('三十日偏移两格／五基点', account_key('D30_R20_C0_KEEP_SHARES', 5, 2)),
        ('沪深300价格指数', 'CSI300_PRICE'),
    ]
    columns = [('累计净收益', 'net_total_return', '+.2%'), ('年化收益', 'annualized_return', '+.2%'),
               ('最大回撤', 'maximum_drawdown', '.2%'), ('夏普／零利率', 'sharpe_rf0', '.3f'),
               ('夏普／假设年利率百分之二', 'sharpe_assumed_rf2pct', '.3f'),
               ('Sortino', 'sortino_target0', '.3f'), ('Calmar', 'calmar', '.3f')]
    metrics_table = table(['比较对象'] + [c[0] for c in columns],
                          [(label, [(accounts[key][field], fmt) for _, field, fmt in columns]) for label, key in specs],
                          'metrics.json; source_file_sha256 links each account to unchanged sealed daily NAV')
    rolling = {r['account']: r for r in csv.DictReader((OUT / 'rolling-252-summary.csv').open())}
    rolling_table = table(['滚动年度窗口', '最低夏普', '中位夏普', '最高夏普', '负夏普窗口占比'],
                          [(label, [(float(rolling[key][f]), style) for f, style in
                                    [('min_sharpe_rf0', '.3f'), ('median_sharpe_rf0', '.3f'),
                                     ('max_sharpe_rf0', '.3f'), ('negative_sharpe_fraction', '.2%')]])
                           for label, key in specs[:2] + specs[3:4]], 'rolling-252-summary.csv')
    intervals = read_json(OUT / 'paired-sharpe-intervals.json')
    interval_table = table(['候选减原I的夏普差', '区间下端', '区间上端'],
                           [(f"单边{a['slippage_bps']}基点／区块{a['block_sessions']}日",
                             [(a['candidate_minus_baseline_sharpe_95_interval'][0], '.3f'),
                              (a['candidate_minus_baseline_sharpe_95_interval'][1], '.3f')]) for a in intervals],
                           'paired-sharpe-intervals.json; paired circular time blocks; unadjusted post-selection intervals')
    diagnostic = {r['account']: r for r in read_json(OUT / 'stationarity-and-dependence.json') if r['window'] == 'FULL'}
    serial_table = table(['收益序列', '二十阶Ljung–Box原始p值'],
                         [(label, [(diagnostic[key]['ljung_box_returns_lag20_pvalue'], '.4f')])
                          for label, key in specs[:2] + specs[-1:]], 'stationarity-and-dependence.json; FULL; unadjusted descriptive p-values')
    old = ROOT / 'docs/evaluation/2026-09-06-berkshire-parameter-search-v7'
    source = read_json(old / 'grid-comparison.json')['summaries'] + read_json(old / 'stress-comparison.json')['summaries']
    phases = [next(r for r in source if r['parameter_id'] == 'D30_R20_C0_KEEP_SHARES'
                   and r['slippage_bps'] == 5 and r['phase_grid_offset'] == n) for n in range(3)]
    phase_table = table(['同一三十日规则的调仓起点', '累计净收益', '年化收益', '最大回撤'],
                        [(f'偏移{n}个十交易日网格', [(r['net_total_return'], '+.2%'),
                                                    (r['annualized_return'], '+.2%'),
                                                    (r['maximum_drawdown'], '.2%')]) for n, r in enumerate(phases)],
                        '../2026-09-06-berkshire-parameter-search-v7/{grid,stress}-comparison.json')
    body = f'''# 夏普、平稳性、过拟合与架构评估补充报告

报告于2026-09-06完成；净值统计区间为2020-08-17至2026-03-17。数据截止不代表已经更新到报告当天。本文依据已封存的历史模拟账户，不是券商实盘成绩。

**结论：应该加入这些检验。项目已经有可追溯的研究和结算基础，但风险调整后的收益仍弱，现有证据不足以固定一套“已证明盈利”的最终交易参数。保留简洁的确定性主路径；优先检验选股增量、持仓数量与执行效率，暂不增加Agent自由裁决或自动反复寻优。**

本次已将具体协议补进[下一阶段实施清单](../2026-09-06-berkshire-parameter-search-v7/NEXT_STEPS.md)。下表是新补算的历史指标；清单中的个股均值回归、趋势新公式、持仓数量扩展、DSR/PBO与更多成交冲击尚未运行，没有新策略收益可以引用。

## 一、本次实际完成了什么

对全部二百五十九个既有账户，逐一读取原日账本，计算日收益、夏普、Sortino、Calmar、信息比率、跟踪误差与beta，并输出年度和完整滚动窗口。每个账户有一千三百五十个同日对齐的日收益观察；净值、原费用、选股与订单都没有改动。

另对七个指定账户情景与沪深300价格指数，按全期、截至二〇二二年及从二〇二三年开始三个区间，共完成二十四组序列诊断；对候选与原I的夏普差，完成两档成本、两种连续区块长度的配对区间。协议登记在计算之前，但账户结果早已被观察，所以这是**事后补充诊断**。

## 二、夏普补齐后，风险收益依然不够有说服力

{metrics_table}

“五/十基点”指单边滑点情景，账户另有原登记佣金、最低佣金、印花税、过户费与税务结算。候选为 `D20_R20_C2_KEEP_SHARES`：二十交易日复核，前十新买、前二十保留，每行业最多两只目标，旧仓保留股数。主网格收益最高为 `D10_R30_C2_KEEP_SHARES`，是全期事后收益优胜者；三十日偏移案例也是已观察的敏感性情景，不是新增推荐。

夏普使用日算术超额收益均值除以日样本标准差，再乘以一年二百五十二个交易日的平方根。主列利率为零；第二列是假设固定年利率百分之二的机会成本情景，尚无真实历史无风险利率序列。不能用年化复合收益直接除以波动率。[Sharpe 定义](https://web.stanford.edu/~wfsharpe/art/sr/sr.htm)

因此，价格指数虽然累计收益为负，零利率夏普仍可能略正：算术平均收益与复合净值受波动影响的方式不同，不是把亏损改成了盈利。原报告波动率使用总体标准差，本次夏普按样本标准差计算；这点口径差异已经明确换算复核，原报告没有被改写。

候选的年化收益约为四个多百分点，却经历超过三成回撤；这不构成令人满意的绝对收益方案。它比本区间价格指数好，也不等于已经证明相对全收益指数、可投资指数产品或同风险组合有稳定Alpha。现有行业约束只限制目标只数，旧仓漂移仍可造成较大单股风险。

## 三、全期一个夏普会掩盖什么

每个账户有一千零九十九个完整的二百五十二交易日滚动窗口，逐日滑动。它们高度重叠，以下比例仅描述历史路径。

{rolling_table}

候选仍有相当多的滚动窗口风险收益较差。不能把最好一年的夏普当作长期能力，也不能把负窗口占比解读成下一年亏损的概率。

使用配对连续时间块、每种情景两千次重采样得到的百分之九十五区间如下。单位为夏普比率之差，不是收益百分点。

{interval_table}

这些区间全部跨零，说明现有样本仍无法可靠区分两者的风险调整优势。区块方法保留部分时间依赖，但假设仍有限，而且区间没有消除挑选候选后的偏差，不能据此宣称独立样本外显著。常规夏普的年化和统计推断会受到自相关影响，应同时报告依赖诊断。[Lo 的研究说明](https://alo.mit.edu/publications/page/18/)

## 四、平稳性：我们已经知道什么，还不知道什么

指定账户的全期日收益在本次ADF设定下拒绝单位根，KPSS未拒绝水平平稳；但对数账户净值在含趋势项设定下没有获得趋势平稳支持。这里检验的是账户序列，**没有检验每只股票价格是否适合均值回归**。

ADF原假设是单位根，KPSS原假设是水平或趋势平稳；二者的不拒绝结论不是证明。原始统计量、滞后阶数、分段结果和边界警告均已保存，不把数值下溢的p值零解释为精确概率零，也不把KPSS返回的表格边界当成精确p值。[ADF 文档](https://www.statsmodels.org/stable/generated/statsmodels.tsa.stattools.adfuller.html)、[KPSS 文档](https://www.statsmodels.org/stable/generated/statsmodels.tsa.stattools.kpss.html)

{serial_table}

候选日收益存在需要关注的序列依赖；指定账户的平方收益还呈现很强的相关性，提示波动聚集。这不单独证明收益非平稳，因为平稳过程也可能有条件波动变化。上表是未调整的探索性p值，不能拿其中一个显著结果当作已通过完整多重检验。

因此需要分别做“序列性质”“收益能力”“市场状态变化”三类验证。下一步对个股的均值回归研究，应定义可解释的行业相对收益或价差，并只用过去窗口估计；检验协整和回复速度时还需正确的模型前提。跌幅大、低于均线或者ADF通过，都不是买入理由本身。

## 五、为什么别人能有七成收益，我们却一般

目前没有用户所指具体策略的完整规则和账本，无法判定那些收益是否可靠。先区分累计、年化、某一年、单笔交易、毛收益和整个资金账户，再比较日期、风险、费用、杠杆、现金、股票范围和历史可买卖性。一个长期累计收益数字，不能直接与另一个策略的年化相比。

本项目自己就有很好的警示例子。以下三条是同一 `D30_R20_C0_KEEP_SHARES` 规则，只改变调仓起点，现金从同一全期起点持续核算：

{phase_table}

偏移两格的累计收益超过七成，但年化约一成；若把它作为唯一展示结果，项目看起来会好很多。它依然受起点选择影响，不能事后将这个起点追认成原来的最优设计。收益超过七成可以是真实回测结果，**单独这个数字却无法区分有优势的策略与挑出来的好路径**。

同理，本阶段样本包含较长的困难市场时期，沪深300价格指数全期下跌。它与只覆盖强势年份的策略不直接可比。若别人使用小微盘、不同市场、杠杆或更高仓位，也需先匹配暴露，不能把风格溢价全部称为选股Alpha。中国股票因子的构造还具有市场特征，历史文献可以帮助设计对照，不能机械套用旧样本结论。[中国规模与价值研究](https://www.nber.org/papers/w24458)

## 六、是不是“保留十只然后轮换”导致差距

**可能是部分原因，但目前不能单独归因于十只。** 十只只规定数量上限；现有候选的实际平均持股数不足九只、平均股票仓位约八成，行业容量、整手、买入名次限制和保留规则共同影响资金利用率。

减少换手确实修复了一部分摩擦。上一轮逐笔分解显示，候选的交易费用约减半，但在各自观察到的路径上，加回费用后的损益反而比原I略低。对候选中的不少亏损股票，损失本身明显超过费用。因此不能把所有亏损都归因于手续费，也不能认为调好保留名次就能补出选股优势。完整数值见[原报告根因分析](../2026-09-06-berkshire-parameter-search-v7/FINAL_REPORT.md)。

十只的另一个问题是集中与结果不均衡；现有候选单股权重曾接近两成，一只大赢家贡献了相当大部分净利润。扩大到二十或四十只可能降低个股风险，也可能把低排名、低质量信号纳入；小资金分散后，最低佣金和整手约束可能更重。收益不一定随持股数增加。

正确对照是固定排序、日期、周期、保留比例、费用和行业约束，逐项改变持股数，然后记录实际仓位、集中度与扣费收益。不能同时改持股数和调仓频率，再把差额归因于其中一项。现有Top40封存数据可以先支持五/十/二十只与Top2N缓冲对照；更大组合需要更多排名证据，清单已写明。

## 七、按量化交易研究标准评估整体项目

|评估维度|目前判断|对应行动|
|---|---|---|
|研究身份与可追溯性|有批准fork、冻结名单、输入指纹和保留失败记录的基础|保持同一来源与代码链，规则变化另建实验版本|
|收益核算|已经有现金、股数、费用、公司行动与真实价格的连续对账|继续补齐基准和历史行业缺口，扩展日期前先验收数据|
|选股能力|确定性排序可作为基线，稳定的短中期净增量仍不足|优先测趋势/反转和质量价值的少量可解释挑战者|
|组合效率|持仓缓冲和减少旧仓调整能降低部分成本|单独识别持股数、换手、现金与风险上限的贡献|
|风险调整后回报|当前夏普、Calmar与回撤组合缺乏吸引力|不以跑赢一个下跌的价格指数作为唯一目标|
|统计证据|已有开发诊断，尚无完整跨试验选择校正和独立前向证据|补试验总账、DSR/PBO的适用诊断，冻结规则积累新日期|
|实用性|能形成可解释候选、模拟操作与风险研究材料|尚不足以直接把历史Top10当成现在的建仓清单|

当前最合理的架构仍是 **PIT与来源核验 → 原生质量资格 → 固定可审计排序 → 候选与旧仓缓冲 → 资金和风险约束 → 次日可成交计划 → 连续账户与验证报告**。平稳性、过拟合、鲁棒性和压力测试属于验证层；只有证明增量后，某个统计结果才可以进入实时交易规则。

五角色研究和唯一负责人可用于核实公司事实、行业变化及反证，现有证据不支持让它们成为每次排序和交易的必经自由裁决层。K1/K3的趋势相关通道是当前基线，不是完整的盈利保证。冠军策略可复核的组件应进入同资金对照，冠军本人或比赛的业绩不能转移为本项目的证明。

我的下一步推荐是：先补全收益基准和统一验证合同；在同一组合规则下测试少量趋势/反转选股假设；随后做数量与执行对照，保留失败结果；最后冻结规则进入新日期的模拟。先把“收益来自哪里、为什么能持续、实际如何成交”回答清楚，再决定交易参数。正式购买门继续关闭，当前生效政策不被本次文档自动替换。

## 八、复现与本次边界

- [更新后的实施清单](../2026-09-06-berkshire-parameter-search-v7/NEXT_STEPS.md)：逐项协议、数据前提、已做/待做范围与升级依据。
- [全部账户指标](risk-metrics-all-259.csv)、[年度指标](annual-risk-metrics.csv)、[滚动窗口摘要](rolling-252-summary.csv)：同时披露全部已完成账户。
- [平稳性与依赖诊断](stationarity-and-dependence.json)、[配对夏普区间](paired-sharpe-intervals.json)：含完整设定与边界。
- [诊断协议](protocol.json)、[计算检查](calculation-checks.json)、[报告核验](report-audit.json)、[修订记录](amendment-manifest.json)：连接原始账户、旧文档和本次补充。

诊断程序位于批准fork的 `tools/a_share_portfolio_validation_diagnostics.py`。本次没有新增模型调用、实时名单、订单或新因子回测；原报告与净值不重算覆盖。计算器的初次一致性检查因旧版总体标准差与新版样本标准差的口径不同而停止，原因、原程序与修正指纹保留在 `attempts/` 和 `code-repair-receipt.json`；修正没有改变登记的夏普公式。
'''
    (OUT / 'REVIEW.md').write_text(body)
    atomic_write_json(OUT / 'report-numeric-sources.json', values)
    print('Rendered risk review with', len(values), 'source-bound table facts')


if __name__ == '__main__':
    run()
