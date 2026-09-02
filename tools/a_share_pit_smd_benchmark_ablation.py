"""Decompose PIT S/M/D evidence and test a matched mainline comparator.

This diagnostic runs after the unchanged native Berkshire screen.  It reuses
the S/M/D labels already produced from point-in-time sector evidence and adds
one controlled comparator arm.  It never reads outcomes, calls a model, emits
a Top10, or creates a trade action.
"""
# pyright: reportMissingImports=false
from __future__ import annotations

from copy import deepcopy
import statistics
from typing import Any, Mapping, Sequence, cast

import a_share_sector_leadership as leadership
import a_share_sector_relative_quality_ablation as sector_relative
from a_share_top10_research import ContractError, digest, require


POLICY_PATH = "config/a_share_pit_smd_benchmark_ablation_policy.json"
POLICY_SCHEMA = "AsharePITSmdBenchmarkAblationPolicy.v1"
OUTPUT_SCHEMA = "AsharePITSmdBenchmarkMultiArmAblation.v1"

NATIVE_ARM = "N0_NATIVE_ELIGIBLE"
LEGACY_SMD_ARM = "L0_ALL_CURRENT_SMD"
PIT_S_ARM = "P1_PIT_STRUCTURAL_ONLY"
PIT_M_ARM = "P2_PIT_MARKET_RELATIVE_ONLY"
PIT_D_ARM = "P3_PIT_DEFENSIVE_ONLY"
PIT_SMD_ARM = "P4_PIT_SMD_UNION"
MATCHED_MAINLINE_ARM = "R3_MATCHED_UNIVERSE_MAINLINE_RELATIVE_QUALITY"
ARM_ORDER = (
    NATIVE_ARM,
    LEGACY_SMD_ARM,
    PIT_S_ARM,
    PIT_M_ARM,
    PIT_D_ARM,
    PIT_SMD_ARM,
    sector_relative.RELATIVE_QUALITY_ARM,
    sector_relative.MAINLINE_RELATIVE_QUALITY_ARM,
    MATCHED_MAINLINE_ARM,
)
REFERENCE_ARM_IDS = (
    NATIVE_ARM,
    LEGACY_SMD_ARM,
    sector_relative.RELATIVE_QUALITY_ARM,
    sector_relative.MAINLINE_RELATIVE_QUALITY_ARM,
)
S_LABEL = "STRUCTURAL_FINANCIAL_CANDIDATE"
M_LABEL = "MARKET_RELATIVE_LEADER"
D_LABEL = "DEFENSIVE_LEADER"


def _mapping(value: Any, code: str) -> Mapping[str, Any]:
    require(isinstance(value, Mapping), code)
    return cast(Mapping[str, Any], value)


def validate_policy(value: Any) -> dict[str, Any]:
    policy = deepcopy(dict(_mapping(value, "PIT_SMD_POLICY_REQUIRED")))
    require(
        set(policy)
        == {
            "schema_version", "policy_id", "authorized_at", "authorization",
            "posture", "arm_order", "pit_smd", "matched_mainline",
            "return_based_tuning_allowed", "model_allowed", "agent_allowed",
            "automatic_retry_allowed", "fallback_allowed",
            "formal_purchase_enabled",
        },
        "PIT_SMD_POLICY_FIELDS_DRIFTED",
    )
    require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy["policy_id"] == "berkshire_pit_smd_benchmark_multi_arm_v1"
        and policy["posture"]
        == "DEVELOPMENT_DIAGNOSTIC_NOT_CURRENT_ARCHITECTURE_OR_ALPHA_PROOF"
        and bool(policy["authorized_at"] and policy["authorization"])
        and tuple(policy["arm_order"]) == ARM_ORDER,
        "PIT_SMD_POLICY_IDENTITY_DRIFTED",
    )
    smd = _mapping(policy["pit_smd"], "PIT_SMD_RULES_REQUIRED")
    require(
        smd
        == {
            "industry_scheme": "OFFICIAL_CSRC_LISTED_COMPANY_MAJOR_CLASS_PIT",
            "industry_level": "MAJOR_CLASS_2_DIGIT",
            "labels": {"S": S_LABEL, "M": M_LABEL, "D": D_LABEL},
            "one_representative_per_industry_per_label": True,
            "union_deduplicates_symbols": True,
            "legacy_non_pit_smd_allowed_for_causal_conclusions": False,
        },
        "PIT_SMD_RULES_DRIFTED",
    )
    matched = _mapping(
        policy["matched_mainline"], "MATCHED_MAINLINE_RULES_REQUIRED"
    )
    require(
        matched
        == {
            "selection_benchmark_universe":
                "HISTORICAL_SH_SZ_MAIN_BOARD_MEMBERS_IN_OFFICIAL_SNAPSHOT",
            "selection_benchmark_statistic":
                "CROSS_SECTIONAL_MEDIAN_STOCK_RETURN",
            "relative_windows_sessions": [60, 120],
            "signals": [
                "sector_median_return_above_same_universe_median_60",
                "sector_median_return_above_same_universe_median_120",
                "sector_breadth_above_ma60_at_least_0_50",
            ],
            "minimum_signals_required": 2,
            "positive_absolute_return_required": False,
            "reuse_r1_company_selector_without_changes": True,
            "external_return_benchmark_remains":
                "000300.SH_PRICE_INDEX_OPEN_TO_OPEN",
        },
        "MATCHED_MAINLINE_RULES_DRIFTED",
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
        "PIT_SMD_POLICY_SAFETY_DRIFTED",
    )
    return policy


