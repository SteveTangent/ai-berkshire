"""Fake HTTP transport only. No external model request or real credential."""
import copy
from decimal import Decimal
import io
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import a_share_top10_research as R
import a_share_flash_host as H
from test_a_share_top10_research import fixture, response


def test_leader_evidence_compaction_preserves_source_and_rejects_conflicts():
    fact = {"id":"C001.metric.FY0", "company_id":"C001", "kind":"NUMBER",
            "value":"12.34", "unit":"CNY", "status":"KNOWN"}
    card = dict(fact, display="rounded display", reporting_basis="annual FY0")
    original = copy.deepcopy(card)
    assert H.leader_evidence_view(card, {fact["id"]:fact}) == {
        "fact_id":fact["id"], "reporting_basis":"annual FY0"}
    assert card == original
    with pytest.raises(R.ContractError, match="LEADER_REPORT_SOURCE_CONFLICT"):
        H.leader_evidence_view(dict(card, value="99"), {fact["id"]:fact})


@pytest.mark.parametrize("as_text", [False, True])
def test_leader_tool_compaction_keeps_exact_assumptions_and_results(as_text):
    result = [{"growth_assumption":"0.08", "years":2, "target_price":"33.778944"}]
    tool = {"result":result, "operation":"three_scenario", "inputs_hash":"frozen",
            "calculation_record":"rounded console duplicate"}
    card = {"id":"C001.tool.scenario", "kind":"NATIVE_TOOL_RESULT",
            "value":json.dumps(result) if as_text else result, "source_tool_result":tool}
    original = copy.deepcopy(card)
    view = H.leader_evidence_view(card, {})
    assert view["source_tool_result"]["result"] == result
    assert view["source_tool_result"]["inputs_hash"] == "frozen"
    assert "calculation_record" not in view["source_tool_result"]
    assert view["value_from"] == "source_tool_result.result"
    assert card == original
    with pytest.raises(R.ContractError, match="LEADER_TOOL_RESULT_CONFLICT"):
        H.leader_evidence_view(dict(card, value={"incorrect":True}), {})


def test_historical_calculation_view_hides_absolute_prices_without_mutating_receipt():
    result = [{
        "company_id":"C001", "operation":"three_scenario",
        "result":{
            "price":"10.00", "target_price":"12.50",
            "price_change_pct":"25.0", "nested":{"last_close":"9.80"},
        },
    }]
    original = copy.deepcopy(result)
    view = H._calculation_view(result, hide_absolute_price=True)
    encoded = json.dumps(view, ensure_ascii=False)
    assert '"price"' not in encoded
    assert '"target_price"' not in encoded
    assert '"last_close"' not in encoded
    assert view[0]["result"]["price_change_pct"] == "25.0"
    assert result == original


def test_scenario_input_view_exposes_applicability_not_price_or_share_count():
    inputs = {
        "C001":{"price":"10", "shares":"100", "eps":"1",
                "eps_period":"FY0", "eps_basis":"annual"},
        "C002":{"price":"20", "shares":"200", "eps":"0",
                "eps_period":"FY0", "eps_basis":"annual"},
        "C003":{"price":"30", "shares":"300", "eps":None,
                "eps_period":None, "eps_basis":None},
    }
    view = H._scenario_input_view(inputs, ["C001", "C002", "C003"])
    assert [view[c]["pe_scenario_applicability"] for c in view] == [
        "APPLICABLE_POSITIVE_EPS",
        "NOT_APPLICABLE_NONPOSITIVE_EPS",
        "NOT_APPLICABLE_MISSING_EPS",
    ]
    assert all("price" not in row and "shares" not in row and "eps" not in row
               for row in view.values())


def auth(spec):
    return {"schema":"BerkshireFlashAuthorization.v1", "approved":True,"approved_by":"user",
            "model_id":H.MODEL,"endpoint":H.ENDPOINT,"freeze_times":[spec["freeze_at"]],
            "input_hashes":[R.digest(spec)],"max_requests":42,"max_input_tokens":1344000,
            "max_output_tokens":344064,"max_completion_tokens":8192,"max_prompt_tokens":128000,
            "max_tool_rounds":2,"max_cost_usd":"1.10","workers":1,"retries":0,"fallback":False}


