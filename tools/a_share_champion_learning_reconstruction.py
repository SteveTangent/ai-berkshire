"""Causal public-rule reconstructions for three technical research methods.

The input universe must already be the frozen native Berkshire quality screen.
These rules are educational, deterministic reconstructions of public concepts;
they are not the authors' complete or private systems.  The module never reads
post-freeze outcomes, calls a model, emits a trade action, or force-fills a
natural signal list.
"""
# pyright: reportMissingImports=false
from __future__ import annotations

from copy import deepcopy
import math
import statistics
from typing import Any, Mapping, Sequence, cast

from a_share_top10_research import digest, require


POLICY_PATH = "config/a_share_champion_learning_reconstruction_policy.json"
POLICY_SCHEMA = "AshareChampionLearningReconstructionPolicy.v1"
OUTPUT_SCHEMA = "AshareChampionLearningReconstruction.v1"

M1_ARM = "M1_MINERVINI_TECHNICAL_PUBLIC_V1"
A1_ARM = "A1_AFZAL_PRICE_VOLUME_PUBLIC_V1"
O1_ARM = "O1_OLIVER_DAILY_CPA_PUBLIC_V1"
ARM_ORDER = (M1_ARM, A1_ARM, O1_ARM)


def _mapping(value: Any, code: str) -> Mapping[str, Any]:
    require(isinstance(value, Mapping), code)
    return cast(Mapping[str, Any], value)


def _number(value: Any, code: str) -> float:
    require(
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value)),
        code,
    )
    return float(value)


def validate_policy(value: Any) -> dict[str, Any]:
    policy = deepcopy(dict(_mapping(value, "CHAMPION_POLICY_REQUIRED")))
    require(
        set(policy)
        == {
            "schema_version", "policy_id", "authorized_at", "authorization",
            "posture", "arm_order", "history", "relative_strength",
            "minervini_technical", "afzal_price_volume", "oliver_daily_cpa",
            "market_regime", "capacity_diagnostic", "public_sources",
            "outcomes_allowed", "return_based_tuning_allowed", "model_allowed",
            "agent_allowed", "network_allowed", "automatic_retry_allowed",
            "fallback_allowed", "formal_purchase_enabled",
        },
        "CHAMPION_POLICY_FIELDS_DRIFTED",
    )
    require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy["policy_id"] == "a_share_champion_learning_public_rules_v1"
        and tuple(policy["arm_order"]) == ARM_ORDER
        and bool(policy["authorized_at"] and policy["authorization"])
        and policy["posture"]
        == "EDUCATIONAL_PUBLIC_RULE_RECONSTRUCTION_NOT_OFFICIAL_CHAMPION_SYSTEM_NOT_AGENT_TOP10_NOT_TRADE",
        "CHAMPION_POLICY_IDENTITY_DRIFTED",
    )
    history = _mapping(policy["history"], "CHAMPION_HISTORY_REQUIRED")
    minimums = _mapping(
        history.get("minimum_sessions_by_arm"), "CHAMPION_HISTORY_MINIMUMS_REQUIRED"
    )
    require(
        history.get("calendar_sessions") == 321
        and minimums == {M1_ARM: 253, A1_ARM: 151, O1_ARM: 126}
        and history.get("require_observed_bar_on_freeze_date") is True
        and history.get("require_positive_amount_on_freeze_date") is True
        and history.get("amount_recent_sessions") == 5
        and history.get("amount_baseline_sessions") == 20
        and history.get("minimum_recent_amount_observations") == 4
        and history.get("minimum_baseline_amount_observations") == 15
        and history.get("suspension_alignment")
        == "FORWARD_FILL_LAST_OHLC_WITH_ZERO_AMOUNT_AFTER_LISTING_ONLY",
        "CHAMPION_HISTORY_POLICY_DRIFTED",
    )
    relative = _mapping(policy["relative_strength"], "CHAMPION_RS_REQUIRED")
    require(
        relative.get("lookback_sessions") == 120
        and relative.get("definition")
        == "MIN_OF_STOCK_MINUS_CSI300_AND_STOCK_MINUS_PIT_INDUSTRY_MEDIAN"
        and relative.get("percentile_scope")
        == "SAME_DATE_FROZEN_NATIVE_BERKSHIRE_POOL",
        "CHAMPION_RS_POLICY_DRIFTED",
    )
    regime = _mapping(policy["market_regime"], "CHAMPION_REGIME_REQUIRED")
    capacity = _mapping(policy["capacity_diagnostic"], "CHAMPION_CAPACITY_REQUIRED")
    sources = _mapping(policy["public_sources"], "CHAMPION_PUBLIC_SOURCES_REQUIRED")
    require(
        regime == {
            "definition": "CSI300_CLOSE_VS_SMA50_VS_SMA200",
            "usage": "ANNOTATION_ONLY_NOT_A_GATE",
        }
        and capacity == {
            "secondary_view": "MATCH_EACH_DATE_FROZEN_P3_COUNT_WITHOUT_FORCE_FILL",
            "natural_signal_view_is_primary": True,
            "ranked_non_signal_fill_is_not_a_strategy_claim": True,
            "insufficient_history_action": "EXCLUDE_AND_REPORT_NO_IMPUTATION_NO_FORCE_FILL",
        }
        and set(sources) == {
            "minervini", "afzal", "oliver", "competition_standings"
        }
        and all(str(item).startswith("https://") for item in sources.values())
        and all(
            policy[key] is False
            for key in (
                "outcomes_allowed", "return_based_tuning_allowed", "model_allowed",
                "agent_allowed", "network_allowed", "automatic_retry_allowed",
                "fallback_allowed", "formal_purchase_enabled",
            )
        ),
        "CHAMPION_SAFETY_POLICY_DRIFTED",
    )
    return policy


