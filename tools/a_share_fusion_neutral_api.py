"""Bound neutral Tushare-compatible data access; no legacy strategy imports."""
from datetime import datetime, timezone
import json
import os
import time
from urllib.request import Request, HTTPRedirectHandler, build_opener

from dotenv import load_dotenv

from a_share_fusion_prepare import ROOT, WORK, sha
from a_share_portfolio_io import read_json, digest, write_gzip_json, read_gzip_json


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def query(api, params, fields):
    binding=ROOT/'config/council_historical_full_alpha_replay_manifest.json'
    attested=read_json(binding)['official_tushare_ingestion_acceptance']['registered_source']
    load_dotenv(ROOT/'config/asv3-tushare.local.env',override=False)
    endpoint=os.getenv('ASV3_TUSHARE_PIT_API_URL') or os.getenv('ASV3_OFFICIAL_TUSHARE_API_URL') or 'https://api.tushare.pro'
    assert endpoint==attested['endpoint_origin']=='https://tuaremax.top'
    assert attested['attested_by']=='user' and attested['strict_research_equivalence_allowed'] is True
    assert attested['official_origin_claimed'] is False
    token=os.getenv('ASV3_OFFICIAL_TUSHARE_TOKEN','').strip()
    assert token,'NEUTRAL_DATA_CREDENTIAL_MISSING'
    public={'api_name':api,'params':params,'fields':fields,'endpoint':endpoint}
    path=WORK/'neutral-api'/f'{digest(public)}.json.gz'
    if path.exists():
        saved=read_gzip_json(path)
        assert saved['query']==public and saved['body'].get('code')==0
        return saved
    assert api in ('daily','dividend','index_daily','fund_daily','fund_div','fund_basic','adj_factor')
    payload={k:v for k,v in public.items() if k!='endpoint'}|{'token':token}
    request=Request(endpoint,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'},method='POST')
    start=time.monotonic()
    with build_opener(NoRedirect).open(request,timeout=30) as response:
        raw=response.read(10_000_001)
    assert len(raw)<=10_000_000,'NEUTRAL_RESPONSE_TOO_LARGE'
    # Never persist or print the credential even in a provider error message.
    text=raw.decode('utf-8').replace(token,'[REDACTED]')
    body=json.loads(text)
    artifact={'query':public,'body':body,'retrieved_at':datetime.now(timezone.utc).isoformat(),
        'elapsed_seconds':time.monotonic()-start,'source_attestation_sha256':sha(binding),
        'source_classification':'user_attested_official_tushare_mirror','official_origin':False,
        'credential_persisted':False,'model_calls':0}
    write_gzip_json(path,artifact)
    if body.get('code')!=0:
        raise ValueError(f'NEUTRAL_API_FAILURE:{api}:code={body.get("code")}')
    return artifact


if __name__=='__main__':
    probes=[('daily',{'trade_date':'20200817'},'ts_code,trade_date,open,high,low,close,pre_close,vol,amount'),
            ('dividend',{'ts_code':'600000.SH'},'ts_code,end_date,ann_date,div_proc,stk_div,stk_bo_rate,stk_co_rate,cash_div,cash_div_tax,record_date,ex_date,pay_date,div_listdate,imp_ann_date,base_date,base_share'),
            ('index_daily',{'ts_code':'H00300.CSI','start_date':'20200817','end_date':'20260318'},'ts_code,trade_date,open,high,low,close,pre_close')]
    for api,params,fields in probes:
        try:
            r=query(api,params,fields)
            print(api,'rows',len((r['body'].get('data') or {}).get('items',[])),'elapsed',round(r['elapsed_seconds'],2),flush=True)
        except Exception as e:print(api,'FAILED',type(e).__name__,str(e)[:140],flush=True)
