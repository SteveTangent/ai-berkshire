"""Invariant and complete-workflow tests. Fictional evidence + fake HTTP only."""
import copy
import io
import json
from pathlib import Path
import sys
import subprocess
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_top10_research as R
import a_share_flash_host as H
import a_share_batched_team as B
import a_share_research_output as O
import a_share_structured_research as S
from test_a_share_flash_host import real_contract, auth  # noqa: F401 - shared legacy fixture
from test_a_share_top10_research import fixture


def example(req):
    companies = []
    for cid in req["comparison_scope"]:
        fid = next(f["id"] for f in req["facts"] if f["company_id"] == cid)
        companies.append({"company_id":cid, "facts":[fid], "comparisons":[],
            "analysis":"仅为离线合成研究，解释资料与反证。", "assumptions":[],
            "risks":["合成资料不是推荐。"], "conclusion":"等待进一步证据，不生成买卖。"})
    result = {"schema":S.SCHEMA, "role":req["role"], "model_id":req["model_id"],
              "request_hash":req["request_hash"], "companies":companies}
    if req["role"] == R.LEAD:
        result["ranking"] = [{"company_id":req["comparison_scope"][-1], "status":"WAIT_FOR_CATALYST", "reason":"合成测试中的等待理由"}]
        if req.get("pending_exemptions"):
            result["exemption_reviews"] = [{"company_id":cid, "decision":"NOT_CONFIRMED", "evidence_fact_ids":[], "reason":"不能确认"}
                                           for cid in req["pending_exemptions"]]
    return result


def evidence_request(role=R.NATIVE_ROLES[0]):
    base = fixture()["public_facts"][0]
    facts = []
    for metric, unit, value in (("roe_pct", "percent", "12.26"), ("revenue_cny", "CNY", "271486000000"),
                                ("net_profit_total_cny", "CNY", "100")):
        for period in ("FY0", "FY-1", "FY-2"):
            facts.append(dict(base, id="C001."+metric+"."+period, company_id="C001", unit=unit, value=value))
    facts += [dict(base, id="C001.income.LATEST_PERIOD", company_id="C001", kind="TEXT", unit="reporting basis", value="FY+1/Q3; year-to-date flow"),
              dict(base, id="C001.income.revenue.LATEST_DISCLOSED_YTD", company_id="C001"),
              dict(base, id="C001.income.n_income_attr_p.LATEST_DISCLOSED_YTD", company_id="C001"),
              dict(base, id="C001.forecast", company_id="C001"),
              dict(base, id="C002.revenue_cny.FY0", company_id="C002")]
    req = {"role":role, "response_schema":S.SCHEMA, "model_id":"offline-fixture", "data_kind":"SYNTHETIC_TEST",
           "request_hash":R.digest("fictional"), "comparison_scope":["C001"], "facts":facts, "top_n":1}
    return req


def codes(report):
    return {x["code"] for x in report["issues"]}


def test_frozen_annual_series_projection_repairs_implicit_comparison_without_mutation():
    req = evidence_request()
    req["facts"] = [f for f in req["facts"] if f["id"] != "C001.revenue_cny.FY-1"]
    parent = dict(req["facts"][0], id="C001.revenue_cny.annual_series", kind="TEXT", unit="CNY",
                  value='{"FY-1":"100","FY0":"271486000000"}')
    req["facts"].append(parent)
    before = copy.deepcopy(req)
    body = example(req)
    body["companies"][0]["comparisons"] = [{"kind":"YOY", "current_id":"C001.revenue_cny.FY0", "prior_id":"C001.revenue_cny.FY-1"}]
    inspection = S.inspect(body, req)
    assert inspection["machine_valid"]
    assert "COMPARISON_REFERENCE_INCLUDED_LOCALLY" in codes(inspection)
    rendered = S.render(body, req, [], inspection)
    card = next(f for f in rendered["companies"][0]["fact_section"] if f["id"] == "C001.revenue_cny.FY-1")
    assert card["value"] == "100" and card["projection"]["parent_sha256"] == R.digest(parent)
    assert req == before
    body["companies"][0]["comparisons"][0]["prior_id"] = "C001.revenue_cny.FY-99"
    assert "FACT_NOT_IN_ROLE_VIEW" in codes(S.inspect(body, req))
    req["facts"].append(dict(parent, id="C001.revenue_cny.FY-1", kind="NUMBER", value="101"))
    with pytest.raises(R.ContractError, match="ANNUAL_SERIES_VALUE_CONFLICT"):
        S.fact_view(req)


def test_explicit_accepted_limitations_are_not_truth_certification_or_silent_rejection():
    req = evidence_request()
    body = example(req)
    rendered = S.render(body, req, [], S.inspect(body, req))
    review = S.review_template(R.digest(body), req, rendered)
    review["reviewer"] = "fictional local reviewer"
    review["checks"][0].update(decision="ACCEPTED_WITH_LIMITATIONS", note="Hypothetical outlook, not an observed fact.")
    assert S.check_review(review, R.digest(body), req, rendered)
    assert rendered["prose_truth_certified_by_schema"] is False
    review["checks"][0]["decision"] = "REJECTED"
    assert not S.check_review(review, R.digest(body), req, rendered)