def _mean(values: Sequence[float]) -> float:
    return statistics.mean(values)


def _median_positive(values: Sequence[float], minimum: int) -> float | None:
    known = [value for value in values if value > 0]
    return statistics.median(known) if len(known) >= minimum else None


def _ema(values: Sequence[float], length: int) -> list[float]:
    weight = 2.0 / (length + 1.0)
    output = [float(values[0])]
    for value in values[1:]:
        output.append(float(value) * weight + output[-1] * (1.0 - weight))
    return output


def _true_ranges(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float]
) -> list[float]:
    output: list[float] = []
    for index, (high, low) in enumerate(zip(highs, lows)):
        prior = closes[index - 1] if index else closes[index]
        output.append(max(high - low, abs(high - prior), abs(low - prior)))
    return output


def _percentiles(values: Mapping[str, float]) -> dict[str, float]:
    ordered = sorted((value, symbol) for symbol, value in values.items())
    if not ordered:
        return {}
    if len(ordered) == 1:
        return {ordered[0][1]: 1.0}
    output: dict[str, float] = {}
    start = 0
    while start < len(ordered):
        end = start + 1
        while end < len(ordered) and ordered[end][0] == ordered[start][0]:
            end += 1
        percentile = ((start + end - 1) / 2.0) / (len(ordered) - 1)
        for _value, symbol in ordered[start:end]:
            output[symbol] = percentile
        start = end
    return output


