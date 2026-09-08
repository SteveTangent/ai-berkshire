"""Probe settlement coverage; never select parameters from partial outcomes."""
import argparse
from a_share_portfolio_parameter_search import *

def run(version):
    x=load_inputs(FORK/'config/a_share_portfolio_parameter_search_20260906_v2.json')
    work=FORK/'local/parameter-search-source-amendment-20260906'
    x['data']=read_gzip_json(work/f'raw-outcomes-amended-{version}.json.gz')
    evidence=sorted([e for sec in x['data']['securities'].values() for e in sec.get('corporate_action_evidence',[])],key=lambda e:(e['ts_code'],e['ex_date'],e['raw_row_sha256']))
    p=P.protocol(x['policy']);p['approved_corporate_action_evidence_sha256']=digest(evidence)
    p['cash_precision_policy']=read_json(FORK/'config/a_share_top10_k3_agent_reserved20_capital_protocol_supplemented.json')['cash_precision_policy']
    x['facts'],_=E._approved_action_facts(x['data'],p,set(x['data']['securities']))
    rows=[]
    for d in (20,30):
        for rank in (10,40):
            par={**BASE_PARAMETERS,'review_sessions':d,'retain_rank':rank}
            try:
                r=simulate(x,par,5);row={'parameters':par,'status':'COMPLETE','last_day':r['last_mark']['day']}
            except E.OutcomeBlocked as e:row={'parameters':par,'status':'BLOCKED','reason':str(e)}
            rows.append(row);print(row,flush=True)
    atomic_write_json(work/f'preflight-{version}.json',{'source_sha256':x['data']['payload_sha256'],'checks':rows,'parameters_selected':False})

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('version');run(p.parse_args().version)
