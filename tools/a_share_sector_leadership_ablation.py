"""Six-arm development ablation for the Berkshire sector research scope.

The frozen policy-A implementation remains the baseline owner. This module
reuses its PIT inputs and calculations, changes only admission semantics, and
never reads outcomes, calls a model, ranks a Top10, or emits a trade action.
"""
from __future__ import annotations

from copy import deepcopy
import argparse
import json
import math
from pathlib import Path
import statistics
from typing import Any, Mapping, Sequence, cast

import a_share_sector_leadership as baseline
from a_share_top10_research import ContractError, digest, require


POLICY_PATH = "config/a_share_sector_leadership_ablation_policy.json"
POLICY_SCHEMA = "AshareSectorLeadershipAblationPolicy.v1"
OUTPUT_SCHEMA = "AshareSectorLeadershipSixArmAblation.v1"
ARM_OUTPUT_SCHEMA = "AshareSectorLeadershipArm.v1"
ARM_ORDER = (
    "R0_CURRENT_A",
    "R1_STRUCTURAL_SOFT",
    "R2_NO_MARKET_RELATIVE_ADMISSION",
    "R3_NO_DEFENSIVE_ADMISSION",
    "R4_SINGLE_RELATIVE_TREND",
    "R5_MINIMAL_REVISED",
)
RELATIVE_LABEL = "TIME_SERIES_RELATIVE_LEADER"


def _mapping(value: Any, code: str) -> Mapping[str, Any]:
    require(isinstance(value, Mapping), code)
    return cast(Mapping[str, Any], value)


def validate_policy(value: Any) -> dict[str, Any]:
    policy = deepcopy(dict(_mapping(value, "ABLATION_POLICY_OBJECT_REQUIRED")))
    require(
        set(policy)
        == {
            "schema_version",
            "policy_id",
            "authorized_at",
            "posture",
            "baseline_policy_id",
            "relative_trend",
            "arms",
            "scope",
            "returns_loaded",
            "model_allowed",
            "automatic_retry_allowed",
            "fallback_allowed",
            "formal_purchase_enabled",
        },
        "ABLATION_POLICY_FIELDS_DRIFTED",
    )
    require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy["policy_id"] == "berkshire_sector_leadership_six_arm_v1"
        and policy["posture"]
        == "DEVELOPMENT_ABLATION_NOT_CURRENT_ARCHITECTURE_OR_ALPHA_PROOF"
        and policy["baseline_policy_id"] == "berkshire_sector_leadership_a_v1"
        and bool(policy["authorized_at"])
        and all(
            policy[field] is False
            for field in (
                "returns_loaded",
                "model_allowed",
                "automatic_retry_allowed",
                "fallback_allowed",
                "formal_purchase_enabled",
            )
        ),
        "ABLATION_POLICY_IDENTITY_DRIFTED",
    )
    trend = _mapping(policy["relative_trend"], "ABLATION_TREND_POLICY_INVALID")
    require(
        trend
        == {
            "method": "INDUSTRY_RELATIVE_LOG_RETURN_CONSISTENCY",
            "lookback_sessions": 120,
            "minimum_direction": "POSITIVE_CUMULATIVE_RELATIVE_LOG_RETURN",
            "ranking": "MEAN_OVER_SAMPLE_STDEV_DESC_THEN_CUMULATIVE_DESC_THEN_SYMBOL",
            "statistical_significance_claim_allowed": False,
        },
        "ABLATION_TREND_POLICY_DRIFTED",
    )
    scope = _mapping(policy["scope"], "ABLATION_SCOPE_POLICY_INVALID")
    require(
        scope
        == {
            "minimum_for_top10": 11,
            "maximum_for_paid_research": 30,
            "force_fill": False,
            "automatic_truncation": False,
        },
        "ABLATION_SCOPE_POLICY_DRIFTED",
    )
    arms = policy["arms"]
    require(
        isinstance(arms, list)
        and tuple(item.get("arm_id") for item in arms if isinstance(item, Mapping))
        == ARM_ORDER,
        "ABLATION_ARM_ORDER_DRIFTED",
    )
    expected_fields = {
        "arm_id",
        "role",
        "market_label_source",
        "structural_admits_strong_alone",
        "structural_counts_for_mixed",
        "defensive_admits_strong_risk_off",
        "defensive_counts_for_mixed",
        "weak_structural_defensive_observation",
    }
    for arm in arms:
        require(
            isinstance(arm, Mapping)
            and set(arm) == expected_fields
            and arm["market_label_source"]
            in {"CURRENT", "DISABLED", "RELATIVE_TREND_120"}
            and all(
                type(arm[field]) is bool
                for field in expected_fields
                - {"arm_id", "role", "market_label_source"}
            ),
            "ABLATION_ARM_INVALID",
        )
    require(arms[0]["role"] == "FROZEN_BASELINE", "ABLATION_BASELINE_ROLE_DRIFTED")
    require(
        arms[-1]["role"] == "PRESPECIFIED_PRIMARY_CANDIDATE",
        "ABLATION_PRIMARY_ROLE_DRIFTED",
    )
    return policy


