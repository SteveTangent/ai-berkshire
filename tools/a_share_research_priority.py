#!/usr/bin/env python3
"""Deterministic research-priority funnel after the native A-share screen.

The native seven-rule quality screen remains the only eligibility screen. This
tool assigns eligible companies to A/B/C research-priority tiers and limits the
immediate full-research workload. It never reads prices, returns, Alpha factors,
model output, ASV3 state, or portfolio actions, and it never emits a buy list.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Mapping, Sequence
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import gzip
import json
from pathlib import Path
from statistics import median
import sys
from typing import Any

import a_share_pit_quality_screen as screen


POLICY_PATH = "config/a_share_research_priority_policy_v2.json"
LEGACY_POLICY_PATH = "config/a_share_research_priority_policy.json"
FINANCIAL_EVIDENCE_POLICY_PATH = "config/a_share_financial_evidence_policy.json"
POLICY_SCHEMA = "AshareResearchPriorityPolicy.v1"
FINANCIAL_EVIDENCE_POLICY_SCHEMA = "AshareFinancialEvidencePolicy.v1"
OUTPUT_SCHEMA = "AshareResearchPriorityFunnel.v1"
ELIGIBLE_STATUSES = ("PASS_STRICT", "REVIEW_EXEMPT")
PILLAR_STATES = ("WEAK", "ADEQUATE", "STRONG")
STATE_RANK = {state: index for index, state in enumerate(PILLAR_STATES)}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise screen.InputContractError(message)


def _number(value: Any, label: str) -> Decimal:
    _require(not isinstance(value, bool) and value is not None, f"missing numeric {label}")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise screen.InputContractError(f"invalid numeric {label}") from exc
    _require(parsed.is_finite(), f"non-finite numeric {label}")
    return parsed


def _load(path: Path) -> Any:
    opener = gzip.open(path, "rt", encoding="utf-8") if path.suffix == ".gz" else path.open("r", encoding="utf-8")
    with opener as handle:
        return json.load(handle)


def validate_policy(policy: Any) -> dict[str, Any]:
    _require(isinstance(policy, Mapping), "priority policy must be an object")
    expected = {
        "schema_version", "policy_id", "authorized_at", "authorization",
        "preferred_research_now_minimum", "research_now_maximum",
        "research_reserve_maximum", "absolute_research_maximum",
        "reserve_activation_minimum_comparable_scope",
        "recent_annual_years", "trend_annual_years", "minimum_years_for_a",
        "minimum_strong_pillars_for_a",
        "profitability", "cash_quality", "growth", "safety", "deterioration",
        "tier_logic", "capacity_order", "review_exempt_max_tier",
        "non_comparable_company_types", "fill_to_minimum", "sector_quota",
        "reserve_activation",
        "sector_adjustment", "valuation_gate", "alpha_gate",
        "return_based_tuning_allowed", "model_allowed", "formal_purchase_enabled",
    }
    _require(set(policy) == expected, "priority policy fields drifted")
    capacity_profiles = {
        "berkshire_research_priority_v1": (24, 24, 16),
        "berkshire_research_priority_v2": (20, 20, 20),
    }
    policy_id = policy.get("policy_id")
    _require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy_id in capacity_profiles
        and bool(policy["authorized_at"] and policy["authorization"])
        and policy["tier_logic"] == "nonlinear_pillar_cascade_no_weighted_sum"
        and policy["review_exempt_max_tier"] == "B"
        and policy["fill_to_minimum"] is False
        and policy["reserve_activation"] == "ONLY_IF_COMPLETED_FIVE_ROLE_COMPARABLE_SCOPE_BELOW_MINIMUM"
        and policy["sector_quota"] is None
        and policy["sector_adjustment"] == "DISABLED_UNTIL_AUDITED_PIT_INDUSTRY_CLASSIFICATION_EXISTS"
        and all(policy[field] is False for field in (
            "valuation_gate", "alpha_gate", "return_based_tuning_allowed",
            "model_allowed", "formal_purchase_enabled",
        )),
        "priority policy semantics drifted",
    )
    for field in ("preferred_research_now_minimum", "research_now_maximum", "research_reserve_maximum", "absolute_research_maximum", "reserve_activation_minimum_comparable_scope", "recent_annual_years", "trend_annual_years", "minimum_years_for_a", "minimum_strong_pillars_for_a"):
        _require(type(policy[field]) is int and policy[field] > 0, f"invalid {field}")
    _require(
        (
            policy["preferred_research_now_minimum"],
            policy["research_now_maximum"],
            policy["research_reserve_maximum"],
        ) == capacity_profiles[policy_id]
        and policy["research_now_maximum"] + policy["research_reserve_maximum"] == policy["absolute_research_maximum"] == 40
        and policy["reserve_activation_minimum_comparable_scope"] < policy["research_now_maximum"]
        and policy["trend_annual_years"] <= policy["recent_annual_years"]
        and policy["minimum_years_for_a"] <= policy["recent_annual_years"]
        and 1 <= policy["minimum_strong_pillars_for_a"] <= 4,
        "invalid priority capacity or history windows",
    )
    expected_capacity_order = [
        "strong_pillar_count_desc", "profitability_state_desc",
        "cash_quality_state_desc", "safety_state_desc", "growth_state_desc",
        "positive_fcf_ratio_desc", "latest_to_recent_median_roe_desc",
        "earnings_variability_asc", "symbol_asc",
    ]
    _require(policy["capacity_order"] == expected_capacity_order, "capacity order drifted")
    _require(policy["non_comparable_company_types"] == ["bank", "insurance"], "company-type applicability drifted")
    nested = {
        "profitability": {
            "strong_recent_median_roe_pct", "adequate_recent_median_roe_pct",
            "strong_latest_to_median_min", "adequate_latest_to_median_min",
        },
        "cash_quality": {
            "strong_positive_fcf_ratio", "adequate_positive_fcf_ratio",
            "strong_average_ocf_to_net_profit", "adequate_average_ocf_to_net_profit",
        },
        "growth": {
            "strong_min_improving_steps", "adequate_revenue_end_ratio",
            "adequate_profit_end_ratio",
        },
        "safety": {"strong_interest_coverage", "strong_max_adjusted_dilution_pct"},
        "deterioration": {
            "roe_to_recent_median_below", "profit_to_prior_below",
            "revenue_to_prior_below",
        },
    }
    for group, fields in nested.items():
        _require(isinstance(policy[group], Mapping) and set(policy[group]) == fields, f"invalid {group} policy")
    _require(type(policy["growth"]["strong_min_improving_steps"]) is int, "invalid growth step threshold")
    for group, fields in nested.items():
        for field in fields - ({"strong_min_improving_steps"} if group == "growth" else set()):
            _number(policy[group][field], f"{group}.{field}")
    return deepcopy(dict(policy))


def validate_financial_evidence_policy(policy: Any) -> dict[str, Any]:
    _require(isinstance(policy, Mapping), "financial evidence policy must be an object")
    expected = {
        "schema_version", "policy_id", "authorized_at", "authorization",
        "recent_annual_years", "trend_annual_years",
        "minimum_years_for_structural_evidence", "profitability", "cash_quality",
        "growth", "safety", "deterioration", "non_comparable_company_types",
        "alpha_gate", "return_based_tuning_allowed", "model_allowed",
        "formal_purchase_enabled",
    }
    _require(set(policy) == expected, "financial evidence policy fields drifted")
    _require(
        policy["schema_version"] == FINANCIAL_EVIDENCE_POLICY_SCHEMA
        and policy["policy_id"] == "berkshire_financial_evidence_v1"
        and bool(policy["authorized_at"] and policy["authorization"])
        and all(
            policy[field] is False
            for field in (
                "alpha_gate", "return_based_tuning_allowed", "model_allowed",
                "formal_purchase_enabled",
            )
        ),
        "financial evidence policy semantics drifted",
    )
    for field in (
        "recent_annual_years", "trend_annual_years",
        "minimum_years_for_structural_evidence",
    ):
        _require(type(policy[field]) is int and policy[field] > 0, f"invalid {field}")
    _require(
        policy["trend_annual_years"] <= policy["recent_annual_years"]
        and policy["minimum_years_for_structural_evidence"]
        <= policy["recent_annual_years"]
        and policy["non_comparable_company_types"] == ["bank", "insurance"],
        "financial evidence history or applicability drifted",
    )
    nested = {
        "profitability": {
            "strong_recent_median_roe_pct", "adequate_recent_median_roe_pct",
            "strong_latest_to_median_min", "adequate_latest_to_median_min",
        },
        "cash_quality": {
            "strong_positive_fcf_ratio", "adequate_positive_fcf_ratio",
            "strong_average_ocf_to_net_profit", "adequate_average_ocf_to_net_profit",
        },
        "growth": {
            "strong_min_improving_steps", "adequate_revenue_end_ratio",
            "adequate_profit_end_ratio",
        },
        "safety": {"strong_interest_coverage", "strong_max_adjusted_dilution_pct"},
        "deterioration": {
            "roe_to_recent_median_below", "profit_to_prior_below",
            "revenue_to_prior_below",
        },
    }
    for group, fields in nested.items():
        _require(
            isinstance(policy[group], Mapping) and set(policy[group]) == fields,
            f"invalid {group} financial evidence policy",
        )
    _require(
        type(policy["growth"]["strong_min_improving_steps"]) is int,
        "invalid growth step threshold",
    )
    for group, fields in nested.items():
        for field in fields - ({"strong_min_improving_steps"} if group == "growth" else set()):
            _number(policy[group][field], f"{group}.{field}")
    return deepcopy(dict(policy))


def _verify_frozen_pair(payload: Mapping[str, Any], result: Mapping[str, Any]) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    input_body = dict(payload)
    input_hash = input_body.pop("payload_sha256", None)
    _require(input_hash == screen.canonical_sha256(input_body), "input payload hash mismatch")
    result_body = dict(result)
    output_hash = result_body.pop("output_sha256", None)
    _require(output_hash == screen.canonical_sha256(result_body), "screen output hash mismatch")
    _require(
        result.get("schema_version") == screen.OUTPUT_SCHEMA
        and result.get("artifact_class") == "FORMAL"
        and result.get("data_attestation_status") == "PASSED"
        and result.get("eligible_for_phase4") is True
        and result.get("ranking_policy") == "none"
        and result.get("strategy_rank") is None,
        "priority funnel requires a formally attested, unranked native screen",
    )
    _require(
        result.get("input_sha256") == input_hash
        and result.get("freeze_at") == payload.get("freeze_at"),
        "input and screen identity/freeze mismatch",
    )
    companies = payload.get("companies")
    rows = result.get("results")
    if not isinstance(companies, list) or not all(isinstance(item, Mapping) for item in companies):
        raise screen.InputContractError("invalid company rows")
    if not isinstance(rows, list) or not all(isinstance(item, Mapping) for item in rows):
        raise screen.InputContractError("invalid screen rows")
    company_records = [item for item in companies if isinstance(item, Mapping)]
    screen_rows = [item for item in rows if isinstance(item, Mapping)]
    company_symbols = [item.get("symbol") for item in company_records]
    row_symbols = [item.get("symbol") for item in screen_rows]
    _require(
        len(company_symbols) == len(company_records) == len(set(company_symbols))
        and len(row_symbols) == len(screen_rows) == len(set(row_symbols))
        and set(company_symbols) == set(row_symbols),
        "input and screen company coverage mismatch",
    )
    return company_records, screen_rows


def _selected_values(company: Mapping[str, Any]) -> tuple[dict[str, dict[int, Decimal]], dict[tuple[str, int], str]]:
    grouped: defaultdict[tuple[str, int], list[Mapping[str, Any]]] = defaultdict(list)
    for fact in company.get("facts", []):
        _require(isinstance(fact, Mapping), "invalid fact record")
        period = str(fact.get("report_period") or "")
        _require(len(period) == 10 and period.endswith("-12-31"), "priority funnel accepts annual facts only")
        grouped[(str(fact.get("metric") or ""), int(period[:4]))].append(fact)
    values: defaultdict[str, dict[int, Decimal]] = defaultdict(dict)
    ids: dict[tuple[str, int], str] = {}
    for (metric, year), versions in grouped.items():
        latest = max(versions, key=lambda item: int(item.get("revision", 0)))
        if latest.get("validation_status") != "passed":
            continue
        values[metric][year] = _number(latest.get("value"), f"{company.get('symbol')}.{metric}.{year}")
        ids[(metric, year)] = str(latest.get("fact_id") or "")
        _require(bool(ids[(metric, year)]), "selected fact id is missing")
    return dict(values), ids


def _consecutive(values: Mapping[str, Mapping[int, Decimal]], metrics: Sequence[str], count: int, end_year: int) -> list[int] | None:
    years = list(range(end_year - count + 1, end_year + 1))
    return years if all(all(year in values.get(metric, {}) for year in years) for metric in metrics) else None


def _state(value: Decimal, strong: Decimal, adequate: Decimal) -> str:
    return "STRONG" if value >= strong else "ADEQUATE" if value >= adequate else "WEAK"


def _weaker_state(left: str, right: str) -> str:
    _require(left in STATE_RANK and right in STATE_RANK, "unknown pillar state")
    return left if STATE_RANK[left] <= STATE_RANK[right] else right


def _ratio(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    return numerator / denominator if denominator > 0 else None


def _variability(values: Sequence[Decimal]) -> Decimal:
    center = median(values)
    if center == 0:
        return Decimal("1E+999")
    return median([abs(value - center) for value in values]) / abs(center)


def _company_record(
    company: Mapping[str, Any],
    row: Mapping[str, Any],
    rules: Mapping[str, Any],
    *,
    capacity_tiers: bool = True,
) -> dict[str, Any]:
    symbol = str(row["symbol"])
    checks = {item["metric"]: item for item in row.get("checks", [])}
    _require(len(checks) == 7, f"{symbol}: native seven checks are incomplete")
    end_period = str(row.get("required_annual_period_at_freeze") or "")
    _require(len(end_period) == 10 and end_period.endswith("-12-31"), f"{symbol}: invalid annual anchor")
    end_year = int(end_period[:4])
    values, fact_ids = _selected_values(company)
    recent_count = rules["recent_annual_years"]
    trend_count = rules["trend_annual_years"]
    required = (
        "roe_pct", "revenue_cny", "net_profit_total_cny",
        "operating_cash_flow_cny", "capital_expenditure_cash_paid_cny",
    )
    recent_years = _consecutive(values, required, recent_count, end_year)
    trend_years = _consecutive(values, required, trend_count, end_year)
    reasons: list[str] = []
    source_ids: list[str] = []
    if trend_years is None:
        record = {
            "symbol": symbol, "name": row.get("name", ""),
            "native_status": row["status"],
            "pillar_states": None, "strong_pillar_count": 0,
            "severe_recent_deterioration": None,
            "reason_codes": ["INSUFFICIENT_CONSECUTIVE_ANNUAL_FACTS"],
            "metrics": {"required_annual_period_at_freeze": end_period},
            "source_fact_ids": [], "screen_record_sha256": screen.canonical_sha256(row),
        }
        if capacity_tiers:
            record.update(
                priority_tier_pre_capacity="C", priority_tier="C",
                research_disposition="DEFER_DATA_GAP", research_priority_rank=None,
            )
        return record
    analysis_years = recent_years or trend_years
    history_years = len(analysis_years)
    for metric in required:
        source_ids.extend(fact_ids[(metric, year)] for year in analysis_years)
    roes = [values["roe_pct"][year] for year in analysis_years]
    trend_roes = [values["roe_pct"][year] for year in trend_years]
    revenues = [values["revenue_cny"][year] for year in trend_years]
    profits = [values["net_profit_total_cny"][year] for year in trend_years]
    ocf = [values["operating_cash_flow_cny"][year] for year in analysis_years]
    capex = [values["capital_expenditure_cash_paid_cny"][year] for year in analysis_years]
    fcf = [cash - spending for cash, spending in zip(ocf, capex)]
    recent_median_roe = median(trend_roes)
    latest_to_median = _ratio(trend_roes[-1], recent_median_roe)
    profitability = "WEAK" if latest_to_median is None else _weaker_state(
        _state(
            recent_median_roe,
            _number(rules["profitability"]["strong_recent_median_roe_pct"], "strong roe"),
            _number(rules["profitability"]["adequate_recent_median_roe_pct"], "adequate roe"),
        ),
        _state(
            latest_to_median,
            _number(rules["profitability"]["strong_latest_to_median_min"], "strong roe persistence"),
            _number(rules["profitability"]["adequate_latest_to_median_min"], "adequate roe persistence"),
        ),
    )
    positive_fcf_ratio = Decimal(sum(value > 0 for value in fcf)) / Decimal(history_years)
    cash_conversion = _number(checks["five_year_average_ocf_to_net_profit"].get("value"), f"{symbol}.cash_conversion")
    cash_quality = _weaker_state(
        _state(
            positive_fcf_ratio,
            _number(rules["cash_quality"]["strong_positive_fcf_ratio"], "strong fcf ratio"),
            _number(rules["cash_quality"]["adequate_positive_fcf_ratio"], "adequate fcf ratio"),
        ),
        _state(
            cash_conversion,
            _number(rules["cash_quality"]["strong_average_ocf_to_net_profit"], "strong cash conversion"),
            _number(rules["cash_quality"]["adequate_average_ocf_to_net_profit"], "adequate cash conversion"),
        ),
    )
    improving_steps = sum(current > prior for series in (revenues, profits) for prior, current in zip(series, series[1:]))
    revenue_end_ratio = _ratio(revenues[-1], revenues[0])
    profit_end_ratio = _ratio(profits[-1], profits[0])
    if improving_steps >= rules["growth"]["strong_min_improving_steps"] and revenue_end_ratio is not None and profit_end_ratio is not None and revenue_end_ratio >= 1 and profit_end_ratio >= 1:
        growth = "STRONG"
    elif revenue_end_ratio is not None and profit_end_ratio is not None and revenue_end_ratio >= _number(rules["growth"]["adequate_revenue_end_ratio"], "adequate revenue") and profit_end_ratio >= _number(rules["growth"]["adequate_profit_end_ratio"], "adequate profit"):
        growth = "ADEQUATE"
    else:
        growth = "WEAK"
    interest = checks["interest_coverage"]
    interest_status = interest.get("status")
    interest_value = interest.get("value")
    dilution = _number(checks["five_year_adjusted_share_dilution"].get("value"), f"{symbol}.dilution")
    interest_strong = (
        interest_status == "N/A"
        or (interest_status == "PASS" and interest_value is None)
        or _number(interest_value, f"{symbol}.interest_coverage")
        >= _number(
            rules["safety"]["strong_interest_coverage"],
            "strong interest coverage",
        )
    )
    safety = "STRONG" if interest_strong and dilution <= _number(rules["safety"]["strong_max_adjusted_dilution_pct"], "strong dilution") else "ADEQUATE"
    profit_prior_ratio = _ratio(profits[-1], profits[-2])
    revenue_prior_ratio = _ratio(revenues[-1], revenues[-2])
    severe = bool(
        latest_to_median is not None
        and latest_to_median < _number(rules["deterioration"]["roe_to_recent_median_below"], "roe deterioration")
        and profit_prior_ratio is not None
        and profit_prior_ratio < _number(rules["deterioration"]["profit_to_prior_below"], "profit deterioration")
        and (
            revenue_prior_ratio is not None
            and revenue_prior_ratio < _number(rules["deterioration"]["revenue_to_prior_below"], "revenue deterioration")
            or fcf[-1] < 0
        )
    )
    pillars = {
        "profitability_durability": profitability,
        "cash_quality": cash_quality,
        "growth_consistency": growth,
        "financial_safety": safety,
    }
    strong_count = sum(state == "STRONG" for state in pillars.values())
    weak_count = sum(state == "WEAK" for state in pillars.values())
    company_type = str(company.get("security_master_record", {}).get("company_type") or "")
    comparable = company_type not in set(rules["non_comparable_company_types"])
    if not comparable:
        reasons.append("SPECIALIST_FINANCIAL_MODEL_REQUIRED")
    minimum_history_years = rules[
        "minimum_years_for_a"
        if capacity_tiers
        else "minimum_years_for_structural_evidence"
    ]
    if history_years < minimum_history_years:
        reasons.append(
            "SHORT_HISTORY_MAX_B"
            if capacity_tiers
            else "SHORT_HISTORY_STRUCTURAL_EVIDENCE_LIMITED"
        )
    if severe:
        reasons.append("SEVERE_RECENT_DETERIORATION")
    if row["status"] == "REVIEW_EXEMPT":
        reasons.append("NATIVE_EXEMPTION_REVIEW_REQUIRED")
    if any(state == "WEAK" for state in pillars.values()):
        reasons.extend(f"WEAK_{name.upper()}" for name, state in pillars.items() if state == "WEAK")
    record = {
        "symbol": symbol, "name": row.get("name", ""), "native_status": row["status"],
        "pillar_states": pillars,
        "strong_pillar_count": strong_count, "severe_recent_deterioration": severe,
        "reason_codes": sorted(set(reasons)),
        "metrics": {
            "required_annual_period_at_freeze": end_period,
            "analysis_years": analysis_years,
            "recent_median_roe_pct": str(recent_median_roe),
            "latest_to_recent_median_roe": None if latest_to_median is None else str(latest_to_median),
            "positive_fcf_ratio": str(positive_fcf_ratio),
            "average_ocf_to_net_profit": str(cash_conversion),
            "growth_improving_steps": improving_steps,
            "revenue_end_ratio": None if revenue_end_ratio is None else str(revenue_end_ratio),
            "profit_end_ratio": None if profit_end_ratio is None else str(profit_end_ratio),
            "earnings_variability": str(_variability([values["net_profit_total_cny"][year] for year in analysis_years])),
            "company_type": company_type,
        },
        "source_fact_ids": sorted(set(source_ids)),
        "screen_record_sha256": screen.canonical_sha256(row),
    }
    if capacity_tiers:
        a_eligible = bool(
            row["status"] == "PASS_STRICT"
            and comparable
            and history_years >= minimum_history_years
            and not severe
            and profitability != "WEAK"
            and cash_quality != "WEAK"
            and weak_count <= 1
            and strong_count >= rules["minimum_strong_pillars_for_a"]
        )
        tier = "A" if a_eligible else "C" if severe or weak_count >= 2 else "B"
        record.update(
            priority_tier_pre_capacity=tier, priority_tier=tier,
            research_disposition="UNASSIGNED", research_priority_rank=None,
        )
    return record


def _priority_key(record: Mapping[str, Any]) -> tuple[Any, ...]:
    pillars = record["pillar_states"]
    metrics = record["metrics"]
    variability = _number(metrics["earnings_variability"], "earnings variability")
    return (
        -record["strong_pillar_count"],
        -STATE_RANK[pillars["profitability_durability"]],
        -STATE_RANK[pillars["cash_quality"]],
        -STATE_RANK[pillars["financial_safety"]],
        -STATE_RANK[pillars["growth_consistency"]],
        -_number(metrics["positive_fcf_ratio"], "positive fcf ratio"),
        -_number(metrics["latest_to_recent_median_roe"], "latest roe persistence"),
        variability,
        record["symbol"],
    )


def build_financial_evidence(
    payload: Mapping[str, Any],
    screen_result: Mapping[str, Any],
    policy: Mapping[str, Any],
) -> dict[str, Any]:
    """Return the per-company financial evidence before any capacity ordering."""
    capacity_tiers = policy.get("schema_version") != FINANCIAL_EVIDENCE_POLICY_SCHEMA
    rules = (
        validate_policy(policy)
        if capacity_tiers
        else validate_financial_evidence_policy(policy)
    )
    companies, rows = _verify_frozen_pair(payload, screen_result)
    companies_by_symbol = {str(item["symbol"]): item for item in companies}
    eligible_rows = [row for row in rows if row.get("status") in ELIGIBLE_STATUSES]
    records = [
        _company_record(
            companies_by_symbol[str(row["symbol"])], row, rules,
            capacity_tiers=capacity_tiers,
        )
        for row in eligible_rows
    ]
    return {
        "policy": rules,
        "evidence_mode": (
            "LEGACY_CAPACITY_COMPATIBLE"
            if capacity_tiers
            else "CAPACITY_NEUTRAL_FOUR_PILLAR_EVIDENCE"
        ),
        "freeze_at": screen_result["freeze_at"],
        "input_sha256": screen_result["input_sha256"],
        "screen_output_sha256": screen_result["output_sha256"],
        "records": records,
    }


def build_funnel(payload: Mapping[str, Any], screen_result: Mapping[str, Any], policy: Mapping[str, Any]) -> dict[str, Any]:
    """Build a no-return, no-model research workload from a frozen screen pair."""
    evidence = build_financial_evidence(payload, screen_result, policy)
    rules = evidence["policy"]
    records = evidence["records"]
    a_records = sorted((record for record in records if record["priority_tier_pre_capacity"] == "A"), key=_priority_key)
    cap = rules["research_now_maximum"]
    absolute_cap = rules["absolute_research_maximum"]
    for rank, record in enumerate(a_records, 1):
        record["research_priority_rank"] = rank
        if rank <= cap:
            record["priority_tier"] = "A"
            record["research_disposition"] = "RESEARCH_NOW"
        elif rank <= absolute_cap:
            record["priority_tier"] = "B"
            record["research_disposition"] = "RESERVE_NEXT"
            record["reason_codes"] = sorted(set([*record["reason_codes"], "DETERMINISTIC_RESEARCH_RESERVE"]))
        else:
            record["priority_tier"] = "B"
            record["research_disposition"] = "WAITLIST_CAPACITY"
            record["reason_codes"] = sorted(set([*record["reason_codes"], "A_PATTERN_CAPACITY_OVERFLOW"]))
    for record in records:
        if record["priority_tier"] == "B" and record["research_disposition"] == "UNASSIGNED":
            record["research_disposition"] = "WAITLIST_REVIEW"
        elif record["priority_tier"] == "C" and record["research_disposition"] == "UNASSIGNED":
            record["research_disposition"] = "DEFER_LOW_PRIORITY"
    records.sort(key=lambda item: (
        {"RESEARCH_NOW": 0, "RESERVE_NEXT": 1, "WAITLIST_CAPACITY": 2, "WAITLIST_REVIEW": 3, "DEFER_LOW_PRIORITY": 4, "DEFER_DATA_GAP": 5}[item["research_disposition"]],
        item["research_priority_rank"] or 10**9,
        item["symbol"],
    ))
    tier_counts = {tier: sum(record["priority_tier"] == tier for record in records) for tier in ("A", "B", "C")}
    pre_capacity_counts = {tier: sum(record["priority_tier_pre_capacity"] == tier for record in records) for tier in ("A", "B", "C")}
    dispositions = {name: sum(record["research_disposition"] == name for record in records) for name in (
        "RESEARCH_NOW", "RESERVE_NEXT", "WAITLIST_CAPACITY", "WAITLIST_REVIEW", "DEFER_LOW_PRIORITY", "DEFER_DATA_GAP",
    )}
    result = {
        "schema_version": OUTPUT_SCHEMA,
        "artifact_class": "TEST_ONLY",
        "posture": "RESEARCH_CAPACITY_TRIAGE_NOT_INVESTMENT_RECOMMENDATION",
        "candidate_owner": "approved_ai_berkshire_fork",
        "freeze_at": screen_result["freeze_at"],
        "input_sha256": screen_result["input_sha256"],
        "screen_output_sha256": screen_result["output_sha256"],
        "policy": rules,
        "policy_sha256": screen.canonical_sha256(rules),
        "native_screen_unchanged": True,
        "native_eligible_count": len(records),
        "priority_tier_counts": tier_counts,
        "pre_capacity_pattern_counts": pre_capacity_counts,
        "research_disposition_counts": dispositions,
        "research_now_below_preferred_minimum": dispositions["RESEARCH_NOW"] < rules["preferred_research_now_minimum"],
        "sector_adjustment_status": rules["sector_adjustment"],
        "records": records,
        "research_now_symbols": [record["symbol"] for record in records if record["research_disposition"] == "RESEARCH_NOW"],
        "reserve_symbols": [record["symbol"] for record in records if record["research_disposition"] == "RESERVE_NEXT"],
        "model_calls_made": 0,
        "returns_loaded": False,
        "alpha_factors_loaded": False,
        "formal_purchase_enabled": False,
    }
    result["output_sha256"] = screen.canonical_sha256(result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--screen", required=True, type=Path)
    parser.add_argument("--policy", default=POLICY_PATH, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        _require(not args.output.exists(), "output already exists; refusing overwrite")
        result = build_funnel(_load(args.input), _load(args.screen), _load(args.policy))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        screen._write_json(args.output, result)
    except (OSError, json.JSONDecodeError, screen.InputContractError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({
        "status": "completed", "freeze_at": result["freeze_at"],
        "native_eligible_count": result["native_eligible_count"],
        "priority_tier_counts": result["priority_tier_counts"],
        "research_disposition_counts": result["research_disposition_counts"],
        "output_sha256": result["output_sha256"], "output": str(args.output),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