@pytest.fixture
def real_contract():
    # A real-mode input contract, with explicitly fictional values and a fake
    # HTTP transport. Temporary source artifact is removed after the test.
    (R.ROOT/"local").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=R.ROOT/"local") as temporary:
        root=Path(temporary)
        spec=fixture()
        spec.update(schema=R.REAL_INPUT_SCHEMA,data_kind="REAL_SOURCE",model_id=H.MODEL,arm="WITH_ALPHA")
        mapping={"SYN_A":"C001","SYN_B":"C002","SYN_C":"C003"}
        spec["comparison_scope"]=list(mapping.values())
        for f in [*spec["public_facts"],*spec["alpha"]["facts"]]:
            f["company_id"]=mapping[f["company_id"]]
        spec["alpha"]["public_facts_hash"]=R.digest(spec["public_facts"])
        bundle={k:spec[k] for k in ("freeze_at","mode","comparison_scope","public_facts","alpha")}
        bundle.update(schema="BerkshireNativeDataBundle.v1",core_blockers=[])
        bundle["financial_inputs"] = {cid:{"price":"10","shares":"100","reported_market_cap":"1000",
            "eps":"1","bvps":"2","eps_period":"FY0","eps_basis":"synthetic annual EPS, not TTM"}
            for cid in mapping.values()}
        path=root/"source.json"
        R._write_new(path,bundle)
        spec["data_manifest"]={"path":str(path.relative_to(R.ROOT)),"sha256":R.file_hash(path)}
        run=root/"run"
        R.prepare(spec,run,output_contract=H.Output.SCHEMA)  # Explicit frozen-V2 regression fixture.
        yield spec,run,root


class Fake:
    def __init__(self,run,role,finish="stop"):
        self.calls=0
        self.run,self.role,self.finish=run,role,finish

    def open(self,request,timeout):
        self.calls+=1
        req=R.request(self.run,self.role)
        body=response(req)
        body["model_id"]=H.MODEL
        if self.role==R.LEAD:
            body["ranking"]=[{"company_id":"C003","status":"WAIT_FOR_CATALYST","reason":"Fictional contract fixture"}]
        envelope={"model":H.MODEL,"usage":{"prompt_tokens":100,"completion_tokens":100},
                  "choices":[{"finish_reason":self.finish,"message":{"role":"assistant","content":json.dumps(body,ensure_ascii=False)}}]}
        return io.BytesIO(json.dumps(envelope).encode())


def test_unapproved_request_stops_before_transport(real_contract):
    spec,run,root=real_contract
    approval=auth(spec)
    approval["approved"]=False
    client=Fake(run,R.NATIVE_ROLES[0])
    with pytest.raises(R.ContractError,match="USER_APPROVAL"):
        H.run_role(run,R.NATIVE_ROLES[0],approval,root/"budget","NOT_A_KEY",opener=client)
    assert client.calls==0


def test_budget_is_reserved_once_and_never_reset_for_next_role(tmp_path):
    a=auth({"freeze_at":"test"})
    a["max_requests"]=1
    H.reserve(tmp_path,a,"first",1000)
    with pytest.raises(R.ContractError,match="RETRY_FORBIDDEN"):
        H.reserve(tmp_path,a,"first",1000)
    with pytest.raises(R.ContractError,match="BUDGET_EXHAUSTED"):
        H.reserve(tmp_path,a,"second",1000)


def test_validator_fix_reuses_paid_raw_bytes_without_new_request(real_contract):
    spec,run,root=real_contract
    role=R.NATIVE_ROLES[0]
    client=Fake(run,role)
    with patch.object(R,"validate_response",side_effect=R.ContractError("INJECTED_VALIDATOR_DEFECT")):
        with pytest.raises(R.ContractError,match="INJECTED_VALIDATOR_DEFECT"):
            H.run_role(run,role,auth(spec),root/"budget","NOT_A_KEY",opener=client)
    assert (run/(role+".raw")).exists()
    before=R.file_hash(run/(role+".raw"))
    H.run_role(run,role,auth(spec),root/"budget","NOT_A_KEY",opener=client)
    assert client.calls==1 and R.file_hash(run/(role+".raw"))==before
    assert role in R.status(run)["completed"]


def test_valid_json_with_length_finish_cannot_become_complete(real_contract):
    spec,run,root=real_contract
    role=R.NATIVE_ROLES[0]
    client=Fake(run,role,finish="length")
    with pytest.raises(R.ContractError,match="NOT_FINISHED"):
        H.run_role(run,role,auth(spec),root/"budget","NOT_A_KEY",opener=client)
    audit=R.revalidate(run,role)
    assert not audit["valid"] and audit["error"]=="PROVIDER_OUTPUT_NOT_FINISHED"
    assert role not in R.status(run)["completed"]


def test_ambiguous_network_attempt_is_not_resent(real_contract):
    spec,run,root=real_contract
    role=R.NATIVE_ROLES[0]
    class Broken:
        calls=0
        def open(self,*args,**kwargs):
            self.calls+=1
            raise OSError("synthetic transport failure")
    client=Broken()
    with pytest.raises(R.ContractError,match="OSError"):
        H.run_role(run,role,auth(spec),root/"budget","NOT_A_KEY",opener=client)
    state=R.status(run)
    assert state["state"]=="PAUSED" and state["failed_or_revalidation_required"]==[role]
    assert state["provider_failures"][0]["error"]=="OSError"
    with pytest.raises(R.ContractError,match="AMBIGUOUS"):
        H.run_role(run,role,auth(spec),root/"budget","NOT_A_KEY",opener=client)
    assert client.calls==1


