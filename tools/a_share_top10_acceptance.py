#!/usr/bin/env python3
"""One native-fork, zero-model-cost acceptance run over real source records.

This is a data/engineering acceptance, not a fabricated Agent/return result.
Immutable source bundles feed the same real Flash-host contracts. Core gaps
remain visible and prevent model dispatch and publication.
"""
import argparse
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import io
import json
from pathlib import Path
import re

import a_share_top10_research as R
import a_share_research_data as D
import a_share_alpha as A
import financial_rigor as F
import report_audit as Audit
from a_share_public_filings import select_original_filing

SOURCE_URL = "https://tuaremax.top"
FIELD_API = {"revenue":"income", "n_income_attr_p":"income", "basic_eps":"income",
             "n_cashflow_act":"cashflow", "roe_waa":"fina_indicator"}
EARLY_DISCLOSURE_FIELDS = {
    "forecast": ("type", "p_change_min", "p_change_max", "net_profit_min", "net_profit_max", "summary", "change_reason"),
    "express": ("revenue", "n_income", "total_assets", "total_hldr_eqy_exc_min_int", "diluted_eps", "diluted_roe", "is_audit", "perf_summary"),
}


def relative_period(period, anchor_year):
    day=D.iso_date(period)
    return f"FY{day.year-anchor_year:+d}/Q{(day.month-1)//3+1}"


def early_disclosures(ledgers, symbol, cid, freeze_date, anchor_year, start):
    """Issuer estimates and preliminary reports, never substituted for actuals.

    Forecast period-end can be after T when the issuer published before T.
    Availability is determined by publication, not by the forecast's target.
    Empty query results are recorded, not interpreted as absence of risk.
    """
    facts, retained, excluded = [], [], {"future_publication":0,"missing_publication":0,"outside_lookback":0}
    for api, fields in EARLY_DISCLOSURE_FIELDS.items():
        grouped={}
        for row in D.read_rows(ledgers,api,symbol):
            p=row["payload"]
            pub=p.get("ann_date")
            if not pub:
                excluded["missing_publication"]+=1
                continue
            if D.iso_date(pub)>=D.iso_date(freeze_date):
                excluded["future_publication"]+=1
                continue
            if pub<start:
                excluded["outside_lookback"]+=1
                continue
            period=str(p.get("end_date",""))
            D.iso_date(period)
            R.require(api=="forecast" or period<=freeze_date,"FUTURE_PRELIMINARY_ACTUAL_PERIOD")
            grouped.setdefault(period,[]).append(row)
        for period, versions in sorted(grouped.items()):
            latest=max(r["payload"]["ann_date"] for r in versions)
            same=[r for r in versions if r["payload"]["ann_date"]==latest]
            payload={}
            used=[]
            for field in fields:
                candidates=[r for r in same if field in r["payload"]]
                if not candidates:
                    continue
                comparable=set()
                for row in candidates:
                    value=row["payload"][field]
                    try:
                        normalized=Decimal(str(value))
                        R.require(normalized.is_finite(),"NONFINITE_EARLY_DISCLOSURE")
                    except ArithmeticError:
                        normalized=str(value)
                    comparable.add(normalized)
                R.require(len(comparable)==1,"EARLY_DISCLOSURE_SAME_VINTAGE_CONFLICT")
                source=min(candidates,key=lambda r:(r["retrieved_at"],r["row_id"]))
                value=source["payload"][field]
                payload[field]=value  # Null remains null, not zero or an older value.
                used.append(source)
            refs=[{"published_date":latest,"observed_at":r["retrieved_at"],"source_hash":r["source_hash"],"row_id":r["row_id"]} for r in used]
            content={"report_period":relative_period(period,anchor_year),
                     "publication_calendar_days_before_T":(D.iso_date(freeze_date)-D.iso_date(latest)).days,
                     "basis":"issuer forecast, NOT realized financial results" if api=="forecast" else "preliminary issuer results; audit status is is_audit, not assumed audited",
                     "units":"net_profit_min/max: CNY 10000; p_change_min/max: percent" if api=="forecast" else "money: CNY; diluted_eps: CNY/share; diluted_roe: percent (NOT weighted ROE)",
                     "fields":payload}
            if refs:
                facts.append(fact(cid,api+"."+relative_period(period,anchor_year),json.dumps(content,ensure_ascii=False,separators=(",",":")),"issuer disclosure with explicit units",refs,kind="TEXT"))
                retained.append({"api":api,"report_period":period,"published_date":latest,"source_rows":sorted({r["row_id"] for r in used})})
    return {"facts":facts,"retained":retained,"excluded":excluded,
            "all_material_announcements_searched":False,"zero_records_means_no_risk":False}


