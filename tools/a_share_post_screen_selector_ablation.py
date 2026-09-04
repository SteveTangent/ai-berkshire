"""Rank the frozen native Berkshire pool with six deterministic research reducers.

The module consumes only observations dated on or before ``freeze_date``.  It
does not load returns after the freeze, call a model, emit a trade action, or
pretend that public descriptions reproduce a champion's private system.
"""
# pyright: reportMissingImports=false
from __future__ import annotations

from copy import deepcopy
import math
import statistics
from typing import Any, Mapping, Sequence, cast

from a_share_top10_research import digest, require


POLICY_PATH = "config/a_share_post_screen_selector_ablation_policy.json"
POLICY_SCHEMA = "AsharePostScreenSelectorAblationPolicy.v1"
OUTPUT_SCHEMA = "AsharePostScreenSelectorAblation.v1"

K3_ARM = "K3_COMMON5_SEQUENTIAL_FUNNEL"
H1_ARM = "H1_MINERVINI_SEPA_WATCHLIST_PROXY"
K1_ARM = "K1_COMMON5_MAXIMIN"
H3_ARM = "H3_AFZAL_PRICE_VOLUME_PROXY"
P3_ARM = "P3_PIT_DEFENSIVE_ONLY"
H2_ARM = "H2_OLIVER_CPA_READY_PROXY"
N0_ARM = "N0_NATIVE_ELIGIBLE"
C0_ARM = "C0_PIT_D_INDUSTRY_MATCHED_NULL"
ARM_ORDER = (K3_ARM, H1_ARM, K1_ARM, H3_ARM, P3_ARM, H2_ARM)
RANKED_ARMS = (K3_ARM, H1_ARM, K1_ARM, H3_ARM, H2_ARM)


def _mapping(value: Any, code: str) -> Mapping[str, Any]:
    require(isinstance(value, Mapping), code)
    return cast(Mapping[str, Any], value)


def _number(value: Any, code: str) -> float:
    require(isinstance(value, (int, float)) and math.isfinite(float(value)), code)
    return float(value)


def validate_policy(value: Any) -> dict[str, Any]:
    policy = deepcopy(dict(_mapping(value, "SELECTOR_POLICY_REQUIRED")))
    require(
        set(policy)
        == {
            "schema_version", "policy_id", "authorized_at", "authorization",
            "posture", "arm_order", "history", "common5", "minervini_proxy",
            "oliver_proxy", "afzal_proxy", "capacity_views",
            "industry_relative_strength_scope", "outcomes_allowed",
            "return_based_tuning_allowed", "model_allowed", "agent_allowed",
            "network_allowed", "automatic_retry_allowed", "fallback_allowed",
            "formal_purchase_enabled",
        },
        "SELECTOR_POLICY_FIELDS_DRIFTED",
    )
    require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy["policy_id"] == "berkshire_post_screen_selector_six_arm_v1"
        and tuple(policy["arm_order"]) == ARM_ORDER
        and bool(policy["authorized_at"] and policy["authorization"])
        and policy["posture"]
        == "DEVELOPMENT_DIAGNOSTIC_NOT_AGENT_TOP10_NOT_TRADE_NOT_ALPHA_PROOF",
        "SELECTOR_POLICY_IDENTITY_DRIFTED",
    )
    history = _mapping(policy["history"], "SELECTOR_HISTORY_POLICY_REQUIRED")
    require(
        history
        == {
            "calendar_sessions": 321,
            "minimum_close_sessions": 253,
            "require_bar_on_freeze_date": True,
            "require_positive_amount_on_freeze_date": True,
            "amount_recent_sessions": 5,
            "amount_baseline_sessions": 20,
            "minimum_recent_amount_observations": 4,
            "minimum_baseline_amount_observations": 15,
        },
        "SELECTOR_HISTORY_POLICY_DRIFTED",
    )
    common = _mapping(policy["common5"], "SELECTOR_COMMON5_POLICY_REQUIRED")
    require(
        common.get("channels")
        == [
            "PIT_INDUSTRY_RELATIVE_STRENGTH_60",
            "PRICE_TREND_TEMPLATE_MARGIN",
            "RISK_ADJUSTED_MOMENTUM_120_SKIP5",
            "DUAL_MARKET_AND_INDUSTRY_RELATIVE_STRENGTH_120",
            "BASE_VOLUME_VOLATILITY_SETUP",
        ]
        and common.get("sequential_thresholds")
        == {
            "industry_strength_percentile": 0.40,
            "trend_percentile": 0.40,
            "risk_adjusted_momentum_percentile": 0.40,
            "dual_relative_strength_percentile": 0.50,
            "setup_percentile": 0.35,
        },
        "SELECTOR_COMMON5_POLICY_DRIFTED",
    )
    capacity = _mapping(policy["capacity_views"], "SELECTOR_CAPACITY_REQUIRED")
    require(
        capacity
        == {
            "primary": "MATCH_EACH_DATE_P3_ACTUAL_COUNT",
            "sensitivity": "FIXED_TOP40_WITHOUT_FORCE_FILL",
            "fixed_top_n": 40,
            "insufficient_history_action":
                "EXCLUDE_AND_REPORT_NO_IMPUTATION_NO_FORCE_FILL",
            "p3_sensitivity_action":
                "KEEP_NATIVE_P3_LIST_BECAUSE_P3_HAS_NO_CROSS_INDUSTRY_RANK",
        },
        "SELECTOR_CAPACITY_POLICY_DRIFTED",
    )
    require(
        policy["industry_relative_strength_scope"]
        == "SAME_DATE_FROZEN_N0_MEMBERS_WITH_PIT_OFFICIAL_CSRC_MAJOR_CLASS"
        and all(
            policy[key] is False
            for key in (
                "outcomes_allowed", "return_based_tuning_allowed", "model_allowed",
                "agent_allowed", "network_allowed", "automatic_retry_allowed",
                "fallback_allowed", "formal_purchase_enabled",
            )
        ),
        "SELECTOR_SAFETY_POLICY_DRIFTED",
    )
    return policy