def test_declared_control_does_not_receive_quant(real_contract):
    spec,run,root=real_contract
    control=copy.deepcopy(spec)
    control["arm"]="NATIVE_FOUR"
    other=root/"control"
    R.prepare(control,other,output_contract=H.Output.SCHEMA)
    for role in R.NATIVE_ROLES:
        assert R.request(run,role)["request_hash"]==R.request(other,role)["request_hash"]
    assert R.QUANT not in json.loads((other/"requests.json").read_text())
    quant=R.request(run,R.QUANT)
    assert "old/current" in quant["alpha_definitions"]["ROC"]["interpretation"]
    assert "NOT CAPM" in quant["alpha_definitions"]["BETA"]["interpretation"]
    assert "alpha_definitions" not in R.request(other,R.NATIVE_ROLES[0])
    lead=R._make_request(spec,R.LEAD,R.identity(),reports={})
    assert lead["alpha_definitions"]==quant["alpha_definitions"]
    control_lead=R._make_request(control,R.LEAD,R.identity(),reports={})
    assert "alpha_definitions" not in control_lead


def test_failure_blocks_another_arm_before_any_new_request(real_contract):
    spec,run,root=real_contract
    control=copy.deepcopy(spec)
    control["arm"]="NATIVE_FOUR"
    other=root/"control"
    R.prepare(control,other,output_contract=H.Output.SCHEMA)
    approval=auth(spec)
    approval["input_hashes"].append(R.digest(control))
    role=R.NATIVE_ROLES[0]
    first=Fake(run,role,finish="length")
    with pytest.raises(R.ContractError,match="NOT_FINISHED"):
        H.run_role(run,role,approval,root/"budget","NOT_A_KEY",opener=first)
    second=Fake(other,role)
    with pytest.raises(R.ContractError,match="BATCH_PAUSED"):
        H.run_role(other,role,approval,root/"budget","NOT_A_KEY",opener=second)
    assert first.calls==1 and second.calls==0


def test_complete_fake_team_and_reuse_four_reports_without_new_fees(real_contract):
    spec,run,root=real_contract
    control=copy.deepcopy(spec)
    control["arm"]="NATIVE_FOUR"
    other=root/"control"
    R.prepare(control,other,output_contract=H.Output.SCHEMA)
    approval=auth(spec)
    approval["input_hashes"].append(R.digest(control))
    for role in (*R.RESEARCHERS,R.LEAD):
        H.run_role(run,role,approval,root/"budget","NOT_A_KEY",opener=Fake(run,role))
    assert R.status(run)["state"]=="REAL_REPORT_VALIDATED_NOT_PUBLISHED"
    for role in R.NATIVE_ROLES:
        H.reuse_native_role(run,other,role)
    assert R.status(other)["provider_calls"]==0
    H.run_role(other,R.LEAD,approval,root/"budget","NOT_A_KEY",opener=Fake(other,R.LEAD))
    assert R.status(other)["state"]=="REAL_REPORT_VALIDATED_NOT_PUBLISHED"
    assert R.status(run)["provider_calls"]+R.status(other)["provider_calls"]==7
    assert len(list((root/"budget").glob("*.json")))==7
    assert R.parse_response((run/(R.LEAD+".raw")).read_bytes())["ranking"][0]["company_id"]=="C003"
    assert R.parse_response((other/"leader-request.json").read_bytes())["reports"].keys()==set(R.NATIVE_ROLES)


def test_reuse_rejects_changed_input_or_leader(real_contract):
    spec,run,root=real_contract
    with pytest.raises(R.ContractError,match="ONLY_NATIVE"):
        H.reuse_native_role(run,root/"other",R.LEAD)


def test_local_validator_recovery_releases_shared_latch(real_contract):
    spec,run,root=real_contract
    role=R.NATIVE_ROLES[0]
    client=Fake(run,role)
    with patch.object(R,"validate_response",side_effect=R.ContractError("LOCAL_DEFECT")):
        with pytest.raises(R.ContractError,match="LOCAL_DEFECT"):
            H.run_role(run,role,auth(spec),root/"budget","NOT_A_KEY",opener=client)
    assert H._pending_pauses(root/"budget")
    H.run_role(run,role,auth(spec),root/"budget","NOT_A_KEY",opener=client)
    assert not H._pending_pauses(root/"budget") and client.calls==1


