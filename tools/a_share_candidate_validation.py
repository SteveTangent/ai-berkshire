"""Freeze six deterministic Berkshire candidate arms without reading outcomes."""
# pyright: reportMissingImports=false
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
import sqlite3
from typing import Any, Mapping, Sequence, cast

import a_share_pit_smd_benchmark_ablation as smd
import a_share_sector_leadership as leadership
from a_share_top10_research import ContractError, digest, require


POLICY_PATH = "config/a_share_candidate_validation_policy.json"
POLICY_SCHEMA = "AshareCandidateValidationPolicy.v1"
OUTPUT_SCHEMA = "AshareCandidateValidationSelections.v1"
P5_ARM = "P5_PIT_REGIME_SWITCH_D_OR_M"
C0_ARM = "C0_PIT_D_INDUSTRY_MATCHED_NULL"
ARM_ORDER = (
    smd.NATIVE_ARM,
    smd.PIT_M_ARM,
    smd.PIT_D_ARM,
    P5_ARM,
    smd.MATCHED_MAINLINE_ARM,
    C0_ARM,
)
MAIN_BOARD_PREFIXES = {
    ".SZ": ("000", "001", "002", "003"),
    ".SH": ("600", "601", "603", "605"),
}


def _mapping(value: Any, code: str) -> Mapping[str, Any]:
    require(isinstance(value, Mapping), code)
    return cast(Mapping[str, Any], value)


def validate_policy(value: Any) -> dict[str, Any]:
    policy = deepcopy(dict(_mapping(value, "CANDIDATE_VALIDATION_POLICY_REQUIRED")))
    require(
        set(policy)
        == {
            "schema_version", "policy_id", "authorized_at", "authorization",
            "posture", "arm_order", "regime_switch", "matched_null",
            "return_based_tuning_allowed", "model_allowed", "agent_allowed",
            "automatic_retry_allowed", "fallback_allowed",
            "formal_purchase_enabled",
        },
        "CANDIDATE_VALIDATION_POLICY_FIELDS_DRIFTED",
    )
    require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy["policy_id"] == "berkshire_candidate_validation_six_arm_v1"
        and bool(policy["authorized_at"] and policy["authorization"])
        and tuple(policy["arm_order"]) == ARM_ORDER
        and policy["posture"]
        == "DETERMINISTIC_CANDIDATE_EVENT_STUDY_NOT_TOP10_NOT_TRADE_NOT_ALPHA_PROOF",
        "CANDIDATE_VALIDATION_POLICY_IDENTITY_DRIFTED",
    )
    require(
        policy["regime_switch"]
        == {
            "RISK_ON": smd.PIT_M_ARM,
            "RISK_OFF": smd.PIT_D_ARM,
            "NEUTRAL": "UNION_P2_P3",
            "UNKNOWN": "PAUSE_DATE_NO_FORCE_FILL",
        },
        "CANDIDATE_VALIDATION_REGIME_RULE_DRIFTED",
    )
    require(
        policy["matched_null"]
        == {
            "seed": "berkshire_candidate_validation_c0_v1_20260902",
            "industry_source": "PIT_OFFICIAL_CSRC_MAJOR_CLASS",
            "target_industries": "P3_PIT_DEFENSIVE_ONLY_INDUSTRIES",
            "eligible_pool": "N0_NATIVE_ELIGIBLE_SAME_INDUSTRY",
            "selection": "MIN_SHA256_SEED_FREEZE_INDUSTRY_SYMBOL",
            "representatives_per_industry": 1,
            "outcomes_allowed": False,
        },
        "CANDIDATE_VALIDATION_NULL_RULE_DRIFTED",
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
        "CANDIDATE_VALIDATION_SAFETY_DRIFTED",
    )
    return policy


def _is_main_board(symbol: str) -> bool:
    return any(
        symbol.endswith(exchange)
        and symbol.split(".", 1)[0].startswith(prefixes)
        for exchange, prefixes in MAIN_BOARD_PREFIXES.items()
    )