def _relative_trend(
    stock: Sequence[float | None],
    industry: Sequence[float | None],
    sessions: int,
) -> dict[str, Any]:
    left, right = baseline._window(stock, sessions), baseline._window(industry, sessions)
    if left is None or right is None:
        return {
            "status": "UNKNOWN",
            "lookback_sessions": sessions,
            "cumulative_relative_log_return": None,
            "relative_log_return_mean": None,
            "relative_log_return_stdev": None,
            "consistency": None,
            "positive_direction": None,
        }
    daily = [
        math.log(stock_now / stock_before) - math.log(sector_now / sector_before)
        for stock_before, stock_now, sector_before, sector_now in zip(
            left,
            left[1:],
            right,
            right[1:],
        )
    ]
    deviation = statistics.stdev(daily)
    if deviation <= 1e-12:
        return {
            "status": "UNKNOWN",
            "lookback_sessions": sessions,
            "cumulative_relative_log_return": sum(daily),
            "relative_log_return_mean": statistics.mean(daily),
            "relative_log_return_stdev": deviation,
            "consistency": None,
            "positive_direction": sum(daily) > 0,
        }
    cumulative = sum(daily)
    mean = statistics.mean(daily)
    return {
        "status": "KNOWN",
        "lookback_sessions": sessions,
        "cumulative_relative_log_return": cumulative,
        "relative_log_return_mean": mean,
        "relative_log_return_stdev": deviation,
        "consistency": mean / deviation,
        "positive_direction": cumulative > 0,
    }