def test_exemption_review_does_not_block_research_but_is_required_to_rank(real_contract):
    spec,run,root=real_contract
    # Isolate the lead's semantic qualification contract from any real data.
    req=R.request(run,R.NATIVE_ROLES[0])
    req.update(role=R.LEAD,top_n=2,
        native_eligibility={"C001":{"status":"REVIEW_EXEMPT"},"C002":{"status":"PASS_STRICT"},"C003":{"status":"REJECT"}},
        pending_exemptions={"C001":[{"id":"B"}]})
    output=response(req)
    output["role"]=R.LEAD
    output["model_id"]=H.MODEL
    output["ranking"]=[{"company_id":"C001","status":"PRIORITY_RESEARCH","reason":"fixture"}]
    output["exemption_reviews"]=[{"company_id":"C001","decision":"NOT_CONFIRMED","evidence_fact_ids":[],"reason":"Missing proof"}]
    with pytest.raises(R.ContractError,match="ELIGIBILITY_NOT_CONFIRMED"):
        R.validate_response(output,req)
    output["ranking"]=[{"company_id":"C002","status":"PRIORITY_RESEARCH","reason":"fixture"}]
    R.validate_response(output,req)
    output["ranking"][0]["company_id"]="C003"
    with pytest.raises(R.ContractError,match="ELIGIBILITY_NOT_CONFIRMED"):
        R.validate_response(output,req)


def test_compact_fact_table_is_lossless_and_hides_exact_freeze(real_contract):
    spec,run,root=real_contract
    req=R.request(run,R.NATIVE_ROLES[0])
    view=json.loads(H.compact_prompt(req))
    rebuilt=[dict(zip(view["fact_columns"],row)) for row in view["facts"]]
    assert rebuilt==[{k:f[k] for k in view["fact_columns"]} for f in req["facts"]]
    assert spec["freeze_at"] not in view["freeze_at"]


def test_user_can_remove_dollar_ceiling_but_not_request_bounds(real_contract):
    spec,_,root=real_contract
    approval=auth(spec)
    approval["max_cost_usd"]=None
    with pytest.raises(R.ContractError,match="UNLIMITED_COST_NOT_AUTHORIZED"):
        H.validate_authorization(approval,spec)
    approval.update(cost_ceiling_removed_by_user=True,max_requests=1)
    H.validate_authorization(approval,spec)
    H.reserve(root/"budget",approval,"one",1000)
    with pytest.raises(R.ContractError,match="BATCH_BUDGET_EXHAUSTED"):
        H.reserve(root/"budget",approval,"two",1000)


def test_available_evidence_profile_is_visible_and_cannot_waive_core_errors(real_contract):
    spec,_,root=real_contract
    original=R.parse_response((R.ROOT/spec["data_manifest"]["path"]).read_bytes())
    original["mode"]="HISTORICAL_DISCLOSURE_RECONSTRUCTION"
    original["core_blockers"]=["NEWS_PROVIDER_DAILY_LIMIT","C001.FINANCIAL_SOURCE_CONFLICT"]
    original["evidence_policy"]={"profile":"USER_APPROVED_AVAILABLE_EVIDENCE_DIAGNOSTIC",
        "approved":True,"approved_by":"user","authorization_record":"test-only approval",
        "accepted_gaps":["NEWS_PROVIDER_DAILY_LIMIT"]}
    path=root/"restricted-source.json"
    R._write_new(path,original)
    restricted=copy.deepcopy(spec)
    restricted.update(mode=original["mode"],data_manifest={"path":str(path.relative_to(R.ROOT)),"sha256":R.file_hash(path)})
    run=root/"restricted"
    state=R.prepare(restricted,run,output_contract=H.Output.SCHEMA)
    assert state["state"]=="PAUSED_DATA_GAP"
    assert state["core_gaps"]==["C001.FINANCIAL_SOURCE_CONFLICT"]
    assert state["accepted_evidence_gaps"]==["NEWS_PROVIDER_DAILY_LIMIT"]
    assert R.request(run,R.NATIVE_ROLES[0])["evidence_policy"]["accepted_gaps"]==["NEWS_PROVIDER_DAILY_LIMIT"]
    original["evidence_policy"]["accepted_gaps"].append("C001.FINANCIAL_SOURCE_CONFLICT")
    with pytest.raises(R.ContractError,match="UNAPPROVED_EVIDENCE_OMISSION"):
        R.evidence_policy(original)


def test_real_incident_unlabeled_percentage_arrays_are_rejected_not_normalized(real_contract):
    spec,_,_=real_contract
    with pytest.raises(R.ContractError,match="TOOL_ARGUMENTS"):
        H.financial_check(spec,{"company_id":"C001","operation":"three_scenario",
            "growth":[5,10,15],"pe":[10,15,20],"years":3})
    definition=H.TOOLS[0]["function"]["parameters"]["properties"]
    assert "growth" not in definition and "pe" not in definition
    assert set(definition["scenarios"]["properties"])=={"bull","base","bear"}
    assert "0.05 means 5%" in H.SCENARIO_SCHEMA["properties"]["annual_growth_fraction"]["description"]


