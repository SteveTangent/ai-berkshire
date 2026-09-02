"""Pure/local fixtures only; the real-source acceptance is a separate command."""
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import a_share_top10_acceptance as C
import a_share_top10_research as R


def test_narrow_share_only_queries_are_not_contradictory_quotes():
    rows=[{"payload":{"total_share":100},"row_id":"old","retrieved_at":"2020"},
          {"payload":{"total_share":100,"close":2,"total_mv":200},"row_id":"complete","retrieved_at":"2021"}]
    with patch.object(C.D,"read_rows",return_value=rows):
        assert C.daily_snapshot([],"000002.SZ","20220110")["row_id"]=="complete"
    rows[1]["payload"]["close"]=None
    with patch.object(C.D,"read_rows",return_value=rows),pytest.raises(R.ContractError,match="VALUATION_NULL"):
        C.daily_snapshot([],"000002.SZ","20220110")


def test_crosscheck_scales_money_not_eps_or_weighted_roe():
    original={"symbol":"000333.SZ","period":"20201231","file":"sample.PDF",
              "pages":[3],"money_multiplier":"1000","printed":["284221249","3.93","24.95"]}
    receipt={"symbol":"000333.SZ","local_path":"sample.PDF","url":"https://example.invalid/original","sha256":"a"*64}
    sources={a:{"periods":{"20201231":{}}} for a in ("income","fina_indicator")}
    for api,field,value in (("income","revenue","284221249000"),("income","basic_eps","3.93"),("fina_indicator","roe_waa","24.95")):
        sources[api]["periods"]["20201231"][field]={"value":value,"row_id":"source-"+field}
    result,checks,values=C.crosscheck_original(original,receipt,{"source_tables":sources},["revenue","basic_eps","roe_waa"])
    assert all(r["status"]=="CONSISTENT" for r in result)
    assert values["basic_eps"]=="3.93" and values["revenue"]=="284221249000"
    assert checks["roe_waa"]["unit"]=="percent"


def test_missing_platform_value_remains_missing_not_zero_or_another_period():
    o={"symbol":"000006.SZ","period":"20201231","file":"s.PDF","pages":[2],"money_multiplier":"1","printed":["0.6405"]}
    r={"symbol":"000006.SZ","local_path":"s.PDF","url":"https://example.invalid/original","sha256":"a"*64}
    coverage={"source_tables":{"income":{"periods":{"20191231":{"basic_eps":{"value":"9","row_id":"other"}}}}}}
    rows,checks,values=C.crosscheck_original(o,r,coverage,["basic_eps"])
    assert rows[0]["status"]=="PLATFORM_FIELD_MISSING" and rows[0]["platform_value"] is None
    assert checks=={} and values["basic_eps"]=="0.6405"


def test_declared_same_provider_basic_eps_crosscheck_is_not_diluted_eps():
    o={"symbol":"000006.SZ","period":"20201231","file":"s.PDF","pages":[2],"money_multiplier":"1","printed":["0.6405"]}
    r={"symbol":"000006.SZ","local_path":"s.PDF","url":"https://example.invalid/original","sha256":"a"*64}
    tables={"income":{"periods":{"20201231":{}}},"fina_indicator":{"periods":{"20201231":{"eps":{"value":"0.6405","row_id":"basic"},"dt_eps":{"value":"0.5","row_id":"diluted"}}}}}
    rows,_,_=C.crosscheck_original(o,r,{"source_tables":tables},["basic_eps"])
    assert rows[0]["status"]=="CONSISTENT" and rows[0]["platform_field"]=="fina_indicator.eps"
    tables["income"]["periods"]["20201231"]["basic_eps"]={"value":"0.7","row_id":"conflict"}
    with pytest.raises(R.ContractError,match="BASIC_EPS_FIELD_DEFINITION_CONFLICT"):
        C.crosscheck_original(o,r,{"source_tables":tables},["basic_eps"])


