"""Sector-relative and mainline-sector post-native Berkshire ablation.

This development-only module consumes a frozen Quality-Plus result plus a
separate, explicitly point-in-time sector map. It never reads outcomes, calls
a model, ranks a Top10, or emits a trade action.
"""
# pyright: reportMissingImports=false
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
from typing import Any, Mapping, Sequence, cast

import a_share_quality_plus_ablation as quality_plus
import a_share_sector_evidence_scope as scope_tool
import a_share_sector_leadership as leadership
from a_share_top10_research import ContractError, digest, require


POLICY_PATH = "config/a_share_sector_relative_quality_ablation_policy.json"
POLICY_SCHEMA = "AshareSectorRelativeQualityAblationPolicy.v1"
OUTPUT_SCHEMA = "AshareSectorRelativeQualityTwoArmAblation.v1"
RELATIVE_QUALITY_ARM = "R1_SECTOR_RELATIVE_QUALITY"
MAINLINE_RELATIVE_QUALITY_ARM = "R2_MAINLINE_SECTOR_RELATIVE_QUALITY"
REFERENCE_ARMS = (
    "N0_NATIVE_ELIGIBLE",
    "L0_ALL_CURRENT_SMD",
    quality_plus.DIRECT_ARM,
    quality_plus.MODERATE_SMD_ARM,
)
NEW_ARMS = (RELATIVE_QUALITY_ARM, MAINLINE_RELATIVE_QUALITY_ARM)
ARM_ORDER = REFERENCE_ARMS + NEW_ARMS


def _mapping(value: Any, code: str) -> Mapping[str, Any]:
    require(isinstance(value, Mapping), code)
    return cast(Mapping[str, Any], value)


def validate_policy(value: Any) -> dict[str, Any]:
    policy = deepcopy(dict(_mapping(value, "SECTOR_RELATIVE_POLICY_REQUIRED")))
    require(
        set(policy)
        == {
            "schema_version", "policy_id", "authorized_at", "authorization",
            "posture", "reference_arm_order", "new_arm_order",
            "sector_evidence", "sector_relative_quality", "mainline_sector",
            "return_based_tuning_allowed", "model_allowed", "agent_allowed",
            "automatic_retry_allowed", "fallback_allowed",
            "formal_purchase_enabled",
        },
        "SECTOR_RELATIVE_POLICY_FIELDS_DRIFTED",
    )
    sector_evidence = _mapping(
        policy["sector_evidence"], "SECTOR_RELATIVE_EVIDENCE_RULES_REQUIRED"
    )
    require(
        sector_evidence
        == {
            "industry_scheme": "OFFICIAL_CSRC_LISTED_COMPANY_MAJOR_CLASS_PIT",
            "industry_level": "MAJOR_CLASS_2_DIGIT",
            "sector_price_method": "MEDIAN_MEMBER_PROXY",
            "universe": "HISTORICAL_SH_SZ_MAIN_BOARD_MEMBERS_IN_OFFICIAL_SNAPSHOT",
            "point_in_time_required": True,
            "minimum_native_candidate_industry_coverage": "0.90",
        },
        "SECTOR_RELATIVE_EVIDENCE_RULES_DRIFTED",
    )
    require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy["policy_id"] == "berkshire_sector_relative_quality_two_arm_v1"
        and policy["posture"]
        == "DEVELOPMENT_ABLATION_NOT_CURRENT_ARCHITECTURE_OR_ALPHA_PROOF"
        and bool(policy["authorized_at"] and policy["authorization"])
        and tuple(policy["reference_arm_order"]) == REFERENCE_ARMS
        and tuple(policy["new_arm_order"]) == NEW_ARMS,
        "SECTOR_RELATIVE_POLICY_IDENTITY_DRIFTED",
    )
    require(
        all(
            policy[key] is False
            for key in (
                "return_based_tuning_allowed", "model_allowed", "agent_allowed",
                "automatic_retry_allowed", "fallback_allowed",
                "formal_purchase_enabled",
            )
        ),
        "SECTOR_RELATIVE_POLICY_SAFETY_DRIFTED",
    )
    relative = _mapping(
        policy["sector_relative_quality"], "SECTOR_RELATIVE_RULES_REQUIRED"
    )
    require(
        relative
        == {
            "primary_representatives_per_industry": 1,
            "second_representative_minimum_native_industry_size": 10,
            "maximum_representatives_per_industry": 2,
            "order": [
                "strong_pillar_count_desc",
                "recent_median_roe_pct_desc",
                "positive_fcf_ratio_desc",
                "earnings_variability_asc",
                "symbol_asc",
            ],
            "method": "LEXICOGRAPHIC_EXISTING_FINANCIAL_EVIDENCE_NO_WEIGHTED_SUM",
            "target_scope": {
                "preferred_minimum": 35,
                "preferred_maximum": 45,
                "force_fill": False,
                "automatic_truncation": False,
            },
        },
        "SECTOR_RELATIVE_RULES_DRIFTED",
    )
    mainline = _mapping(policy["mainline_sector"], "MAINLINE_RULES_REQUIRED")
    require(
        mainline
        == {
            "signals": [
                "sector_excess_vs_csi300_60_positive",
                "sector_excess_vs_csi300_120_positive",
                "sector_breadth_above_ma60_at_least_0_50",
            ],
            "minimum_signals_required": 2,
            "positive_absolute_return_required": False,
            "method": "TWO_OF_THREE_RELATIVE_TREND_AND_BREADTH_NO_WEIGHTED_SUM",
            "target_scope": {
                "minimum_for_top10_research": 10,
                "preferred_maximum": 45,
                "force_fill": False,
                "automatic_truncation": False,
            },
        },
        "MAINLINE_RULES_DRIFTED",
    )
    return policy


