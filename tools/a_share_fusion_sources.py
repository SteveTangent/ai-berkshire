"""Neutral raw source preparation, collection and lineage for fusion research."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
import socket
import time

from a_share_portfolio_io import atomic_write_json, digest, read_json, read_gzip_json, write_gzip_json
from a_share_fusion_prepare import FORK, ROOT, WORK, REPORT, CONFIG, connection, sha
import a_share_batched_team_public_outcomes as public


class BoundedSocket:
    """Bound each protocol response and reject EOF; leave provider bytes unchanged."""
    def __init__(self, delegate, timeout=30, clock=time.monotonic):
        self.delegate=delegate;self.timeout=timeout;self.clock=clock
        self.deadline=clock()+timeout

    def __getattr__(self, name):
        return getattr(self.delegate,name)

    def send(self, data):
        self.deadline=self.clock()+self.timeout
        self.delegate.settimeout(self.timeout)
        self.delegate.sendall(data)
        return len(data)

    def recv(self, count):
        remaining=self.deadline-self.clock()
        if remaining<=0:raise TimeoutError('PUBLIC_RESPONSE_DEADLINE')
        self.delegate.settimeout(remaining)
        chunk=self.delegate.recv(count)
        if not chunk:raise ConnectionError('PUBLIC_RESPONSE_EOF')
        return chunk


def guard_public_connection():
    context=importlib.import_module('baostock.common.context')
    context.default_socket=BoundedSocket(context.default_socket)


def checked_rows(response, query_id):
    rows=public._query_rows(response,query_id)
    assert str(response.error_code)=='0',f'PUBLIC_PAGINATION_FAILED:{query_id}:code={response.error_code}'
    return rows


def normalize_raw(raw):
    rows=[]
    for r in raw:
        row={'trade_date':r['date'].replace('-',''),'trade_status':int(r['tradestatus']),'is_st':int(r['isST'])}
        for dst,src in [('open','open'),('high','high'),('low','low'),('close','close'),('pre_close','preclose'),('volume','volume'),('amount_cny','amount')]:
            row[dst]=float(r[src]) if r.get(src) not in ('',None) else None
        rows.append(row)
    return rows


def prepare_gap_recovery():
    """Same requested economic records, smaller queries; no strategy change."""
    assert not (WORK/'source-gap-recovery.json').exists()
    original=read_json(WORK/'raw-query-manifest.json')
    meta=read_gzip_json(WORK/'market-manifest.json.gz');cal=meta['calendar']
    c=connection();jobs=[];missing_total=0;cached_total=0;already=[]
    for q in original['queries']:
        symbol=q['ts_code'];target=WORK/'raw-bars'/f'{symbol}.json.gz'
        terminal=meta['records'][symbol].get('out_date','').replace('-','')
        expected=[d for d in cal if q['start_date']<=d<=q['end_date'] and (not terminal or d<terminal)]
        if target.exists():
            saved=read_gzip_json(target)
            assert set(expected)<={r['trade_date'] for r in saved['rows']},(symbol,'COLLECTED_HISTORY_TRUNCATED')
            already.append({'symbol':symbol,'sha256':sha(target)});continue
        rows=[dict(r) for r in c.execute('select trade_date,open,high,low,close,pre_close,volume,amount_cny,trade_status,is_st,adjustment,source,fetched_at from execution_bars where ts_code=? and trade_date between ? and ? and source=? order by trade_date',
            (symbol,q['start_date'],q['end_date'],'baostock.query_history_k_data_plus.adjustflag_3'))]
        byday={r['trade_date']:r for r in rows}
        missing=[d for d in expected if d not in byday]
        gaps=[]
        for day in missing:
            if gaps and cal.index(day)==cal.index(gaps[-1][-1])+1:gaps[-1].append(day)
            else:gaps.append([day])
        piece=WORK/'raw-cache-pieces'/f'{symbol}.json.gz'
        write_gzip_json(piece,{'rows':rows,'source':'neutral execution_bars pure BaoStock rows','source_rows_sha256':digest(rows)})
        jobs.append({'query':q,'piece_path':str(piece.relative_to(FORK)),'piece_sha256':sha(piece),
            'queries':[raw_query(symbol,ds[0],ds[-1]) for ds in gaps], 'expected_days':expected})
        missing_total+=len(missing);cached_total+=len(rows)
    plan={'schema':'BerkshireNeutralSourceGapRecovery.v1','created_at':datetime.now(timezone.utc).isoformat(),
        'reason':'Prior anonymous BaoStock sessions failed together during concurrent use. Recover sequentially in one connection; reuse successful raw responses. Decompose remaining full-history requests into missing contiguous date ranges while preserving original target coverage.',
        'original_raw_manifest_sha256':sha(WORK/'raw-query-manifest.json'),
        'original_dividend_manifest_sha256':sha(WORK/'dividend-query-manifest.json'),
        'jobs':jobs,'completed_raw':already,'gap_queries':sum(len(j['queries']) for j in jobs),
        'raw_rows_to_fetch':missing_total,'cached_raw_rows_reused':cached_total,'model_calls':0,
        'source_endpoint_changed':False,'strategy_rules_changed':False,'automatic_retry_within_run':False}
    atomic_write_json(WORK/'source-gap-recovery.json',plan)
    atomic_write_json(REPORT/'source-recovery-status.json',{k:v for k,v in plan.items() if k not in ('jobs','completed_raw')})
    print('GAP RECOVERY',len(jobs),'symbols',plan['gap_queries'],'queries',missing_total,'rows to fetch',cached_total,'reused',flush=True)


def recover_sequential():
    plan=read_json(WORK/'source-gap-recovery.json')
    socket.setdefaulttimeout(30);bs=importlib.import_module('baostock')
    assert bs.login().error_code=='0'
    started=time.monotonic();completed=0
    try:
        for i,job in enumerate(plan['jobs']):
            q=job['query'];target=WORK/'raw-bars'/f"{q['ts_code']}.json.gz"
            if target.exists():continue
            piece=FORK/job['piece_path'];assert sha(piece)==job['piece_sha256']
            rows={r['trade_date']:{k:v for k,v in r.items() if k not in ('source','adjustment','fetched_at')} for r in read_gzip_json(piece)['rows']}
            bindings=[]
            for sub in job['queries']:
                snapshot=WORK/'raw-gap-provider'/f'{digest(sub)}.json.gz'
                if snapshot.exists():
                    payload=read_gzip_json(snapshot);assert payload['query']==sub
                    raw=payload['rows']
                else:
                    fmt=lambda d:f'{d[:4]}-{d[4:6]}-{d[6:]}'
                    response=bs.query_history_k_data_plus(sub['provider_code'],sub['fields'],start_date=fmt(sub['start_date']),end_date=fmt(sub['end_date']),frequency='d',adjustflag='3')
                    raw=checked_rows(response,digest(sub))
                    write_gzip_json(snapshot,{'query':sub,'rows':raw,'retrieved_at':datetime.now(timezone.utc).isoformat(),'source_id':public.SOURCE_ID})
                for r in normalize_raw(raw):
                    if r['trade_date'] in rows:assert r==rows[r['trade_date']],'RAW_SOURCE_CONFLICT'
                    rows[r['trade_date']]=r
                bindings.append({'path':str(snapshot.relative_to(FORK)),'sha256':sha(snapshot)})
            assert set(job['expected_days'])<=set(rows),(q['ts_code'],'RAW_RANGE_INCOMPLETE')
            write_gzip_json(target,{'symbol':q['ts_code'],'query':q,'rows':[rows[d] for d in sorted(rows)],
                'complete_query':True,'source':'BaoStock original cached rows plus same-source gap queries',
                'source_cache_piece_sha256':job['piece_sha256'],'source_cache_piece_path':job['piece_path'],
                'gap_sources':bindings,'source_gap_plan_sha256':sha(WORK/'source-gap-recovery.json')})
            completed+=1
            if (i+1)%100==0:print('raw gap completed',i+1,'/',len(plan['jobs']),'elapsed',round(time.monotonic()-started),flush=True)
        print('ALL RAW HISTORIES COMPLETE',flush=True)
        manifest=read_json(WORK/'dividend-query-manifest.json')
        for i,q in enumerate(manifest['queries']):
            path=WORK/'dividends'/f"{q['ts_code']}-{q['year']}.json.gz"
            if path.exists():continue
            response=bs.query_dividend_data(code=q['provider_code'],year=q['year'],yearType='operate')
            rows=checked_rows(response,digest(q))
            write_gzip_json(path,{'query':q,'rows':rows,'complete_query':True,'source_id':public.SOURCE_ID,
                'fetched_at':datetime.now(timezone.utc).isoformat(),'raw_rows_unmodified':True,
                'recovery_plan_sha256':sha(WORK/'source-gap-recovery.json')})
            if (i+1)%500==0:print('dividend recovery',i+1,'/',len(manifest['queries']),'elapsed',round(time.monotonic()-started),flush=True)
        atomic_write_json(WORK/'source-recovery-complete.json',{'status':'COMPLETE','plan_sha256':sha(WORK/'source-gap-recovery.json'),
            'elapsed_seconds':time.monotonic()-started,'completed_at':datetime.now(timezone.utc).isoformat()})
    except Exception as exc:
        failure={'stage':'SEQUENTIAL_GAP_RECOVERY','error_class':type(exc).__name__,'reason':str(exc),
            'at':datetime.now(timezone.utc).isoformat(),'completed_raw':completed}
        atomic_write_json(WORK/'source-failures'/f'{time.time_ns()}.json',failure)
        print('RECOVERY BLOCKED',type(exc).__name__,str(exc),flush=True)
    finally:bs.logout()


def recover_priority():
    """Same frozen data queries, Q/control securities first, one connection."""
    plan=read_json(WORK/'source-gap-recovery.json')
    manifest=read_json(WORK/'dividend-query-manifest.json')
    frozen=read_gzip_json(WORK/'frozen-signals.json.gz')
    old=read_gzip_json(FORK/'local/ten-session-portfolio-20260905/frozen-candidates.json.gz')
    priority=set()
    for p in frozen['periods']:
        for arm in ('Q1','Q2','Q3','C1_Q_MATCH'):priority.update(p['entries'].get(arm,[])[:20])
    for p in old['periods']:
        priority.update(next(a['audit_symbols'][:20] for a in p['ablation']['arms'] if a['arm_id']=='B_K1_TOP10'))
    current=read_gzip_json(WORK/'frozen-signals-industry-lag1-with-x2.json.gz')
    native_events={s for p in current['periods'] for a in ('X1','X2') for s in p['entries'].get(a,[])}
    broad_events={s for p in current['periods'] for s in p['entries']['X4']}
    priority.update(native_events)
    meta=read_gzip_json(WORK/'market-manifest.json.gz')
    ordered=sorted(meta['symbols'],key=lambda s:(0 if s in priority else 1 if s in broad_events else 2,s))
    jobs={j['query']['ts_code']:j for j in plan['jobs']}
    divs={}
    for q in manifest['queries']:divs.setdefault(q['ts_code'],[]).append(q)
    socket.setdefaulttimeout(30);bs=importlib.import_module('baostock')
    assert bs.login().error_code=='0'
    guard_public_connection()
    atomic_write_json(WORK/'active-source-worker.json',{'pid':os.getpid(),'stage':'recover_priority','priority_symbols':len(priority),
        'started_at':datetime.now(timezone.utc).isoformat(),'source':'BaoStock credential-free'})
    start=time.monotonic();completed=[];current=None
    try:
        for i,s in enumerate(ordered):
            current=s;target=WORK/'raw-bars'/f'{s}.json.gz'
            if not target.exists():
                job=jobs[s];q=job['query'];piece=FORK/job['piece_path']
                assert sha(piece)==job['piece_sha256']
                rows={r['trade_date']:{k:v for k,v in r.items() if k not in ('source','adjustment','fetched_at')} for r in read_gzip_json(piece)['rows']}
                bindings=[]
                for sub in job['queries']:
                    snapshot=WORK/'raw-gap-provider'/f'{digest(sub)}.json.gz'
                    if snapshot.exists():
                        payload=read_gzip_json(snapshot);assert payload['query']==sub
                        raw=payload['rows']
                    else:
                        fmt=lambda d:f'{d[:4]}-{d[4:6]}-{d[6:]}'
                        response=bs.query_history_k_data_plus(sub['provider_code'],sub['fields'],start_date=fmt(sub['start_date']),end_date=fmt(sub['end_date']),frequency='d',adjustflag='3')
                        raw=checked_rows(response,digest(sub))
                        write_gzip_json(snapshot,{'query':sub,'rows':raw,'retrieved_at':datetime.now(timezone.utc).isoformat(),'source_id':public.SOURCE_ID})
                    for r in normalize_raw(raw):
                        if r['trade_date'] in rows:assert r==rows[r['trade_date']],'RAW_SOURCE_CONFLICT'
                        rows[r['trade_date']]=r
                    bindings.append({'path':str(snapshot.relative_to(FORK)),'sha256':sha(snapshot)})
                assert set(job['expected_days'])<=set(rows),(s,'RAW_RANGE_INCOMPLETE')
                write_gzip_json(target,{'symbol':s,'query':q,'rows':[rows[d] for d in sorted(rows)],'complete_query':True,
                    'source':'BaoStock original cached rows plus same-source gap queries',
                    'source_cache_piece_sha256':job['piece_sha256'],'source_cache_piece_path':job['piece_path'],
                    'gap_sources':bindings,'source_gap_plan_sha256':sha(WORK/'source-gap-recovery.json')})
            for q in divs.get(s,[]):
                path=WORK/'dividends'/f"{s}-{q['year']}.json.gz"
                if path.exists():continue
                response=bs.query_dividend_data(code=q['provider_code'],year=q['year'],yearType='operate')
                rows=checked_rows(response,digest(q))
                write_gzip_json(path,{'query':q,'rows':rows,'complete_query':True,'source_id':public.SOURCE_ID,
                    'fetched_at':datetime.now(timezone.utc).isoformat(),'raw_rows_unmodified':True,
                    'recovery_plan_sha256':sha(WORK/'source-gap-recovery.json')})
            completed.append(s)
            atomic_write_json(WORK/'source-worker-current.json',{'completed_symbols':len(completed),
                'total_symbols':len(ordered),'last_symbol':s,'pid':os.getpid(),
                'elapsed_seconds':time.monotonic()-start,'updated_at':datetime.now(timezone.utc).isoformat()})
            if (i+1)%50==0:
                status={'completed_symbols':len(completed),'total_symbols':len(ordered),'priority_symbols':len(priority),
                    'priority_complete':len(completed)>=len(priority),'elapsed_seconds':time.monotonic()-start,
                    'last_symbol':s,'pid':os.getpid(),'updated_at':datetime.now(timezone.utc).isoformat()}
                atomic_write_json(WORK/'source-worker-progress.json',status)
                print('source complete',len(completed),'/',len(ordered),'priority',len(priority),'elapsed',round(time.monotonic()-start),flush=True)
            if (WORK/'STOP_SOURCE_AFTER_CURRENT.json').exists():
                atomic_write_json(WORK/f'source-paused-{time.time_ns()}.json',{'completed_symbols':completed,'reason':'Explicit local stop sentinel after completed security','current':s})
                return
        atomic_write_json(WORK/'source-recovery-complete.json',{'status':'COMPLETE','plan_sha256':sha(WORK/'source-gap-recovery.json'),
            'elapsed_seconds':time.monotonic()-start,'completed_at':datetime.now(timezone.utc).isoformat()})
    except Exception as exc:
        failure={'stage':'PRIORITY_SEQUENTIAL_RECOVERY','symbol':current,'error_class':type(exc).__name__,'reason':str(exc),
            'at':datetime.now(timezone.utc).isoformat(),'completed_symbols':completed}
        atomic_write_json(WORK/'source-failures'/f'{time.time_ns()}.json',failure)
        print('RECOVERY BLOCKED',current,type(exc).__name__,str(exc),flush=True)
    finally:bs.logout()


def raw_query(symbol,start,end):
    return {'kind':'unadjusted_history','ts_code':symbol,'provider_code':public._code(symbol),
            'start_date':start,'end_date':end,'fields':public.HISTORY_FIELDS,'adjustflag':'3'}


def prepare_raw():
    assert not (WORK/'raw-query-manifest.json').exists()
    cfg=read_json(CONFIG);meta=read_gzip_json(WORK/'market-manifest.json.gz')
    calendar=meta['calendar'];start=calendar[calendar.index(cfg['start'])-321];end=cfg['liquidation_day']
    c=connection();queries=[];cached=[];units={'checked':0,'out_of_range':0,'zero_volume_traded':0}
    for i,s in enumerate(meta['symbols']):
        listing=meta['records'][s]['list_date'].replace('-','')
        terminal=meta['records'][s].get('out_date','').replace('-','')
        lo=max(start,listing);hi=min(end,terminal) if terminal else end
        q=raw_query(s,lo,hi)
        rows=[dict(r) for r in c.execute('select trade_date,open,high,low,close,pre_close,volume,amount_cny,trade_status,is_st,adjustment,source,fetched_at from execution_bars where ts_code=? and trade_date between ? and ? order by trade_date',(s,lo,hi))]
        expected={d for d in calendar if lo<=d<=hi and (not terminal or d<terminal)}
        dates={r['trade_date'] for r in rows}
        pure=all(r['source']=='baostock.query_history_k_data_plus.adjustflag_3' and r['adjustment']=='none' for r in rows)
        if expected<=dates and pure:
            normalized=[]
            for r in rows:
                if r['trade_status']==1:
                    if not r['volume'] or r['volume']<=0:units['zero_volume_traded']+=1
                    else:
                        vwap=r['amount_cny']/r['volume'];units['checked']+=1
                        if not r['low']-.01<=vwap<=r['high']+.01:units['out_of_range']+=1
                normalized.append({'trade_date':r['trade_date'],**{k:r[k] for k in ('open','high','low','close','pre_close','volume','amount_cny','trade_status','is_st')}})
            path=WORK/'raw-bars'/f'{s}.json.gz'
            write_gzip_json(path,{'symbol':s,'query':q,'rows':normalized,
                'source':'read-only neutral execution_bars, exact BaoStock raw provider values',
                'source_rows_sha256':digest(rows),'source_path':'.cache/asv3_quant/strategy_history.sqlite',
                'complete_query':True,'expected_session_count':len(expected)})
            cached.append({'symbol':s,'path':str(path.relative_to(FORK)),'sha256':sha(path)})
        else:
            queries.append(q)
        if (i+1)%500==0:print('raw coverage',i+1,'/',len(meta['symbols']),'new requests',len(queries),flush=True)
    manifest={'schema':'BerkshireFusionRawQueries.v1','created_at':datetime.now(timezone.utc).isoformat(),
        'source_id':public.SOURCE_ID,'queries':queries,'queries_sha256':digest(queries),
        'cached':cached,'cached_count':len(cached),'new_query_count':len(queries),'start':start,'end':end,
        'scope':'All historical mainboard members before new AV signals; no outcome-based universe selection.',
        'unit_preflight':units,'credential_sent':False,'model_calls':0,'real_orders':0}
    atomic_write_json(WORK/'raw-query-manifest.json',manifest)
    atomic_write_json(REPORT/'raw-source-preflight.json',{k:v for k,v in manifest.items() if k not in ('queries','cached')})
    print('RAW SOURCE PLAN',len(cached),'cached',len(queries),'to collect',units,flush=True)


def collect_raw():
    manifest=read_json(WORK/'raw-query-manifest.json')
    assert manifest['queries_sha256']==digest(manifest['queries'])
    socket.setdefaulttimeout(30)
    bs=importlib.import_module('baostock');login=bs.login()
    assert login.error_code=='0','RAW_SOURCE_LOGIN_FAILED'
    done=[];failures=[]
    try:
        for i,q in enumerate(manifest['queries']):
            target=WORK/'raw-bars'/f"{q['ts_code']}.json.gz"
            if target.exists():
                saved=read_gzip_json(target)
                assert saved['query']==q and saved['complete_query'] is True
                done.append({'symbol':q['ts_code'],'sha256':sha(target)});continue
            try:
                fmt=lambda d:f'{d[:4]}-{d[4:6]}-{d[6:]}'
                response=bs.query_history_k_data_plus(q['provider_code'],q['fields'],start_date=fmt(q['start_date']),end_date=fmt(q['end_date']),frequency='d',adjustflag='3')
                raw=public._query_rows(response,digest(q))
                # Preserve original response strings before normalization.
                snapshot=WORK/'raw-provider'/f'{digest(q)}.json.gz'
                write_gzip_json(snapshot,{'query':q,'rows':raw,'fetched_at':datetime.now(timezone.utc).isoformat(),'source_id':public.SOURCE_ID})
                rows=[]
                for r in raw:
                    day=r['date'].replace('-','');status=int(r['tradestatus'])
                    row={'trade_date':day,'trade_status':status,'is_st':int(r['isST'])}
                    for dst,src in [('open','open'),('high','high'),('low','low'),('close','close'),('pre_close','preclose'),('volume','volume'),('amount_cny','amount')]:
                        row[dst]=float(r[src]) if r.get(src) not in ('',None) else None
                    rows.append(row)
                write_gzip_json(target,{'symbol':q['ts_code'],'query':q,'rows':rows,'complete_query':True,
                    'source':public.SOURCE_ID,'raw_snapshot_path':str(snapshot.relative_to(FORK)),'raw_snapshot_sha256':sha(snapshot)})
                done.append({'symbol':q['ts_code'],'sha256':sha(target)})
            except Exception as exc:
                failure={'symbol':q['ts_code'],'query':q,'error_class':type(exc).__name__,'reason':str(exc),
                         'at':datetime.now(timezone.utc).isoformat()}
                failures.append(failure)
                atomic_write_json(WORK/'source-failures'/f'{time.time_ns()}.json',failure)
                # Preserve the failed batch; source recovery is a separate call.
                break
            if (i+1)%100==0:print('raw collected',i+1,'/',len(manifest['queries']),flush=True)
    finally:
        bs.logout()
    receipt={'status':'COMPLETE' if not failures else 'INCOMPLETE','manifest_sha256':sha(WORK/'raw-query-manifest.json'),
             'completed':done,'failures':failures,'credential_sent':False,'model_calls':0}
    atomic_write_json(WORK/f'raw-collection-receipt-{time.time_ns()}.json',receipt)
    print('RAW COLLECTION',receipt['status'],len(done),flush=True)


def prepare_dividends():
    assert not (WORK/'dividend-query-manifest.json').exists()
    cfg=read_json(CONFIG);meta=read_gzip_json(WORK/'market-manifest.json.gz')
    existing={}
    for i,path in enumerate((FORK/'local').glob('**/public-outcomes/*.json')):
        snap=read_json(path);q=snap.get('query',{})
        if q.get('kind')!='implemented_dividends':continue
        key=digest(q)
        if key not in existing:
            public._load_snapshot(path,q)
            existing[key]={'path':str(path.relative_to(FORK)),'sha256':sha(path),'query':q}
    todo=[];cached=[]
    for s in meta['symbols']:
        r=meta['records'][s]
        first=max(int(cfg['start'][:4]),int(r['list_date'][:4]))
        last=min(int(cfg['end'][:4]),int(r['out_date'][:4])) if r.get('out_date') else int(cfg['end'][:4])
        for year in range(first,last+1):
            q={'kind':'implemented_dividends','ts_code':s,'provider_code':public._code(s),'year':str(year),'year_type':'operate'}
            if digest(q) in existing:cached.append(existing[digest(q)])
            else:todo.append(q)
    manifest={'schema':'BerkshireFusionDividendQueries.v1','created_at':datetime.now(timezone.utc).isoformat(),
        'queries':todo,'queries_sha256':digest(todo),'cached':cached,'cached_count':len(cached),'new_query_count':len(todo),
        'scope':'All historical mainboard study members and relevant calendar years; no outcome-driven filtering.',
        'model_calls':0,'credential_sent':False,'real_orders':0}
    atomic_write_json(WORK/'dividend-query-manifest.json',manifest)
    print('DIVIDEND PLAN',len(cached),'cached',len(todo),'new',flush=True)


def collect_dividends():
    manifest=read_json(WORK/'dividend-query-manifest.json')
    assert manifest['queries_sha256']==digest(manifest['queries'])
    socket.setdefaulttimeout(30)
    bs=importlib.import_module('baostock');login=bs.login()
    assert login.error_code=='0','DIVIDEND_SOURCE_LOGIN_FAILED'
    done=[];failures=[];start=time.monotonic()
    try:
        for i,q in enumerate(manifest['queries']):
            path=WORK/'dividends'/f"{q['ts_code']}-{q['year']}.json.gz"
            if path.exists():
                saved=read_gzip_json(path)
                assert saved['query']==q and saved['complete_query'] is True
                done.append({'symbol':q['ts_code'],'year':q['year'],'sha256':sha(path)});continue
            try:
                response=bs.query_dividend_data(code=q['provider_code'],year=q['year'],yearType='operate')
                rows=public._query_rows(response,digest(q))
                write_gzip_json(path,{'query':q,'rows':rows,'complete_query':True,'source_id':public.SOURCE_ID,
                    'fetched_at':datetime.now(timezone.utc).isoformat(),'raw_rows_unmodified':True})
                done.append({'symbol':q['ts_code'],'year':q['year'],'sha256':sha(path)})
            except Exception as exc:
                failure={'query':q,'error_class':type(exc).__name__,'reason':str(exc),'at':datetime.now(timezone.utc).isoformat()}
                failures.append(failure)
                atomic_write_json(WORK/'source-failures'/f'{time.time_ns()}.json',failure)
                break
            if (i+1)%250==0:print('dividend collected',i+1,'/',len(manifest['queries']),'elapsed',round(time.monotonic()-start),flush=True)
    finally:
        bs.logout()
    receipt={'status':'COMPLETE' if not failures else 'INCOMPLETE','manifest_sha256':sha(WORK/'dividend-query-manifest.json'),
        'completed':done,'failures':failures,'credential_sent':False,'model_calls':0}
    atomic_write_json(WORK/f'dividend-collection-receipt-{time.time_ns()}.json',receipt)
    print('DIVIDEND COLLECTION',receipt['status'],len(done),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['prepare_raw','collect_raw','prepare_dividends','collect_dividends','prepare_gap_recovery','recover_sequential','recover_priority'])
    globals()[p.parse_args().stage]()
