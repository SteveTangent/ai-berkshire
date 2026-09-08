"""Settlement-only phase coverage probe, without parameter selection."""
import argparse
from a_share_parameter_source_preflight import *

def run(version):
    assert version in ('v7', 'v8', 'v9', 'v10')
    x=load_inputs(FORK/'config/a_share_portfolio_parameter_search_20260906_v4.json')
    w=FORK/'local/parameter-search-source-amendment-20260906'
    x['data']=read_gzip_json(w/f'raw-outcomes-amended-{version}.json.gz')
    evidence=sorted([e for sec in x['data']['securities'].values() for e in sec.get('corporate_action_evidence',[])],key=lambda e:(e['ts_code'],e['ex_date'],e['raw_row_sha256']))
    p=P.protocol(x['policy']);p['approved_corporate_action_evidence_sha256']=digest(evidence)
    p['cash_precision_policy']=read_json(FORK/'config/a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json')['cash_precision_policy']
    x['facts'],_=E._approved_action_facts(x['data'],p,set(x['data']['securities']))
    rows=[]
    for d,phase in ((20,1),(30,1),(30,2)):
        par={**BASE_PARAMETERS,'review_sessions':d,'retain_rank':40}
        try:
            simulate(x,par,5,phase)
            row={'parameters':par,'phase':phase,'status':'COMPLETE'}
        except E.OutcomeBlocked as exc:
            row={'parameters':par,'phase':phase,'status':'BLOCKED','reason':str(exc)}
        rows.append(row);print(row,flush=True)
    atomic_write_json(w/f'preflight-{version}-phases.json',{'checks':rows,'source_sha256':x['data']['payload_sha256'],'parameters_selected':False})

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('version');run(p.parse_args().version)
