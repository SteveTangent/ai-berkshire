"""Standalone new-date accounts; frozen rules and explicit fresh-cash start."""
from copy import deepcopy
from datetime import datetime,timezone
from pathlib import Path
from collections import Counter
import argparse
import importlib
import socket
import numpy as np
import a_share_k3_universe_ablation as K
import a_share_ten_session_portfolio as P
import a_share_candidate_event_study as E
import a_share_batched_team_public_outcomes as public
from a_share_fusion_signals import features,quality_rankings
from a_share_fusion_sources import raw_query,checked_rows,normalize_raw,guard_public_connection
from a_share_fusion_run import SignalDays,stats
from a_share_portfolio_prepare import market_before
from a_share_coverage_prepare import ROOT,FORK,OLD,WORK,REPORT,CONFIG,MAIN,sha,connection
from a_share_coverage_run import simulate
from a_share_coverage_extension_v2 import EXT
from a_share_portfolio_io import read_json,read_gzip_json,write_gzip_json,atomic_write_json,digest


def signals():
    reg=read_json(EXT/'registration.json');target=EXT/'signals.json.gz';assert not target.exists()
    quality={}
    for d in reg['signal_dates']:
        p=EXT/'quality'/f'{d}.json.gz';q=read_gzip_json(p)
        assert q['registration_sha256']==sha(EXT/'registration.json') and q['status']=='SOURCE_VALIDATED_SCREEN'
        quality[d]=dict(native=q['eligible'],path=str(p.relative_to(FORK)),sha256=sha(p),members=q['members'],status_counts=q['status_counts'])
    c=connection();calendar=[r[0] for r in c.execute('select trade_date from benchmark_bars order by trade_date')]
    sessions=[d for d in calendar if reg['start']<=d<=reg['liquidation_day']]
    history=[d for d in calendar if calendar[calendar.index(reg['start'])-321]<=d<=reg['liquidation_day']]
    symbols=sorted({s for q in quality.values() for s in q['native']});index={s:i for i,s in enumerate(symbols)}
    arrays={k:np.full((len(sessions),len(symbols)),np.nan) for k in ['close','traded','exit','return10','return60','sma60']}
    source_hashes=[]
    for j,s in enumerate(symbols):
        rows=[dict(r) for r in c.execute('select trade_date,open,high,low,close,volume,amount_cny,trade_status,is_st,adjustment,source from strategy_bars where ts_code=? and trade_date between ? and ? order by trade_date',(s,history[0],history[-1]))]
        assert rows and all(r['adjustment']=='qfq' and r['source']=='baostock.query_history_k_data_plus' for r in rows),(s,'SIGNAL_SOURCE')
        f=features(rows,history).loc[sessions]
        for k in arrays:arrays[k][:,j]=f[k].to_numpy(dtype=float)
        source_hashes.append(dict(symbol=s,rows_sha256=digest(rows)))
    EXT.mkdir(parents=True,exist_ok=True);np.savez_compressed(EXT/'features.npz',**arrays)
    snapshots=read_json(ROOT/'.cache/asv3_quant/pit_industry_snapshots.json')['snapshots']
    kpolicy=K.base.validate_policy(read_json(FORK/'config/a_share_post_screen_selector_ablation_policy.json'))
    periods=[];needed=set()
    for day in reg['signal_dates']:
        native=quality[day]['native'];i=sessions.index(day)
        snap=max((s for s in snapshots if s['available_from']<day),key=lambda s:s['available_from'])
        industry={r['ts_code']:r['industry_code'] for r in snap['records']}
        feat={s:{k:float(v[i,index[s]]) for k,v in arrays.items()} for s in native}
        q,rel=quality_rankings(feat,native,industry)
        bm,stock,mhash=market_before(c,day,native);ss=[r['trade_date'] for r in bm];bc=[r['close'] for r in bm];raw={}
        for s,rr in stock.items():
            values,amounts=K.base._bars(rr,day,ss,s);m=K.base._raw_metrics(values,amounts,ss,bc,kpolicy['history'])
            if m is not None and s in industry:
                amount=K.base._median_amount(amounts,ss[-20:],15)
                if amount is not None:raw[s]={**m,'industry_code':industry[s],'median_amount_20_cny':amount}
        full=[r['symbol'] for r in K.base._rank_rows(K.base.K1_ARM,K._calibrate(raw,native),kpolicy)]
        matched=[s for s in full if s in rel]
        assert len(full)>=20 and len(matched)>=20,(day,'INSUFFICIENT_NEW_COHORT')
        periods.append(dict(day=day,entries=dict(FULL_K1=full,P5=matched),industry={s:industry[s] for s in full},
            native_count=len(native),full_rankable_fraction=len(full)/len(native),snapshot_available_from=snap['available_from'],market_sha256=mhash))
        needed.update(full[:20]);needed.update(matched[:20])
    body=dict(periods=periods,symbols=symbols,sessions=sessions,calendar=calendar,feature_file_sha256=sha(EXT/'features.npz'),
        quality_bindings=quality,signal_source_hashes=source_hashes,needed_securities=sorted(needed),
        benchmark=[dict(r) for r in c.execute('select trade_date,open,close from benchmark_bars order by trade_date')],
        registration_sha256=sha(EXT/'registration.json'),code_sha256=sha(__file__),new_date_account_outcomes_observed=False)
    body['content_sha256']=digest(body);write_gzip_json(target,body)
    atomic_write_json(REPORT/'extension-signal-audit.json',dict(signal_sha256=sha(target),dates=[{k:v for k,v in p.items() if k not in ['entries','industry']}|dict(full_count=len(p['entries']['FULL_K1']),main_count=len(p['entries']['P5'])) for p in periods],required_securities=len(needed)))
    print('EXTENSION SIGNALS FROZEN',len(periods),len(needed),'securities',flush=True)


