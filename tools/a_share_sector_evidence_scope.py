"""Build the approved evidence-not-veto Berkshire research scope.

The existing sector tool remains byte-for-byte frozen for historical policy-A
diagnostics.  This module reuses its audited S/M/D labels, exposes causal
comparison arms, and changes only admission: every unique S/M/D representative
enters the active research scope regardless of sector state.  It never reads
future returns, calls a model, ranks companies, or emits a trade action.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any, Mapping, cast

import a_share_sector_leadership as baseline
import a_share_sector_leadership_ablation as prior_ablation
from a_share_top10_research import ContractError, digest, require


POLICY_PATH = "config/a_share_sector_evidence_scope_policy.json"
POLICY_SCHEMA = "AshareSectorEvidenceScopePolicy.v1"
OUTPUT_SCHEMA = "AshareSectorEvidenceCausalScopes.v1"
ARM_ORDER = (
    "N0_NATIVE_ELIGIBLE",
    "L0_ALL_CURRENT_SMD",
    "S0_STRUCTURAL_ONLY",
    "M0_MARKET_RELATIVE_ONLY",
    "D0_DEFENSIVE_ONLY",
    "G0_HISTORICAL_HARD_GATE",
    "L1_ALL_SINGLE_TREND_SRD",
)
ACTIVE_ARM = "L0_ALL_CURRENT_SMD"
S_LABEL = "STRUCTURAL_FINANCIAL_CANDIDATE"
M_LABEL = "MARKET_RELATIVE_LEADER"
D_LABEL = "DEFENSIVE_LEADER"
R4_LABEL = prior_ablation.RELATIVE_LABEL


def _mapping(value: Any, code: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ContractError(code)
    return cast(Mapping[str, Any], value)


def validate_policy(value: Any) -> dict[str, Any]:
    policy = deepcopy(dict(_mapping(value, "EVIDENCE_SCOPE_POLICY_REQUIRED")))
    require(
        set(policy)
        == {
            "schema_version", "policy_id", "authorized_at", "authorization",
            "active_scope_arm", "arm_order", "scope", "semantics",
            "return_based_tuning_allowed", "model_allowed",
            "automatic_retry_allowed", "fallback_allowed",
            "formal_purchase_enabled",
        },
        "EVIDENCE_SCOPE_POLICY_FIELDS_DRIFTED",
    )
    require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy["policy_id"] == "berkshire_sector_evidence_scope_v1"
        and bool(policy["authorized_at"] and policy["authorization"])
        and policy["active_scope_arm"] == ACTIVE_ARM
        and tuple(policy["arm_order"]) == ARM_ORDER,
        "EVIDENCE_SCOPE_POLICY_IDENTITY_DRIFTED",
    )
    scope = _mapping(policy["scope"], "EVIDENCE_SCOPE_LIMITS_REQUIRED")
    require(
        scope
        == {
            "minimum_for_top10": 11,
            "maximum_for_paid_research": 60,
            "specialist_batch_maximum": 12,
            "force_fill": False,
            "automatic_truncation": False,
        },
        "EVIDENCE_SCOPE_LIMITS_DRIFTED",
    )
    semantics = _mapping(policy["semantics"], "EVIDENCE_SCOPE_SEMANTICS_REQUIRED")
    require(
        semantics
        == {
            "all_unique_smd_leaders_enter_research": True,
            "sector_state_is_evidence_only": True,
            "market_regime_is_evidence_only": True,
            "alpha_and_macd_are_evidence_only": True,
            "labels_are_scores": False,
            "deterministic_rank_exists": False,
            "team_lead_owns_final_top10": True,
        },
        "EVIDENCE_SCOPE_SEMANTICS_DRIFTED",
    )
    require(
        all(
            policy[key] is False
            for key in (
                "return_based_tuning_allowed", "model_allowed",
                "automatic_retry_allowed", "fallback_allowed",
                "formal_purchase_enabled",
            )
        ),
        "EVIDENCE_SCOPE_SAFETY_DRIFTED",
    )
    return policy


def _status(count: int, policy: Mapping[str, Any]) -> str:
    scope = _mapping(policy["scope"], "EVIDENCE_SCOPE_LIMITS_REQUIRED")
    if count < int(scope["minimum_for_top10"]):
        return "INSUFFICIENT_SCOPE_FOR_TOP10"
    if count > int(scope["maximum_for_paid_research"]):
        return "REQUIRES_CAPACITY_REVIEW_NO_AUTOMATIC_TRUNCATION"
    return "READY"


def _arm(
    *,
    arm_id: str,
    role: str,
    companies: list[Mapping[str, Any]],
    members: set[str],
    reasons: Mapping[str, list[str]],
    policy: Mapping[str, Any],
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for raw in companies:
        row = deepcopy(dict(raw))
        symbol = str(row["symbol"])
        row["baseline_research_disposition"] = row["research_disposition"]
        row["research_disposition"] = "RESEARCH" if symbol in members else "NOT_SELECTED"
        row["membership_reasons"] = list(reasons.get(symbol, []))
        rows.append(row)
    symbols = sorted(members)
    state_counts: dict[str, int] = {}
    for row in rows:
        if row["research_disposition"] != "RESEARCH":
            continue
        state = str(row.get("sector_state") or "UNKNOWN")
        state_counts[state] = state_counts.get(state, 0) + 1
    return {
        "arm_id": arm_id,
        "role": role,
        "companies": rows,
        "research_symbols": symbols,
        "research_scope_status": _status(len(symbols), policy),
        "sector_state_counts": dict(sorted(state_counts.items())),
        "rank": None,
        "predicted_return": None,
    }


def build_pit_evidence_scopes(
    financial_evidence: Mapping[str, Any],
    frozen_sector: Mapping[str, Any],
    evidence_scope_policy: Mapping[str, Any],
) -> dict[str, Any]:
    """Adapt an already-built PIT sector map without the legacy index ablation.

    The historical ``build_evidence_scopes`` path also builds an R4 experiment
    that requires published industry-index bars.  Candidate validation uses the
    official PIT industry snapshot plus a median-member sector proxy instead,
    so invoking that unrelated experiment would reject otherwise valid inputs.
    This adapter preserves the N0/L0/S/M/D and historical-gate semantics needed
    downstream; the unavailable R4/L1 diagnostic is represented explicitly as
    empty rather than silently substituted.
    """
    rules = validate_policy(evidence_scope_policy)
    sector_body = deepcopy(dict(frozen_sector))
    sector_hash = sector_body.pop("output_sha256", None)
    require(sector_hash == digest(sector_body), "PIT_SCOPE_SECTOR_HASH_MISMATCH")
    require(
        frozen_sector.get("schema_version") == baseline.OUTPUT_SCHEMA
        and frozen_sector.get("financial_evidence_sha256")
        == digest(financial_evidence)
        and frozen_sector.get("returns_loaded") is False
        and frozen_sector.get("model_calls_made") == 0,
        "PIT_SCOPE_SECTOR_IDENTITY_INVALID",
    )
    freeze_date = str(frozen_sector.get("freeze_date") or "")
    classification = _mapping(
        frozen_sector.get("classification"), "PIT_SCOPE_CLASSIFICATION_REQUIRED"
    )
    available_from = str(classification.get("snapshot_available_from") or "").replace(
        "-", ""
    )[:8]
    published_at = str(classification.get("published_at") or "").replace("-", "")[:8]
    require(
        len(freeze_date) == len(available_from) == len(published_at) == 8
        and freeze_date.isdigit()
        and available_from.isdigit()
        and published_at.isdigit()
        and classification.get("point_in_time") is True
        and available_from <= freeze_date
        and published_at <= freeze_date
        and frozen_sector.get("sector_price_method")
        in {"PUBLISHED_INDUSTRY_INDEX", "MEDIAN_MEMBER_PROXY"},
        "PIT_SCOPE_CLASSIFICATION_IDENTITY_INVALID",
    )
    companies_raw = frozen_sector.get("companies")
    records_raw = financial_evidence.get("records")
    require(
        isinstance(companies_raw, list) and isinstance(records_raw, list),
        "PIT_SCOPE_COMPANIES_REQUIRED",
    )
    companies = cast(list[Mapping[str, Any]], companies_raw)
    native = {str(row.get("symbol") or "") for row in companies}
    financial_symbols = {
        str(row.get("symbol") or "")
        for row in cast(list[Mapping[str, Any]], records_raw)
    }
    require(
        "" not in native and native == financial_symbols and len(native) == len(companies),
        "PIT_SCOPE_NATIVE_UNIVERSE_DRIFT",
    )
    labels = {
        str(row["symbol"]): set(cast(list[str], row.get("leader_labels") or []))
        for row in companies
    }
    structural = {symbol for symbol, values in labels.items() if S_LABEL in values}
    market = {symbol for symbol, values in labels.items() if M_LABEL in values}
    defensive = {symbol for symbol, values in labels.items() if D_LABEL in values}
    all_current = structural | market | defensive
    hard_gate = set(cast(list[str], frozen_sector.get("research_symbols") or []))
    require(hard_gate <= all_current, "PIT_SCOPE_HARD_GATE_NOT_CURRENT_LEADER")

    memberships = {
        "N0_NATIVE_ELIGIBLE": native,
        "L0_ALL_CURRENT_SMD": all_current,
        "S0_STRUCTURAL_ONLY": structural,
        "M0_MARKET_RELATIVE_ONLY": market,
        "D0_DEFENSIVE_ONLY": defensive,
        "G0_HISTORICAL_HARD_GATE": hard_gate,
        "L1_ALL_SINGLE_TREND_SRD": set(),
    }
    roles = {
        "N0_NATIVE_ELIGIBLE": "DESCRIPTIVE_NATIVE_REFERENCE_NOT_AGENT_SCOPE",
        "L0_ALL_CURRENT_SMD": "APPROVED_ACTIVE_SCOPE",
        "S0_STRUCTURAL_ONLY": "CAUSAL_LABEL_DIAGNOSTIC",
        "M0_MARKET_RELATIVE_ONLY": "CAUSAL_LABEL_DIAGNOSTIC",
        "D0_DEFENSIVE_ONLY": "CAUSAL_LABEL_DIAGNOSTIC",
        "G0_HISTORICAL_HARD_GATE": "HISTORICAL_POLICY_CONTROL",
        "L1_ALL_SINGLE_TREND_SRD": "UNAVAILABLE_REQUIRES_PUBLISHED_INDUSTRY_INDEX",
    }
    reasons = {
        arm_id: {
            symbol: (
                ["UPSTREAM_QUALITY_ELIGIBLE"]
                if arm_id == "N0_NATIVE_ELIGIBLE"
                else sorted(labels[symbol])
                if arm_id == "L0_ALL_CURRENT_SMD"
                else [
                    {
                        "S0_STRUCTURAL_ONLY": S_LABEL,
                        "M0_MARKET_RELATIVE_ONLY": M_LABEL,
                        "D0_DEFENSIVE_ONLY": D_LABEL,
                        "G0_HISTORICAL_HARD_GATE": "HISTORICAL_POLICY_A_ADMISSION",
                    }[arm_id]
                ]
            )
            for symbol in members
        }
        for arm_id, members in memberships.items()
    }
    arms = [
        _arm(
            arm_id=arm_id,
            role=roles[arm_id],
            companies=companies,
            members=memberships[arm_id],
            reasons=reasons[arm_id],
            policy=rules,
        )
        for arm_id in ARM_ORDER
    ]
    active = next(arm for arm in arms if arm["arm_id"] == ACTIVE_ARM)
    result = {
        "schema_version": OUTPUT_SCHEMA,
        "posture": "BERKSHIRE_PIT_PROXY_SCOPE_NOT_RETURN_RANK_OR_TRADE",
        "freeze_date": freeze_date,
        "policy": rules,
        "policy_sha256": digest(rules),
        "source_mode": "DIRECT_FROM_VERIFIED_PIT_SECTOR_MAP",
        "baseline_output_sha256": sector_hash,
        "prior_ablation_output_sha256": None,
        "unavailable_diagnostics": {
            "L1_ALL_SINGLE_TREND_SRD": "PUBLISHED_INDUSTRY_INDEX_NOT_AVAILABLE"
        },
        "active_scope_arm": ACTIVE_ARM,
        "arm_order": list(ARM_ORDER),
        "arms": arms,
        "baseline": deepcopy(dict(frozen_sector)),
        "coverage": frozen_sector["coverage"],
        "market": frozen_sector["market"],
        "sectors": frozen_sector["sectors"],
        "active_research_symbols": active["research_symbols"],
        "active_scope_status": active["research_scope_status"],
        "ready_for_paid_agents": False,
        "sector_state_is_evidence_only": True,
        "labels_are_scores": False,
        "rank": None,
        "predicted_return": None,
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "formal_purchase_enabled": False,
    }
    result["output_sha256"] = digest(result)
    return result


def build_evidence_scopes(
    financial_evidence: Mapping[str, Any],
    context: Mapping[str, Any],
    baseline_policy: Mapping[str, Any],
    prior_ablation_policy: Mapping[str, Any],
    evidence_scope_policy: Mapping[str, Any],
) -> dict[str, Any]:
    rules = validate_policy(evidence_scope_policy)
    causal_source = prior_ablation.build_six_arm_ablation(
        financial_evidence, context, baseline_policy, prior_ablation_policy
    )
    frozen = causal_source["baseline"]
    companies = cast(list[Mapping[str, Any]], frozen["companies"])
    by_symbol = {str(row["symbol"]): row for row in companies}
    require(len(by_symbol) == len(companies), "EVIDENCE_SCOPE_DUPLICATE_SYMBOL")

    label_sets = {
        symbol: set(cast(list[str], row.get("leader_labels") or []))
        for symbol, row in by_symbol.items()
    }
    native = set(by_symbol)
    structural = {symbol for symbol, labels in label_sets.items() if S_LABEL in labels}
    market = {symbol for symbol, labels in label_sets.items() if M_LABEL in labels}
    defensive = {symbol for symbol, labels in label_sets.items() if D_LABEL in labels}
    all_current = structural | market | defensive
    hard_gate = set(cast(list[str], frozen["research_symbols"]))

    r4 = next(
        arm for arm in causal_source["arms"]
        if arm["arm_id"] == "R4_SINGLE_RELATIVE_TREND"
    )
    r4_rows = {str(row["symbol"]): row for row in r4["companies"]}
    require(set(r4_rows) == native, "EVIDENCE_SCOPE_R4_UNIVERSE_DRIFT")
    all_r4 = {
        symbol
        for symbol, row in r4_rows.items()
        if set(cast(list[str], row.get("arm_leader_labels") or []))
        & {S_LABEL, R4_LABEL, D_LABEL}
    }

    reason_maps: dict[str, dict[str, list[str]]] = {
        "N0_NATIVE_ELIGIBLE": {
            symbol: ["UPSTREAM_QUALITY_ELIGIBLE"] for symbol in native
        },
        "L0_ALL_CURRENT_SMD": {
            symbol: sorted(label_sets[symbol]) for symbol in all_current
        },
        "S0_STRUCTURAL_ONLY": {
            symbol: [S_LABEL] for symbol in structural
        },
        "M0_MARKET_RELATIVE_ONLY": {
            symbol: [M_LABEL] for symbol in market
        },
        "D0_DEFENSIVE_ONLY": {
            symbol: [D_LABEL] for symbol in defensive
        },
        "G0_HISTORICAL_HARD_GATE": {
            symbol: ["HISTORICAL_POLICY_A_ADMISSION"] for symbol in hard_gate
        },
        "L1_ALL_SINGLE_TREND_SRD": {
            symbol: sorted(
                set(cast(list[str], r4_rows[symbol].get("arm_leader_labels") or []))
                & {S_LABEL, R4_LABEL, D_LABEL}
            )
            for symbol in all_r4
        },
    }
    memberships = {
        "N0_NATIVE_ELIGIBLE": native,
        "L0_ALL_CURRENT_SMD": all_current,
        "S0_STRUCTURAL_ONLY": structural,
        "M0_MARKET_RELATIVE_ONLY": market,
        "D0_DEFENSIVE_ONLY": defensive,
        "G0_HISTORICAL_HARD_GATE": hard_gate,
        "L1_ALL_SINGLE_TREND_SRD": all_r4,
    }
    roles = {
        "N0_NATIVE_ELIGIBLE": "DESCRIPTIVE_NATIVE_REFERENCE_NOT_AGENT_SCOPE",
        "L0_ALL_CURRENT_SMD": "APPROVED_ACTIVE_SCOPE",
        "S0_STRUCTURAL_ONLY": "CAUSAL_LABEL_DIAGNOSTIC",
        "M0_MARKET_RELATIVE_ONLY": "CAUSAL_LABEL_DIAGNOSTIC",
        "D0_DEFENSIVE_ONLY": "CAUSAL_LABEL_DIAGNOSTIC",
        "G0_HISTORICAL_HARD_GATE": "HISTORICAL_POLICY_CONTROL",
        "L1_ALL_SINGLE_TREND_SRD": "CAUSAL_MARKET_LABEL_DIAGNOSTIC",
    }
    require(hard_gate <= all_current, "HARD_GATE_NOT_SUBSET_OF_CURRENT_LEADERS")
    arms = [
        _arm(
            arm_id=arm_id,
            role=roles[arm_id],
            companies=companies,
            members=memberships[arm_id],
            reasons=reason_maps[arm_id],
            policy=rules,
        )
        for arm_id in ARM_ORDER
    ]
    active = next(arm for arm in arms if arm["arm_id"] == ACTIVE_ARM)
    require(
        all(
            row["research_disposition"] == "RESEARCH"
            for row in active["companies"]
            if row["leader_labels"]
        ),
        "SECTOR_STATE_STILL_VETOES_ACTIVE_LEADER",
    )
    require(
        all(
            row["research_disposition"] == "NOT_SELECTED"
            for row in active["companies"]
            if not row["leader_labels"]
        ),
        "NON_LEADER_ENTERED_ACTIVE_SCOPE",
    )
    result = {
        "schema_version": OUTPUT_SCHEMA,
        "posture": "BERKSHIRE_RESEARCH_SCOPE_CAUSAL_EVIDENCE_NOT_RETURN_RANK_OR_TRADE",
        "freeze_date": frozen["freeze_date"],
        "policy": rules,
        "policy_sha256": digest(rules),
        "baseline_output_sha256": frozen["output_sha256"],
        "prior_ablation_output_sha256": causal_source["output_sha256"],
        "active_scope_arm": ACTIVE_ARM,
        "arm_order": list(ARM_ORDER),
        "arms": arms,
        "baseline": frozen,
        "coverage": frozen["coverage"],
        "market": frozen["market"],
        "sectors": frozen["sectors"],
        "active_research_symbols": active["research_symbols"],
        "active_scope_status": active["research_scope_status"],
        "ready_for_paid_agents": bool(
            frozen["formal_data_ready"]
            and active["research_scope_status"] == "READY"
        ),
        "sector_state_is_evidence_only": True,
        "labels_are_scores": False,
        "rank": None,
        "predicted_return": None,
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "formal_purchase_enabled": False,
    }
    result["output_sha256"] = digest(result)
    return result


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--financial-evidence", required=True, type=Path)
    parser.add_argument("--context", required=True, type=Path)
    parser.add_argument("--baseline-policy", default=Path(baseline.POLICY_PATH), type=Path)
    parser.add_argument(
        "--prior-ablation-policy", default=Path(prior_ablation.POLICY_PATH), type=Path
    )
    parser.add_argument("--policy", default=Path(POLICY_PATH), type=Path)
    args = parser.parse_args()
    result = build_evidence_scopes(
        json.loads(args.financial_evidence.read_text(encoding="utf-8")),
        json.loads(args.context.read_text(encoding="utf-8")),
        json.loads(args.baseline_policy.read_text(encoding="utf-8")),
        json.loads(args.prior_ablation_policy.read_text(encoding="utf-8")),
        json.loads(args.policy.read_text(encoding="utf-8")),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
