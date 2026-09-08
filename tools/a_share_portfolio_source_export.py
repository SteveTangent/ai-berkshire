"""Exact-date neutral source export and native Berkshire quality evaluation.
Copied source functions retain their prior PIT and financial truth rules.
Identity binding is amended explicitly for this approved working-tree extension.
"""
from __future__ import annotations
from copy import deepcopy
from datetime import date, datetime, timedelta
import hashlib, importlib.util, json, sqlite3, subprocess, sys
from pathlib import Path
from typing import Any, Mapping, Sequence, cast
import a_share_portfolio_neutral_pit as neutral
import a_share_portfolio_neutral_material as export
from a_share_portfolio_io import atomic_write_json, read_json, read_gzip_json, write_gzip_json

ROOT = Path(__file__).resolve().parents[3]

FORK = ROOT / "third_party" / "ai-berkshire"

CONFIG_PATH = Path(
    "config/upstream_berkshire_candidate_validation_strict_input_smoke.json"
)

OUTPUT_ROOT = Path(
    ".cache/upstream_berkshire/candidate_validation_150/strict_input_smoke_v1/20220110"
)

STATUS_PATH = Path(
    "docs/evaluation/2026-09-02-berkshire-input-reserve/strict-input-smoke-status.json"
)

class StrictInputSmokeError(RuntimeError):
    pass

def _require(condition: bool, message: str) -> None:
    if not condition:
        raise StrictInputSmokeError(message)

def _sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()

def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()

def _read_object(path: Path) -> dict[str, Any]:
    value = read_json(path)
    _require(isinstance(value, Mapping), f"json_object_required:{path}")
    return dict(cast(Mapping[str, Any], value))

def _load_config() -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    config = _read_object(ROOT / CONFIG_PATH)
    supplied = config.pop("manifest_sha256", None)
    _require(supplied == _sha256(config), "strict_input_smoke_manifest_hash_mismatch")
    config["manifest_sha256"] = supplied
    safety = config.get("safety")
    exporter_identity = config.get("exporter_identity")
    _require(
        config.get("schema_version")
        == "UpstreamBerkshireCandidateValidationStrictInputSmoke.v1"
        and config.get("architecture_id") == "BERKSHIRE_AGENT_RESEARCH_TOP10"
        and config.get("test_date") == "20220110"
        and config.get("freeze_at") == "2022-01-10T15:30:00+08:00"
        and isinstance(safety, Mapping)
        and safety.get("paper_only") is True
        and safety.get("formal_purchase_enabled") is False
        and safety.get("outcomes_allowed") is False
        and safety.get("candidate_freeze_allowed") is False
        and safety.get("network_allowed") is False
        and safety.get("model_allowed") is False
        and safety.get("agent_allowed") is False
        and safety.get("asv3_strategy_runtime_allowed") is False
        and safety.get("st_imputation_allowed") is False
        and safety.get("share_imputation_allowed") is False
        and safety.get("fallback_allowed") is False,
        "strict_input_smoke_safety_contract_invalid",
    )
    _require(
        isinstance(exporter_identity, Mapping)
        and exporter_identity.get("path")
        == "scripts/export_upstream_berkshire_candidate_validation_strict_input_smoke.py"
        and _file_sha256(ROOT / str(exporter_identity["path"]))
        == exporter_identity.get("file_sha256"),
        "strict_input_smoke_exporter_identity_drifted",
    )
    bindings = config.get("bindings")
    _require(isinstance(bindings, Mapping), "strict_input_smoke_bindings_missing")
    bindings_map = cast(Mapping[str, Any], bindings)
    loaded: dict[str, dict[str, Any]] = {}
    gzip_bindings = {"effective_universes", "baseline_selected_source_slice"}
    for name, raw_binding in bindings_map.items():
        _require(isinstance(raw_binding, Mapping), f"binding_invalid:{name}")
        binding = cast(Mapping[str, Any], raw_binding)
        path = ROOT / str(binding["path"])
        _require(
            path.is_file() and _file_sha256(path) == binding["file_sha256"],
            f"binding_file_drifted:{name}",
        )
        loaded[str(name)] = (
            read_gzip_json(path) if name in gzip_bindings else _read_object(path)
        )
    _require(
        loaded["effective_input_policy"].get("policy_sha256")
        == cast(Mapping[str, Any], bindings_map["effective_input_policy"])[
            "policy_sha256"
        ]
        and loaded["effective_universes"].get("universe_sha256")
        == cast(Mapping[str, Any], bindings_map["effective_universes"])[
            "universe_sha256"
        ]
        and loaded["effective_universe_status"].get("status_sha256")
        == cast(Mapping[str, Any], bindings_map["effective_universe_status"])[
            "status_sha256"
        ]
        and loaded["baseline_selected_source_slice"].get("slice_sha256")
        == cast(Mapping[str, Any], bindings_map["baseline_selected_source_slice"])[
            "slice_sha256"
        ]
        and loaded["share_recovery_receipt"].get("receipt_sha256")
        == cast(Mapping[str, Any], bindings_map["share_recovery_receipt"])[
            "receipt_sha256"
        ]
        and loaded["company_type_authorization"].get("revision_sha256")
        == cast(Mapping[str, Any], bindings_map["company_type_authorization"])[
            "revision_sha256"
        ],
        "strict_input_smoke_binding_semantics_drifted",
    )
    return config, loaded

