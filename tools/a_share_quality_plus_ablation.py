"""Two-arm post-native Quality-Plus capacity ablation.

The native Berkshire screen and the frozen current S/M/D arm remain unchanged.
This module adds two development-only research scopes and never reads outcomes,
calls a model, ranks a Top10, or emits a trade action.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation
import argparse
import json
from pathlib import Path
from typing import Any, Mapping, Sequence, cast

import a_share_pit_quality_screen as native_screen
import a_share_sector_evidence_scope as scope_tool
import a_share_sector_leadership as leadership
from a_share_top10_research import ContractError, digest, require


POLICY_PATH = "config/a_share_quality_plus_ablation_policy.json"
POLICY_SCHEMA = "AshareQualityPlusAblationPolicy.v1"
OUTPUT_SCHEMA = "AshareQualityPlusTwoArmAblation.v1"
DIRECT_ARM = "Q1_QUALITY_PLUS_DIRECT"
MODERATE_SMD_ARM = "Q2_MODERATE_QUALITY_PLUS_SMD"
REFERENCE_ARMS = ("N0_NATIVE_ELIGIBLE", "L0_ALL_CURRENT_SMD")


def _mapping(value: Any, code: str) -> Mapping[str, Any]:
    require(isinstance(value, Mapping), code)
    return cast(Mapping[str, Any], value)


def _number(value: Any, code: str) -> Decimal:
    require(value is not None and not isinstance(value, bool), code)
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ContractError(code) from exc
    require(parsed.is_finite(), code)
    return parsed


def validate_policy(value: Any) -> dict[str, Any]:
    policy = deepcopy(dict(_mapping(value, "QUALITY_PLUS_POLICY_REQUIRED")))
    require(
        set(policy)
        == {
            "schema_version", "policy_id", "authorized_at", "authorization",
            "posture", "reference_arms", "target_scope", "direct",
            "moderate_then_smd", "return_based_tuning_allowed", "model_allowed",
            "agent_allowed", "automatic_retry_allowed", "fallback_allowed",
            "formal_purchase_enabled",
        },
        "QUALITY_PLUS_POLICY_FIELDS_DRIFTED",
    )
    require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy["policy_id"] == "berkshire_quality_plus_two_arm_v1"
        and policy["posture"]
        == "DEVELOPMENT_ABLATION_NOT_CURRENT_ARCHITECTURE_OR_ALPHA_PROOF"
        and bool(policy["authorized_at"] and policy["authorization"])
        and tuple(policy["reference_arms"]) == REFERENCE_ARMS,
        "QUALITY_PLUS_POLICY_IDENTITY_DRIFTED",
    )
    require(
        all(
            policy[field] is False
            for field in (
                "return_based_tuning_allowed", "model_allowed", "agent_allowed",
                "automatic_retry_allowed", "fallback_allowed",
                "formal_purchase_enabled",
            )
        ),
        "QUALITY_PLUS_SAFETY_DRIFTED",
    )
    target = _mapping(policy["target_scope"], "QUALITY_PLUS_TARGET_INVALID")
    require(
        target
        == {
            "preferred_minimum": 35,
            "preferred_maximum": 45,
            "force_fill": False,
            "automatic_truncation": False,
        },
        "QUALITY_PLUS_TARGET_DRIFTED",
    )
    direct = _mapping(policy["direct"], "QUALITY_PLUS_DIRECT_INVALID")
    require(
        set(direct)
        == {
            "arm_id", "native_status", "interest_na_allowed", "checks",
            "capacity_calibration",
        }
        and direct["arm_id"] == DIRECT_ARM
        and direct["native_status"] == "PASS_STRICT"
        and direct["interest_na_allowed"] is True
        and direct["capacity_calibration"] == "COUNTS_ONLY_NO_OUTCOMES",
        "QUALITY_PLUS_DIRECT_DRIFTED",
    )
    checks = _mapping(direct["checks"], "QUALITY_PLUS_CHECKS_INVALID")
    expected_checks = {
        "ten_year_average_roe": (">=", "15"),
        "five_year_cumulative_free_cash_flow": (">", "0"),
        "interest_coverage": (">=", "5"),
        "five_year_average_gross_margin": (">=", "25"),
        "five_year_average_ocf_to_net_profit": (">=", "1"),
        "ten_year_average_net_margin": (">=", "10"),
        "five_year_adjusted_share_dilution": ("<=", "10"),
    }
    require(set(checks) == set(expected_checks), "QUALITY_PLUS_CHECK_SET_DRIFTED")
    for metric, expected in expected_checks.items():
        rule = _mapping(checks[metric], "QUALITY_PLUS_CHECK_RULE_INVALID")
        require(
            set(rule) == {"operator", "value"}
            and (rule["operator"], rule["value"]) == expected,
            "QUALITY_PLUS_CHECK_RULE_DRIFTED",
        )
        _number(rule["value"], "QUALITY_PLUS_CHECK_VALUE_INVALID")
    moderate = _mapping(
        policy["moderate_then_smd"], "QUALITY_PLUS_MODERATE_INVALID"
    )
    require(
        moderate
        == {
            "arm_id": MODERATE_SMD_ARM,
            "native_status": "PASS_STRICT",
            "minimum_strong_pillars": 2,
            "maximum_weak_pillars": 0,
            "severe_recent_deterioration_allowed": False,
            "representatives_per_industry": {
                "structural": 1,
                "market_relative": 1,
                "defensive": 1,
            },
            "selection_method": (
                "RECOMPUTE_CURRENT_SMD_INSIDE_MODERATE_POOL_NO_WEIGHTED_SUM"
            ),
        },
        "QUALITY_PLUS_MODERATE_DRIFTED",
    )
    return policy


def _compare(value: Decimal, operator: str, threshold: Decimal) -> bool:
    return {
        ">=": value >= threshold,
        ">": value > threshold,
        "<=": value <= threshold,
    }[operator]


def _passes_direct(row: Mapping[str, Any], policy: Mapping[str, Any]) -> bool:
    direct = _mapping(policy["direct"], "QUALITY_PLUS_DIRECT_INVALID")
    if row.get("status") != direct["native_status"]:
        return False
    raw_checks = row.get("checks")
    require(isinstance(raw_checks, list), "QUALITY_PLUS_NATIVE_CHECKS_REQUIRED")
    checks = {
        str(item.get("metric")): _mapping(item, "QUALITY_PLUS_NATIVE_CHECK_INVALID")
        for item in raw_checks
        if isinstance(item, Mapping)
    }
    rules = _mapping(direct["checks"], "QUALITY_PLUS_CHECKS_INVALID")
    require(set(rules) <= set(checks), "QUALITY_PLUS_NATIVE_CHECK_SET_INCOMPLETE")
    for metric, raw_rule in rules.items():
        check = checks[metric]
        rule = _mapping(raw_rule, "QUALITY_PLUS_CHECK_RULE_INVALID")
        if (
            metric == "interest_coverage"
            and direct["interest_na_allowed"] is True
            and check.get("status") == "N/A"
        ):
            continue
        if check.get("status") != "PASS" or check.get("value") is None:
            return False
        if not _compare(
            _number(check["value"], "QUALITY_PLUS_NATIVE_VALUE_INVALID"),
            str(rule["operator"]),
            _number(rule["value"], "QUALITY_PLUS_CHECK_VALUE_INVALID"),
        ):
            return False
    return True


def _moderate_members(
    records: Sequence[Mapping[str, Any]], policy: Mapping[str, Any]
) -> set[str]:
    rules = _mapping(
        policy["moderate_then_smd"], "QUALITY_PLUS_MODERATE_INVALID"
    )
    selected: set[str] = set()
    for record in records:
        states = record.get("pillar_states")
        if not isinstance(states, Mapping):
            continue
        weak = sum(value == "WEAK" for value in states.values())
        if (
            record.get("native_status") == rules["native_status"]
            and int(record.get("strong_pillar_count") or 0)
            >= int(rules["minimum_strong_pillars"])
            and weak <= int(rules["maximum_weak_pillars"])
            and (
                rules["severe_recent_deterioration_allowed"] is True
                or record.get("severe_recent_deterioration") is False
            )
        ):
            selected.add(str(record["symbol"]))
    return selected


def _recompute_smd(
    moderate: set[str],
    financial_records: Mapping[str, Mapping[str, Any]],
    companies: Mapping[str, Mapping[str, Any]],
    sectors: Mapping[str, Mapping[str, Any]],
    baseline_policy: Mapping[str, Any],
) -> tuple[set[str], dict[str, list[str]]]:
    by_sector: dict[str, list[str]] = {}
    for symbol in sorted(moderate):
        company = companies.get(symbol)
        if company is None or company.get("price_metrics") is None:
            continue
        code = str(company.get("industry_code") or "")
        if code and code in sectors:
            by_sector.setdefault(code, []).append(symbol)

    labels: dict[str, list[str]] = {}

    def add(symbol: str, label: str) -> None:
        labels.setdefault(symbol, []).append(label)

    defensive_rules = _mapping(
        baseline_policy["defensive_leader"], "QUALITY_PLUS_DEFENSIVE_POLICY_REQUIRED"
    )
    maximum_capture = float(
        _number(
            defensive_rules["maximum_downside_capture"],
            "QUALITY_PLUS_DOWNSIDE_CAPTURE_INVALID",
        )
    )
    minimum_down_days = int(defensive_rules["minimum_benchmark_down_days"])
    for code, symbols in sorted(by_sector.items()):
        structural = min(
            symbols,
            key=lambda symbol: leadership._financial_key(financial_records[symbol]),
        )
        add(structural, "STRUCTURAL_FINANCIAL_CANDIDATE")

        sector = sectors[code]
        sector_returns = _mapping(
            sector.get("returns"), "QUALITY_PLUS_SECTOR_RETURNS_REQUIRED"
        )
        sector_drawdown = sector.get("median_member_max_drawdown252")
        market: list[tuple[tuple[float, float, float, str], str]] = []
        defensive: list[tuple[tuple[float, float, str], str]] = []
        for symbol in symbols:
            metrics = _mapping(
                companies[symbol].get("price_metrics"),
                "QUALITY_PLUS_PRICE_METRICS_REQUIRED",
            )
            returns = _mapping(
                metrics.get("returns"), "QUALITY_PLUS_STOCK_RETURNS_REQUIRED"
            )
            stock60, stock120 = returns.get("60"), returns.get("120")
            sector60, sector120 = sector_returns.get("60"), sector_returns.get("120")
            if all(
                isinstance(value, (int, float))
                for value in (stock60, stock120, sector60, sector120)
            ):
                excess60 = float(stock60) - float(sector60)
                excess120 = float(stock120) - float(sector120)
                last, ma60 = metrics.get("last_close"), metrics.get("ma60")
                if (
                    excess60 > 0
                    and excess120 > 0
                    and isinstance(last, (int, float))
                    and isinstance(ma60, (int, float))
                    and float(last) > float(ma60)
                ):
                    return20 = returns.get("20")
                    market.append(
                        (
                            (
                                -excess60,
                                -excess120,
                                -float(return20)
                                if isinstance(return20, (int, float))
                                else 1e9,
                                symbol,
                            ),
                            symbol,
                        )
                    )
            capture = metrics.get("downside_capture252")
            drawdown = metrics.get("max_drawdown252")
            down_days = metrics.get("benchmark_down_days252")
            if (
                isinstance(capture, (int, float))
                and isinstance(drawdown, (int, float))
                and isinstance(sector_drawdown, (int, float))
                and isinstance(down_days, int)
                and down_days >= minimum_down_days
                and float(capture) <= maximum_capture
                and float(drawdown) <= float(sector_drawdown)
            ):
                defensive.append(((float(capture), float(drawdown), symbol), symbol))
        if market:
            add(min(market)[1], "MARKET_RELATIVE_LEADER")
        if defensive:
            add(min(defensive)[1], "DEFENSIVE_LEADER")
    return set(labels), {symbol: sorted(value) for symbol, value in labels.items()}


def _capacity_status(count: int, policy: Mapping[str, Any]) -> str:
    target = _mapping(policy["target_scope"], "QUALITY_PLUS_TARGET_INVALID")
    if count < int(target["preferred_minimum"]):
        return "BELOW_PREFERRED_RANGE_NO_FORCE_FILL"
    if count > int(target["preferred_maximum"]):
        return "ABOVE_PREFERRED_RANGE_NO_AUTOMATIC_TRUNCATION"
    return "WITHIN_PREFERRED_RANGE"


def build_quality_plus_ablation(
    screen_result: Mapping[str, Any],
    financial_evidence: Mapping[str, Any],
    evidence_scopes: Mapping[str, Any],
    policy: Mapping[str, Any],
) -> dict[str, Any]:
    rules = validate_policy(policy)
    screen_body = deepcopy(dict(screen_result))
    screen_hash = screen_body.pop("output_sha256", None)
    require(
        screen_hash == native_screen.canonical_sha256(screen_body),
        "QUALITY_PLUS_SCREEN_HASH_MISMATCH",
    )
    scopes_body = deepcopy(dict(evidence_scopes))
    scopes_hash = scopes_body.pop("output_sha256", None)
    require(scopes_hash == digest(scopes_body), "QUALITY_PLUS_SCOPES_HASH_MISMATCH")
    require(
        evidence_scopes.get("schema_version") == scope_tool.OUTPUT_SCHEMA
        and evidence_scopes.get("returns_loaded") is False
        and evidence_scopes.get("model_calls_made") == 0
        and evidence_scopes.get("agent_calls_made") == 0,
        "QUALITY_PLUS_SCOPE_IDENTITY_INVALID",
    )
    freeze_date = str(evidence_scopes.get("freeze_date") or "")
    require(
        freeze_date == str(screen_result.get("freeze_at") or "")[:10].replace("-", "")
        and str(financial_evidence.get("freeze_at") or "")
        == str(screen_result.get("freeze_at") or ""),
        "QUALITY_PLUS_FREEZE_MISMATCH",
    )
    require(
        financial_evidence.get("screen_output_sha256") == screen_hash,
        "QUALITY_PLUS_SCREEN_EVIDENCE_MISMATCH",
    )
    baseline = _mapping(
        evidence_scopes.get("baseline"), "QUALITY_PLUS_BASELINE_REQUIRED"
    )
    require(
        baseline.get("financial_evidence_sha256") == digest(financial_evidence),
        "QUALITY_PLUS_FINANCIAL_EVIDENCE_MISMATCH",
    )

    arms_raw = evidence_scopes.get("arms")
    require(isinstance(arms_raw, list), "QUALITY_PLUS_REFERENCE_ARMS_REQUIRED")
    references = {
        str(arm.get("arm_id")): _mapping(arm, "QUALITY_PLUS_REFERENCE_ARM_INVALID")
        for arm in arms_raw
        if isinstance(arm, Mapping) and arm.get("arm_id") in REFERENCE_ARMS
    }
    require(set(references) == set(REFERENCE_ARMS), "QUALITY_PLUS_REFERENCE_ARM_MISSING")
    n0 = references["N0_NATIVE_ELIGIBLE"]
    companies_raw = n0.get("companies")
    require(isinstance(companies_raw, list), "QUALITY_PLUS_COMPANIES_REQUIRED")
    companies = {
        str(row.get("symbol")): _mapping(row, "QUALITY_PLUS_COMPANY_INVALID")
        for row in companies_raw
        if isinstance(row, Mapping)
    }
    financial_raw = financial_evidence.get("records")
    require(isinstance(financial_raw, list), "QUALITY_PLUS_FINANCIAL_RECORDS_REQUIRED")
    financial_records = {
        str(row.get("symbol")): _mapping(row, "QUALITY_PLUS_FINANCIAL_RECORD_INVALID")
        for row in financial_raw
        if isinstance(row, Mapping)
    }
    native = set(cast(Sequence[str], n0.get("research_symbols") or []))
    require(
        native == set(companies) == set(financial_records),
        "QUALITY_PLUS_NATIVE_UNIVERSE_DRIFT",
    )
    screen_rows_raw = screen_result.get("results")
    require(isinstance(screen_rows_raw, list), "QUALITY_PLUS_SCREEN_ROWS_REQUIRED")
    screen_rows = {
        str(row.get("symbol")): _mapping(row, "QUALITY_PLUS_SCREEN_ROW_INVALID")
        for row in screen_rows_raw
        if isinstance(row, Mapping)
    }
    require(native <= set(screen_rows), "QUALITY_PLUS_SCREEN_COVERAGE_INCOMPLETE")

    direct = {
        symbol for symbol in native if _passes_direct(screen_rows[symbol], rules)
    }
    moderate = _moderate_members(list(financial_records.values()), rules)
    sectors_raw = evidence_scopes.get("sectors")
    require(isinstance(sectors_raw, list), "QUALITY_PLUS_SECTORS_REQUIRED")
    sectors = {
        str(row.get("industry_code")): _mapping(row, "QUALITY_PLUS_SECTOR_INVALID")
        for row in sectors_raw
        if isinstance(row, Mapping)
    }
    smd, smd_labels = _recompute_smd(
        moderate,
        financial_records,
        companies,
        sectors,
        _mapping(baseline.get("policy"), "QUALITY_PLUS_BASELINE_POLICY_REQUIRED"),
    )

    output_arms = []
    for arm_id, members, role in (
        (
            "N0_NATIVE_ELIGIBLE",
            native,
            "UNCHANGED_NATIVE_REFERENCE_NOT_AGENT_SCOPE",
        ),
        (
            "L0_ALL_CURRENT_SMD",
            set(cast(Sequence[str], references["L0_ALL_CURRENT_SMD"].get("research_symbols") or [])),
            "UNCHANGED_CURRENT_SMD_REFERENCE",
        ),
        (DIRECT_ARM, direct, "PRESPECIFIED_STRICT_NUMERIC_BOUNDARY"),
        (MODERATE_SMD_ARM, smd, "PRESPECIFIED_MODERATE_BOUNDARY_THEN_RECOMPUTED_SMD"),
    ):
        output_arms.append(
            {
                "arm_id": arm_id,
                "role": role,
                "research_symbols": sorted(members),
                "research_count": len(members),
                "capacity_status": _capacity_status(len(members), rules),
                "membership_reasons": (
                    smd_labels if arm_id == MODERATE_SMD_ARM else None
                ),
                "rank": None,
                "predicted_return": None,
            }
        )
    result = {
        "schema_version": OUTPUT_SCHEMA,
        "posture": rules["posture"],
        "freeze_date": freeze_date,
        "policy": rules,
        "policy_sha256": digest(rules),
        "screen_output_sha256": screen_hash,
        "financial_evidence_sha256": digest(financial_evidence),
        "evidence_scopes_sha256": scopes_hash,
        "moderate_pool_symbols": sorted(moderate),
        "moderate_pool_count": len(moderate),
        "arms": output_arms,
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "formal_purchase_enabled": False,
    }
    result["output_sha256"] = digest(result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screen", required=True, type=Path)
    parser.add_argument("--financial-evidence", required=True, type=Path)
    parser.add_argument("--evidence-scopes", required=True, type=Path)
    parser.add_argument("--policy", type=Path, default=Path(POLICY_PATH))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        require(not args.output.exists(), "QUALITY_PLUS_OUTPUT_EXISTS")
        result = build_quality_plus_ablation(
            json.loads(args.screen.read_text(encoding="utf-8")),
            json.loads(args.financial_evidence.read_text(encoding="utf-8")),
            json.loads(args.evidence_scopes.read_text(encoding="utf-8")),
            json.loads(args.policy.read_text(encoding="utf-8")),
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
                "counts": {
                    arm["arm_id"]: arm["research_count"] for arm in result["arms"]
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
