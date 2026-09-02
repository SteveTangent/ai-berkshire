"""Two registered, read-only selection diagnostics; never replace the main result.

D1 leaves WAIT slots as cash. D2 measures the original ranks 6--10 independently.
No model calls, local ranking, altered costs, or redistribution of unused slots.
"""
import argparse
from decimal import Decimal, localcontext
from pathlib import Path

import a_share_candidate_event_study as E
import a_share_goal_measure as M
import a_share_top10_research as R
import a_share_top10_return_test as T


def later_candidates(item):
    run = R.ROOT / item["run_directory"]
    _, spec, _ = R._load(run)
    R.require(R.digest(spec) == item["input_sha256"], "FROZEN_INPUT_CHANGED")
    R.require(R.file_hash(run / (R.LEAD + ".raw")) == item["leader_raw_sha256"], "FROZEN_LEADER_CHANGED")
    bundle = R.parse_response((R.ROOT / spec["data_manifest"]["path"]).read_bytes())
    candidates, original_ranks = [], []
    for original_rank, row in enumerate(item["ranking"][5:10], 6):
        identity = bundle["coverage_rows"][row["company_id"]]
        candidates.append({"symbol": identity["symbol"], "name": identity["name"],
                           "candidate_rank": len(candidates) + 1})
        original_ranks.append({"symbol": identity["symbol"], "original_rank": original_rank,
                               "research_status": row["status"]})
    return candidates, original_ranks


def wait_cash_rows(release, baseline):
    rows = []
    for row in baseline["rows"]:
        item = next(x for x in release["lists"] if (x["as_of"], x["arm"]) == (row["date"], row["arm"]))
        kept = {c["symbol"] for c, rank in zip(item["candidates"], item["ranking"][:5], strict=True)
                if rank["status"] != "WAIT_FOR_CATALYST"}
        events = [e for e in row["events"] if e["symbol"] in kept]
        summary = T.cohort_summary(events, release["capital"],
            benchmark_return=Decimal(row["benchmark_return"]), common_exit=row["common_liquidation_date"])
        rows.append({k: row[k] for k in ("date", "arm", "horizon", "entry", "planned_exit")} | summary)
    return rows


def run_diagnostics(run):
    release = R.parse_response((run / "frozen-lists.json").read_bytes())
    baseline = R.parse_response((run / "baseline-v1.returns.json").read_bytes())
    R.require(baseline["status"] == "COMPLETE" and baseline["list_release_sha256"] == R.digest(release),
              "MAIN_RESULT_MUST_BE_COMPLETE_AND_UNCHANGED")
    selections = {(i["as_of"], i["arm"]): later_candidates(i) for i in release["lists"]}
    symbols = {c["symbol"] for candidates, _ in selections.values() for c in candidates}
    outcomes, parent_policy = M.assemble(run, symbols)
    M.save(run / "diagnostic-v1.outcomes.json", outcomes)
    groups = {}
    for item in release["lists"]:
        key = (item["as_of"], item["arm"])
        candidates, _ = selections[key]
        payload = {"periods": [{"as_of": item["as_of"], "freeze_at": item["freeze_at"],
                    "candidate_output_sha256": item["leader_raw_sha256"], "candidates": candidates}],
            "calendar_sessions": outcomes["calendar_sessions"], "benchmark_daily": outcomes["benchmark_daily"],
            "securities": {c["symbol"]: outcomes["securities"][c["symbol"]] for c in candidates}}
        rules = T.execution_protocol(release["capital"], len(candidates))
        rules.update(M.evidence_policy(outcomes, [c["symbol"] for c in candidates], parent_policy))
        groups[key] = E.run_study(payload, rules)["events"] if candidates else []
    index = E._index(outcomes["benchmark_daily"], "000300.SH", "benchmark_daily")
    rows = []
    with localcontext() as context:
        context.prec = 34
        for day in release["capital"]["freeze_dates"]:
            for horizon in release["capital"]["measurement_horizons_trading_days"]:
                anchor = next(r for r in baseline["rows"] if r["date"] == day and r["horizon"] == horizon)
                events_by_arm = {arm: [e for e in groups[(day, arm)] if e["horizon_sessions"] == horizon]
                                 for arm in T.ARMS}
                common = max([anchor["planned_exit"], *[e["actual_exit_date"] for es in events_by_arm.values()
                                                       for e in es if e.get("actual_exit_date")]])
                benchmark_return = E._benchmark_return(index, anchor["entry"], common)
                for arm, events in events_by_arm.items():
                    summary = T.cohort_summary(events, release["capital"],
                        benchmark_return=benchmark_return, common_exit=common)
                    rows.append({"date": day, "arm": arm, "horizon": horizon, "entry": anchor["entry"],
                        "planned_exit": anchor["planned_exit"], **summary,
                        "original_ranks": selections[(day, arm)][1],
                        "liquidation_date_matches_main": common == anchor["common_liquidation_date"]})
        wait_rows = wait_cash_rows(release, baseline)
    result = {"schema": "BerkshireTop10RegisteredDiagnostics.v1", "development_diagnostic_not_alpha_proof": True,
        "main_result_sha256": R.file_hash(run / "baseline-v1.returns.json"),
        "list_release_sha256": R.digest(release), "diagnostic_code_sha256": R.file_hash(__file__),
        "outcome_sha256": R.digest(outcomes), "model_calls": 0, "capital": release["capital"],
        "selection_overrides_apply_only_to_diagnostics": {"D1": "first-five WAIT slots cash; no refill",
            "D2": "original ranks 6 through 10, fixed five-slot account; no redistribution"},
        "D1_wait_cash": wait_rows, "D2_original_ranks_6_to_10": rows}
    M.save(run / "diagnostic-v1.returns.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", required=True, type=Path)
    result = run_diagnostics(parser.parse_args().run_root.resolve())
    for label in ("D1_wait_cash", "D2_original_ranks_6_to_10"):
        for row in result[label]:
            print(label, row["date"], row["arm"], row["horizon"], row["status"], row.get("net_return"))
