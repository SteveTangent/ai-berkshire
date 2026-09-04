"""Ablate the calibration and eligibility universes around Common5 K1/K3.

This is a deterministic research-scope experiment inside the traceable
Berkshire fork.  It consumes only observations available on or before the
freeze date, never reads outcomes, and never emits a trade action.
"""
# pyright: reportMissingImports=false
from __future__ import annotations

from copy import deepcopy
import statistics
from typing import Any, Mapping, Sequence, cast

import a_share_post_screen_selector_ablation as base
from a_share_top10_research import digest, require


POLICY_PATH = "config/a_share_k3_universe_ablation_policy.json"
POLICY_SCHEMA = "AshareK3UniverseAblationPolicy.v1"
OUTPUT_SCHEMA = "AshareK3UniverseAblation.v1"

B_K3_ARM = "B_K3_TOP10"
B_K1_ARM = "B_K1_TOP10"
U_K3_ARM = "U_K3_TOP10"
U_K1_ARM = "U_K1_TOP10"
U_CAL_B_K3_ARM = "U_CAL_B_K3_TOP10"
U_K3_LIQ_ARM = "U_K3_LIQ_TOP10"
ARM_ORDER = (
    B_K3_ARM,
    B_K1_ARM,
    U_K3_ARM,
    U_K1_ARM,
    U_CAL_B_K3_ARM,
    U_K3_LIQ_ARM,
)


def _mapping(value: Any, code: str) -> Mapping[str, Any]:
    require(isinstance(value, Mapping), code)
    return cast(Mapping[str, Any], value)


def validate_policy(value: Any) -> dict[str, Any]:
    policy = deepcopy(dict(_mapping(value, "K3_UNIVERSE_POLICY_REQUIRED")))
    require(
        set(policy)
        == {
            "schema_version",
            "policy_id",
            "authorized_at",
            "authorization",
            "posture",
            "arm_order",
            "primary_top_n",
            "audit_top_n",
            "liquidity_sensitivity",
            "outcomes_allowed",
            "return_based_tuning_allowed",
            "model_allowed",
            "agent_allowed",
            "network_allowed",
            "automatic_retry_allowed",
            "fallback_allowed",
            "formal_purchase_enabled",
        },
        "K3_UNIVERSE_POLICY_FIELDS_DRIFTED",
    )
    liquidity = _mapping(
        policy["liquidity_sensitivity"], "K3_UNIVERSE_LIQUIDITY_REQUIRED"
    )
    require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy["policy_id"] == "berkshire_k3_universe_six_arm_v1"
        and tuple(policy["arm_order"]) == ARM_ORDER
        and int(policy["primary_top_n"]) == 10
        and int(policy["audit_top_n"]) == 40
        and liquidity
        == {
            "lookback_sessions": 20,
            "minimum_positive_amount_observations": 15,
            "planned_slot_notional_cny": 10000,
            "maximum_fraction_of_median_daily_amount": 0.0005,
            "minimum_median_daily_amount_cny": 20000000,
        }
        and bool(policy["authorized_at"] and policy["authorization"])
        and policy["posture"]
        == "DEVELOPMENT_UNIVERSE_ABLATION_NOT_AGENT_NOT_TRADE_NOT_ALPHA_PROOF"
        and all(
            policy[key] is False
            for key in (
                "outcomes_allowed",
                "return_based_tuning_allowed",
                "model_allowed",
                "agent_allowed",
                "network_allowed",
                "automatic_retry_allowed",
                "fallback_allowed",
                "formal_purchase_enabled",
            )
        ),
        "K3_UNIVERSE_POLICY_IDENTITY_DRIFTED",
    )
    return policy


def _calibrate(
    raw: Mapping[str, Mapping[str, Any]], symbols: Sequence[str]
) -> dict[str, dict[str, Any]]:
    metrics = {
        symbol: deepcopy(dict(raw[symbol]))
        for symbol in symbols
        if symbol in raw
    }
    industry60: dict[str, list[float]] = {}
    industry120: dict[str, list[float]] = {}
    for metric in metrics.values():
        code = str(metric["industry_code"])
        industry60.setdefault(code, []).append(float(metric["return60"]))
        industry120.setdefault(code, []).append(float(metric["return120"]))
    median60 = {key: statistics.median(values) for key, values in industry60.items()}
    median120 = {key: statistics.median(values) for key, values in industry120.items()}
    for metric in metrics.values():
        code = str(metric["industry_code"])
        metric["industry_strength_raw"] = (
            median60[code] - float(metric["benchmark_return60"])
        )
        metric["industry_relative_strength_raw"] = (
            float(metric["return120"]) - median120[code]
        )
        metric["dual_relative_strength_raw"] = min(
            float(metric["market_relative_strength_raw"]),
            float(metric["industry_relative_strength_raw"]),
        )
    percentile_fields = {
        "industry_strength_percentile": "industry_strength_raw",
        "trend_percentile": "trend_margin_raw",
        "risk_adjusted_momentum_percentile": "risk_adjusted_momentum_raw",
        "dual_relative_strength_percentile": "dual_relative_strength_raw",
        "pivot_proximity_percentile": "pivot_proximity_raw",
        "volatility_contraction_percentile": "volatility_contraction_raw",
        "amount_dry_up_percentile": "amount_dry_up_raw",
    }
    for output, source in percentile_fields.items():
        values = {symbol: float(metric[source]) for symbol, metric in metrics.items()}
        for symbol, percentile in base._percentiles(values).items():
            metrics[symbol][output] = percentile
    for metric in metrics.values():
        metric["setup_percentile"] = min(
            float(metric["pivot_proximity_percentile"]),
            float(metric["volatility_contraction_percentile"]),
            float(metric["amount_dry_up_percentile"]),
        )
    return metrics