def test_empty_optional_comparisons_are_local_display_only_not_fabricated_growth():
    req, body = evidence_request(), example(evidence_request())
    del body["companies"][0]["comparisons"]
    original = copy.deepcopy(body)
    inspection = S.inspect(body, req)
    assert inspection["machine_valid"] and inspection["comparisons"] == []
    assert codes(inspection) == {"OMITTED_COMPARISONS_ARE_EMPTY"}
    report = S.render(body, req, [], inspection)
    assert body == original and report["companies"][0]["comparisons"] == []
    body["companies"][0]["comparisons"] = "not a list"
    assert not S.inspect(body, req)["machine_valid"]


def test_cited_text_without_prior_is_audited_as_no_comparison_not_fake_yoy():
    req, body = evidence_request(), example(evidence_request())
    text_id = "C001.income.LATEST_PERIOD"
    body["companies"][0]["facts"].append(text_id)
    body["companies"][0]["comparisons"] = [
        {"kind":"YOY", "current_id":text_id, "prior_id":None}
    ]
    original = copy.deepcopy(body)
    inspection = S.inspect(body, req)
    assert inspection["machine_valid"] and inspection["comparisons"] == []
    assert "TEXT_FACT_WITHOUT_BASE_IS_NOT_A_COMPARISON" in codes(inspection)
    report = S.render(body, req, [], inspection)
    assert body == original and report["companies"][0]["comparisons"] == []
    assert text_id in report["companies"][0]["facts"]


@pytest.mark.parametrize("mutation", [
    {"prior_id":"C001.roe_pct.FY-1"},
    {"current_id":"C002.revenue_cny.FY0"},
])
def test_text_comparison_normalization_never_waives_paired_or_cross_company_errors(mutation):
    req, body = evidence_request(), example(evidence_request())
    text_id = "C001.income.LATEST_PERIOD"
    body["companies"][0]["facts"].append(text_id)
    comparison = {"kind":"YOY", "current_id":text_id, "prior_id":None}
    comparison.update(mutation)
    body["companies"][0]["comparisons"] = [comparison]
    assert not S.inspect(body, req)["machine_valid"]


@pytest.mark.parametrize("text", [
    "ROE约12%", "ROE大约12%", "ROE 约为 12%", "ROE：12.26％",
    "FY0的ROE仅0.44%，FY-1曾亏损", "FY0的ROE仅0.44%；FY-1曾亏损",
    "FY0的ROE仅0.44%。FY-1曾亏损", "FY0的ROE仅0.44%\nFY-1曾亏损",
    "不应从累计值推断单季", "最新季度披露的是累计营收", "累计营收，缺同期间基数，不能判断同比",
    "归母净利润不能用合并净利润代替", "这不是同比增长结论", "情景不是实现收益",
    "价格疲软，观点保持谨慎", "研究可不足额，不因悲观而判失败",
])
def test_wording_has_no_power_to_certify_or_invalidate_source_facts(text):
    req = evidence_request()
    body = example(req)
    body["companies"][0]["analysis"] = text
    inspection = S.inspect(body, req)
    assert inspection["machine_valid"]
    assert not inspection["prose_truth_certified"] and inspection["material_review_required"]
    assert S.render(body, req, [], inspection)["companies"][0]["fact_section"][0]["value"] == "12.26"


@pytest.mark.parametrize("value", ["27148600000", "-271486000000", "271486", "0"])
def test_no_model_value_can_replace_authoritative_fact(value):
    req = evidence_request()
    body = example(req)
    body["companies"][0]["facts"] = [{"id":"C001.revenue_cny.FY0", "value":value}]
    assert "OUTPUT_SHAPE" in codes(S.inspect(body, req))


@pytest.mark.parametrize("prior,error", [
    ("C001.net_profit_total_cny.FY-1", "COMPARISON_METRIC_MISMATCH"),
    ("C001.revenue_cny.FY-2", "COMPARISON_PERIOD_MISMATCH"),
    ("C001.income.revenue.LATEST_DISCLOSED_YTD", "COMPARISON_PERIOD_MISMATCH"),
    ("C001.income.n_income_attr_p.LATEST_DISCLOSED_YTD", "COMPARISON_METRIC_MISMATCH"),
    ("C001.forecast", "COMPARISON_METRIC_MISMATCH"),
    ("C002.revenue_cny.FY0", "WRONG_COMPANY_FACT"),
    ("missing", "FACT_NOT_IN_ROLE_VIEW"),
])
def test_wrong_company_metric_period_or_forecast_is_not_a_yoy(prior, error):
    req = evidence_request()
    body = example(req)
    body["companies"][0].update(facts=["C001.revenue_cny.FY0", prior],
        comparisons=[{"kind":"YOY", "current_id":"C001.revenue_cny.FY0", "prior_id":prior}])
    inspection = S.inspect(body, req)
    assert not inspection["machine_valid"] and error in codes(inspection)


@pytest.mark.parametrize("prior_value,prior_id,status", [("100", None, "UNKNOWN_MISSING_BASE"),
    ("0", "C001.revenue_cny.FY-1", "UNDEFINED_NONPOSITIVE_BASE"),
    ("-100", "C001.revenue_cny.FY-1", "UNDEFINED_NONPOSITIVE_BASE"),
    ("100", "C001.revenue_cny.FY-1", "COMPUTED")])
