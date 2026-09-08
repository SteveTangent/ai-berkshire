"""Write the final development report from independently recomputed account data."""
import argparse
import csv
from datetime import datetime
from pathlib import Path
import hashlib
import json
import math
from a_share_portfolio_io import read_json,read_gzip_json,atomic_write_json,digest
from a_share_portfolio_parameter_search import paths,FORK,raw_input


def build(config_path):
    config=read_json(config_path);work,report=paths(config)
    grid=read_json(work/'grid-comparison.json');stress=read_json(work/'stress-comparison.json')
    selection=read_json(work/'selection.json');risks=read_json(report/'risk-diagnostics.json')
    attribution=read_json(report/'selected-attribution.json');tests=read_json(report/'statistical-checks.json')
    assert grid['status']==stress['status']=='COMPLETE'
    allstats=grid['summaries']+stress['summaries'];cache={};verified=[]
    def metrics(s):
        path=work/s['result_path'];sha=hashlib.sha256(path.read_bytes()).hexdigest()
        assert sha==s['result_file_sha256']
        r=read_gzip_json(path);rows=r['daily'];nav=[float(x['equity']) for x in rows]
        peak=nav[0];dd=0
        for v in nav:peak=max(peak,v);dd=min(dd,v/peak-1)
        elapsed=(datetime.strptime(rows[-1]['day'],'%Y%m%d')-datetime.strptime(rows[0]['day'],'%Y%m%d')).days
        fills=[o for o in r['orders'] if float(o['filled_qty'])>0]
        values={'net_total_return':nav[-1]/nav[0]-1,'annualized_return':(nav[-1]/nav[0])**(365.25/elapsed)-1,
            'maximum_drawdown':dd,'ending_nav_cny':nav[-1],'filled_orders':len(fills),
            'trading_costs_cny':sum(float(o['fees']['total']) for o in fills),
            'turnover_both_sides_cny':sum(float(o['notional']) for o in fills)}
        for key,val in values.items():assert math.isclose(val,s[key],rel_tol=1e-11,abs_tol=1e-7),(s['result_path'],key)
        annual={};prior=nav[0]
        for year in sorted({x['day'][:4] for x in rows}):
            last=[x for x in rows if x['day'].startswith(year)][-1];end=float(last['equity'])
            annual[year]=end/prior-1;prior=end
        for a in s['calendar_year_returns']:assert abs(annual[a['year']]-a['return'])<1e-12
        before=[x for x in rows if x['day']<'20230101'][-1]
        values['from_2023_return']=nav[-1]/float(before['equity'])-1
        values['annual']=annual;values['average_exposure']=s['average_exposure']
        values['source']=str(path);values['net_pnl_cny']=nav[-1]-nav[0]
        values['observed_path_before_expenses']=values['net_pnl_cny']+values['trading_costs_cny']
        values['raw']=r
        verified.append({'result_path':s['result_path'],'file_sha256':sha,'status':'INDEPENDENT_METRICS_EQUAL','daily_marks':len(nav)})
        return values
    for s in allstats:
        group=s['result_path'].split('/')[1]
        cache[(s['parameter_id'],int(s['slippage_bps']),s['phase_grid_offset'],group)]=metrics(s)
    base='D10_R20_C0_TARGET';candidate=selection['recommended']['parameter_id'];winner=selection['retrospective_max_return'];walk='ANNUAL_WALK_FORWARD'
    assert candidate=='D20_R20_C2_KEEP_SHARES' and winner=='D10_R30_C2_KEEP_SHARES' and len(allstats)==259,'This narrative is specific to the completed v7 experiment.'
    def M(ident,bps=5,phase=0):
        group='walk-forward' if ident==walk else 'phase' if phase else 'stress' if bps==20 else 'grid'
        return cache[(ident,bps,phase,group)]
    def R(ident):
        return next(r for r in risks if r['parameter_id']==ident and r['slippage_bps']==5 and r['phase']==0 and r['group']=='grid')
    data=read_gzip_json(raw_input(config)[0]);bm={r['trade_date']:float(r['close']) for r in data['benchmark_daily']}
    days=[r['day'] for r in M(base)['raw']['daily']];vals=[bm[d] for d in days]
    bret=vals[-1]/vals[0]-1;bpeak=vals[0];bdd=0
    for v in vals:bpeak=max(bpeak,v);bdd=min(bdd,v/bpeak-1)
    elapsed=(datetime.strptime(days[-1],'%Y%m%d')-datetime.strptime(days[0],'%Y%m%d')).days
    bcagr=(1+bret)**(365.25/elapsed)-1;bannual={};prior=vals[0]
    for year in sorted({d[:4] for d in days}):
        end=bm[[d for d in days if d.startswith(year)][-1]];bannual[year]=end/prior-1;prior=end
    bsource=str(raw_input(config)[0])+' benchmark_daily.close'
    b2023=bm[days[-1]]/bm[[d for d in days if d<'20230101'][-1]]-1
    assertions=[];numeric={}
    class N:
        def __init__(self,value,fmt,source):
            self.value=float(value);self.source=source;self.fmt=fmt
        def text(self):
            if self.fmt=='pct':return f'{self.value*100:+.2f}%'
            if self.fmt=='weight':return f'{self.value*100:.2f}%'
            if self.fmt=='int':return f'{self.value:.0f}'
            if self.fmt=='p':return f'{self.value:.4f}'
            return f'{self.value:,.2f}'
        def fetched(self):
            # Compare the published precision; full unrounded value is retained.
            return float(self.text().replace(',','').replace('%',''))
    def n(ident,key,bps=5,phase=0,fmt='pct'):
        m=M(ident,bps,phase);return N(m[key],fmt,m['source']+' independently recomputed '+key)
    def table(headers,rows):
        out=['|'+'|'.join(headers)+'|','|'+'|'.join(['---']*len(headers))+'|']
        for row in rows:
            cells=[]
            for i,c in enumerate(row):
                if isinstance(c,N):
                    label=f'{row[0]} · {headers[i]}'
                    if label in numeric:assert numeric[label]['published_precision_value']==c.fetched(),label
                    numeric[label]={'unrounded_value':c.value,'published_precision_value':c.fetched(),'source':c.source}
                    cells.append(c.text())
                else:cells.append(str(c))
            out.append('|'+'|'.join(cells)+'|')
        return '\n'.join(out)
    main=table(['方案','5基点净收益','10基点净收益','20基点净收益','5基点年化','5基点最大回撤','5基点交易费（元）','成交订单数'],[
        [label,n(i,'net_total_return'),n(i,'net_total_return',10),n(i,'net_total_return',20),n(i,'annualized_return'),n(i,'maximum_drawdown'),n(i,'trading_costs_cny',fmt='num'),n(i,'filled_orders',fmt='int')]
        for label,i in [('原I：十日、保留二十、等权',base),('研究候选：二十日、保留二十、行业限额、保留股数',candidate),('主网格最高：十日、保留三十、行业限额、保留股数',winner),('按上一年结果逐年选参',walk)]]
        +[['沪深300价格指数',N(bret,'pct',bsource),'同一指数','同一指数',N(bcagr,'pct',bsource),N(bdd,'pct',bsource),'未计交易费','不适用']])
    annual=table(['年度','原I','研究候选','主网格最高','逐年选参','沪深300价格指数'],[
        ['公历'+year+'年'+('（部分）' if year in ('2020','2026') else '')]+[N(M(i)['annual'][year],'pct',M(i)['source']+' year-end NAV ratios '+year) for i in (base,candidate,winner,walk)]+[N(bannual[year],'pct',bsource+' year-end ratios '+year)]
        for year in sorted(bannual)])
    recent=table(['近段方案','2023起累计净收益（5基点）','2023起累计净收益（10基点）'],[
        [label,n(i,'from_2023_return'),n(i,'from_2023_return',10)] for label,i in [('原I近段',base),('研究候选近段',candidate),('主网格最高近段',winner),('逐年选参近段',walk)]]
        +[['沪深300近段',N(b2023,'pct',bsource+' 20221230 to 20260317'),'同一指数']])
    ids=lambda d,r,c,mode:f'D{d:02}_R{r:02}_C{c}_{mode}'
    neighborhood=table(['复核频率（行业限额＋保留股数）','保留前10','保留前15','保留前20','保留前30','保留前40'],[
        [f'{d}交易日复核']+[n(ids(d,r,2,'KEEP_SHARES'),'net_total_return',10) for r in (10,15,20,30,40)] for d in (10,20,30)])
    modes=table(['二十日、保留二十的规则','5基点净收益','10基点净收益','5基点交易费（元）','5基点最大回撤'],[
        [label,n(i,'net_total_return'),n(i,'net_total_return',10),n(i,'trading_costs_cny',fmt='num'),n(i,'maximum_drawdown')]
        for label,i in [
            ('不限制行业、每次等权',ids(20,20,0,'TARGET')),
            ('不限制行业、保留股数',ids(20,20,0,'KEEP_SHARES')),
            ('行业最多两只、每次等权',ids(20,20,2,'TARGET')),
            ('行业最多两只、不交易带',ids(20,20,2,'BAND_2PP')),
            ('行业最多两只、保留股数',candidate),
            ('行业最多两只、未涨过首买价不补买',ids(20,20,2,'NO_LOSS_TOPUP'))]])
    phase_rows=[]
    for i,label in [(candidate,'二十日、保留二十、限行业、保留股数'),('D30_R20_C0_KEEP_SHARES','三十日、保留二十、不限行业、保留股数'),('D30_R30_C0_NO_LOSS_TOPUP','三十日、保留三十、不限行业、限制补买')]:
        count=2 if i==candidate else 3
        for phase in range(count):
            phase_rows.append([label+f'／偏移{phase*10}交易日',n(i,'net_total_return',5,phase),n(i,'net_total_return',10,phase),n(i,'maximum_drawdown',5,phase)])
    phases=table(['同一规则、不同起点','5基点净收益','10基点净收益','5基点最大回撤'],phase_rows)
    cost=table(['资金分解（5基点）','观察路径加回交易费的损益（元）','交易费用（元）','最终净损益（元）'],[
        [label,n(i,'observed_path_before_expenses',fmt='num'),n(i,'trading_costs_cny',fmt='num'),n(i,'net_pnl_cny',fmt='num')]
        for label,i in [('原I资金路径',base),('研究候选资金路径',candidate),('主网格最高资金路径',winner)]])
    risk=table(['持仓风险（5基点）','持有时长中位数（交易日）','平均持股只数','旧仓补买订单','小额订单不超过2500元','最高行业仓位','最高单股仓位'],[
        [label,N(R(i)['median_marked_holding_sessions'],'num','risk-diagnostics.json '+i),N(R(i)['average_position_count'],'num','risk-diagnostics.json '+i),N(R(i)['old_position_adds'],'int','risk-diagnostics.json '+i),N(R(i)['small_orders_notional_le_2500'],'int','risk-diagnostics.json '+i),N(R(i)['maximum_industry']['weight'],'weight','risk-diagnostics.json '+i),N(R(i)['maximum_single_stock']['weight'],'weight','risk-diagnostics.json '+i)]
        for label,i in [('原I持仓',base),('研究候选持仓',candidate),('主网格最高持仓',winner)]])
    bysector={(r['parameter_id'],r['industry_code']):r for r in attribution['industry_code']}
    sector=table(['行业净贡献（元）','原I行业损益','研究候选行业损益'],[
        [bysector[(candidate,code)]['industry_name'],N(float(bysector[(base,code)]['net_pnl_cny']),'num','selected-industry_code-attribution.csv '+base+' '+code),N(float(bysector[(candidate,code)]['net_pnl_cny']),'num','selected-industry_code-attribution.csv '+candidate+' '+code)]
        for code in ('38','35','30','39','72','21','34')])
    names={r['symbol']:r['name'] for r in csv.DictReader((report.parent/'2026-09-06-berkshire-stock-industry-diagnostic/stock-attribution.csv').open())}
    bystock={(r['parameter_id'],r['symbol']):r for r in attribution['symbol']}
    stockrows=[r for r in attribution['symbol'] if r['parameter_id']==candidate]
    assert len(stockrows)==336 and sum(float(r['net_pnl_cny'])<0 for r in stockrows)==174
    assert sum(float(r['net_pnl_cny'])+float(r['trading_cost_cny'])<0 for r in stockrows)==168
    ordered=sorted(stockrows,key=lambda r:float(r['net_pnl_cny']))
    stock=table(['候选重点股票','代码','候选全期净贡献（元）','该股票交易费用（元）'],[
        [names.get(r['symbol'],r['symbol']),r['symbol'],N(float(r['net_pnl_cny']),'num','selected-symbol-attribution.csv '+candidate+' '+r['symbol']),N(float(r['trading_cost_cny']),'num','selected-symbol-attribution.csv '+candidate+' '+r['symbol'])]
        for r in ordered[:5]+list(reversed(ordered[-3:]))])
    regimes=table(['前一复核已知的市场状态','原I净贡献（元）','研究候选净贡献（元）'],[
        [label]+[N(float(next(r['net_pnl_cny'] for r in attribution['regime'] if r['parameter_id']==i and r['regime']==state)),'num','selected-regime-attribution.csv '+i+' '+state) for i in (base,candidate)]
        for state,label in [('RISK_ON','偏强'),('NEUTRAL','中性'),('RISK_OFF','偏弱')]])
    family=table(['整组搜索的均值检验','区块长度（十日窗口）','重复次数','家族p值'],[
        [f"{r['slippage_bps']}基点／区块{r['block_windows']}",N(r['block_windows'],'int','statistical-checks.json'),N(r['repetitions'],'int','statistical-checks.json'),N(r['family_p_value'],'p','statistical-checks.json joint centered circular block bootstrap')]
        for r in tests['family_tests']])
    cost_reduction=1-M(candidate)['trading_costs_cny']/M(base)['trading_costs_cny']
    fill_reduction=1-M(candidate)['filled_orders']/M(base)['filled_orders']
    topstock=float(ordered[-1]['net_pnl_cny']);topshare=topstock/M(candidate)['net_pnl_cny']
    selection_rows=[]
    for cutoff,item in selection['annual_and_full_choices'].items():
        if cutoff not in config['selection']['annual_training_cutoffs']:continue
        ident=item['chosen']['parameter_id'] if item['chosen'] else 'CASH'
        selection_rows.append([cutoff[:4]+'年末',ident,str(int(cutoff[:4])+1)+'年'])
    selection_table=table(['训练截止','算法选择的参数编号','应用年度'],selection_rows)
    text=f"""# A股参数搜索最终报告与实施建议

研究完成日：2026-09-06。回测区间：2020-08-17至2026-03-17。全部结果来自已知历史的开发实验；没有实盘订单或模型调用。

## 一、我建议怎样固定下一阶段

**下一阶段优先验证“20交易日复核＋前10新买＋前20保留＋每行业最多2只＋旧仓保留股数”。保留原I作为固定对照，停止自动逐年追逐最佳参数。当前证据支持减少无效交易，仍不足以固定为可直接建仓的最终盈利策略。**

候选编号为 {candidate}。它由预先登记的选择规则，仅使用截至2025年末的历史选出，2026收益没有参与这次选择。主网格全期收益最高的是 {winner}；“收益最高”仅指固定主起点的240个主要账户，不能概括后面全部起点压力试验。

研究候选相较原I的交易费用少约 {cost_reduction:.2%}、成交订单数少约 {fill_reduction:.2%}。但候选最大回撤仍超过三成，而且逐年重新选参的连续账户表现较差。因此我推荐冻结一组低换手研究候选，与原I并行积累新证据；不启动自动年度寻优，不把历史最优点直接变成买单。

[候选规则快照](candidate-policy.json)已独立保存。既有唯一PRD、原推荐配置和已封存报告没有因本次搜索自动改写。此次更改的是研究候选，产品生效状态保持不变。

## 二、本次实际做了什么

主搜索为三种复核周期、五档保留排名、两种行业限额、四种旧仓处理方式，合计120组、240个主账户；另完成19个高成本、起点偏移与连续逐年选参账户，总计259个正式比较账户，全部完成。数据修复阶段的预检和失败尝试另行留存，不混入这个分母。

- 复核周期：10、20、30个交易日。每日仍记账、处理分红送股、重试待退出订单。
- 保留排名：前10、15、20、30、40名。新买始终只来自当次冻结前10名，最多十只目标持仓；第11名以后只可能保留旧仓。
- 行业限制：不限制，或每个PIT行业最多两只目标股票。旧仓优先，不能从前十以外找新股补足；不足十只留下现金。
- 旧仓处理：每次恢复一成目标、不交易带、保留股数、未超过首笔买入可比价格时不补买。最后一种不是按平均持仓成本判断，也不是完整的盈利加仓策略。

“前20保留”不是持有二十天。“20日复核”也不是保证每只股票恰好持有二十天。不交易带按复核收盘权重判断，落在8%—12%时保持原股数，区间外仍尝试恢复10%；保留股数则不做这类旧仓再平衡。新仓均受一成预算、现金和整手约束。

所有账户使用同一10万元起始资金、同一135个冻结日期、同一原生K1前40排名和同一历史区间。按复核日收盘信息生成目标，之后的可交易开盘执行。单边滑点分别为5、10基点，入围者追加20基点；另含佣金、最低佣金、当期印花税、过户费和分红税。停牌、涨跌停、成交能力、整手与现金约束按原已审计引擎执行。全期比较使用相同的135段十交易日收益，不能把三十日调仓误当成只有三十日收益可看。

## 三、收益到底改善了多少

下表均为真实历史数据驱动的模拟账户净收益，并非券商实盘收益。累计收益与年化分列；最大回撤使用逐日净值，终点为共同收盘估值而非强制平仓。

{main}

沪深300是本地原始**价格指数**，股票账户包含分红及相关税费；它不是含股息再投资的全收益基准，也不是扣除ETF费用后的可投资产品收益。候选本区间跑赢这个价格指数，不能据此承诺将来跑赢沪深300全收益或ETF。

![净值与回撤]({report.resolve()}/figures/nav-and-drawdown.png)

主网格最高方案的低成本累计收益更高，但在高成本下优势收缩明显。研究候选的收益对成本相对耐受，仍谈不上厚实的短期选股优势：20基点下的年化净收益很低，回撤并未同步降到低风险水平。

### 年度与较近阶段

{annual}

首尾年度不是全年。2026段只到三月中旬，不能据此推算全年收益。候选在2024年仍落后沪深300价格指数，2025年较强，这种年份差异不应被全期正收益遮住。

{recent}

近段是连续旧账户从2022年最后收盘到共同终点的收益，不是重新以十万元开一个账户。研究候选近段较强，但选参时已经看到了其中的大部分历史；这不是独立样本外胜利。

## 四、哪些参数值得保留，哪些不能简单外推

下面固定“行业最多两只＋保留旧仓股数”，看10基点成本下的累计净收益：

{neighborhood}

二十日组的前15、20、30名构成相近的参数区域，前40明显更弱；继续扩大保留范围可能拖延换出。十日组也存在可行邻域，并非二十日在任何情形下都更好。三十日主起点偏弱，但其起点压力结果差异极大，不能仅凭本表断言“三十日本身无效”。

再固定二十日复核、前二十保留，拆开行业限额和旧仓交易方式：

{modes}

行业限额和保留股数存在交互，不能把各自最好的数字相加。旧仓不交易带与保留股数在本轮相近；“未涨过首笔买入价不补买”没有稳定胜过保留股数。当前优先采用更直接的保留股数作为研究候选，不继续把不交易带扩成大量小数阈值。

![全部120组参数热图]({report.resolve()}/figures/parameter-heatmap.png)

完整主结果见[全参数表](all-parameters.csv)，热图展示的是统一10基点成本。单看最绿的一格会忽略成本、日期、邻域与选择偏差。

## 五、为什么不建议自动持续调参

预先登记的选择标准兼顾净收益、回撤、成本和邻近排名：取两档成本中较差的Calmar，再与相邻保留排名的中位值比较，取较低者；只接受两档净收益均为正且分数为正的候选。平分才看回撤、换手与稳定编号。它是本次研究的预定标准，不是所有投资者共同的最佳效用函数。

{selection_table}

连续逐年选参账户保持现金、股数和历史持仓延续，2022年以前使用原I，后续每年应用上一年末的选择；没有在年初重置资金。它比回头看、静态固定候选的累计收益更低、回撤更大，2024年尤其差。这是**反对将自动年度寻优直接上线**的重要证据。它没有证明任何一种调参方法都无效，但确实没有通过本轮实证检验。

### 调仓起点也属于重要风险

{phases}

偏移是把首个复核往后移动十或二十个交易日，后续沿该周期复核；共同起止点不变，初始等待期持现金。因此这是包含初始现金和后续调仓日历变化的整体压力，不是纯粹一个变量的收益因果估计。

二十日候选在两种起点下结果相对接近；部分三十日方案的偏移收益远高于主起点。**这些高收益偏移是看过结果后发现的压力结果，不是提前选出的推荐，不能挑其中最高的一条当最终架构业绩。**若研究分批错峰调仓，必须另行冻结起点、子账户资金和成本，实际跑出合成账户，不能平均几条曲线后假装已经测试。

### 参数搜索的统计限制

{family}

这些p值均不支持在通常显著性水平下宣称“120组里最佳十日平均增量已经显著优于原I”。检验是对本轮有限参数家族的联合居中循环区块重采样，比较十日配对均值；不是Calmar目标的显著性检验，不是DSR，也未涵盖项目历来其他试验。候选对原I的探索性配对区间同样跨零，详见[统计检查](statistical-checks.json)。

全部日期此前已被项目观察过。按时间顺序只用历史前缀选参，可以避免程序直接读取未来；它无法消除整个研究过程已经看过这些市场阶段的开发偏差。

## 六、根因：成本改善大于选股能力改善

{cost}

研究候选相对原I多赚约一万元，但在各自实际持仓路径上，加回交易费后的损益反而略低；账面改善主要体现为费用少付。这是逐笔对账成立的损益分解，**不是零成本反事实回测**，也不能把节约额解释成完全独立的因果效应：现金、价格、股数和后续仓位会随费用与规则共同改变。

{risk}

原I的主要问题是股票进出本身频繁，旧仓补仓只占一部分，单靠禁止少量补仓不可能修复全部成本。新候选减少完整换股次数，同时取消旧仓细小再平衡，更直接地降低最低佣金与买卖成本。

保留股数也有代价：候选单股最高实际权重接近两成。行业“两只”是目标只数上限，不是行业仓位严格不超过两成；实际最高行业权重仍超过两成。若以后加入单股权重上限、止盈或部分减仓，应新建对照，不能沿用这一版的收益。

### 行业与股票层面的变化

{sector}

这里是账户在行业中的净损益贡献，不是行业指数涨跌。减少集中度有帮助，但家具等行业仍有明显亏损，不能简单把旧亏损行业永久列入黑名单。行业归类沿用PIT官方分类；长期未更新的历史快照仍是数据限制。

{stock}

在研究候选实际交易过的336只股票中，174只全期累计净贡献为负；加回交易费用后仍有168只为负。这是“按股票汇总的胜负”，不是交易次数胜率。大元泵业一只的净贡献约占账户总净盈利的 {topshare:.2%}，说明盈利对少数大赢家依赖较高，不能只因删除某个亏损股或提前卖出就声称选股内核已修好。上述股票仅是历史归因实例，不是现在的买入名单。

候选中的中文传媒、中炬高新、海印股份、索菲亚、晨光股份，单股交易费用远小于其亏损，进一步说明费用并非全部根因。短期质量/趋势排序仍可能选到之后走弱的公司；“财务合格”不等于未来若干交易日价格会涨。

### 市场状态与所谓“情绪”

{regimes}

状态使用前一复核时点已知的市场价格与宽度信息。它不是新闻情绪测量；三个状态的天数、暴露、资本和机会集不同，所以不能直接拿人民币贡献当条件期望收益或情绪因果。候选在偏弱状态的合计损益接近平衡，仍不等于它有可靠的熊市防御。此前“偏弱时减半”有反弹踏空案例，相关证据继续保留在[原行业与状态诊断](../2026-09-06-berkshire-stock-industry-diagnostic/REPORT.md)。

下一步应检验相同平均仓位下的条件防御与常量低仓位，并区分行业配置与行业内选股。当前不把行业黑名单、情绪阈值、现金择时一起加入搜索。

## 七、公开研究和雪球怎样帮助修复

最值得吸收的是可检验的机制：买入和卖出用不同门槛、降低无效小单、根据A股特点检验价值与现金流。Novy-Marx与Velikov的[成本缓解研究](https://pure.psu.edu/en/publications/comparing-cost-mitigation-techniques/)支持检验不对称买卖门槛；Liu等的[中国规模与价值研究](https://www.nber.org/papers/w24458)支持本地化因子研究，均不能替代本项目净收益验证。

雪球作者讨论的[排名缓冲与保留股数](https://xueqiu.com/7083498723/347331935)、[红利策略优化](https://xueqiu.com/7083498723/339653784)，可以转化成实验假设。帖子直接访问受限，目前依据搜索可见正文；没有取得完整可复现数据或实盘凭证，不采纳其宣传收益。个股“低换手率因子”与账户“少换股、少交费”也必须区分。

来源、适用边界与每个假设的具体实验方式，见[论文与社区研究备忘录](RESEARCH_MEMO.md)。本轮已实际检验组合参数；新的盈利收益率、现金流、短期反转、行业权重防御尚未运行，不列为已证明有效的方法。

## 八、我推荐的架构与实施顺序

保留可追踪的Berkshire fork、PIT原始事实与原生质量资格；K1作为固定排序基线。研究候选使用本报告选出的组合规则，确定性账户引擎负责目标、订单约束、现金和逐日审计。五角色与唯一负责人继续作为按需事实核对、反证和解释，不作为必须经过的选股或交易决策环节。此前K3、冠军组件、Agent对照结果并没有因为这次参数搜索而失效，也没有因低换手改善而突然获得盈利证明。

K1和K3目前只能算可比较基线，不能称为足够厚的选股优势。冠军公开组件继续作为有限、可复现的挑战者；突破、收缩、趋势和分段建仓在A股的代理结果必须保留真实身份，不能宣称复制冠军的完整策略或比赛收益。既有结论见[上一轮完整报告](../2026-09-05-berkshire-ten-session-portfolio/FINAL_REPORT.md)。

具体实施按以下顺序：

1. **冻结本候选及原I对照。** 当前不要自动年年重选，不从压力测试中挑最高起点；新的复核日历也必须事前固定。
2. **先补证据基础。** 取得沪深300全收益及可投资基准；更新PIT行业与历史股票资格；扩展日期前检查公司行动、停牌、上市/退市和整手可交易性。价格指数超额与风格暴露分别报告。
3. **只增加少量选股内核挑战者。** 原K1、质量约束下的价值/现金流、质量约束下的短期反转各一条；先冻结数据口径、形成历史名单，再同日同资金同成本比较。不把多套新因子与120个组合参数同时自由交叉。
4. **需要加仓减仓时，单独验证。** 当前候选测试的是新建、保留股数和完整退出，不能声称已验证盈利加仓、止盈减仓或单股权重上限。优先先测一个明确的单股上限与保留股数对照，再决定是否扩大。
5. **用新日期检验。** 当期名单、信息截止、起点和订单计划事前封存，逐笔核对执行差异；已经用于选参的新日期随即归入开发集，不继续称作未见样本。只有净收益、成本耐受、风险与来源完整性一起满足事前验收标准，才讨论实盘用途。

可直接交接的工作包、输入、输出与验收标准见[下一阶段实施清单](NEXT_STEPS.md)。本轮未生成当前可建仓十股名单：研究数据止于三月，不能把旧名单冒充九月当前机会。

## 九、复核、数据修复与交付入口

所有259个正式账户都完成现金、股份、费用及原始收盘估值核对；新旧仓资格与行业目标边界亦逐次复核。原I与此前行业两只限额账户精确复现。额外的归因重放在每日层面满足“个股净贡献之和＝账户净值变化”，并与原账户逐日、逐笔完全相同。报告写入前又独立重算净收益、年化、最大回撤、年度收益、成交次数和交易费，数值相符。

新增测试及相关账户引擎检查的实际结果见[测试记录](tests.txt)。数字核验和文件指纹见[报告数值审计](report-audit.json)、[独立收益复算](independent-metrics-verification.json)与[交付清单](delivery-manifest.json)。这些检查证明本地记录与计算一致，不证明行情供应商永不出错或未来存在Alpha。

扩大持仓周期和偏移起点暴露了十一处公司行动缺口。本轮依据发行人公告补充差异化分红、特别股息、送转股税务或重复行处理；原始数据、旧报告和失败输出均保留在各自版本中。补证仅进入结算，不把事后公告内容反灌历史选股。详情和来源见[来源修复说明](SOURCE_REPAIR_NOTES.md)、各source-repair回执及[未受修正影响账户的复用证明](source-equivalent-reuse.json)。

### 直接查看结果

- [所有主参数收益与风险](all-parameters.csv)、[所有年度收益](all-annual-returns.csv)、[全部十交易日收益](all-ten-session-returns.csv)。
- [逐日日账本](all-daily-ledgers.csv.gz)、[主账户成交订单](all-filled-orders.csv.gz)、[压力测试汇总](stress-summary.csv)及[压力账户完整记录](stress-comparison.json)。
- [持仓与费用风险](risk-diagnostics.csv)、[阶段收益](segment-returns.csv)、[个股净贡献](selected-symbol-attribution.csv)、[行业净贡献](selected-industry_code-attribution.csv)、[每日净贡献](selected-daily-attribution.csv.gz)。
- [各年训练选择与邻域](training-rankings.csv)、[选择快照](selection.json)、[原始实施登记](IMPLEMENTATION_PLAN.md)和[实验注册](registration.json)。

### 脚本及复现

搜索脚本为 [a_share_portfolio_parameter_search.py]({FORK}/tools/a_share_portfolio_parameter_search.py)，选择及压力脚本为 [a_share_portfolio_parameter_analysis.py]({FORK}/tools/a_share_portfolio_parameter_analysis.py)，本次最终配置为 [v7配置]({config_path.resolve()})。

从项目根目录运行以下命令，已完成账户会检查指纹后复用；部分失败不能伪装成完整网格。若更改参数或数据，复制为新的配置与实验目录，先写实施方案并register，禁止覆盖已封存运行结果。

    .venv/bin/python third_party/ai-berkshire/tools/a_share_portfolio_parameter_search.py run --config third_party/ai-berkshire/config/a_share_portfolio_parameter_search_20260906_v7.json
    .venv/bin/python third_party/ai-berkshire/tools/a_share_portfolio_parameter_analysis.py analyze --config third_party/ai-berkshire/config/a_share_portfolio_parameter_search_20260906_v7.json
    .venv/bin/python third_party/ai-berkshire/tools/a_share_portfolio_parameter_analysis.py stress --config third_party/ai-berkshire/config/a_share_portfolio_parameter_search_20260906_v7.json

实际执行身份：上游xbtlin/ai-berkshire固定提交58d09b1c825f3531ae3eace7d1216560511520b2；可追踪fork基础提交8ae32dfab0eda6ee29a75a5903984260f1f0e274，工作区新增代码另以指纹绑定。不是ASV3代理、并未调用ASV3运行时。最终注册内容摘要为 {grid['registration_sha256']}；数据版本与程序指纹完整列于登记与交付清单。
"""
    (report/'FINAL_REPORT.md').write_text(text)
    atomic_write_json(report/'report-numeric-sources.json',numeric)
    atomic_write_json(report/'independent-metrics-verification.json',{'status':'PASS','accounts':verified,
        'method':'Recompute from saved daily NAV and actual filled orders without calling statistics_for or prefix_metrics; compare all totals, annual returns, CAGR, drawdown, turnover, fees and fill counts.',
        'program_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})
    print('Final report written',report/'FINAL_REPORT.md','numeric table facts',len(numeric),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);build(p.parse_args().config)