def _aligned_bars(
    rows: Any, freeze_date: str, sessions: Sequence[str], symbol: str
) -> dict[str, list[Any]]:
    require(isinstance(rows, list), f"CHAMPION_BARS_REQUIRED:{symbol}")
    by_date: dict[str, dict[str, Any]] = {}
    dates: list[str] = []
    for raw in rows:
        row = _mapping(raw, f"CHAMPION_BAR_SHAPE:{symbol}")
        day = str(row.get("trade_date") or "").replace("-", "")[:8]
        require(
            len(day) == 8 and day.isdigit() and day <= freeze_date,
            f"CHAMPION_FUTURE_OR_INVALID_BAR:{symbol}",
        )
        values = {
            field: _number(row.get(field), f"CHAMPION_{field.upper()}_INVALID:{symbol}")
            for field in ("open", "high", "low", "close")
        }
        amount = _number(row.get("amount_cny") or 0.0, f"CHAMPION_AMOUNT_INVALID:{symbol}")
        require(
            min(values.values()) > 0
            and values["high"] >= values["low"]
            and values["high"] >= max(values["open"], values["close"])
            and values["low"] <= min(values["open"], values["close"])
            and amount >= 0,
            f"CHAMPION_BAR_VALUE_INVALID:{symbol}",
        )
        dates.append(day)
        by_date[day] = {**values, "amount": amount}
    require(dates == sorted(set(dates)), f"CHAMPION_BAR_ORDER_INVALID:{symbol}")
    output: dict[str, list[Any]] = {
        "open": [], "high": [], "low": [], "close": [], "amount": [], "observed": []
    }
    last_close: float | None = None
    for day in sessions:
        item = by_date.get(day)
        if item is not None:
            last_close = float(item["close"])
            for field in ("open", "high", "low", "close"):
                output[field].append(float(item[field]))
            output["amount"].append(float(item["amount"]))
            output["observed"].append(True)
        elif last_close is None:
            for field in ("open", "high", "low", "close", "amount"):
                output[field].append(None)
            output["observed"].append(False)
        else:
            for field in ("open", "high", "low", "close"):
                output[field].append(last_close)
            output["amount"].append(0.0)
            output["observed"].append(False)
    return output


def _clean_window(series: Mapping[str, Sequence[Any]], length: int) -> dict[str, list[float]] | None:
    fields = ("open", "high", "low", "close", "amount")
    if any(len(series[field]) < length for field in fields):
        return None
    output: dict[str, list[float]] = {}
    for field in fields:
        values = list(series[field][-length:])
        if any(value is None for value in values):
            return None
        output[field] = [float(value) for value in values]
    return output


def _amount_ratio(
    amounts: Sequence[float], history: Mapping[str, Any]
) -> float | None:
    recent_count = int(history["amount_recent_sessions"])
    baseline_count = int(history["amount_baseline_sessions"])
    recent = _median_positive(
        amounts[-recent_count:], int(history["minimum_recent_amount_observations"])
    )
    baseline = _median_positive(
        amounts[-(recent_count + baseline_count):-recent_count],
        int(history["minimum_baseline_amount_observations"]),
    )
    if recent is None or baseline is None or baseline <= 0:
        return None
    return recent / baseline


def _base_metrics(
    series: Mapping[str, Sequence[Any]],
    benchmark_close: Sequence[float],
    history: Mapping[str, Any],
) -> dict[str, Any] | None:
    clean = _clean_window(series, 126)
    if clean is None:
        return None
    close, high, low, amount = (
        clean["close"], clean["high"], clean["low"], clean["amount"]
    )
    ratio = _amount_ratio(amount, history)
    if ratio is None:
        return None
    true_range = _true_ranges(high, low, close)
    range20 = max(high[-20:]) - min(low[-20:])
    range5 = max(high[-5:]) - min(low[-5:])
    prior20_high = max(high[-21:-1])
    return120 = close[-1] / close[-121] - 1.0
    benchmark_return120 = benchmark_close[-1] / benchmark_close[-121] - 1.0
    return {
        "close": close[-1],
        "return120": return120,
        "benchmark_return120": benchmark_return120,
        "market_relative_strength_raw": return120 - benchmark_return120,
        "sma50": _mean(close[-50:]),
        "sma50_lag20": _mean(close[-70:-20]),
        "prior20_high": prior20_high,
        "pivot_gap": close[-1] / prior20_high - 1.0,
        "base_depth20": 1.0 - min(low[-20:]) / max(high[-20:]),
        "range5_to_range20_ratio": range5 / range20 if range20 > 0 else 0.0,
        "atr14": _mean(true_range[-14:]),
        "atr20": _mean(true_range[-20:]),
        "atr60": _mean(true_range[-60:]),
        "amount_ratio_5_to_prior20": ratio,
    }


