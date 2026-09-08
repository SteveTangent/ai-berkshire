"""Combine ten fixed policies and verify the additional retention experiment."""
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
from pathlib import Path
import subprocess

import numpy as np
from a_share_portfolio_analyze import block_interval
from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json
from a_share_portfolio_run import WORK, FORK, REPORT, write_csv
from a_share_portfolio_verify import reconcile, extra_metrics

NAMES={'A_K3_BASE':'A K3基线','B_K1_BASE':'B K1基线','C_K3_ENTRY':'C K3突破入场',
       'D_K3_EXIT':'D K3趋势退出','E_K3_ENTRY_EXIT':'E 入场加退出','F_K3_HALF':'F 半仓退出',
       'G_K3_PYRAMID':'G 盈利加仓','H_K3_PYRAMID_REDUCE':'H 加仓再减仓',
       'I_K1_RETAIN20':'I K1持仓缓冲','J_K3_RETAIN20':'J K3持仓缓冲'}


def reprice_positions(result,data,quotes):
    last={};count=0
    for row in result['daily']:
        day=row['day']
        for action in result['actions']:
            symbol=action['symbol']
            if action['ex']==day and symbol in last:
                sec=data['securities'][symbol]
                raw=next(r for r in sec['dividend'] if r['ex_date']==day)
                proof=next((r for r in sec.get('corporate_action_evidence',[]) if r['ex_date']==day),{})
                last[symbol]=(last[symbol]-Decimal(proof.get('reference_cash_div_tax',raw['cash_div_tax'])))/(1+Decimal(proof.get('reference_stk_div',raw['stk_div'])))
        stock=Decimal(0)
        for symbol,qty in row['positions'].items():
            quote=quotes[symbol].get(day)
            if quote is not None:last[symbol]=quote
            else:assert symbol in row['stale_symbols'] and symbol in last
            stock+=Decimal(qty)*last[symbol];count+=1
        assert stock==Decimal(row['stock_value']),(day,result['arm']['id'],'raw close valuation')
    return {'arm_id':result['arm']['id'],'slippage_bps':result['slippage_bps'],'status':'PASS',
            'daily_marks':len(result['daily']),'held_symbol_marks_repriced':count,'maximum_valuation_error_cny':'0'}