def test_named_scenarios_preserve_fraction_units_and_bull_base_bear_identity(real_contract):
    spec,_,_=real_contract
    bundle={"financial_inputs":{"C001":{"price":"10","eps":"1","shares":"100000000"}}}
    with patch.object(R,"parse_response",return_value=bundle):
        result=H.financial_check(spec,{"company_id":"C001","operation":"three_scenario","years":1,
            "scenarios":{"bear":{"annual_growth_fraction":-0.1,"target_pe":8},
                         "bull":{"annual_growth_fraction":0.15,"target_pe":20},
                         "base":{"annual_growth_fraction":0.05,"target_pe":15}}})["result"]
    assert [Decimal(r["target_price"]) for r in result]==[Decimal("23"),Decimal("15.75"),Decimal("7.2")]


def test_nonpositive_eps_is_not_applicable_not_missing_or_a_fabricated_pe(real_contract):
    spec,_,_=real_contract
    bundle={"financial_inputs":{"C001":{"price":"10","eps":"-1","shares":"100000000"}}}
    with patch.object(R,"parse_response",return_value=bundle):
        result=H.financial_check(spec,{"company_id":"C001","operation":"three_scenario","years":1,
            "scenarios":{name:{"annual_growth_fraction":0.05,"target_pe":10} for name in ("bull","base","bear")}})["result"]
    assert result["status"]=="NOT_APPLICABLE" and result["eps"]=="-1"


def recovery_fixture(spec,run,root):
    role=R.NATIVE_ROLES[0]
    req=R.request(run,role)
    old=auth(spec)
    old_path=root/"old-authorization.json"
    R._write_new(old_path,old)
    budget=root/"budget"
    H.reserve(budget,old,"old-first",100)
    reservation=H.reserve(budget,old,"f"*64,100)
    directory=run/"provider"/("f"*64)
    directory.mkdir(parents=True)
    R._write_new(directory/"attempt.json",{**reservation,"role":role,"round":1,"request_hash":req["request_hash"]})
    R._write_new(directory/"request.json",{"messages":[{"role":"user","content":H.compact_prompt(req)}]})
    message={"role":"assistant","content":None,"tool_calls":[{"id":"old-scenario","type":"function",
        "function":{"name":"financial_check","arguments":json.dumps({"company_id":"C001","operation":"three_scenario","growth":[5,10,15],"pe":[10,15,20],"years":3})}}]}
    R._write_new(directory/"response.raw",{"model":H.MODEL,"choices":[{"finish_reason":"tool_calls","message":message}]})
    R._write_new(directory/"failure.fixture.json",{"error":"ValueError","paused":True})
    H._mark_paused(budget,run,role,"f"*64,"ValueError")
    approval=copy.deepcopy(old)
    approval.update(continuation_of={"path":str(old_path.relative_to(R.ROOT)),"sha256":R.file_hash(old_path)},
        host_code_sha256=R.file_hash(H.__file__),max_requests=old["max_requests"]+2,
        max_input_tokens=old["max_input_tokens"]+2*old["max_prompt_tokens"],
        max_output_tokens=old["max_output_tokens"]+2*old["max_completion_tokens"],
        tool_contract_recovery={"approved":True,"approved_by":"user","max_new_requests":2,
            "run_dir":str(run.relative_to(R.ROOT)),"role":role,"failed_call_id":"f"*64,
            "request_hash":req["request_hash"],"source_files_sha256":{
                str(p.relative_to(run)):R.file_hash(p) for p in directory.iterdir() if p.name in ("request.json","attempt.json","response.raw")}})
    return approval,old,budget,role,directory


def test_approved_tool_continuation_preserves_old_requests_and_budget(real_contract):
    spec,run,root=real_contract
    approval,old,budget,role,directory=recovery_fixture(spec,run,root)
    client=Fake(run,role)
    before={p.name:R.file_hash(p) for p in directory.iterdir()}
    with pytest.raises(R.ContractError,match="EXPLICIT_NEW_REQUEST_AUTHORIZATION"):
        H.run_role(run,role,old,budget,"NOT_A_KEY",opener=client)
    assert client.calls==0
    H.run_role(run,role,approval,budget,"NOT_A_KEY",opener=client)
    assert client.calls==1 and len(list(budget.glob("*.json")))==3
    assert before=={p.name:R.file_hash(p) for p in directory.iterdir()}
    assert role in R.status(run)["completed"] and not H._pending_pauses(budget)
    context=R.parse_response(next((run/"recovery").glob("*/context.json")).read_bytes())
    clarification=json.loads(next(m["content"] for m in context["messages"] if m["role"]=="tool"))
    assert clarification["original_arguments"]["growth"]==[5,10,15]
    assert clarification["values_normalized"] is False
    resolution=R.parse_response(next((budget/"pauses").glob("*.resolved")).read_bytes())
    assert resolution["new_provider_requests"]==1
    assert resolution["resolution"]=="USER_AUTHORIZED_TOOL_CONTRACT_CONTINUATION"