def _minervini_metrics(
    series: Mapping[str, Sequence[Any]], history: Mapping[str, Any]
) -> dict[str, Any] | None:
    clean = _clean_window(series, 253)
    if clean is None:
        return None
    close, high, low, amount = (
        clean["close"], clean["high"], clean["low"], clean["amount"]
    )
    ratio = _amount_ratio(amount, history)
    if ratio is None:
        return None
    true_range = _true_ranges(high, low, close)
    return {
        "sma50": _mean(close[-50:]),
        "sma150": _mean(close[-150:]),
        "sma200": _mean(close[-200:]),
        "sma200_lag20": _mean(close[-220:-20]),
        "high252": max(high[-252:]),
        "low252": min(low[-252:]),
        "atr20_to_atr60_ratio": _mean(true_range[-20:]) / _mean(true_range[-60:]),
        "amount_ratio_5_to_prior20": ratio,
    }


def _afzal_metrics(
    series: Mapping[str, Sequence[Any]], history: Mapping[str, Any]
) -> dict[str, Any] | None:
    clean = _clean_window(series, 151)
    if clean is None:
        return None
    close, amount = clean["close"], clean["amount"]
    if _amount_ratio(amount, history) is None:
        return None
    return {
        "sma50": _mean(close[-50:]),
        "sma50_lag20": _mean(close[-70:-20]),
        "sma150": _mean(close[-150:]),
    }


def _rolling_amount_ratio(amounts: Sequence[float], index: int) -> float | None:
    if index < 24:
        return None
    recent = _median_positive(amounts[index - 4:index + 1], 4)
    baseline = _median_positive(amounts[index - 24:index - 4], 15)
    if recent is None or baseline is None or baseline <= 0:
        return None
    return recent / baseline


def _oliver_state(
    series: Mapping[str, Sequence[Any]], policy: Mapping[str, Any]
) -> dict[str, Any] | None:
    clean = _clean_window(series, 126)
    if clean is None:
        return None
    close, high, low, amount = (
        clean["close"], clean["high"], clean["low"], clean["amount"]
    )
    ema_fast = _ema(close, int(policy["ema_fast_sessions"]))
    ema_slow = _ema(close, int(policy["ema_slow_sessions"]))
    true_range = _true_ranges(high, low, close)
    atr_length = int(policy["atr_sessions"])
    last_drop: int | None = None
    cycle_start: int | None = None
    crossback_used = False
    state = "NO_SETUP"
    state_day_index = 0
    for index in range(max(25, atr_length), len(close)):
        atr = _mean(true_range[index - atr_length + 1:index + 1])
        if atr <= 0:
            continue
        prior20_high = max(high[index - int(policy["pivot_sessions"]):index])
        prior20_low = min(low[index - int(policy["pivot_sessions"]):index])
        prior10_high = max(
            high[index - int(policy["wedge_pop_pivot_sessions"]):index]
        )
        amount_ratio = _rolling_amount_ratio(amount, index)
        trend_up = (
            ema_fast[index] > ema_slow[index]
            and ema_slow[index] > ema_slow[index - 5]
        )
        downside_extension = (
            ema_fast[index] - close[index]
        ) / atr >= float(policy["wedge_drop_atr_multiple"])
        breakdown = close[index] < prior20_low and ema_fast[index] < ema_slow[index]
        exhausted = trend_up and (
            close[index] - ema_fast[index]
        ) / atr >= float(policy["exhaustion_atr_multiple"])
        wedge_pop = bool(
            last_drop is not None
            and index - last_drop <= int(policy["wedge_pop_after_drop_sessions"])
            and close[index] > prior10_high
            and close[index] >= ema_fast[index]
            and amount_ratio is not None
            and amount_ratio >= float(policy["minimum_wedge_pop_amount_ratio_5_to_prior20"])
        )
        base_break = bool(
            trend_up
            and close[index] > prior20_high
            and amount_ratio is not None
            and amount_ratio >= float(policy["minimum_breakout_amount_ratio_5_to_prior20"])
        )
        first_crossback = bool(
            cycle_start is not None
            and not crossback_used
            and index - cycle_start <= int(policy["first_crossback_after_cycle_sessions"])
            and low[index]
            <= ema_slow[index] * (1.0 + float(policy["first_crossback_touch_tolerance"]))
            and close[index] >= ema_fast[index] >= ema_slow[index]
        )
        if downside_extension or breakdown:
            current = "WEDGE_DROP"
            last_drop = index
            cycle_start = None
            crossback_used = False
        elif exhausted:
            current = "EXHAUSTION_EXTENSION"
        elif wedge_pop:
            current = "WEDGE_POP"
            cycle_start = index
            crossback_used = False
        elif base_break:
            current = "BASE_BREAK"
            cycle_start = index
            crossback_used = False
        elif first_crossback:
            current = "FIRST_CROSSBACK"
            crossback_used = True
        elif trend_up:
            current = "UPTREND_NO_ENTRY"
        else:
            current = "NO_SETUP"
        if current != state:
            state_day_index = index
        state = current
    atr = _mean(true_range[-atr_length:])
    return {
        "cpa_state": state,
        "state_age_sessions": len(close) - 1 - state_day_index,
        "ema10": ema_fast[-1],
        "ema20": ema_slow[-1],
        "extension_atr": (close[-1] - ema_fast[-1]) / atr if atr > 0 else None,
    }