def test_comparisons_use_source_math_and_explicit_undefined_bases(prior_value, prior_id, status):
    req = evidence_request()
    for f in req["facts"]:
        if f["id"] == "C001.revenue_cny.FY0":
            f["value"] = "110"
        elif f["id"] == "C001.revenue_cny.FY-1":
            f["value"] = prior_value
    body = example(req)
    body["companies"][0].update(facts=["C001.revenue_cny.FY0", "C001.revenue_cny.FY-1"],
        comparisons=[{"kind":"YOY", "current_id":"C001.revenue_cny.FY0", "prior_id":prior_id}])
    inspection = S.inspect(body, req)
    assert inspection["machine_valid"] and inspection["comparisons"][0]["status"] == status
    assert inspection["comparisons"][0]["growth_pct"] == ("10.0" if status == "COMPUTED" else None)


def test_all_independent_issues_reported_and_duplicate_references_only_warn():
    req = evidence_request("financial-analyst")
    body = example(req)
    body["companies"][0]["facts"] += ["C002.revenue_cny.FY0", "unknown", "unknown"]
    inspection = S.inspect(body, req)
    assert {"WRONG_COMPANY_FACT", "FACT_NOT_IN_ROLE_VIEW", "REPEATED_REFERENCE", "REQUIRED_CALCULATION_MISSING"} <= codes(inspection)
    assert len([i for i in inspection["issues"] if i["code"] == "REQUIRED_CALCULATION_MISSING"]) == 3
    req["role"] = body["role"] = R.NATIVE_ROLES[0]
    body["companies"][0]["facts"] = ["C001.roe_pct.FY0"] * 2
    inspection = S.inspect(body, req)
    assert inspection["machine_valid"] and codes(inspection) == {"REPEATED_REFERENCE"}
    assert len(S.render(body, req, [], inspection)["companies"][0]["fact_section"]) == 1


def test_prepared_tool_context_alone_cannot_certify_financial_completion():
    req = evidence_request("financial-analyst")
    req["prepared_tool_results"] = [{"company_id":"C001", "operation":op, "result":{}}
                                    for op in S.OPERATIONS]
    inspection = S.inspect(example(req), req)
    assert not inspection["machine_valid"]
    assert len([i for i in inspection["issues"] if i["code"] == "REQUIRED_CALCULATION_MISSING"]) == 3


def test_schema_is_strict_and_identity_failure_does_not_run_semantic_checks():
    req = evidence_request()
    body = example(req)
    body["model_id"] = "a-different-model"
    body["companies"][0]["facts"] = ["unknown"]
    assert codes(S.inspect(body, req)) == {"MODEL_OR_INPUT_MISMATCH"}
    body = example(req)
    body["companies"][0]["comparisons"] = "[]"
    body["companies"][0]["analysis"] = ""
    inspection = S.inspect(body, req)
    assert len(inspection["issues"]) == 2 and all(i["code"] == "OUTPUT_SHAPE" for i in inspection["issues"])