def _bars(
    rows: Any, freeze_date: str, sessions: Sequence[str], symbol: str
) -> tuple[list[float | None], dict[str, float]]:
    require(isinstance(rows, list), f"SELECTOR_BARS_REQUIRED:{symbol}")
    by_date: dict[str, tuple[float, float]] = {}
    dates: list[str] = []
    for raw in rows:
        row = _mapping(raw, f"SELECTOR_BAR_SHAPE:{symbol}")
        day = str(row.get("trade_date") or "").replace("-", "")[:8]
        require(
            len(day) == 8 and day.isdigit() and day <= freeze_date,
            f"SELECTOR_FUTURE_OR_INVALID_BAR:{symbol}",
        )
        close = _number(row.get("close"), f"SELECTOR_CLOSE_INVALID:{symbol}")
        amount = _number(row.get("amount_cny") or 0.0, f"SELECTOR_AMOUNT_INVALID:{symbol}")
        require(close > 0 and amount >= 0, f"SELECTOR_BAR_VALUE_INVALID:{symbol}")
        dates.append(day)
        by_date[day] = (close, amount)
    require(dates == sorted(set(dates)), f"SELECTOR_BAR_ORDER_INVALID:{symbol}")
    aligned: list[float | None] = []
    current: float | None = None
    for day in sessions:
        if day in by_date:
            current = by_date[day][0]
        aligned.append(current)
    return aligned, {day: value[1] for day, value in by_date.items()}


def _mean(values: Sequence[float]) -> float:
    return statistics.mean(values)


def _returns(values: Sequence[float]) -> list[float]:
    return [current / prior - 1.0 for prior, current in zip(values, values[1:])]


def _stdev(values: Sequence[float]) -> float | None:
    return statistics.stdev(values) if len(values) >= 2 else None


def _median_amount(
    amounts: Mapping[str, float], days: Sequence[str], minimum: int
) -> float | None:
    known = [float(amounts[day]) for day in days if float(amounts.get(day, 0.0)) > 0]
    return statistics.median(known) if len(known) >= minimum else None


