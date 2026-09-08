"""New-date source readiness and native quality; no retrospective OOS claim."""
from collections import Counter
from copy import deepcopy
from datetime import datetime,timezone
import sqlite3
import json
import argparse
import time
import a_share_portfolio_source_export as S
from a_share_coverage_prepare import ROOT,FORK,WORK,REPORT,CONFIG,sha,connection
from a_share_portfolio_io import read_json,read_gzip_json,write_gzip_json,atomic_write_json,digest

EXT=WORK/'extension-v2'


def register():
    dest=EXT/'registration.json';assert not dest.exists()
    c=connection();calendar=[r[0] for r in c.execute('select trade_date from benchmark_bars order by trade_date')]
    days=[d for d in calendar if '20260317'<=d<='20260813'];signals=days[::10]
    cfg,loaded=S._load_config();cfg['strategy_identity']['fork_commit']='8ae32dfab0eda6ee29a75a5903984260f1f0e274'
    identity=S._verify_current_strategy_identity(cfg)
    con=sqlite3.connect(f"file:{ROOT/loaded['schedule']['sources']['pit_database']}?mode=ro",uri=True)
    allowed,audit=S._allowed_task_ids(con,config=cfg,loaded=loaded,universe=S._effective_universe(cfg,loaded))
    inventory=[]
    for api in ['income','cashflow','fina_indicator','daily_basic','trade_cal']:
        rows=con.execute('select task_id,max(report_period),max(record_date),count(*) from source_rows where api_name=? group by task_id',(api,)).fetchall()
        rows=[r for r in rows if r[0] in allowed]
        inventory.append(dict(api=api,max_report_period=max((r[1] or '' for r in rows),default=''),max_record_date=max((r[2] or '' for r in rows),default=''),rows=sum(r[3] for r in rows)))
    body=dict(created_at=datetime.now(timezone.utc).isoformat(),identity=identity,config_sha256=sha(CONFIG),
        start='20260317',end='20260813',liquidation_day='20260814',signal_dates=signals,
        date_rule='Contiguous ten-session continuation from the old grid; last interval bounded by already-audited exchange-calendar coverage (20260814), not by outcomes.',
        development_only=True,forward_sample_count=0,selection='Fixed C0, C1 and P5_D20_R20 only; no newly optimized neighborhood winner.',
        source_task_audit=audit,allowed_task_ids=sorted(allowed),source_inventory=inventory,
        source_validation_repair='V1 incorrectly required all-market provider count equal to retained mainboard ST slice count; original source collection intentionally retained only its bound universe. V2 validates exact retained count, unique symbols and row coordinates, preserving every source value and failed V1 artifact.',
        source_completeness_limit='Source-slice task receipts only. New annual anchors and exact ST membership must be audited at each new date; missing/conflicting data is not backfilled.',
        market_last_date=calendar[-1],code_sha256=sha(__file__),model_calls=0,real_orders=0,formal_purchase_enabled=False)
    atomic_write_json(dest,body);atomic_write_json(REPORT/'extension-v2-registration.json',body)
    print('EXTENSION REGISTERED',signals,flush=True)


