"""Tongheng v1 release verification and read-only historical account replay.

No data collection, model call, account mutation or brokerage connection. The
frozen economic implementation stays intact; this entry owns release identity.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import sys

FORK = Path(__file__).resolve().parents[1]
CURRENT = "config/a_share_trade_assistant_recommended_policy.json"
PARITY_FIELDS = (
    "daily", "orders", "actions", "attributions", "review_decisions",
    "last_mark", "final_liquidation", "parameters",
)


class FreezeError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise FreezeError(message)


def normal_python():
    # The historical settlement engine contains assertions. Never let -O
    # silently disable its integrity checks through the current entry point.
    require(sys.flags.optimize == 0, "OPTIMIZED_PYTHON_NOT_ALLOWED")


def safe_path(root, relative):
    require(isinstance(relative, str) and relative, "EMPTY_BINDING_PATH")
    raw = Path(relative)
    require(not raw.is_absolute() and ".." not in raw.parts, "UNSAFE_BINDING_PATH")
    result = (root / raw).resolve()
    require(result.is_relative_to(root.resolve()), "BINDING_ESCAPES_REPOSITORY")
    require(result.is_file(), f"MISSING_BOUND_FILE:{relative}")
    return result


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def check_bindings(root, bindings):
    require(isinstance(bindings, dict) and bool(bindings), "EMPTY_BINDINGS")
    for relative, expected in bindings.items():
        require(sha(safe_path(root, relative)) == expected, f"HASH_DRIFT:{relative}")
    return len(bindings)


def load_frozen_policy(root=FORK):
    normal_python()
    current = read(safe_path(root, CURRENT))
    require(current.get("schema") == "BerkshireCurrentStrategy.v2", "CURRENT_SCHEMA")
    require(current.get("formal_purchase_enabled") is False and current.get("real_orders_enabled") is False,
            "CURRENT_POINTER_CANNOT_ENABLE_ORDERS")
    require(current.get("frozen_policy_path") == "config/strategies/tongheng-v1.json", "VERSION_PATH_DRIFT")
    path = safe_path(root, current["frozen_policy_path"])
    require(sha(path) == current["frozen_policy_sha256"], "FROZEN_POLICY_HASH_DRIFT")
    policy = read(path)
    require(policy.get("schema") == "BerkshireFrozenStrategy.v1", "FROZEN_SCHEMA")
    require(policy["strategy_id"] == current["strategy_id"] == "TONGHENG_K1_V1", "STRATEGY_ID_DRIFT")
    require(policy["formal_purchase_enabled"] is False and policy["real_orders_enabled"] is False,
            "RESEARCH_RELEASE_CANNOT_ENABLE_ORDERS")
    require(policy["asv3_runtime_allowed"] is False, "ASV3_RUNTIME_NOT_ALLOWED")
    require(policy["execution"] == dict(selection="P5", review_sessions=20, retain_rank=20,
                                       industry_cap=2, rebalance="KEEP_SHARES"),
            "FROZEN_EXECUTION_DRIFT")
    check_bindings(root, policy["implementation_bindings"])
    return current, policy


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True,
                          capture_output=True, text=True).stdout.strip()


def preflight(root=FORK):
    current, policy = load_frozen_policy(root)
    identity = policy["identity"]
    head = git(root, "rev-parse", "HEAD")
    origin = git(root, "remote", "get-url", "origin")
    require(origin in identity["allowed_origins"], "UNAPPROVED_FORK_ORIGIN")
    for ancestor in (identity["upstream_commit"], identity["research_baseline_commit"]):
        git(root, "merge-base", "--is-ancestor", ancestor, head)
    require(not git(root, "status", "--porcelain", "--untracked-files=all"),
            "UNCOMMITTED_FORK_CHANGES")
    return policy, dict(
        status="PASS", strategy_id=policy["strategy_id"], name=policy["display_name"],
        fork_commit=head, origin=origin, upstream_commit=identity["upstream_commit"],
        research_baseline_commit=identity["research_baseline_commit"],
        policy_sha256=current["frozen_policy_sha256"],
        bound_implementation_files=len(policy["implementation_bindings"]),
        checked_at=datetime.now(timezone.utc).isoformat(),
        scope="release identity and exact frozen implementation; not Alpha validation",
        model_calls=0, real_orders=0, formal_purchase_enabled=False,
    )


def replay_case(policy, case, root=FORK):
    normal_python()
    # All local input and original output bytes are bound before importing the
    # historical implementation or rebuilding a single account decision.
    check_bindings(root, case["bindings"])
    import numpy as np
    import a_share_candidate_event_study as events
    import a_share_ten_session_portfolio as portfolio
    from a_share_coverage_run import simulate
    from a_share_fusion_run import SignalDays, stats
    from a_share_fusion_signals import buffered_targets
    from a_share_portfolio_io import digest

    data = read(safe_path(root, case["raw_path"]))
    frozen = read(safe_path(root, case["signal_path"]))
    meta = read(safe_path(root, case["feature_metadata_path"]))
    original = read(safe_path(root, case["result_path"]))
    require(data["payload_sha256"] == digest({k: v for k, v in data.items() if k != "payload_sha256"}),
            "RAW_PAYLOAD_DRIFT")
    require(frozen["content_sha256"] == digest({k: v for k, v in frozen.items() if k != "content_sha256"}),
            "SIGNAL_PAYLOAD_DRIFT")
    with np.load(safe_path(root, case["feature_path"]), allow_pickle=False) as arrays:
        close, traded, exits = (arrays[k] for k in ("close", "traded", "exit"))
    expected_shape = (len(meta["sessions"]), len(meta["symbols"]))
    require(close.shape == traded.shape == exits.shape == expected_shape, "FEATURE_SHAPE_DRIFT")
    # Non-traded/unknown feature cells are allowed outside reviewed candidates;
    # this does not impute source values or change the original coverage list.
    dates = {d: i for i, d in enumerate(meta["sessions"])}
    index = {s: i for i, s in enumerate(meta["symbols"])}
    views = {s: SignalDays(index[s], dates, close, traded, exits) for s in data["securities"]}
    account_policy = read(safe_path(root, policy["account_policy_path"]))
    evidence = sorted([e for sec in data["securities"].values()
                       for e in sec.get("corporate_action_evidence", [])],
                      key=lambda e: (e["ts_code"], e["ex_date"], e["raw_row_sha256"]))
    protocol = portfolio.protocol(account_policy)
    protocol["approved_corporate_action_evidence_sha256"] = digest(evidence)
    protocol["cash_precision_policy"] = read(safe_path(root, policy["capital_protocol_path"]))["cash_precision_policy"]
    facts, _ = events._approved_action_facts(data, protocol, set(data["securities"]))
    execution = policy["execution"]
    spec = dict(id=case["historical_arm"], selection=execution["selection"],
                review_sessions=execution["review_sessions"], retain_rank=execution["retain_rank"])
    config = {**case["dates"], "industry_cap": execution["industry_cap"], "rebalance": execution["rebalance"]}
    result = simulate(spec, account_policy, data, views, facts, frozen["periods"], case["bps"], config)
    parity = {key: result[key] == original[key] for key in PARITY_FIELDS}
    require(all(parity.values()), f"ACCOUNT_REPLAY_DRIFT:{case['id']}:{parity}")
    periods = {p["day"]: p for p in frozen["periods"]}
    for decision in result["review_decisions"]:
        period = periods[decision["day"]]
        targets = buffered_targets(decision["held_before_review"], period["entries"][execution["selection"]],
                                   period["industry"], retain=execution["retain_rank"], cap=execution["industry_cap"])
        require(targets == decision["next_open_targets"], "TARGET_PARITY_DRIFT")
    summary = stats(result, data, list(periods), account_policy)
    require(summary["accounting_check"]["status"] == "PASS", "ACCOUNTING_RECONCILIATION_FAILED")
    require(summary["raw_price_check"]["status"] == "PASS", "RAW_REPRICING_FAILED")
    return dict(
        id=case["id"], historical_arm=case["historical_arm"], status="PASS",
        parity=parity, dates=case["dates"], slippage_bps=case["bps"],
        daily_rows=len(result["daily"]), signal_snapshot_count=len(periods),
        actual_review_count=len(result["review_decisions"]),
        original_result_sha256=case["bindings"][case["result_path"]],
        replay_economic_payload_sha256=digest({k: result[k] for k in PARITY_FIELDS}),
        net_total_return=summary["net_total_return"],
        accounting_check=summary["accounting_check"], raw_price_check=summary["raw_price_check"],
        new_forward_observations=0, new_strategy_experiment=False,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("verify", "replay"))
    parser.add_argument("--case", choices=("all", "old-5bps", "old-10bps", "old-20bps", "recent-10bps", "recent-20bps"), default="all")
    args = parser.parse_args()
    try:
        policy, result = preflight()
        if args.command == "replay":
            cases = [c for c in policy["historical_replay_cases"] if args.case in ("all", c["id"])]
            require(bool(cases), "NO_BOUND_REPLAY_CASES")
            result["accounts"] = [replay_case(policy, case) for case in cases]
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except Exception as exc:
        print(json.dumps(dict(status="FAIL", error=type(exc).__name__, reason=str(exc)), ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