def source_plan():
    reg=read_json(EXT/'registration.json');f=read_gzip_json(EXT/'signals.json.gz');out=EXT/'account-source-plan.json';assert not out.exists()
    c=connection();master=read_json(ROOT/'.cache/asv3_quant/historical_security_master.json');records={r['ts_code']:r for r in master['records']}
    first=f['calendar'][f['calendar'].index(reg['start'])-1];jobs=[]
    for s in f['needed_securities']:
        terminal=records.get(s,{}).get('out_date','').replace('-','')
        expected=[d for d in f['calendar'] if first<=d<=reg['liquidation_day'] and (not terminal or d<terminal)]
        rows=[dict(r) for r in c.execute('select trade_date,open,high,low,close,pre_close,volume,amount_cny,trade_status,is_st,adjustment,source,fetched_at from execution_bars where ts_code=? and trade_date between ? and ? and source=? order by trade_date',(s,first,reg['liquidation_day'],'baostock.query_history_k_data_plus.adjustflag_3'))]
        piece=EXT/'cached-raw'/f'{s}.json.gz';write_gzip_json(piece,dict(rows=rows,source_rows_sha256=digest(rows)))
        missing=[d for d in expected if d not in {r['trade_date'] for r in rows}]
        query=raw_query(s,first,reg['liquidation_day']) if missing else None
        jobs.append(dict(symbol=s,cached_path=str(piece.relative_to(FORK)),cached_sha256=sha(piece),expected=expected,missing_days=missing,query=query))
    body=dict(registration_sha256=sha(EXT/'registration.json'),signals_sha256=sha(EXT/'signals.json.gz'),jobs=jobs,
        created_at=datetime.now(timezone.utc).isoformat(),code_sha256=sha(__file__),model_calls=0,
        account_method='Three separate 100000 CNY fresh-cash accounts at 20260317 close. Each review cadence starts at this date; not stitched to the old continuous account and not a forward observation.',
        specs=[dict(id='C0_NEW_START',selection='FULL_K1',review_sessions=10,retain_rank=20,industry_cap=None,rebalance='TARGET'),
               dict(id='C1_NEW_START',selection='FULL_K1',review_sessions=20,retain_rank=20,industry_cap=2,rebalance='KEEP_SHARES'),
               dict(id='MAIN_NEW_START',selection='P5',review_sessions=20,retain_rank=20,industry_cap=2,rebalance='KEEP_SHARES')],
        costs=[10,20],cash_precision='unchanged frozen engine',real_orders=0)
    atomic_write_json(out,body);atomic_write_json(REPORT/'extension-account-plan.json',body)
    print('NEW SOURCE PLAN',len(jobs),'missing securities',sum(bool(j['missing_days']) for j in jobs),'rows',sum(len(j['missing_days']) for j in jobs),flush=True)


def collect():
    plan=read_json(EXT/'account-source-plan.json');assert sha(__file__)==plan['code_sha256']
    pending=[j for j in plan['jobs'] if j['query'] and not (EXT/'raw-provider'/f"{j['symbol']}.json.gz").exists()]
    if not pending:print('NO PUBLIC QUERIES REQUIRED',flush=True);return
    socket.setdefaulttimeout(30);bs=importlib.import_module('baostock');assert bs.login().error_code=='0';guard_public_connection()
    try:
        for j in pending:
            q=j['query'];fmt=lambda d:f'{d[:4]}-{d[4:6]}-{d[6:]}'
            raw=checked_rows(bs.query_history_k_data_plus(q['provider_code'],q['fields'],start_date=fmt(q['start_date']),end_date=fmt(q['end_date']),frequency='d',adjustflag='3'),digest(q))
            write_gzip_json(EXT/'raw-provider'/f"{j['symbol']}.json.gz",dict(query=q,rows=raw,retrieved_at=datetime.now(timezone.utc).isoformat(),complete_query=True))
            print('COLLECTED',j['symbol'],len(raw),flush=True)
    except Exception as exc:
        atomic_write_json(EXT/'raw-collection-failure.json',dict(reason=str(exc),error=type(exc).__name__,at=datetime.now(timezone.utc).isoformat()));raise
    finally:bs.logout()