def test_forecast_target_can_be_future_but_publication_cannot():
    def row(pub,period):
        return {"payload":{"ann_date":pub,"end_date":period,"net_profit_min":100,"net_profit_max":120},
                "retrieved_at":"2026-08-31T06:00:00+00:00","row_id":pub,"source_hash":"a"*64}
    data=[row("20220325","20220331"),row("20220328","20220630"),row("20220329","20220630")]
    with patch.object(C.D,"read_rows",side_effect=lambda _,api,symbol:data if api=="forecast" else []):
        result=C.early_disclosures([],"000002.SZ","C001","20220328",2021,"20210901")
    assert len(result["facts"])==1 and result["excluded"]["future_publication"]==2
    assert "FY+1/Q1" in result["facts"][0]["value"]
    assert "NOT realized financial results" in result["facts"][0]["value"]
    assert "CNY 10000" in result["facts"][0]["value"]
    assert result["facts"][0]["observed_at"].startswith("2026")


def test_empty_early_disclosure_query_is_not_a_no_risk_assertion():
    with patch.object(C.D,"read_rows",return_value=[]):
        result=C.early_disclosures([],"000002.SZ","C001","20220328",2021,"20210901")
    assert result["facts"]==[] and result["zero_records_means_no_risk"] is False
    assert result["all_material_announcements_searched"] is False


def test_disclosure_availability_is_not_backdated_to_retrieval():
    source={"published_date":"20220326","observed_at":"2026-08-31T06:00:00+00:00","source_hash":"a"*64,"row_id":"row"}
    f=C.fact("C001","annual","100","CNY",[source])
    assert f["available_at"].startswith("2022-03-27")
    assert f["observed_at"].startswith("2026-08-31")


def test_fixed_comparison_scope_never_loads_future_benchmark_row():
    rows=[{"payload":{"trade_date":d,"close":v},"retrieved_at":"2026-08-31T06:00:00+00:00","row_id":d,"source_hash":"a"*64}
          for d,v in (("20220107",10),("20220110",11))]
    with patch.object(C.D,"read_rows",return_value=rows):
        result=C.benchmark_context([],"20220110","20220101",["20220107","20220110"])
        assert '"session_offset":0' in result["value"]


def test_real_alias_leak_shapes_and_pdf_whitespace_are_masked_not_financial_values():
    identities={"C001":{"symbol":"000002.SZ","name":"万科A"},
        "C004":{"symbol":"000011.SZ","name":"深物业A","aliases":["深圳市物业发展（集团）股份有限公司"]},
        "C007":{"symbol":"000333.SZ","name":"美的集团"},
        "C010":{"symbol":"000423.SZ","name":"东阿阿胶"}}
    rules=R.issuer_mask_rules(identities)
    raw="万科企业股份有限公司关于19万科01公告；美的是一家集团；东阿 阿胶；深物业集团股票000011/200011；深圳市物业发展 （集团） 股份有限公司；000002.SZ；证券代码：000423。EPS=0.000011，收入600036.00元，ROE=24.95%。"
    masked=R.mask_issuer_text(raw,rules)
    for leaked in ("万科","美的","东阿 阿胶","深物业","000011/200011","000002.SZ","000423","深圳市物业发展"):
        assert leaked not in masked
    for number in ("0.000011","600036.00","24.95%"):
        assert number in masked
    assert R.mask_issuer_text(masked,rules)==masked
    assert "万科" in raw  # Source string is never rewritten.


def test_mask_does_not_treat_bare_six_digit_amount_as_a_ticker():
    rules=R.issuer_mask_rules({"C001":{"symbol":"600036.SH","name":"测试股份"}})
    raw='{"revenue":"600036","roe":"0.600036","summary":"收入600036元；证券代码600036；600036.SH"}'
    masked=R.mask_issuer_text(raw,rules)
    assert '"revenue":"600036"' in masked and "0.600036" in masked
    assert "收入600036元" in masked and "证券代码C001" in masked


def test_conflicting_identity_aliases_are_not_silently_assigned_to_one_company():
    with pytest.raises(R.ContractError,match="AMBIGUOUS_ISSUER_ALIAS"):
        R.issuer_mask_rules({"C001":{"name":"测试A"},"C002":{"name":"测试B"}})
