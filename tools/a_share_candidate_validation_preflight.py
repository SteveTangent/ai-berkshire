#!/usr/bin/env python3
"""Audit a frozen Berkshire candidate-study schedule without reading outcomes."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
from typing import Any, Iterable, Mapping, Sequence, cast


FORK = Path(__file__).resolve().parents[1]
PROJECT = FORK.parent.parent
SCHEMA = "BerkshireCandidateValidationSchedule.v1"
RESULT_SCHEMA = "BerkshireCandidateValidationPreflight.v1"
ARM_IDS = (
    "N0_NATIVE_ELIGIBLE",
    "P2_PIT_MARKET_RELATIVE_ONLY",
    "P3_PIT_DEFENSIVE_ONLY",
    "P5_PIT_REGIME_SWITCH_D_OR_M",
    "R3_MATCHED_UNIVERSE_MAINLINE_RELATIVE_QUALITY",
    "C0_PIT_D_INDUSTRY_MATCHED_NULL",
)
GROUP_COUNTS = {
    "observed_development": 20,
    "deterministic_candidate_validation": 80,
    "agent_ablation_reserved": 20,
    "final_lockbox": 30,
}


class PreflightError(ValueError):
    pass


def require(condition: bool, code: str) -> None:
    if not condition:
        raise PreflightError(code)


def canonical_sha256(value: Any) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(payload).hexdigest()


def _audit_sha256(value: Mapping[str, Any]) -> str:
    return canonical_sha256({
        key: item
        for key, item in value.items()
        if key not in {"created_at", "audit_sha256"}
    })


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def project_path(value: str) -> Path:
    path = (PROJECT / value).resolve()
    require(path.is_relative_to(PROJECT), "SOURCE_PATH_OUTSIDE_PROJECT")
    return path


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(value, dict), "JSON_OBJECT_REQUIRED")
    return value


def _date_key(value: Any) -> str:
    text = str(value or "").replace("-", "")
    require(len(text) == 8 and text.isdigit(), "INVALID_DATE")
    datetime.strptime(text, "%Y%m%d")
    return text


def _load_config(path: Path) -> dict[str, Any]:
    path = path.resolve()
    require(path.is_file() and path.is_relative_to(FORK / "config"), "CONFIG_PATH")
    config = read_json(path)
    require(
        config.get("schema") == SCHEMA
        and config.get("approved_by") == "user"
        and config.get("architecture_id") == "BERKSHIRE_AGENT_RESEARCH_TOP10",
        "CONFIG_IDENTITY",
    )
    schedule_value = config.get("schedule")
    require(isinstance(schedule_value, dict), "SCHEDULE_REQUIRED")
    schedule = cast(dict[str, Any], schedule_value)
    dates_value = schedule.get("dates")
    require(isinstance(dates_value, list), "SCHEDULE_DATES")
    dates = cast(list[Any], dates_value)
    require(
        len(dates) == 150
        and dates == sorted(set(dates))
        and all(_date_key(item) == item for item in dates),
        "SCHEDULE_DATES",
    )
    groups_value = schedule.get("groups")
    require(
        isinstance(groups_value, dict) and set(groups_value) == set(GROUP_COUNTS),
        "GROUPS",
    )
    groups = cast(dict[str, Any], groups_value)
    members: list[str] = []
    for group, expected in GROUP_COUNTS.items():
        values = groups[group]
        require(
            isinstance(values, list)
            and len(values) == expected
            and values == sorted(set(values)),
            "GROUP_DATE_COUNT:" + group,
        )
        members.extend(values)
    require(len(members) == len(set(members)) == 150 and set(members) == set(dates),
            "GROUP_PARTITION")
    arms = config.get("candidate_arms")
    require(
        isinstance(arms, list)
        and tuple(row.get("arm_id") for row in arms if isinstance(row, dict)) == ARM_IDS,
        "ARM_REGISTRY",
    )
    require(
        config.get("measurement") == {
            "signal": "T_CLOSE_FROZEN",
            "entry": "T_PLUS_1_OPEN",
            "exit": "T_PLUS_H_PLUS_1_OPEN",
            "horizons_sessions": [30, 60, 90, 120],
            "primary_horizon_sessions": 60,
            "maximum_entry_delay_sessions": 5,
            "maximum_exit_delay_sessions": 5,
            "benchmark": "000300.SH_PRICE_INDEX_OPEN_TO_OPEN",
            "stock_price_basis": "QFQ_OPEN_TOTAL_RETURN_PROXY",
            "costs": "NOT_APPLIED_CANDIDATE_EVENT_STUDY",
        },
        "MEASUREMENT_CONTRACT",
    )
    require(
        config.get("safety") == {
            "preflight_only": True,
            "outcome_values_read": False,
            "candidate_selections_generated": False,
            "model_allowed": False,
            "agent_allowed": False,
            "network_allowed": False,
            "asv3_strategy_runtime_allowed": False,
            "automatic_retry_allowed": False,
            "fallback_allowed": False,
            "formal_purchase_enabled": False,
        },
        "SAFETY_CONTRACT",
    )
    return config


def _git_identity(config: Mapping[str, Any]) -> dict[str, str]:
    identity = config["identity"]

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(FORK), *args], text=True
        ).strip()

    remote = git("remote", "get-url", "origin")
    require(
        remote in {
            identity["fork_url"],
            identity["fork_url"] + ".git",
            "git@github.com:SteveTangent/ai-berkshire.git",
        },
        "FORK_REMOTE",
    )
    subprocess.run(
        [
            "git", "-C", str(FORK), "merge-base", "--is-ancestor",
            identity["upstream_commit"], "HEAD",
        ],
        check=True,
        capture_output=True,
    )
    require(not git("status", "--porcelain"), "FORK_NOT_CLEAN")
    return {
        "upstream_url": identity["upstream_url"],
        "upstream_commit": identity["upstream_commit"],
        "fork_url": identity["fork_url"],
        "fork_commit": git("rev-parse", "HEAD"),
    }


def _verify_file_binding(binding: Mapping[str, Any]) -> Path:
    path = project_path(str(binding["path"]))
    require(path.is_file(), "BOUND_SOURCE_MISSING")
    require(file_sha256(path) == binding["sha256"], "BOUND_SOURCE_CHANGED")
    return path


def _read_only(path: Path) -> sqlite3.Connection:
    require(path.is_file(), "DATABASE_MISSING")
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("pragma query_only=on")
    return connection


def _validate_schedule(
    config: Mapping[str, Any], sessions: list[str], original: Mapping[str, Any]
) -> dict[str, Any]:
    schedule = config["schedule"]
    dates = list(schedule["dates"])
    session_index = {day: index for index, day in enumerate(sessions)}
    require(all(day in session_index for day in dates), "FREEZE_DATE_NOT_TRADING_SESSION")
    require(
        all(session_index[right] - session_index[left] == 10
            for left, right in zip(dates, dates[1:])),
        "TEN_SESSION_CADENCE_DRIFT",
    )
    anchor_offset = session_index["20220110"] - session_index[dates[0]]
    require(
        dates[0] == schedule["first_date"] == "20200102"
        and dates[-1] == schedule["last_date"] == "20260303"
        and schedule["anchor_date"] == "20220110"
        and schedule["interval_sessions"] == 10
        and schedule["expected_date_count"] == 150
        and anchor_offset % 10 == 0
        and dates[anchor_offset // 10] == "20220110",
        "SCHEDULE_BOUNDARY",
    )
    old_dates = original["observation_dates"]
    observed = original["stages"]["pilot20"]["observation_dates"]
    require(
        [day for day in dates if old_dates[0] <= day <= old_dates[-1]] == old_dates,
        "ORIGINAL_100_CHANGED",
    )
    require(
        schedule["groups"]["observed_development"] == observed,
        "OBSERVED_20_CHANGED",
    )
    require(
        schedule["groups"] == _expected_groups(schedule, observed),
        "HASH_SPLIT_CHANGED",
    )
    return {
        "date_count": len(dates),
        "first_date": dates[0],
        "last_date": dates[-1],
        "interval_sessions": 10,
        "original_100_preserved": True,
        "observed_20_preserved": True,
        "schedule_sha256": canonical_sha256(dates),
    }


def _expected_groups(
    schedule: Mapping[str, Any], observed: Iterable[str]
) -> dict[str, list[str]]:
    observed_values = sorted(observed)
    observed_set = set(observed_values)
    remaining = [day for day in schedule["dates"] if day not in observed_set]
    seed = str(schedule["split_seed"])
    output = {
        "observed_development": observed_values,
        "deterministic_candidate_validation": [],
        "agent_ablation_reserved": [],
        "final_lockbox": [],
    }
    quotas = schedule["year_quotas_candidate_agent_lockbox"]
    require(set(quotas) == {str(year) for year in range(2020, 2027)}, "YEAR_QUOTAS")
    for year in sorted(quotas):
        counts = quotas[year]
        require(
            isinstance(counts, list)
            and len(counts) == 3
            and all(isinstance(value, int) and value >= 0 for value in counts),
            "YEAR_QUOTA_VALUES",
        )
        values = [day for day in remaining if day.startswith(year)]
        values.sort(
            key=lambda day: hashlib.sha256(
                f"{seed}|{year}|{day}".encode()
            ).hexdigest()
        )
        candidate_count, agent_count, lockbox_count = counts
        require(len(values) == sum(counts), "YEAR_QUOTA_TOTAL:" + year)
        output["deterministic_candidate_validation"].extend(
            values[:candidate_count]
        )
        output["agent_ablation_reserved"].extend(
            values[candidate_count:candidate_count + agent_count]
        )
        output["final_lockbox"].extend(
            values[candidate_count + agent_count:
                   candidate_count + agent_count + lockbox_count]
        )
    for values in output.values():
        values.sort()
    return output


def _is_mainboard(record: Mapping[str, Any]) -> bool:
    symbol = str(record.get("ts_code") or "")
    if record.get("board") != "main" or record.get("exchange") not in {"SSE", "SZSE"}:
        return False
    if len(symbol) != 9 or not symbol[:6].isdigit():
        return False
    prefix, suffix = symbol[:3], symbol[6:]
    return (suffix == ".SH" and prefix in {"600", "601", "603", "605"}) or (
        suffix == ".SZ" and prefix in {"000", "001", "002", "003"}
    )


def _member_on(record: Mapping[str, Any], day: str) -> bool:
    listed = str(record.get("list_date") or "").replace("-", "")
    removed = str(record.get("out_date") or "").replace("-", "")
    return bool(listed and listed <= day and (not removed or day <= removed))


def _universes(master: Mapping[str, Any], dates: Iterable[str]) -> dict[str, set[str]]:
    records = [row for row in master.get("records", [])
               if isinstance(row, dict) and _is_mainboard(row)]
    require(bool(records), "HISTORICAL_MAINBOARD_EMPTY")
    return {
        day: {str(row["ts_code"]) for row in records if _member_on(row, day)}
        for day in dates
    }


def _industry_rows(
    source: Mapping[str, Any], dates: Iterable[str], universes: Mapping[str, set[str]]
) -> dict[str, dict[str, Any]]:
    snapshot_values = source.get("snapshots")
    require(
        source.get("schema_version") == "PointInTimeIndustrySnapshots.v1"
        and source.get("point_in_time_rule")
        == "snapshot_available_from_equals_official_publication_date"
        and isinstance(snapshot_values, list)
        and bool(snapshot_values)
        and all(isinstance(row, dict) for row in snapshot_values),
        "INDUSTRY_SOURCE_CONTRACT",
    )
    snapshots = cast(list[dict[str, Any]], snapshot_values)
    snapshots = sorted(snapshots, key=lambda row: row["available_from"])
    available = [str(row["available_from"]) for row in snapshots]
    output: dict[str, dict[str, Any]] = {}
    for day in dates:
        index = bisect_right(available, day) - 1
        require(index >= 0, "PIT_INDUSTRY_SNAPSHOT_MISSING:" + day)
        snapshot = snapshots[index]
        require(
            str(snapshot["published_at"]) <= day
            and str(snapshot["available_from"]) <= day
            and snapshot.get("taxonomy")
            == "official_listed_company_industry_major_class",
            "PIT_INDUSTRY_TIME_VIOLATION:" + day,
        )
        classified = {
            str(row["ts_code"]) for row in snapshot.get("records", [])
            if isinstance(row, dict) and row.get("industry_code")
        }
        members = universes[day]
        count = len(members & classified)
        output[day] = {
            "available_from": snapshot["available_from"],
            "published_at": snapshot["published_at"],
            "source_sha256": snapshot["source_sha256"],
            "classified_member_count": count,
            "coverage": count / len(members),
            "staleness_calendar_days": (
                date.fromisoformat(f"{day[:4]}-{day[4:6]}-{day[6:]}")
                - date.fromisoformat(
                    f"{available[index][:4]}-{available[index][4:6]}-{available[index][6:]}"
                )
            ).days,
        }
    return output


def _task_rows(
    connection: sqlite3.Connection, groups: set[str]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    statuses = [str(row[0]) for row in connection.execute(
        "select distinct status from task_state"
    )]
    placeholders = ",".join("?" for _ in groups)
    for status in statuses:
        cursor = connection.execute(
            "select task_id,task_group,api_name,params_json,status,attempt_count,"
            "provider_row_count,retained_row_count,response_sha256,last_error_class "
            "from task_state indexed by task_state_status_group "
            f"where status=? and task_group in ({placeholders}) order by task_id",
            (status, *sorted(groups)),
        )
        rows.extend(dict(row) for row in cursor)
    return rows


def _snapshot_tasks(
    rows: Iterable[Mapping[str, Any]], group: str
) -> dict[str, list[Mapping[str, Any]]]:
    output: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        if row["task_group"] != group:
            continue
        day = str(json.loads(str(row["params_json"])).get("trade_date") or "")
        output.setdefault(day, []).append(row)
    return output


def _task_ready(rows: list[Mapping[str, Any]], *, allow_empty: bool) -> tuple[bool, int]:
    retained = max((int(row["retained_row_count"] or 0) for row in rows), default=0)
    valid = bool(rows) and all(
        row["status"] == "completed"
        and int(row["attempt_count"]) >= 1
        and row["last_error_class"] is None
        for row in rows
    )
    return valid and (allow_empty or retained > 0), retained


def _financial_inventory(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    finance_groups = {
        "financial_version_ledger",
        "financial_version_ledger_repair",
        "upstream_berkshire_phase3_financial_supplement",
    }
    selected = [row for row in rows if row["task_group"] in finance_groups]
    statuses: dict[str, dict[str, int]] = {}
    for row in selected:
        statuses.setdefault(str(row["task_group"]), {}).setdefault(str(row["status"]), 0)
        statuses[str(row["task_group"])][str(row["status"])] += 1
    forbidden = {"pending", "failed", "running", "blocked"}
    ready = (
        not any(row["status"] in forbidden for row in selected)
        and statuses.get("financial_version_ledger_repair", {}).get("completed", 0) > 0
        and statuses.get("upstream_berkshire_phase3_financial_supplement", {}).get("completed", 0) > 0
    )
    return {
        "inventory_ready": ready,
        "task_statuses": statuses,
        "strict_per_date_export_attested": False,
        "note": "Inventory coverage is not a substitute for the strict per-date Berkshire exporter.",
    }


def _fingerprint_rows(rows: Iterable[Mapping[str, Any]]) -> str:
    return canonical_sha256([
        {key: row[key] for key in (
            "task_id", "task_group", "api_name", "params_json", "status",
            "attempt_count", "provider_row_count", "retained_row_count",
            "response_sha256", "last_error_class",
        )}
        for row in sorted(rows, key=lambda item: str(item["task_id"]))
    ])


def audit(config_path: Path) -> dict[str, Any]:
    config = _load_config(config_path)
    identity = _git_identity(config)
    sources = config["sources"]
    original_path = _verify_file_binding(sources["original_100_manifest"])
    master_path = _verify_file_binding(sources["historical_security_master"])
    industry_path = _verify_file_binding(sources["pit_industry_snapshots"])
    original = read_json(original_path)
    master = read_json(master_path)
    industry = read_json(industry_path)
    market_path = project_path(sources["market_database"])
    pit_path = project_path(sources["pit_database"])

    market = _read_only(market_path)
    try:
        sessions = [str(row[0]) for row in market.execute(
            "select trade_date from benchmark_bars order by trade_date"
        )]
        schedule_audit = _validate_schedule(config, sessions, original)
        dates = list(config["schedule"]["dates"])
        require(sessions.index(dates[0]) >= 252, "MARKET_LOOKBACK_CALENDAR_SHORT")
        universes = _universes(master, dates)
        industry_by_date = _industry_rows(industry, dates, universes)
        signal_bars: dict[str, set[str]] = {
            day: {str(row[0]) for row in market.execute(
                "select ts_code from strategy_bars indexed by strategy_bars_trade_date "
                "where trade_date=?", (day,)
            )}
            for day in dates
        }
        first_index = sessions.index(dates[0])
        state_start = sessions[first_index - 252]
        market_states = [dict(row) for row in market.execute(
            "select table_name,effective_date,revision from history_content_state "
            "where table_name in ('benchmark_bars','strategy_bars') "
            "and effective_date between ? and ? order by table_name,effective_date",
            (state_start, sessions[-1]),
        )]
    finally:
        market.close()

    pit = _read_only(pit_path)
    groups = {
        "historical_universe", "historical_st_status",
        "point_in_time_share_capital", "financial_version_ledger",
        "financial_version_ledger_repair",
        "upstream_berkshire_phase3_financial_supplement",
    }
    try:
        tasks = _task_rows(pit, groups)
    finally:
        pit.close()
    st = _snapshot_tasks(tasks, "historical_st_status")
    shares = _snapshot_tasks(tasks, "point_in_time_share_capital")
    financial = _financial_inventory(tasks)

    thresholds = config["readiness"]
    minimum_industry = float(thresholds["minimum_industry_member_coverage"])
    minimum_bars = float(thresholds["minimum_signal_bar_member_coverage"])
    horizon = max(config["measurement"]["horizons_sessions"])
    exit_delay = int(config["measurement"]["maximum_exit_delay_sessions"])
    session_index = {day: index for index, day in enumerate(sessions)}
    group_by_date = {
        day: group
        for group, values in config["schedule"]["groups"].items()
        for day in values
    }
    rows: list[dict[str, Any]] = []
    for day in config["schedule"]["dates"]:
        st_ready, st_rows = _task_ready(st.get(day, []), allow_empty=False)
        share_ready, share_rows = _task_ready(shares.get(day, []), allow_empty=False)
        universe = universes[day]
        bar_count = len(universe & signal_bars[day])
        bar_coverage = bar_count / len(universe)
        industry_row = industry_by_date[day]
        index = session_index[day]
        outcome_ready = index + horizon + 1 + exit_delay < len(sessions)
        issues = []
        if not st_ready:
            issues.append("ST_SNAPSHOT_MISSING_OR_ZERO_ROWS")
        if not share_ready:
            issues.append("SHARE_SNAPSHOT_MISSING_OR_ZERO_ROWS")
        if industry_row["coverage"] < minimum_industry:
            issues.append("PIT_INDUSTRY_COVERAGE_BELOW_THRESHOLD")
        if bar_coverage < minimum_bars:
            issues.append("SIGNAL_BAR_COVERAGE_BELOW_THRESHOLD")
        selection_ready = not issues and bool(financial["inventory_ready"])
        if not outcome_ready:
            issues.append("OUTCOME_MAX_DELAY_BUFFER_NOT_MATURE")
        rows.append({
            "date": day,
            "group": group_by_date[day],
            "historical_universe_count": len(universe),
            "historical_universe_sha256": canonical_sha256(sorted(universe)),
            "signal_bar_member_count": bar_count,
            "signal_bar_member_coverage": bar_coverage,
            "st_retained_row_count": st_rows,
            "share_retained_row_count": share_rows,
            "pit_industry": industry_row,
            "selection_input_inventory_ready": selection_ready,
            "outcome_calendar_ready_with_max_delay": outcome_ready,
            "issues": issues,
        })

    summaries: dict[str, dict[str, Any]] = {}
    for group, expected in GROUP_COUNTS.items():
        subset = [row for row in rows if row["group"] == group]
        selection_count = sum(row["selection_input_inventory_ready"] for row in subset)
        outcome_count = sum(row["outcome_calendar_ready_with_max_delay"] for row in subset)
        summaries[group] = {
            "date_count": expected,
            "selection_input_inventory_ready_count": selection_count,
            "selection_input_inventory_ready_fraction": selection_count / expected,
            "outcome_calendar_ready_count": outcome_count,
            "issue_dates": [row["date"] for row in subset if row["issues"]],
        }
    candidate = summaries["deterministic_candidate_validation"]
    inventory_gate = (
        candidate["selection_input_inventory_ready_fraction"]
        >= float(thresholds["minimum_candidate_validation_ready_fraction"])
        and candidate["outcome_calendar_ready_count"] == candidate["date_count"]
    )
    result = {
        "schema": RESULT_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "config_path": str(config_path.resolve().relative_to(FORK)),
        "config_sha256": file_sha256(config_path),
        "identity": identity,
        "schedule": schedule_audit,
        "groups": summaries,
        "dates": rows,
        "financial_inventory": financial,
        "source_bindings": {
            "original_100_manifest_sha256": file_sha256(original_path),
            "historical_security_master_sha256": file_sha256(master_path),
            "pit_industry_snapshots_sha256": file_sha256(industry_path),
            "market_content_state_sha256": canonical_sha256(market_states),
            "pit_task_state_sha256": _fingerprint_rows(tasks),
        },
        "historical_source_tasks_with_multiple_attempts": sum(
            row["status"] == "completed" and int(row["attempt_count"]) > 1
            for row in tasks
        ),
        "inventory_gate_passed": inventory_gate,
        "strict_per_date_input_export": "PENDING_BEFORE_ANY_CANDIDATE_FREEZE",
        "candidate_freeze_allowed": False,
        "outcome_values_read": False,
        "candidate_selections_generated": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "network_calls_made": 0,
        "asv3_strategy_runtime_used": False,
        "formal_purchase_enabled": False,
        "independent_alpha_claim_allowed": False,
    }
    result["audit_sha256"] = _audit_sha256(result)
    output = project_path(config["output"])
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        saved = read_json(output)
        for key, value in result.items():
            if key != "created_at":
                require(saved.get(key) == value, "FROZEN_PREFLIGHT_CHANGED")
        return saved
    output.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n",
                      encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = audit(args.config)
    except (OSError, sqlite3.Error, subprocess.CalledProcessError, PreflightError) as exc:
        print(json.dumps({
            "status": "PAUSED",
            "error": str(exc),
            "outcome_values_read": False,
            "model_calls": 0,
            "agent_calls": 0,
            "network_calls": 0,
        }, ensure_ascii=False, sort_keys=True))
        return 2
    print(json.dumps({
        "status": "INVENTORY_GATE_PASSED" if result["inventory_gate_passed"] else "PAUSED",
        "schedule_date_count": result["schedule"]["date_count"],
        "candidate_validation": result["groups"]["deterministic_candidate_validation"],
        "strict_per_date_input_export": result["strict_per_date_input_export"],
        "candidate_freeze_allowed": False,
        "outcome_values_read": False,
        "model_calls": 0,
        "agent_calls": 0,
        "network_calls": 0,
    }, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result["inventory_gate_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
