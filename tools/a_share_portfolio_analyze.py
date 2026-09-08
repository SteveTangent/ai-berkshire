"""Descriptive paired inference and exportable figures for completed fixed arms."""
from __future__ import annotations
import argparse
from datetime import datetime
import hashlib
from pathlib import Path

import numpy as np

from a_share_portfolio_io import atomic_write_json, read_json, read_gzip_json
from a_share_portfolio_run import WORK, REPORT, FORK, write_csv


CONTRASTS=[('B_K1_BASE','A_K3_BASE'),('C_K3_ENTRY','A_K3_BASE'),('D_K3_EXIT','A_K3_BASE'),
           ('E_K3_ENTRY_EXIT','D_K3_EXIT'),('G_K3_PYRAMID','F_K3_HALF'),
           ('G_K3_PYRAMID','D_K3_EXIT'),('H_K3_PYRAMID_REDUCE','G_K3_PYRAMID')]


def block_interval(values, length, seed=20260905, repetitions=5000):
    """Circular moving-block bootstrap of paired non-overlapping window returns."""
    x=np.array(values,float);n=len(x);rng=np.random.default_rng(seed)
    starts=rng.integers(0,n,size=(repetitions,int(np.ceil(n/length))))
    indexes=(starts[:,:,None]+np.arange(length)[None,None,:])%n
    draws=x[indexes.reshape(repetitions,-1)[:,:n]].mean(axis=1)
    return {'block_windows':length,'mean_difference':float(x.mean()),
            'interval_95':[float(v) for v in np.quantile(draws,[.025,.975])],
            'repetitions':repetitions,'seed':seed,'interpretation':'Exploratory paired development interval; not multiplicity-adjusted or unseen Alpha proof'}


def analyze(version):
    path=WORK/'results'/version
    comparison=read_json(path/'comparison.json')
    assert comparison['status']=='COMPLETE' and len(comparison['summaries'])==8
    stats={r['arm_id']:r for r in comparison['summaries']}
    former=set(read_json(WORK/'dataset-plan.json')['former_lockbox_dates'])
    pairs=[]
    for lhs,rhs in CONTRASTS:
        a,b=stats[lhs],stats[rhs]
        left=a['ten_session_returns'];right=b['ten_session_returns']
        assert [(r['start'],r['end']) for r in left]==[(r['start'],r['end']) for r in right]
        deltas=[x['return']-y['return'] for x,y in zip(left,right)]
        subgroup=[v for v,r in zip(deltas,left) if r['start'] in former]
        pairs.append({'comparison':lhs+' minus '+rhs,'net_total_return_difference':a['net_total_return']-b['net_total_return'],
                'annualized_return_difference':a['annualized_return']-b['annualized_return'],
                'maximum_drawdown_difference':a['maximum_drawdown']-b['maximum_drawdown'],
                'average_exposure_difference':a['average_exposure']-b['average_exposure'],
                'ten_session_win_fraction':sum(x>0 for x in deltas)/len(deltas),
                'block_intervals':[block_interval(deltas,n) for n in (3,6)],
                'former_random_reserve_windows':{'count':len(subgroup),'mean_paired_return_difference':float(np.mean(subgroup)),
                    'win_fraction':sum(x>0 for x in subgroup)/len(subgroup),
                    'status':'Descriptive; continuous account state carries previously developed history'}})
    result={'schema':'BerkshireTenSessionComparativeStatistics.v1','comparison_sha256':hashlib.sha256((path/'comparison.json').read_bytes()).hexdigest(),
            'pairs':pairs,'analyst_program_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    atomic_write_json(REPORT/version/'paired-statistics.json',result)
    write_csv(REPORT/version/'summary.csv',[{k:v for k,v in r.items() if k not in ('calendar_year_returns','ten_session_returns')} for r in stats.values()])
    write_csv(REPORT/version/'annual-returns.csv',[{'arm_id':k,**y} for k,r in stats.items() for y in r['calendar_year_returns']])
    write_csv(REPORT/version/'all-ten-session-returns.csv',[{'arm_id':k,**w} for k,r in stats.items() for w in r['ten_session_returns']])
    plot(version,stats)
    return result


def plot(version,stats):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter
    fig,axes=plt.subplots(2,1,figsize=(12,8),sharex=True,gridspec_kw={'height_ratios':[2,1]},layout='constrained')
    colors=['#146b87','#af6d1c','#a32d58','#42844b','#6f4f95','#838383','#be4333','#297d81']
    for color,(arm,s) in zip(colors,stats.items()):
        result=read_gzip_json(WORK/'results'/version/f'{arm}.json.gz')
        rows=result['daily'];dates=[datetime.strptime(r['day'],'%Y%m%d') for r in rows]
        nav=np.array([float(r['equity']) for r in rows])/100000
        axes[0].plot(dates,nav,label=arm,color=color,lw=1.5)
        dd=nav/np.maximum.accumulate(nav)-1
        axes[1].plot(dates,dd,color=color,lw=1)
    axes[0].set(ylabel='NAV / initial capital',title='135 reviews at ten-session intervals | Raw-price historical simulation')
    axes[1].set(ylabel='Drawdown',xlabel='Date');axes[1].yaxis.set_major_formatter(PercentFormatter(1))
    axes[0].legend(ncol=2,fontsize=8)
    for ax in axes:
        ax.grid(axis='y',alpha=.18);ax.spines[['top','right']].set_visible(False)
    fig.savefig(REPORT/version/'nav-and-drawdown.png',dpi=180)
    fig.savefig(REPORT/version/'nav-and-drawdown.pdf')
    plt.close(fig)
    values=np.array([[r['return'] for r in s['calendar_year_returns']] for s in stats.values()])
    fig,ax=plt.subplots(figsize=(11,5),layout='constrained')
    limit=max(abs(values.min()),abs(values.max()))
    ax.imshow(values,cmap='RdBu',vmin=-limit,vmax=limit,aspect='auto')
    ax.set_xticks(range(values.shape[1]),[r['year']+('*' if r['partial_year'] else '') for r in next(iter(stats.values()))['calendar_year_returns']])
    ax.set_yticks(range(len(stats)),list(stats))
    for i in range(values.shape[0]):
        for j in range(values.shape[1]):ax.text(j,i,f'{values[i,j]:.1%}',ha='center',va='center',color='white' if abs(values[i,j])>limit*.6 else '#18212b')
    ax.set_title('Net account returns by calendar year | * partial year')
    fig.savefig(REPORT/version/'annual-returns.png',dpi=180);plt.close(fig)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--version',required=True)
    analyze(parser.parse_args().version)