def _verify_current_strategy_identity(config: Mapping[str, Any]) -> dict[str, Any]:
    identity = dict(cast(Mapping[str, Any], config["strategy_identity"]))
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=FORK,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    origin = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=FORK,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=FORK,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    _require(head == identity["fork_commit"], "current_fork_commit_drifted")
    _require(
        origin
        in {
            "https://github.com/SteveTangent/ai-berkshire.git",
            "git@github.com:SteveTangent/ai-berkshire.git",
            "ssh://git@github.com/SteveTangent/ai-berkshire.git",
        },
        "current_fork_origin_not_approved",
    )
    _require(head == "8ae32dfab0eda6ee29a75a5903984260f1f0e274", "portfolio_base_commit_drifted")
    # New working-tree files are frozen by the portfolio experiment registration.
    # Existing native quality workflow and adapter remain byte-identical below.
    subprocess.run(
        ["git", "merge-base", "--is-ancestor", str(identity["upstream_commit"]), head],
        cwd=FORK,
        check=True,
        capture_output=True,
    )
    for path_key, hash_key in (
        ("workflow_path", "workflow_sha256"),
        ("adapter_path", "adapter_sha256"),
    ):
        relative = str(identity[path_key])
        path = FORK / relative
        committed = subprocess.run(
            ["git", "show", f"{head}:{relative}"],
            cwd=FORK,
            check=True,
            capture_output=True,
        ).stdout
        _require(
            _file_sha256(path) == identity[hash_key]
            and hashlib.sha256(committed).hexdigest() == identity[hash_key],
            f"current_strategy_file_drifted:{relative}",
        )
    return identity

def _validate_hashed_object(value: Mapping[str, Any], field: str, label: str) -> None:
    body = dict(value)
    supplied = body.pop(field, None)
    _require(supplied == _sha256(body), f"{label}_hash_mismatch")