def test_recovery_source_tamper_blocks_before_http(real_contract):
    spec,run,root=real_contract
    approval,_,budget,role,_=recovery_fixture(spec,run,root)
    key=next(iter(approval["tool_contract_recovery"]["source_files_sha256"]))
    approval["tool_contract_recovery"]["source_files_sha256"][key]="0"*64
    client=Fake(run,role)
    with pytest.raises(R.ContractError,match="RECOVERY_SOURCE_CHANGED"):
        H.run_role(run,role,approval,budget,"NOT_A_KEY",opener=client)
    assert client.calls==0


def test_recovery_cannot_change_dates_or_reset_existing_reservations(real_contract):
    spec,run,root=real_contract
    approval,_,budget,role,_=recovery_fixture(spec,run,root)
    approval["freeze_times"].append("2020-01-01T15:30:00+08:00")
    client=Fake(run,role)
    with pytest.raises(R.ContractError,match="CANNOT_CHANGE_BATCH_SCOPE"):
        H.run_role(run,role,approval,budget,"NOT_A_KEY",opener=client)
    assert client.calls==0 and len(list(budget.glob("*.json")))==2


def test_terminal_payload_closes_tools_and_requests_json_without_changing_context():
    messages=[{"role":"user","content":"Fictional frozen JSON contract"}]
    original=copy.deepcopy(messages)
    normal=H.provider_payload(messages,auth({"freeze_at":"fixture"}),final_round=False)
    final=H.provider_payload(messages,auth({"freeze_at":"fixture"}),final_round=True)
    assert "tool_choice" not in normal
    assert final["tool_choice"]=="none" and final["response_format"]=={"type":"json_object"}
    assert final["messages"][:-1]==messages==original
    assert "missing calculations" in final["messages"][-1]["content"]


def test_tool_loop_uses_last_authorized_call_for_report(real_contract):
    spec,run,root=real_contract
    role=R.NATIVE_ROLES[0]
    class ToolUntilClosed(Fake):
        def open(self,request,timeout):
            payload=json.loads(request.data)
            if payload.get("tool_choice")=="none":
                assert payload["response_format"]=={"type":"json_object"}
                return super().open(request,timeout)
            self.calls+=1
            call={"id":"tool-"+str(self.calls),"type":"function","function":{
                "name":"financial_check","arguments":json.dumps({"company_id":"C001","operation":"market_and_valuation"})}}
            return io.BytesIO(json.dumps({"model":H.MODEL,"usage":{"prompt_tokens":100,"completion_tokens":100},
                "choices":[{"finish_reason":"tool_calls","message":{"role":"assistant","content":None,"tool_calls":[call]}}]}).encode())
    client=ToolUntilClosed(run,role)
    H.run_role(run,role,auth(spec),root/"budget","NOT_A_KEY",opener=client)
    assert client.calls==3 and role in R.status(run)["completed"]
    assert len(list((root/"budget").glob("*.json")))==3


def test_provider_ignoring_terminal_control_still_pauses_without_retry(real_contract):
    spec,run,root=real_contract
    role=R.NATIVE_ROLES[0]
    approval=auth(spec)
    approval["max_tool_rounds"]=0
    class IgnoresControl:
        calls=0
        def open(self,request,timeout):
            self.calls+=1
            assert json.loads(request.data)["tool_choice"]=="none"
            return io.BytesIO(json.dumps({"model":H.MODEL,"usage":{"prompt_tokens":100,"completion_tokens":100},
                "choices":[{"finish_reason":"tool_calls","message":{"role":"assistant","content":"not final", "tool_calls":[{"id":"bad"}]}}]}).encode())
    client=IgnoresControl()
    with pytest.raises(R.ContractError,match="TOOL_ROUND_LIMIT"):
        H.run_role(run,role,approval,root/"budget","NOT_A_KEY",opener=client)
    assert client.calls==1 and role not in R.status(run)["completed"]
    assert list((run/"provider").glob("*/response.raw"))
    assert H._pending_pauses(root/"budget")


def test_historical_prompt_with_known_alias_is_blocked_before_transport(real_contract):
    spec,run,root=real_contract
    role=R.NATIVE_ROLES[0]
    bundle=R.parse_response((R.ROOT/spec["data_manifest"]["path"]).read_bytes())
    bundle["coverage_rows"]={"C001":{"symbol":"000002.SZ","name":"万科A"}}
    with patch.object(R,"parse_response",return_value=bundle):
        with pytest.raises(R.ContractError,match="KNOWN_ISSUER_IDENTITY"):
            H.check_prompt_identity(spec,"公司在年报中自称万科，不是万科A")
        H.check_prompt_identity(spec,"C001；EPS=0.000002元；收入600036元")