def build_pit_sector_context(
    database: Path,
    freeze_date: str,
    snapshot: Mapping[str, Any],
    native_symbols: set[str],
) -> dict[str, Any]:
    """Load only price and classification observations available by freeze_date."""
    require(
        all(isinstance(symbol, str) and _is_main_board(symbol) for symbol in native_symbols),
        "CANDIDATE_CONTEXT_NATIVE_SYMBOL_INVALID",
    )
    require(
        str(snapshot.get("available_from") or "") <= freeze_date
        and str(snapshot.get("published_at") or "") <= freeze_date,
        "CANDIDATE_CONTEXT_FUTURE_INDUSTRY_SNAPSHOT",
    )
    raw_records = snapshot.get("records")
    require(isinstance(raw_records, list), "CANDIDATE_CONTEXT_INDUSTRY_ROWS_REQUIRED")
    industry = {
        str(row["ts_code"]): {
            "industry_code": str(row["industry_code"]),
            "industry_name": str(row["industry_name"]),
        }
        for row in cast(list[Mapping[str, Any]], raw_records)
        if _is_main_board(str(row.get("ts_code") or ""))
    }
    connection = sqlite3.connect(f"file:{database.resolve()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        benchmark_desc = list(
            connection.execute(
                "select trade_date,close from benchmark_bars "
                "where trade_date<=? order by trade_date desc limit 321",
                (freeze_date,),
            )
        )
        benchmark_rows = [dict(row) for row in reversed(benchmark_desc)]
        require(
            len(benchmark_rows) == 321
            and str(benchmark_rows[-1]["trade_date"]) == freeze_date,
            f"CANDIDATE_CONTEXT_BENCHMARK_HISTORY_INCOMPLETE:{freeze_date}",
        )
        first_day = str(benchmark_rows[0]["trade_date"])
        universe_bars: dict[str, list[dict[str, Any]]] = {}
        # Industry snapshots can legitimately lag newly listed companies. Load
        # prices for native Berkshire candidates too, but keep industry missing
        # until an observed point-in-time snapshot supplies it.
        symbols = sorted(set(industry) | native_symbols)
        for start in range(0, len(symbols), 300):
            chunk = symbols[start : start + 300]
            marks = ",".join("?" for _ in chunk)
            rows = connection.execute(
                f"select ts_code,trade_date,close,adjustment from strategy_bars "
                f"indexed by sqlite_autoindex_strategy_bars_1 "
                f"where ts_code in ({marks}) and trade_date between ? and ? "
                f"order by ts_code,trade_date",
                (*chunk, first_day, freeze_date),
            )
            for row in rows:
                require(row["adjustment"] == "qfq", "CANDIDATE_CONTEXT_NON_QFQ_BAR")
                close = row["close"]
                if not isinstance(close, (int, float)) or float(close) <= 0:
                    continue
                universe_bars.setdefault(str(row["ts_code"]), []).append(
                    {"trade_date": str(row["trade_date"]), "close": float(close)}
                )
    finally:
        connection.close()
    return {
        "schema_version": leadership.CONTEXT_SCHEMA,
        "freeze_date": freeze_date,
        "classification": {
            "scheme": "OFFICIAL_CSRC_LISTED_COMPANY_MAJOR_CLASS_PIT",
            "level": "MAJOR_CLASS_2_DIGIT",
            "snapshot_available_from": snapshot["available_from"],
            "published_at": snapshot["published_at"],
            "source_hash": snapshot["source_sha256"],
            "point_in_time": True,
        },
        "sector_price_method": "MEDIAN_MEMBER_PROXY",
        "industry_by_symbol": industry,
        "benchmark_bars": benchmark_rows,
        "universe_bars": universe_bars,
        "industry_bars": {},
    }


def _source_arm(by_id: Mapping[str, Mapping[str, Any]], arm_id: str) -> dict[str, Any]:
    arm = by_id[arm_id]
    symbols = arm.get("research_symbols")
    require(
        isinstance(symbols, list)
        and symbols == sorted(set(symbols))
        and arm.get("research_count") == len(symbols),
        f"CANDIDATE_VALIDATION_ARM_INVALID:{arm_id}",
    )
    validated_symbols = cast(list[str], symbols)
    return {
        "arm_id": arm_id,
        "role": arm.get("role"),
        "research_symbols": list(validated_symbols),
        "research_count": len(validated_symbols),
        "capacity_status": arm.get("capacity_status"),
        "rank": None,
        "predicted_return": None,
    }


def _derived_arm(arm_id: str, role: str, symbols: set[str]) -> dict[str, Any]:
    return {
        "arm_id": arm_id,
        "role": role,
        "research_symbols": sorted(symbols),
        "research_count": len(symbols),
        "capacity_status": (
            "PAUSED_NO_CANDIDATES" if not symbols
            else "INSUFFICIENT_FOR_TOP10_NO_FORCE_FILL" if len(symbols) < 10
            else "READY_FOR_DIAGNOSTIC_RESEARCH_CAPACITY" if len(symbols) <= 60
            else "ABOVE_PREFERRED_RANGE_NO_AUTOMATIC_TRUNCATION"
        ),
        "rank": None,
        "predicted_return": None,
    }