def _mainline_sectors(
    sectors: Sequence[Mapping[str, Any]], policy: Mapping[str, Any]
) -> tuple[set[str], dict[str, dict[str, Any]]]:
    rules = _mapping(policy["mainline_sector"], "MAINLINE_RULES_REQUIRED")
    minimum = int(rules["minimum_signals_required"])
    selected: set[str] = set()
    audit: dict[str, dict[str, Any]] = {}
    for sector in sectors:
        code = str(sector.get("industry_code") or "")
        require(bool(code), "MAINLINE_INDUSTRY_CODE_REQUIRED")
        excess = _mapping(
            sector.get("excess_vs_csi300"), "MAINLINE_EXCESS_REQUIRED"
        )
        breadth = sector.get("breadth_above_ma60")
        known = all(
            isinstance(value, (int, float))
            for value in (excess.get("60"), excess.get("120"), breadth)
        )
        signals = {
            "sector_excess_vs_csi300_60_positive": (
                known and float(cast(float, excess.get("60"))) > 0
            ),
            "sector_excess_vs_csi300_120_positive": (
                known and float(cast(float, excess.get("120"))) > 0
            ),
            "sector_breadth_above_ma60_at_least_0_50": (
                known and float(cast(float, breadth)) >= 0.50
            ),
        }
        passed = known and sum(signals.values()) >= minimum
        if passed:
            selected.add(code)
        audit[code] = {
            "industry_name": sector.get("industry_name"),
            "known": known,
            "signals": signals,
            "passed_signal_count": sum(signals.values()) if known else 0,
            "is_mainline": passed,
            "sector_state_reference_only": sector.get("state"),
        }
    return selected, audit