def source_time(day, *, available=False):
    date=D.iso_date(day)
    if available:
        date+=timedelta(days=1)  # Date-only disclosures: no invented intraday time.
    return date.isoformat()+"T00:00:00+08:00"


def fact(cid, name, value, unit, sources, *, kind="NUMBER", url=SOURCE_URL, core=False):
    R.require(bool(sources),"FACT_PROVENANCE_REQUIRED")
    published=max(s["published_date"] for s in sources)
    observed=max(s["observed_at"] for s in sources)
    return {"id":cid+"."+name,"company_id":cid,"kind":kind,"value":str(value),
        "unit":unit,"status":"KNOWN_ZERO" if kind=="NUMBER" and Decimal(str(value))==0 else "KNOWN",
        "core":core,"reason":None,"source_url":url,
        "source_hash":R.digest([s["source_hash"] for s in sources]),
        "revision_id":R.digest([s["row_id"] for s in sources]),
        "availability_proof":"Published-date reconstruction; retrieval is genuinely later, not an archived PIT observation",
        "published_at":source_time(published),"available_at":source_time(published,available=True),
        "observed_at":observed,"fetched_at":observed}


def filing_catalog(directory):
    records=[]
    for path in sorted(Path(directory).glob("*/*.PDF.receipt.json")):
        record=R.parse_response(path.read_bytes())
        document=path.with_name(path.name.removesuffix(".receipt.json"))
        R.require(R.file_hash(document)==record["sha256"],"ORIGINAL_DOCUMENT_HASH_CHANGED")
        records.append({**record,"local_path":str(document.relative_to(R.ROOT))})
    return records


def issuer_business_excerpt(receipt):
    """A bounded original-issuer passage; not analyst-generated business facts."""
    from pypdf import PdfReader
    document=PdfReader(R.ROOT/receipt["local_path"])
    R.require(len(document.pages)<=80,"BOUNDED_ISSUER_SUMMARY_REQUIRED")
    alternatives=[]
    for page_number,page in enumerate(document.pages,start=1):
        text=page.extract_text() or ""
        match=re.search(r"(?:报告期主要业务或产品简介|报告期内公司从事的主要业务|报告期内公司所从事的主要业务)",text)
        if not match:
            discussion=re.search(r"经营情况讨论与分析",text)
            if discussion:
                alternatives.append((page_number,text[discussion.end():]))
        if match:
            excerpt=text[match.end():].strip()
            end=re.search(r"3[、．.]\s*主要会计数据",excerpt)
            if end:
                excerpt=excerpt[:end.start()]
            excerpt=re.sub(r"\s+"," ",excerpt).strip()[:700]
            if len(excerpt)>40:
                return {"value":excerpt,"page":page_number,
                        "truncated":True,"source_pdf_sha256":receipt["sha256"],"economic_claims_summarized":False}
    if alternatives:
        page_number,text=alternatives[0]
        return {"value":re.sub(r"\s+"," ",text).strip()[:700],
                "page":page_number,"section_kind":"issuer_management_discussion_not_full_business_profile",
                "truncated":True,"source_pdf_sha256":receipt["sha256"],"economic_claims_summarized":False}
    return None


def benchmark_context(ledgers, freeze_date, start, calendar):
    by_day={}
    for row in D.read_rows(ledgers,"index_daily","000300.SH",start=start,end=freeze_date):
        day=row["payload"]["trade_date"]
        if day in by_day:
            R.require(R.number(by_day[day]["payload"]["close"])==R.number(row["payload"]["close"]),"BENCHMARK_VINTAGE_CONFLICT")
        else:
            by_day[day]=row
    dates=sorted(by_day)
    R.require(bool(dates) and dates[-1]==freeze_date,"BENCHMARK_STALE")
    R.require(dates==[d for d in calendar if dates[0]<=d<=freeze_date],"BENCHMARK_SESSION_GAP")
    values=[{"session_offset":i-len(dates)+1,"close":str(by_day[d]["payload"]["close"])} for i,d in enumerate(dates[-61:],start=max(0,len(dates)-61))]
    source={"published_date":freeze_date,"observed_at":max(r["retrieved_at"] for r in by_day.values()),
            "source_hash":R.digest([r["source_hash"] for r in by_day.values()]),"row_id":R.digest([r["row_id"] for r in by_day.values()])}
    f=fact("COMMON","CSI300_price_index_context",json.dumps(values,separators=(",",":")),"index price points, NOT total-return",[source],kind="TEXT")
    freeze_at=D.iso_date(freeze_date).isoformat()+"T15:30:00+08:00"
    f.update(published_at=freeze_at,available_at=freeze_at)
    return f


