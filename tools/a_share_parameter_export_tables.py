"""Export simple comparison columns and complete stress ledgers."""
import argparse
from pathlib import Path
from a_share_portfolio_io import read_json,read_gzip_json
from a_share_portfolio_parameter_search import paths
from a_share_portfolio_run import write_csv
from a_share_portfolio_parameter_analysis import export_gzip_csv

def run(config):
    work,report=paths(read_json(config));grid=read_json(work/'grid-comparison.json');stress=read_json(work/'stress-comparison.json')
    assert grid['status']==stress['status']=='COMPLETE'
    selection=read_json(work/'selection.json');rows=[]
    modes={'TARGET':'恢复10%目标','BAND_2PP':'8%-12%不交易带','KEEP_SHARES':'保留旧仓股数','NO_LOSS_TOPUP':'首买价以下不补买'}
    for s in grid['summaries']:
        p=s['parameters'];ident=s['parameter_id']
        roles=[]
        if ident==selection['recommended']['parameter_id']:roles.append('2025年末规则选出的研究候选')
        if ident==selection['retrospective_max_return']:roles.append('固定主起点5基点累计收益最高')
        if ident=='D10_R20_C0_TARGET':roles.append('原I对照')
        rows.append({'参数编号':ident,'复核周期（交易日）':p['review_sessions'],'保留前几名':p['retain_rank'],
            '每行业目标只数上限':p['industry_cap'] or '不限','旧仓规则':modes[p['rebalance']],'单边滑点（基点）':s['slippage_bps'],
            '累计净收益（%）':s['net_total_return']*100,'年化净收益（%）':s['annualized_return']*100,
            '最大回撤（%）':s['maximum_drawdown']*100,'期末净值（元）':s['ending_nav_cny'],
            '交易费用（元）':s['trading_costs_cny'],'已付分红税（元）':s['dividend_tax_paid_cny'],
            '成交订单数':s['filled_orders'],'双边成交金额（元）':s['turnover_both_sides_cny'],
            '平均股票仓位（%）':s['average_exposure']*100,'实际复核次数':s['actual_review_count'],
            '十交易日收益段数':s['ten_session_window_count'],'结果身份':'；'.join(roles) or '完整搜索结果'})
    write_csv(report/'parameter-comparison.csv',rows)
    results=[]
    for s in stress['summaries']:
        results.append((s,read_gzip_json(work/s['result_path'])))
    def prefix(s):return {'parameter_id':s['parameter_id'],'slippage_bps':s['slippage_bps'],'phase':s['phase_grid_offset'],'group':s['result_path'].split('/')[1]}
    export_gzip_csv(report/'stress-daily-ledgers.csv.gz',({**prefix(s),**row} for s,r in results for row in r['daily']))
    export_gzip_csv(report/'stress-filled-orders.csv.gz',({**prefix(s),**o} for s,r in results for o in r['orders'] if float(o['filled_qty'])>0))
    write_csv(report/'stress-annual-returns.csv',[{**prefix(s),**row} for s,r in results for row in s['calendar_year_returns']])
    write_csv(report/'stress-ten-session-returns.csv',[{**prefix(s),**row} for s,r in results for row in s['ten_session_returns']])
    print('Comparison rows',len(rows),'stress account ledgers',len(results),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);run(p.parse_args().config)