def _raw_metrics(
    values: Sequence[float | None],
    amounts: Mapping[str, float],
    sessions: Sequence[str],
    benchmark: Sequence[float],
    history: Mapping[str, Any],
) -> dict[str, Any] | None:
    if (
        len(values) != len(sessions)
        or values[-1] is None
        or sessions[-1] not in amounts
        or amounts[sessions[-1]] <= 0
        or any(value is None for value in values[-253:])
    ):
        return None
    # A company only needs the preregistered 253-session signal window.  It may
    # have no observation in the older, calendar-padding part of the 321 rows.
    clean = [float(cast(float, value)) for value in values[-253:]]
    close = clean[-1]
    sma20, sma50 = _mean(clean[-20:]), _mean(clean[-50:])
    sma150, sma200 = _mean(clean[-150:]), _mean(clean[-200:])
    sma200_lag20 = _mean(clean[-220:-20])
    ema10 = _ema(clean, 10)
    ema20 = _ema(clean, 20)
    daily120_skip5 = _returns(clean[-126:-5])
    vol120_skip5 = _stdev(daily120_skip5)
    ret120_skip5 = clean[-6] / clean[-126] - 1.0
    daily20 = _returns(clean[-21:])
    daily60 = _returns(clean[-61:])
    vol20, vol60 = _stdev(daily20), _stdev(daily60)
    if not vol120_skip5 or not vol20 or not vol60:
        return None
    recent_amount = _median_amount(
        amounts,
        sessions[-int(history["amount_recent_sessions"]):],
        int(history["minimum_recent_amount_observations"]),
    )
    baseline_amount = _median_amount(
        amounts,
        sessions[-25:-5],
        int(history["minimum_baseline_amount_observations"]),
    )
    if recent_amount is None or baseline_amount is None or baseline_amount <= 0:
        return None
    prior20_high = max(clean[-21:-1])
    ret60 = close / clean[-61] - 1.0
    ret120 = close / clean[-121] - 1.0
    benchmark60 = benchmark[-1] / benchmark[-61] - 1.0
    benchmark120 = benchmark[-1] / benchmark[-121] - 1.0
    return {
        "close": close,
        "return60": ret60,
        "return120": ret120,
        "benchmark_return60": benchmark60,
        "benchmark_return120": benchmark120,
        "sma20": sma20,
        "sma50": sma50,
        "sma150": sma150,
        "sma200": sma200,
        "sma200_lag20": sma200_lag20,
        "ema10": ema10[-1],
        "ema20": ema20[-1],
        "ema20_lag5": ema20[-6],
        "minimum_close_last5": min(clean[-5:]),
        "prior20_close_high": prior20_high,
        "close_high252": max(clean[-252:]),
        "close_low252": min(clean[-252:]),
        "trend_margin_raw": min(
            close / sma50 - 1.0,
            sma50 / sma150 - 1.0,
            sma150 / sma200 - 1.0,
            sma200 / sma200_lag20 - 1.0,
        ),
        "risk_adjusted_momentum_raw": ret120_skip5 / vol120_skip5,
        "market_relative_strength_raw": ret120 - benchmark120,
        "pivot_gap": close / prior20_high - 1.0,
        "pivot_proximity_raw": -abs(close / prior20_high - 1.0),
        "volatility_ratio_20_to_60": vol20 / vol60,
        "volatility_contraction_raw": -(vol20 / vol60),
        "amount_ratio_5_to_prior20": recent_amount / baseline_amount,
        "amount_dry_up_raw": -(recent_amount / baseline_amount),
    }


def _ema(values: Sequence[float], length: int) -> list[float]:
    weight = 2.0 / (length + 1.0)
    output = [values[0]]
    for value in values[1:]:
        output.append(value * weight + output[-1] * (1.0 - weight))
    return output


def _percentiles(values: Mapping[str, float]) -> dict[str, float]:
    ordered = sorted((value, symbol) for symbol, value in values.items())
    if len(ordered) == 1:
        return {ordered[0][1]: 1.0}
    output: dict[str, float] = {}
    index = 0
    while index < len(ordered):
        end = index + 1
        while end < len(ordered) and ordered[end][0] == ordered[index][0]:
            end += 1
        average_rank = (index + end - 1) / 2.0
        percentile = average_rank / (len(ordered) - 1)
        for _value, symbol in ordered[index:end]:
            output[symbol] = percentile
        index = end
    return output


