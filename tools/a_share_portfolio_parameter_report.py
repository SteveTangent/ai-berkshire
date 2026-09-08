"""Descriptive risk tables and figures; never change registered model selection."""
from collections import Counter,defaultdict
from datetime import datetime
import argparse
from pathlib import Path
import statistics
import numpy as np
from a_share_portfolio_io import atomic_write_json,read_json,read_gzip_json
from a_share_portfolio_parameter_search import paths,FORK,CONTEXT,parameter_id,BASE_PARAMETERS,raw_input
from a_share_portfolio_run import write_csv

DEFAULT=FORK/'config/a_share_portfolio_parameter_search_20260906_v7.json'


def segment(result,start,end='20260317'):
    before=[r for r in result['daily'] if r['day']<start][-1]
    rows=[before]+[r for r in result['daily'] if start<=r['day']<=end]
    v=np.array([float(r['equity']) for r in rows]);dd=float(np.min(v/np.maximum.accumulate(v)-1))
    days=(datetime.strptime(rows[-1]['day'],'%Y%m%d')-datetime.strptime(rows[0]['day'],'%Y%m%d')).days
    ret=float(v[-1]/v[0]-1)
    return {'start_mark':rows[0]['day'],'end_mark':rows[-1]['day'],'net_return':ret,
        'annualized_return':(1+ret)**(365.25/days)-1,'maximum_drawdown':dd,
        'trading_costs_cny':float(rows[-1]['trading_costs_cumulative'])-float(before['trading_costs_cumulative'])}


def risk_metrics(result,quotes,contexts,data):
    last={};current=None;single={'weight':0};sector={'weight':0};counts=[];episodes=Counter();durations=[];active={}
    for row in result['daily']:
        day=row['day']
        if day in contexts:current=contexts[day]['industry']
        for action in result['actions']:
            s=action['symbol']
            if action['ex']==day and s in last:
                sec=data['securities'][s];raw=next(r for r in sec['dividend'] if r['ex_date']==day)
                proof=next((r for r in sec.get('corporate_action_evidence',[]) if r['ex_date']==day),{})
                last[s]=(last[s]-float(proof.get('reference_cash_div_tax',raw['cash_div_tax'])))/(1+float(proof.get('reference_stk_div',raw['stk_div'])))
        sectors=defaultdict(float);scount=Counter();nav=float(row['equity'])
        for s,qty in row['positions'].items():
            if day in quotes[s]:last[s]=quotes[s][day]
            assert s in last,(s,day)
            w=float(qty)*last[s]/nav
            if w>single['weight']:single={'weight':w,'day':day,'symbol':s}
            code=current[s]['industry_code'];sectors[code]+=w;scount[code]+=1
            if s not in active:episodes[s]+=1;active[s]=0
            active[s]+=1
        for s in list(active):
            if s not in row['positions']:durations.append(active.pop(s))
        for code,w in sectors.items():
            if w>sector['weight']:sector={'weight':w,'day':day,'industry_code':code,'stock_count':scount[code]}
        counts.append(len(row['positions']))
    durations.extend(active.values())
    fills=[o for o in result['orders'] if float(o['filled_qty'])>0]
    # Counts describe orders rather than infer profit from trade frequency.
    previous={};oldadds=reductions=newbuys=exits=0
    byday=defaultdict(list)
    for o in fills:byday[o['day']].append(o)
    for dayrow in result['daily']:
        quantities=dict(previous)
        for action in result['actions']:
            if action['ex']==dayrow['day']:
                quantities[action['symbol']]=quantities.get(action['symbol'],0)+float(action['new_shares'])
        for o in byday[dayrow['day']]:
            s=o['symbol'];q=float(o['filled_qty']);before=quantities.get(s,0)
            if o['side']=='BUY':
                oldadds+=before>0;newbuys+=before==0;quantities[s]=before+q
            else:
                reductions+=before>q;exits+=before==q;quantities[s]=before-q
        previous={s:float(q) for s,q in dayrow['positions'].items()}
    return {'maximum_single_stock':single,'maximum_industry':sector,
        'maximum_position_count':max(counts),'days_over_ten_positions':sum(n>10 for n in counts),
        'average_position_count':statistics.mean(counts[1:]),'episodes':sum(episodes.values()),
        'median_marked_holding_sessions':statistics.median(durations),'mean_marked_holding_sessions':statistics.mean(durations),
        'closed_and_open_episodes_included':True,'new_buys':newbuys,'old_position_adds':oldadds,
        'partial_reductions':reductions,'full_exits':exits,'minimum_commission_orders':sum(float(o['fees']['commission'])==5 for o in fills),
        'small_orders_notional_le_2500':sum(float(o['notional'])<=2500 for o in fills),
        'fees_by_component_cny':{k:sum(float(o['fees'][k]) for o in fills) for k in ('commission','transfer_fee','stamp_tax','slippage')}}