def quality():
    reg=read_json(EXT/'registration.json');assert sha(__file__)==reg['code_sha256']
    cfg,loaded=S._load_config();cfg['strategy_identity']['fork_commit']=reg['identity']['fork_commit']
    identity=S._verify_current_strategy_identity(cfg)
    con=sqlite3.connect(f"file:{ROOT/loaded['schedule']['sources']['pit_database']}?mode=ro",uri=True)
    allowed=frozenset(reg['allowed_task_ids'])
    current,audit=S._allowed_task_ids(con,config=cfg,loaded=loaded,universe=S._effective_universe(cfg,loaded))
    assert allowed==current and audit==reg['source_task_audit']
    rows=con.execute("select task_id,symbol,payload_json,row_id from source_rows where api_name='stock_basic' order by symbol,row_id").fetchall()
    master={};master_sources={}
    for task,s,text,rowid in rows:
        if task not in allowed:continue
        r=json.loads(text)
        if r.get('market')!='主板' or r.get('exchange') not in ['SSE','SZSE']:continue
        if not ((s.endswith('.SH') and s.startswith(('600','601','603','605'))) or (s.endswith('.SZ') and s.startswith(('000','001','002','003')))):continue
        economic={k:r.get(k) for k in ['ts_code','market','exchange','list_date','delist_date']}
        if s in master:assert master[s]==economic,(s,'MEMBERSHIP_SOURCE_CONFLICT')
        master[s]=economic;master_sources.setdefault(s,[]).append(rowid)
    adapter=S._load_adapter();policy=cfg['quality_evaluation_policy'];results=[]
    for day in reg['signal_dates']:
        out=EXT/'quality'/f'{day}.json.gz'
        if out.exists():
            old=read_gzip_json(out);assert old['registration_sha256']==sha(EXT/'registration.json')
            results.append({k:old[k] for k in ['day','eligible','status_counts','members','status']});continue
        try:
            listed=sorted(s for s,r in master.items() if r['list_date']<=day and (not r['delist_date'] or r['delist_date']>=day))
            taskrows=con.execute("select task_id,params_json,provider_row_count,retained_row_count,response_sha256 from task_state where task_group='historical_st_status' and api_name='stock_st' and status='completed' order by task_id").fetchall()
            tasks=[t for t in taskrows if json.loads(t[1]).get('trade_date')==day]
            assert len(tasks)==1,(day,'EXACT_ST_TASK_MISSING_OR_AMBIGUOUS')
            task=tasks[0];strows=con.execute('select symbol,row_id,payload_json from source_rows where task_id=? order by row_id',(task[0],)).fetchall()
            assert len(strows)==task[3] and task[2]>=task[3],(day,'ST_RETAINED_SLICE_INCOMPLETE')
            assert len({r[0] for r in strows})==len(strows),(day,'ST_DUPLICATE_SYMBOL')
            assert all(json.loads(r[2]).get('trade_date')==day and json.loads(r[2]).get('ts_code')==r[0] for r in strows),(day,'ST_ROW_COORDINATES')
            excluded={r[0] for r in strows};members=sorted(set(listed)-excluded)
            cc=deepcopy(cfg);cc['test_date']=day;cc['freeze_at']=f'{day[:4]}-{day[4:6]}-{day[6:]}T15:30:00+08:00'
            cc['manifest_sha256']=digest(dict(registration_sha256=sha(EXT/'registration.json'),day=day,members=members,st_task=task))
            manifest,freeze=S._synthetic_manifest(cc,dict(eligible_symbols=members))
            material=S.export._prepare_freeze_material(connection=con,manifest=manifest,frozen=freeze,allowed_task_ids=allowed)
            S._replace_legacy_share_selection(con,material=material,frozen=freeze,allowed_task_ids=allowed)
            receipts=S.neutral._task_receipts(con,material['used_rows'])
            integrity=S.neutral._validate_source_row_integrity(manifest=manifest,used_rows=material['used_rows'],task_receipts=receipts)
            rowset=S.neutral._selected_source_slice_task_row_set(material['used_rows'])
            bundle=dict(schema_version=S.neutral.INPUT_SCHEMA,freeze_at=freeze['freeze_at'],market=S.neutral.MARKET,strategy_identity=identity,
                source_contract=dict(provider='Tushare-compatible user-attested official-data mirror',provider_role='neutral_pit_source',
                    ledger_sha256=digest(material['used_rows']),selected_source_slice_row_set_receipt_sha256=digest(rowset),
                    annual_anchor_query_complete_scope='selected_source_slice_as_frozen_by_this_receipt',foundation_full_ledger_row_set_attested=False,provider_query_completeness_attested=False),
                calendar_contract=material['calendar'],universe_contract=material['universe'],companies=material['companies'])
            bundle['payload_sha256']=digest(bundle);v=adapter.validate_input(deepcopy(bundle),repository_root=FORK)
            checks=[adapter.evaluate_company(company,freeze_at=v['freeze_at_value'],history_policy=policy['history_policy'],ebit_basis=policy['ebit_basis']) for company in v['companies_validated']]
            eligible=sorted(r['symbol'] for r in checks if r['status'] in ('PASS_STRICT','REVIEW_EXEMPT'))
            counts=dict(Counter(r['status'] for r in checks))
            artifact=dict(schema='BerkshireNewDateNativeQuality.v1',day=day,status='SOURCE_VALIDATED_SCREEN',eligible=eligible,
                status_counts=counts,members=len(members),input_bundle=bundle,screen_results=checks,
                source_rows=[material['used_rows'][k] for k in sorted(material['used_rows'])],task_receipts=receipts,row_set_receipt=rowset,
                membership=dict(listed=listed,excluded_st=sorted(set(listed)&excluded),stock_st_task=task,stock_st_rows=strows,master_row_ids=master_sources),
                conflicts=material['conflicts'],row_integrity=integrity,registration_sha256=sha(EXT/'registration.json'),model_calls=0)
            write_gzip_json(out,artifact);results.append({k:artifact[k] for k in ['day','eligible','status_counts','members','status']})
            print('NEW DATE QUALITY',day,'members',len(members),'eligible',len(eligible),counts,flush=True)
        except Exception as exc:
            failure=dict(day=day,status='BLOCKED_SOURCE_PRECONDITION',reason=str(exc),error=type(exc).__name__,at=datetime.now(timezone.utc).isoformat())
            atomic_write_json(EXT/'failures'/f'{day}-{time.time_ns()}.json',failure);results.append(failure)
            print('NEW DATE BLOCKED',day,str(exc),flush=True)
    atomic_write_json(REPORT/'extension-v2-quality-status.json',dict(registration_sha256=sha(EXT/'registration.json'),dates=results,
        forward_observations=0,no_account_return_claim=True))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['register','quality']);a=p.parse_args();globals()[a.stage]()