def test_historical_prompt_blocks_calendar_code_price_rank_and_future_fields(real_contract):
    spec,_,_=real_contract
    blocked = {
        "SECURITY_CODE": "000002.SZ",
        "CALENDAR_IDENTITY": "截至2024年研究",
        "FORBIDDEN_HISTORICAL_PROVIDER_FIELD": '{"last_close":12.34}',
        "FORBIDDEN_HISTORICAL_PROVIDER_FIELD_PRICE": '{"price":12.34}',
        "FORBIDDEN_HISTORICAL_PROVIDER_FIELD_TARGET": '{"target_price":15.00}',
        "FORBIDDEN_HISTORICAL_PROVIDER_FIELD_2": '{"future_return":0.5}',
    }
    for label, text in blocked.items():
        expected = "FORBIDDEN_HISTORICAL_PROVIDER_FIELD" if label.startswith("FORBIDDEN") else label
        with pytest.raises(R.ContractError, match=expected):
            H.check_prompt_identity(spec, text)


def test_real_historical_request_carries_residual_memory_boundary(real_contract):
    _,run,_=real_contract
    request=R.request(run,R.QUANT)
    mask=request["historical_mask_contract"]
    assert "mapping stays local" in mask["issuer_identity"]
    assert "pretraining cannot be frozen" in mask["residual_limit"]
    assert "future return or outcome" in mask["forbidden"]


def test_top10_overextension_requires_the_derived_evidence_card(real_contract):
    spec,_,_=real_contract
    req=R._make_request(spec,R.LEAD,R.identity(),reports={})
    risk_id="C003.alpha.overextension_regime"
    source=next(f for f in req["facts"] if f["company_id"]=="C003")
    risk={**source,"id":risk_id,"core":False,
        "unit":"structured cross-sectional overextension and regime evidence",
        "value":json.dumps({"trailing_return_60_scope_percentile":0.8,
                            "trailing_return_120_scope_percentile":0.6})}
    req["facts"].append(risk)
    req["request_hash"]=R.digest({k:v for k,v in req.items() if k!="request_hash"})
    body=response(req)
    body["model_id"]=H.MODEL
    body["ranking"]=[{"company_id":"C003","status":"WAIT_FOR_CATALYST","reason":"合成等待理由"}]
    assert req["ranking_risk_evidence_scope"] == "ALL_RANKED_COMPANIES"
    assert "最终Top10研究名单" in req["fork_extension"]
    with pytest.raises(R.ContractError,match="TOP10_OVEREXTENSION_EVIDENCE_REQUIRED"):
        R.validate_response(body,req)
    selected=next(c for c in body["companies"] if c["company_id"]=="C003")
    selected["claims"].append(risk_id)
    R.validate_response(body,req)


def display_auth(spec, root, snapshot=None):
    snapshot = snapshot or root / "display-source-snapshot.py"
    if not snapshot.exists():
        R._write_new(snapshot, Path(H.Output.__file__).read_bytes())
    approval = auth(spec)
    approval.update(authorization_record="Fictional explicit batch display approval; fake HTTP only",
        display_normalization={"policy":H.Output.NORMALIZATION_POLICY,
            "source_output_snapshot":str(snapshot.relative_to(R.ROOT)),
            "source_output_hash":R.file_hash(snapshot), "normalizer_hash":R.file_hash(H.Output.__file__)})
    return approval


class MissingRepeatedClaim(Fake):
    def open(self, request, timeout):
        envelope = json.loads(super().open(request, timeout).read())
        body = json.loads(envelope["choices"][0]["message"]["content"])
        first = body["companies"][0]
        first["analysis"] = "依据{{" + first["claims"][0] + "}}；原判断保持不变。"
        first["claims"] = []
        envelope["choices"][0]["message"]["content"] = json.dumps(body, ensure_ascii=False)
        return io.BytesIO(R.encoded(envelope))


