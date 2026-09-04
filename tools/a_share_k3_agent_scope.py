"""Adapt a frozen K3 Top40 list into a paid-Agent research scope.

K3 only selects the research universe.  It does not change upstream Berkshire
quality eligibility, predict returns, call a model, or decide the final Top10.
The adapter exposes only normalized K3 evidence to the historical Agent path;
absolute prices and moving-average levels stay local.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping, Sequence, cast

import a_share_post_screen_selector_ablation as selector
from a_share_top10_research import digest, require


SCHEMA = "BerkshireK3AgentScopePeriod.v1"
SCOPE_SCHEMA = "BerkshireK3AgentResearchScope.v1"
FINANCIAL_SLICE_SCHEMA = "BerkshireK3AgentFinancialSlice.v1"
K3_ARM = selector.K3_ARM
N0_ARM = selector.N0_ARM

SAFE_PERCENTILES = (
    "industry_strength_percentile",
    "trend_percentile",
    "risk_adjusted_momentum_percentile",
    "dual_relative_strength_percentile",
    "setup_percentile",
)


def _verified(value: Mapping[str, Any], hash_key: str, code: str) -> str:
    body = deepcopy(dict(value))
    supplied = body.pop(hash_key, None)
    require(supplied == digest(body), code)
    return cast(str, supplied)


def _arm(value: Mapping[str, Any], arm_id: str, code: str) -> Mapping[str, Any]:
    matches = [
        row
        for row in cast(Sequence[Mapping[str, Any]], value.get("arms") or [])
        if row.get("arm_id") == arm_id
    ]
    require(len(matches) == 1, code)
    return matches[0]


def build_period(
    *,
    day: str,
    freeze_at: str,
    input_sha256: str,
    screen_output_sha256: str,
    financial_evidence: Mapping[str, Any],
    pit_scopes: Mapping[str, Any],
    candidate_selection: Mapping[str, Any],
    selector_result: Mapping[str, Any],
) -> dict[str, Any]:
    """Return an immutable K3 Top40 period without reranking or force-fill."""
    pit_hash = _verified(pit_scopes, "output_sha256", "K3_AGENT_PIT_SCOPE_HASH_MISMATCH")
    candidate_hash = _verified(
        candidate_selection,
        "output_sha256",
        "K3_AGENT_CANDIDATE_SELECTION_HASH_MISMATCH",
    )
    selector_hash = _verified(
        selector_result,
        "output_sha256",
        "K3_AGENT_SELECTOR_HASH_MISMATCH",
    )
    require(
        len(day) == 8
        and day.isdigit()
        and pit_scopes.get("freeze_date") == day
        and candidate_selection.get("freeze_date") == day
        and selector_result.get("freeze_date") == day
        and all(
            value.get("returns_loaded") is False
            and value.get("model_calls_made") == 0
            and value.get("agent_calls_made") == 0
            for value in (pit_scopes, candidate_selection, selector_result)
        ),
        "K3_AGENT_SOURCE_IDENTITY_INVALID",
    )

    pit_n0 = _arm(pit_scopes, N0_ARM, "K3_AGENT_PIT_N0_ARM_MISSING")
    selected_n0 = _arm(
        candidate_selection, N0_ARM, "K3_AGENT_CANDIDATE_N0_ARM_MISSING"
    )
    k3 = _arm(selector_result, K3_ARM, "K3_AGENT_SELECTOR_ARM_MISSING")
    n0_symbols = list(cast(Sequence[str], pit_n0["research_symbols"]))
    require(
        n0_symbols == sorted(set(n0_symbols))
        and n0_symbols
        == list(cast(Sequence[str], selected_n0["research_symbols"])),
        "K3_AGENT_NATIVE_MEMBERSHIP_DRIFT",
    )
    symbols = list(cast(Sequence[str], k3["top40_symbols"]))
    require(
        symbols == sorted(set(symbols))
        and 11 <= len(symbols) <= 40
        and set(symbols) <= set(n0_symbols)
        and int(k3["top40_count"]) == len(symbols)
        and int(k3["top40_target_count"]) == 40,
        "K3_AGENT_TOP40_MEMBERSHIP_INVALID",
    )

    ranking = {
        str(row["symbol"]): row
        for row in cast(Sequence[Mapping[str, Any]], k3["ranking"])
    }
    metrics = cast(Mapping[str, Mapping[str, Any]], selector_result["metrics_by_symbol"])
    company_by_symbol = {
        str(row.get("symbol")): row
        for row in cast(Sequence[Mapping[str, Any]], pit_n0.get("companies") or [])
    }
    require(
        set(symbols) <= set(company_by_symbol) <= set(n0_symbols)
        and set(symbols) <= set(ranking)
        and set(symbols) <= set(metrics),
        "K3_AGENT_COMPANY_OR_SELECTOR_ROWS_MISSING",
    )
    companies: list[dict[str, Any]] = []
    for symbol in symbols:
        company = deepcopy(dict(company_by_symbol[symbol]))
        ranked = ranking[symbol]
        metric = metrics[symbol]
        company["research_disposition"] = "RESEARCH"
        company["membership_reasons"] = [
            "UPSTREAM_QUALITY_ELIGIBLE",
            "K3_FIXED_TOP40_RANKED_RESEARCH_SCOPE",
        ]
        company["k3_selector_evidence"] = {
            "policy_id": selector_result["policy_id"],
            "rank": ranked["rank"],
            "stage": ranked["stage"],
            "strict_ready": ranked["strict_ready"],
            "common5_bottleneck": ranked["common5_bottleneck"],
            "common5_median": ranked["common5_median"],
            "percentiles": {key: metric[key] for key in SAFE_PERCENTILES},
            "interpretation": (
                "Frozen pre-outcome research-priority evidence; Top40 membership is "
                "not a buy signal and does not imply every member passed all stages."
            ),
        }
        companies.append(company)

    records = {
        str(row.get("symbol")): row
        for row in cast(Sequence[Mapping[str, Any]], financial_evidence.get("records") or [])
    }
    require(set(symbols) <= set(records), "K3_AGENT_FINANCIAL_ROWS_MISSING")
    financial_body = {
        "schema_version": FINANCIAL_SLICE_SCHEMA,
        "freeze_at": freeze_at,
        "source_financial_evidence_sha256": digest(financial_evidence),
        "records": [deepcopy(dict(records[symbol])) for symbol in symbols],
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
    }
    financial_slice = {**financial_body, "output_sha256": digest(financial_body)}

    k3_arm = {
        "arm_id": K3_ARM,
        "role": "FROZEN_K3_TOP40_PAID_AGENT_RESEARCH_SCOPE",
        "companies": companies,
        "research_symbols": symbols,
        "research_scope_status": "READY",
        "sector_state_counts": {
            state: sum(company.get("sector_state") == state for company in companies)
            for state in sorted({str(company.get("sector_state")) for company in companies})
        },
        "strict_ready_count": sum(
            company["k3_selector_evidence"]["strict_ready"] is True
            for company in companies
        ),
        "ordered_k3_ranking": [
            str(row["symbol"])
            for row in cast(Sequence[Mapping[str, Any]], k3["ranking"])
            if str(row["symbol"]) in set(symbols)
        ],
        "rank": None,
        "predicted_return": None,
    }
    scope_body = {
        "schema_version": SCOPE_SCHEMA,
        "posture": "FROZEN_K3_TOP40_RESTRICTED_HISTORICAL_AGENT_SCOPE",
        "freeze_date": day,
        "classification": deepcopy(
            cast(Mapping[str, Any], pit_scopes["baseline"])["classification"]
        ),
        "active_scope_arm": K3_ARM,
        "arm_order": [K3_ARM],
        "arms": [k3_arm],
        "coverage": deepcopy(pit_scopes["coverage"]),
        "market": deepcopy(pit_scopes["market"]),
        "sectors": deepcopy(pit_scopes["sectors"]),
        "active_research_symbols": symbols,
        "active_scope_status": "READY",
        "source_pit_scope_sha256": pit_hash,
        "source_candidate_selection_sha256": candidate_hash,
        "source_selector_sha256": selector_hash,
        "k3_membership_changed": False,
        "known_methodology_limitations": [
            "K3_REQUIRES_253_PRE_FREEZE_CLOSE_SESSIONS_AND_EXCLUDES_SHORTER_HISTORY",
            "K3_FIXED_TOP40_IS_A_RANKED_SCOPE_AND_NOT_ALL_MEMBERS_ARE_STRICT_READY",
            "STOCK_QFQ_PRICE_SERIES_IS_COMPARED_WITH_CSI300_PRICE_INDEX",
            "CSRC_MAJOR_CLASS_AND_MEDIAN_MEMBER_PROXY_IS_NOT_FORMAL_SW2021_PIT_INDEX_DATA",
        ],
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "formal_purchase_enabled": False,
    }
    scopes = {**scope_body, "output_sha256": digest(scope_body)}
    period_body = {
        "schema_version": SCHEMA,
        "date": day,
        "freeze_at": freeze_at,
        "candidate_input_sha256": input_sha256,
        "candidate_screen_sha256": screen_output_sha256,
        "scopes": scopes,
        "financial_evidence": financial_slice,
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "formal_purchase_enabled": False,
    }
    return {**period_body, "output_sha256": digest(period_body)}
