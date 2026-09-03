"""Adapt the frozen PIT P3 arm into a paid-Agent research scope.

This adapter does not calculate, repair, rerank, or replace P3.  It proves
that the selected P3 symbols are exactly the defensive labels already emitted
by the frozen sector tool, then packages only those rows for the Berkshire
research team.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping, Sequence, cast

import a_share_pit_smd_benchmark_ablation as pit
from a_share_top10_research import digest, require


SCHEMA = "BerkshireP3AgentScopePeriod.v1"
SCOPE_SCHEMA = "BerkshireP3AgentResearchScope.v1"
FINANCIAL_SLICE_SCHEMA = "BerkshireP3AgentFinancialSlice.v1"
P3_ARM = pit.PIT_D_ARM
SOURCE_DEFENSIVE_ARM = "D0_DEFENSIVE_ONLY"


def _mapping(value: Any, code: str) -> Mapping[str, Any]:
    require(isinstance(value, Mapping), code)
    return cast(Mapping[str, Any], value)


def _verified(value: Mapping[str, Any], hash_key: str, code: str) -> str:
    body = deepcopy(dict(value))
    supplied = body.pop(hash_key, None)
    require(supplied == digest(body), code)
    return cast(str, supplied)


def build_period(
    *,
    day: str,
    freeze_at: str,
    input_sha256: str,
    screen_output_sha256: str,
    financial_evidence: Mapping[str, Any],
    pit_scopes: Mapping[str, Any],
    candidate_selection: Mapping[str, Any],
) -> dict[str, Any]:
    """Return an immutable P3-only period without changing P3 membership."""
    scope_hash = _verified(
        pit_scopes, "output_sha256", "P3_AGENT_SOURCE_SCOPE_HASH_MISMATCH"
    )
    selection_hash = _verified(
        candidate_selection,
        "output_sha256",
        "P3_AGENT_CANDIDATE_SELECTION_HASH_MISMATCH",
    )
    require(
        len(day) == 8
        and day.isdigit()
        and pit_scopes.get("freeze_date") == day
        and candidate_selection.get("freeze_date") == day
        and pit_scopes.get("returns_loaded") is False
        and pit_scopes.get("model_calls_made") == 0
        and pit_scopes.get("agent_calls_made") == 0
        and candidate_selection.get("returns_loaded") is False
        and candidate_selection.get("model_calls_made") == 0
        and candidate_selection.get("agent_calls_made") == 0,
        "P3_AGENT_SOURCE_IDENTITY_INVALID",
    )
    scope_arms = {
        str(row.get("arm_id")): cast(Mapping[str, Any], row)
        for row in cast(Sequence[Any], pit_scopes.get("arms") or [])
        if isinstance(row, Mapping)
    }
    selected_arms = {
        str(row.get("arm_id")): cast(Mapping[str, Any], row)
        for row in cast(Sequence[Any], candidate_selection.get("arms") or [])
        if isinstance(row, Mapping)
    }
    require(
        SOURCE_DEFENSIVE_ARM in scope_arms and P3_ARM in selected_arms,
        "P3_AGENT_REQUIRED_ARM_MISSING",
    )
    source_arm = scope_arms[SOURCE_DEFENSIVE_ARM]
    p3_symbols = list(cast(Sequence[str], selected_arms[P3_ARM]["research_symbols"]))
    require(
        p3_symbols == sorted(set(p3_symbols))
        and p3_symbols
        == list(cast(Sequence[str], source_arm.get("research_symbols") or [])),
        "P3_AGENT_MEMBERSHIP_NOT_EXACT_DEFENSIVE_ARM",
    )
    company_by_symbol = {
        str(row.get("symbol")): cast(Mapping[str, Any], row)
        for row in cast(Sequence[Any], source_arm.get("companies") or [])
        if isinstance(row, Mapping)
    }
    require(set(p3_symbols) <= set(company_by_symbol), "P3_AGENT_COMPANY_ROWS_MISSING")
    p3_companies = [deepcopy(dict(company_by_symbol[symbol])) for symbol in p3_symbols]
    for company in p3_companies:
        require(
            company.get("research_disposition") == "RESEARCH"
            and "DEFENSIVE_LEADER" in (company.get("leader_labels") or []),
            "P3_AGENT_COMPANY_NOT_DEFENSIVE_RESEARCH",
        )

    records = {
        str(row.get("symbol")): cast(Mapping[str, Any], row)
        for row in cast(Sequence[Any], financial_evidence.get("records") or [])
        if isinstance(row, Mapping)
    }
    require(set(p3_symbols) <= set(records), "P3_AGENT_FINANCIAL_ROWS_MISSING")
    financial_body = {
        "schema_version": FINANCIAL_SLICE_SCHEMA,
        "freeze_at": freeze_at,
        "source_financial_evidence_sha256": digest(financial_evidence),
        "records": [deepcopy(dict(records[symbol])) for symbol in p3_symbols],
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
    }
    financial_slice = {**financial_body, "output_sha256": digest(financial_body)}

    baseline = _mapping(pit_scopes.get("baseline"), "P3_AGENT_BASELINE_REQUIRED")
    classification = deepcopy(
        dict(_mapping(baseline.get("classification"), "P3_AGENT_CLASSIFICATION_REQUIRED"))
    )
    p3_arm = {
        "arm_id": P3_ARM,
        "role": "USER_SELECTED_CURRENT_P3_UNCHANGED_PAID_AGENT_SCOPE",
        "companies": p3_companies,
        "research_symbols": p3_symbols,
        "research_scope_status": source_arm.get("research_scope_status"),
        "sector_state_counts": deepcopy(source_arm.get("sector_state_counts") or {}),
        "rank": None,
        "predicted_return": None,
    }
    scope_body = {
        "schema_version": SCOPE_SCHEMA,
        "posture": "CURRENT_P3_UNCHANGED_RESTRICTED_HISTORICAL_AGENT_SCOPE",
        "freeze_date": day,
        "classification": classification,
        "active_scope_arm": P3_ARM,
        "arm_order": [P3_ARM],
        "arms": [p3_arm],
        "coverage": deepcopy(pit_scopes["coverage"]),
        "market": deepcopy(pit_scopes["market"]),
        "sectors": deepcopy(pit_scopes["sectors"]),
        "active_research_symbols": p3_symbols,
        "active_scope_status": source_arm.get("research_scope_status"),
        "source_pit_scope_sha256": scope_hash,
        "source_candidate_selection_sha256": selection_hash,
        "p3_membership_changed": False,
        "known_methodology_limitations": [
            "P3_252_FORWARD_FILLS_NON_TRADING_SESSIONS_AND_DOES_NOT_REQUIRE_A_MINIMUM_ACTUAL_TRADED_DAY_COUNT",
            "STOCK_QFQ_PRICE_SERIES_IS_COMPARED_WITH_CSI300_PRICE_INDEX",
            "CSRC_MAJOR_CLASS_AND_MEDIAN_MEMBER_SECTOR_PROXY_IS_A_RESTRICTED_HISTORICAL_DIAGNOSTIC_NOT_THE_FORMAL_SW2021_INDEX_TARGET",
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