def _rank_rows(
    arm_id: str,
    metrics: Mapping[str, Mapping[str, Any]],
    policy: Mapping[str, Any],
) -> list[dict[str, Any]]:
    common = _mapping(policy["common5"], "SELECTOR_COMMON5_REQUIRED")
    thresholds = _mapping(common["sequential_thresholds"], "SELECTOR_THRESHOLDS_REQUIRED")
    minervini = _mapping(policy["minervini_proxy"], "SELECTOR_MINERVINI_REQUIRED")
    oliver = _mapping(policy["oliver_proxy"], "SELECTOR_OLIVER_REQUIRED")
    afzal = _mapping(policy["afzal_proxy"], "SELECTOR_AFZAL_REQUIRED")
    rows: list[dict[str, Any]] = []
    for symbol, metric in metrics.items():
        components = [
            float(metric["industry_strength_percentile"]),
            float(metric["trend_percentile"]),
            float(metric["risk_adjusted_momentum_percentile"]),
            float(metric["dual_relative_strength_percentile"]),
            float(metric["setup_percentile"]),
        ]
        base = {
            "symbol": symbol,
            "common5_bottleneck": min(components),
            "common5_median": statistics.median(components),
        }
        if arm_id == K1_ARM:
            base.update({"strict_ready": None, "stage": None, "rule_pass_count": None})
            key = (-base["common5_bottleneck"], -base["common5_median"], symbol)
        elif arm_id == K3_ARM:
            stage = 0
            if metric["industry_strength_percentile"] >= thresholds["industry_strength_percentile"]:
                stage = 1
                if (
                    metric["trend_percentile"] >= thresholds["trend_percentile"]
                    and metric["risk_adjusted_momentum_percentile"]
                    >= thresholds["risk_adjusted_momentum_percentile"]
                ):
                    stage = 2
                    if metric["dual_relative_strength_percentile"] >= thresholds["dual_relative_strength_percentile"]:
                        stage = 3
                        if metric["setup_percentile"] >= thresholds["setup_percentile"]:
                            stage = 4
            base.update({"strict_ready": stage == 4, "stage": stage, "rule_pass_count": None})
            key = (-stage, -base["common5_bottleneck"], -base["common5_median"], symbol)
        elif arm_id == H1_ARM:
            checks = [
                metric["close"] > metric["sma50"] > metric["sma150"] > metric["sma200"],
                metric["sma200"] > metric["sma200_lag20"],
                metric["close"] >= minervini["minimum_fraction_of_252_close_high"] * metric["close_high252"],
                metric["close"] >= minervini["minimum_multiple_of_252_close_low"] * metric["close_low252"],
                metric["dual_relative_strength_percentile"] >= minervini["minimum_dual_relative_strength_percentile"],
                metric["volatility_ratio_20_to_60"] <= minervini["maximum_volatility_ratio_20_to_60"],
                metric["amount_ratio_5_to_prior20"] <= minervini["maximum_amount_ratio_5_to_prior20"],
            ]
            passed = sum(checks)
            base.update({"strict_ready": passed == len(checks), "stage": None, "rule_pass_count": passed})
            key = (
                -int(base["strict_ready"]), -passed,
                -metric["dual_relative_strength_percentile"],
                -metric["trend_percentile"], -metric["setup_percentile"], symbol,
            )
        elif arm_id == H3_ARM:
            near_pivot = abs(metric["pivot_gap"]) <= afzal["maximum_absolute_pivot_gap"]
            volume_ok = (
                metric["amount_ratio_5_to_prior20"] <= afzal["maximum_dry_up_amount_ratio"]
                or (
                    metric["pivot_gap"] > 0
                    and metric["amount_ratio_5_to_prior20"] >= afzal["minimum_breakout_amount_ratio"]
                )
            )
            checks = [
                metric["close"] > metric["sma50"] > metric["sma150"],
                near_pivot,
                metric["volatility_ratio_20_to_60"] <= afzal["maximum_volatility_ratio_20_to_60"],
                volume_ok,
                metric["dual_relative_strength_percentile"] >= afzal["minimum_dual_relative_strength_percentile"],
            ]
            passed = sum(checks)
            base.update({"strict_ready": passed == len(checks), "stage": None, "rule_pass_count": passed})
            key = (
                -int(base["strict_ready"]), -passed,
                -metric["dual_relative_strength_percentile"],
                -metric["setup_percentile"], symbol,
            )
        elif arm_id == H2_ARM:
            breakout = (
                metric["pivot_gap"] > 0
                and metric["amount_ratio_5_to_prior20"] >= oliver["breakout_minimum_amount_ratio"]
                and metric["ema10"] > metric["ema20"]
            )
            pullback = (
                metric["minimum_close_last5"] <= metric["ema20"] * (1 + oliver["pullback_touch_tolerance"])
                and metric["close"] >= metric["ema10"] >= metric["ema20"]
                and metric["ema20"] > metric["ema20_lag5"]
            )
            base_ready = (
                -oliver["base_ready_maximum_pivot_gap"] <= metric["pivot_gap"] <= 0
                and metric["volatility_ratio_20_to_60"] <= oliver["maximum_volatility_ratio_20_to_60"]
                and metric["trend_margin_raw"] > 0
            )
            state = 3 if breakout else 2 if pullback or base_ready else 1 if metric["trend_margin_raw"] > 0 else 0
            base.update({"strict_ready": state >= 2, "stage": state, "rule_pass_count": None})
            key = (
                -state, -metric["dual_relative_strength_percentile"],
                -metric["risk_adjusted_momentum_percentile"],
                -metric["setup_percentile"], symbol,
            )
        else:
            require(False, f"SELECTOR_ARM_UNKNOWN:{arm_id}")
            key = (symbol,)
        base["_key"] = key
        rows.append(base)
    rows.sort(key=lambda row: cast(tuple[Any, ...], row.pop("_key")))
    for index, row in enumerate(rows, start=1):
        row["rank"] = index
    return rows