def _effective_universe(
    config: Mapping[str, Any], loaded: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    universe_artifact = loaded["effective_universes"]
    _validate_hashed_object(universe_artifact, "universe_sha256", "effective_universe")
    entries = cast(Sequence[Mapping[str, Any]], universe_artifact["dates"])
    matches = [dict(item) for item in entries if item.get("date") == config["test_date"]]
    _require(len(matches) == 1, "strict_smoke_effective_universe_date_missing")
    entry = matches[0]
    eligible = [str(item) for item in cast(Sequence[Any], entry["eligible_symbols"])]
    excluded = [
        str(item) for item in cast(Sequence[Any], entry["stock_st_excluded_symbols"])
    ]
    _require(
        eligible == sorted(set(eligible))
        and excluded == sorted(set(excluded))
        and not set(eligible) & set(excluded)
        and len(eligible) == int(entry["eligible_count"])
        and len(excluded) == int(entry["stock_st_excluded_count"])
        and len(eligible) + len(excluded) == int(entry["listed_mainboard_count"])
        and _sha256(eligible) == entry["eligible_symbols_sha256"]
        and _sha256(excluded) == entry["stock_st_excluded_symbols_sha256"]
        and entry.get("stock_st_imputation_used") is False,
        "strict_smoke_effective_universe_invalid",
    )
    return entry

TASK_STATE_COLUMNS = (
    "schema_version",
    "task_group",
    "api_name",
    "params_json",
    "fields_json",
    "status",
    "attempt_count",
    "provider_row_count",
    "retained_row_count",
    "response_sha256",
    "last_error_class",
    "started_at",
    "completed_at",
)

def _task_state(connection: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    row = connection.execute(
        "select " + ",".join(TASK_STATE_COLUMNS) + " from task_state where task_id=?",
        (task_id,),
    ).fetchone()
    _require(row is not None, f"bound_task_missing:{task_id}")
    return dict(zip(TASK_STATE_COLUMNS, row, strict=True))

def _allowed_task_ids(
    connection: sqlite3.Connection,
    *,
    config: Mapping[str, Any],
    loaded: Mapping[str, Mapping[str, Any]],
    universe: Mapping[str, Any],
) -> tuple[frozenset[str], dict[str, Any]]:
    task_policy = cast(Mapping[str, Any], config["task_policy"])
    allowed_groups = {
        str(item)
        for item in cast(Sequence[Any], task_policy["allowed_baseline_task_groups"])
    }
    baseline = loaded["baseline_selected_source_slice"]
    _validate_hashed_object(baseline, "slice_sha256", "baseline_source_slice")
    baseline_receipts = cast(Sequence[Mapping[str, Any]], baseline["task_receipts"])
    allowed: set[str] = set()
    for receipt in baseline_receipts:
        task_id = str(receipt["task_id"])
        state = _task_state(connection, task_id)
        _require(
            str(receipt["task_group"]) in allowed_groups
            and state["task_group"] == receipt["task_group"]
            and state["api_name"] == receipt["api_name"]
            and state["params_json"] == receipt["params_json"]
            and state["fields_json"] == receipt["fields_json"]
            and state["status"] == receipt["status"] == "completed"
            and state["attempt_count"] == receipt["attempt_count"] == 1
            and state["provider_row_count"] == receipt["provider_row_count"]
            and state["retained_row_count"] == receipt["retained_row_count"]
            and state["response_sha256"] == receipt["response_sha256"]
            and state["started_at"] == receipt["started_at"]
            and state["completed_at"] == receipt["completed_at"],
            f"baseline_task_binding_drifted:{task_id}",
        )
        allowed.add(task_id)

    recovery = loaded["share_recovery_receipt"]
    _validate_hashed_object(recovery, "receipt_sha256", "share_recovery_receipt")
    recovery_group = str(task_policy["allowed_share_recovery_task_group"])
    completed_recovery_count = 0
    for entry in cast(Sequence[Mapping[str, Any]], recovery["entries"]):
        if entry.get("status") != "completed":
            continue
        task_id = str(entry["task_id"])
        state = _task_state(connection, task_id)
        _require(
            state["schema_version"] == "UpstreamBerkshirePITPhase3Collection.v1"
            and state["task_group"] == recovery_group
            and state["api_name"] == "daily_basic"
            and state["status"] == "completed"
            and state["attempt_count"] == entry["attempt_count"] == 1
            and state["provider_row_count"] == entry["provider_row_count"]
            and state["retained_row_count"] == entry["retained_row_count"]
            and state["response_sha256"] == entry["response_sha256"]
            and state["completed_at"] == entry["completed_at"],
            f"share_recovery_task_binding_drifted:{task_id}",
        )
        allowed.add(task_id)
        completed_recovery_count += 1
    _require(completed_recovery_count == 840, "share_recovery_completed_scope_drifted")

    financial_scope = cast(
        Mapping[str, Any], task_policy["additional_historical_financial_tasks"]
    )
    financial_group = str(financial_scope["task_group"])
    plan = " ".join(
        str(item)
        for row in connection.execute(
            """
            explain query plan
            select task_id from task_state indexed by task_state_status_group
            where status='completed' and task_group=?
            """,
            (financial_group,),
        )
        for item in row
    )
    _require(
        "task_state_status_group" in plan,
        "historical_financial_task_query_not_indexed",
    )
    financial_task_ids = [
        str(row[0])
        for row in connection.execute(
            """
            select task_id from task_state indexed by task_state_status_group
            where status='completed' and task_group=? order by task_id
            """,
            (financial_group,),
        )
    ]
    financial_states = [
        {"task_id": task_id, **_task_state(connection, task_id)}
        for task_id in financial_task_ids
    ]
    allowed_financial_apis = {
        "income": (
            '["ts_code","ann_date","f_ann_date","end_date","report_type",'
            '"comp_type","revenue","oper_cost","total_profit","n_income",'
            '"n_income_attr_p","fin_exp_int_exp","update_flag"]'
        ),
        "cashflow": (
            '["ts_code","ann_date","f_ann_date","end_date","report_type",'
            '"comp_type","n_cashflow_act","c_pay_acq_const_fiolta","update_flag"]'
        ),
        "fina_indicator": (
            '["ts_code","ann_date","end_date","roe_waa","ebit","update_flag"]'
        ),
        "fina_indicator_vip": (
            '["ts_code","ann_date","end_date","roe_waa","ebit","update_flag"]'
        ),
    }
    _require(
        financial_group == "upstream_berkshire_phase3_financial_supplement"
        and len(financial_states) == financial_scope["expected_task_count"]
        and _sha256(financial_states) == financial_scope["task_state_inventory_sha256"]
        and all(
            state["schema_version"] == "UpstreamBerkshirePITPhase3Collection.v1"
            and state["task_group"] == financial_group
            and state["api_name"] in allowed_financial_apis
            and state["fields_json"] == allowed_financial_apis[state["api_name"]]
            and state["status"] == "completed"
            and state["attempt_count"] == 1
            and state["last_error_class"] is None
            and isinstance(state["response_sha256"], str)
            and len(state["response_sha256"]) == 64
            for state in financial_states
        ),
        "historical_financial_task_inventory_drifted",
    )
    allowed.update(financial_task_ids)

    membership_tasks = cast(
        Sequence[Mapping[str, Any]],
        task_policy["additional_historical_membership_tasks"],
    )
    membership_statuses: set[str] = set()
    for entry in membership_tasks:
        task_id = str(entry["task_id"])
        list_status = str(entry["list_status"])
        state = _task_state(connection, task_id)
        _require(
            state["schema_version"] == "TusharePITBulkIngestion.v1"
            and state["task_group"] == "historical_universe"
            and state["api_name"] == "stock_basic"
            and state["params_json"]
            == json.dumps(
                {"list_status": list_status},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            and state["fields_json"]
            == '["ts_code","name","market","exchange","list_status",'
            '"list_date","delist_date"]'
            and state["status"] == "completed"
            and state["attempt_count"] == 1
            and state["provider_row_count"] == entry["provider_row_count"]
            and state["retained_row_count"] == entry["retained_row_count"]
            and state["response_sha256"] == entry["response_sha256"]
            and state["last_error_class"] is None,
            f"historical_membership_task_binding_drifted:{task_id}",
        )
        _require(
            task_id not in allowed and list_status not in membership_statuses,
            "historical_membership_task_scope_duplicated",
        )
        allowed.add(task_id)
        membership_statuses.add(list_status)
    _require(
        membership_statuses == {"L", "D", "P", "G"},
        "historical_membership_status_scope_incomplete",
    )

    existing_share_groups = {
        str(item)
        for item in cast(
            Sequence[Any], task_policy["additional_existing_share_task_groups"]
        )
    }
    existing_share_task_count = 0
    for group in sorted(existing_share_groups):
        plan = " ".join(
            str(item)
            for row in connection.execute(
                """
                explain query plan
                select task_id from task_state indexed by task_state_status_group
                where status='completed' and task_group=?
                """,
                (group,),
            )
            for item in row
        )
        _require(
            "task_state_status_group" in plan,
            f"existing_share_task_query_not_indexed:{group}",
        )
        task_ids = [
            str(row[0])
            for row in connection.execute(
                """
                select task_id from task_state indexed by task_state_status_group
                where status='completed' and task_group=? order by task_id
                """,
                (group,),
            )
        ]
        _require(bool(task_ids), f"existing_share_task_group_empty:{group}")
        for task_id in task_ids:
            state = _task_state(connection, task_id)
            _require(
                state["schema_version"]
                in {
                    "TusharePITBulkIngestion.v1",
                    "UpstreamBerkshirePITPhase3Collection.v1",
                }
                and state["task_group"] == group
                and state["api_name"] == "daily_basic"
                and state["status"] == "completed"
                and int(state["attempt_count"]) >= 1
                and state["last_error_class"] is None
                and isinstance(state["response_sha256"], str)
                and len(state["response_sha256"]) == 64,
                f"existing_share_task_invalid:{task_id}",
            )
            allowed.add(task_id)
            existing_share_task_count += 1

    stock_st_task_id = str(universe["stock_st_task_id"])
    stock_st_state = _task_state(connection, stock_st_task_id)
    _require(
        stock_st_state["task_group"] == "historical_st_status"
        and stock_st_state["api_name"] == "stock_st"
        and stock_st_state["status"] == "completed"
        and stock_st_state["attempt_count"] == 1
        and stock_st_state["retained_row_count"]
        == universe["stock_st_excluded_count"]
        and stock_st_state["response_sha256"] == universe["stock_st_response_sha256"]
        and stock_st_task_id not in allowed,
        "exact_stock_st_external_task_binding_invalid",
    )
    forbidden = ("outcome", "execution", "technical", "strategy")
    groups = {str(_task_state(connection, task_id)["task_group"]) for task_id in allowed}
    _require(
        not any(token in group.lower() for group in groups for token in forbidden),
        "outcome_or_strategy_task_entered_strict_input_scope",
    )
    audit = {
        "baseline_task_count": len(baseline_receipts),
        "share_recovery_task_count": completed_recovery_count,
        "additional_historical_financial_task_count": len(financial_states),
        "additional_historical_financial_task_inventory_sha256": _sha256(
            financial_states
        ),
        "additional_historical_membership_task_count": len(membership_tasks),
        "additional_historical_membership_task_ids_sha256": _sha256(
            sorted(str(item["task_id"]) for item in membership_tasks)
        ),
        "additional_historical_membership_statuses": sorted(membership_statuses),
        "additional_existing_share_task_count": existing_share_task_count,
        "additional_existing_share_task_groups": sorted(existing_share_groups),
        "allowed_task_count": len(allowed),
        "allowed_task_ids_sha256": _sha256(sorted(allowed)),
        "allowed_task_groups": sorted(groups),
        "exact_stock_st_external_task_id": stock_st_task_id,
        "exact_stock_st_external_task_response_sha256": stock_st_state[
            "response_sha256"
        ],
    }
    return frozenset(allowed), audit

def _synthetic_manifest(
    config: Mapping[str, Any], universe: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    day = str(config["test_date"])
    as_of = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    symbols = [str(item) for item in cast(Sequence[Any], universe["eligible_symbols"])]
    frozen = {
        "as_of": as_of,
        "freeze_at": str(config["freeze_at"]),
        "expected_member_symbols": symbols,
        # ST stocks are outside this effective research universe, not historical
        # listing nonmembers. Their exact exclusion is bound separately.
        "expected_nonmembers": [],
    }
    manifest = {
        "manifest_sha256": config["manifest_sha256"],
        "source_identity": deepcopy(config["source_identity"]),
        "fixed_sample": {
            "purpose": "historical_full_market_minus_exact_date_stock_st",
            "records": [
                {"symbol": symbol, "role": "effective_historical_member"}
                for symbol in symbols
            ],
            "sample_sha256": _sha256(symbols),
        },
        "universe_contract": {
            "scope_kind": "full_market",
            "market": "A_SHARE_SH_SZ_MAINBOARD",
        },
        "company_type_quarantine": deepcopy(config["company_type_quarantine"]),
    }
    return manifest, frozen

def _daily_basic_rows(
    connection: sqlite3.Connection,
    *,
    symbol: str,
    start: str,
    end: str,
    allowed_task_ids: frozenset[str],
) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        select s.row_id,s.task_id,s.task_group,s.api_name,s.symbol,
               s.record_date,s.report_period,s.observed_date,s.retrieved_at,
               s.payload_json,t.response_sha256,t.status
        from source_rows s indexed by source_rows_api_symbol_date
        join task_state t on t.task_id=s.task_id
        where s.api_name='daily_basic' and s.symbol=?
          and s.record_date between ? and ? and t.status='completed'
        order by s.record_date,s.row_id
        """,
        (symbol, start, end),
    ).fetchall()
    return [
        neutral._source_row(row)
        for row in rows
        if str(row[1]) in allowed_task_ids
    ]

def _rows_at_edge(
    rows: Sequence[Mapping[str, Any]], *, first: bool
) -> list[dict[str, Any]]:
    if not rows:
        return []
    dates = sorted({str(row["record_date"]) for row in rows})
    selected = dates[0] if first else dates[-1]
    return [dict(row) for row in rows if str(row["record_date"]) == selected]

def _minus_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year - years)
    except ValueError:
        return value.replace(year=value.year - years, day=28)

def _native_share_snapshots(
    connection: sqlite3.Connection,
    *,
    symbol: str,
    listing_date: str,
    frozen: Mapping[str, Any],
    calendar: Mapping[str, Any],
    allowed_task_ids: frozenset[str],
    used_rows: dict[str, dict[str, Any]],
    conflicts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    freeze_day = date.fromisoformat(str(frozen["as_of"]))
    session_opens = [
        str(item) for item in cast(Sequence[Any], calendar["session_opens"])
    ]
    session_dates = [item[:10] for item in session_opens]
    prior_sessions = [item for item in session_dates if item < freeze_day.isoformat()]
    _require(bool(prior_sessions), "share_snapshot_prior_session_missing")
    end_target = date.fromisoformat(prior_sessions[-1])
    end_rows = _daily_basic_rows(
        connection,
        symbol=symbol,
        start=(end_target - timedelta(days=31)).strftime("%Y%m%d"),
        end=end_target.strftime("%Y%m%d"),
        allowed_task_ids=allowed_task_ids,
    )
    end_snapshot = neutral._share_snapshot(
        symbol=symbol,
        rows=_rows_at_edge(end_rows, first=False),
        calendar_sha256=str(calendar["sessions_sha256"]),
        session_dates=session_dates,
        session_opens=session_opens,
        used_rows=used_rows,
        conflicts=conflicts,
    )
    if end_snapshot is None:
        return []
    end_date = date.fromisoformat(str(end_snapshot["as_of_date"]))
    anchor = _minus_years(end_date, 5)
    listing = date.fromisoformat(listing_date)
    short_listing = listing > anchor
    if short_listing:
        start_lower = listing
        start_upper = min(listing + timedelta(days=31), end_date)
        first = True
    else:
        start_lower = anchor - timedelta(days=31)
        start_upper = anchor
        first = False
    start_rows = _daily_basic_rows(
        connection,
        symbol=symbol,
        start=start_lower.strftime("%Y%m%d"),
        end=start_upper.strftime("%Y%m%d"),
        allowed_task_ids=allowed_task_ids,
    )
    start_snapshot = neutral._share_snapshot(
        symbol=symbol,
        rows=_rows_at_edge(start_rows, first=first),
        calendar_sha256=str(calendar["sessions_sha256"]),
        session_dates=session_dates,
        session_opens=session_opens,
        used_rows=used_rows,
        conflicts=conflicts,
    )
    snapshots = {str(end_snapshot["as_of_date"]): end_snapshot}
    if start_snapshot is not None:
        snapshots[str(start_snapshot["as_of_date"])] = start_snapshot
    return [snapshots[key] for key in sorted(snapshots)]

def _replace_legacy_share_selection(
    connection: sqlite3.Connection,
    *,
    material: dict[str, Any],
    frozen: Mapping[str, Any],
    allowed_task_ids: frozenset[str],
) -> None:
    # The legacy exporter selects the newest row before checking whether it was
    # available at freeze and always seeks a full five-year start. Remove that
    # derived slice and rebuild it with the current native listing-window rule.
    material["used_rows"] = {
        key: row
        for key, row in material["used_rows"].items()
        if str(row["api_name"]) != "daily_basic"
    }
    material["conflicts"] = [
        item
        for item in material["conflicts"]
        if str(item.get("metric")) != "total_shares"
    ]
    for company in material["companies"]:
        company["share_snapshots"] = _native_share_snapshots(
            connection,
            symbol=str(company["symbol"]),
            listing_date=str(company["security_master_record"]["listing_date"]),
            frozen=frozen,
            calendar=material["calendar"],
            allowed_task_ids=allowed_task_ids,
            used_rows=material["used_rows"],
            conflicts=material["conflicts"],
        )

def _load_adapter() -> Any:
    path = FORK / "tools" / "a_share_pit_quality_screen.py"
    spec = importlib.util.spec_from_file_location(
        "candidate_validation_strict_smoke_adapter", path
    )
    _require(spec is not None and spec.loader is not None, "cannot_load_current_adapter")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

def _screen_missingness(screen_output: Mapping[str, Any]) -> dict[str, Any]:
    share_unknown: list[str] = []
    decision_relevant: list[str] = []
    native_window_unavailable: list[str] = []
    below_two_records: list[str] = []
    decision_relevant_reasons: dict[str, int] = {}
    for result in cast(Sequence[Mapping[str, Any]], screen_output["results"]):
        raw_checks = cast(Sequence[Mapping[str, Any]], result["checks"])
        checks = {
            int(check["index"]): str(check["status"])
            for check in raw_checks
        }
        reasons = {
            int(check["index"]): str(check["reason"])
            for check in raw_checks
        }
        symbol = str(result["symbol"])
        if checks[7] == "UNKNOWN":
            share_unknown.append(symbol)
            if reasons[7] != "raw dilution exceeds 20% and corporate-action reconciliation is incomplete":
                native_window_unavailable.append(symbol)
            if not any(checks[index] == "FAIL" for index in range(1, 7)):
                decision_relevant.append(symbol)
                decision_relevant_reasons[reasons[7]] = (
                    decision_relevant_reasons.get(reasons[7], 0) + 1
                )
        if int(result["share_snapshot_count"]) < 2:
            below_two_records.append(symbol)
    return {
        "share_check_unknown_count": len(share_unknown),
        "share_check_unknown_symbols_sha256": _sha256(sorted(share_unknown)),
        "share_check_unknown_symbols": sorted(share_unknown),
        "decision_relevant_share_unknown_count": len(decision_relevant),
        "decision_relevant_share_unknown_symbols_sha256": _sha256(
            sorted(decision_relevant)
        ),
        "decision_relevant_share_unknown_symbols": sorted(decision_relevant),
        "decision_relevant_share_unknown_reason_counts": dict(
            sorted(decision_relevant_reasons.items())
        ),
        "native_share_window_unavailable_count": len(native_window_unavailable),
        "native_share_window_unavailable_symbols_sha256": _sha256(
            sorted(native_window_unavailable)
        ),
        "native_share_window_unavailable_symbols": sorted(native_window_unavailable),
        "share_snapshot_record_count_below_two_company_count": len(below_two_records),
        "share_snapshot_record_count_below_two_symbols_sha256": _sha256(
            sorted(below_two_records)
        ),
        "share_snapshot_record_count_below_two_symbols": sorted(below_two_records),
    }

def run_loaded(
    config: Mapping[str, Any],
    loaded: Mapping[str, Mapping[str, Any]],
    *,
    output_root: Path = OUTPUT_ROOT,
    status_path: Path | None = STATUS_PATH,
    candidate_freeze_blocker: str = (
        "single_date_input_smoke_only; export and attest all 78 deterministic validation dates"
    ),
) -> dict[str, Any]:
    """Run one already-validated date contract without reading outcome data."""
    identity = _verify_current_strategy_identity(config)
    universe_entry = _effective_universe(config, loaded)
    schedule = loaded["schedule"]
    schedule_source = cast(Mapping[str, Any], schedule["sources"])
    database = ROOT / str(schedule_source["pit_database"])
    _require(database.is_file(), "pit_database_missing")
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    connection.execute("pragma query_only=on")
    try:
        allowed, task_audit = _allowed_task_ids(
            connection,
            config=config,
            loaded=loaded,
            universe=universe_entry,
        )
        manifest, frozen = _synthetic_manifest(config, universe_entry)
        material = export._prepare_freeze_material(
            connection=connection,
            manifest=manifest,
            frozen=frozen,
            allowed_task_ids=allowed,
        )
        _replace_legacy_share_selection(
            connection,
            material=material,
            frozen=frozen,
            allowed_task_ids=allowed,
        )
        task_receipts = neutral._task_receipts(connection, material["used_rows"])
        row_integrity = neutral._validate_source_row_integrity(
            manifest=manifest,
            used_rows=material["used_rows"],
            task_receipts=task_receipts,
        )
    finally:
        connection.close()

    symbols = [str(item) for item in universe_entry["eligible_symbols"]]
    excluded = [str(item) for item in universe_entry["stock_st_excluded_symbols"]]
    _require(
        material["universe"]["member_symbols"] == symbols
        and material["universe"]["screen_symbols"] == symbols
        and [str(item["symbol"]) for item in material["companies"]] == symbols
        and not set(excluded)
        & {str(item["symbol"]) for item in material["companies"]},
        "exact_stock_st_universe_not_applied_to_export",
    )
    type_receipts = [
        item
        for item in material["receipts"].values()
        if item.get("kind") == "company_type_pending_evidence"
    ]
    type_symbols = sorted({str(item["symbol"]) for item in type_receipts})
    _require(
        len(type_symbols)
        <= int(config["company_type_quarantine"]["maximum_company_type_quarantines"]),
        "company_type_quarantine_cap_exceeded",
    )

    selected_body = {
        "schema_version": "UpstreamBerkshireCandidateValidationStrictSelectedRows.v1",
        "manifest_sha256": config["manifest_sha256"],
        "scope": "one_date_effective_universe_selected_source_slice_only",
        "freeze_at": frozen["freeze_at"],
        "effective_universe_sha256": loaded["effective_universes"][
            "universe_sha256"
        ],
        "effective_symbols_sha256": universe_entry["eligible_symbols_sha256"],
        "stock_st_excluded_symbols_sha256": universe_entry[
            "stock_st_excluded_symbols_sha256"
        ],
        "annual_anchor_query_complete_scope": (
            "selected_source_slice_as_frozen_by_this_receipt"
        ),
        "foundation_full_ledger_row_set_attested": False,
        "provider_query_completeness_attested": False,
        **neutral._selected_source_slice_task_row_set(material["used_rows"]),
    }
    selected = {**selected_body, "receipt_sha256": _sha256(selected_body)}
    source_body = {
        "schema_version": "UpstreamBerkshireCandidateValidationStrictSourceSlice.v1",
        "paper_only": True,
        "strategy_fields_present": False,
        "manifest_sha256": config["manifest_sha256"],
        "freeze_at": frozen["freeze_at"],
        "source_identity": config["source_identity"],
        "effective_universe_binding": {
            "universe_sha256": loaded["effective_universes"]["universe_sha256"],
            "effective_symbols_sha256": universe_entry["eligible_symbols_sha256"],
            "stock_st_excluded_count": universe_entry["stock_st_excluded_count"],
            "stock_st_excluded_symbols_sha256": universe_entry[
                "stock_st_excluded_symbols_sha256"
            ],
            "stock_st_row_ids_sha256": universe_entry["stock_st_row_ids_sha256"],
            "stock_st_task_id": universe_entry["stock_st_task_id"],
            "stock_st_imputation_used": False,
        },
        "allowed_task_audit": task_audit,
        "selected_source_slice_row_set_receipt_sha256": selected["receipt_sha256"],
        "row_identity_validation": {"status": "passed", **row_integrity},
        "task_receipts": task_receipts,
        "source_rows": [
            material["used_rows"][key] for key in sorted(material["used_rows"])
        ],
        "derived_receipts": [
            material["receipts"][key] for key in sorted(material["receipts"])
        ],
        "quarantined_conflicts": material["conflicts"],
    }
    source_slice = {**source_body, "slice_sha256": _sha256(source_body)}
    bundle = {
        "schema_version": neutral.INPUT_SCHEMA,
        "freeze_at": frozen["freeze_at"],
        "market": neutral.MARKET,
        "strategy_identity": identity,
        "source_contract": {
            "provider": "Tushare-compatible user-attested official-data mirror",
            "provider_role": "neutral_pit_source",
            "ledger_sha256": source_slice["slice_sha256"],
            "selected_source_slice_row_set_receipt_sha256": selected[
                "receipt_sha256"
            ],
            "annual_anchor_query_complete_scope": selected[
                "annual_anchor_query_complete_scope"
            ],
            "foundation_full_ledger_row_set_attested": False,
            "provider_query_completeness_attested": False,
        },
        "calendar_contract": material["calendar"],
        "universe_contract": material["universe"],
        "companies": material["companies"],
    }
    bundle["payload_sha256"] = _sha256(bundle)
    adapter = _load_adapter()
    validated = adapter.validate_input(deepcopy(bundle), repository_root=FORK)
    evaluation_policy = cast(Mapping[str, Any], config["quality_evaluation_policy"])
    _require(
        evaluation_policy.get("history_policy")
        == "native_available_listing_history"
        and evaluation_policy.get("ebit_basis")
        == "profit_plus_disclosed_interest"
        and evaluation_policy.get("legacy_run_screen_default_allowed") is False,
        "current_quality_evaluation_policy_invalid",
    )
    results = sorted(
        (
            adapter.evaluate_company(
                company,
                freeze_at=validated["freeze_at_value"],
                history_policy=str(evaluation_policy["history_policy"]),
                ebit_basis=str(evaluation_policy["ebit_basis"]),
            )
            for company in validated["companies_validated"]
        ),
        key=lambda item: str(item["symbol"]),
    )
    counts = {status: 0 for status in adapter.ALLOWED_STATUSES}
    for item in results:
        counts[str(item["status"])] += 1
    screen_body = {
        "schema_version": "AsharePITQualityScreenNativeHistorySmoke.v1",
        "artifact_class": "TEST_ONLY",
        "data_attestation_status": "VALID_INPUT_TEST_ONLY",
        "release_status": "BLOCKED_SINGLE_DATE_SMOKE_ONLY",
        "eligible_for_candidate_freeze": False,
        "tool_version": adapter.TOOL_VERSION,
        "freeze_at": bundle["freeze_at"],
        "market": bundle["market"],
        "posture": "RESEARCH_TRIAGE_NOT_INVESTMENT_RECOMMENDATION",
        "candidate_owner": (
            "xbtlin/ai-berkshire quality-screen plus approved A-share PIT fork"
        ),
        "ranking_policy": "none",
        "strategy_rank": None,
        "quality_evaluation_policy": dict(evaluation_policy),
        "workflow": {
            "path": identity["workflow_path"],
            "sha256": identity["workflow_sha256"],
        },
        "adapter_sha256": identity["adapter_sha256"],
        "input_sha256": bundle["payload_sha256"],
        "strategy_identity": identity,
        "calendar_contract": bundle["calendar_contract"],
        "universe_contract": bundle["universe_contract"],
        "source_contract": bundle["source_contract"],
        "summary": {"company_count": len(results), "status_counts": counts},
        "results": results,
        "outcomes_read": False,
        "candidate_selections_generated": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "formal_purchase_enabled": False,
    }
    screen_output = {**screen_body, "output_sha256": _sha256(screen_body)}
    _require(
        screen_output["artifact_class"] == "TEST_ONLY"
        and screen_output["input_sha256"] == bundle["payload_sha256"]
        and screen_output["summary"]["company_count"] == len(symbols),
        "current_berkshire_screen_smoke_invalid",
    )
    missingness = _screen_missingness(screen_output)
    audit_body = {
        "schema_version": "UpstreamBerkshireCandidateValidationStrictInputSmokeAudit.v1",
        "manifest_sha256": config["manifest_sha256"],
        "freeze_at": frozen["freeze_at"],
        "current_strategy_identity": identity,
        "listed_mainboard_count": universe_entry["listed_mainboard_count"],
        "stock_st_excluded_count": universe_entry["stock_st_excluded_count"],
        "stock_st_excluded_symbols": excluded,
        "stock_st_excluded_symbols_sha256": universe_entry[
            "stock_st_excluded_symbols_sha256"
        ],
        "effective_company_count": len(symbols),
        "effective_symbols_sha256": universe_entry["eligible_symbols_sha256"],
        "stock_st_symbols_in_export_count": 0,
        "task_audit": task_audit,
        "unknown_annual_symbols": material["unknown_annual_symbols"],
        "company_type_pending_evidence_symbols": type_symbols,
        "quarantined_conflicts": material["conflicts"],
        "screen_status_counts": screen_output["summary"]["status_counts"],
        **missingness,
        "outcomes_read": False,
        "candidate_selections_generated": False,
        "network_calls_made": 0,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "asv3_strategy_runtime_used": False,
        "formal_purchase_enabled": False,
    }
    audit = {**audit_body, "audit_sha256": _sha256(audit_body)}

    output = ROOT / output_root
    source_path = output / f"source-slice-{source_slice['slice_sha256']}.json.gz"
    input_path = output / f"input-{bundle['payload_sha256']}.json.gz"
    screen_path = output / f"screen-{screen_output['output_sha256']}.json.gz"
    audit_path = output / "audit.json"
    selected_path = output / "selected-row-receipt.json"
    write_gzip_json(source_path, source_slice)
    write_gzip_json(input_path, bundle)
    write_gzip_json(screen_path, screen_output)
    atomic_write_json(audit_path, audit)
    atomic_write_json(selected_path, selected)
    artifacts = [source_path, input_path, screen_path, audit_path, selected_path]
    status_body = {
        "schema_version": "UpstreamBerkshireCandidateValidationStrictInputSmokeStatus.v1",
        "status": "passed",
        "architecture_id": config["architecture_id"],
        "manifest_sha256": config["manifest_sha256"],
        "freeze_at": frozen["freeze_at"],
        "strategy_identity": identity,
        "strict_input_export_passed": True,
        "current_berkshire_quality_screen_passed": True,
        "listed_mainboard_count": universe_entry["listed_mainboard_count"],
        "stock_st_excluded_count": universe_entry["stock_st_excluded_count"],
        "effective_company_count": len(symbols),
        "stock_st_symbols_in_export_count": 0,
        "unknown_annual_company_count": len(material["unknown_annual_symbols"]),
        "company_type_pending_evidence_count": len(type_symbols),
        "quarantined_conflict_count": len(material["conflicts"]),
        "screen_status_counts": screen_output["summary"]["status_counts"],
        "native_share_window_unavailable_count": missingness[
            "native_share_window_unavailable_count"
        ],
        "share_snapshot_record_count_below_two_company_count": missingness[
            "share_snapshot_record_count_below_two_company_count"
        ],
        "decision_relevant_share_unknown_reason_counts": missingness[
            "decision_relevant_share_unknown_reason_counts"
        ],
        "quality_evaluation_policy": dict(evaluation_policy),
        "decision_relevant_share_unknown_count": missingness[
            "decision_relevant_share_unknown_count"
        ],
        "decision_relevant_share_unknown_symbols_sha256": missingness[
            "decision_relevant_share_unknown_symbols_sha256"
        ],
        "input_sha256": bundle["payload_sha256"],
        "source_slice_sha256": source_slice["slice_sha256"],
        "screen_output_sha256": screen_output["output_sha256"],
        "audit_sha256": audit["audit_sha256"],
        "artifact_files": [
            {
                "path": str(path.relative_to(ROOT)),
                "file_sha256": _file_sha256(path),
                "bytes": path.stat().st_size,
            }
            for path in artifacts
        ],
        "candidate_freeze_allowed": False,
        "candidate_freeze_blocker": candidate_freeze_blocker,
        "outcomes_read": False,
        "candidate_selections_generated": False,
        "network_calls_made": 0,
        "model_calls_made": 0,
        "agent_calls_made": 0,
        "asv3_strategy_runtime_used": False,
        "formal_purchase_enabled": False,
    }
    status = {**status_body, "status_sha256": _sha256(status_body)}
    if status_path is not None:
        atomic_write_json(ROOT / status_path, status)
    return status
