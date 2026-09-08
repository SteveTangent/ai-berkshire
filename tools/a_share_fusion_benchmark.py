"""Credential-free benchmark records and explicit ETF buy-and-hold accounting."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from decimal import Decimal,ROUND_FLOOR,ROUND_HALF_UP
from io import BytesIO
import json

import requests
from pypdf import PdfReader

from a_share_fusion_prepare import WORK,REPORT,FORK,CONFIG,sha
from a_share_portfolio_io import read_json,read_gzip_json,atomic_write_json,digest,write_gzip_json
from a_share_portfolio_run import write_csv
from a_share_portfolio_validation_diagnostics import metrics

BASE=WORK/'benchmark-public'
D=Decimal


def money(v):
    return D(v).quantize(D('.01'),rounding=ROUND_HALF_UP)


def etf_account(rows,events,bps,reinvest,initial='100000'):
    """Cash ETF ledger; dividend entitlement is fixed at record close."""
    days=[r['day'] for r in rows];assert days==sorted(set(days)) and len(days)>3
    for e in events:
        assert e['record_date']<e['ex_date']<=e['pay_date']
        assert all(e[k] in days for k in ('record_date','ex_date','pay_date'))
    cash=D(initial);qty=0;receivable=D(0);daily=[];orders=[];actions=[];entitled={};due={}
    index={d:i for i,d in enumerate(days)}
    reinvest_days={days[index[e['pay_date']]+1] for e in events if index[e['pay_date']]+1<len(days)-1}
    def fee(notional):return money(max(D(5),notional*D('.00025')))+money(notional*D(str(bps))/D(10000))
    for i,row in enumerate(rows):
        day=row['day'];op=D(row['open']);cl=D(row['close']);assert min(op,cl)>0
        previous_qty=qty;previous_equity=D(daily[-1]['equity']) if daily else D(initial)
        recognized=D(0);cost=D(0);buy_qty=0
        for e in events:
            if e['ex_date']==day:
                amount=money(D(entitled[e['ex_date']])*D(e['cash_per_unit']))
                receivable+=amount;recognized+=amount;due[e['ex_date']]=amount
                actions.append({'day':day,'type':'DIVIDEND_RECEIVABLE','amount':str(amount),'ex_date':e['ex_date']})
            if e['pay_date']==day:
                amount=due.pop(e['ex_date']);cash+=amount;receivable-=amount
                actions.append({'day':day,'type':'DIVIDEND_CASH_RECEIVED','amount':str(amount),'ex_date':e['ex_date']})
        if i==1 or (reinvest and day in reinvest_days and i<len(rows)-1):
            buy_qty=int((cash/op/D(100)).to_integral_value(rounding=ROUND_FLOOR))*100
            while buy_qty and D(buy_qty)*op+fee(D(buy_qty)*op)>cash:buy_qty-=100
            if buy_qty:
                notional=D(buy_qty)*op;cost=fee(notional);cash-=notional+cost;qty+=buy_qty
                orders.append({'day':day,'side':'BUY','quantity':buy_qty,'price':str(op),'fees':str(cost)})
        if i==len(rows)-1:
            assert not due and receivable==0
            notional=D(qty)*op;cost=fee(notional) if qty else D(0)
            orders.append({'day':day,'side':'SELL_FINAL_LIQUIDATION','quantity':qty,'price':str(op),'fees':str(cost)})
            cash+=notional-cost;qty=0
            liquidation={'day':day,'equity':str(cash),'fully_executable':True}
            break
        equity=cash+D(qty)*cl+receivable
        prior_close=D(rows[i-1]['close']) if i else cl
        pnl=D(previous_qty)*(cl-prior_close)+D(buy_qty)*(cl-op)+recognized-cost
        assert equity-previous_equity==pnl,'ETF_DAILY_RECONCILIATION'
        assert cash>=0 and receivable>=0
        daily.append({'day':day,'equity':str(equity),'cash':str(cash),'quantity':qty,
            'close':str(cl),'receivable':str(receivable),'exposure':float(D(qty)*cl/equity),'pnl_cny':str(pnl)})
        for e in events:
            if e['record_date']==day:entitled[e['ex_date']]=qty
    return {'daily':daily,'orders':orders,'actions':actions,'last_mark':daily[-1],
        'final_liquidation':liquidation,'slippage_bps':bps,'reinvest_after_pay':reinvest,'brokerage_account':False}


def register():
    """Bind primary event facts and exact raw sources before ETF outcomes."""
    events=[];sources=[]
    facts=[('20210115','20210118','20210121','.072',BASE/'etf-2021-dividend.response'),
        ('20220118','20220119','20220124','.075',BASE/'etf-2022-dividend.response'),
        ('20230113','20230116','20230119','.064',WORK/'issuer-evidence/510300-2023-dividend.pdf'),
        ('20240117','20240118','20240123','.069',WORK/'issuer-evidence/510300-2024-dividend.html'),
        ('20250617','20250618','20250627','.088',BASE/'etf-2025-dividend.response'),
        ('20260116','20260119','20260127','.123',BASE/'etf-2026-dividend.response')]
    for record,ex,pay,cash,p in facts:
        events.append({'record_date':record,'ex_date':ex,'pay_date':pay,'cash_per_unit':cash,
            'primary_document_path':str(p.relative_to(FORK)),'source_sha256':sha(p)})
    for p in [BASE/f'tencent-510300-{y}-raw.response' for y in range(2020,2027)]+[
        BASE/'csi-H00300-full.response',BASE/'csi-000300-full.response',BASE/'etf-distributions-history.response',
        BASE/'sse-etf-tax.response',BASE/'remaining-queries.json',WORK/'market-manifest.json.gz']:
        sources.append({'path':str(p.relative_to(FORK)),'sha256':sha(p)})
    p=BASE/'account-registration.json';assert not p.exists()
    atomic_write_json(p,{'schema':'BerkshirePublicBenchmarks.v1','registered_at':datetime.now(timezone.utc).isoformat(),
        'method':read_json(BASE/'remaining-queries.json')['ETF_method'],'sources':sources,'events':events,
        'dividend_coverage':'All six in-period issuer events match full public distribution history; no in-period split.',
        'signal_strategy_uses_benchmark_return_outcomes':False,'code_sha256':sha(__file__),
        'test_sha256':sha(FORK/'tests/test_a_share_fusion_benchmark.py'),'config_sha256':sha(CONFIG),
        'bar_fill_assumption':'100000 CNY account, traded daily open; quote-level capacity or queue priority not proved.'})


def calculate():
    reg=read_json(BASE/'account-registration.json');cfg=read_json(CONFIG)
    assert sha(__file__)==reg['code_sha256'] and sha(CONFIG)==reg['config_sha256']
    for b in reg['sources']:assert sha(FORK/b['path'])==b['sha256']
    for b in reg['events']:assert sha(FORK/b['primary_document_path'])==b['source_sha256']
    meta=read_gzip_json(WORK/'market-manifest.json.gz')
    days=[d for d in meta['calendar'] if cfg['start']<=d<=cfg['liquidation_day']]
    price={r['trade_date']:r['close'] for r in meta['benchmark']};daily_price=[price[d] for d in days[:-1]]
    index_rows={}
    for code in ('000300','H00300'):
        raw=read_json(BASE/f'csi-{code}-full.response');assert raw['code']=='200'
        selected=[r for r in raw['data'] if cfg['start']<=r['tradeDate']<=cfg['liquidation_day']]
        assert [r['tradeDate'] for r in selected]==days
        assert all(r['indexCode']==code and r['close']>0 for r in selected)
        index_rows[code]=selected
    discrepancies=[{'day':r['tradeDate'],'official':r['close'],'prior_benchmark':price[r['tradeDate']],
        'absolute_difference':abs(r['close']-price[r['tradeDate']])} for r in index_rows['000300']]
    maxdiff=max(r['absolute_difference'] for r in discrepancies)
    atomic_write_json(REPORT/'csi-price-source-parity.json',{'max_absolute_difference':maxdiff,
        'same_dates':True,'publication_rounding_tolerance':.01,'within_rounding_tolerance':maxdiff<=.01,
        'largest_differences':sorted(discrepancies,key=lambda r:-r['absolute_difference'])[:10]})
    assert maxdiff<=.01,'CSI_PRICE_SOURCE_MISMATCH'
    raw_etf={}
    for y in range(2020,2027):
        raw=read_json(BASE/f'tencent-510300-{y}-raw.response');assert raw['code']==0
        for r in raw['data']['sh510300']['day']:
            day=r[0].replace('-','')
            if not cfg['start']<=day<=cfg['liquidation_day']:continue
            row=dict(day=day,open=r[1],close=r[2],high=r[3],low=r[4])
            assert D(row['low'])<=min(D(row['open']),D(row['close']))<=max(D(row['open']),D(row['close']))<=D(row['high'])
            assert day not in raw_etf or raw_etf[day]==row
            raw_etf[day]=row
    assert sorted(raw_etf)==days,'ETF_CALENDAR_MISMATCH'
    normalized={'days':days,'indices':index_rows,'ETF':[raw_etf[d] for d in days],
        'events':reg['events'],'registration_sha256':digest(reg)}
    write_gzip_json(BASE/'normalized-inputs.json.gz',normalized)
    results=[]
    for code in ('000300','H00300'):
        series=[r['close'] for r in index_rows[code][:-1]]
        stats=metrics(days[:-1],series,daily_price)
        results.append({'id':code,'kind':'noninvestable_index','slippage_bps':0,**stats})
        write_csv(REPORT/'tables'/f'benchmark-{code}-daily.csv',[
            {'day':d,'index_close':v,'normalized_equity':v/series[0]*100000} for d,v in zip(days[:-1],series)])
    for reinvest in (False,True):
        for bps in (5,10):
            ident=f'510300-{"reinvest" if reinvest else "cash"}-{bps}bps'
            result=etf_account(normalized['ETF'],reg['events'],bps,reinvest)
            out=BASE/f'{ident}.json.gz';assert not out.exists();write_gzip_json(out,result)
            stats=metrics(days[:-1],[r['equity'] for r in result['daily']],daily_price)
            stats.update({'id':ident,'kind':'historical_ETF_account','slippage_bps':bps,
                'trading_costs_cny_before_liquidation':float(sum(D(o['fees']) for o in result['orders'] if o['side']=='BUY')),
                'liquidation_net_total_return':float(D(result['final_liquidation']['equity'])/D(100000)-1),
                'average_exposure':sum(r['exposure'] for r in result['daily'])/len(result['daily']),
                'result_path':str(out.relative_to(FORK)),'result_sha256':sha(out)})
            results.append(stats);write_csv(REPORT/'tables'/f'benchmark-{ident}-daily.csv',result['daily'])
    atomic_write_json(REPORT/'benchmark-results.json',{'status':'COMPLETE','registration_sha256':digest(reg),
        'results':results,'market_price_source':'Tencent unadjusted, volume unused; index source CSI official.',
        'formal_purchase_enabled':False})
    write_csv(REPORT/'tables/benchmark-comparison.csv',results)
    for r in results:print(r['id'],r['net_total_return'],r['annualized_return'],r['sharpe_rf0'],flush=True)


def collect():
    jobs=[{'id':f'tencent-510300-{year}-raw','url':'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get',
        'params':{'param':f'sh510300,day,{year}-01-01,{year}-12-31,640,'}} for year in range(2021,2027)]
    jobs.append({'id':'csi-000300-full','url':'https://www.csindex.com.cn/csindex-home/perf/index-perf',
        'params':{'indexCode':'000300','startDate':'20200817','endDate':'20260318'}})
    for name,url in [
        ('etf-2021-dividend','https://www.sse.com.cn/disclosure/fund/announcement/c/2021-01-11/510300_20210111_1.pdf'),
        ('etf-2022-dividend','https://static.cninfo.com.cn/finalpage/2022-01-12/1212149093.PDF'),
        ('etf-2023-annual','https://static.cninfo.com.cn/finalpage/2024-03-30/1219477019.PDF'),
        ('etf-2024-dividend','https://www.sse.com.cn/disclosure/fund/announcement/c/new/2024-01-11/510300_20240111_QQFV.pdf'),
        ('etf-2025-dividend','https://www.sse.com.cn/disclosure/fund/announcement/c/new/2025-06-11/510300_20250611_ZAU4.pdf'),
        ('etf-2026-dividend','https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-01-12/510300_20260112_VTCZ.pdf'),
        ('etf-distributions-history','https://fundf10.eastmoney.com/fhsp_510300.html'),
        ('sse-etf-tax','https://edu.sse.com.cn/best/article/mcontent/c/4731121.shtml')]:jobs.append({'id':name,'url':url,'params':{}})
    manifest=BASE/'remaining-queries.json'
    if not manifest.exists():atomic_write_json(manifest,{'queries':jobs,'created_at':datetime.now(timezone.utc).isoformat(),
        'ETF_method':'Preselected510300 only. Initial100000CNY, first possible entry20200818open, 100-unit lots; 2.5bps commission,min5,5/10bps slippage; no stock stamp/transfer/dividend tax. ETF internal expenses already embedded in raw market prices. Cash dividends credited as receivables on ex-date and cash on actual pay-date. Report both held-as-cash and next-session reinvestment after pay-date; never reinvest before receipt. Mark20260317, separate liquidation20260318. No benchmark selection based on outcomes.',
        'credentials_sent':False,'model_calls':0})
    assert read_json(manifest)['queries']==jobs
    def one(q):
        path=BASE/(q['id']+'.response')
        if path.exists():return {'id':q['id'],'status':'CACHED'}
        try:
            r=requests.get(q['url'],params=q['params'],timeout=30,headers={'User-Agent':'Mozilla/5.0'})
            path.write_bytes(r.content)
            atomic_write_json(path.with_suffix('.receipt.json'),{'query':q,'status':r.status_code,'url':r.url,
                'sha256':sha(path),'size':len(r.content),'fetched_at':datetime.now(timezone.utc).isoformat(),'credentials_sent':False})
            r.raise_for_status()
            if r.content.startswith(b'%PDF'):
                pages=[p.extract_text() for p in PdfReader(BytesIO(r.content)).pages]
                path.with_suffix('.txt').write_text('\n'.join(f'PAGE {i+1}\n{p}' for i,p in enumerate(pages)))
            return {'id':q['id'],'status':'FETCHED','bytes':len(r.content),'pdf':r.content.startswith(b'%PDF')}
        except Exception as exc:
            failure={'id':q['id'],'status':'FAILED','reason':str(exc)};atomic_write_json(BASE/(q['id']+'-failure.json'),failure);return failure
    with ThreadPoolExecutor(max_workers=3) as pool:
        for status in pool.map(one,jobs):print(status,flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('stage',choices=['collect','register','calculate']);a=p.parse_args()
    {'collect':collect,'register':register,'calculate':calculate}[a.stage]()
