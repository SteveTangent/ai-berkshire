"""PIT market/sector context and non-compensatory leader evidence.

This is a research-scope tool inside the approved Berkshire fork. It never
loads future returns, calls a model, emits a score, or makes a trade decision.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from copy import deepcopy
import json
import math
from pathlib import Path
import statistics
from typing import Any, Mapping, Sequence, cast

from a_share_top10_research import ContractError, digest, require


POLICY_PATH = "config/a_share_sector_leadership_policy.json"
POLICY_SCHEMA = "AshareSectorLeadershipPolicy.v1"
CONTEXT_SCHEMA = "AsharePITSectorContext.v1"
OUTPUT_SCHEMA = "AshareSectorLeadershipMap.v1"
LEADER_LABELS = (
    "STRUCTURAL_FINANCIAL_CANDIDATE",
    "MARKET_RELATIVE_LEADER",
    "DEFENSIVE_LEADER",
)


def _number(value: Any, code: str) -> float:
    if isinstance(value, bool) or value is None:
        raise ContractError(code)
    try:
        parsed = float(cast(str | int | float, value))
    except (TypeError, ValueError) as exc:
        raise ContractError(code) from exc
    require(math.isfinite(parsed), code)
    return parsed


def _mapping(value: Any, code: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ContractError(code)
    return cast(Mapping[str, Any], value)


def validate_policy(value: Any) -> dict[str, Any]:
    policy = deepcopy(dict(_mapping(value, "SECTOR_POLICY_OBJECT_REQUIRED")))
    require(
        set(policy)
        == {
            "schema_version", "policy_id", "authorized_at", "authorization",
            "lookback_sessions", "market_regime", "sector_state",
            "structural_leader", "defensive_leader", "macd", "research_scope",
            "data_quality", "selection_method", "alpha_is_evidence_not_gate",
            "return_based_tuning_allowed", "model_allowed", "formal_purchase_enabled",
        },
        "SECTOR_POLICY_FIELDS_DRIFTED",
    )
    require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy["policy_id"] == "berkshire_sector_leadership_a_v1"
        and bool(policy["authorized_at"] and policy["authorization"])
        and policy["lookback_sessions"] == [20, 60, 120, 252]
        and policy["selection_method"]
        == "sector_state_then_noncompensatory_leader_labels_no_weighted_sum"
        and policy["alpha_is_evidence_not_gate"] is True
        and all(
            policy[field] is False
            for field in (
                "return_based_tuning_allowed", "model_allowed", "formal_purchase_enabled"
            )
        ),
        "SECTOR_POLICY_SEMANTICS_DRIFTED",
    )
    market = _mapping(policy["market_regime"], "SECTOR_MARKET_POLICY_INVALID")
    sector = _mapping(policy["sector_state"], "SECTOR_STATE_POLICY_INVALID")
    structural = _mapping(policy["structural_leader"], "SECTOR_STRUCTURAL_POLICY_INVALID")
    defensive = _mapping(policy["defensive_leader"], "SECTOR_DEFENSIVE_POLICY_INVALID")
    macd = _mapping(policy["macd"], "SECTOR_MACD_POLICY_INVALID")
    scope = _mapping(policy["research_scope"], "SECTOR_SCOPE_POLICY_INVALID")
    quality = _mapping(policy["data_quality"], "SECTOR_QUALITY_POLICY_INVALID")
    require(
        market == {
            "trend_window_sessions": 60,
            "breadth_window_sessions": 60,
            "breadth_midpoint": "0.50",
        }
        and sector == {
            "relative_windows_sessions": [20, 60, 120],
            "primary_windows_sessions": [60, 120],
            "breadth_window_sessions": 60,
            "breadth_midpoint": "0.50",
            "strong_requires_positive_absolute_returns": True,
        }
        and structural == {
            "minimum_strong_pillars": 3,
            "maximum_weak_pillars": 0,
        }
        and defensive == {
            "lookback_sessions": 252,
            "minimum_benchmark_down_days": 20,
            "maximum_downside_capture": "0.80",
        }
        and macd == {
            "fast_sessions": 12,
            "slow_sessions": 26,
            "signal_sessions": 9,
        },
        "SECTOR_POLICY_RULES_DRIFTED",
    )
    require(
        scope["strong_sector_labels"]
        == ["STRUCTURAL_FINANCIAL_CANDIDATE", "MARKET_RELATIVE_LEADER"]
        and scope["add_defensive_in_risk_off"] is True
        and scope["mixed_sector_minimum_distinct_labels"] == 2
        and scope["weak_sector_observation_labels"]
        == ["STRUCTURAL_FINANCIAL_CANDIDATE", "DEFENSIVE_LEADER"]
        and scope["minimum_scope_for_top10"] == 11
        and scope["absolute_agent_scope_maximum"] == 30
        and scope["force_fill"] is False,
        "SECTOR_SCOPE_POLICY_DRIFTED",
    )
    for raw in (
        market["breadth_midpoint"], sector["breadth_midpoint"],
        defensive["maximum_downside_capture"],
        quality["minimum_industry_coverage"],
        quality["minimum_market_factor_history_coverage"],
    ):
        _number(raw, "SECTOR_POLICY_NUMBER_INVALID")
    require(
        quality["formal_industry_scheme"] == "SW2021_L1"
        and quality["formal_sector_price_method"] == "PUBLISHED_INDUSTRY_INDEX",
        "SECTOR_FORMAL_SOURCE_POLICY_DRIFTED",
    )
    return policy


def _date(value: Any) -> str:
    day = str(value).replace("-", "")[:8]
    require(len(day) == 8 and day.isdigit(), "SECTOR_DATE_INVALID")
    return day


def _bars_by_date(bars: Any, freeze_date: str, label: str) -> dict[str, float]:
    require(isinstance(bars, list) and bool(bars), f"{label}_BARS_REQUIRED")
    dates = [_date(row.get("trade_date")) for row in bars if isinstance(row, Mapping)]
    require(len(dates) == len(bars), f"{label}_BAR_SHAPE")
    require(dates == sorted(set(dates)), f"{label}_BAR_DATE_ORDER")
    require(all(day <= freeze_date for day in dates), f"{label}_FUTURE_BAR")
    output: dict[str, float] = {}
    for day, row in zip(dates, bars):
        close = _number(row.get("close"), f"{label}_CLOSE_INVALID")
        require(close > 0, f"{label}_CLOSE_INVALID")
        output[day] = close
    return output


def _aligned(bars: Any, sessions: Sequence[str], freeze_date: str, label: str) -> list[float | None]:
    rows = _bars_by_date(bars, freeze_date, label)
    aligned: list[float | None] = []
    current: float | None = None
    for day in sessions:
        if day in rows:
            current = rows[day]
        aligned.append(current)
    return aligned


def _window(values: Sequence[float | None], sessions: int) -> list[float] | None:
    if len(values) <= sessions:
        return None
    sample = values[-sessions - 1 :]
    return (
        [float(cast(float, value)) for value in sample]
        if all(value is not None for value in sample)
        else None
    )


def _return(values: Sequence[float | None], sessions: int) -> float | None:
    sample = _window(values, sessions)
    return None if sample is None else sample[-1] / sample[0] - 1.0


def _moving_average(values: Sequence[float | None], sessions: int) -> float | None:
    if len(values) < sessions or any(value is None for value in values[-sessions:]):
        return None
    return statistics.mean(float(cast(float, value)) for value in values[-sessions:])


def _max_drawdown(values: Sequence[float | None], sessions: int) -> float | None:
    sample = _window(values, sessions)
    if sample is None:
        return None
    peak = sample[0]
    drawdown = 0.0
    for value in sample:
        peak = max(peak, value)
        drawdown = max(drawdown, 1.0 - value / peak)
    return drawdown


def _downside_capture(
    stock: Sequence[float | None], benchmark: Sequence[float | None], sessions: int
) -> tuple[float | None, int]:
    left, right = _window(stock, sessions), _window(benchmark, sessions)
    if left is None or right is None:
        return None, 0
    stock_returns = [current / prior - 1.0 for prior, current in zip(left, left[1:])]
    benchmark_returns = [current / prior - 1.0 for prior, current in zip(right, right[1:])]
    pairs = [(s, b) for s, b in zip(stock_returns, benchmark_returns) if b < 0]
    denominator = sum(b for _, b in pairs)
    return (sum(s for s, _ in pairs) / denominator if denominator < 0 else None), len(pairs)


def _ema(values: Sequence[float], sessions: int) -> list[float]:
    weight = 2.0 / (sessions + 1.0)
    output = [values[0]]
    for value in values[1:]:
        output.append(value * weight + output[-1] * (1.0 - weight))
    return output


def _macd(values: Sequence[float | None], rules: Mapping[str, Any]) -> dict[str, Any]:
    clean = [float(value) for value in values if value is not None]
    fast, slow, signal = (
        int(rules["fast_sessions"]),
        int(rules["slow_sessions"]),
        int(rules["signal_sessions"]),
    )
    if len(clean) < slow + signal:
        return {"status": "UNKNOWN", "macd": None, "signal": None, "histogram_normalized": None}
    fast_values, slow_values = _ema(clean, fast), _ema(clean, slow)
    line = [left - right for left, right in zip(fast_values, slow_values)]
    signal_values = _ema(line, signal)
    histogram = line[-1] - signal_values[-1]
    return {
        "status": "SUPPORT" if histogram > 0 else "CONFLICT",
        "macd": line[-1],
        "signal": signal_values[-1],
        "histogram_normalized": histogram / clean[-1],
    }


def _stock_metrics(
    values: Sequence[float | None], benchmark: Sequence[float | None], policy: Mapping[str, Any]
) -> dict[str, Any]:
    windows = policy["lookback_sessions"]
    capture, down_days = _downside_capture(
        values, benchmark, policy["defensive_leader"]["lookback_sessions"]
    )
    return {
        "last_close": values[-1],
        "returns": {str(window): _return(values, window) for window in windows},
        "ma60": _moving_average(values, 60),
        "max_drawdown252": _max_drawdown(values, 252),
        "downside_capture252": capture,
        "benchmark_down_days252": down_days,
        "macd": _macd(values, policy["macd"]),
    }


def _financial_key(record: Mapping[str, Any]) -> tuple[Any, ...]:
    metrics = record.get("metrics") or {}
    return (
        -int(record.get("strong_pillar_count") or 0),
        -_number(metrics.get("recent_median_roe_pct"), "STRUCTURAL_ROE_MISSING"),
        -_number(metrics.get("positive_fcf_ratio"), "STRUCTURAL_FCF_MISSING"),
        _number(metrics.get("earnings_variability"), "STRUCTURAL_VARIABILITY_MISSING"),
        str(record["symbol"]),
    )


def _median(values: Sequence[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return statistics.median(known) if known else None


def _difference(left: float | None, right: float | None) -> float | None:
    return None if left is None or right is None else left - right


def build_sector_leadership(
    financial_evidence: Mapping[str, Any],
    context: Mapping[str, Any],
    policy: Mapping[str, Any],
) -> dict[str, Any]:
    rules = validate_policy(policy)
    require(context.get("schema_version") == CONTEXT_SCHEMA, "SECTOR_CONTEXT_SCHEMA")
    freeze_date = _date(context.get("freeze_date"))
    require(_date(financial_evidence.get("freeze_at")) == freeze_date, "SECTOR_FREEZE_MISMATCH")
    classification = _mapping(
        context.get("classification"), "SECTOR_CLASSIFICATION_REQUIRED"
    )
    require(
        set(classification)
        == {"scheme", "level", "snapshot_available_from", "published_at", "source_hash", "point_in_time"}
        and bool(classification["scheme"] and classification["level"])
        and type(classification["point_in_time"]) is bool
        and isinstance(classification["source_hash"], str)
        and len(classification["source_hash"]) == 64,
        "SECTOR_CLASSIFICATION_IDENTITY_INVALID",
    )
    available_from = _date(classification["snapshot_available_from"])
    published_at = _date(classification["published_at"])
    require(
        not classification["point_in_time"]
        or (available_from <= freeze_date and published_at <= freeze_date),
        "SECTOR_CLASSIFICATION_FUTURE_SNAPSHOT",
    )
    industry = _mapping(context.get("industry_by_symbol"), "SECTOR_CONTEXT_MAPS_REQUIRED")
    universe_bars = _mapping(context.get("universe_bars"), "SECTOR_CONTEXT_MAPS_REQUIRED")
    industry_bars = _mapping(context.get("industry_bars"), "SECTOR_CONTEXT_MAPS_REQUIRED")
    for symbol, raw_row in industry.items():
        row = _mapping(raw_row, "SECTOR_INDUSTRY_ROW_INVALID")
        require(
            isinstance(symbol, str)
            and isinstance(row, Mapping)
            and set(row) == {"industry_code", "industry_name"}
            and bool(row["industry_code"] and row["industry_name"]),
            "SECTOR_INDUSTRY_ROW_INVALID",
        )
    benchmark_rows = _bars_by_date(context.get("benchmark_bars"), freeze_date, "BENCHMARK")
    sessions = sorted(benchmark_rows)
    require(sessions[-1] == freeze_date, "SECTOR_BENCHMARK_STALE")
    require(len(sessions) > max(rules["lookback_sessions"]), "SECTOR_BENCHMARK_HISTORY_SHORT")
    benchmark = [benchmark_rows[day] for day in sessions]
    stock_series: dict[str, list[float | None]] = {}
    stock_metrics: dict[str, dict[str, Any]] = {}
    for symbol, bars in universe_bars.items():
        require(isinstance(symbol, str), "SECTOR_SYMBOL_INVALID")
        values = _aligned(bars, sessions, freeze_date, f"STOCK_{symbol}")
        stock_series[symbol] = values
        stock_metrics[symbol] = _stock_metrics(values, benchmark, rules)
    breadth_window = rules["market_regime"]["breadth_window_sessions"]
    # Unclassified native candidates may have valid prices, but adding only that
    # quality-screened subset to the broad-market denominator would bias breadth.
    breadth_known = [
        stock_metrics[symbol]
        for symbol in industry
        if symbol in stock_metrics
        and stock_metrics[symbol]["last_close"] is not None
        and stock_metrics[symbol]["ma60"] is not None
    ]
    market_breadth = (
        sum(item["last_close"] > item["ma60"] for item in breadth_known) / len(breadth_known)
        if breadth_known else None
    )
    benchmark_return60 = _return(benchmark, rules["market_regime"]["trend_window_sessions"])
    benchmark_ma60 = _moving_average(benchmark, breadth_window)
    midpoint = _number(rules["market_regime"]["breadth_midpoint"], "MARKET_BREADTH_MIDPOINT")
    if benchmark_return60 is None or benchmark_ma60 is None or market_breadth is None:
        market_regime = "UNKNOWN"
    elif benchmark[-1] > benchmark_ma60 and market_breadth >= midpoint:
        market_regime = "RISK_ON"
    elif benchmark[-1] < benchmark_ma60 and market_breadth < midpoint:
        market_regime = "RISK_OFF"
    else:
        market_regime = "NEUTRAL"

    members: defaultdict[str, list[str]] = defaultdict(list)
    names: dict[str, str] = {}
    for symbol, raw_row in industry.items():
        row = _mapping(raw_row, "SECTOR_INDUSTRY_ROW_INVALID")
        code = str(row["industry_code"])
        members[code].append(symbol)
        names[code] = str(row["industry_name"])
    sector_price_method = context.get("sector_price_method")
    require(
        sector_price_method in ("PUBLISHED_INDUSTRY_INDEX", "MEDIAN_MEMBER_PROXY"),
        "SECTOR_PRICE_METHOD_INVALID",
    )
    sector_rows: dict[str, dict[str, Any]] = {}
    relative_windows = rules["sector_state"]["relative_windows_sessions"]
    benchmark_returns = {str(window): _return(benchmark, window) for window in relative_windows}
    for code in sorted(members):
        member_metrics = [stock_metrics[symbol] for symbol in members[code] if symbol in stock_metrics]
        if sector_price_method == "PUBLISHED_INDUSTRY_INDEX":
            require(code in industry_bars, f"SECTOR_INDEX_MISSING_{code}")
            sector_series = _aligned(
                industry_bars[code], sessions, freeze_date, f"SECTOR_{code}"
            )
            sector_returns = {str(window): _return(sector_series, window) for window in relative_windows}
        else:
            sector_returns = {
                str(window): _median([item["returns"][str(window)] for item in member_metrics])
                for window in relative_windows
            }
        sector_breadth_known = [item for item in member_metrics if item["last_close"] is not None and item["ma60"] is not None]
        sector_breadth = (
            sum(item["last_close"] > item["ma60"] for item in sector_breadth_known)
            / len(sector_breadth_known)
            if sector_breadth_known else None
        )
        excess = {
            str(window): _difference(
                sector_returns[str(window)], benchmark_returns[str(window)]
            )
            for window in relative_windows
        }
        primary_windows = rules["sector_state"]["primary_windows_sessions"]
        primary = [excess[str(window)] for window in primary_windows]
        primary_absolute = [sector_returns[str(window)] for window in primary_windows]
        sector_midpoint = _number(rules["sector_state"]["breadth_midpoint"], "SECTOR_BREADTH_MIDPOINT")
        if (
            any(value is None for value in primary)
            or any(value is None for value in primary_absolute)
            or sector_breadth is None
        ):
            state = "UNKNOWN"
        elif (
            all(cast(float, value) > 0 for value in primary)
            and all(cast(float, value) > 0 for value in primary_absolute)
            and sector_breadth >= sector_midpoint
        ):
            state = "STRONG"
        elif all(cast(float, value) < 0 for value in primary) and sector_breadth < sector_midpoint:
            state = "WEAK"
        else:
            state = "MIXED"
        sector_rows[code] = {
            "industry_code": code,
            "industry_name": names[code],
            "state": state,
            "member_count": len(members[code]),
            "price_covered_member_count": len(member_metrics),
            "returns": sector_returns,
            "excess_vs_csi300": excess,
            "breadth_above_ma60": sector_breadth,
            "median_member_max_drawdown252": _median(
                [item["max_drawdown252"] for item in member_metrics]
            ),
            "leader_symbols": {label: None for label in LEADER_LABELS},
        }

    financial_records_raw = financial_evidence.get("records")
    require(
        isinstance(financial_records_raw, list)
        and all(isinstance(item, Mapping) for item in financial_records_raw),
        "SECTOR_FINANCIAL_RECORDS_REQUIRED",
    )
    financial_records = cast(list[Mapping[str, Any]], financial_records_raw)
    labels: defaultdict[str, set[str]] = defaultdict(set)
    eligible_by_sector: defaultdict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record in financial_records:
        symbol = str(record.get("symbol"))
        if symbol in industry:
            industry_row = _mapping(industry[symbol], "SECTOR_INDUSTRY_ROW_INVALID")
            eligible_by_sector[str(industry_row["industry_code"])].append(record)
    structural_rules = _mapping(rules["structural_leader"], "SECTOR_STRUCTURAL_POLICY_INVALID")
    defensive_rules = _mapping(rules["defensive_leader"], "SECTOR_DEFENSIVE_POLICY_INVALID")
    for code, records in eligible_by_sector.items():
        structural = []
        for record in records:
            pillar_states = record.get("pillar_states")
            if not isinstance(pillar_states, Mapping):
                continue
            if (
                record.get("native_status") == "PASS_STRICT"
                and int(record.get("strong_pillar_count") or 0)
                >= structural_rules["minimum_strong_pillars"]
                and sum(value == "WEAK" for value in pillar_states.values())
                <= structural_rules["maximum_weak_pillars"]
            ):
                structural.append(record)
        if structural:
            symbol = str(min(structural, key=_financial_key)["symbol"])
            labels[symbol].add("STRUCTURAL_FINANCIAL_CANDIDATE")
            sector_rows[code]["leader_symbols"]["STRUCTURAL_FINANCIAL_CANDIDATE"] = symbol
        market: list[tuple[tuple[float, float, float, str], str]] = []
        defensive: list[tuple[tuple[float, float, str], str]] = []
        sector_returns = sector_rows[code]["returns"]
        sector_drawdown = sector_rows[code]["median_member_max_drawdown252"]
        for record in records:
            symbol = str(record["symbol"])
            metrics = stock_metrics.get(symbol)
            if metrics is None:
                continue
            excess60 = None if metrics["returns"]["60"] is None or sector_returns["60"] is None else metrics["returns"]["60"] - sector_returns["60"]
            excess120 = None if metrics["returns"]["120"] is None or sector_returns["120"] is None else metrics["returns"]["120"] - sector_returns["120"]
            if (
                excess60 is not None and excess120 is not None
                and excess60 > 0 and excess120 > 0
                and metrics["last_close"] is not None and metrics["ma60"] is not None
                and metrics["last_close"] > metrics["ma60"]
            ):
                return20 = metrics["returns"]["20"]
                market.append(((-excess60, -excess120, -(return20 if return20 is not None else -1e9), symbol), symbol))
            capture = metrics["downside_capture252"]
            drawdown = metrics["max_drawdown252"]
            if (
                capture is not None and drawdown is not None and sector_drawdown is not None
                and metrics["benchmark_down_days252"] >= defensive_rules["minimum_benchmark_down_days"]
                and capture <= _number(defensive_rules["maximum_downside_capture"], "DOWNSIDE_CAPTURE_LIMIT")
                and drawdown <= sector_drawdown
            ):
                defensive.append(((capture, drawdown, symbol), symbol))
        if market:
            symbol = min(market)[1]
            labels[symbol].add("MARKET_RELATIVE_LEADER")
            sector_rows[code]["leader_symbols"]["MARKET_RELATIVE_LEADER"] = symbol
        if defensive:
            symbol = min(defensive)[1]
            labels[symbol].add("DEFENSIVE_LEADER")
            sector_rows[code]["leader_symbols"]["DEFENSIVE_LEADER"] = symbol

    company_rows = []
    research_symbols: list[str] = []
    observation_symbols: list[str] = []
    scope_rules = _mapping(rules["research_scope"], "SECTOR_SCOPE_POLICY_INVALID")
    for record in sorted(financial_records, key=lambda item: str(item.get("symbol"))):
        symbol = str(record["symbol"])
        industry_row = industry.get(symbol)
        metrics = stock_metrics.get(symbol)
        leader_labels = sorted(labels[symbol])
        if industry_row is None:
            sector_code, sector_name, sector_state = None, None, "UNKNOWN"
            sector_return = None
        else:
            typed_industry_row = _mapping(industry_row, "SECTOR_INDUSTRY_ROW_INVALID")
            sector_code = str(typed_industry_row["industry_code"])
            sector_name = str(typed_industry_row["industry_name"])
            sector_state = sector_rows[sector_code]["state"]
            sector_return = sector_rows[sector_code]["returns"]
        if metrics is None or sector_return is None:
            factor = {"status": "UNKNOWN", "trend_support": None, "relative_support": None}
        else:
            trend = bool(
                metrics["returns"]["60"] is not None
                and metrics["returns"]["60"] > 0
                and metrics["last_close"] is not None
                and metrics["ma60"] is not None
                and metrics["last_close"] > metrics["ma60"]
            )
            relative = bool(
                metrics["returns"]["60"] is not None and sector_return["60"] is not None
                and metrics["returns"]["120"] is not None and sector_return["120"] is not None
                and metrics["returns"]["60"] > sector_return["60"]
                and metrics["returns"]["120"] > sector_return["120"]
            )
            factor = {
                "status": "SUPPORT" if trend and relative else "WEAK" if not trend and not relative else "CONFLICT",
                "trend_support": trend,
                "relative_support": relative,
            }
        disposition = "NOT_SELECTED"
        selected = set(leader_labels)
        if sector_state == "STRONG" and selected.intersection(scope_rules["strong_sector_labels"]):
            disposition = "RESEARCH"
        elif (
            sector_state == "STRONG" and market_regime == "RISK_OFF"
            and scope_rules["add_defensive_in_risk_off"]
            and "DEFENSIVE_LEADER" in selected
        ):
            disposition = "RESEARCH"
        elif sector_state == "MIXED" and len(selected) >= scope_rules["mixed_sector_minimum_distinct_labels"]:
            disposition = "RESEARCH"
        elif sector_state == "WEAK" and set(scope_rules["weak_sector_observation_labels"]) <= selected:
            disposition = "OBSERVE_WEAK_SECTOR_LEADER"
        elif sector_state == "UNKNOWN":
            disposition = "DEFER_DATA_GAP"
        if disposition == "RESEARCH":
            research_symbols.append(symbol)
        elif disposition == "OBSERVE_WEAK_SECTOR_LEADER":
            observation_symbols.append(symbol)
        company_rows.append({
            "symbol": symbol,
            "name": record.get("name", ""),
            "industry_code": sector_code,
            "industry_name": sector_name,
            "sector_state": sector_state,
            "leader_labels": leader_labels,
            "moat_verification": "REQUIRED_FROM_INDUSTRY_RESEARCHER" if "STRUCTURAL_FINANCIAL_CANDIDATE" in selected else "NOT_ASSESSED",
            "factor_confirmation": factor,
            "macd": None if metrics is None else metrics["macd"],
            "price_metrics": metrics,
            "research_disposition": disposition,
            "financial_evidence_sha256": digest(record),
        })
    research_symbols.sort()
    observation_symbols.sort()
    minimum = scope_rules["minimum_scope_for_top10"]
    maximum = scope_rules["absolute_agent_scope_maximum"]
    if len(research_symbols) < minimum:
        scope_status = "INSUFFICIENT_SCOPE_FOR_TOP10"
    elif len(research_symbols) > maximum:
        scope_status = "REQUIRES_CAPACITY_REVIEW_NO_AUTOMATIC_TRUNCATION"
    else:
        scope_status = "READY"
    eligible_symbols = {str(record["symbol"]) for record in financial_records}
    industry_coverage = len(eligible_symbols.intersection(industry)) / len(eligible_symbols) if eligible_symbols else 0.0
    current_price_covered_symbols = {
        symbol
        for symbol, metrics in stock_metrics.items()
        if metrics["last_close"] is not None
    }
    return120_history_covered_symbols = {
        symbol
        for symbol, metrics in stock_metrics.items()
        if metrics["returns"]["120"] is not None
    }
    drawdown252_history_covered_symbols = {
        symbol
        for symbol, metrics in stock_metrics.items()
        if metrics["max_drawdown252"] is not None
    }
    factor_history_covered_symbols = {
        symbol
        for symbol, metrics in stock_metrics.items()
        if metrics["returns"]["120"] is not None
        and metrics["max_drawdown252"] is not None
    }
    def eligible_coverage(symbols: set[str]) -> tuple[int, float]:
        count = len(eligible_symbols.intersection(symbols))
        return count, count / len(eligible_symbols) if eligible_symbols else 0.0

    current_price_count, current_price_coverage = eligible_coverage(
        current_price_covered_symbols
    )
    return120_count, return120_coverage = eligible_coverage(
        return120_history_covered_symbols
    )
    drawdown252_count, drawdown252_coverage = eligible_coverage(
        drawdown252_history_covered_symbols
    )
    factor_history_count, factor_history_coverage = eligible_coverage(
        factor_history_covered_symbols
    )
    quality = _mapping(rules["data_quality"], "SECTOR_QUALITY_POLICY_INVALID")
    formal_data_ready = bool(
        classification["point_in_time"] is True
        and classification["scheme"] == quality["formal_industry_scheme"]
        and sector_price_method == quality["formal_sector_price_method"]
        and industry_coverage >= _number(quality["minimum_industry_coverage"], "INDUSTRY_COVERAGE_LIMIT")
        and factor_history_coverage
        >= _number(
            quality["minimum_market_factor_history_coverage"],
            "PRICE_HISTORY_COVERAGE_LIMIT",
        )
    )
    result = {
        "schema_version": OUTPUT_SCHEMA,
        "posture": "BERKSHIRE_RESEARCH_SCOPE_EVIDENCE_NOT_RETURN_RANK_OR_TRADE",
        "freeze_date": freeze_date,
        "policy": rules,
        "policy_sha256": digest(rules),
        "financial_evidence_sha256": digest(financial_evidence),
        "context_sha256": digest(context),
        "classification": dict(classification),
        "sector_price_method": sector_price_method,
        "market": {
            "regime": market_regime,
            "benchmark": "000300.SH_PRICE_INDEX",
            "benchmark_returns": benchmark_returns,
            "benchmark_above_ma60": None if benchmark_ma60 is None else benchmark[-1] > benchmark_ma60,
            "universe_breadth_above_ma60": market_breadth,
            "breadth_covered_count": len(breadth_known),
        },
        "coverage": {
            "native_eligible_count": len(eligible_symbols),
            "industry_classified_count": len(eligible_symbols.intersection(industry)),
            "industry_coverage": industry_coverage,
            "current_price_covered_count": current_price_count,
            "current_price_coverage": current_price_coverage,
            "return120_history_covered_count": return120_count,
            "return120_history_coverage": return120_coverage,
            "drawdown252_history_covered_count": drawdown252_count,
            "drawdown252_history_coverage": drawdown252_coverage,
            "market_factor_history_covered_count": factor_history_count,
            "market_factor_history_coverage": factor_history_coverage,
        },
        "sectors": [sector_rows[code] for code in sorted(sector_rows)],
        "companies": company_rows,
        "research_symbols": research_symbols,
        "observation_symbols": observation_symbols,
        "research_scope_status": scope_status,
        "formal_data_ready": formal_data_ready,
        "ready_for_paid_agents": formal_data_ready and scope_status == "READY",
        "leader_labels_are_evidence_not_scores": True,
        "factor_confirmation_is_not_validated_alpha": True,
        "rank": None,
        "predicted_return": None,
        "returns_loaded": False,
        "model_calls_made": 0,
        "formal_purchase_enabled": False,
    }
    result["output_sha256"] = digest(result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--financial-evidence", required=True, type=Path)
    parser.add_argument("--context", required=True, type=Path)
    parser.add_argument("--policy", type=Path, default=Path(POLICY_PATH))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        require(not args.output.exists(), "SECTOR_OUTPUT_EXISTS")
        financial = json.loads(args.financial_evidence.read_text(encoding="utf-8"))
        context = json.loads(args.context.read_text(encoding="utf-8"))
        policy = json.loads(args.policy.read_text(encoding="utf-8"))
        result = build_sector_leadership(financial, context, policy)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, json.JSONDecodeError, ContractError) as exc:
        print(f"BLOCKED: {exc}")
        return 2
    print(json.dumps({
        "status": "completed", "freeze_date": result["freeze_date"],
        "research_count": len(result["research_symbols"]),
        "observation_count": len(result["observation_symbols"]),
        "research_scope_status": result["research_scope_status"],
        "formal_data_ready": result["formal_data_ready"],
        "output_sha256": result["output_sha256"],
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
