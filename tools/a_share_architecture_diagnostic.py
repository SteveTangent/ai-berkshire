"""Development-only membership attribution and identical-slot capital control.

Runs inside the traceable Berkshire fork. Original research releases are never
changed or relabelled as deterministic selections. No strategy/model fallback.
"""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
import json
import statistics
from typing import Any

import a_share_batched_team_return as B
import a_share_candidate_event_study as E
import a_share_top10_research as R
import a_share_top10_return_test as T
import a_share_v3_return_validation as V


def partition(reference: list[str], selected: list[str]) -> dict[str, list[str]]:
    R.require(len(reference) == len(set(reference)) == 10
              and len(selected) == len(set(selected)) <= 10, "MEMBERSHIP_INVALID")
    return {"kept": [s for s in reference if s in selected],
            "removed": [s for s in reference if s not in selected],
            "added": [s for s in selected if s not in reference]}


def decompose(reference: list[str], selected: list[str], returns: dict[str, float]) -> dict[str, Any]:
    """Keep empty slots at zero; separately identify the published N-name mean."""
    groups = partition(reference, selected)
    R.require(set(reference + selected) <= set(returns), "EVENT_RETURN_MISSING")
    contribution = {k: sum(returns[s] for s in v) / 10 for k, v in groups.items()}
    base = sum(returns[s] for s in reference) / 10
    funded_slots = sum(returns[s] for s in selected) / 10
    company_mean = statistics.mean(returns[s] for s in selected) if selected else 0.0
    membership = contribution["added"] - contribution["removed"]
    normalization = company_mean - funded_slots
    R.require(abs((company_mean - base) - membership - normalization) < 1e-12,
              "ATTRIBUTION_DOES_NOT_RECONCILE")
    return {"groups": groups, "counts": {k: len(v) for k, v in groups.items()},
            "empty_slots": 10 - len(selected), "reference_return": base,
            "agent_company_mean": company_mean, "agent_ten_slot_return": funded_slots,
            "contributions": contribution, "membership_effect": membership,
            "normalization_effect": normalization, "published_mean_gap": company_mean - base}


def paired(values: list[float]) -> dict[str, Any]:
    R.require(len(values) >= 4 and all(__import__('math').isfinite(x) for x in values),
              "PAIRED_SAMPLE_INVALID")
    return {"count": len(values), "mean": statistics.mean(values),
            "median": statistics.median(values), "positive_dates": sum(x > 0 for x in values),
            "moving_block_95_ci_block3": V._block_ci(values, seed=20260905, repetitions=5000, block=3),
            "moving_block_95_ci_block6": V._block_ci(values, seed=20260905, repetitions=5000, block=6),
            "inference": "DESCRIPTIVE_DEVELOPMENT_SMALL_OVERLAPPING_SAMPLE_NOT_ALPHA_PROOF"}


def funded_day(day: str, freeze_at: str, selected: list[str], selection_sha: str,
               outcomes: dict[str, Any], capital: dict[str, Any]) -> list[dict[str, Any]]:
    """Use native execution directly; never forge a team-lead frozen release."""
    R.require(len(selected) == len(set(selected)) <= 10, "CAPITAL_SELECTION_INVALID")
    candidates = [{"symbol": s, "name": s, "candidate_rank": i + 1} for i, s in enumerate(selected)]
    payload = {"periods": [{"as_of": day, "freeze_at": freeze_at,
                            "candidate_output_sha256": selection_sha, "candidates": candidates}],
               "calendar_sessions": outcomes["calendar_sessions"],
               "benchmark_daily": outcomes["benchmark_daily"],
               "securities": {s: outcomes["securities"][s] for s in selected}}
    events = []
    if candidates:
        protocol = T.execution_protocol(capital, len(candidates))
        protocol["non_implemented_dividend_policy"] = capital["non_implemented_dividend_policy"]
        B.apply_outcome_evidence_protocol(protocol, payload, capital)
        events = E.run_study(payload, protocol)["events"]
    sessions = outcomes["calendar_sessions"]
    benchmark = E._index(outcomes["benchmark_daily"], "000300.SH", "benchmark_daily")
    result = []
    for horizon in capital["measurement_horizons_trading_days"]:
        sample = [e for e in events if e["horizon_sessions"] == horizon]
        index = sessions.index(day)
        entry, planned_exit = sessions[index + 1], sessions[index + horizon + 1]
        common_exit = max([planned_exit, *[e["actual_exit_date"] for e in sample if e.get("actual_exit_date")]])
        row = T.cohort_summary(sample, capital, benchmark_return=E._benchmark_return(
            benchmark, entry, common_exit), common_exit=common_exit)
        result.append({"date": day, "horizon": horizon, "entry": entry, "planned_exit": planned_exit, **row})
    return result


def lexical_flags(text: str) -> dict[str, bool]:
    """Transparent retrieval flags, NOT automated verification of financial prose."""
    return {"extension_language": any(x in text for x in ("过度延伸", "过热", "超涨", "追高", "涨幅过大")),
            "quality_language": any(x in text for x in ("四柱", "ROE", "财务质量", "现金流", "基本面")),
            "catalyst_language": any(x in text for x in ("催化", "政策", "复苏", "景气", "订单")),
            "uncertainty_language": any(x in text for x in ("假设", "缺失", "未知", "待核", "不确定", "未重建"))}


def research_rows(day: str, req: dict[str, Any], raw: dict[str, Any], identities: dict[str, Any],
                  reference: list[str], selected: list[str]) -> list[dict[str, Any]]:
    facts = {f["id"]: f for f in req["facts"]}
    bodies = {c["company_id"]: c for c in raw["companies"]}
    ranking = {c["company_id"]: c for c in raw["ranking"]}
    R.require(len(bodies) == 40 and set(bodies) == set(identities), "LEADER_COVERAGE_CHANGED")
    groups = partition(reference, selected)
    result = []
    for cid, identity in identities.items():
        symbol = identity["symbol"]
        values = {suffix: json.loads(facts[cid + suffix]["value"]) for suffix in
                  (".financial_quality", ".industry_context", ".alpha.price_volume", ".alpha.overextension_regime")}
        quality = values[".financial_quality"]
        alpha = values[".alpha.price_volume"]
        group = next((key for key, symbols in groups.items() if symbol in symbols), "neither")
        body = bodies[cid]
        text = json.dumps(body, ensure_ascii=False) + ranking.get(cid, {}).get("reason", "")
        result.append({"date": day, "symbol": symbol, "company_id": cid, "membership": group,
                       "k3_rank": alpha["k3_selector_evidence"]["rank"],
                       "quality": quality, "alpha": alpha,
                       "industry": values[".industry_context"],
                       "risk_features": values[".alpha.overextension_regime"],
                       "leader_company": body, "ranking": ranking.get(cid),
                       "lexical_flags": lexical_flags(text),
                       "fact_sources": {k: {f: facts[cid + k][f] for f in
                           ("id", "available_at", "source_hash", "source_url", "revision_id")}
                           for k in values}})
    return result
