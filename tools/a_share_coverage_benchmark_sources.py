"""Credential-free primary CSI observations for the annualization audit."""
from datetime import datetime,timezone
import requests
from a_share_coverage_prepare import WORK,REPORT,sha
from a_share_portfolio_io import read_json,atomic_write_json


def run():
    base=WORK/'benchmark-long';base.mkdir(parents=True,exist_ok=True)
    queries=[dict(id=f'{code}-{label}',url='https://www.csindex.com.cn/csindex-home/perf/index-perf',
        params=dict(indexCode=code,startDate=start,endDate=end)) for code in ['000300','H00300']
        for label,start,end in [('base','20041231','20060106'),('2025end','20251219','20251231')]]
    queries.append(dict(id='official-factsheet',url='https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/indices/detail/files/zh_CN/000300factsheet.pdf',params={}))
    manifest=base/'queries.json'
    if not manifest.exists():atomic_write_json(manifest,dict(queries=queries,created_at=datetime.now(timezone.utc).isoformat(),credentials_sent=False))
    assert read_json(manifest)['queries']==queries
    for q in queries:
        out=base/(q['id']+'.response')
        if out.exists():print('CACHED',q['id']);continue
        try:
            r=requests.get(q['url'],params=q['params'],timeout=40,headers={'User-Agent':'Mozilla/5.0'})
            out.write_bytes(r.content)
            atomic_write_json(base/(q['id']+'.receipt.json'),dict(query=q,status=r.status_code,url=r.url,
                sha256=sha(out),retrieved_at=datetime.now(timezone.utc).isoformat(),credentials_sent=False))
            r.raise_for_status();print('FETCHED',q['id'],len(r.content),flush=True)
        except Exception as exc:
            atomic_write_json(base/(q['id']+'.failure.json'),dict(error=type(exc).__name__,reason=str(exc)))
            print('FAILED',q['id'],type(exc).__name__,flush=True)


if __name__=='__main__':run()