def _market_regime(benchmark: Sequence[float]) -> str:
    close = benchmark[-1]
    sma50, sma200 = _mean(benchmark[-50:]), _mean(benchmark[-200:])
    if close > sma50 > sma200:
        return "RISK_ON"
    if close < sma50 < sma200:
        return "RISK_OFF"
    return "MIXED"


def _rank_arm(
    arm_id: str,
    metrics: Mapping[str, Mapping[str, Any]],
    policy: Mapping[str, Any],
    p3_count: int,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    if arm_id == M1_ARM:
        rules = _mapping(policy["minervini_technical"], "CHAMPION_M1_POLICY_REQUIRED")
        for symbol, metric in metrics.items():
            detail = metric.get("minervini")
            if not isinstance(detail, Mapping):
                continue
            pivot_gap = float(metric["pivot_gap"])
            amount_ratio = float(detail["amount_ratio_5_to_prior20"])
            trend_checks = [
                float(metric["close"]) > float(detail["sma50"])
                > float(detail["sma150"]) > float(detail["sma200"]),
                float(detail["sma200"]) > float(detail["sma200_lag20"]),
                float(metric["close"])
                >= float(rules["minimum_fraction_of_252_high"]) * float(detail["high252"]),
                float(metric["close"])
                >= float(rules["minimum_multiple_of_252_low"]) * float(detail["low252"]),
            ]
            rs_ok = float(metric["relative_strength_percentile"]) >= float(
                rules["minimum_relative_strength_percentile"]
            )
            ready_range = cast(Sequence[float], rules["ready_pivot_gap_range"])
            breakout_range = cast(Sequence[float], rules["breakout_pivot_gap_range"])
            contraction = float(detail["atr20_to_atr60_ratio"]) <= float(
                rules["maximum_atr20_to_atr60_ratio"]
            )
            ready = (
                float(ready_range[0]) <= pivot_gap <= float(ready_range[1])
                and contraction
                and amount_ratio <= float(rules["maximum_ready_amount_ratio_5_to_prior20"])
            )
            breakout = (
                float(breakout_range[0]) < pivot_gap <= float(breakout_range[1])
                and amount_ratio >= float(rules["minimum_breakout_amount_ratio_5_to_prior20"])
            )
            state = "BREAKOUT" if breakout else "VCP_READY" if ready else "NO_SETUP"
            strict = all(trend_checks) and rs_ok and (ready or breakout)
            passed = sum(trend_checks) + int(rs_ok) + int(ready or breakout)
            key = (
                -int(strict), -passed, -int(breakout),
                -float(metric["relative_strength_percentile"]),
                float(detail["atr20_to_atr60_ratio"]), abs(pivot_gap), symbol,
            )
            rows.append({
                "symbol": symbol, "strict_signal": strict, "state": state,
                "rule_pass_count": passed, "rank_key_evidence": {
                    "relative_strength_percentile": metric["relative_strength_percentile"],
                    "atr20_to_atr60_ratio": detail["atr20_to_atr60_ratio"],
                    "pivot_gap": pivot_gap, "amount_ratio_5_to_prior20": amount_ratio,
                }, "_key": key,
            })
    elif arm_id == A1_ARM:
        rules = _mapping(policy["afzal_price_volume"], "CHAMPION_A1_POLICY_REQUIRED")
        for symbol, metric in metrics.items():
            detail = metric.get("afzal")
            if not isinstance(detail, Mapping):
                continue
            pivot_gap = float(metric["pivot_gap"])
            amount_ratio = float(metric["amount_ratio_5_to_prior20"])
            trend = (
                float(metric["close"]) > float(detail["sma50"]) > float(detail["sma150"])
                and float(detail["sma50"]) > float(detail["sma50_lag20"])
            )
            rs_ok = float(metric["relative_strength_percentile"]) >= float(
                rules["minimum_relative_strength_percentile"]
            )
            depth_ok = float(metric["base_depth20"]) <= float(rules["maximum_base_depth_20"])
            compression = float(metric["range5_to_range20_ratio"]) <= float(
                rules["maximum_range5_to_range20_ratio"]
            )
            ready_range = cast(Sequence[float], rules["ready_pivot_gap_range"])
            breakout_range = cast(Sequence[float], rules["breakout_pivot_gap_range"])
            ready = (
                float(ready_range[0]) <= pivot_gap <= float(ready_range[1])
                and compression
                and amount_ratio <= float(rules["maximum_ready_amount_ratio_5_to_prior20"])
            )
            breakout = (
                float(breakout_range[0]) < pivot_gap <= float(breakout_range[1])
                and amount_ratio >= float(rules["minimum_breakout_amount_ratio_5_to_prior20"])
            )
            state = "BASE_BREAK" if breakout else "BASE_READY" if ready else "NO_SETUP"
            checks = (trend, rs_ok, depth_ok, ready or breakout)
            strict = all(checks)
            passed = sum(checks)
            key = (
                -int(strict), -passed, -int(breakout),
                -float(metric["relative_strength_percentile"]),
                float(metric["base_depth20"]), abs(pivot_gap), symbol,
            )
            rows.append({
                "symbol": symbol, "strict_signal": strict, "state": state,
                "rule_pass_count": passed, "rank_key_evidence": {
                    "relative_strength_percentile": metric["relative_strength_percentile"],
                    "base_depth20": metric["base_depth20"],
                    "range5_to_range20_ratio": metric["range5_to_range20_ratio"],
                    "pivot_gap": pivot_gap, "amount_ratio_5_to_prior20": amount_ratio,
                }, "_key": key,
            })
    else:
        require(arm_id == O1_ARM, f"CHAMPION_ARM_UNKNOWN:{arm_id}")
        rules = _mapping(policy["oliver_daily_cpa"], "CHAMPION_O1_POLICY_REQUIRED")
        states = set(cast(Sequence[str], rules["entry_states"]))
        state_priority = {"BASE_BREAK": 3, "WEDGE_POP": 2, "FIRST_CROSSBACK": 1}
        for symbol, metric in metrics.items():
            detail = metric.get("oliver")
            if not isinstance(detail, Mapping):
                continue
            state = str(detail["cpa_state"])
            rs_ok = float(metric["relative_strength_percentile"]) >= float(
                rules["minimum_relative_strength_percentile"]
            )
            strict = state in states and rs_ok
            key = (
                -int(strict), -state_priority.get(state, 0),
                -int(rs_ok), -float(metric["relative_strength_percentile"]),
                int(detail["state_age_sessions"]), symbol,
            )
            rows.append({
                "symbol": symbol, "strict_signal": strict, "state": state,
                "rule_pass_count": int(state in states) + int(rs_ok),
                "rank_key_evidence": {
                    "relative_strength_percentile": metric["relative_strength_percentile"],
                    "state_age_sessions": detail["state_age_sessions"],
                    "extension_atr": detail["extension_atr"],
                }, "_key": key,
            })
    rows.sort(key=lambda row: cast(tuple[Any, ...], row.pop("_key")))
    for index, row in enumerate(rows, start=1):
        row["rank"] = index
    natural = [str(row["symbol"]) for row in rows if row["strict_signal"] is True]
    capacity = [str(row["symbol"]) for row in rows[:p3_count]]
    return {
        "arm_id": arm_id,
        "role": "DETERMINISTIC_PUBLIC_RULE_LEARNING_RECONSTRUCTION",
        "official_or_complete_system": False,
        "eligible_count": len(rows),
        "natural_signal_symbols": natural,
        "natural_signal_count": len(natural),
        "p3_capacity_target_count": p3_count,
        "p3_capacity_ranked_symbols": capacity,
        "p3_capacity_ranked_count": len(capacity),
        "p3_capacity_is_secondary_non_signal_diagnostic": True,
        "ranking": rows,
        "predicted_return": None,
    }


def build_champion_learning_reconstruction(
    *,
    freeze_date: str,
    n0_symbols: Sequence[str],
    p3_symbols: Sequence[str],
    industry_by_symbol: Mapping[str, Mapping[str, Any]],
    benchmark_bars: Sequence[Mapping[str, Any]],
    stock_bars: Mapping[str, Sequence[Mapping[str, Any]]],
    policy: Mapping[str, Any],
) -> dict[str, Any]:
    rules = validate_policy(policy)
    n0, p3 = sorted(set(n0_symbols)), sorted(set(p3_symbols))
    require(
        n0 == list(n0_symbols) and p3 == list(p3_symbols) and set(p3) <= set(n0),
        "CHAMPION_SOURCE_ARMS_INVALID",
    )
    benchmark_dates = [str(row.get("trade_date") or "") for row in benchmark_bars]
    require(
        benchmark_dates == sorted(set(benchmark_dates))
        and len(benchmark_dates) == 321
        and benchmark_dates[-1] == freeze_date
        and all(day <= freeze_date for day in benchmark_dates),
        "CHAMPION_BENCHMARK_CALENDAR_INVALID",
    )
    benchmark_close = [
        _number(row.get("close"), "CHAMPION_BENCHMARK_CLOSE_INVALID")
        for row in benchmark_bars
    ]
    history = _mapping(rules["history"], "CHAMPION_HISTORY_REQUIRED")
    aligned: dict[str, dict[str, list[Any]]] = {}
    base: dict[str, dict[str, Any]] = {}
    exclusions: dict[str, dict[str, str]] = {arm_id: {} for arm_id in ARM_ORDER}
    for symbol in n0:
        raw_rows = stock_bars.get(symbol)
        if raw_rows is None:
            for arm_id in ARM_ORDER:
                exclusions[arm_id][symbol] = "NO_PRICE_ROWS"
            continue
        series = _aligned_bars(list(raw_rows), freeze_date, benchmark_dates, symbol)
        if not series["observed"][-1] or float(series["amount"][-1] or 0.0) <= 0:
            for arm_id in ARM_ORDER:
                exclusions[arm_id][symbol] = "FREEZE_BAR_NOT_OBSERVED_OR_ZERO_AMOUNT"
            continue
        industry = industry_by_symbol.get(symbol)
        industry_code = (
            str(industry.get("industry_code") or "")
            if isinstance(industry, Mapping) else ""
        )
        if not industry_code:
            for arm_id in ARM_ORDER:
                exclusions[arm_id][symbol] = "PIT_INDUSTRY_CLASSIFICATION_MISSING"
            continue
        metric = _base_metrics(series, benchmark_close, history)
        if metric is None:
            for arm_id in ARM_ORDER:
                exclusions[arm_id][symbol] = "INSUFFICIENT_126_SESSION_PRICE_OR_AMOUNT_HISTORY"
            continue
        metric["industry_code"] = industry_code
        metric["minervini"] = _minervini_metrics(series, history)
        metric["afzal"] = _afzal_metrics(series, history)
        metric["oliver"] = _oliver_state(
            series, _mapping(rules["oliver_daily_cpa"], "CHAMPION_O1_POLICY_REQUIRED")
        )
        if metric["minervini"] is None:
            exclusions[M1_ARM][symbol] = "INSUFFICIENT_253_SESSION_PRICE_OR_AMOUNT_HISTORY"
        if metric["afzal"] is None:
            exclusions[A1_ARM][symbol] = "INSUFFICIENT_151_SESSION_PRICE_HISTORY"
        if metric["oliver"] is None:
            exclusions[O1_ARM][symbol] = "INSUFFICIENT_126_SESSION_PRICE_HISTORY"
        aligned[symbol] = series
        base[symbol] = metric
    industry_returns: dict[str, list[float]] = {}
    for metric in base.values():
        industry_returns.setdefault(str(metric["industry_code"]), []).append(
            float(metric["return120"])
        )
    medians = {
        code: statistics.median(values) for code, values in industry_returns.items()
    }
    for metric in base.values():
        metric["industry_relative_strength_raw"] = (
            float(metric["return120"]) - medians[str(metric["industry_code"])]
        )
        metric["dual_relative_strength_raw"] = min(
            float(metric["market_relative_strength_raw"]),
            float(metric["industry_relative_strength_raw"]),
        )
    percentiles = _percentiles({
        symbol: float(metric["dual_relative_strength_raw"])
        for symbol, metric in base.items()
    })
    for symbol, value in percentiles.items():
        base[symbol]["relative_strength_percentile"] = value
    eligible_by_arm = {
        M1_ARM: {
            symbol: metric for symbol, metric in base.items()
            if symbol not in exclusions[M1_ARM]
        },
        A1_ARM: {
            symbol: metric for symbol, metric in base.items()
            if symbol not in exclusions[A1_ARM]
        },
        O1_ARM: {
            symbol: metric for symbol, metric in base.items()
            if symbol not in exclusions[O1_ARM]
        },
    }
    arms = [
        _rank_arm(arm_id, eligible_by_arm[arm_id], rules, len(p3))
        for arm_id in ARM_ORDER
    ]
    input_body = {
        "freeze_date": freeze_date,
        "n0_symbols": n0,
        "p3_symbols": p3,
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
        "market_regime": _market_regime(benchmark_close),
        "market_regime_used_as_gate": False,
        "references": {
            "n0_symbols": n0,
            "n0_count": len(n0),
            "p3_symbols": p3,
            "p3_count": len(p3),
        },
        "arms": arms,
        "metrics_by_symbol": base,
        "coverage_by_arm": {
            arm_id: {
                "native_count": len(n0),
                "eligible_count": len(eligible_by_arm[arm_id]),
                "eligible_fraction": (
                    len(eligible_by_arm[arm_id]) / len(n0) if n0 else 0.0
                ),
                "excluded_count": len(exclusions[arm_id]),
                "excluded_by_reason": {
                    reason: sum(value == reason for value in exclusions[arm_id].values())
                    for reason in sorted(set(exclusions[arm_id].values()))
                },
                "excluded_symbols": exclusions[arm_id],
            }
            for arm_id in ARM_ORDER
        },
        "outcomes_loaded": False,
        "returns_loaded": False,
        "network_calls_made": 0,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "asv3_strategy_runtime_used": False,
        "formal_purchase_enabled": False,
    }
    return {**body, "output_sha256": digest(body)}
