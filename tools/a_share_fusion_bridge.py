"""Explain baseline differences with sequential, fixed source/coverage controls."""
from copy import deepcopy
from datetime import datetime,timezone

import a_share_candidate_event_study as E
import a_share_ten_session_portfolio as P
from a_share_fusion_prepare import ROOT,FORK,WORK,REPORT,CONFIG,sha
from a_share_fusion_evidence import apply_supplements
from a_share_fusion_run import stats,frozen_signal_views
from a_share_portfolio_parameter_search import load_inputs,simulate
from a_share_portfolio_io import read_json,read_gzip_json,write_gzip_json,atomic_write_json,digest


def run():
    out=WORK/'baseline-bridge-v3';out.mkdir(exist_ok=True)
    x=load_inputs(FORK/'config/a_share_portfolio_parameter_search_20260906_v7.json')
    olddata=x['data'];assembly=read_json(WORK/'security-assembly-latest.json')
    bindings={r['symbol']:r for r in assembly['ready']}
    frozen=read_gzip_json(WORK/'frozen-signals-industry-lag1-with-x2.json.gz')
    matching={p['day']:p for p in frozen['periods'] if 'C1_Q_MATCH' in p['entries']}
    needed=set(olddata['securities'])|{s for p in matching.values() for s in p['entries']['C1_Q_MATCH'][:20]}
    assert needed<=bindings.keys()
    raw=deepcopy(olddata);raw.pop('payload_sha256')
    raw['securities']={s:read_gzip_json(FORK/bindings[s]['path']) for s in sorted(needed)}
    for s in raw['securities']:assert sha(FORK/bindings[s]['path'])==bindings[s]['sha256']
    raw['source_lineage']={'bridge_parent_sha256':olddata['payload_sha256'],
        'new_security_bindings':[bindings[s] for s in sorted(raw['securities'])]}
    apply_supplements(raw);raw['payload_sha256']=digest(raw)
    data_path=out/'source-data.json.gz';assert not data_path.exists();write_gzip_json(data_path,raw)
    evidence=sorted([e for s in raw['securities'].values() for e in s.get('corporate_action_evidence',[])],key=lambda e:(e['ts_code'],e['ex_date'],e['raw_row_sha256']))
    protocol=P.protocol(x['policy']);protocol['approved_corporate_action_evidence_sha256']=digest(evidence)
    protocol['cash_precision_policy']=read_json(FORK/'config/a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json')['cash_precision_policy']
    facts,_=E._approved_action_facts(raw,protocol,set(raw['securities']))
    new_signals=frozen_signal_views(needed,read_gzip_json(WORK/'market-manifest.json.gz')['feature_file_sha256'])
    snapshots=read_json(ROOT/'.cache/asv3_quant/pit_industry_snapshots.json')['snapshots']
    lag_context={d:{**p,'industry':{r['ts_code']:r for r in max((s for s in snapshots if s['available_from']<d),key=lambda s:s['available_from'])['records']}} for d,p in x['context'].items()}
    steps=[('RAW_SOURCE_ONLY',dict(x,data=raw,facts=facts)),
        ('PLUS_INDUSTRY_LAG1',dict(x,data=raw,facts=facts,context=lag_context)),
        ('PLUS_FULL_TECHNICAL_HISTORY',dict(x,data=raw,facts=facts,context=lag_context,signals=new_signals)),
        ('PLUS_COMMON_TECH_COVERAGE',dict(x,data=raw,facts=facts,context=lag_context,signals=new_signals,
            frozen={d:matching[d]['entries']['C1_Q_MATCH'] for d in x['frozen']}))]
    params={'review_sessions':20,'retain_rank':20,'industry_cap':2,'rebalance':'KEEP_SHARES'}
    reg={'created_at':datetime.now(timezone.utc).isoformat(),'code_sha256':sha(__file__),
        'old_registration_sha256':digest(x['registration']),'new_raw_file_sha256':sha(data_path),
        'new_signal_file_sha256':sha(WORK/'frozen-signals-industry-lag1-with-x2.json.gz'),
        'steps':[{'id':name,'frozen_ranking_sha256':digest(i['frozen']),'context_sha256':digest(i['context'])} for name,i in steps],
        'purpose':'Sequential descriptive bridge only; ordering is fixed, not a causal factor decomposition. No source/coverage gain is labelled strategy Alpha.',
        'slippage_bps':10,'parameters':params,'model_calls':0,'real_orders':0}
    atomic_write_json(out/'registration.json',reg)
    results=[]
    for name,inputs in steps:
        result=simulate(inputs,params,10);summary=stats(result,raw,sorted(inputs['frozen']),inputs['policy'])
        path=out/f'{name}.json.gz';write_gzip_json(path,result)
        summary.update(id=name,result_path=str(path.relative_to(FORK)),result_sha256=sha(path))
        results.append(summary);print('BRIDGE',name,summary['net_total_return'],flush=True)
    baseline=read_gzip_json(WORK/'controls/C1-10bps.json.gz')
    first=read_gzip_json(out/'RAW_SOURCE_ONLY.json.gz')
    raw_parity={k:first[k]==baseline[k] for k in ('daily','orders','actions','last_mark','final_liquidation')}
    matched=read_gzip_json(WORK/'results/q-v2/C1_Q_MATCH-10bps.json.gz')
    last=read_gzip_json(out/'PLUS_COMMON_TECH_COVERAGE.json.gz')
    matched_parity={k:last[k]==matched[k] for k in ('daily','orders','actions','last_mark','final_liquidation')}
    assert all(matched_parity.values()),('COMMON_COVERAGE_ENGINE_DRIFT',matched_parity)
    atomic_write_json(REPORT/'baseline-bridge.json',{'registration_sha256':digest(reg),'results':results,
        'raw_source_whole_account_parity':raw_parity,'common_coverage_matches_new_engine':matched_parity,
        'interpretation':'Apply sequential differences in this registered order only; no strategy performance claim for input coverage or source changes.'})


if __name__=='__main__':run()