def _ranked_arm(
    arm_id: str,
    rows: Sequence[Mapping[str, Any]],
    p3_count: int,
    fixed_top_n: int,
) -> dict[str, Any]:
    primary = [str(row["symbol"]) for row in rows[:p3_count]]
    sensitivity = [str(row["symbol"]) for row in rows[:fixed_top_n]]
    return {
        "arm_id": arm_id,
        "role": "DETERMINISTIC_POST_BERKSHIRE_RESEARCH_SCOPE_DIAGNOSTIC",
        "eligible_count": len(rows),
        "strict_ready_count": sum(row.get("strict_ready") is True for row in rows),
        "p3_matched_target_count": p3_count,
        "p3_matched_symbols": sorted(primary),
        "p3_matched_count": len(primary),
        "top40_target_count": fixed_top_n,
        "top40_symbols": sorted(sensitivity),
        "top40_count": len(sensitivity),
        "ranking": list(rows),
        "predicted_return": None,
    }


def build_selector_ablation(
    *,
    freeze_date: str,
    n0_symbols: Sequence[str],
    p3_symbols: Sequence[str],
    c0_symbols: Sequence[str],
    industry_by_symbol: Mapping[str, Mapping[str, Any]],
    benchmark_bars: Sequence[Mapping[str, Any]],
    stock_bars: Mapping[str, Sequence[Mapping[str, Any]]],
    policy: Mapping[str, Any],
) -> dict[str, Any]:
    rules = validate_policy(policy)
    n0 = sorted(set(n0_symbols))
    p3 = sorted(set(p3_symbols))
    c0 = sorted(set(c0_symbols))
    require(
        n0 == list(n0_symbols) and p3 == list(p3_symbols) and c0 == list(c0_symbols)
        and set(p3) <= set(n0) and set(c0) <= set(n0),
        "SELECTOR_SOURCE_ARMS_INVALID",
    )
    benchmark_dates = [str(row.get("trade_date") or "") for row in benchmark_bars]
    require(
        benchmark_dates == sorted(set(benchmark_dates))
        and len(benchmark_dates) == 321
        and benchmark_dates[-1] == freeze_date
        and all(day <= freeze_date for day in benchmark_dates),
        "SELECTOR_BENCHMARK_CALENDAR_INVALID",
    )
    benchmark = [_number(row.get("close"), "SELECTOR_BENCHMARK_CLOSE_INVALID") for row in benchmark_bars]
    history = _mapping(rules["history"], "SELECTOR_HISTORY_REQUIRED")
    raw: dict[str, dict[str, Any]] = {}
    missing: dict[str, str] = {}
    for symbol in n0:
        rows = stock_bars.get(symbol)
        if rows is None:
            missing[symbol] = "NO_PRICE_ROWS"
            continue
        values, amounts = _bars(list(rows), freeze_date, benchmark_dates, symbol)
        metric = _raw_metrics(values, amounts, benchmark_dates, benchmark, history)
        if metric is None:
            missing[symbol] = "INSUFFICIENT_252_CLOSE_OR_AMOUNT_HISTORY"
            continue
        industry = industry_by_symbol.get(symbol)
        code = str(industry.get("industry_code") or "") if isinstance(industry, Mapping) else ""
        if not code:
            missing[symbol] = "PIT_INDUSTRY_CLASSIFICATION_MISSING"
            continue
        metric["industry_code"] = code
        raw[symbol] = metric
    industry60: dict[str, list[float]] = {}
    industry120: dict[str, list[float]] = {}
    for metric in raw.values():
        code = str(metric["industry_code"])
        industry60.setdefault(code, []).append(float(metric["return60"]))
        industry120.setdefault(code, []).append(float(metric["return120"]))
    med60 = {key: statistics.median(values) for key, values in industry60.items()}
    med120 = {key: statistics.median(values) for key, values in industry120.items()}
    for metric in raw.values():
        code = str(metric["industry_code"])
        metric["industry_strength_raw"] = med60[code] - float(metric["benchmark_return60"])
        metric["industry_relative_strength_raw"] = float(metric["return120"]) - med120[code]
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
        values = {symbol: float(metric[source]) for symbol, metric in raw.items()}
        for symbol, percentile in _percentiles(values).items():
            raw[symbol][output] = percentile
    for metric in raw.values():
        metric["setup_percentile"] = min(
            float(metric["pivot_proximity_percentile"]),
            float(metric["volatility_contraction_percentile"]),
            float(metric["amount_dry_up_percentile"]),
        )
    fixed = int(_mapping(rules["capacity_views"], "SELECTOR_CAPACITY_REQUIRED")["fixed_top_n"])
    arms = [
        _ranked_arm(arm_id, _rank_rows(arm_id, raw, rules), len(p3), fixed)
        for arm_id in RANKED_ARMS
    ]
    p3_arm = {
        "arm_id": P3_ARM,
        "role": "INCUMBENT_FROZEN_P3_REFERENCE",
        "eligible_count": len(p3),
        "strict_ready_count": None,
        "p3_matched_target_count": len(p3),
        "p3_matched_symbols": p3,
        "p3_matched_count": len(p3),
        "top40_target_count": fixed,
        "top40_symbols": p3,
        "top40_count": len(p3),
        "top40_capacity_note": "NATIVE_P3_UNRANKED_CAPACITY_NOT_FORCED_TO_40",
        "ranking": None,
        "predicted_return": None,
    }
    by_id = {str(arm["arm_id"]): arm for arm in arms}
    by_id[P3_ARM] = p3_arm
    ordered = [by_id[arm_id] for arm_id in ARM_ORDER]
    input_body = {
        "freeze_date": freeze_date,
        "n0_symbols": n0,
        "p3_symbols": p3,
        "c0_symbols": c0,
        "industry_by_symbol": {symbol: industry_by_symbol.get(symbol) for symbol in n0},
        "benchmark_bars": list(benchmark_bars),
        "stock_bars": {symbol: list(stock_bars.get(symbol, [])) for symbol in n0},
    }
    body = {
        "schema_version": OUTPUT_SCHEMA,
        "freeze_date": freeze_date,
        "policy_id": rules["policy_id"],
        "policy_sha256": digest(rules),
        "market_input_sha256": digest(input_body),
        "references": {
            "n0_symbols": n0,
            "n0_count": len(n0),
            "c0_symbols": c0,
            "c0_count": len(c0),
        },
        "arms": ordered,
        "metrics_by_symbol": raw,
        "coverage": {
            "native_count": len(n0),
            "rankable_count": len(raw),
            "rankable_fraction": len(raw) / len(n0) if n0 else 0.0,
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