def crosscheck_original(observation, receipt, coverage, fields):
    R.require(observation["symbol"]==receipt["symbol"] and Path(receipt["local_path"]).name==observation["file"],"ORIGINAL_TRANSCRIPT_MISMATCH")
    R.require(len(fields)==len(observation["printed"]),"ORIGINAL_TRANSCRIPT_SHAPE")
    results, checks, originals = [], {}, {}
    for field, printed in zip(fields,observation["printed"]):
        scale=Decimal(observation["money_multiplier"]) if field in ("revenue","n_income_attr_p","n_cashflow_act") else Decimal(1)
        original=Decimal(printed)*scale
        R.require(original.is_finite(),"ORIGINAL_NONFINITE_VALUE")
        originals[field]=str(original)
        api=FIELD_API[field]
        source=coverage["source_tables"][api]["periods"].get(observation["period"],{}).get(field)
        source_field=api+"."+field
        if field=="basic_eps":
            # Both fields are documented basic EPS, not diluted EPS or TTM.
            # This is a declared same-provider field cross-check, never a
            # hidden source/model fallback or a replacement of issuer inputs.
            indicator=coverage["source_tables"].get("fina_indicator",{}).get("periods",{}).get(observation["period"],{}).get("eps")
            if source and indicator:
                R.require(R.number(source["value"])==R.number(indicator["value"]),"BASIC_EPS_FIELD_DEFINITION_CONFLICT")
            if source is None and indicator:
                source=indicator
                source_field="fina_indicator.eps"
        record={"symbol":observation["symbol"],"period":observation["period"],"field":field,
            "original_printed":printed,"money_multiplier":str(scale),"original_value":str(original),
            "platform_value":source["value"] if source else None,"source_url":receipt["url"],
            "source_sha256":receipt["sha256"],"pages":observation["pages"],
            "source_row_id":source["row_id"] if source else None,"platform_field":source_field,"same_ultimate_issuer":True,
            "independent_extraction_verified":source is not None,"status":"PLATFORM_FIELD_MISSING"}
        if source:
            values={"issuer_original":str(original),"tushare_extraction":source["value"]}
            unit="percent" if field=="roe_waa" else "CNY/share" if field=="basic_eps" else "CNY"
            with redirect_stdout(io.StringIO()):
                check=F.cross_validate(field,values,unit)
            record.update(status=check["severity"],deviation_pct=check["deviations_pct"]["tushare_extraction"])
            checks[field]={"values":values,"unit":unit,"independent_extraction_verified":True,
                           "source_rows":[source["row_id"]],"issuer_pdf_sha256":receipt["sha256"]}
        results.append(record)
    return results,checks,originals


def sessions_at(ledgers, freeze_date):
    rows=D.read_rows(ledgers,"trade_cal","SSE")
    days={}
    for row in rows:
        p=row["payload"]
        if p["cal_date"]>freeze_date:
            continue
        day=p["cal_date"]
        R.require(day not in days or days[day]==int(p["is_open"]),"CALENDAR_VINTAGE_CONFLICT")
        days[day]=int(p["is_open"])
    R.require(days.get(freeze_date)==1,"FREEZE_NOT_CONFIRMED_EXCHANGE_SESSION")
    return sorted(d for d,is_open in days.items() if is_open)


def daily_snapshot(ledgers, symbol, date):
    rows=D.read_rows(ledgers,"daily_basic",symbol,start=date,end=date)
    fields=("close","total_share","total_mv")
    # Old narrow share-count queries did not request valuation columns. They
    # are not contradictory quotes; compare records that actually carry them.
    rows=[r for r in rows if all(f in r["payload"] for f in fields)]
    R.require(bool(rows),"DAILY_VALUATION_MISSING")
    for field in fields:
        R.require(all(r["payload"][field] is not None for r in rows),"DAILY_VALUATION_NULL")
        values={R.number(r["payload"][field]) for r in rows}
        R.require(len(values)==1 and all(v.is_finite() and v>0 for v in values),"DAILY_VALUATION_CONFLICT")
    return min(rows,key=lambda r:(r["retrieved_at"],r["row_id"]))