def _quality_members(
    *,
    native: set[str],
    companies: Mapping[str, Mapping[str, Any]],
    financial_records: Mapping[str, Mapping[str, Any]],
    allowed_sectors: set[str],
    policy: Mapping[str, Any],
) -> tuple[set[str], dict[str, list[str]], dict[str, int]]:
    rules = _mapping(
        policy["sector_relative_quality"], "SECTOR_RELATIVE_RULES_REQUIRED"
    )
    second_minimum = int(rules["second_representative_minimum_native_industry_size"])
    by_sector: dict[str, list[str]] = {}
    counts: dict[str, int] = {}
    for symbol in sorted(native):
        company = companies[symbol]
        code = str(company.get("industry_code") or "")
        if code and code in allowed_sectors:
            counts[code] = counts.get(code, 0) + 1
            metrics = financial_records[symbol].get("metrics")
            if not isinstance(metrics, Mapping) or any(
                metrics.get(metric) is None
                for metric in (
                    "recent_median_roe_pct",
                    "positive_fcf_ratio",
                    "earnings_variability",
                )
            ):
                continue
            by_sector.setdefault(code, []).append(symbol)
    selected: set[str] = set()
    reasons: dict[str, list[str]] = {}
    for code, symbols in sorted(by_sector.items()):
        ordered = sorted(
            symbols, key=lambda symbol: leadership._financial_key(financial_records[symbol])
        )
        selected.add(ordered[0])
        reasons[ordered[0]] = ["INDUSTRY_RELATIVE_FINANCIAL_LEADER"]
        if counts[code] >= second_minimum and len(ordered) >= 2:
            selected.add(ordered[1])
            reasons[ordered[1]] = [
                "INDUSTRY_RELATIVE_FINANCIAL_CHALLENGER_NATIVE_POOL_GE_10"
            ]
    return selected, reasons, counts


def _capacity_status(
    count: int, *, policy: Mapping[str, Any], mainline: bool
) -> str:
    if mainline:
        target = _mapping(
            _mapping(policy["mainline_sector"], "MAINLINE_RULES_REQUIRED")["target_scope"],
            "MAINLINE_TARGET_REQUIRED",
        )
        if count < int(target["minimum_for_top10_research"]):
            return "INSUFFICIENT_FOR_TOP10_NO_FORCE_FILL"
        if count > int(target["preferred_maximum"]):
            return "ABOVE_PREFERRED_RANGE_NO_AUTOMATIC_TRUNCATION"
        return "READY_FOR_RESEARCH_CAPACITY"
    target = _mapping(
        _mapping(
            policy["sector_relative_quality"], "SECTOR_RELATIVE_RULES_REQUIRED"
        )["target_scope"],
        "SECTOR_RELATIVE_TARGET_REQUIRED",
    )
    if count < int(target["preferred_minimum"]):
        return "BELOW_PREFERRED_RANGE_NO_FORCE_FILL"
    if count > int(target["preferred_maximum"]):
        return "ABOVE_PREFERRED_RANGE_NO_AUTOMATIC_TRUNCATION"
    return "WITHIN_PREFERRED_RANGE"