def _verified(value: Mapping[str, Any], hash_key: str, code: str) -> str:
    body = deepcopy(dict(value))
    value_hash = body.pop(hash_key, None)
    require(value_hash == digest(body), code)
    return cast(str, value_hash)


def _simple_arm(
    arm_id: str,
    role: str,
    members: set[str],
    reasons: Mapping[str, Sequence[str]],
) -> dict[str, Any]:
    return {
        "arm_id": arm_id,
        "role": role,
        "research_symbols": sorted(members),
        "research_count": len(members),
        "capacity_status": (
            "INSUFFICIENT_FOR_TOP10_NO_FORCE_FILL"
            if len(members) < 10
            else "ABOVE_PREFERRED_RANGE_NO_AUTOMATIC_TRUNCATION"
            if len(members) > 60
            else "READY_FOR_DIAGNOSTIC_RESEARCH_CAPACITY"
        ),
        "membership_reasons": {
            symbol: list(reasons[symbol]) for symbol in sorted(members)
        },
        "rank": None,
        "predicted_return": None,
    }


def _same_universe_median_returns(
    context: Mapping[str, Any], freeze_date: str
) -> tuple[dict[str, float], dict[str, int]]:
    benchmark_rows = leadership._bars_by_date(
        context.get("benchmark_bars"), freeze_date, "MATCHED_BENCHMARK_CALENDAR"
    )
    sessions = sorted(benchmark_rows)
    require(
        bool(sessions) and sessions[-1] == freeze_date and len(sessions) > 120,
        "MATCHED_BENCHMARK_CALENDAR_INCOMPLETE",
    )
    universe = _mapping(
        context.get("universe_bars"), "MATCHED_BENCHMARK_UNIVERSE_REQUIRED"
    )
    values: dict[str, list[float]] = {"60": [], "120": []}
    for symbol, bars in universe.items():
        require(isinstance(symbol, str), "MATCHED_BENCHMARK_SYMBOL_INVALID")
        aligned = leadership._aligned(
            bars, sessions, freeze_date, f"MATCHED_UNIVERSE_{symbol}"
        )
        for window in (60, 120):
            value = leadership._return(aligned, window)
            if value is not None:
                values[str(window)].append(value)
    require(
        all(values[str(window)] for window in (60, 120)),
        "MATCHED_BENCHMARK_RETURNS_MISSING",
    )
    return (
        {
            str(window): statistics.median(values[str(window)])
            for window in (60, 120)
        },
        {str(window): len(values[str(window)]) for window in (60, 120)},
    )


def _matched_mainline_sectors(
    sectors: Sequence[Mapping[str, Any]],
    universe_medians: Mapping[str, float],
) -> tuple[set[str], dict[str, dict[str, Any]]]:
    selected: set[str] = set()
    audit: dict[str, dict[str, Any]] = {}
    for sector in sectors:
        code = str(sector.get("industry_code") or "")
        require(code, "MATCHED_MAINLINE_INDUSTRY_CODE_REQUIRED")
        returns = _mapping(
            sector.get("returns"), "MATCHED_MAINLINE_SECTOR_RETURNS_REQUIRED"
        )
        breadth = sector.get("breadth_above_ma60")
        known = all(
            isinstance(value, (int, float))
            for value in (returns.get("60"), returns.get("120"), breadth)
        )
        signals = {
            "sector_median_return_above_same_universe_median_60": bool(
                known and float(cast(float, returns.get("60"))) > universe_medians["60"]
            ),
            "sector_median_return_above_same_universe_median_120": bool(
                known and float(cast(float, returns.get("120"))) > universe_medians["120"]
            ),
            "sector_breadth_above_ma60_at_least_0_50": bool(
                known and float(cast(float, breadth)) >= 0.50
            ),
        }
        passed = known and sum(signals.values()) >= 2
        if passed:
            selected.add(code)
        audit[code] = {
            "industry_name": sector.get("industry_name"),
            "known": known,
            "sector_returns": {"60": returns.get("60"), "120": returns.get("120")},
            "same_universe_median_returns": dict(universe_medians),
            "signals": signals,
            "passed_signal_count": sum(signals.values()) if known else 0,
            "is_mainline": passed,
        }
    return selected, audit