def analyze_risks(config_path=DEFAULT):
    config=read_json(config_path);work,report=paths(config)
    comp=read_json(work/'grid-comparison.json');stress=read_json(work/'stress-comparison.json')
    assert comp['status']==stress['status']=='COMPLETE'
    data=read_gzip_json(raw_input(config)[0]);quotes={s:{r['trade_date']:float(r['close']) for r in sec['daily']} for s,sec in data['securities'].items()}
    contexts={r['day']:r for r in read_gzip_json(CONTEXT)['periods']};rows=[];segments=[];checks=[]
    for s in comp['summaries']+stress['summaries']:
        result=read_gzip_json(work/s['result_path']);kind=s['result_path'].split('/')[1]
        prefix={'parameter_id':s['parameter_id'],'slippage_bps':s['slippage_bps'],'phase':s['phase_grid_offset'],'group':kind}
        # Independently validate all saved targets against the registered rules.
        for dec in result['review_decisions']:
            selected=dec['next_open_targets'];assert len(selected)<=10 and len(selected)==len(set(selected))
            assert all(t in dec['research_top10'] or (t in dec['held_before_review'] and t in dec['retention_ranking']) for t in selected)
            cap=dec['parameters']['industry_cap']
            if cap:
                counts=Counter(contexts[dec['day']]['industry'][t]['industry_code'] for t in selected)
                assert max(counts.values(),default=0)<=cap
        risk=risk_metrics(result,quotes,contexts,data)
        rows.append({**prefix,**risk})
        for start in ('20230101','20240101','20250101','20260101'):
            segments.append({**prefix,'evaluation_start':start,**segment(result,start)})
        checks.append({**prefix,'review_decisions_checked':len(result['review_decisions']),'status':'PASS'})
    atomic_write_json(report/'risk-diagnostics.json',rows);write_csv(report/'risk-diagnostics.csv',rows)
    atomic_write_json(report/'segment-returns.json',segments);write_csv(report/'segment-returns.csv',segments)
    atomic_write_json(report/'target-boundary-verification.json',checks)
    print('Risk and target-boundary checks',len(rows),'accounts',flush=True)


