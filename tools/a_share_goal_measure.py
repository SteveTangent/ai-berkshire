"""Small outcome-file adapter; the existing native engine does all economics.

No model, network, scoring, reranking or ASV3 import. Read frozen lists first.
"""
import argparse
import json
from pathlib import Path

import a_share_candidate_event_study as E
import a_share_top10_research as R
import a_share_top10_return_test as T

EVIDENCE_ORDER = {
    "suspension_evidence": ("ts_code", "trade_date", "raw_row_sha256"),
    "missing_suspension_evidence": ("ts_code", "trade_date", "provider_response_sha256"),
    "corporate_action_evidence": ("ts_code", "ex_date", "raw_row_sha256"),
}


def save(path, value):
    if path.exists():
        R.require(R.parse_response(path.read_bytes()) == value, "MEASUREMENT_CHECKPOINT_CHANGED")
    else:
        R._write_new(path, value)


def assemble(run, symbols):
    R.require((run / "frozen-lists.json").is_file(), "FREEZE_ALL_LISTS_BEFORE_OUTCOMES")
    cfg = R.parse_response((run / "measurement-source.json").read_bytes())
    project = R.ROOT.parent.parent
    source_path = project / cfg["neutral_source"]["path"]
    source, source_sha = E._read_artifact(source_path)
    R.require(source_sha == cfg["neutral_source"]["file_sha256"], "NEUTRAL_SOURCE_CHANGED")
    R.require(source["input_sha256"] == E._canonical_sha256({k:v for k,v in source.items() if k != "input_sha256"})
              and source["lineage"]["asv3_strategy_used"] is False, "INVALID_NEUTRAL_SOURCE")
    protocol_path = project / cfg["source_policy"]["path"]
    R.require(R.file_hash(protocol_path) == cfg["source_policy"]["file_sha256"], "SOURCE_EVIDENCE_POLICY_CHANGED")
    old_policy = R.parse_response(protocol_path.read_bytes())
    for key, order in EVIDENCE_ORDER.items():
        all_facts = [f for s in source["securities"].values() for f in s.get(key, [])]
        all_facts.sort(key=lambda f: tuple(f[k] for k in order))
        if all_facts:
            R.require(E._canonical_sha256(all_facts) == old_policy["approved_"+key+"_sha256"], "PRIOR_EVIDENCE_APPROVAL_MISMATCH")
    securities = {s:source["securities"][s] for s in symbols if s in source["securities"]}
    receipts = []
    for receipt_path in sorted((run / cfg["supplement_directory"]).glob("*/receipt.json")):
        receipt = R.parse_response(receipt_path.read_bytes())
        task = R.parse_response((receipt_path.parent / "task.json").read_bytes())
        symbol, api = task["params"]["ts_code"], task["api_name"]
        if symbol not in symbols:
            continue
        raw_path = receipt_path.parent / "response.raw"
        R.require(receipt["status"] == "COLLECTED" and R.file_hash(raw_path) == receipt["response_sha256"], "SOURCE_RECEIPT_INVALID")
        body = R.parse_response(raw_path.read_bytes())["data"]
        rows = [dict(zip(body["fields"], values, strict=True)) for values in body["items"]]
        R.require(len(rows) == receipt["row_count"] and all(r["ts_code"] == symbol for r in rows), "SOURCE_ROWS_INVALID")
        block = securities.setdefault(symbol, {"query_coverage":{}})
        R.require(api not in block or block[api] == rows, "EXISTING_RAW_SOURCE_CANNOT_BE_REPLACED")
        block[api] = rows
        coverage = {"complete_query":True, "source_receipt_sha256":R.file_hash(receipt_path),
                    "response_sha256":receipt["response_sha256"]}
        if api == "dividend":
            coverage.update(all_provider_rows_retained=True, provider_query_completeness_attested=False)
        else:
            coverage.update({k:task["params"][k] for k in ("start_date", "end_date")})
        block["query_coverage"][api] = coverage
        receipts.append({"path":str(receipt_path.relative_to(R.ROOT)), "file_sha256":R.file_hash(receipt_path)})
    R.require(set(securities) == set(symbols), "SELECTED_SECURITY_DATA_MISSING")
    return {"calendar_sessions":source["calendar_sessions"], "benchmark_daily":source["benchmark_daily"],
            "securities":securities, "source_bindings":cfg, "new_source_receipts":receipts}, old_policy


def evidence_policy(outcomes, symbols, old_policy):
    policy = {k:old_policy[k] for k in ("cash_precision_policy", "non_implemented_dividend_policy") if k in old_policy}
    for key, order in EVIDENCE_ORDER.items():
        facts = [f for s in symbols for f in outcomes["securities"][s].get(key, [])]
        facts.sort(key=lambda f: tuple(f[k] for k in order))
        if facts:
            policy["approved_"+key+"_sha256"] = E._canonical_sha256(facts)
    return policy


def measure(run, tag="baseline-v1"):
    release = R.parse_response((run / "frozen-lists.json").read_bytes())
    R.require(len(release["lists"]) == 4, "FOUR_LISTS_REQUIRED")
    symbols = {c["symbol"] for item in release["lists"] for c in item["candidates"]}
    outcomes, old_policy = assemble(run, symbols)
    policies = {(item["as_of"],item["arm"]):evidence_policy(outcomes,[c["symbol"] for c in item["candidates"]],old_policy) for item in release["lists"]}
    save(run / (tag+".outcomes.json"), outcomes)
    save(run / (tag+".evidence-policies.json"), {"/".join(k):v for k,v in policies.items()})
    result = T.measure(release, outcomes, evidence_policies=policies)
    result["adapter_code_sha256"] = R.file_hash(__file__)
    save(run / (tag+".returns.json"), result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--output-tag", default="baseline-v1")
    args = parser.parse_args()
    result = measure(args.run_root.resolve(), args.output_tag)
    print(json.dumps({"status":result["status"],"rows":[{k:v for k,v in row.items() if k != "events"} for row in result["rows"]],
                      "blockers":[e["blocker"] for row in result["rows"] for e in row["events"] if e.get("blocker")]},ensure_ascii=False))