def _relative_trend_map(
    financial_evidence: Mapping[str, Any],
    context: Mapping[str, Any],
    policy: Mapping[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    freeze_date = str(context["freeze_date"])
    benchmark_rows = baseline._bars_by_date(
        context.get("benchmark_bars"), freeze_date, "ABLATION_BENCHMARK"
    )
    sessions = sorted(benchmark_rows)
    industry_by_symbol = _mapping(
        context.get("industry_by_symbol"), "ABLATION_INDUSTRY_MAP_REQUIRED"
    )
    universe_bars = _mapping(
        context.get("universe_bars"), "ABLATION_UNIVERSE_BARS_REQUIRED"
    )
    industry_bars = _mapping(
        context.get("industry_bars"), "ABLATION_INDUSTRY_BARS_REQUIRED"
    )
    require(
        context.get("sector_price_method") == "PUBLISHED_INDUSTRY_INDEX",
        "ABLATION_PUBLISHED_INDUSTRY_INDEX_REQUIRED",
    )
    lookback = int(policy["relative_trend"]["lookback_sessions"])
    sector_series: dict[str, list[float | None]] = {}
    for raw in industry_by_symbol.values():
        row = _mapping(raw, "ABLATION_INDUSTRY_ROW_INVALID")
        code = str(row["industry_code"])
        if code not in sector_series:
            require(code in industry_bars, f"ABLATION_INDUSTRY_INDEX_MISSING_{code}")
            sector_series[code] = baseline._aligned(
                industry_bars[code], sessions, freeze_date, f"ABLATION_SECTOR_{code}"
            )
    evidence: dict[str, dict[str, Any]] = {}
    candidates: dict[str, list[tuple[tuple[float, float, str], str]]] = {}
    raw_records = financial_evidence.get("records")
    require(isinstance(raw_records, list), "ABLATION_FINANCIAL_RECORDS_REQUIRED")
    records = cast(list[Any], raw_records)
    for raw_record in records:
        record = _mapping(raw_record, "ABLATION_FINANCIAL_RECORD_INVALID")
        symbol = str(record["symbol"])
        raw_industry = industry_by_symbol.get(symbol)
        bars = universe_bars.get(symbol)
        if raw_industry is None or bars is None:
            evidence[symbol] = {
                "status": "UNKNOWN",
                "lookback_sessions": lookback,
                "cumulative_relative_log_return": None,
                "relative_log_return_mean": None,
                "relative_log_return_stdev": None,
                "consistency": None,
                "positive_direction": None,
            }
            continue
        industry_row = _mapping(raw_industry, "ABLATION_INDUSTRY_ROW_INVALID")
        code = str(industry_row["industry_code"])
        stock = baseline._aligned(
            bars, sessions, freeze_date, f"ABLATION_STOCK_{symbol}"
        )
        item = _relative_trend(stock, sector_series[code], lookback)
        evidence[symbol] = item
        if item["status"] == "KNOWN" and item["positive_direction"] is True:
            key = (
                -float(item["consistency"]),
                -float(item["cumulative_relative_log_return"]),
                symbol,
            )
            candidates.setdefault(code, []).append((key, symbol))
    leaders = {
        code: min(rows)[1]
        for code, rows in candidates.items()
        if rows
    }
    return evidence, leaders


def _disposition(
    *,
    sector_state: str,
    market_regime: str,
    structural: bool,
    market: bool,
    defensive: bool,
    arm: Mapping[str, Any],
) -> tuple[str, list[str]]:
    admission: list[str] = []
    if structural and arm["structural_admits_strong_alone"]:
        admission.append("STRUCTURAL_FINANCIAL_CANDIDATE")
    if market:
        admission.append(
            RELATIVE_LABEL
            if arm["market_label_source"] == "RELATIVE_TREND_120"
            else "MARKET_RELATIVE_LEADER"
        )
    if defensive and arm["defensive_admits_strong_risk_off"]:
        admission.append("DEFENSIVE_LEADER")
    if sector_state == "STRONG":
        if structural and arm["structural_admits_strong_alone"]:
            return "RESEARCH", admission
        if market:
            return "RESEARCH", admission
        if (
            market_regime == "RISK_OFF"
            and defensive
            and arm["defensive_admits_strong_risk_off"]
        ):
            return "RESEARCH", admission
    elif sector_state == "MIXED":
        distinct = sum(
            (
                structural and arm["structural_counts_for_mixed"],
                market,
                defensive and arm["defensive_counts_for_mixed"],
            )
        )
        if distinct >= 2:
            return "RESEARCH", admission
    elif sector_state == "WEAK":
        if (
            structural
            and defensive
            and arm["weak_structural_defensive_observation"]
        ):
            return "OBSERVE_WEAK_SECTOR_LEADER", admission
    elif sector_state == "UNKNOWN":
        return "DEFER_DATA_GAP", admission
    return "NOT_SELECTED", admission


def _scope_status(count: int, scope: Mapping[str, Any]) -> str:
    if count < int(scope["minimum_for_top10"]):
        return "INSUFFICIENT_SCOPE_FOR_TOP10"
    if count > int(scope["maximum_for_paid_research"]):
        return "REQUIRES_CAPACITY_REVIEW_NO_AUTOMATIC_TRUNCATION"
    return "READY"


def build_six_arm_ablation(
    financial_evidence: Mapping[str, Any],
    context: Mapping[str, Any],
    baseline_policy: Mapping[str, Any],
    ablation_policy: Mapping[str, Any],
) -> dict[str, Any]:
    rules = validate_policy(ablation_policy)
    frozen = baseline.build_sector_leadership(
        financial_evidence, context, baseline_policy
    )
    require(
        frozen["policy"]["policy_id"] == rules["baseline_policy_id"],
        "ABLATION_BASELINE_POLICY_MISMATCH",
    )
    trend_evidence, trend_leaders = _relative_trend_map(
        financial_evidence, context, rules
    )
    scope = _mapping(rules["scope"], "ABLATION_SCOPE_POLICY_INVALID")
    market_regime = str(frozen["market"]["regime"])
    arms: list[dict[str, Any]] = []
    for arm in rules["arms"]:
        companies: list[dict[str, Any]] = []
        research: list[str] = []
        observations: list[str] = []
        for base_company in frozen["companies"]:
            company = deepcopy(base_company)
            symbol = str(company["symbol"])
            baseline_labels = list(company.get("leader_labels") or [])
            structural = "STRUCTURAL_FINANCIAL_CANDIDATE" in baseline_labels
            defensive = "DEFENSIVE_LEADER" in baseline_labels
            source = arm["market_label_source"]
            if source == "CURRENT":
                market = "MARKET_RELATIVE_LEADER" in baseline_labels
            elif source == "RELATIVE_TREND_120":
                market = (
                    company.get("industry_code") is not None
                    and trend_leaders.get(str(company["industry_code"])) == symbol
                )
            else:
                market = False
            arm_labels = [
                label
                for label in baseline_labels
                if label != "MARKET_RELATIVE_LEADER"
                or source == "CURRENT"
            ]
            if source == "RELATIVE_TREND_120" and market:
                arm_labels.append(RELATIVE_LABEL)
            disposition, admission_labels = _disposition(
                sector_state=str(company["sector_state"]),
                market_regime=market_regime,
                structural=structural,
                market=market,
                defensive=defensive,
                arm=arm,
            )
            if disposition == "RESEARCH":
                research.append(symbol)
            elif disposition == "OBSERVE_WEAK_SECTOR_LEADER":
                observations.append(symbol)
            company["baseline_leader_labels"] = baseline_labels
            company["arm_leader_labels"] = sorted(arm_labels)
            company["admission_labels"] = sorted(admission_labels)
            company["relative_trend_evidence"] = trend_evidence.get(symbol)
            company["research_disposition"] = disposition
            companies.append(company)
        research.sort()
        observations.sort()
        status = _scope_status(len(research), scope)
        output = {
            "schema_version": ARM_OUTPUT_SCHEMA,
            "arm_id": arm["arm_id"],
            "role": arm["role"],
            "arm_policy": dict(arm),
            "freeze_date": frozen["freeze_date"],
            "market_regime": market_regime,
            "research_symbols": research,
            "observation_symbols": observations,
            "research_scope_status": status,
            "companies": companies,
            "baseline_output_sha256": frozen["output_sha256"],
            "returns_loaded": False,
            "model_calls_made": 0,
            "rank": None,
            "predicted_return": None,
            "formal_purchase_enabled": False,
        }
        output["output_sha256"] = digest(output)
        arms.append(output)
    require(
        arms[0]["research_symbols"] == frozen["research_symbols"]
        and arms[0]["observation_symbols"] == frozen["observation_symbols"],
        "ABLATION_R0_BASELINE_IDENTITY_FAILED",
    )
    result = {
        "schema_version": OUTPUT_SCHEMA,
        "posture": rules["posture"],
        "freeze_date": frozen["freeze_date"],
        "policy": rules,
        "policy_sha256": digest(rules),
        "baseline": frozen,
        "relative_trend_leaders_by_industry": trend_leaders,
        "arms": arms,
        "arm_order": list(ARM_ORDER),
        "returns_loaded": False,
        "model_calls_made": 0,
        "automatic_retry_count": 0,
        "fallback_count": 0,
        "formal_purchase_enabled": False,
    }
    result["output_sha256"] = digest(result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--financial-evidence", required=True, type=Path)
    parser.add_argument("--context", required=True, type=Path)
    parser.add_argument(
        "--baseline-policy", type=Path, default=Path(baseline.POLICY_PATH)
    )
    parser.add_argument("--ablation-policy", type=Path, default=Path(POLICY_PATH))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        require(not args.output.exists(), "ABLATION_OUTPUT_EXISTS")
        result = build_six_arm_ablation(
            json.loads(args.financial_evidence.read_text(encoding="utf-8")),
            json.loads(args.context.read_text(encoding="utf-8")),
            json.loads(args.baseline_policy.read_text(encoding="utf-8")),
            json.loads(args.ablation_policy.read_text(encoding="utf-8")),
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except (OSError, json.JSONDecodeError, ContractError) as exc:
        print(f"BLOCKED: {exc}")
        return 2
    print(
        json.dumps(
            {
                "status": "completed",
                "freeze_date": result["freeze_date"],
                "arm_counts": {
                    arm["arm_id"]: len(arm["research_symbols"])
                    for arm in result["arms"]
                },
                "output_sha256": result["output_sha256"],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