def _ranked(
    *,
    arm_id: str,
    selector_arm: str,
    metrics: Mapping[str, Mapping[str, Any]],
    eligibility: Sequence[str],
    selector_policy: Mapping[str, Any],
    primary_top_n: int,
    audit_top_n: int,
    calibration_scope: str,
    eligibility_scope: str,
) -> dict[str, Any]:
    eligible_metrics = {
        symbol: metrics[symbol]
        for symbol in eligibility
        if symbol in metrics
    }
    rows = base._rank_rows(selector_arm, eligible_metrics, selector_policy)
    audit_rows: list[dict[str, Any]] = []
    for row in rows[:audit_top_n]:
        metric = eligible_metrics[str(row["symbol"])]
        audit_rows.append(
            {
                **row,
                "industry_code": metric["industry_code"],
                "industry_strength_percentile": metric["industry_strength_percentile"],
                "trend_percentile": metric["trend_percentile"],
                "risk_adjusted_momentum_percentile": metric[
                    "risk_adjusted_momentum_percentile"
                ],
                "dual_relative_strength_percentile": metric[
                    "dual_relative_strength_percentile"
                ],
                "setup_percentile": metric["setup_percentile"],
                "median_amount_20_cny": metric["median_amount_20_cny"],
            }
        )
    selected = [str(row["symbol"]) for row in rows[:primary_top_n]]
    return {
        "arm_id": arm_id,
        "selector_arm": selector_arm,
        "calibration_scope": calibration_scope,
        "eligibility_scope": eligibility_scope,
        "rankable_eligible_count": len(rows),
        "strict_ready_count": sum(row.get("strict_ready") is True for row in rows),
        "primary_top_n": primary_top_n,
        "selected_symbols": selected,
        "selected_count": len(selected),
        "audit_top_n": audit_top_n,
        "audit_symbols": [str(row["symbol"]) for row in rows[:audit_top_n]],
        "audit_ranking": audit_rows,
        "predicted_return": None,
    }