def build_candidate_validation(
    smd_result: Mapping[str, Any],
    sector_evidence: Mapping[str, Any],
    policy: Mapping[str, Any],
) -> dict[str, Any]:
    rules = validate_policy(policy)
    smd_body = deepcopy(dict(smd_result))
    smd_hash = smd_body.pop("output_sha256", None)
    sector_body = deepcopy(dict(sector_evidence))
    sector_hash = sector_body.pop("output_sha256", None)
    require(smd_hash == digest(smd_body), "CANDIDATE_VALIDATION_SMD_HASH_MISMATCH")
    require(
        sector_hash == digest(sector_body),
        "CANDIDATE_VALIDATION_SECTOR_HASH_MISMATCH",
    )
    freeze_date = str(smd_result.get("freeze_date") or "")
    require(
        smd_result.get("schema_version") == smd.OUTPUT_SCHEMA
        and sector_evidence.get("schema_version") == leadership.OUTPUT_SCHEMA
        and sector_evidence.get("freeze_date") == freeze_date
        and smd_result.get("pit_sector_evidence_sha256") == sector_hash
        and smd_result.get("returns_loaded") is False
        and smd_result.get("model_calls_made") == 0
        and smd_result.get("agent_calls_made") == 0
        and sector_evidence.get("returns_loaded") is False
        and sector_evidence.get("model_calls_made") == 0,
        "CANDIDATE_VALIDATION_SOURCE_IDENTITY_INVALID",
    )
    raw_arms = smd_result.get("arms")
    require(isinstance(raw_arms, list), "CANDIDATE_VALIDATION_SOURCE_ARMS_REQUIRED")
    by_id = {
        str(row.get("arm_id")): cast(Mapping[str, Any], row)
        for row in cast(list[Any], raw_arms)
        if isinstance(row, Mapping)
    }
    required = {smd.NATIVE_ARM, smd.PIT_M_ARM, smd.PIT_D_ARM, smd.MATCHED_MAINLINE_ARM}
    require(required <= set(by_id), "CANDIDATE_VALIDATION_SOURCE_ARMS_MISSING")
    n0 = set(cast(Sequence[str], by_id[smd.NATIVE_ARM]["research_symbols"]))
    p2 = set(cast(Sequence[str], by_id[smd.PIT_M_ARM]["research_symbols"]))
    p3 = set(cast(Sequence[str], by_id[smd.PIT_D_ARM]["research_symbols"]))
    require(p2 <= n0 and p3 <= n0, "CANDIDATE_VALIDATION_SOURCE_NOT_NATIVE_SUBSET")

    regime = str(_mapping(sector_evidence.get("market"), "CANDIDATE_MARKET_REQUIRED").get("regime"))
    require(regime in rules["regime_switch"], "CANDIDATE_MARKET_REGIME_INVALID")
    if regime == "RISK_ON":
        p5 = p2
    elif regime == "RISK_OFF":
        p5 = p3
    elif regime == "NEUTRAL":
        p5 = p2 | p3
    else:
        p5 = set()

    raw_companies = sector_evidence.get("companies")
    require(isinstance(raw_companies, list), "CANDIDATE_COMPANIES_REQUIRED")
    industry_by_symbol = {
        str(row.get("symbol")): str(row.get("industry_code") or "")
        for row in cast(list[Mapping[str, Any]], raw_companies)
    }
    require(n0 <= set(industry_by_symbol), "CANDIDATE_NATIVE_COMPANY_INCOMPLETE")
    target_industries = sorted({industry_by_symbol[symbol] for symbol in p3})
    null_seed = str(rules["matched_null"]["seed"])
    selected_by_industry: dict[str, dict[str, str]] = {}
    c0: set[str] = set()
    for industry_code in target_industries:
        candidates = sorted(
            symbol for symbol in n0 if industry_by_symbol[symbol] == industry_code
        )
        require(bool(candidates), "CANDIDATE_NULL_INDUSTRY_POOL_EMPTY")
        keyed = [
            (
                hashlib.sha256(
                    f"{null_seed}|{freeze_date}|{industry_code}|{symbol}".encode()
                ).hexdigest(),
                symbol,
            )
            for symbol in candidates
        ]
        stable_hash, selected = min(keyed)
        c0.add(selected)
        selected_by_industry[industry_code] = {
            "selected_symbol": selected,
            "selection_sha256": stable_hash,
            "eligible_pool_sha256": digest(candidates),
        }
    require(len(c0) == len(target_industries), "CANDIDATE_NULL_CAPACITY_MISMATCH")

    arms = [
        _source_arm(by_id, smd.NATIVE_ARM),
        _source_arm(by_id, smd.PIT_M_ARM),
        _source_arm(by_id, smd.PIT_D_ARM),
        _derived_arm(P5_ARM, f"PIT_REGIME_SWITCH_{regime}", p5),
        _source_arm(by_id, smd.MATCHED_MAINLINE_ARM),
        _derived_arm(C0_ARM, "P3_INDUSTRY_CAPACITY_MATCHED_STABLE_HASH_NULL", c0),
    ]
    require(tuple(row["arm_id"] for row in arms) == ARM_ORDER, "CANDIDATE_ARM_ORDER_DRIFTED")
    result = {
        "schema_version": OUTPUT_SCHEMA,
        "posture": rules["posture"],
        "freeze_date": freeze_date,
        "policy": rules,
        "policy_sha256": digest(rules),
        "smd_output_sha256": smd_hash,
        "sector_evidence_sha256": sector_hash,
        "market_regime": regime,
        "regime_date_paused": regime == "UNKNOWN",
        "c0_target_industries": target_industries,
        "c0_selected_by_industry": selected_by_industry,
        "arms": arms,
        "selection_frozen_before_outcomes": True,
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "formal_purchase_enabled": False,
    }
    result["output_sha256"] = digest(result)
    return result