def build_date(plan, freeze_date, output, catalog, transcripts):
    ledgers=[R.ROOT/p for p in plan["ledgers"]]
    calendar=sessions_at(ledgers,freeze_date)
    freeze_at=D.iso_date(freeze_date).isoformat()+"T15:30:00+08:00"
    scopes=[f"C{i+1:03d}" for i in range(len(plan["companies"]))]
    public,alphas,inputs,rows,source_records,cross_rows=[],[],{},{},[],[]
    identities={}
    public.append(benchmark_context(ledgers,freeze_date,plan["market_start"],calendar))
    blockers=[b["id"] for b in plan["external_blockers"]]
    latest_observed=None
    catalog_supplement = R.parse_response((R.ROOT/plan["recent_catalog"]).read_bytes()) if plan.get("recent_catalog") else None
    for cid,symbol in zip(scopes,plan["companies"]):
        master=D.read_rows(ledgers,"stock_basic",symbol)
        identities[cid]={"symbol":symbol,"name":master[0]["payload"].get("name"),
            "fullname":master[0]["payload"].get("fullname"),
            "aliases":plan.get("issuer_identity_aliases",{}).get(symbol,[])}
        listing={r["payload"].get("list_date") for r in master}
        R.require(len(listing)==1 and None not in listing,"LISTING_IDENTITY_UNVERIFIED")
        coverage=D.financial_coverage(ledgers,symbol,freeze_date,next(iter(listing)))
        native=D.native_quality(coverage,ledgers)
        if native["status"] in ("REJECT","UNKNOWN"):
            blockers.append(cid+".NATIVE_QUALITY_NOT_ELIGIBLE")
        # REVIEW_EXEMPT is exactly what research is for. It does not block
        # researchers; a reasoned, cited lead resolution is required to rank it.
        original=select_original_filing(catalog,symbol,coverage["annual_anchor"],freeze_date)
        observation=next((o for o in transcripts["observations"] if o["symbol"]==symbol and o["period"]==coverage["annual_anchor"] and o["file"]==Path(original["local_path"]).name),None)
        R.require(observation is not None,"ORIGINAL_TRANSCRIPT_MISSING")
        cross,checks,originals=crosscheck_original(observation,original,coverage,transcripts["fields"])
        cross_rows.extend({**c,"freeze_date":freeze_date} for c in cross)
        if any(c["status"]=="CONFLICT" for c in cross):
            blockers.append(cid+".FINANCIAL_SOURCE_CONFLICT")
        if any(c["status"]=="WARNING" for c in cross):
            blockers.append(cid+".FINANCIAL_SOURCE_WARNING_REVIEW")
        anchor_year=int(coverage["annual_anchor"][:4])
        for metric,annual in coverage["observations"].items():
            if not annual:
                continue
            series={"FY"+str(int(y)-anchor_year):v["value"] for y,v in sorted(annual.items())}
            public.append(fact(cid,metric+".annual_series",json.dumps(series,separators=(",",":")),next(iter(annual.values()))["unit"],list(annual.values()),kind="TEXT"))
            latest=annual.get(str(anchor_year))
            if latest:
                public.append(fact(cid,metric+".FY0",latest["value"],latest["unit"],[latest]))
        for api,fields in {"income":("revenue","n_income_attr_p"),"balancesheet":("total_assets","total_liab","total_hldr_eqy_exc_min_int","total_share")}.items():
            periods=coverage["source_tables"][api]["periods"]
            last=max(periods) if periods else None
            if not last:
                blockers.append(cid+".LATEST_FINANCIAL_PERIOD_MISSING")
                continue
            period_items=[periods[last][field] for field in fields if field in periods[last]]
            if period_items:
                period_basis="year-to-date flow" if api=="income" else "period-end balance, not a year-to-date flow"
                public.append(fact(cid,api+".LATEST_PERIOD",relative_period(last,anchor_year)+"; "+period_basis,"reporting basis",period_items,kind="TEXT"))
            for field in fields:
                item=periods[last].get(field)
                if item:
                    unit="shares" if field=="total_share" else "CNY"
                    suffix="LATEST_DISCLOSED_YTD" if api=="income" else "LATEST_DISCLOSED_PERIOD_END"
                    public.append(fact(cid,api+"."+field+"."+suffix,item["value"],unit,[item]))
        early=early_disclosures(ledgers,symbol,cid,freeze_date,anchor_year,plan["disclosure_start"])
        public.extend(early["facts"])
        if catalog_supplement:
            hits=[item for item in catalog_supplement["results"] if item["freeze_date"]==freeze_date and item["symbol"]==symbol]
            R.require(len(hits)==1,"PUBLIC_CATALOG_SCOPE_MISMATCH")
            item=hits[0]
            if item["status"]=="COLLECTED_TITLE_INDEX_ONLY" and item["records"]:
                titles=[]
                for record in item["records"]:
                    pub=record["published_date"].replace("-","")
                    R.require(pub<freeze_date,"FUTURE_PUBLIC_CATALOG_EVIDENCE")
                    titles.append({"days_before_T":(D.iso_date(freeze_date)-D.iso_date(pub)).days,
                        "title":record["title"],"body_reviewed":False})
                latest=max(r["published_date"].replace("-","") for r in item["records"])
                content={"titles":titles,"has_more":item["has_more"],"complete_material_evidence":False,"not_news":True}
                public.append(fact(cid,"recent_announcement_titles",json.dumps(content,ensure_ascii=False,separators=(",",":")),
                    "issuer title index; body not reviewed",[{"published_date":latest,"observed_at":item["observed_at"],
                    "source_hash":item["source_sha256"],"row_id":item["source_sha256"]}],kind="TEXT",url="https://www.cninfo.com.cn/"))
        snapshot=daily_snapshot(ledgers,symbol,freeze_date)
        p=snapshot["payload"]
        shares=Decimal(str(p["total_share"]))*10000
        cap=Decimal(str(p["total_mv"]))*10000
        snapshot_ref={"published_date":freeze_date,"observed_at":snapshot["retrieved_at"],"source_hash":snapshot["source_hash"],"row_id":snapshot["row_id"]}
        # A completed exchange price is available at T close, unlike date-only
        # issuer disclosures. Its collection time remains genuinely later.
        pricefact=fact(cid,"close_at_T",p["close"],"CNY/share",[snapshot_ref])
        pricefact.update(published_at=freeze_at,available_at=freeze_at)
        public.append(pricefact)
        original_ref={"published_date":original["published_date"].replace("-",""),"observed_at":original["fetched_at"],"source_hash":original["sha256"],"row_id":original["sha256"]}
        business=issuer_business_excerpt(original)
        if business:
            public.append(fact(cid,"business_excerpt",business["value"],"issuer passage (bounded excerpt)",[original_ref],kind="TEXT",url=original["url"]))
        else:
            blockers.append(cid+".BUSINESS_EVIDENCE_MISSING")
        public.append(fact(cid,"basic_eps.FY0",originals["basic_eps"],"CNY/share",[original_ref],url=original["url"]))
        # Annual basic EPS is taken explicitly from the original issuer PDF;
        # never label it TTM or silently replace the source when an API fails.
        inputs[cid]={"price":str(p["close"]),"shares":str(shares),"reported_market_cap":str(cap),
            "market_cap_basis":"vendor A-price-equivalent total cap; arithmetic check, not independent cross-listed valuation",
            "eps":originals["basic_eps"],"eps_period":"FY0","eps_basis":"annual basic EPS, NOT TTM; issuer original",
            "bvps":None,"cross_checks":checks}
        balances=coverage["source_tables"]["balancesheet"]["periods"]
        if balances:
            b=balances[max(balances)]
            equity,total_shares=b.get("total_hldr_eqy_exc_min_int"),b.get("total_share")
            if equity and total_shares and Decimal(total_shares["value"])>0:
                inputs[cid]["bvps"]=str(Decimal(equity["value"])/Decimal(total_shares["value"]))
                inputs[cid]["bvps_basis"]="latest disclosed consolidated equity excluding minority / same-period shares"
        with redirect_stdout(io.StringIO()) as calculation_log:
            cap_ok=F.verify_market_cap(inputs[cid]["price"],inputs[cid]["shares"],inputs[cid]["reported_market_cap"],"CNY")
            valuations=F.verify_valuation(inputs[cid]["price"],eps=inputs[cid]["eps"],bvps=inputs[cid]["bvps"])
        R.require(cap_ok,"REAL_MARKET_CAP_ARITHMETIC_FAILED")
        inputs[cid]["local_math_check"]={"market_cap_passed":cap_ok,"valuation":valuations,
            "record":calculation_log.getvalue(),"not_independent_economic_confirmation":True}
        bars=D.market_slice(ledgers,symbol,freeze_date,start=plan["market_start"])
        alpha=A.compute_alpha(bars,freeze_date=freeze_date,windows=plan["alpha_windows"],sessions=calendar)
        latest_observed=max(filter(None,(latest_observed,snapshot["retrieved_at"],original["fetched_at"])))
        rows[cid]={"symbol":symbol,"name":master[0]["payload"].get("name"),"freeze_date":freeze_date,
            "native_status":native["status"],"window_limited_checks":sum(bool(c.get("window_limited")) for c in native["checks"]),
            "annual_anchor":coverage["annual_anchor"],"financial_missing":len(coverage["missing"]),
            "crosscheck_consistent":sum(c["status"]=="CONSISTENT" for c in cross),
            "crosscheck_expected":len(cross),"alpha_known":sum(f["status"]=="KNOWN" for f in alpha["features"].values()),
            "alpha_expected":len(alpha["features"]),"eligible_early_disclosures":len(early["retained"]),
            "excluded_future_disclosures":early["excluded"]["future_publication"],"original_filing":original["url"],"bars":len(bars)}
        source_records.append({"company_id":cid,"symbol":symbol,"financial_coverage":coverage,
                               "native_screen":native,"filing":original,"business_excerpt":business,"early_disclosures":early,
                               "market_bars":bars,"alpha":alpha})
    # One masking pass for every prose source, including early disclosures.
    # Originals remain in the immutable ledgers/PDFs/catalog and source_records.
    rules=R.issuer_mask_rules(identities)
    masking_changes=[]
    for f in public:
        if f["kind"]!="TEXT":
            continue
        masked=R.mask_issuer_text(f["value"],rules)
        if masked!=f["value"]:
            masking_changes.append({"fact_id":f["id"],"original_value_sha256":R.digest(f["value"]),
                "masked_value_sha256":R.digest(masked),"transformation":"issuer identifiers only"})
            f["value"]=masked
    # Public fact collection is finished before Alpha is exposed to roles.
    public_hash=R.digest(public)
    for record in source_records:
        cid=record["company_id"]
        for name, feature in record["alpha"]["features"].items():
            if feature["status"]!="KNOWN":
                blockers.append(cid+".ALPHA_UNDEFINED."+name)
                continue
            ref={"published_date":freeze_date,"observed_at":latest_observed,
                 "source_hash":R.digest(record["market_bars"]),"row_id":R.digest(record["alpha"])}
            f=fact(cid,name,feature["value"],"dimensionless",[ref],url=A.QLIB_SOURCE)
            f.update(published_at=freeze_at,available_at=freeze_at)
            alphas.append(f)
    with redirect_stdout(io.StringIO()):
        numeric_audit=Audit.render_verdict([{"id":i+1,"label":c["symbol"]+" "+c["field"],
            "reported_value":c["original_value"],"fetched_value":c["platform_value"],
            "fetched_source":"Tushare structured extraction","unit":"percent" if c["field"]=="roe_waa" else "CNY/share" if c["field"]=="basic_eps" else "CNY"}
            for i,c in enumerate(cross_rows)],"Original headline-field cross-check, not a model report")
    bundle={"schema":"BerkshireNativeDataBundle.v1","freeze_at":freeze_at,"mode":plan["mode"],
        "comparison_scope":scopes,"public_facts":public,"alpha":{"public_facts_hash":public_hash,"facts":alphas},
        "financial_inputs":inputs,"core_blockers":sorted(set(blockers)),"coverage_rows":rows,
        "native_eligibility":{r["company_id"]:{"status":r["native_screen"]["status"],"exemptions":r["native_screen"]["exemptions"]} for r in source_records},
        "source_records":source_records,"cross_checks":cross_rows,"numeric_audit":numeric_audit,"scope_selection":plan["scope_selection"],
        "masking":"Known issuer names, aliases, whitespace variants and A/B ticker pairs masked in the provider view; original sources and financial numbers retained. Business clues may still identify issuers; no claim of perfect blinding or frozen model knowledge.",
        "issuer_identities_local_only":identities,"masking_changes":masking_changes,
        "source_files":{p:R.file_hash(R.ROOT/p) for p in ["tools/a_share_research_data.py","tools/a_share_pit_quality_screen.py","tools/a_share_alpha.py","tools/financial_rigor.py","tools/report_audit.py",plan["filing_observations"],plan["alpha_source_lock"]]},
        "public_facts_frozen_before_alpha_view":True,"publishable":False}
    if plan.get("evidence_policy"):
        bundle["evidence_policy"]=plan["evidence_policy"]
        R.evidence_policy(bundle)
    if catalog_supplement:
        bundle["recent_catalog_source"]={"path":plan["recent_catalog"],"sha256":R.file_hash(R.ROOT/plan["recent_catalog"])}
    output.mkdir(parents=True,mode=0o700)
    bundle_path=output/"source-bundle.json"
    R._write_new(bundle_path,bundle)
    states={}
    for arm in plan["arms"]:
        spec={"schema":R.REAL_INPUT_SCHEMA,"data_kind":"REAL_SOURCE","mode":plan["mode"],"freeze_at":freeze_at,
            "comparison_scope":scopes,"top_n":plan["top_n"],"research_horizon_trading_days":plan["research_horizon_trading_days"],
            "background_horizon_years":plan["background_horizon_years"],"model_id":plan["model_id"],"workers":1,"retries":0,"fallback":False,
            "public_facts":public,"alpha":bundle["alpha"],"arm":arm,
            "data_manifest":{"path":str(bundle_path.relative_to(R.ROOT)),"sha256":R.file_hash(bundle_path)}}
        states[arm]=R.prepare(spec,output/arm.lower())
    return {"freeze_date":freeze_date,"states":states,"rows":list(rows.values()),"cross_checks":cross_rows,
            "source_bundle_sha256":R.file_hash(bundle_path)}