def assemble():
    reg=read_json(EXT/'registration.json');plan=read_json(EXT/'account-source-plan.json');f=read_gzip_json(EXT/'signals.json.gz')
    assert sha(__file__)==plan['code_sha256'] and sha(EXT/'signals.json.gz')==plan['signals_sha256']
    dest=EXT/'raw-account-inputs.json.gz';assert not dest.exists()
    oldmeta=read_gzip_json(OLD/'market-manifest.json.gz');assembly=read_json(OLD/'security-assembly-latest.json')
    bindings={r['symbol']:r for r in assembly['ready']};secs={};lineage=[]
    for j in plan['jobs']:
        s=j['symbol'];p=FORK/j['cached_path'];assert sha(p)==j['cached_sha256']
        cached=read_gzip_json(p);rows={r['trade_date']:{k:v for k,v in r.items() if k not in ['source','fetched_at','adjustment']} for r in cached['rows']}
        provider=EXT/'raw-provider'/f'{s}.json.gz'
        if j['query']:
            supplied=read_gzip_json(provider);assert supplied['query']==j['query'] and supplied['complete_query'] is True
            for r in normalize_raw(supplied['rows']):
                if r['trade_date'] in rows:assert rows[r['trade_date']]==r,(s,r['trade_date'],'RAW_PROVIDER_CONFLICT')
                rows[r['trade_date']]=r
        assert set(j['expected'])<=rows.keys(),(s,'INCOMPLETE_RAW_COVERAGE')
        raw=[]
        for d in sorted(rows):
            r=rows[d];rr=dict(date=d,tradestatus=str(r['trade_status']),isST=str(r['is_st']))
            for a,b in [('open','open'),('high','high'),('low','low'),('close','close'),('preclose','pre_close'),('volume','volume'),('amount','amount_cny')]:rr[a]=str(r[b]) if r[b] is not None else ''
            if r['trade_status']==1:assert r['low']-.01<=r['amount_cny']/r['volume']<=r['high']+.01,(s,d,'AMOUNT_VOLUME_UNITS')
            raw.append(rr)
        daily,limits,susp=public._history_rows(dict(rows=raw),s)
        b=bindings[s];oldpath=FORK/b['path'];assert sha(oldpath)==b['sha256'];oldsec=read_gzip_json(oldpath)
        # Preserve the complete cached 2026 dividend query, including conflicts.
        # Exclude earlier actions because these accounts start without holdings.
        dividends=[r for r in oldsec['dividend'] if r['record_date']>=reg['start'] and r['ex_date']<=reg['liquidation_day']]
        proofs=[e for e in oldsec.get('corporate_action_evidence',[]) if any(e['raw_row_sha256']==digest(r) for r in dividends)]
        assert oldsec['query_coverage']['dividend']['complete_query'] is True
        sources=oldsec['source_lineage']['dividend_sources'];found2026=False
        for source in sources:
            p=FORK/source['path'];assert sha(p)==source['sha256'];payload=read_json(p) if p.suffix=='.json' else read_gzip_json(p)
            year=str(payload.get('query',{}).get('year',''))
            if year=='2026':found2026=True
        assert found2026,(s,'NO_COMPLETE_2026_DIVIDEND_SOURCE')
        secs[s]=dict(daily=daily,stk_limit=limits,suspend_d=susp,dividend=dividends,corporate_action_evidence=proofs,
            query_coverage={api:dict(complete_query=True,start_date=j['expected'][0],end_date=j['expected'][-1]) for api in ['daily','stk_limit','suspend_d','dividend']},
            source_lineage=dict(cached_raw_sha256=j['cached_sha256'],provider_sha256=sha(provider) if j['query'] else None,old_security_sha256=b['sha256'],dividend_sources=sources))
        lineage.append(dict(symbol=s,raw_rows_sha256=digest(rows),dividend_source_security_sha256=b['sha256']))
    data=dict(schema='BerkshireCoverageExtensionRaw.v1',calendar_sessions=f['calendar'],benchmark_daily=f['benchmark'],securities=secs,
        new_share_holding_period_evidence_sha256=assembly['old_binding']['new_share_holding_period_evidence_sha256'],
        terminal_dates={s:m['out_date'].replace('-','') for s,m in oldmeta['records'].items() if s in secs and m.get('out_date')},
        source_lineage=dict(account_plan_sha256=sha(EXT/'account-source-plan.json'),security_bindings=lineage))
    data['payload_sha256']=digest(data);write_gzip_json(dest,data)
    account_reg=dict(created_at=datetime.now(timezone.utc).isoformat(),raw_file_sha256=sha(dest),raw_payload_sha256=data['payload_sha256'],
        signal_sha256=sha(EXT/'signals.json.gz'),feature_sha256=sha(EXT/'features.npz'),plan_sha256=sha(EXT/'account-source-plan.json'),
        code_bindings=read_json(WORK/'account-registration.json')['code_bindings']|{str(Path(__file__).relative_to(FORK)):sha(__file__)},
        policy_bindings=read_json(WORK/'account-registration.json')['policy_bindings'],new_date_account_outcomes_observed=False)
    atomic_write_json(EXT/'account-registration.json',account_reg);atomic_write_json(REPORT/'extension-account-registration.json',account_reg)
    print('EXTENSION ACCOUNTS READY',len(secs),flush=True)