@pytest.mark.parametrize("raw", [b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}', b'{"a":'])
def test_json_decoder_still_rejects_ambiguous_or_incomplete_inputs(raw):
    with pytest.raises(R.ContractError):
        R.parse_response(raw)


def test_lead_cannot_override_quality_rules_and_can_keep_wait_or_empty_ranking():
    req = evidence_request(R.LEAD)
    body = example(req)
    assert S.inspect(body, req)["machine_valid"]
    body["ranking"] = []
    assert S.inspect(body, req)["machine_valid"]
    body = example(req)
    req["native_eligibility"] = {"C001":{"status":"FAIL"}}
    assert "NATIVE_ELIGIBILITY_NOT_CONFIRMED" in codes(S.inspect(body, req))
    req["pending_exemptions"] = {"C001":[{"id":"C"}]}
    req["native_eligibility"]["C001"]["status"] = "REVIEW_EXEMPT"
    body = example(req)
    body["exemption_reviews"][0].update(decision="CONFIRMED", evidence_fact_ids=["C001.roe_pct.FY0"])
    assert "EXEMPTION_BUSINESS_MODEL_EVIDENCE_REQUIRED" in codes(S.inspect(body, req))


def test_current_structured_lead_requires_overextension_evidence_for_rank_six():
    req = evidence_request(R.LEAD)
    template = req["facts"][0]
    scope = [f"C{index:03d}" for index in range(1, 7)]
    req["comparison_scope"] = scope
    req["top_n"] = 10
    req["ranking_risk_evidence_scope"] = "ALL_RANKED_COMPANIES"
    req["facts"] = [
        dict(template, id=f"{cid}.base", company_id=cid)
        for cid in scope
    ]
    risk_id = "C006.alpha.overextension_regime"
    req["facts"].append(dict(
        template,
        id=risk_id,
        company_id="C006",
        kind="TEXT",
        value=json.dumps({
            "trailing_return_60_scope_percentile": 0.8,
            "trailing_return_120_scope_percentile": 0.6,
        }),
    ))
    body = example(req)
    body["ranking"] = [
        {"company_id": cid, "status": "PRIORITY_RESEARCH", "reason": "合成排序理由"}
        for cid in scope
    ]

    inspection = S.inspect(body, req)
    assert "TOP10_OVEREXTENSION_EVIDENCE_REQUIRED" in codes(inspection)
    body["companies"][-1]["facts"].append(risk_id)
    assert S.inspect(body, req)["machine_valid"]


@pytest.fixture
def structured_run(real_contract):
    original, _, root = real_contract
    spec = copy.deepcopy(original)
    bundle = R.parse_response((R.ROOT / spec["data_manifest"]["path"]).read_bytes())
    for values in bundle["financial_inputs"].values():
        values["cross_checks"] = {"eps":{"values":{"original":"1", "independent":"1"},
            "unit":"CNY/share", "independent_extraction_verified":True}}
    path = root / "structured-source.json"
    R._write_new(path, bundle)
    spec["data_manifest"] = {"path":str(path.relative_to(R.ROOT)), "sha256":R.file_hash(path)}
    run = root / "structured-run"
    R.prepare(spec, run)  # V3 is the default for NEW real-source preparation.
    return spec, run, root


def approval_for(spec, run, *, additional_specs=()):
    approval = auth(spec)
    meta, _, requests = R._load(run)
    derived_lead = R._make_request(spec, R.LEAD, meta["identity"], reports={})
    approval.update(output_contract=S.SCHEMA, request_hashes=[r["request_hash"] for r in requests.values()],
        structured_contract_hashes=list({r["structured_contract_hash"] for r in [*requests.values(), derived_lead]}),
        allow_derived_leader_requests=True, input_hashes=[R.digest(s) for s in (spec, *additional_specs)],
        host_code_sha256=R.file_hash(H.__file__), research_code_sha256=R.file_hash(R.__file__))
    return approval


def plan(req, inputs):
    companies = []
    for cid in req["comparison_scope"]:
        applicable = R.number(inputs[cid]["eps"]) > 0
        companies.append({"company_id":cid, "status":"APPLICABLE" if applicable else "NOT_APPLICABLE",
            "years":2 if applicable else None,
            "scenarios":{name:{"annual_growth_fraction":growth, "target_pe":pe}
                         for name,growth,pe in (("bull",0.1,15.0), ("base",0.05,12.0), ("bear",-0.1,8.0))} if applicable else None,
            "evidence_ids":[next(f["id"] for f in req["facts"] if f["company_id"] == cid)],
            "rationale":"明确的合成假设，不是实测收益。" if applicable else "合成负EPS，PE情景不适用。"})
    return {"schema":S.PLAN_SCHEMA, "role":req["role"], "request_hash":req["request_hash"], "model_id":req["model_id"], "companies":companies}


class FakeStructured:
    def __init__(self, run, role, mutate=None):
        self.run, self.role, self.mutate = run, role, mutate
        self.calls, self.payloads = 0, []

    def open(self, request, timeout):
        self.calls += 1
        payload = json.loads(request.data)
        self.payloads.append(payload)
        req = R.request(self.run, self.role)
        _, spec, _ = R._load(self.run)
        final = self.role != "financial-analyst" or "FINAL_RESEARCH" in payload["messages"][-1]["content"]
        if not final:
            preliminary = H.fixed_financial_results(self.run, req, spec)
            assert len(preliminary) == len(req["comparison_scope"]) * 2  # Before FIRST model call.
            body = plan(req, H._financial_inputs(spec))
        else:
            body = example(req)
        if self.mutate:
            self.mutate(body, final)
        assert payload["response_format"] == {"type":"json_object"} and "tools" not in payload
        return io.BytesIO(R.encoded({"model":H.MODEL, "usage":{"prompt_tokens":100,"completion_tokens":100},
            "choices":[{"finish_reason":"stop", "message":{"role":"assistant", "content":json.dumps(body, ensure_ascii=False)}}]}))


def review_synthetic(run, role, *, decision="VERIFIED"):
    # This is explicitly a fictional review of fictional evidence, not a human
    # or model approval invented for a real saved historical response.
    audit = R._last_audit(run, role)
    req = R.request(run, role) if role != R.LEAD else R.parse_response((run / "leader-request.json").read_bytes())
    review = S.review_template(audit["raw_hash"], req, audit["rendered_report"])
    review["reviewer"] = "offline synthetic test"
    for check in review["checks"]:
        check.update(decision=decision, note="All fields are deliberately fictional test statements; no investment claim.")
    path = run / (role+".test-review.json")
    R._write_new(path, review)
    return R.revalidate(run, role, material_review=path)


def finish_synthetic(run, role, approval, budget):
    client = FakeStructured(run, role)
    with pytest.raises(R.ContractError, match="MATERIAL_REVIEW_REQUIRED"):
        H.run_role(run, role, approval, budget, "NOT_A_KEY", opener=client)
    assert R.status(run)["awaiting_material_review"] == [role]
    assert review_synthetic(run, role)["valid"]
    count = client.calls
    assert H.run_role(run, role, approval, budget, "NOT_A_KEY", opener=client)["new_requests"] == 0
    assert count == client.calls
    return client


def test_new_preparation_and_prompt_have_one_contract_and_no_old_macro_rules(structured_run):
    spec, run, _ = structured_run
    for req in R._load(run)[2].values():
        assert req["response_schema"] == S.SCHEMA
        assert req["output_json_schema"] == S.output_schema(req)
        assert req["output_json_schema"]["properties"]["companies"]["minItems"] == len(req["comparison_scope"])
        assert req["output_json_schema"]["properties"]["companies"]["maxItems"] == len(req["comparison_scope"])
        assert req["output_json_schema"]["properties"]["companies"]["items"] is False
        assert [row["allOf"][1]["properties"]["company_id"]["const"]
                for row in req["output_json_schema"]["properties"]["companies"]["prefixItems"]] == req["comparison_scope"]
        assert req["specialist_scope_contract"]["companies_array_purpose"] == "EXHAUSTIVE_RESEARCH_NOT_TOP10"
        assert req["structured_contract_hash"] == S.contract(req)
        assert "response_format" not in req
        assert "financial literals use {{EVIDENCE_ID}}" not in str(H.research_messages(req))


def test_complete_two_arms_use_two_financial_calls_and_share_native_work(structured_run):
    spec, run, root = structured_run
    control = dict(spec, arm="NATIVE_FOUR")
    other = root / "native-control"
    R.prepare(control, other)
    approval = approval_for(spec, run, additional_specs=(control,))
    budget = root / "budget"
    counts = []
    for role in R.research_roles(spec):
        client = finish_synthetic(run, role, approval, budget)
        counts.append(client.calls)
        if role == "financial-analyst":
            assert client.payloads[0]["messages"][0]["content"] == S.PLAN_PROMPT
            assert client.payloads[1]["messages"][0]["content"] == S.FIXED_PROMPT
            assert S.PLAN_PROMPT not in str(client.payloads[1])
            assert "verified_calculations" in client.payloads[1]["messages"][-1]["content"]
            for payload in client.payloads:
                provider_text = json.dumps(payload, ensure_ascii=False)
                assert '"price":' not in provider_text
                assert '"target_price":' not in provider_text
                assert '"last_close":' not in provider_text
            scenario_text = client.payloads[0]["messages"][-1]["content"]
            assert '"shares":' not in scenario_text
            assert "pe_scenario_applicability" in scenario_text
        if role in R.NATIVE_ROLES:
            H.reuse_native_role(run, other, role, auth=approval)
    assert counts == [1, 2, 1, 1, 1]
    a = R.request(run, R.LEAD)
    b = R.request(other, R.LEAD)
    assert R.QUANT in a["reports"] and R.QUANT not in b["reports"]
    assert a["request_hash"] != b["request_hash"]
    finish_synthetic(run, R.LEAD, approval, budget)
    finish_synthetic(other, R.LEAD, approval, budget)
    assert R.status(run)["completed"] == list(R.ROLES)
    assert R.status(other)["completed"] == [*R.NATIVE_ROLES, R.LEAD]
    assert len(list(budget.glob("*.json"))) == 8  # 7 unique roles, financial has 2 phases.
    assert R.status(other)["provider_calls"] == 1
    assert R._last_audit(run, R.LEAD)["rendered_report"]["ranking"] == example(a)["ranking"]


def test_missing_independent_crosscheck_is_explicit_not_fabricated_or_global_blocker(real_contract):
    spec, _, root = real_contract
    run = root / "v3-no-crosscheck"
    R.prepare(spec, run)
    req = R.request(run, "financial-analyst")
    results = H.prepare_fixed_financial(run, req, spec)
    unavailable = [row for row in results if row["operation"] == "cross_validate"]
    assert len(unavailable) == len(req["comparison_scope"])
    assert all(row["result"]["status"] == "NOT_AVAILABLE" for row in unavailable)
    assert all(row["result"]["checked_fields"] == [] for row in unavailable)
    audits = list((run / "fixed-financial").glob("*/preflight.*.json"))
    assert R.parse_response(audits[0].read_bytes())["issues"] == []


def test_unique_one_character_tool_hash_transcription_is_audited(real_contract):
    spec, _, root = real_contract
    run = root / "v3-tool-reference-typo"
    R.prepare(spec, run)
    req = R.request(run, "financial-analyst")
    results = H.prepare_fixed_financial(run, req, spec)
    cid = req["comparison_scope"][0]
    result = next(row for row in results
                  if row["company_id"] == cid and row["operation"] == "cross_validate")
    canonical = O.tool_card(result)["id"]
    body = example(req)
    body["companies"][0]["facts"].append(canonical + "c")
    inspection = S.inspect(body, req, results)
    warnings = [row for row in inspection["issues"]
                if row["code"] == "UNAMBIGUOUS_TOOL_HASH_TRANSCRIPTION_NORMALIZED"]
    assert len(warnings) == 1
    assert warnings[0]["supplied_id"] == canonical + "c"
    assert warnings[0]["canonical_id"] == canonical
    assert not any(row["code"] == "FACT_NOT_IN_ROLE_VIEW" for row in inspection["issues"])


def test_scenario_plan_uses_same_unique_tool_hash_transcription_rule(real_contract):
    spec, _, root = real_contract
    run = root / "v3-scenario-tool-reference-typo"
    R.prepare(spec, run)
    req = R.request(run, "financial-analyst")
    results = H.prepare_fixed_financial(run, req, spec)
    cid = req["comparison_scope"][0]
    result = next(row for row in results
                  if row["company_id"] == cid and row["operation"] == "market_and_valuation")
    canonical = O.tool_card(result)["id"]
    replacement = "0" if canonical[-1] != "0" else "1"
    supplied = canonical[:-1] + replacement
    body = plan(req, H._financial_inputs(spec))
    row = next(company for company in body["companies"] if company["company_id"] == cid)
    row["evidence_ids"] = [supplied]

    arguments, issues = S.scenario_arguments(
        body, req, H._financial_inputs(spec), results
    )

    warnings = [issue for issue in issues
                if issue["code"] == "UNAMBIGUOUS_TOOL_HASH_TRANSCRIPTION_NORMALIZED"]
    assert len(arguments) == len(req["comparison_scope"])
    assert len(warnings) == 1
    assert warnings[0]["supplied_id"] == supplied
    assert warnings[0]["canonical_id"] == canonical
    assert not any(issue["severity"] == "ERROR" for issue in issues)


def test_unique_one_character_text_fact_id_transcription_is_audited():
    req = evidence_request()
    body = example(req)
    body["companies"][0]["facts"].append("C001.income.LATEST_PERIO")
    inspection = S.inspect(body, req)
    warnings = [row for row in inspection["issues"]
                if row["code"] == "UNAMBIGUOUS_TEXT_FACT_ID_TRANSCRIPTION_NORMALIZED"]
    assert len(warnings) == 1
    assert warnings[0]["canonical_id"] == "C001.income.LATEST_PERIOD"
    assert not any(row["code"] == "FACT_NOT_IN_ROLE_VIEW" for row in inspection["issues"])


def test_unique_two_character_text_fact_id_transcription_is_audited():
    req = evidence_request()
    fact = next(row for row in req["facts"] if row["id"] == "C001.forecast")
    fact["kind"] = "TEXT"
    body = example(req)
    body["companies"][0]["facts"].append("C001.forest")
    inspection = S.inspect(body, req)
    warnings = [row for row in inspection["issues"]
                if row["code"] == "UNAMBIGUOUS_TEXT_FACT_ID_TRANSCRIPTION_NORMALIZED"]
    assert len(warnings) == 1 and warnings[0]["canonical_id"] == "C001.forecast"


def test_missing_scenario_company_stops_after_one_call_with_saved_response(structured_run):
    spec, run, root = structured_run
    client = FakeStructured(run, "financial-analyst", mutate=lambda body, final: body["companies"].pop() if not final else None)
    approval = approval_for(spec, run)
    with pytest.raises(R.ContractError, match="SCENARIO_PLAN_INVALID"):
        H.run_role(run, "financial-analyst", approval, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 1 and (run / "financial-analyst.scenarios.raw").exists()
    assert not (run / "financial-analyst.raw").exists()
    with pytest.raises(R.ContractError, match="SCENARIO_PLAN_INVALID"):
        H.run_role(run, "financial-analyst", approval, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 1  # Only saved bytes were re-examined; no network retry.


def scenario_recovery_fixture(structured_run):
    spec, run, root = structured_run
    role = "financial-analyst"
    affected = spec["comparison_scope"][-1]

    def omit_positive_eps(body, final):
        if final:
            return
        row = next(item for item in body["companies"] if item["company_id"] == affected)
        row.update(status="NOT_APPLICABLE", years=None, scenarios=None,
                   rationale="Fictional model mistake: extreme PE was treated as not applicable.")

    baseline = approval_for(spec, run)
    client = FakeStructured(run, role, mutate=omit_positive_eps)
    with pytest.raises(R.ContractError, match="SCENARIO_PLAN_INVALID"):
        H.run_role(run, role, baseline, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 1

    original = run / "financial-analyst.scenarios.raw"
    audit_path = sorted(H._financial_directory(run, R.request(run, role)).glob("scenarios.audit.*.json"))[-1]
    attempt_path = next((run / "provider").glob("*/attempt.json"))
    call_dir = attempt_path.parent
    source_paths = [original, audit_path, attempt_path, call_dir / "request.json",
                    call_dir / "response.raw", call_dir / "usage.json",
                    *sorted(call_dir.glob("failure.*.json"))]
    recovery = {
        "schema":"BerkshireFinancialScenarioRecovery.v1", "approved":True,
        "approved_by":"user", "role":role, "run_dir":str(run.relative_to(R.ROOT)),
        "request_hash":R.request(run, role)["request_hash"],
        "failed_call_id":call_dir.name,
        "source_scenario_sha256":R.file_hash(original),
        "scenario_audit_path":str(audit_path.relative_to(run)),
        "scenario_audit_sha256":R.file_hash(audit_path),
        "affected_company_ids":[affected],
        "instruction":"Correct the one diagnosed positive-EPS omission.",
        "source_files_sha256":{
            str(path.relative_to(run)):R.file_hash(path) for path in source_paths
        },
        "max_new_requests":2, "additional_budget_requests":1,
        "automatic_retry":False, "fallback":False, "outcomes_read":False,
    }
    baseline_path = root / "authorization.json"
    R._write_new(baseline_path, baseline)
    continuation = copy.deepcopy(baseline)
    continuation.update(
        continuation_of={"path":str(baseline_path.relative_to(R.ROOT)),
                         "sha256":R.file_hash(baseline_path)},
        financial_scenario_recovery=recovery,
        host_code_sha256=R.file_hash(H.__file__),
        max_requests=baseline["max_requests"] + 1,
        max_input_tokens=baseline["max_input_tokens"] + baseline["max_prompt_tokens"],
        max_output_tokens=baseline["max_output_tokens"] + baseline["max_completion_tokens"],
    )
    continuation_path = root / "authorization.financial-scenario-recovery.json"
    R._write_new(continuation_path, continuation)
    return spec, run, root, baseline, continuation, continuation_path, recovery, original


def test_financial_scenario_recovery_preserves_failure_and_uses_two_bound_calls(structured_run):
    spec, run, root, baseline, continuation, continuation_path, recovery, original = (
        scenario_recovery_fixture(structured_run)
    )
    original_hash = R.file_hash(original)
    H.validate_authorization(continuation, spec)
    runtime, reservation = B._runtime_auth(
        root, baseline, continuation_path, root / "reservations"
    )
    assert runtime == continuation and reservation == root / "reservations"

    client = FakeStructured(run, "financial-analyst")
    with pytest.raises(R.ContractError, match="MATERIAL_REVIEW_REQUIRED"):
        H.run_role(run, "financial-analyst", continuation, root / "budget",
                   "NOT_A_KEY", opener=client)
    assert client.calls == 2
    assert R.file_hash(original) == original_hash
    pointer = R.parse_response((run / "financial-analyst.scenario-plan-active.json").read_bytes())
    assert pointer["original_sha256"] == original_hash
    assert pointer["active_sha256"] != original_hash
    assert H._financial_scenario_plan_path(run).name == pointer["active_path"]

    assert review_synthetic(run, "financial-analyst")["valid"]
    H._resolve_local_revalidation(root / "budget", run, "financial-analyst", recovery)
    assert not H._pending_pauses(root / "budget")
    resolution = R.parse_response(next((root / "budget" / "pauses").glob("*.resolved")).read_bytes())
    assert resolution["resolution"] == "USER_AUTHORIZED_FINANCIAL_SCENARIO_CONTINUATION"
    assert resolution["new_provider_requests"] == 2


def test_financial_scenario_recovery_is_source_bound_and_does_not_capture_other_roles(structured_run):
    spec, run, root, _, continuation, _, recovery, _ = scenario_recovery_fixture(structured_run)
    other = R.NATIVE_ROLES[0]
    assert H.financial_scenario_recovery_context(
        continuation, spec, R.request(run, other), run, other
    ) is None

    bad = copy.deepcopy(continuation)
    key = next(iter(bad["financial_scenario_recovery"]["source_files_sha256"]))
    bad["financial_scenario_recovery"]["source_files_sha256"][key] = "0" * 64
    client = FakeStructured(run, "financial-analyst")
    with pytest.raises(R.ContractError, match="FINANCIAL_SCENARIO_RECOVERY_SOURCE_CHANGED"):
        H.run_role(run, "financial-analyst", bad, root / "budget",
                   "NOT_A_KEY", opener=client)
    assert client.calls == 0


@pytest.mark.parametrize("stage", ["validator", "renderer"])
def test_validator_fix_replays_paid_final_with_zero_new_requests(structured_run, stage):
    spec, run, root = structured_run
    role = R.NATIVE_ROLES[0]
    client = FakeStructured(run, role)
    approval = approval_for(spec, run)
    module, method = (R, "validate_response") if stage == "validator" else (S, "render")
    with patch.object(module, method, side_effect=R.ContractError("INJECTED_LOCAL_VALIDATOR_BUG")):
        with pytest.raises(R.ContractError, match="INJECTED_LOCAL_VALIDATOR_BUG"):
            H.run_role(run, role, approval, root / "budget", "NOT_A_KEY", opener=client)
    assert not R._last_audit(run, role)["valid"]
    raw_hash = R.file_hash(run / (role+".raw"))
    audit = R.revalidate(run, role)
    assert audit["machine_valid"] and audit["error"] == "MATERIAL_REVIEW_REQUIRED"
    assert review_synthetic(run, role)["valid"]
    H.run_role(run, role, approval, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 1 and raw_hash == R.file_hash(run / (role+".raw"))
    assert R.status(run)["previously_validated"] == [role]


def test_interrupted_between_financial_phases_reuses_plan_not_a_second_assumption_call(structured_run):
    spec, run, root = structured_run
    client = FakeStructured(run, "financial-analyst")
    approval = approval_for(spec, run)
    original = H.calculate_saved_scenarios
    def interrupted(*args, **kwargs):
        original(*args, **kwargs)
        raise SystemExit("simulated process interruption BEFORE next reservation")
    with patch.object(H, "calculate_saved_scenarios", side_effect=interrupted), pytest.raises(SystemExit):
        H.run_role(run, "financial-analyst", approval, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 1
    with pytest.raises(R.ContractError, match="MATERIAL_REVIEW_REQUIRED"):
        H.run_role(run, "financial-analyst", approval, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 2
    assert len(list((root / "budget").glob("*.json"))) == 2


def test_material_review_and_tool_tampering_never_become_valid_reports(structured_run):
    spec, run, root = structured_run
    role = "financial-analyst"
    client = finish_synthetic(run, role, approval_for(spec, run), root / "budget")
    assert client.calls == 2
    req = R.request(run, role)
    path = next(H._financial_directory(run, req).glob("*.calc.json"))
    bad = R.parse_response(path.read_bytes())
    bad["result"]["inputs_hash"] = "wrong"
    # Test-only fault injection into ephemeral fixtures, never real artifacts.
    path.write_bytes(R.encoded(bad))
    audit = R.revalidate(run, role)
    assert not audit["valid"] and audit["error"] == "FIXED_CALCULATION_CHANGED"
    assert client.calls == 2


@pytest.mark.parametrize("decision", ["UNCERTAIN", "REJECTED"])
def test_known_or_unresolved_prose_error_does_not_reach_leader(structured_run, decision):
    spec, run, root = structured_run
    role = R.NATIVE_ROLES[0]
    def unsupported_text(body, _final):
        body["companies"][0]["analysis"] = "故意错误的合成文字：ROE为百分之九十九，归母净利等于合并利润。"
    client = FakeStructured(run, role, mutate=unsupported_text)
    with pytest.raises(R.ContractError, match="MATERIAL_REVIEW_REQUIRED"):
        H.run_role(run, role, approval_for(spec, run), root / "budget", "NOT_A_KEY", opener=client)
    audit = review_synthetic(run, role, decision=decision)
    assert not audit["valid"] and audit["machine_valid"]
    with pytest.raises(R.ContractError, match="LEAD_NOT_READY"):
        R.request(run, R.LEAD)
    assert client.calls == 1


def test_offline_cli_keeps_specific_review_binding_error_and_never_resends(structured_run):
    spec, run, root = structured_run
    role = R.NATIVE_ROLES[0]
    client = FakeStructured(run, role)
    with pytest.raises(R.ContractError, match="MATERIAL_REVIEW_REQUIRED"):
        H.run_role(run, role, approval_for(spec, run), root / "budget", "NOT_A_KEY", opener=client)
    audit = R._last_audit(run, role)
    review = S.review_template("wrong-raw-hash", R.request(run, role), audit["rendered_report"])
    review["reviewer"] = "fictional test"
    path = run / "wrong-review.json"
    R._write_new(path, review)
    outcome = subprocess.run([sys.executable, R.__file__, "revalidate", "--run-dir", str(run),
        "--role", role, "--material-review", str(path)], capture_output=True, text=True, check=False)
    assert outcome.returncode == 1
    assert json.loads(outcome.stdout)["error"] == "MATERIAL_REVIEW_BINDING_MISMATCH"
    assert client.calls == 1


@pytest.mark.parametrize("key,value,error", [
    ("model_id", "pro", "MODEL_NOT_AUTHORIZED"), ("output_contract", "v2", "STRUCTURED_WORKFLOW_NOT_AUTHORIZED"),
    ("request_hashes", [], "STRUCTURED_WORKFLOW_NOT_AUTHORIZED"), ("retries", 1, "NO_RETRY_OR_FALLBACK"),
    ("fallback", True, "NO_RETRY_OR_FALLBACK"), ("endpoint", "https://example.invalid/beta", "ENDPOINT_NOT_AUTHORIZED"),
])
def test_no_downgrade_or_unauthorized_endpoint_or_retry(structured_run, key, value, error):
    spec, run, root = structured_run
    approval = approval_for(spec, run)
    approval[key] = value
    client = FakeStructured(run, R.NATIVE_ROLES[0])
    with pytest.raises(R.ContractError, match=error):
        H.run_role(run, R.NATIVE_ROLES[0], approval, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 0


@pytest.mark.parametrize("eps", ["0", "-0.44"])
def test_nonpositive_eps_needs_no_invented_hypotheses(structured_run, eps):
    spec, _, root = structured_run
    bundle = R.parse_response((R.ROOT / spec["data_manifest"]["path"]).read_bytes())
    cid = spec["comparison_scope"][0]
    bundle["financial_inputs"][cid]["eps"] = eps
    path = root / "negative-eps-source.json"
    R._write_new(path, bundle)
    spec = dict(spec, data_manifest={"path":str(path.relative_to(R.ROOT)), "sha256":R.file_hash(path)})
    run = root / "negative-eps-run"
    R.prepare(spec, run)
    finish_synthetic(run, "financial-analyst", approval_for(spec, run), root / "budget")
    results = H.fixed_financial_results(run, R.request(run, "financial-analyst"), spec)
    result = next(r for r in results if r["company_id"] == cid and r["operation"] == "three_scenario")
    assert result["result"]["status"] == "NOT_APPLICABLE" and result["result"]["eps"] == eps
