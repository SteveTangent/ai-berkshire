"""Finite annual-recency research on all eligible upstream Berkshire companies.

No downloads, model calls, trading, or formal-release wrapper live here. The pure
build_features entry expects screen.validate_input's validated representation;
validate_and_build_features is the raw-input boundary. Every pure artifact stays
TEST_ONLY until a separate release binds the code, policy, and source artifacts.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from pathlib import Path
from statistics import median
from typing import Any

import a_share_pit_quality_screen as screen
import a_share_pit_top30 as baseline


TOOL_PATH = "tools/a_share_pit_recency.py"
POLICY_PATH = "config/a_share_pit_recency_policy.json"
POLICY_SCHEMA = "AsharePITRecencyPolicy.v1"
FEATURE_SCHEMA = "AsharePITRecencyFeatures.v1"
OUTPUT_SCHEMA = "AsharePITRecencyCandidates.v1"
ARM_METHODS = {
    "ORIGINAL": "original", "MEAN5": "mean",
    "EWMA5_H1": "ewma", "EWMA5_H2": "ewma", "EWMA5_H3": "ewma",
    "MEDIAN5": "median", "LATEST1": "latest", "ANNUAL_REVIEW": "annual_review",
}
ARM_IDS = tuple(ARM_METHODS)
_require = baseline._require
_number = baseline._number


def validate_policy(policy: Any) -> dict[str, Any]:
    """Parameters are explicit inputs; changing them requires a new release."""
    _require(isinstance(policy, Mapping), "recency policy must be an object")
    expected = {
        "schema_version", "policy_id", "authorized_at", "authorization",
        "maximum_candidates", "eligible_status_priority", "recent_annual_years",
        "decimal_precision", "decimal_rounding", "baseline_numeric_precision",
        "alternative_numeric_precision", "secondary_ties", "annual_review_rule",
        "selection_method", "arms", "fill_from_reject_or_unknown", "sector_quota",
        "return_based_tuning_allowed", "model_allowed", "formal_purchase_enabled",
    }
    _require(set(policy) == expected, "recency policy fields drifted")
    _require(
        policy["schema_version"] == POLICY_SCHEMA
        and bool(policy["policy_id"] and policy["authorized_at"] and policy["authorization"])
        and policy["eligible_status_priority"] == list(baseline.STATUS_PRIORITY)
        and policy["decimal_rounding"] == "ROUND_HALF_EVEN"
        and policy["baseline_numeric_precision"] == "upstream_screen_six_decimal_display"
        and policy["alternative_numeric_precision"] == "unrounded_decimal"
        and policy["secondary_ties"] == "original_cash_desc_dilution_asc_symbol_asc"
        and policy["annual_review_rule"]
        == "latest_roe_below_recent_median_and_latest_total_net_profit_below_previous"
        and policy["selection_method"] == "status_then_arm_statistic_lexicographic_no_blending"
        and policy["sector_quota"] is None
        and all(policy[key] is False for key in (
            "fill_from_reject_or_unknown", "return_based_tuning_allowed",
            "model_allowed", "formal_purchase_enabled",
        )),
        "recency policy semantics drifted",
    )
    for field, lower, upper in (
        ("maximum_candidates", 1, 30), ("recent_annual_years", 2, 10),
        ("decimal_precision", 28, 100),
    ):
        value = policy[field]
        _require(type(value) is int and lower <= value <= upper, f"invalid {field}")
    arms = policy["arms"]
    _require(isinstance(arms, list) and len(arms) == len(ARM_IDS), "all eight arms are required")
    _require(
        all(isinstance(arm, Mapping) for arm in arms)
        and [arm.get("arm_id") for arm in arms] == list(ARM_IDS),
        "recency arm identities/order drifted",
    )
    for arm in arms:
        method = ARM_METHODS[arm["arm_id"]]
        fields = {"arm_id", "method"} | ({"half_life_years"} if method == "ewma" else set())
        _require(set(arm) == fields and arm["method"] == method, "recency arm method drifted")
        if method == "ewma":
            _require(_number(arm["half_life_years"], "half_life_years") > 0, "half-life must be positive")
    return deepcopy(dict(policy))


def _hash_check(artifact: Mapping[str, Any], label: str) -> str:
    body = dict(artifact)
    supplied = body.pop("output_sha256", None)
    _require(supplied == screen.canonical_sha256(body), f"{label} output hash mismatch")
    return str(supplied)


def _ewma(values: Sequence[Decimal], half_life: Decimal) -> Decimal:
    # Normalized finite-history weights, not repeated updates of a stale report.
    # Preserve the exact constant-series identity despite finite Decimal precision.
    if len(set(values)) == 1:
        return values[0]
    weights = [Decimal(2) ** (-Decimal(age) / half_life) for age in range(len(values))]
    return sum((value * weight for value, weight in zip(reversed(values), weights)), Decimal(0)) / sum(weights)


def _company_features(
    company: Mapping[str, Any], row: Mapping[str, Any], original: Mapping[str, Any],
    rules: Mapping[str, Any],
) -> dict[str, Any]:
    symbol = original["symbol"]
    anchor = company["annual_period_anchor_validated"]
    end_year = company["required_annual_year"]
    _require(
        company["annual_anchor_complete"] is True and type(end_year) is int
        and anchor["required_annual_period_at_freeze"] == f"{end_year}-12-31"
        and row.get("required_annual_period_at_freeze") == anchor["required_annual_period_at_freeze"],
        f"{symbol}: incomplete or mismatched annual anchor",
    )
    years = list(range(end_year - rules["recent_annual_years"] + 1, end_year + 1))
    _require(years[0] >= company["listing_date_value"].year, f"{symbol}: recent window predates listing")
    values, blocked = screen._selected_facts(company["facts_validated"])
    required = {"roe_pct": years, "net_profit_total_cny": [end_year - 1, end_year]}
    selected_facts = []
    for metric, metric_years in required.items():
        for year in metric_years:
            period = f"{year}-12-31"
            _require(
                period not in blocked.get(metric, []) and year in values.get(metric, {}),
                f"{symbol}: missing/conflicted {metric} for required annual period {period}",
            )
            fact = max(
                (fact for fact in company["facts_validated"] if fact["metric"] == metric and fact["report_period"] == period),
                key=lambda fact: fact["revision"],
            )
            selected_facts.append({key: fact[key] for key in (
                "fact_id", "metric", "report_period", "revision", "value",
                "source_field", "published_at", "observed_at", "available_from",
                "validation_status", "record_payload_sha256", "source_document_sha256",
            )})
    roe = [_number(values["roe_pct"][year], f"{symbol}.roe_pct.{year}") for year in years]
    incomes = [_number(values["net_profit_total_cny"][year], f"{symbol}.net_profit_total_cny.{year}") for year in required["net_profit_total_cny"]]
    original_roe = _number(original["sort_values"]["ten_year_average_roe"], "original_roe")
    median_roe = median(roe)
    statistics = {}
    for arm in rules["arms"]:
        method = arm["method"]
        if method in {"original", "annual_review"}:
            value = original_roe
        elif method == "mean":
            value = sum(roe, Decimal(0)) / Decimal(len(roe))
        elif method == "median":
            value = median_roe
        elif method == "latest":
            value = roe[-1]
        else:
            value = _ewma(roe, _number(arm["half_life_years"], "half_life_years"))
        statistics[arm["arm_id"]] = str(value)
    return {
        "symbol": symbol,
        "baseline": deepcopy(dict(original)),
        "required_annual_period_at_freeze": anchor["required_annual_period_at_freeze"],
        "annual_years": years,
        "roe_annual_pct": [str(value) for value in roe],
        "net_profit_years": required["net_profit_total_cny"],
        "net_profit_total_cny": [str(value) for value in incomes],
        "annual_review_cautious": roe[-1] < median_roe and incomes[-1] < incomes[0],
        "arm_statistics_pct": statistics,
        "source_facts": selected_facts,
        "screen_record_sha256": screen.canonical_sha256(row),
    }


def build_features(
    validated_input: Mapping[str, Any], screen_result: Mapping[str, Any],
    policy: Mapping[str, Any], baseline_policy: Mapping[str, Any],
) -> dict[str, Any]:
    """Pure extraction from a validated package and its complete frozen screen.

    Validate raw packages with validate_and_build_features (or the upstream
    validator) first. Missing annual facts stop the whole artifact, never rank
    a company last or silently revert an arm to the old rule.
    """
    rules = validate_policy(policy)
    original = baseline.reduce_screen_result(screen_result, baseline_policy)
    _require(original["policy"]["maximum_candidates"] == rules["maximum_candidates"], "recency cap must match the original cap")
    _require(
        isinstance(validated_input.get("freeze_at_value"), datetime)
        and validated_input.get("payload_sha256") == screen_result["input_sha256"]
        and validated_input.get("freeze_at") == screen_result["freeze_at"],
        "validated input and screen identity/freeze mismatch",
    )
    companies = validated_input.get("companies_validated")
    if not isinstance(companies, list):
        raise screen.InputContractError("build_features requires upstream-validated companies")
    by_symbol = {company["symbol"]: company for company in companies}
    rows = {row["symbol"]: row for row in screen_result["results"]}
    _require(len(by_symbol) == len(companies) and set(by_symbol) == set(rows), "screen must cover the entire validated universe")
    with localcontext(Context(prec=rules["decimal_precision"], rounding=ROUND_HALF_EVEN)):
        features = [
            _company_features(by_symbol[item["symbol"]], rows[item["symbol"]], item, rules)
            for item in original["eligible_ranking"]
        ]
    result = {
        "schema_version": FEATURE_SCHEMA,
        "artifact_class": "TEST_ONLY",
        "candidate_owner": "approved_ai_berkshire_fork",
        "freeze_at": original["freeze_at"],
        "input_sha256": original["input_sha256"],
        "screen_output_sha256": original["screen_output_sha256"],
        "screen_summary": original["screen_summary"],
        "baseline_policy_sha256": original["policy_sha256"],
        "baseline_candidate_members_sha256": original["candidate_members_sha256"],
        "baseline_candidate_order_sha256": original["candidate_order_sha256"],
        "policy_sha256": screen.canonical_sha256(rules),
        "qualifying_count": len(features),
        "features": features,
    }
    result["output_sha256"] = screen.canonical_sha256(result)
    return result


def validate_and_build_features(
    payload: Any, screen_result: Mapping[str, Any], policy: Mapping[str, Any],
    baseline_policy: Mapping[str, Any], *, repository_root: Path | None = None,
) -> dict[str, Any]:
    """Raw boundary; reuse the original identity, PIT, revision, and value checks."""
    package = screen.validate_input(payload, repository_root=repository_root or Path(__file__).resolve().parents[1])
    return build_features(package, screen_result, policy, baseline_policy)


def reduce_candidates(
    features: Mapping[str, Any], arm_id: str, policy: Mapping[str, Any],
) -> dict[str, Any]:
    """Pure per-arm reduction; no deletion, filling, sectors, or composite scores."""
    rules = validate_policy(policy)
    features_sha = _hash_check(features, "recency features")
    _require(
        features.get("schema_version") == FEATURE_SCHEMA
        and features.get("artifact_class") == "TEST_ONLY"
        and features.get("policy_sha256") == screen.canonical_sha256(rules)
        and arm_id in ARM_IDS,
        "recency feature schema, policy, or arm mismatch",
    )
    records = features.get("features")
    if not isinstance(records, list) or len(records) != features.get("qualifying_count"):
        raise screen.InputContractError("recency feature count mismatch")
    _require(len({row["symbol"] for row in records}) == len(records), "duplicate feature symbol")
    eligible = []
    for record in records:
        row = record["baseline"]
        _require(row["symbol"] == record["symbol"] and row["upstream_status"] in baseline.STATUS_PRIORITY, "feature eligibility mismatch")
        _require(type(record.get("annual_review_cautious")) is bool, "annual review is missing/conflicted")
        _require(set(record["arm_statistics_pct"]) == set(ARM_IDS), "arm statistics are incomplete")
        value = _number(record["arm_statistics_pct"][arm_id], "arm statistic")
        values = row["sort_values"]
        cash = _number(values["five_year_average_ocf_to_net_profit"], "original_cash")
        dilution = _number(values["five_year_adjusted_share_dilution"], "original_dilution")
        key = (
            baseline.STATUS_PRIORITY.index(row["upstream_status"]),
            record["annual_review_cautious"] if arm_id == "ANNUAL_REVIEW" else False,
            value.copy_negate(), cash.copy_negate(), dilution, row["symbol"],
        )
        eligible.append((key, record))
    eligible.sort(key=lambda item: item[0])
    ranked, audit = [], []
    for rank, (_key, record) in enumerate(eligible, 1):
        row = deepcopy(record["baseline"])
        row.update({
            "candidate_rank": rank, "selected": rank <= rules["maximum_candidates"],
            "reason": "within_frozen_capacity" if rank <= rules["maximum_candidates"] else "capacity_only_not_quality_rejection",
        })
        ranked.append(row)
        audit.append({
            "symbol": row["symbol"], "roe_statistic_pct": record["arm_statistics_pct"][arm_id],
            "annual_review_cautious": record["annual_review_cautious"],
            "required_annual_period_at_freeze": record["required_annual_period_at_freeze"],
        })
    selected = [row for row in ranked if row["selected"]]
    result = {
        "schema_version": OUTPUT_SCHEMA, "artifact_class": "TEST_ONLY",
        "posture": "RESEARCH_TRIAGE_NOT_INVESTMENT_RECOMMENDATION",
        "candidate_owner": "approved_ai_berkshire_fork", "arm_id": arm_id,
        "freeze_at": features["freeze_at"], "input_sha256": features["input_sha256"],
        "screen_output_sha256": features["screen_output_sha256"],
        "screen_summary": deepcopy(features["screen_summary"]),
        "features_sha256": features_sha,
        "policy": rules, "policy_sha256": features["policy_sha256"],
        "baseline_policy_sha256": features["baseline_policy_sha256"],
        "qualifying_count": len(ranked), "selected_count": len(selected),
        "candidates": selected, "eligible_ranking": ranked, "recency_audit": audit,
        "candidate_members_sha256": screen.canonical_sha256(sorted(row["symbol"] for row in selected)),
        "candidate_order_sha256": screen.canonical_sha256([row["symbol"] for row in selected]),
        "ranking_policy": rules["selection_method"],
        "sort_values_semantics": "original_screen_values_preserved; active_roe_statistic_in_recency_audit",
        "upstream_classifications_unchanged": True,
        "model_calls_made": 0, "formal_purchase_enabled": False,
    }
    if arm_id == "ORIGINAL":
        _require(
            result["candidate_members_sha256"] == features["baseline_candidate_members_sha256"]
            and result["candidate_order_sha256"] == features["baseline_candidate_order_sha256"],
            "ORIGINAL does not exactly reproduce the frozen baseline",
        )
    result["output_sha256"] = screen.canonical_sha256(result)
    return result