def finalize():
    data=read_gzip_json(WORK/'raw-outcomes.json.gz')
    policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json')
    base_verify=read_json(REPORT/'verification.json');assert base_verify['status']=='PASS'
    registered=read_json(WORK/'retention-registration.json')
    assert hashlib.sha256((FORK/'tools/a_share_portfolio_retention.py').read_bytes()).hexdigest()==registered['program_sha256']
    assert hashlib.sha256((FORK/'tools/a_share_ten_session_portfolio.py').read_bytes()).hexdigest()==registered['unchanged_account_engine_sha256']
    all_stats={};all_results={};diagnostics={};checks=[];versions=[];price_checks=[]
    quotes={s:{r['trade_date']:Decimal(r['close']) for r in sec['daily']} for s,sec in data['securities'].items()}
    for bps,source_versions in [('5',('v4','retention-5bps-v1')),('10',('cost10bps-v4','retention-10bps-v1'))]:
        all_stats[bps]={};all_results[bps]={};diagnostics[bps]={}
        for version in source_versions:
            path=WORK/'results'/version/'comparison.json';report=read_json(path)
            assert report['status']=='COMPLETE' and report['raw_data_sha256']==data['payload_sha256']
            versions.append({'version':version,'comparison_sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
            for stats in report['summaries']:
                arm=stats['arm_id'];all_stats[bps][arm]=stats
                result=read_gzip_json(WORK/'results'/version/f'{arm}.json.gz');all_results[bps][arm]=result
                price_checks.append(reprice_positions(result,data,quotes))
                diagnostics[bps][arm]=extra_metrics(result,stats)
                if version.startswith('retention'):
                    checks.append({'version':version,'arm_id':arm,**reconcile(result,data,policy)})
                    for decision in result['review_decisions']:
                        assert len(decision['next_open_targets'])<=10
                        for symbol in decision['next_open_targets']:
                            assert symbol in decision['research_top10'] or (symbol in decision['held_before_review'] and symbol in decision['retention_top20'])
                    assert abs(np.prod([1+r['return'] for r in stats['ten_session_returns']])-1-stats['net_total_return'])<1e-12
        assert len(all_stats[bps])==10
    rows=[{'slippage_bps_per_side':bps,'strategy_name':NAMES[arm],**{k:v for k,v in s.items() if k not in ('ten_session_returns','calendar_year_returns')}} for bps,arms in all_stats.items() for arm,s in arms.items()]
    write_csv(REPORT/'all-strategies-summary.csv',rows)
    write_csv(REPORT/'all-annual-returns.csv',[{'slippage_bps_per_side':bps,'arm_id':arm,**r} for bps,arms in all_stats.items() for arm,s in arms.items() for r in s['calendar_year_returns']])
    write_csv(REPORT/'all-ten-session-returns.csv',[{'slippage_bps_per_side':bps,'arm_id':arm,**r} for bps,arms in all_stats.items() for arm,s in arms.items() for r in s['ten_session_returns']])
    overview=[]
    reference=all_stats['5']['A_K3_BASE']['ten_session_returns']
    for i,r in enumerate(reference):
        overview.append({'start':r['start'],'end':r['end'],**{arm:s['ten_session_returns'][i]['return'] for arm,s in all_stats['5'].items()},'CSI300_price_index':r['benchmark_price_return']})
    write_csv(REPORT/'ten-session-overview.csv',overview)
    md=['# 135 个非重叠十交易日净收益窗口','',
        '全部为初始十万元连续账户的区间净收益；分母是每段开始时的实际净值。单边滑点 5 个基点，包含费用和公司行动。股票臂以百分比显示。沪深300仅为未扣费价格指数，不是可交易全收益基准。',
        '', 'A K3基线；B K1基线；C 突破入场；D 趋势退出；E 入场加退出；F 半仓退出；G 盈利加仓；H 加仓减仓；I K1持仓缓冲；J K3持仓缓冲。I/J 为事后登记开发诊断。',
        '', '|开始|结束|A|B|C|D|E|F|G|H|I|J|沪深300|','|---|---|'+('---:|'*11)]
    for row in overview:
        md.append('|'+row['start']+'|'+row['end']+'|'+'|'.join(f'{row[k]:+.2%}' for k in [*NAMES,'CSI300_price_index'])+'|')
    (REPORT/'TEN_SESSION_RETURNS.md').write_text('\n'.join(md)+'\n')
    pairs=[]
    for bps in ('5','10'):
        for lhs,rhs in [('I_K1_RETAIN20','B_K1_BASE'),('J_K3_RETAIN20','A_K3_BASE')]:
            a,b=all_stats[bps][lhs],all_stats[bps][rhs]
            values=[x['return']-y['return'] for x,y in zip(a['ten_session_returns'],b['ten_session_returns'])]
            pairs.append({'slippage_bps_per_side':bps,'comparison':lhs+' minus '+rhs,
                'net_return_difference':a['net_total_return']-b['net_total_return'],
                'drawdown_difference':a['maximum_drawdown']-b['maximum_drawdown'],
                'cost_difference_cny':a['trading_costs_cny']-b['trading_costs_cny'],
                'filled_order_difference':a['filled_orders']-b['filled_orders'],
                'block_intervals':[block_interval(values,n) for n in (3,6)],'outcome_informed_development':True})
    command=[str(FORK.parent.parent/'.venv/bin/python'),'-m','pytest',*[str(FORK/'tests'/f) for f in ('test_a_share_ten_session_portfolio.py','test_a_share_candidate_event_study.py','test_a_share_batched_team_public_outcomes.py','test_a_share_portfolio_retention.py')],'-q']
    test=subprocess.run(command,capture_output=True,text=True);assert test.returncode==0,test.stdout+test.stderr
    combined={'status':'COMPLETE','created_at':datetime.now(timezone.utc).isoformat(),'source_versions':versions,
        'summaries':all_stats,'diagnostics':diagnostics,'retention_comparisons':pairs,
        'source_payload_sha256':data['payload_sha256'],'frozen_candidates_sha256':registered['frozen_candidates_sha256'],
        'historical_policies':10,'cost_scenarios':2,'completed_accounts':20,'formal_purchase_enabled':False,
        'baseline_verification_sha256':hashlib.sha256((REPORT/'verification.json').read_bytes()).hexdigest(),
        'retention_account_verification':checks,'fresh_tests':{'exit_code':test.returncode,'output':test.stdout+test.stderr},
        'raw_price_reconciliation':price_checks,
        'finalizer_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    atomic_write_json(REPORT/'final-comparison.json',combined)
    plot(all_results,data)
    print('COMPLETE: ten policies x two cost scenarios, twenty reconciled accounts. '+test.stdout.strip())


def plot(results,data):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter
    fig,axes=plt.subplots(2,1,figsize=(12,8),sharex=True,layout='constrained',gridspec_kw={'height_ratios':[2,1]})
    colors={'B_K1_BASE':'#b67b26','I_K1_RETAIN20':'#196e68','J_K3_RETAIN20':'#9b7fa2','C_K3_ENTRY':'#a9365a'}
    for arm,color in colors.items():
        rows=results['5'][arm]['daily'];dates=[datetime.strptime(r['day'],'%Y%m%d') for r in rows]
        nav=np.array([float(r['equity'])/100000 for r in rows])
        axes[0].plot(dates,nav,color=color,label=arm,lw=1.6)
        axes[1].plot(dates,nav/np.maximum.accumulate(nav)-1,color=color,lw=1.3)
    benchmark={r['trade_date']:float(r['close']) for r in data['benchmark_daily']}
    first=benchmark[rows[0]['day']];bench=np.array([benchmark[r['day']]/first for r in rows])
    axes[0].plot(dates,bench,color='#666666',ls='--',alpha=.7,label='CSI300 price index (no dividends/costs)')
    axes[0].set(ylabel='NAV / initial capital',title='Ten-session review with a Top20 holding buffer | Development diagnostic')
    axes[0].legend(fontsize=8,ncol=2)
    axes[1].set(ylabel='Drawdown',xlabel='Date');axes[1].yaxis.set_major_formatter(PercentFormatter(1))
    for ax in axes:ax.grid(axis='y',alpha=.18);ax.spines[['top','right']].set_visible(False)
    fig.savefig(REPORT/'retention-comparison.png',dpi=180);plt.close(fig)


if __name__=='__main__':finalize()
