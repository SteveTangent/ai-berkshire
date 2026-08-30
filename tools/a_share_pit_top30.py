"""Approved, non-compensatory Top30 reduction after the genuine PIT screen."""
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sys
from typing import Any

import a_share_pit_quality_screen as screen


POLICY_PATH = "config/a_share_pit_top30_policy.json"
TOOL_PATH = "tools/a_share_pit_top30.py"
DESIGN_PATH = "docs/a-share-pit-top30.md"
OUTPUT_SCHEMA = "AsharePITReducedCandidates.v1"
POLICY_SCHEMA = "AsharePITCandidateReductionPolicy.v1"
METRIC_PRIORITY = (
    ("ten_year_average_roe", "descending"),
    ("five_year_average_ocf_to_net_profit", "descending"),
    ("five_year_adjusted_share_dilution", "ascending"),
)
STATUS_PRIORITY = ("PASS_STRICT", "REVIEW_EXEMPT")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise screen.InputContractError(message)


def validate_policy(policy: Any) -> dict[str, Any]:
    _require(isinstance(policy, dict), "reducer policy must be an object")
    expected_keys = {
        "schema_version", "policy_id", "authorized_at", "authorization",
        "maximum_candidates", "eligible_status_priority", "metric_priority",
        "numeric_precision", "complete_economic_tie_break", "selection_method",
        "fill_from_reject_or_unknown", "sector_quota", "return_based_tuning_allowed",
        "model_allowed", "formal_purchase_enabled",
    }
    _require(set(policy) == expected_keys, "reducer policy fields drifted")
    maximum = policy["maximum_candidates"]
    _require(type(maximum) is int and 1 <= maximum <= 30, "candidate cap must be 1..30")
    _require(
        policy["schema_version"] == POLICY_SCHEMA
        and policy["policy_id"] == "berkshire_quality_lexicographic_v1"
        and tuple(policy["eligible_status_priority"]) == STATUS_PRIORITY
        and policy["metric_priority"] == [
            {"metric": name, "direction": direction}
            for name, direction in METRIC_PRIORITY
        ]
        and policy["numeric_precision"] == "upstream_screen_six_decimal_display"
        and policy["complete_economic_tie_break"] == "symbol_ascending_transport_only"
        and policy["selection_method"] == "strict_lexicographic_no_blending_no_slack"
        and policy["sector_quota"] is None
        and all(policy[key] is False for key in (
            "fill_from_reject_or_unknown", "return_based_tuning_allowed",
            "model_allowed", "formal_purchase_enabled",
        )),
        "approved reducer semantics drifted",
    )
    _require(bool(policy["authorized_at"] and policy["authorization"]), "authorization is missing")
    return dict(policy)


def _number(value: Any, label: str) -> Decimal:
    _require(not isinstance(value, bool) and value is not None, f"missing numeric {label}")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise screen.InputContractError(f"invalid numeric {label}") from exc
    _require(number.is_finite(), f"non-finite numeric {label}")
    return number