def build_pit_smd_benchmark_ablation(
    financial_evidence: Mapping[str, Any],
    pit_context: Mapping[str, Any],
    pit_sector_evidence: Mapping[str, Any],
    current_ablation: Mapping[str, Any],
    current_sector_policy: Mapping[str, Any],
    policy: Mapping[str, Any],
) -> dict[str, Any]:
    rules = validate_policy(policy)
    sector_relative.validate_policy(current_sector_policy)
    pit_hash = _verified(
        pit_sector_evidence,
        "output_sha256",
        "PIT_SMD_SECTOR_EVIDENCE_HASH_MISMATCH",
    )
    current_hash = _verified(
        current_ablation,
        "output_sha256",
        "PIT_SMD_CURRENT_ABLATION_HASH_MISMATCH",
    )
    freeze_date = str(pit_sector_evidence.get("freeze_date") or "")
    classification = _mapping(
        pit_sector_evidence.get("classification"), "PIT_SMD_CLASSIFICATION_REQUIRED"
    )
    smd_rules = _mapping(rules["pit_smd"], "PIT_SMD_RULES_REQUIRED")
    require(
        pit_sector_evidence.get("schema_version") == leadership.OUTPUT_SCHEMA
        and pit_sector_evidence.get("financial_evidence_sha256")
        == digest(financial_evidence)
        and pit_sector_evidence.get("context_sha256") == digest(pit_context)
        and pit_context.get("freeze_date") == freeze_date
        and classification.get("point_in_time") is True
        and classification.get("scheme") == smd_rules["industry_scheme"]
        and classification.get("level") == smd_rules["industry_level"]
        and str(classification.get("snapshot_available_from") or "").replace("-", "")[:8]
        <= freeze_date
        and str(classification.get("published_at") or "").replace("-", "")[:8]
        <= freeze_date
        and pit_sector_evidence.get("returns_loaded") is False
        and pit_sector_evidence.get("model_calls_made") == 0
        and pit_sector_evidence.get("agent_calls_made", 0) == 0,
        "PIT_SMD_SECTOR_EVIDENCE_IDENTITY_INVALID",
    )
    require(
        current_ablation.get("schema_version") == sector_relative.OUTPUT_SCHEMA
        and current_ablation.get("freeze_date") == freeze_date
        and current_ablation.get("pit_sector_evidence_sha256") == pit_hash
        and current_ablation.get("returns_loaded") is False
        and current_ablation.get("model_calls_made") == 0
        and current_ablation.get("agent_calls_made") == 0,
        "PIT_SMD_CURRENT_ABLATION_IDENTITY_INVALID",
    )

    current_arms_raw = current_ablation.get("arms")
    require(isinstance(current_arms_raw, list), "PIT_SMD_CURRENT_ARMS_REQUIRED")
    current_by_id = {
        str(arm.get("arm_id")): cast(Mapping[str, Any], arm)
        for arm in cast(list[Any], current_arms_raw)
        if isinstance(arm, Mapping)
    }
    require(
        set(REFERENCE_ARM_IDS) <= set(current_by_id),
        "PIT_SMD_REFERENCE_ARMS_MISSING",
    )
    native = set(
        cast(Sequence[str], current_by_id[NATIVE_ARM].get("research_symbols") or [])
    )
    companies_raw = pit_sector_evidence.get("companies")
    require(isinstance(companies_raw, list), "PIT_SMD_COMPANIES_REQUIRED")
    companies = {
        str(row.get("symbol")): cast(Mapping[str, Any], row)
        for row in cast(list[Any], companies_raw)
        if isinstance(row, Mapping)
    }
    require(native == set(companies), "PIT_SMD_NATIVE_UNIVERSE_DRIFT")
    labels = {
        symbol: set(cast(Sequence[str], row.get("leader_labels") or []))
        for symbol, row in companies.items()
    }
    s_members = {symbol for symbol, values in labels.items() if S_LABEL in values}
    m_members = {symbol for symbol, values in labels.items() if M_LABEL in values}
    d_members = {symbol for symbol, values in labels.items() if D_LABEL in values}
    smd_members = s_members | m_members | d_members
    reason_by_label = {
        S_LABEL: s_members,
        M_LABEL: m_members,
        D_LABEL: d_members,
    }

    medians, median_coverage = _same_universe_median_returns(
        pit_context, freeze_date
    )
    sectors_raw = pit_sector_evidence.get("sectors")
    require(isinstance(sectors_raw, list), "PIT_SMD_SECTORS_REQUIRED")
    sectors = [
        cast(Mapping[str, Any], row)
        for row in cast(list[Any], sectors_raw)
        if isinstance(row, Mapping)
    ]
    matched_codes, matched_audit = _matched_mainline_sectors(sectors, medians)
    financial_raw = financial_evidence.get("records")
    require(isinstance(financial_raw, list), "PIT_SMD_FINANCIAL_RECORDS_REQUIRED")
    financial_records = {
        str(row.get("symbol")): cast(Mapping[str, Any], row)
        for row in cast(list[Any], financial_raw)
        if isinstance(row, Mapping)
    }
    require(native == set(financial_records), "PIT_SMD_FINANCIAL_UNIVERSE_DRIFT")
    matched_members, matched_reasons, _ = sector_relative._quality_members(
        native=native,
        companies=companies,
        financial_records=financial_records,
        allowed_sectors=matched_codes,
        policy=current_sector_policy,
    )
    for symbol in matched_reasons:
        matched_reasons[symbol].append(
            "MAINLINE_RELATIVE_TO_SAME_PIT_UNIVERSE_MEDIAN"
        )

    def reasons_for(members: set[str], only: str | None = None) -> dict[str, list[str]]:
        output: dict[str, list[str]] = {}
        for symbol in members:
            output[symbol] = sorted(
                label
                for label, label_members in reason_by_label.items()
                if symbol in label_members and (only is None or label == only)
            )
        return output

    references: dict[str, dict[str, Any]] = {}
    for arm_id in REFERENCE_ARM_IDS:
        arm = deepcopy(dict(current_by_id[arm_id]))
        if arm_id == LEGACY_SMD_ARM:
            arm["role"] = "LEGACY_NON_PIT_SMD_REFERENCE_ONLY_NO_CAUSAL_USE"
        references[arm_id] = arm
    output_arms = [
        references[NATIVE_ARM],
        references[LEGACY_SMD_ARM],
        _simple_arm(PIT_S_ARM, "PIT_S_LABEL_DIAGNOSTIC", s_members, reasons_for(s_members, S_LABEL)),
        _simple_arm(PIT_M_ARM, "PIT_M_LABEL_DIAGNOSTIC", m_members, reasons_for(m_members, M_LABEL)),
        _simple_arm(PIT_D_ARM, "PIT_D_LABEL_DIAGNOSTIC", d_members, reasons_for(d_members, D_LABEL)),
        _simple_arm(PIT_SMD_ARM, "PIT_SMD_UNION_DIAGNOSTIC", smd_members, reasons_for(smd_members)),
        references[sector_relative.RELATIVE_QUALITY_ARM],
        references[sector_relative.MAINLINE_RELATIVE_QUALITY_ARM],
        {
            "arm_id": MATCHED_MAINLINE_ARM,
            "role": "MATCHED_UNIVERSE_MAINLINE_THEN_UNCHANGED_R1_SELECTOR",
            "research_symbols": sorted(matched_members),
            "research_count": len(matched_members),
            "capacity_status": sector_relative._capacity_status(
                len(matched_members), policy=current_sector_policy, mainline=True
            ),
            "membership_reasons": matched_reasons,
            "rank": None,
            "predicted_return": None,
        },
    ]
    require(
        tuple(str(arm["arm_id"]) for arm in output_arms) == ARM_ORDER,
        "PIT_SMD_OUTPUT_ARM_ORDER_DRIFTED",
    )
    result = {
        "schema_version": OUTPUT_SCHEMA,
        "posture": rules["posture"],
        "freeze_date": freeze_date,
        "policy": rules,
        "policy_sha256": digest(rules),
        "financial_evidence_sha256": digest(financial_evidence),
        "pit_context_sha256": digest(pit_context),
        "pit_sector_evidence_sha256": pit_hash,
        "current_ablation_output_sha256": current_hash,
        "same_universe_median_returns": medians,
        "same_universe_median_coverage": median_coverage,
        "matched_mainline_sector_codes": sorted(matched_codes),
        "matched_mainline_sector_count": len(matched_codes),
        "matched_mainline_sector_audit": matched_audit,
        "pit_smd_counts": {
            "S": len(s_members),
            "M": len(m_members),
            "D": len(d_members),
            "SMD_UNION": len(smd_members),
        },
        "arms": output_arms,
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "formal_purchase_enabled": False,
    }
    result["output_sha256"] = digest(result)
    return result