def run():
    reg=read_json(EXT/'registration.json');plan=read_json(EXT/'account-source-plan.json');ar=read_json(EXT/'account-registration.json')
    assert ar['plan_sha256']==sha(EXT/'account-source-plan.json') and ar['raw_file_sha256']==sha(EXT/'raw-account-inputs.json.gz')
    for p,h in (ar['code_bindings']|ar['policy_bindings']).items():assert sha(FORK/p)==h,p
    f=read_gzip_json(EXT/'signals.json.gz');assert sha(EXT/'signals.json.gz')==ar['signal_sha256'] and sha(EXT/'features.npz')==ar['feature_sha256']
    data=read_gzip_json(EXT/'raw-account-inputs.json.gz');assert data['payload_sha256']==ar['raw_payload_sha256']==digest({k:v for k,v in data.items() if k!='payload_sha256'})
    policy=read_json(FORK/'config/a_share_ten_session_portfolio_policy.json');evidence=sorted([e for v in data['securities'].values() for e in v['corporate_action_evidence']],key=lambda e:(e['ts_code'],e['ex_date'],e['raw_row_sha256']))
    protocol=P.protocol(policy);protocol['approved_corporate_action_evidence_sha256']=digest(evidence)
    protocol['cash_precision_policy']=read_json(FORK/'config/a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json')['cash_precision_policy']
    facts,audit=E._approved_action_facts(data,protocol,set(data['securities']))
    with np.load(EXT/'features.npz') as a:close,traded,exits=a['close'],a['traded'],a['exit']
    idx={s:i for i,s in enumerate(f['symbols'])};dates={d:i for i,d in enumerate(f['sessions'])}
    views={s:SignalDays(idx[s],dates,close,traded,exits) for s in data['securities']};summaries=[];failures=[]
    for spec in plan['specs']:
        for bps in plan['costs']:
            out=EXT/'results'/f"{spec['id']}-{bps}bps.json.gz";stpath=out.with_name(out.name.replace('.json.gz','-statistics.json'))
            if out.exists():s=read_json(stpath);assert sha(out)==s['result_file_sha256'];summaries.append(s);continue
            try:
                result=simulate(spec,policy,data,views,facts,f['periods'],bps,{**reg,'industry_cap':spec['industry_cap'],'rebalance':spec['rebalance']})
                summary=stats(result,data,reg['signal_dates'],policy);result['registration_sha256']=sha(EXT/'account-registration.json');write_gzip_json(out,result)
                summary.update(arm_id=spec['id'],slippage_bps=bps,result_path=str(out.relative_to(FORK)),result_file_sha256=sha(out),new_cash_start=True,forward_observation=False)
                atomic_write_json(stpath,summary);summaries.append(summary)
                print('EXTENSION COMPLETE',spec['id'],bps,summary['net_total_return'],summary['maximum_drawdown'],flush=True)
            except Exception as exc:
                fail=dict(arm=spec['id'],bps=bps,error=type(exc).__name__,reason=str(exc),status='BLOCKED_NOT_A_RETURN')
                atomic_write_json(EXT/'account-failures'/f"{spec['id']}-{bps}bps.json",fail)
                if hasattr(exc,'partial_account'):write_gzip_json(EXT/'account-failures'/f"{spec['id']}-{bps}bps-partial.json.gz",exc.partial_account)
                failures.append(fail);print('EXTENSION BLOCKED',spec['id'],bps,str(exc),flush=True)
    atomic_write_json(REPORT/'extension-results.json',dict(summaries=summaries,failures=failures,registration_sha256=sha(EXT/'account-registration.json'),action_audit=audit,
        methodology=plan['account_method'],formal_purchase_enabled=False))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['signals','source_plan','collect','assemble','run']);a=p.parse_args();globals()[a.stage]()