def reduce_screen_result(result: Mapping[str, Any], policy: Mapping[str, Any]) -> dict[str, Any]:
    """Pure reduction; formal entry point below re-executes the attested screen."""
    rules = validate_policy(dict(policy))
    body = dict(result)
    supplied_hash = body.pop("output_sha256", None)
    _require(supplied_hash == screen.canonical_sha256(body), "screen output hash mismatch")
    _require(
        result.get("schema_version") == screen.OUTPUT_SCHEMA
        and result.get("artifact_class") == "FORMAL"
        and result.get("data_attestation_status") == "PASSED"
        and result.get("eligible_for_phase4") is True
        and result.get("ranking_policy") == "none"
        and result.get("strategy_rank") is None,
        "only formally released unranked screens can be reduced",
    )
    rows = result.get("results")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise screen.InputContractError("invalid screen rows")
    symbols = [str(row.get("symbol") or "") for row in rows]
    _require(all(symbols) and len(set(symbols)) == len(symbols), "duplicate or empty screen symbol")
    counts = Counter(str(row.get("status")) for row in rows)
    _require(set(counts) <= set(screen.ALLOWED_STATUSES), "unknown screen classification")
    summary = result.get("summary") or {}
    _require(
        summary.get("company_count") == len(rows)
        and summary.get("status_counts") == {status: counts[status] for status in screen.ALLOWED_STATUSES},
        "screen summary mismatch",
    )
    eligible = []
    for row in rows:
        _require(row.get("strategy_rank") is None, "upstream row was already ranked")
        if row["status"] not in STATUS_PRIORITY:
            continue
        checks = row.get("checks") or []
        _require(
            len(checks) == 7
            and {item.get("index") for item in checks} == set(range(1, 8))
            and len({item.get("metric") for item in checks}) == 7,
            "eligible row lacks the seven upstream checks",
        )
        states = {item.get("status") for item in checks}
        allowed = {"PASS", "N/A"} if row["status"] == "PASS_STRICT" else {"PASS", "N/A", "EXEMPT_REVIEW"}
        _require(states <= allowed, "eligible row contains a failed or unknown check")
        _require(row["status"] != "REVIEW_EXEMPT" or "EXEMPT_REVIEW" in states, "review classification lacks exemption")
        metrics = {item["metric"]: item for item in checks}
        sort_values = {}
        numeric_key = []
        for name, direction in METRIC_PRIORITY:
            _require(name in metrics, f"missing reducer metric {name}")
            value = _number(metrics[name].get("value"), name)
            sort_values[name] = str(value)
            numeric_key.append(-value if direction == "descending" else value)
        key = (STATUS_PRIORITY.index(row["status"]), *numeric_key, row["symbol"])
        eligible.append((key, row, sort_values))
    eligible.sort(key=lambda item: item[0])
    maximum = rules["maximum_candidates"]
    ranked = []
    for index, (_key, row, values) in enumerate(eligible, start=1):
        ranked.append({
            "symbol": row["symbol"],
            "name": row.get("name", ""),
            "upstream_status": row["status"],
            "candidate_rank": index,
            "selected": index <= maximum,
            "reason": "within_frozen_capacity" if index <= maximum else "capacity_only_not_quality_rejection",
            "requires_qualitative_review": row["status"] == "REVIEW_EXEMPT",
            "sort_values": values,
            "exemptions": row.get("exemptions", []),
            "screen_record_sha256": screen.canonical_sha256(row),
        })
    selected = [row for row in ranked if row["selected"]]
    return {
        "schema_version": OUTPUT_SCHEMA,
        "artifact_class": "TEST_ONLY",
        "posture": "RESEARCH_TRIAGE_NOT_INVESTMENT_RECOMMENDATION",
        "candidate_owner": "approved_ai_berkshire_fork",
        "freeze_at": result["freeze_at"],
        "input_sha256": result["input_sha256"],
        "screen_output_sha256": supplied_hash,
        "screen_summary": dict(summary),
        "policy": rules,
        "policy_sha256": screen.canonical_sha256(rules),
        "qualifying_count": len(ranked),
        "selected_count": len(selected),
        "candidates": selected,
        "eligible_ranking": ranked,
        "candidate_members_sha256": screen.canonical_sha256(sorted(row["symbol"] for row in selected)),
        "candidate_order_sha256": screen.canonical_sha256([row["symbol"] for row in selected]),
        "ranking_policy": rules["selection_method"],
        "upstream_classifications_unchanged": True,
        "model_calls_made": 0,
        "formal_purchase_enabled": False,
    }


def run_reducer(payload: Any, attestation: Any, *, repository_root: Path | None = None, release_path: str = screen.PHASE3_RELEASE_PATH) -> tuple[dict[str, Any], dict[str, Any]]:
    root = repository_root or Path(__file__).resolve().parents[1]
    for path in (TOOL_PATH, POLICY_PATH, DESIGN_PATH):
        screen._verify_committed_path(root, path)
    policy = validate_policy(screen._load_json(root / POLICY_PATH))
    upstream = screen.run_screen(payload, repository_root=root, phase3_attestation=attestation, release_path=release_path)
    reduced = reduce_screen_result(upstream, policy)
    reduced["artifact_class"] = "FORMAL"
    reduced["release_status"] = upstream["release_status"]
    reduced["strategy_identity"] = dict(upstream["strategy_identity"])
    reduced["reducer_identity"] = {
        "repository": screen.APPROVED_FORK_REPOSITORY,
        "commit": screen._git_head(root),
        "tool_path": TOOL_PATH,
        "tool_sha256": screen._file_sha256(root / TOOL_PATH),
        "policy_path": POLICY_PATH,
        "policy_file_sha256": screen._file_sha256(root / POLICY_PATH),
        "design_sha256": screen._file_sha256(root / DESIGN_PATH),
    }
    reduced["phase3_release"] = upstream["phase3_release"]
    reduced["output_sha256"] = screen.canonical_sha256(reduced)
    return upstream, reduced


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--phase3-attestation", required=True, type=Path)
    parser.add_argument("--screen-output", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        _require(args.screen_output.resolve() != args.output.resolve(), "output paths must differ")
        _require(not args.screen_output.exists() and not args.output.exists(), "output already exists; refusing evaluation")
        upstream, reduced = run_reducer(screen._load_json(args.input), screen._load_json(args.phase3_attestation))
        screen._write_json(args.screen_output, upstream)
        screen._write_json(args.output, reduced)
    except (OSError, json.JSONDecodeError, screen.InputContractError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({
        "status": "completed", "freeze_at": reduced["freeze_at"],
        "qualifying_count": reduced["qualifying_count"], "selected_count": reduced["selected_count"],
        "screen_output_sha256": upstream["output_sha256"], "output_sha256": reduced["output_sha256"],
        "output": str(args.output),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
