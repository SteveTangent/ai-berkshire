"""Exact native PIT quality for the X2 opportunity stream, without a proxy.

Quality is a company-local predicate. Evaluating it only for X4 opportunities
is algebraically the same intersection as evaluating every U_L stock, because
RS, industry references and priority were already frozen on U_L. No quality
membership is carried forward from a prior review date.
"""
from copy import deepcopy
from datetime import datetime, timezone
import sqlite3
import time

import a_share_portfolio_source_export as source
from a_share_fusion_prepare import ROOT, FORK, WORK, REPORT, CONFIG, BASE, sha
from a_share_portfolio_io import read_json, read_gzip_json, atomic_write_json, write_gzip_json, digest


def run(industry_lag=False):
    suffix='-industry-lag1' if industry_lag else ''
    frozen=read_gzip_json(WORK/f'frozen-signals{suffix}.json.gz')
    cfg,loaded=source._load_config()
    cfg['strategy_identity']['fork_commit']='8ae32dfab0eda6ee29a75a5903984260f1f0e274'
    identity=source._verify_current_strategy_identity(cfg)
    con=sqlite3.connect(f"file:{ROOT/loaded['schedule']['sources']['pit_database']}?mode=ro",uri=True)
    u=source._effective_universe(cfg,loaded)
    allowed,task_audit=source._allowed_task_ids(con,config=cfg,loaded=loaded,universe=u)
    adapter=source._load_adapter();policy=cfg['quality_evaluation_policy']
    old={p['date']:set(p['ablation']['references']['berkshire_symbols']) for p in read_gzip_json(BASE/'frozen-candidates.json.gz')['periods']}
    results=[];failures=[];start=time.monotonic()
    for i,p in enumerate(frozen['periods']):
        day=p['day'];symbols=sorted(p['entries']['X4'])
        if not symbols:
            results.append({'day':day,'eligible':[],'statuses':{},'status':'COMPLETE_EMPTY_OPPORTUNITY_STREAM'})
            continue
        out=WORK/f'daily-quality{suffix}'/f'{day}.json.gz'
        prior=WORK/'daily-quality'/f'{day}.json.gz'
        if industry_lag and not out.exists() and prior.exists():
            saved=read_gzip_json(prior)
            if saved['opportunity_symbols']==symbols:
                results.append({k:saved[k] for k in ('day','eligible','statuses','status','parity_on_old_date')}
                    |{'reused_source_path':str(prior.relative_to(FORK)),'reused_source_sha256':sha(prior)})
                continue
        if out.exists():
            saved=read_gzip_json(out)
            assert saved['opportunity_symbols']==symbols and saved['frozen_signal_sha256']==frozen['content_sha256']
            results.append({k:saved[k] for k in ('day','eligible','statuses','status','parity_on_old_date')})
            continue
        try:
            cc=deepcopy(cfg);cc['test_date']=day
            cc['freeze_at']=f'{day[:4]}-{day[4:6]}-{day[6:]}T15:30:00+08:00'
            cc['manifest_sha256']=digest({'scope_sha256':sha(CONFIG),'day':day,'opportunities':symbols,'source_task_audit':digest(task_audit)})
            manifest,freeze=source._synthetic_manifest(cc,{'eligible_symbols':symbols})
            manifest['fixed_sample']['purpose']='Exact native quality predicate on frozen U_L technical opportunities; not a full-market quality export.'
            manifest['universe_contract']['scope_kind']='fixed_pilot'
            material=source.export._prepare_freeze_material(connection=con,manifest=manifest,frozen=freeze,allowed_task_ids=allowed)
            source._replace_legacy_share_selection(con,material=material,frozen=freeze,allowed_task_ids=allowed)
            receipts=source.neutral._task_receipts(con,material['used_rows'])
            integrity=source.neutral._validate_source_row_integrity(manifest=manifest,used_rows=material['used_rows'],task_receipts=receipts)
            row_set=source.neutral._selected_source_slice_task_row_set(material['used_rows'])
            bundle={'schema_version':source.neutral.INPUT_SCHEMA,'freeze_at':freeze['freeze_at'],
                'market':source.neutral.MARKET,'strategy_identity':identity,
                'source_contract':{'provider':'Tushare-compatible user-attested official-data mirror',
                    'provider_role':'neutral_pit_source','ledger_sha256':digest(material['used_rows']),
                    'selected_source_slice_row_set_receipt_sha256':digest(row_set),
                    'annual_anchor_query_complete_scope':'selected_source_slice_as_frozen_by_this_receipt',
                    'foundation_full_ledger_row_set_attested':False,'provider_query_completeness_attested':False},
                'calendar_contract':material['calendar'],'universe_contract':material['universe'],'companies':material['companies']}
            bundle['payload_sha256']=digest(bundle)
            validated=adapter.validate_input(deepcopy(bundle),repository_root=FORK)
            checks=[adapter.evaluate_company(company,freeze_at=validated['freeze_at_value'],
                history_policy=policy['history_policy'],ebit_basis=policy['ebit_basis']) for company in validated['companies_validated']]
            statuses={r['symbol']:r['status'] for r in checks}
            eligible=sorted(s for s,v in statuses.items() if v in ('PASS_STRICT','REVIEW_EXEMPT'))
            parity=eligible==sorted(set(symbols)&old[day]) if day in old else None
            assert parity is not False,(day,'NATIVE_QUALITY_SUBSET_PARITY_FAILED')
            artifact={'schema':'BerkshireFusionExactDailyQuality.v1','day':day,'status':'COMPLETE',
                'opportunity_symbols':symbols,'eligible':eligible,'statuses':statuses,'parity_on_old_date':parity,
                'source_identity':identity,'input_bundle':bundle,'screen_results':checks,'row_integrity':integrity,
                'source_rows':[material['used_rows'][k] for k in sorted(material['used_rows'])],
                'task_receipts':receipts,'row_set_receipt':row_set,'conflicts':material['conflicts'],
                'source_task_audit_sha256':digest(task_audit),'frozen_signal_sha256':frozen['content_sha256'],
                'script_sha256':sha(__file__),'full_quality_universe_export':False,
                'intersection_exact_without_full_pool_export':True,'model_calls':0,'asv3_runtime_used':False}
            write_gzip_json(out,artifact)
            results.append({k:artifact[k] for k in ('day','eligible','statuses','status','parity_on_old_date')})
        except Exception as exc:
            failure={'day':day,'status':'BLOCKED','error_class':type(exc).__name__,'reason':str(exc),
                'opportunity_symbols':symbols,'at':datetime.now(timezone.utc).isoformat()}
            failures.append(failure)
            atomic_write_json(WORK/'quality-failures'/f'{day}-{time.time_ns()}.json',failure)
            print('QUALITY BLOCKED',day,type(exc).__name__,str(exc),flush=True)
            break
        if i%50==0:print('exact native quality',day,i,'/',len(frozen['periods']),'elapsed',round(time.monotonic()-start),flush=True)
    summary={'status':'COMPLETE' if not failures and len(results)==len(frozen['periods']) else 'INCOMPLETE',
        'periods':results,'failures':failures,'source_task_audit':task_audit,'frozen_signal_sha256':frozen['content_sha256'],
        'exact_native_company_call':'a_share_pit_quality_screen.evaluate_company','model_calls':0}
    write_gzip_json(WORK/f'daily-quality{suffix}-result-{time.time_ns()}.json.gz',summary)
    if summary['status']=='COMPLETE':
        target=WORK/f'daily-quality{suffix}-complete.json.gz'
        assert not target.exists()
        write_gzip_json(target,summary)
    atomic_write_json(REPORT/f'daily-quality{suffix}-status.json',{k:v for k,v in summary.items() if k not in ('periods','source_task_audit')}
        |{'completed_days':len(results),'parity_dates':sum(r.get('parity_on_old_date') is True for r in results)})
    print('QUALITY',summary['status'],len(results),flush=True)


if __name__=='__main__':
    import sys
    run('--industry-lag1' in sys.argv)