def build_universe_ablation(
    *,
    freeze_date: str,
    berkshire_symbols: Sequence[str],
    universe_symbols: Sequence[str],
    industry_by_symbol: Mapping[str, Mapping[str, Any]],
    benchmark_bars: Sequence[Mapping[str, Any]],
    stock_bars: Mapping[str, Sequence[Mapping[str, Any]]],
    selector_policy: Mapping[str, Any],
    universe_policy: Mapping[str, Any],
) -> dict[str, Any]:
    rules = validate_policy(universe_policy)
    selector_rules = base.validate_policy(selector_policy)
    berkshire = sorted(set(berkshire_symbols))
    universe = sorted(set(universe_symbols))
    require(
        berkshire == list(berkshire_symbols)
        and universe == list(universe_symbols)
        and set(berkshire) <= set(universe),
        "K3_UNIVERSE_SOURCE_SYMBOLS_INVALID",
    )
    sessions = [str(row.get("trade_date") or "") for row in benchmark_bars]
    require(
        sessions == sorted(set(sessions))
        and len(sessions) == 321
        and sessions[-1] == freeze_date
        and all(day <= freeze_date for day in sessions),
        "K3_UNIVERSE_BENCHMARK_CALENDAR_INVALID",
    )
    benchmark = [
        base._number(row.get("close"), "K3_UNIVERSE_BENCHMARK_CLOSE_INVALID")
        for row in benchmark_bars
    ]
    history = base._mapping(selector_rules["history"], "K3_UNIVERSE_HISTORY_REQUIRED")
    liquidity = _mapping(
        rules["liquidity_sensitivity"], "K3_UNIVERSE_LIQUIDITY_REQUIRED"
    )
    raw: dict[str, dict[str, Any]] = {}
    missing: dict[str, str] = {}
    for symbol in universe:
        rows = stock_bars.get(symbol)
        if rows is None:
            missing[symbol] = "NO_PRICE_ROWS"
            continue
        values, amounts = base._bars(list(rows), freeze_date, sessions, symbol)
        metric = base._raw_metrics(values, amounts, sessions, benchmark, history)
        if metric is None:
            missing[symbol] = "INSUFFICIENT_252_CLOSE_OR_AMOUNT_HISTORY"
            continue
        industry = industry_by_symbol.get(symbol)
        code = str(industry.get("industry_code") or "") if isinstance(industry, Mapping) else ""
        if not code:
            missing[symbol] = "PIT_INDUSTRY_CLASSIFICATION_MISSING"
            continue
        median_amount = base._median_amount(
            amounts,
            sessions[-int(liquidity["lookback_sessions"]):],
            int(liquidity["minimum_positive_amount_observations"]),
        )
        if median_amount is None:
            missing[symbol] = "INSUFFICIENT_LIQUIDITY_OBSERVATIONS"
            continue
        metric["industry_code"] = code
        metric["median_amount_20_cny"] = median_amount
        raw[symbol] = metric

    full_metrics = _calibrate(raw, universe)
    berkshire_metrics = _calibrate(raw, berkshire)
    liquidity_eligible = sorted(
        symbol
        for symbol, metric in full_metrics.items()
        if float(metric["median_amount_20_cny"])
        >= float(liquidity["minimum_median_daily_amount_cny"])
    )
    primary_top_n = int(rules["primary_top_n"])
    audit_top_n = int(rules["audit_top_n"])
    arms = [
        _ranked(
            arm_id=B_K3_ARM,
            selector_arm=base.K3_ARM,
            metrics=berkshire_metrics,
            eligibility=berkshire,
            selector_policy=selector_rules,
            primary_top_n=primary_top_n,
            audit_top_n=audit_top_n,
            calibration_scope="BERKSHIRE_N0_RANKABLE",
            eligibility_scope="BERKSHIRE_N0_RANKABLE",
        ),
        _ranked(
            arm_id=B_K1_ARM,
            selector_arm=base.K1_ARM,
            metrics=berkshire_metrics,
            eligibility=berkshire,
            selector_policy=selector_rules,
            primary_top_n=primary_top_n,
            audit_top_n=audit_top_n,
            calibration_scope="BERKSHIRE_N0_RANKABLE",
            eligibility_scope="BERKSHIRE_N0_RANKABLE",
        ),
        _ranked(
            arm_id=U_K3_ARM,
            selector_arm=base.K3_ARM,
            metrics=full_metrics,
            eligibility=universe,
            selector_policy=selector_rules,
            primary_top_n=primary_top_n,
            audit_top_n=audit_top_n,
            calibration_scope="PIT_MAINBOARD_MINUS_ST_RANKABLE",
            eligibility_scope="PIT_MAINBOARD_MINUS_ST_RANKABLE",
        ),
        _ranked(
            arm_id=U_K1_ARM,
            selector_arm=base.K1_ARM,
            metrics=full_metrics,
            eligibility=universe,
            selector_policy=selector_rules,
            primary_top_n=primary_top_n,
            audit_top_n=audit_top_n,
            calibration_scope="PIT_MAINBOARD_MINUS_ST_RANKABLE",
            eligibility_scope="PIT_MAINBOARD_MINUS_ST_RANKABLE",
        ),
        _ranked(
            arm_id=U_CAL_B_K3_ARM,
            selector_arm=base.K3_ARM,
            metrics=full_metrics,
            eligibility=berkshire,
            selector_policy=selector_rules,
            primary_top_n=primary_top_n,
            audit_top_n=audit_top_n,
            calibration_scope="PIT_MAINBOARD_MINUS_ST_RANKABLE",
            eligibility_scope="BERKSHIRE_N0_RANKABLE",
        ),
        _ranked(
            arm_id=U_K3_LIQ_ARM,
            selector_arm=base.K3_ARM,
            metrics=full_metrics,
            eligibility=liquidity_eligible,
            selector_policy=selector_rules,
            primary_top_n=primary_top_n,
            audit_top_n=audit_top_n,
            calibration_scope="PIT_MAINBOARD_MINUS_ST_RANKABLE",
            eligibility_scope="PIT_MAINBOARD_MINUS_ST_AND_20M_MEDIAN_AMOUNT",
        ),
    ]
    body = {
        "schema_version": OUTPUT_SCHEMA,
        "freeze_date": freeze_date,
        "policy_id": rules["policy_id"],
        "policy_sha256": digest(rules),
        "selector_policy_sha256": digest(selector_rules),
        "references": {
            "berkshire_symbols": berkshire,
            "berkshire_count": len(berkshire),
            "universe_count": len(universe),
        },
        "arms": arms,
        "coverage": {
            "universe_count": len(universe),
            "full_rankable_count": len(full_metrics),
            "full_rankable_fraction": len(full_metrics) / len(universe) if universe else 0.0,
            "berkshire_count": len(berkshire),
            "berkshire_rankable_count": len(berkshire_metrics),
            "berkshire_rankable_fraction": (
                len(berkshire_metrics) / len(berkshire) if berkshire else 0.0
            ),
            "liquidity_eligible_count": len(liquidity_eligible),
            "excluded_count": len(missing),
            "excluded_by_reason": {
                reason: sum(value == reason for value in missing.values())
                for reason in sorted(set(missing.values()))
            },
            "excluded_symbols": missing,
        },
        "outcomes_loaded": False,
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "asv3_strategy_runtime_used": False,
        "formal_purchase_enabled": False,
    }
    return {**body, "output_sha256": digest(body)}