def plot(config_path=DEFAULT):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter
    plt.rcParams.update({'font.family':['PingFang SC','Arial Unicode MS','DejaVu Sans'],'axes.unicode_minus':False,
        'axes.spines.top':False,'axes.spines.right':False,'figure.facecolor':'#faf9f6','axes.facecolor':'#faf9f6','savefig.facecolor':'#faf9f6'})
    config=read_json(config_path);work,report=paths(config);out=report/'figures';out.mkdir(exist_ok=True)
    comp=read_json(work/'grid-comparison.json');sel=read_json(work/'selection.json');stress=read_json(work/'stress-comparison.json')
    stats={(s['parameter_id'],int(s['slippage_bps'])):s for s in comp['summaries']}
    modes=config['grid']['rebalance'];names={'TARGET':'每次调回10%','BAND_2PP':'8%—12%不交易带','KEEP_SHARES':'保留旧仓股数','NO_LOSS_TOPUP':'亏损旧仓不补买'}
    allvalues=[s['net_total_return'] for s in comp['summaries'] if int(s['slippage_bps'])==10]
    vmax=max(abs(x) for x in allvalues)
    fig,axes=plt.subplots(4,2,figsize=(12,13),layout='constrained')
    for i,mode in enumerate(modes):
        for j,cap in enumerate((None,2)):
            ax=axes[i,j];values=[]
            for day in (10,20,30):
                values.append([stats[(parameter_id({'review_sessions':day,'retain_rank':r,'industry_cap':cap,'rebalance':mode}),10)]['net_total_return'] for r in (10,15,20,30,40)])
            im=ax.imshow(values,cmap='RdYlGn',vmin=-vmax,vmax=vmax,aspect='auto')
            for y in range(3):
                for x in range(5):ax.text(x,y,f'{values[y][x]:+.1%}',ha='center',va='center',fontsize=11)
            ax.set_xticks(range(5),['前10','前15','前20','前30','前40']);ax.set_yticks(range(3),['10日','20日','30日'])
            ax.set_title(names[mode]+' / '+('不限制行业只数' if cap is None else '每行业最多2只'),loc='left',fontsize=12,pad=10)
    fig.suptitle('120组参数的全期净收益：先看参数区域，再看最佳点\n单边10基点滑点；2020-08-17至2026-03-17；全部为开发回测',fontsize=16)
    fig.colorbar(im,ax=axes,format=PercentFormatter(1),shrink=.5,label='全期净收益')
    fig.savefig(out/'parameter-heatmap.png',dpi=180);plt.close(fig)
    base=parameter_id(BASE_PARAMETERS);recommended=sel['recommended']['parameter_id'];winner=sel['retrospective_max_return']
    ids=list(dict.fromkeys([base,recommended,winner]));colors=['#506579','#006b5f','#b56627'];fig,axes=plt.subplots(2,1,figsize=(12,8),sharex=True,gridspec_kw={'height_ratios':[2,1]},layout='constrained')
    for i,ident in enumerate(ids):
        s=stats[(ident,5)];r=read_gzip_json(work/s['result_path']);v=np.array([float(x['equity'])/100000 for x in r['daily']]);days=[datetime.strptime(x['day'],'%Y%m%d') for x in r['daily']]
        label=('原I' if ident==base else '2025训练候选' if ident==recommended else '全期收益最高')+' '+ident
        axes[0].plot(days,v,label=label,color=colors[i],lw=1.6);axes[1].plot(days,v/np.maximum.accumulate(v)-1,color=colors[i],lw=1)
    walk=next(s for s in stress['summaries'] if s['parameter_id']=='ANNUAL_WALK_FORWARD' and int(s['slippage_bps'])==5)
    r=read_gzip_json(work/walk['result_path']);v=np.array([float(x['equity'])/100000 for x in r['daily']]);axes[0].plot(days,v,label='按往年结果逐年选择（2020—22沿用I）',color='#825a96',lw=1.5)
    axes[1].plot(days,v/np.maximum.accumulate(v)-1,color='#825a96',lw=1)
    data=read_gzip_json(raw_input(config)[0]);bm={r['trade_date']:float(r['close']) for r in data['benchmark_daily']};bv=np.array([bm[x['day']] for x in r['daily']]);bv/=bv[0];axes[0].plot(days,bv,label='沪深300价格指数（未扣费）',color='#999',ls='--',lw=1.3)
    for ax in axes:ax.grid(axis='y',alpha=.18)
    axes[0].set_ylabel('净值（初始=1）');axes[1].set_ylabel('相对前高回撤');axes[1].yaxis.set_major_formatter(PercentFormatter(1))
    axes[0].legend(fontsize=8,loc='upper left');fig.suptitle('组合路径与回撤｜单边5基点滑点\n静态优选包含历史拟合；逐年选择也来自已看过的开发数据',fontsize=15)
    fig.savefig(out/'nav-and-drawdown.png',dpi=180);plt.close(fig)
    print('Figures saved',out,flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['analyze_risks','plot']);p.add_argument('--config',type=Path,default=DEFAULT)
    a=p.parse_args();globals()[a.stage](a.config)
