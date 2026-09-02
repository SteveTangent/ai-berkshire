#!/usr/bin/env python3
"""Public issuer filings for independent extraction, not a news substitute.

Only explicit company/org pairs and date range; no token, no retry, no bypass of
authentication/challenges. Original bytes and true retrieval times are retained.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import hashlib
from pathlib import Path
import re
import urllib.parse
import urllib.request

from a_share_top10_research import require, encoded, digest, _write_new, ContractError
from a_share_research_data import NoRedirect

QUERY_URL = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
PDF_ORIGIN = "https://static.cninfo.com.cn/"


def select_original_filing(receipts, symbol, period, freeze_date):
    """Only a dated, hash-bound original published before the freeze day.

    Keep cancelled bytes for audit. A current cancellation label without a
    replacement already published by T is ambiguous, not permission to infer
    the cancellation was known historically.
    """
    year = str(period)[:4]
    eligible = [r for r in receipts if r["symbol"] == symbol
                and re.search(year + r"\s*年?(?:年度|度)报告", r["title"])
                and r["published_date"].replace("-", "") < freeze_date]
    require(bool(eligible), "ORIGINAL_FILING_MISSING_AT_FREEZE")
    latest = max(r["published_date"] for r in eligible)
    newest = [r for r in eligible if r["published_date"] == latest]
    require(all("已取消" not in r["title"] for r in newest), "ORIGINAL_FILING_CANCELLATION_TIME_UNKNOWN")
    require(len({r["sha256"] for r in newest}) == 1, "ORIGINAL_FILING_SAME_DATE_CONFLICT")
    return newest[0]


def collect(symbol, org_id, directory, *, start_date, end_date):
    require(bool(re.fullmatch(r"\d{6}\.SZ", symbol)), "PUBLIC_COMPANY_SCOPE")
    code=symbol[:6]
    params={"pageNum":"1","pageSize":"30","column":"szse","tabName":"fulltext",
            "stock":code+","+org_id,"searchkey":"年度报告","secid":"",
            "category":"category_ndbg_szsh","trade":"","seDate":start_date+"~"+end_date,
            "sortName":"time","sortType":"asc","isHLtitle":"true"}
    root=Path(directory)/digest(params)
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    client=urllib.request.build_opener(NoRedirect())
    headers={"User-Agent":"Mozilla/5.0", "Referer":"https://www.cninfo.com.cn/", "Content-Type":"application/x-www-form-urlencoded"}
    if not (root/"query.raw").exists():
        require(not (root/"query-attempt.json").exists(),"AMBIGUOUS_PUBLIC_QUERY_NO_RETRY")
        _write_new(root/"query-attempt.json",{"params":params,"url":QUERY_URL,"started_at":datetime.now(timezone.utc).isoformat()})
        request=urllib.request.Request(QUERY_URL,data=urllib.parse.urlencode(params).encode(),headers=headers,method="POST")
        with client.open(request,timeout=30) as response: raw=response.read(2*1024*1024+1)
        _write_new(root/"query.raw",raw)
        _write_new(root/"query-receipt.json",{"observed_at":datetime.now(timezone.utc).isoformat(),"source":"cninfo_public_issuer_filings","not_news":True})
    result=json.loads((root/"query.raw").read_bytes())
    require((root/"query.raw").stat().st_size <= 2*1024*1024,"PUBLIC_QUERY_TOO_LARGE")
    require(result.get("hasMore") is False,"PUBLIC_FILINGS_QUERY_NOT_COMPLETE")
    announcements=result.get("announcements")
    if not isinstance(announcements,list) or not 0<len(announcements)<=30:
        raise ContractError("PUBLIC_FILINGS_EMPTY_OR_INVALID")
    outputs=[]
    for a in announcements:
        if not isinstance(a,dict):
            raise ContractError("PUBLIC_FILING_ROW_INVALID")
        require(a.get("secCode")==code,"PUBLIC_FILINGS_WRONG_COMPANY")
        title=re.sub(r"<[^>]+>","",str(a["announcementTitle"]))
        path=a.get("adjunctUrl","")
        if not re.search(r"20(?:20|21)\s*年?(?:年度|度)报告",title):
            continue
        if "英文" in title or "摘要" not in title:
            continue  # Small original-issuer summaries first; not full-team completeness.
        require(len(outputs) < 4,"PUBLIC_DOCUMENT_COUNT_LIMIT")
        require(bool(re.fullmatch(r"finalpage/\d{4}-\d{2}-\d{2}/\d+\.[Pp][Dd][Ff]",path)),"PUBLIC_PDF_PATH_UNEXPECTED")
        published=path.split("/")[1]
        require(start_date<=published<=end_date,"PUBLIC_FILING_OUTSIDE_DATES")
        name=path.rsplit("/",1)[-1]
        target=root/name
        if not target.exists():
            require(not (root/(name+".attempt.json")).exists(),"AMBIGUOUS_PDF_NO_RETRY")
            _write_new(root/(name+".attempt.json"),{"url":PDF_ORIGIN+path,"started_at":datetime.now(timezone.utc).isoformat()})
            with client.open(urllib.request.Request(PDF_ORIGIN+path,headers={"User-Agent":"Mozilla/5.0"}),timeout=30) as response:
                raw=response.read(10*1024*1024+1)
            _write_new(target,raw)
            require(raw.startswith(b"%PDF-") and len(raw)<=10*1024*1024,"PUBLIC_DOCUMENT_NOT_BOUNDED_PDF")
            _write_new(root/(name+".receipt.json"),{"url":PDF_ORIGIN+path,"published_date":published,
                "symbol":symbol,"title":title,"fetched_at":datetime.now(timezone.utc).isoformat(),
                "bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest(),
                "source_kind":"issuer_filing_original","crosscheck_completed":False,"not_news":True})
        outputs.append(json.loads((root/(name+".receipt.json")).read_text()))
    require(bool(outputs),"NO_MATCHING_ISSUER_SUMMARY")
    return {"symbol":symbol,"original_filings":outputs,"provider":"cninfo_public","news_replaced":False}


def collect_recent_catalog(symbol, org_id, directory, *, start_date, end_date, opener=None):
    """One bounded public page per company/date, explicitly NOT full coverage.

    Preserve title and original link without inventing a reading of the body.
    This supplement does not resolve the complete-news/announcement blocker.
    """
    require(bool(re.fullmatch(r"\d{6}\.SZ", symbol)), "PUBLIC_COMPANY_SCOPE")
    params={"pageNum":"1","pageSize":"30","column":"szse","tabName":"fulltext",
            "stock":symbol[:6]+","+org_id,"searchkey":"","secid":"","category":"",
            "trade":"","seDate":start_date+"~"+end_date,"sortName":"time","sortType":"desc","isHLtitle":"false"}
    root=Path(directory)/digest(params)
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    if not (root/"query.raw").exists():
        require(not (root/"query-attempt.json").exists(), "AMBIGUOUS_PUBLIC_QUERY_NO_RETRY")
        _write_new(root/"query-attempt.json", {"params":params,"url":QUERY_URL,"started_at":datetime.now(timezone.utc).isoformat()})
        req=urllib.request.Request(QUERY_URL,data=urllib.parse.urlencode(params).encode(),method="POST",
            headers={"User-Agent":"Mozilla/5.0","Referer":"https://www.cninfo.com.cn/","Content-Type":"application/x-www-form-urlencoded"})
        client=opener or urllib.request.build_opener(NoRedirect())
        with client.open(req,timeout=30) as response:
            raw=response.read(2*1024*1024+1)
        _write_new(root/"query.raw",raw)
        _write_new(root/"query-receipt.json", {"observed_at":datetime.now(timezone.utc).isoformat()})
    raw=(root/"query.raw").read_bytes()
    require(len(raw)<=2*1024*1024,"PUBLIC_QUERY_TOO_LARGE")
    data=json.loads(raw)
    announcements=data.get("announcements")
    require(isinstance(announcements,list) and len(announcements)<=30,"PUBLIC_CATALOG_INVALID")
    records=[]
    excluded=0
    for row in announcements:
        require(row.get("secCode")==symbol[:6],"PUBLIC_FILINGS_WRONG_COMPANY")
        path=row.get("adjunctUrl","")
        require(bool(re.fullmatch(r"finalpage/\d{4}-\d{2}-\d{2}/\d+\.[Pp][Dd][Ff]",path)),"PUBLIC_PDF_PATH_UNEXPECTED")
        published=path.split("/")[1]
        if not start_date<=published<=end_date:
            excluded+=1
            continue
        title=re.sub(r"<[^>]+>","",str(row.get("announcementTitle","")))
        require(bool(title.strip()),"PUBLIC_TITLE_MISSING")
        records.append({"title":title,"published_date":published,"url":PDF_ORIGIN+path,"body_reviewed":False})
    return {"symbol":symbol,"start_date":start_date,"end_date":end_date,"records":records,
            "has_more":data.get("hasMore"),"total_announcements":data.get("totalAnnouncement"),
            "excluded_outside_dates":excluded,"source_sha256":hashlib.sha256(raw).hexdigest(),
            "observed_at":json.loads((root/"query-receipt.json").read_bytes())["observed_at"],
            "source_directory":str(root.resolve()),"complete_material_evidence":False,"news_replaced":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--mode",choices=("annual-summaries","recent-catalog"),default="annual-summaries")
    parser.add_argument("--freeze-dates",nargs="+",default=[])
    parser.add_argument("--lookback-days",type=int,default=90)
    args=parser.parse_args()
    plan=json.loads(args.scope.read_text())
    require(len(plan["companies"])<=12,"BOUNDED_PUBLIC_SCOPE")
    if args.mode=="recent-catalog":
        require(0<len(args.freeze_dates)<=2 and 0<args.lookback_days<=90,"BOUNDED_CATALOG_DATES")
        results=[]
        for date in args.freeze_dates:
            freeze=datetime.strptime(date,"%Y%m%d")
            for company in plan["companies"]:
                try:
                    result=collect_recent_catalog(company["symbol"],company["org_id"],args.output,
                        start_date=(freeze-timedelta(days=args.lookback_days)).strftime("%Y-%m-%d"),
                        end_date=(freeze-timedelta(days=1)).strftime("%Y-%m-%d"))
                    result.update(freeze_date=date,status="COLLECTED_TITLE_INDEX_ONLY")
                except Exception as exc:
                    # User explicitly allows supplement failure -> existing evidence.
                    # No retry, no conversion to zero risk, no model involved here.
                    result={"freeze_date":date,"symbol":company["symbol"],"status":"UNAVAILABLE",
                            "error":str(exc) if isinstance(exc,ContractError) else type(exc).__name__,"retry":False}
                results.append(result)
                print(json.dumps({k:result[k] for k in ("freeze_date","symbol","status")},ensure_ascii=False),flush=True)
        target=args.output/"catalog-summary.json"
        require(not target.exists(),"PUBLIC_SUMMARY_ALREADY_EXISTS")
        _write_new(target,{"schema":"BerkshirePublicCatalogSupplement.v1","results":results,
                           "full_news_or_material_coverage":False})
        return 0
    for company in plan["companies"]:
        try:
            result=collect(company["symbol"],company["org_id"],args.output,
                           start_date=plan["start_date"],end_date=plan["end_date"])
            print(json.dumps(result,ensure_ascii=False),flush=True)
        except Exception as exc:
            print(json.dumps({"status":"PAUSED","symbol":company["symbol"],"error":str(exc) if isinstance(exc,ContractError) else type(exc).__name__,"retry":False}),flush=True)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