def test_preapproved_display_contract_preserves_raw_and_shares_native_report(real_contract):
    spec, run, root = real_contract
    control = copy.deepcopy(spec)
    control["arm"] = "NATIVE_FOUR"
    other = root / "control"
    R.prepare(control, other, output_contract=H.Output.SCHEMA)
    approval = display_auth(spec, root)
    approval["input_hashes"].append(R.digest(control))
    role = R.NATIVE_ROLES[0]
    client = MissingRepeatedClaim(run, role)
    H.run_role(run, role, approval, root / "budget", "NOT_A_KEY", opener=client)
    raw = (run / (role + ".raw")).read_bytes()
    assert R.parse_response(raw)["companies"][0]["claims"] == []
    audit = R._last_audit(run, role)
    assert audit["valid"] and audit["normalization_changes"]
    assert audit["rendered_report"]["companies"][0]["claims"]
    H.reuse_native_role(run, other, role, auth=approval)
    assert client.calls == 1 and not H._pending_pauses(root / "budget")
    assert role in R.status(other)["completed"] and R.status(other)["provider_calls"] == 0
    assert (other / (role + ".raw")).read_bytes() == raw
    H.run_role(run, role, approval, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 1
    for remaining in (*R.NATIVE_ROLES[1:], R.QUANT, R.LEAD):
        H.run_role(run, remaining, approval, root / "budget", "NOT_A_KEY", opener=Fake(run, remaining))
    for remaining in R.NATIVE_ROLES[1:]:
        H.reuse_native_role(run, other, remaining, auth=approval)
    H.run_role(other, R.LEAD, approval, root / "budget", "NOT_A_KEY", opener=Fake(other, R.LEAD))
    assert R.status(run)["state"] == R.status(other)["state"] == "REAL_REPORT_VALIDATED_NOT_PUBLISHED"
    assert len(list((root / "budget").glob("*.json"))) == 7


@pytest.mark.parametrize("key,value,error", [
    ("policy", "unapproved-policy", "DISPLAY_BATCH_POLICY_CHANGED"),
    ("normalizer_hash", "wrong", "DISPLAY_BATCH_POLICY_CHANGED"),
    ("source_output_hash", "wrong", "DISPLAY_BATCH_SOURCE_CHANGED"),
    ("source_output_snapshot", "local/missing-snapshot.py", "DISPLAY_BATCH_SOURCE_CHANGED"),
])
def test_display_batch_tampering_stops_before_external_send(real_contract, key, value, error):
    spec, run, root = real_contract
    approval = display_auth(spec, root)
    approval["display_normalization"][key] = value
    client = Fake(run, R.NATIVE_ROLES[0])
    with pytest.raises(R.ContractError, match=error):
        H.run_role(run, R.NATIVE_ROLES[0], approval, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 0 and not (root / "budget").exists()


def test_only_explicit_display_revision_can_cross_saved_tool_version(real_contract):
    spec, _, root = real_contract
    snapshot = root / "fictional-old-display.py"
    R._write_new(snapshot, b"# fictional old display implementation\n")
    original_hash = R.file_hash
    def old_display_hash(path):
        return original_hash(snapshot) if Path(path).resolve() == Path(H.Output.__file__).resolve() else original_hash(path)
    run = root / "old-display-run"
    with patch.object(R, "file_hash", side_effect=old_display_hash):
        R.prepare(spec, run, output_contract=H.Output.SCHEMA)
    frozen_request = (run / "requests.json").read_bytes()
    role = R.NATIVE_ROLES[0]
    client = MissingRepeatedClaim(run, role)
    with pytest.raises(R.ContractError, match="NATIVE_TOOL_CHANGED_AFTER_FREEZE"):
        H.run_role(run, role, auth(spec), root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 0
    approval = display_auth(spec, root, snapshot)
    H.run_role(run, role, approval, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 1 and role in R.status(run)["completed"]
    assert (run / "requests.json").read_bytes() == frozen_request


def test_display_permission_does_not_allow_changed_economic_calculator(real_contract):
    spec, run, root = real_contract
    approval = display_auth(spec, root)
    original_hash = R.file_hash
    def changed_calculator_hash(path):
        return "changed" if Path(path).name == "financial_rigor.py" else original_hash(path)
    client = Fake(run, R.NATIVE_ROLES[0])
    with patch.object(R, "file_hash", side_effect=changed_calculator_hash):
        with pytest.raises(R.ContractError, match="NATIVE_TOOL_CHANGED_AFTER_FREEZE"):
            H.run_role(run, R.NATIVE_ROLES[0], approval, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 0


def test_preapproved_display_still_pauses_on_real_financial_error(real_contract):
    spec, run, root = real_contract
    approval = display_auth(spec, root)
    role = R.NATIVE_ROLES[0]
    class WrongAmount(Fake):
        def open(self, request, timeout):
            envelope = json.loads(super().open(request, timeout).read())
            body = json.loads(envelope["choices"][0]["message"]["content"])
            body["companies"][0]["analysis"] = "收入为271.5亿元。"
            envelope["choices"][0]["message"]["content"] = json.dumps(body, ensure_ascii=False)
            return io.BytesIO(R.encoded(envelope))
    client = WrongAmount(run, role)
    with pytest.raises(R.ContractError, match="FINANCIAL_LITERAL_REQUIRES_SOURCE_REFERENCE"):
        H.run_role(run, role, approval, root / "budget", "NOT_A_KEY", opener=client)
    assert client.calls == 1 and (run / (role + ".raw")).exists()
    assert H._pending_pauses(root / "budget") and role not in R.status(run)["completed"]
    other = Fake(run, R.NATIVE_ROLES[1])
    with pytest.raises(R.ContractError, match="BATCH_PAUSED"):
        H.run_role(run, R.NATIVE_ROLES[1], approval, root / "budget", "NOT_A_KEY", opener=other)
    assert other.calls == 0