def run(plan_path, output):
    plan=R.parse_response(Path(plan_path).read_bytes())
    R.require(plan["schema"]=="BerkshireNativeAcceptance.v1" and plan["provider_dispatch_authorized"] is False,"ZERO_COST_ACCEPTANCE_ONLY")
    R.require(0<len(plan["companies"])<=30 and len(set(plan["companies"]))==len(plan["companies"]),"BOUNDED_COMPANY_SCOPE")
    R.require(0<len(plan["freeze_dates"])<=5 and len(set(plan["freeze_dates"]))==len(plan["freeze_dates"]),"BOUNDED_DATE_SCOPE")
    output=Path(output).resolve()
    R.require(output.is_relative_to(R.ROOT/"local"),"ACCEPTANCE_OUTPUT_OUTSIDE_FORK_LOCAL")
    R.require(not output.exists(),"ACCEPTANCE_RUN_ALREADY_EXISTS_NO_OVERWRITE")
    identity=R.identity()
    catalog=filing_catalog(R.ROOT/plan["filing_directory"])
    transcripts=R.parse_response((R.ROOT/plan["filing_observations"]).read_bytes())
    dates=[]
    for date in plan["freeze_dates"]:
        result=build_date(plan,date,output/date,catalog,transcripts)
        dates.append(result)
        print(json.dumps({"freeze_date":date,"companies":len(result["rows"]),"states":{a:s["state"] for a,s in result["states"].items()},"provider_calls":0}),flush=True)
    summary={"schema":"BerkshireNativeAcceptanceResult.v1","identity":identity,"plan_sha256":R.file_hash(plan_path),
             "entry_sha256":R.file_hash(__file__),"created_at":datetime.now(timezone.utc).isoformat(),
             "dates":dates,"provider_calls":0,"model_cost_usd":"0","new_return_results":None,
             "scope":"real-source data and native calculation acceptance; not complete research or Alpha proof"}
    R._write_new(output/"acceptance.json",summary)
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    try:
        result=run(args.plan,args.output)
        print(json.dumps({"status":"REAL_DATA_ACCEPTANCE_SAVED","companies_dates":sum(len(d["rows"]) for d in result["dates"]),"provider_calls":0,"returns_computed":False}))
        return 0
    except (R.ContractError,OSError) as exc:
        print(json.dumps({"status":"PAUSED","error":str(exc) if isinstance(exc,R.ContractError) else type(exc).__name__,"provider_calls":0}))
        return 1


if __name__=="__main__":
    raise SystemExit(main())