def build_sector_relative_quality_ablation(
    financial_evidence: Mapping[str, Any],
    evidence_scopes: Mapping[str, Any],
    pit_sector_evidence: Mapping[str, Any],
    prior_quality_plus: Mapping[str, Any],
    policy: Mapping[str, Any],
) -> dict[str, Any]:
    rules = validate_policy(policy)
    scopes_body = deepcopy(dict(evidence_scopes))
    scopes_hash = scopes_body.pop("output_sha256", None)
    require(scopes_hash == digest(scopes_body), "SECTOR_RELATIVE_SCOPES_HASH_MISMATCH")
    require(
        evidence_scopes.get("schema_version") == scope_tool.OUTPUT_SCHEMA
        and evidence_scopes.get("returns_loaded") is False
        and evidence_scopes.get("model_calls_made") == 0
        and evidence_scopes.get("agent_calls_made") == 0,
        "SECTOR_RELATIVE_SCOPES_IDENTITY_INVALID",
    )
    pit_body = deepcopy(dict(pit_sector_evidence))
    pit_hash = pit_body.pop("output_sha256", None)
    require(pit_hash == digest(pit_body), "SECTOR_RELATIVE_PIT_SECTOR_HASH_MISMATCH")
    classification = _mapping(
        pit_sector_evidence.get("classification"),
        "SECTOR_RELATIVE_PIT_CLASSIFICATION_REQUIRED",
    )
    coverage = _mapping(
        pit_sector_evidence.get("coverage"), "SECTOR_RELATIVE_PIT_COVERAGE_REQUIRED"
    )
    evidence_rules = _mapping(
        rules["sector_evidence"], "SECTOR_RELATIVE_EVIDENCE_RULES_REQUIRED"
    )
    freeze_date = str(evidence_scopes.get("freeze_date") or "")
    available_from = str(classification.get("snapshot_available_from") or "").replace(
        "-", ""
    )[:8]
    published_at = str(classification.get("published_at") or "").replace("-", "")[:8]
    require(
        pit_sector_evidence.get("schema_version") == leadership.OUTPUT_SCHEMA
        and pit_sector_evidence.get("freeze_date")
        == evidence_scopes.get("freeze_date")
        and pit_sector_evidence.get("financial_evidence_sha256")
        == digest(financial_evidence)
        and pit_sector_evidence.get("returns_loaded") is False
        and pit_sector_evidence.get("model_calls_made") == 0
        and pit_sector_evidence.get("agent_calls_made", 0) == 0
        and classification.get("point_in_time") is True
        and len(freeze_date) == len(available_from) == len(published_at) == 8
        and freeze_date.isdigit()
        and available_from.isdigit()
        and published_at.isdigit()
        and available_from <= freeze_date
        and published_at <= freeze_date
        and len(str(classification.get("source_hash") or "")) == 64
        and classification.get("scheme") == evidence_rules["industry_scheme"]
        and classification.get("level") == evidence_rules["industry_level"]
        and pit_sector_evidence.get("sector_price_method")
        == evidence_rules["sector_price_method"]
        and float(coverage.get("industry_coverage") or 0)
        >= float(evidence_rules["minimum_native_candidate_industry_coverage"]),
        "SECTOR_RELATIVE_PIT_SECTOR_IDENTITY_INVALID",
    )
    prior_body = deepcopy(dict(prior_quality_plus))
    prior_hash = prior_body.pop("output_sha256", None)
    require(prior_hash == digest(prior_body), "SECTOR_RELATIVE_PRIOR_HASH_MISMATCH")
    require(
        prior_quality_plus.get("schema_version") == quality_plus.OUTPUT_SCHEMA
        and prior_quality_plus.get("returns_loaded") is False
        and prior_quality_plus.get("model_calls_made") == 0
        and prior_quality_plus.get("agent_calls_made") == 0
        and prior_quality_plus.get("financial_evidence_sha256")
        == digest(financial_evidence)
        and prior_quality_plus.get("evidence_scopes_sha256") == scopes_hash,
        "SECTOR_RELATIVE_PRIOR_IDENTITY_INVALID",
    )
    prior_arms_raw = prior_quality_plus.get("arms")
    require(isinstance(prior_arms_raw, list), "SECTOR_RELATIVE_PRIOR_ARMS_REQUIRED")
    prior_arms = cast(list[Mapping[str, Any]], prior_arms_raw)
    require(
        tuple(str(arm.get("arm_id")) for arm in prior_arms) == REFERENCE_ARMS,
        "SECTOR_RELATIVE_REFERENCE_ARM_ORDER_DRIFTED",
    )

    scope_arms_raw = evidence_scopes.get("arms")
    require(isinstance(scope_arms_raw, list), "SECTOR_RELATIVE_SCOPE_ARMS_REQUIRED")
    n0 = next(
        (
            cast(Mapping[str, Any], arm)
            for arm in cast(list[Any], scope_arms_raw)
            if isinstance(arm, Mapping) and arm.get("arm_id") == "N0_NATIVE_ELIGIBLE"
        ),
        None,
    )
    require(n0 is not None, "SECTOR_RELATIVE_N0_REQUIRED")
    n0 = cast(Mapping[str, Any], n0)
    companies_raw = pit_sector_evidence.get("companies")
    require(isinstance(companies_raw, list), "SECTOR_RELATIVE_COMPANIES_REQUIRED")
    companies = {
        str(row.get("symbol")): cast(Mapping[str, Any], row)
        for row in cast(list[Any], companies_raw)
        if isinstance(row, Mapping)
    }
    financial_raw = financial_evidence.get("records")
    require(isinstance(financial_raw, list), "SECTOR_RELATIVE_FINANCIAL_REQUIRED")
    financial_records = {
        str(row.get("symbol")): cast(Mapping[str, Any], row)
        for row in cast(list[Any], financial_raw)
        if isinstance(row, Mapping)
    }
    native = set(cast(Sequence[str], n0.get("research_symbols") or []))
    prior_native = set(cast(Sequence[str], prior_arms[0].get("research_symbols") or []))
    require(
        native == prior_native == set(companies) == set(financial_records),
        "SECTOR_RELATIVE_NATIVE_UNIVERSE_DRIFT",
    )
    sectors_raw = pit_sector_evidence.get("sectors")
    require(isinstance(sectors_raw, list), "SECTOR_RELATIVE_SECTORS_REQUIRED")
    sectors = [
        cast(Mapping[str, Any], row)
        for row in cast(list[Any], sectors_raw)
        if isinstance(row, Mapping)
    ]
    all_sector_codes = {str(row.get("industry_code") or "") for row in sectors}
    company_sector_codes = {
        code
        for company in companies.values()
        if (code := str(company.get("industry_code") or ""))
    }
    require(
        "" not in all_sector_codes and company_sector_codes <= all_sector_codes,
        "SECTOR_RELATIVE_INDUSTRY_COVERAGE_INCOMPLETE",
    )
    mainline_codes, mainline_audit = _mainline_sectors(sectors, rules)
    relative, relative_reasons, industry_counts = _quality_members(
        native=native,
        companies=companies,
        financial_records=financial_records,
        allowed_sectors=all_sector_codes,
        policy=rules,
    )
    mainline, mainline_reasons, _ = _quality_members(
        native=native,
        companies=companies,
        financial_records=financial_records,
        allowed_sectors=mainline_codes,
        policy=rules,
    )
    for symbol in mainline_reasons:
        mainline_reasons[symbol].append("CONTEMPORANEOUS_MAINLINE_SECTOR")

    output_arms = [deepcopy(dict(arm)) for arm in prior_arms]
    for arm_id, members, reasons, role, is_mainline in (
        (
            RELATIVE_QUALITY_ARM,
            relative,
            relative_reasons,
            "INDUSTRY_RELATIVE_FINANCIAL_QUALITY_CAPACITY_ARM",
            False,
        ),
        (
            MAINLINE_RELATIVE_QUALITY_ARM,
            mainline,
            mainline_reasons,
            "MAINLINE_SECTOR_THEN_SAME_INDUSTRY_RELATIVE_QUALITY_ARM",
            True,
        ),
    ):
        output_arms.append(
            {
                "arm_id": arm_id,
                "role": role,
                "research_symbols": sorted(members),
                "research_count": len(members),
                "capacity_status": _capacity_status(
                    len(members), policy=rules, mainline=is_mainline
                ),
                "membership_reasons": reasons,
                "rank": None,
                "predicted_return": None,
            }
        )
    result = {
        "schema_version": OUTPUT_SCHEMA,
        "posture": rules["posture"],
        "freeze_date": evidence_scopes.get("freeze_date"),
        "policy": rules,
        "policy_sha256": digest(rules),
        "financial_evidence_sha256": digest(financial_evidence),
        "evidence_scopes_sha256": scopes_hash,
        "pit_sector_evidence_sha256": pit_hash,
        "prior_quality_plus_output_sha256": prior_hash,
        "industry_native_candidate_counts": dict(sorted(industry_counts.items())),
        "mainline_sector_codes": sorted(mainline_codes),
        "mainline_sector_count": len(mainline_codes),
        "mainline_sector_audit": mainline_audit,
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
    parser.add_argument("--financial-evidence", required=True, type=Path)
    parser.add_argument("--evidence-scopes", required=True, type=Path)
    parser.add_argument("--pit-sector-evidence", required=True, type=Path)
    parser.add_argument("--prior-quality-plus", required=True, type=Path)
    parser.add_argument("--policy", type=Path, default=Path(POLICY_PATH))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        require(not args.output.exists(), "SECTOR_RELATIVE_OUTPUT_EXISTS")
        result = build_sector_relative_quality_ablation(
            json.loads(args.financial_evidence.read_text(encoding="utf-8")),
            json.loads(args.evidence_scopes.read_text(encoding="utf-8")),
            json.loads(args.pit_sector_evidence.read_text(encoding="utf-8")),
            json.loads(args.prior_quality_plus.read_text(encoding="utf-8")),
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
                "mainline_sector_count": result["mainline_sector_count"],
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
