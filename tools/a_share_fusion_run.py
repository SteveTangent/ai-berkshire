"""Auditable source-bound controls and fusion account execution."""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import datetime, timezone
import time

import numpy as np

import a_share_candidate_event_study as E
import a_share_ten_session_portfolio as P
from a_share_fusion_prepare import FORK, WORK, REPORT, CONFIG, BASE, sha
from a_share_portfolio_io import read_json, read_gzip_json, write_gzip_json, atomic_write_json, digest
from a_share_portfolio_parameter_search import load_inputs, simulate as old_simulate, parameter_id
from a_share_portfolio_run import statistics_for, write_csv
from a_share_portfolio_verify import reconcile
from a_share_portfolio_finalize import reprice_positions
from a_share_portfolio_validation_diagnostics import metrics
from a_share_fusion_account import simulate


def stats(result, data, report_days, policy):
    held={s for row in result['daily'] for s in row['positions']}
    quotes={s:{r['trade_date']:P.D(r['close']) for r in data['securities'][s]['daily']} for s in held}
    bm={r['trade_date']:r for r in data['benchmark_daily']}
    check=reconcile(result,data,policy)
    pricing=reprice_positions(result,data,quotes)
    days=[r['day'] for r in result['daily']]
    values=[float(r['equity']) for r in result['daily']]
    return statistics_for(result,report_days,bm) | metrics(days,values,[float(bm[d]['close']) for d in days]) | {
        'accounting_check':check,'raw_price_check':pricing}


class SignalDays(Mapping):
    """Read-only views avoid millions of duplicate Python signal dictionaries."""
    def __init__(self, column, dates, close, traded, exit_flags):
        self.column,self.dates,self.close,self.traded,self.exit_flags=column,dates,close,traded,exit_flags

    def __getitem__(self, day):
        i=self.dates[day];j=self.column
        if self.traded[i,j]!=1 or not np.isfinite(self.close[i,j]):raise KeyError(day)
        return {'close':float(self.close[i,j]),'exit':bool(self.exit_flags[i,j])}

    def __iter__(self):
        return (d for d,i in self.dates.items() if self.traded[i,self.column]==1 and np.isfinite(self.close[i,self.column]))

    def __len__(self):
        return int(np.sum((self.traded[:,self.column]==1)&np.isfinite(self.close[:,self.column])))


def frozen_signal_views(symbols, expected_sha):
    meta=read_gzip_json(WORK/'market-manifest.json.gz')
    assert sha(WORK/'features.npz')==expected_sha==meta['feature_file_sha256']
    with np.load(WORK/'features.npz') as a:
        close,traded,exits=a['close'],a['traded'],a['exit']
    dates={d:i for i,d in enumerate(meta['sessions'])};index={s:i for i,s in enumerate(meta['symbols'])}
    return {s:SignalDays(index[s],dates,close,traded,exits) for s in symbols}


def controls():
    cfg=read_json(CONFIG)
    x=load_inputs(FORK/'config/a_share_portfolio_parameter_search_20260906_v7.json')
    settings={'C0':{'review_sessions':10,'retain_rank':20,'industry_cap':None,'rebalance':'TARGET'},
              'C1':{'review_sessions':20,'retain_rank':20,'industry_cap':2,'rebalance':'KEEP_SHARES'}}
    rows=[]
    for arm,params in settings.items():
        for slip in cfg['slippage_bps']:
            out=WORK/'controls'/f'{arm}-{slip}bps.json.gz'
            assert not out.exists(),'Control run already exists'
            result=old_simulate(x,params,slip)
            reference=x['work']/'results/grid'/f'{slip}bps/phase0/{parameter_id(params)}.json.gz'
            old=read_gzip_json(reference)
            for k in ('daily','orders','actions','last_mark','final_liquidation'):
                assert result[k]==old[k],(arm,slip,k)
            summary=stats(result,x['data'],sorted(x['frozen']),x['policy'])
            write_gzip_json(out,result)
            summary.update({'arm_id':arm,'slippage_bps':slip,'exact_old_account_parity':True,
                'reference_path':str(reference.relative_to(FORK)),'reference_sha256':sha(reference),
                'result_file_sha256':sha(out),'result_path':str(out.relative_to(FORK)),
                'raw_source_sha256':x['data']['payload_sha256']})
            rows.append(summary)
            atomic_write_json(WORK/'controls'/f'{arm}-{slip}bps-statistics.json',summary)
            write_csv(REPORT/'tables'/f'{arm}-{slip}bps-daily.csv',result['daily'])
            write_csv(REPORT/'tables'/f'{arm}-{slip}bps-ten-session.csv',summary['ten_session_returns'])
            print('CONTROL PARITY PASS',arm,slip,summary['net_total_return'],flush=True)
    atomic_write_json(REPORT/'control-reproduction.json',{'status':'PASS','computed_at':datetime.now(timezone.utc).isoformat(),
        'accounts':rows,'source':'sealed v7 unchanged raw data and account policy','new_strategy_results':False})


