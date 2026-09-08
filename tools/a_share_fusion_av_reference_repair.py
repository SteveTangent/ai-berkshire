"""AV reference-boundary repair; original signals and outcomes remain archived."""
from collections import Counter
from datetime import datetime, timezone
import time

import numpy as np

import a_share_champion_learning_reconstruction as champion
from a_share_fusion_prepare import ROOT,FORK,WORK,REPORT,CONFIG,sha
from a_share_fusion_signals import anchored_signals
from a_share_portfolio_io import read_json,read_gzip_json,write_gzip_json,atomic_write_json,digest


def lifetime_history(calendar, query, end, terminal='', coverage_start=''):
    terminal=terminal.replace('-','')
    required_end=min(end,terminal) if terminal else end
    assert query['end_date']>=required_end,'AV_QUERY_END_SHORT_OF_LIFETIME'
    first=max(query['start_date'],coverage_start)
    return [d for d in calendar if first<=d<=end and (not terminal or d<terminal)]


def prepare():
    meta=read_gzip_json(WORK/'market-manifest.json.gz');cfg=read_json(CONFIG)
    assert sha(WORK/'features.npz')==meta['feature_file_sha256']
    with np.load(WORK/'features.npz') as f:
        ul,returns,liquidity=f['universe'],f['return120'],f['liquidity20']
    snapshots=read_json(ROOT/'.cache/asv3_quant/pit_industry_snapshots.json')['snapshots']
    days=meta['sessions'];idx={d:i for i,d in enumerate(days)};symbols=meta['symbols']
    eligible_days={s:set() for s in symbols}
    priorities={};industries={}
    bench={r['trade_date']:r['close'] for r in meta['benchmark']};calendar=meta['calendar']
    for i,d in enumerate(days):
        if d>cfg['end']:break
        snapshot=max((p for p in snapshots if p['available_from']<d),key=lambda p:p['available_from'])
        industry={r['ts_code']:r['industry_code'] for r in snapshot['records']};industries[d]=industry
        valid={symbols[j]:float(returns[i,j]) for j in np.flatnonzero(ul[i]) if np.isfinite(returns[i,j]) and symbols[j] in industry}
        groups={}
        for s,r in valid.items():groups.setdefault(industry[s],[]).append(r)
        median={g:float(np.median(v)) for g,v in groups.items()}
        ci=calendar.index(d);b=bench[d]/bench[calendar[ci-120]]-1
        pct=champion._percentiles({s:min(r-b,r-median[industry[s]]) for s,r in valid.items()})
        priorities[d]=pct
        for s in valid:eligible_days[s].add(d)
    assembly=read_json(WORK/'security-assembly-latest.json');bindings={r['symbol']:r for r in assembly['ready']}
    reference_audit=read_json(REPORT/'av-reference-boundary-audit.json')
    reference_days={r['symbol']:{x['day'] for x in r['changes']} for r in reference_audit['symbols_with_non_dividend_reference_changes']}
    required=[s for s in symbols if eligible_days[s]]
    pending=[];results={};checks=Counter();start=time.monotonic();warm_changes=[]
    for j,s in enumerate(required):
        out=WORK/'av-signals-reference-v4'/f'{s}.json.gz'
        if s not in bindings:pending.append(s);continue
        b=bindings[s];secpath=FORK/b['path'];assert sha(secpath)==b['sha256']
        rawpath=WORK/'raw-bars'/f'{s}.json.gz'
        raw=read_gzip_json(rawpath)
        history=lifetime_history(calendar,raw['query'],cfg['end'],meta['records'][s].get('out_date',''),
            coverage_start=cfg['start'][:4]+'0101')
        assert eligible_days[s]<=set(history),'AV_ELIGIBILITY_OUTSIDE_LISTED_LIFETIME'
        inputs={'raw_sha256':sha(rawpath),'security_sha256':b['sha256'],'signal_code_sha256':sha(FORK/'tools/a_share_fusion_signals.py'),
            'eligible_days_sha256':digest(sorted(eligible_days[s])),'lifetime_history_sha256':digest(history),
            'lifetime_source_record_sha256':digest(meta['records'][s]),
            'warm_action_coverage_amendment_sha256':sha(WORK/'av-warm-coverage-amendment.json'),
            'reference_boundary_audit_sha256':sha(REPORT/'av-reference-boundary-audit.json'),
            'reference_boundary_repair_code_sha256':sha(__file__)}
        if out.exists():
            saved=read_gzip_json(out);assert saved['inputs']==inputs
        elif s not in reference_days:
            original=WORK/'av-signals-v3'/f'{s}.json.gz'
            saved=read_gzip_json(original)
            unchanged_inputs={k:v for k,v in inputs.items() if k not in
                ('reference_boundary_audit_sha256','reference_boundary_repair_code_sha256')}
            assert saved['inputs']==unchanged_inputs
            saved={**saved,'inputs':inputs,'reused_unchanged_original_sha256':sha(original)}
            write_gzip_json(out,saved)
        else:
            sec=read_gzip_json(secpath)
            action_days=sorted({r['ex_date'] for r in sec['dividend']} | reference_days.get(s,set()))
            result,episodes,gaps=anchored_signals(raw['rows'],history,action_days,eligible_days[s])
            assert not gaps,(s,'AV_ANCHOR_HAS_UNKNOWN_SOURCE_GAP')
            # Truncating exactly at the midpoint must preserve every earlier
            # signal, including the handling of already observed actions.
            cut=days[len(days)//2]
            prefix=anchored_signals([r for r in raw['rows'] if r['trade_date']<=cut],
                [d for d in history if d<=cut],[d for d in action_days if d<=cut],eligible_days[s])[0]
            for arm in result:assert {d:r for d,r in result[arm].items() if d<=cut}==prefix[arm],(s,'AV_PREFIX_DRIFT')
            saved={'symbol':s,'inputs':inputs,'signals':result,'episodes':episodes,'source_gaps':gaps,
                'prefix_test':'PASS','first_valid_touch_requires_current_UL_and_RS_coverage':True,
                'private_champion_replication':False,'new_account_outcomes_used':False}
            write_gzip_json(out,saved)
        results[s]=saved
        oldpath=WORK/'av-signals-v3'/f'{s}.json.gz'
        if oldpath.exists():
            old=read_gzip_json(oldpath)
            for arm in saved['signals']:
                before,after=old['signals'][arm],saved['signals'][arm]
                if before!=after:
                    warm_changes.append({'symbol':s,'arm':arm,'old_signal_file_sha256':sha(oldpath),
                        'new_signal_file_sha256':sha(out),'removed_days':sorted(before.keys()-after.keys()),
                        'added_days':sorted(after.keys()-before.keys()),
                        'changed_reference_days':sorted(d for d in before.keys()&after.keys() if before[d]!=after[d])})
        for arm,ss in saved['signals'].items():checks[arm]+=len(ss)
        if (j+1)%250==0:print('AV source-bound signals',j+1,'/',len(required),'elapsed',round(time.monotonic()-start),flush=True)
    status={'status':'COMPLETE' if not pending else 'INCOMPLETE','ready_symbols':len(results),'required_symbols':len(required),
        'pending_symbols':pending,'signal_counts':dict(checks),'script_sha256':sha(__file__),
        'signal_code_sha256':sha(FORK/'tools/a_share_fusion_signals.py'),'at':datetime.now(timezone.utc).isoformat()}
    atomic_write_json(REPORT/'av-reference-v4-signal-readiness.json',status)
    atomic_write_json(REPORT/'av-reference-v4-signal-differences.json',{'amendment':read_json(WORK/'av-warm-coverage-amendment.json'),
        'current_script_sha256':sha(__file__),'changes_among_cached_old_signals':warm_changes,
        'outcome_informed_engineering_repair':True, 'reference_boundary_policy':'End anchor and rebase price history on observed raw pre-close discontinuity beyond one cent, whether or not present in dividend table; no event type, cash or free shares inferred.'})
    if pending:print('AV SOURCE PENDING',len(pending),'/',len(required),flush=True);return
    out=WORK/'frozen-signals-industry-lag1-with-av-reference-v4.json.gz';assert not out.exists()
    frozen=read_gzip_json(WORK/'frozen-signals-industry-lag1-with-x2.json.gz')
    perday={d:{'AV0':[],'AV1':[]} for d in priorities}
    for s,saved in results.items():
        for arm,ss in saved['signals'].items():
            for day in ss:perday[day][arm].append(s)
    symbolidx={s:i for i,s in enumerate(symbols)}
    for p in frozen['periods']:
        d=p['day'];i=idx[d]
        for arm,ss in perday[d].items():
            p['entries'][arm]=sorted(ss,key=lambda s:(-priorities[d][s],-liquidity[i,symbolidx[s]],s))
            p['industry'].update({s:industries[d][s] for s in ss})
    frozen.pop('content_sha256');frozen.update({'AV_status':'COMPLETE_RAW_REFERENCE_BOUNDARIES_AND_PREFIX_VERIFIED',
        'parent_signal_sha256':sha(WORK/'frozen-signals-industry-lag1-with-x2.json.gz'),
        'av_bindings':[{'symbol':s,'path':str((WORK/'av-signals-reference-v4'/f'{s}.json.gz').relative_to(FORK)),
            'sha256':sha(WORK/'av-signals-reference-v4'/f'{s}.json.gz')} for s in sorted(results)],'AV_definition_code_sha256':sha(__file__),
        'warm_action_coverage_amendment_sha256':sha(WORK/'av-warm-coverage-amendment.json'),
            'reference_boundary_audit_sha256':sha(REPORT/'av-reference-boundary-audit.json'),
            'reference_boundary_repair_code_sha256':sha(__file__)})
    frozen['content_sha256']=digest(frozen);write_gzip_json(out,frozen)
    print('AV SIGNALS FROZEN',dict(checks),frozen['content_sha256'],flush=True)


if __name__=='__main__':prepare()
