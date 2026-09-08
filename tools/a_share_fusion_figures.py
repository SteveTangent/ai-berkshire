"""Export figures from verified completed account paths only."""
import os
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]
os.environ.setdefault('MPLCONFIGDIR',str(BASE/'local/strategy-fusion-20260907-v2/matplotlib-cache'))
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter
from datetime import datetime
import numpy as np

from a_share_fusion_prepare import WORK,REPORT,FORK,sha
from a_share_portfolio_io import read_json,read_gzip_json,atomic_write_json


def run():
    summary=read_json(REPORT/'results-summary.json');accounts={}
    for s in summary['accounts']:
        if s['slippage_bps']!=10:continue
        p=FORK/s['result_path'];assert sha(p)==s['result_file_sha256']
        accounts[s['arm_id']]=read_gzip_json(p)
    x6=read_json(REPORT/'x6-results.json')
    xs=next(r for r in x6['results'] if r['id']=='X6-10bps-delay0')
    xp=FORK/xs['result_path'];assert sha(xp)==xs['result_sha256']
    accounts['X6']=read_gzip_json(xp)
    b=read_gzip_json(WORK/'benchmark-public/normalized-inputs.json.gz')
    days=[datetime.strptime(r['day'],'%Y%m%d') for r in accounts['C1']['daily']]
    tri=np.array([r['close'] for r in b['indices']['H00300'][:-1]]);tri=tri/tri[0]*100
    etf=read_gzip_json(WORK/'benchmark-public/510300-reinvest-10bps.json.gz')
    etfnav=np.array([float(r['equity'])/1000 for r in etf['daily']])
    colors={'C0':'#8693a3','C1':'#22374b','C1_Q_MATCH':'#456eb2','Q1':'#d49336','Q2':'#a44b43','Q3':'#438879',
        'X1':'#cf9b48','X2':'#b7666d','X3':'#55719f','X4':'#254b38','X4_MATCHED_INDUSTRY':'#849c84',
        'J1':'#3463a1','X4_MATCHED_BREADTH':'#c9a977','J2':'#b8733f','AV0':'#778c9a','AV1':'#855b93','X6':'#ad634f'}
    plt.rcParams.update({'font.family':'DejaVu Sans','font.size':10,'axes.spines.top':False,
        'axes.spines.right':False,'axes.grid':True,'grid.alpha':.18,'figure.facecolor':'white'})
    groups=[('Quality pool and ranking',['C0','C1','C1_Q_MATCH','Q1','Q2','Q3']),
        ('Opportunity universe and scan frequency',['C1','X1','X2','X3','X4']),
        ('Industry, market and anchored VWAP',['X4','X4_MATCHED_INDUSTRY','J1','J2','AV0','AV1']),
        ('Single ETF monthly trend versus buy-and-hold',['X6'])]
    fig,axes=plt.subplots(4,1,figsize=(12,16),sharex=True)
    for ax,(title,arms) in zip(axes,groups):
        ax.plot(days,tri,label='CSI 300 total return',color='#111111',linestyle='--',linewidth=1.25)
        ax.plot(days,etfnav,label='510300 reinvest',color='#aaaaaa',linewidth=1.2)
        for arm in arms:
            if arm in accounts:
                y=[float(r['equity'])/1000 for r in accounts[arm]['daily']]
                ax.plot(days,y,label=arm,color=colors[arm],linewidth=1.25)
        ax.set_title(title,loc='left',fontweight='bold');ax.set_ylabel('NAV (initial = 100)')
        ax.legend(loc='upper left',bbox_to_anchor=(1.01,1),frameon=False)
    fig.suptitle('Historical development accounts | 10 bps per side plus applicable fees',x=.08,ha='left',fontweight='bold')
    fig.text(.08,.012,'2020-08-17 to 2026-03-17. Daily close marks; final next-open liquidation reported separately.\nOnly completed, reconciled accounts are shown. These are simulations, not brokerage returns.',fontsize=9,color='#555555')
    fig.subplots_adjust(left=.08,right=.79,top=.94,bottom=.07,hspace=.26)
    folder=REPORT/'figures';folder.mkdir(exist_ok=True)
    for ext in ('png','pdf'):fig.savefig(folder/f'nav-comparison.{ext}',dpi=180)
    plt.close(fig)
    fig,ax=plt.subplots(figsize=(11,5.5))
    for arm in ('C0','C1','C1_Q_MATCH','Q1','Q3','X4','J1','J2','AV1','X6'):
        if arm not in accounts:continue
        nav=np.array([float(r['equity']) for r in accounts[arm]['daily']]);dd=nav/np.maximum.accumulate(nav)-1
        ax.plot(days,dd,label=arm,color=colors[arm],linewidth=1.2)
    ax.plot(days,tri/np.maximum.accumulate(tri)-1,label='CSI 300 total return',color='#111111',linestyle='--',linewidth=1.1)
    ax.set_title('Drawdown from previous daily high | completed accounts',loc='left',fontweight='bold')
    ax.yaxis.set_major_formatter(PercentFormatter(1));ax.legend(loc='upper left',bbox_to_anchor=(1.01,1),frameon=False)
    fig.subplots_adjust(left=.08,right=.82,bottom=.12,top=.9)
    for ext in ('png','pdf'):fig.savefig(folder/f'drawdown-comparison.{ext}',dpi=180)
    plt.close(fig)
    atomic_write_json(REPORT/'figure-manifest.json',{'script_sha256':sha(__file__),
        'account_summary_sha256':sha(REPORT/'results-summary.json'),'matplotlib_version':matplotlib.__version__,
        'x6_result_sha256':sha(xp),
        'files':{p.name:sha(p) for p in sorted(folder.glob('*'))}})
    print('FIGURES',len(accounts),'completed accounts',flush=True)


if __name__=='__main__':run()