def run(version):
    cfg=read_json(CONFIG)
    reg=read_json(WORK/f'account-registration-{version}.json')
    assert reg['config_sha256']==sha(CONFIG)
    assert reg['statistical_protocol_sha256']==sha(WORK/'statistical-protocol.json')
    for p,h in reg['code_bindings'].items():assert sha(FORK/p)==h,p
    data=read_gzip_json(FORK/reg['data_path'])
    assert digest({k:v for k,v in data.items() if k!='payload_sha256'})==data['payload_sha256']==reg['raw_payload_sha256']
    frozen=read_gzip_json(FORK/reg['signal_path'])
    assert sha(FORK/reg['signal_path'])==reg['signal_file_sha256']
    policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json')
    evidence=sorted([e for sec in data['securities'].values() for e in sec.get('corporate_action_evidence',[])],key=lambda e:(e['ts_code'],e['ex_date'],e['raw_row_sha256']))
    protocol=P.protocol(policy);protocol['approved_corporate_action_evidence_sha256']=digest(evidence)
    protocol['cash_precision_policy']=read_json(FORK/'config/a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json')['cash_precision_policy']
    facts,evidence_audit=E._approved_action_facts(data,protocol,set(data['securities']))
    signals=frozen_signal_views(data['securities'],reg['feature_file_sha256'])
    report_days=[p['day'] for p in frozen['periods'] if 'Q1' in p['entries']]
    summaries=[];failures=[]
    for arm in reg['arms']:
        for slip in cfg['slippage_bps']:
            out=WORK/'results'/version/f'{arm}-{slip}bps.json.gz'
            st=out.with_name(f'{arm}-{slip}bps-statistics.json')
            if out.exists() and st.exists():
                saved=read_json(st);assert sha(out)==saved['result_file_sha256'];summaries.append(saved);continue
            assert not out.exists() and not st.exists(),'Partial output cannot be overwritten'
            try:
                result=simulate(arm,policy,data,signals,facts,frozen['periods'],slip,cfg['start'],cfg['end'],cfg['liquidation_day'])
                summary=stats(result,data,report_days,policy)
                result['registration_sha256']=digest(reg)
                write_gzip_json(out,result)
                summary.update({'arm_id':arm,'slippage_bps':slip,'result_path':str(out.relative_to(FORK)),
                    'result_file_sha256':sha(out),'registration_sha256':digest(reg)})
                atomic_write_json(st,summary)
                summaries.append(summary)
                write_csv(REPORT/'tables'/version/f'{arm}-{slip}bps-daily.csv',result['daily'])
                write_csv(REPORT/'tables'/version/f'{arm}-{slip}bps-orders.csv',result['orders'])
                write_csv(REPORT/'tables'/version/f'{arm}-{slip}bps-ten-session.csv',summary['ten_session_returns'])
                print('ACCOUNT COMPLETE',arm,slip,summary['net_total_return'],summary['sharpe_rf0'],flush=True)
            except Exception as exc:
                failure={'arm_id':arm,'slippage_bps':slip,'status':'BLOCKED','reason':str(exc),'error_class':type(exc).__name__,
                    'registration_sha256':digest(reg),'at':datetime.now(timezone.utc).isoformat()}
                atomic_write_json(WORK/'failures'/version/f'{arm}-{slip}bps-{time.time_ns()}.json',failure)
                if hasattr(exc,'partial_account'):
                    write_gzip_json(WORK/'failures'/version/f'{arm}-{slip}bps-partial-{time.time_ns()}.json.gz',exc.partial_account)
                failures.append(failure);print('ACCOUNT BLOCKED',arm,slip,str(exc),flush=True)
    atomic_write_json(REPORT/f'comparison-{version}.json',{'status':'COMPLETE' if not failures else 'INCOMPLETE',
        'summaries':summaries,'failures':failures,'registration_sha256':digest(reg),'evidence_audit':evidence_audit,
        'outcome_informed_development':True,'formal_purchase_enabled':False})


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['controls','run']);p.add_argument('--version',default='v1')
    a=p.parse_args();controls() if a.stage=='controls' else run(a.version)
