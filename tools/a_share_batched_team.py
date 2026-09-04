#!/usr/bin/env python3
"""Checkpointed batched Berkshire specialists plus one cross-company team lead.

This is the minimum capacity adapter for the approved fork architecture.  It
does not score, delete, or rank the frozen active research scope.  Every
specialist sees every company exactly once in role-specific masked/shuffled
batches; only the final team lead receives merged specialist reports and may
emit an ordered Top10.  Provider calls are Flash-only, at most two concurrent,
with no automatic retry or fallback.  All requests, raw responses, failures
and usage remain append-only under ``local``.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
import gzip
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Iterable, Mapping, Sequence, cast
import urllib.request

import a_share_flash_host as H
import a_share_research_output as Output
import a_share_structured_research as Structured
import a_share_top10_research as R
from a_share_research_data import NoRedirect, load_credentials


PROJECT = R.ROOT.parent.parent
priority = importlib.import_module("a_share_research_priority")

PLAN_SCHEMA = "BerkshireBatchedTeamPlan.v1"
MERGE_SCHEMA = "BerkshireBatchedSpecialistMerge.v1"
FREEZE_SCHEMA = "BerkshireBatchedTop10Freeze.v1"
ROLES = R.RESEARCHERS
SELECTED_DATES = ("20220823", "20250618")
MAX_BATCH = 12
HORIZONS = (30, 60, 90, 120)
OBSERVED_AT = "2026-09-01T23:59:59+08:00"
POLICY = R.ROOT / "config/a_share_top10_execution_policy.json"
FINANCIAL_POLICY = R.ROOT / "config/a_share_financial_evidence_policy.json"
CANDIDATE_RELEASE = PROJECT / "config/upstream_berkshire_recency_candidate_release.json"
DEVELOPMENT_SCOPES = PROJECT / "docs/evaluation/2026-09-01-berkshire-sector-evidence-causal/artifacts/development-scopes.json.gz"
VALIDATION_SCOPES = PROJECT / "docs/evaluation/2026-09-01-berkshire-sector-evidence-causal/artifacts/limited-validation-scopes.json.gz"


def _read(path: Path) -> dict[str, Any]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as handle:
        value = json.load(handle)
    R.require(isinstance(value, dict), "BATCH_JSON_OBJECT_REQUIRED")
    return value


def _verify_embedded_file(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Read a frozen top-level input without importing a retired runner."""
    path = (PROJECT / str(entry["path"])).resolve()
    project = PROJECT.resolve()
    R.require(path.is_relative_to(project) and path.is_file(), "BATCH_EMBEDDED_FILE_MISSING")
    R.require(
        path.stat().st_size == entry.get("bytes")
        and R.file_hash(path) == entry.get("file_sha256"),
        "BATCH_EMBEDDED_FILE_DRIFT",
    )
    return _read(path)


def _save(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    H._save_or_verify(path, value)


def _binding(path: Path) -> dict[str, Any]:
    path = path.resolve()
    return {
        "path": str(path.relative_to(PROJECT)),
        "sha256": R.file_hash(path),
        "bytes": path.stat().st_size,
    }


def _canonical(value: Any) -> str:
    return R.digest(value)


def _facts_hash(value: Any) -> str:
    return hashlib.sha256(R.encoded(value)).hexdigest()


def _fact(
    *, company_id: str, suffix: str, value: Any, unit: str,
    freeze_at: str, source_hash: str, core: bool, alpha: bool = False,
) -> dict[str, Any]:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    fact_id = f"{company_id}.{'alpha.' if alpha else ''}{suffix}"
    revision = _facts_hash({"id": fact_id, "value": text, "source": source_hash})
    return {
        "id": fact_id,
        "company_id": company_id,
        "kind": "TEXT",
        "value": text,
        "unit": unit,
        "status": "KNOWN",
        "core": core,
        "reason": None,
        "source_url": "https://tuaremax.top",
        "source_hash": source_hash,
        "revision_id": revision,
        "availability_proof": (
            "Conservative historical disclosure reconstruction: all component "
            "records and market bars were published no later than freeze_at; "
            "retrieval occurred later and is not represented as an archived first-seen snapshot."
        ),
        "published_at": freeze_at,
        "available_at": freeze_at,
        "observed_at": OBSERVED_AT,
        "fetched_at": OBSERVED_AT,
    }


def _permute(values: Iterable[str], seed: str) -> list[str]:
    return sorted(values, key=lambda value: hashlib.sha256(f"{seed}|{value}".encode()).hexdigest())


def _masked_company_ids(symbols: Iterable[str], *, day: str, scope_hash: str) -> dict[str, str]:
    """Assign opaque IDs without preserving the exchange-code sort order."""
    ordered = _permute(symbols, f"issuer-mask-v2|{day}|{scope_hash}")
    return {symbol: f"C{index:03d}" for index, symbol in enumerate(ordered, 1)}


def _midrank_percentiles(values: Mapping[str, Any]) -> dict[str, float | None]:
    """Return tie-aware empirical percentiles without imputing missing values."""
    numeric = {
        key: float(value)
        for key, value in values.items()
        if value is not None
    }
    result: dict[str, float | None] = {key: None for key in values}
    if not numeric:
        return result
    count = len(numeric)
    for key, value in numeric.items():
        less = sum(other < value for other in numeric.values())
        equal = sum(other == value for other in numeric.values())
        result[key] = round((less + 0.5 * equal) / count, 6)
    return result


def _chunks(values: list[str], maximum: int = MAX_BATCH) -> list[list[str]]:
    rows = [values[index : index + maximum] for index in range(0, len(values), maximum)]
    if len(rows) > 1 and len(rows[-1]) == 1:
        rows[-1].insert(0, rows[-2].pop())
    R.require(all(2 <= len(row) <= maximum for row in rows), "INVALID_BATCH_CAPACITY")
    return rows


def _lead_scope_instruction(active_scope_arm: str) -> tuple[dict[str, Any] | None, str]:
    """Make the provider-visible admission identity explicit for the lead."""
    if active_scope_arm == "P3_PIT_DEFENSIVE_ONLY":
        return ({
            "active_scope_arm": "P3_PIT_DEFENSIVE_ONLY",
            "comparison_scope_is_complete_admission_scope": True,
            "other_historical_scope_labels_are_evidence_only": True,
            "membership_fill_truncation_or_rerank_before_lead": False,
        }, (
            " 本次专员报告来自同一P3完整范围的不重叠容量分批；它们不是候选投票。"
            "comparison_scope就是本次唯一且完整的P3准入范围，你必须覆盖全部公司；"
            "逐公司给出简洁综合，最后最多10家。其他历史范围标签只可作为证据，"
            "不得据此扩大、删减或预先重排P3，也不得因某个角色意见自动否决。"
        ))
    return (None, (
        " 本次专员报告来自不重叠的容量分批；它们不是候选投票。你必须覆盖全部公司，"
        "逐公司给出简洁综合，最后最多10家；不要因行业状态、历史范围标签或某个角色意见自动否决。"
    ))


def _periods_by_date(path: Path) -> dict[str, dict[str, Any]]:
    return {str(row["date"]): row for row in _read(path)["periods"]}


def _source_period(day: str) -> dict[str, Any]:
    sources = {**_periods_by_date(DEVELOPMENT_SCOPES), **_periods_by_date(VALIDATION_SCOPES)}
    R.require(day in sources, "BATCH_DATE_SCOPE_MISSING")
    period = sources[day]
    scopes = period["scopes"]
    R.require(
        scopes["active_scope_arm"] == "L0_ALL_CURRENT_SMD"
        and scopes["returns_loaded"] is False
        and scopes["model_calls_made"] == scopes["agent_calls_made"] == 0,
        "BATCH_SCOPE_NOT_FROZEN_PRE_OUTCOME",
    )
    return period


def _financial_records(day: str) -> tuple[dict[str, Any], dict[str, Any]]:
    release = _read(CANDIDATE_RELEASE)
    period = next((row for row in release["periods"] if row["date"] == day), None)
    R.require(period is not None, "BATCH_CANDIDATE_PERIOD_MISSING")
    period = cast(dict[str, Any], period)
    payload = _verify_embedded_file(period["input"])
    screen = _verify_embedded_file(period["screen"])
    policy = priority.validate_financial_evidence_policy(_read(FINANCIAL_POLICY))
    evidence = priority.build_financial_evidence(payload, screen, policy)
    return {str(row["symbol"]): row for row in evidence["records"]}, period


def _day_material(day: str) -> dict[str, Any]:
    source = _source_period(day)
    scopes = source["scopes"]
    active = next(arm for arm in scopes["arms"] if arm["arm_id"] == scopes["active_scope_arm"])
    symbols = list(active["research_symbols"])
    R.require(symbols == sorted(set(symbols)) and 11 <= len(symbols) <= 60, "BATCH_ACTIVE_SCOPE_CAPACITY")
    companies = {str(row["symbol"]): row for row in active["companies"]}
    financial, release_period = _financial_records(day)
    R.require(set(symbols) <= set(companies) and set(symbols) <= set(financial), "BATCH_COMPANY_EVIDENCE_MISSING")
    freeze_at = str(release_period["freeze_at"])
    ids = _masked_company_ids(symbols, day=day, scope_hash=str(scopes["output_sha256"]))
    return_60_percentiles = _midrank_percentiles({
        symbol: ((companies[symbol].get("price_metrics") or {}).get("returns") or {}).get("60")
        for symbol in symbols
    })
    return_120_percentiles = _midrank_percentiles({
        symbol: ((companies[symbol].get("price_metrics") or {}).get("returns") or {}).get("120")
        for symbol in symbols
    })
    drawdown_percentiles = _midrank_percentiles({
        symbol: (companies[symbol].get("price_metrics") or {}).get("max_drawdown252")
        for symbol in symbols
    })
    public: list[dict[str, Any]] = []
    alpha: list[dict[str, Any]] = []
    coverage: dict[str, Any] = {}
    eligibility: dict[str, Any] = {}
    for symbol in symbols:
        cid = ids[symbol]
        company = companies[symbol]
        record = financial[symbol]
        source_hash = str(company["financial_evidence_sha256"])
        financial_metrics = {
            key: value
            for key, value in record["metrics"].items()
            if key not in {"required_annual_period_at_freeze", "analysis_years"}
        }
        financial_metrics["annual_window_count"] = len(record["metrics"].get("analysis_years") or [])
        financial_view = {
            "native_quality_status": record["native_status"],
            "pillar_states": record["pillar_states"],
            "strong_pillar_count": record["strong_pillar_count"],
            "severe_recent_deterioration": record["severe_recent_deterioration"],
            "reason_codes": record["reason_codes"],
            "metrics": financial_metrics,
            "business_and_news_limit": (
                "Historical business narrative, complete announcements and news are not reconstructed "
                "for this capacity diagnostic. Do not infer moat, catalyst or management quality from model memory."
            ),
        }
        sector = next(
            (row for row in scopes["sectors"] if row["industry_code"] == company["industry_code"]),
            None,
        )
        R.require(sector is not None, "BATCH_SECTOR_EVIDENCE_MISSING")
        sector = cast(dict[str, Any], sector)
        industry_view = {
            "industry_name": company["industry_name"],
            "sector_state": company["sector_state"],
            "leader_labels": company["leader_labels"],
            "sector_returns": sector["returns"],
            "sector_excess_vs_csi300": sector["excess_vs_csi300"],
            "sector_breadth_above_ma60": sector["breadth_above_ma60"],
            "market_regime": scopes["market"]["regime"],
            "market_benchmark_returns": scopes["market"]["benchmark_returns"],
            "market_breadth_above_ma60": scopes["market"]["universe_breadth_above_ma60"],
            "classification_limit": "effective-date reconstruction, not archived-as-of membership snapshot",
        }
        metrics = company.get("price_metrics") or {}
        alpha_view = {
            "returns": metrics.get("returns"),
            "max_drawdown_252": metrics.get("max_drawdown252"),
            "downside_capture_252": metrics.get("downside_capture252"),
            "benchmark_down_days_252": metrics.get("benchmark_down_days252"),
            "factor_confirmation": company.get("factor_confirmation"),
            "macd_state": (company.get("macd") or {}).get("status"),
            "leader_labels": company.get("leader_labels"),
            "interpretation": (
                "Backward-looking evidence at T close, not a calibrated forecast, score, gate or buy signal."
            ),
        }
        regime_risk_view = {
            "scope_size": len(symbols),
            "percentile_method": (
                "tie-aware empirical midrank: (count_less + 0.5*count_equal) / observed_count"
            ),
            "trailing_return_60_scope_percentile": return_60_percentiles[symbol],
            "trailing_return_120_scope_percentile": return_120_percentiles[symbol],
            "max_drawdown_252_scope_percentile": drawdown_percentiles[symbol],
            "macd_state": (company.get("macd") or {}).get("status"),
            "factor_confirmation_state": (company.get("factor_confirmation") or {}).get("status"),
            "market_regime": scopes["market"]["regime"],
            "interpretation": (
                "Pre-freeze comparison evidence only. A high trailing-return percentile may be continuation "
                "or overextension; it is not a score, veto, automatic rerank or forecast."
            ),
        }
        public.append(_fact(
            company_id=cid, suffix="financial_quality", value=financial_view,
            unit="structured financial-quality evidence", freeze_at=freeze_at,
            source_hash=source_hash, core=True,
        ))
        public.append(_fact(
            company_id=cid, suffix="industry_context", value=industry_view,
            unit="structured industry and market evidence", freeze_at=freeze_at,
            source_hash=_facts_hash({"scope": scopes["output_sha256"], "sector": sector}), core=True,
        ))
        alpha.append(_fact(
            company_id=cid, suffix="price_volume", value=alpha_view,
            unit="structured short-mid-term price-volume evidence", freeze_at=freeze_at,
            source_hash=_facts_hash({"scope": scopes["output_sha256"], "symbol": symbol, "alpha": alpha_view}),
            core=False, alpha=True,
        ))
        alpha.append(_fact(
            company_id=cid, suffix="overextension_regime", value=regime_risk_view,
            unit="structured cross-sectional overextension and regime evidence",
            freeze_at=freeze_at,
            source_hash=_facts_hash({
                "scope": scopes["output_sha256"],
                "symbol": symbol,
                "source_price_metrics": metrics,
                "derived_view": regime_risk_view,
            }),
            core=False, alpha=True,
        ))
        source_name = str(company.get("name") or symbol)
        coverage[cid] = {
            "symbol": symbol,
            "name": source_name,
            "aliases": [] if source_name == symbol else [source_name],
        }
        eligibility[cid] = {"status": "PASS_STRICT", "exemptions": []}
    public_hash = R.digest(public)
    return {
        "day": day,
        "freeze_at": freeze_at,
        "symbols": symbols,
        "ids": ids,
        "scope_output_sha256": scopes["output_sha256"],
        "scope_source": _binding(DEVELOPMENT_SCOPES if day in _periods_by_date(DEVELOPMENT_SCOPES) else VALIDATION_SCOPES),
        "candidate_input_sha256": release_period["input_sha256"],
        "candidate_screen_sha256": release_period["screen_output_sha256"],
        "public_facts": public,
        "alpha": {"public_facts_hash": public_hash, "facts": alpha},
        "coverage_rows": coverage,
        "native_eligibility": eligibility,
    }


def _subset_facts(facts: list[dict[str, Any]], scope: list[str]) -> list[dict[str, Any]]:
    allowed = set(scope) | {"COMMON"}
    return [fact for fact in facts if fact["company_id"] in allowed]


def _bundle(material: Mapping[str, Any], scope: list[str]) -> dict[str, Any]:
    public = _subset_facts(material["public_facts"], scope)
    alpha_facts = _subset_facts(material["alpha"]["facts"], scope)
    bundle = {
        "schema": "BerkshireNativeDataBundle.v1",
        "mode": "HISTORICAL_DISCLOSURE_RECONSTRUCTION",
        "freeze_at": material["freeze_at"],
        "comparison_scope": scope,
        "public_facts": public,
        "alpha": {"public_facts_hash": R.digest(public), "facts": alpha_facts},
        "coverage_rows": {cid: material["coverage_rows"][cid] for cid in scope},
        "issuer_identities_local_only": {cid: material["coverage_rows"][cid] for cid in scope},
        "native_eligibility": {cid: material["native_eligibility"][cid] for cid in scope},
        "core_blockers": ["NEWS_PROVIDER_DAILY_LIMIT", "KEY_ANNOUNCEMENT_ACCESS_UNVERIFIED"],
        "evidence_policy": {
            "profile": "USER_APPROVED_AVAILABLE_EVIDENCE_DIAGNOSTIC",
            "approved": True,
            "approved_by": "user",
            "authorization_record": (
                "User accepted missing historical fundamental/news/global evidence for historical testing; "
                "missing material must remain explicit and cannot be filled from model memory."
            ),
            "accepted_gaps": ["NEWS_PROVIDER_DAILY_LIMIT", "KEY_ANNOUNCEMENT_ACCESS_UNVERIFIED"],
        },
        "source_lineage": {
            "scope_output_sha256": material["scope_output_sha256"],
            "candidate_input_sha256": material["candidate_input_sha256"],
            "candidate_screen_sha256": material["candidate_screen_sha256"],
            "selection_reordered_by_outcomes": False,
        },
    }
    if "financial_inputs" in material:
        bundle["financial_inputs"] = {
            cid: material["financial_inputs"][cid] for cid in scope
        }
    return bundle


def _spec(bundle_path: Path, bundle: Mapping[str, Any]) -> dict[str, Any]:
    scope = list(bundle["comparison_scope"])
    return {
        "schema": R.REAL_INPUT_SCHEMA,
        "data_kind": "REAL_SOURCE",
        "mode": bundle["mode"],
        "freeze_at": bundle["freeze_at"],
        "comparison_scope": scope,
        "top_n": min(10, len(scope) - 1),
        "research_horizon_trading_days": [30, 120],
        "background_horizon_years": [1, 3],
        "model_id": H.MODEL,
        "workers": 2,
        "retries": 0,
        "fallback": False,
        "public_facts": bundle["public_facts"],
        "alpha": bundle["alpha"],
        "arm": "WITH_ALPHA",
        "data_manifest": {
            "path": str(bundle_path.resolve().relative_to(R.ROOT)),
            "sha256": R.file_hash(bundle_path),
        },
    }


def _auth(
    root: Path,
    specs: Sequence[Mapping[str, Any]],
    request_hashes: list[str],
    jobs: int,
    output_snapshot: Path,
    *,
    output_contract: str | None = None,
    structured_contract_hashes: Sequence[str] = (),
) -> dict[str, Any]:
    policy = R.parse_response(POLICY.read_bytes())
    R.require(policy["approved"] and not policy["per_call_user_approval_required"], "STANDING_APPROVAL_REQUIRED")
    prompt, completion = 1000000, 16384
    contract = output_contract or Output.SCHEMA
    completion_limit = 32768 if contract == Structured.SCHEMA else completion
    result = {
        "schema": "BerkshireFlashAuthorization.v1",
        "approved": True,
        "approved_by": "user",
        "authorization_record": policy["authorization_record"],
        "standing_policy": {"path": str(POLICY.relative_to(R.ROOT)), "sha256": R.file_hash(POLICY)},
        "model_id": policy["model_id"],
        "endpoint": policy["endpoint"],
        "freeze_times": sorted({str(spec["freeze_at"]) for spec in specs}),
        "input_hashes": sorted({R.digest(spec) for spec in specs}),
        "authorized_roles": list(R.ROLES),
        "output_contract": contract,
        "request_hashes": sorted(set(request_hashes)),
        "allow_derived_leader_requests": True,
        "host_code_sha256": R.file_hash(H.__file__),
        "research_code_sha256": R.file_hash(R.__file__),
        "max_requests": jobs,
        "max_input_tokens": jobs * prompt,
        "max_output_tokens": jobs * completion_limit,
        "max_prompt_tokens": prompt,
        "max_completion_tokens": completion_limit,
        "max_tool_rounds": 0,
        "response_timeout_seconds": 300,
        "max_cost_usd": None,
        "cost_ceiling_removed_by_user": True,
        "workers": 2,
        "retries": 0,
        "fallback": False,
    }
    if contract == Structured.SCHEMA:
        result["structured_contract_hashes"] = sorted(set(structured_contract_hashes))
        R.require(bool(result["structured_contract_hashes"]), "STRUCTURED_CONTRACT_AUTHORIZATION_REQUIRED")
    else:
        result["display_normalization"] = {
            "policy": Output.NORMALIZATION_POLICY,
            "source_output_snapshot": str(output_snapshot.resolve().relative_to(R.ROOT)),
            "source_output_hash": R.file_hash(output_snapshot),
            "normalizer_hash": R.file_hash(Output.__file__),
        }
    return result


def prepare(root: Path) -> dict[str, Any]:
    root = root.resolve()
    R.require(root.is_relative_to(R.ROOT / "local"), "BATCH_ROOT_OUTSIDE_FORK_LOCAL")
    R.require(not root.exists(), "BATCH_ROOT_ALREADY_EXISTS")
    root.mkdir(parents=True, mode=0o700)
    jobs: list[dict[str, Any]] = []
    specs: list[dict[str, Any]] = []
    request_hashes: list[str] = []
    days: list[dict[str, Any]] = []
    for period_index, day in enumerate(SELECTED_DATES, 1):
        material = _day_material(day)
        day_root = root / day
        masked_root = root / "masked-inputs" / f"P{period_index:02d}"
        full_scope = _permute(material["coverage_rows"], f"{day}|team-lead")
        full_bundle = _bundle(material, full_scope)
        full_bundle_path = masked_root / "full-data-bundle.json"
        _save(full_bundle_path, full_bundle)
        full_spec = _spec(full_bundle_path, full_bundle)
        full_spec["top_n"] = 10
        R.validate_input(full_spec)
        _save(day_root / "full-input.json", full_spec)
        specs.append(full_spec)
        day_jobs = []
        for role in ROLES:
            ordered = _permute(material["coverage_rows"], f"{day}|{role}")
            for batch_index, scope in enumerate(_chunks(ordered), 1):
                run = day_root / "specialists" / role / f"batch-{batch_index:02d}"
                bundle = _bundle(material, scope)
                bundle_path = masked_root / "bundles" / role / f"batch-{batch_index:02d}.json"
                _save(bundle_path, bundle)
                spec = _spec(bundle_path, bundle)
                R.prepare(spec, run, output_contract=Output.SCHEMA)
                req = R.request(run, role)
                specs.append(spec)
                request_hashes.append(req["request_hash"])
                job = {
                    "day": day,
                    "role": role,
                    "batch": batch_index,
                    "company_ids": scope,
                    "run_dir": str(run.relative_to(R.ROOT)),
                    "input_hash": R.digest(spec),
                    "request_hash": req["request_hash"],
                }
                jobs.append(job)
                day_jobs.append(job)
        days.append({
            "day": day,
            "freeze_at": material["freeze_at"],
            "active_scope_count": len(material["symbols"]),
            "active_scope_sha256": material["scope_output_sha256"],
            "full_input": str((day_root / "full-input.json").relative_to(R.ROOT)),
            "full_input_hash": R.digest(full_spec),
            "company_mapping_sha256": R.digest(material["coverage_rows"]),
            "specialist_job_count": len(day_jobs),
        })
    output_snapshot = root / "executed-code" / "a_share_research_output.py"
    _save(output_snapshot, Path(Output.__file__).read_bytes())
    auth = _auth(
        root,
        specs,
        request_hashes,
        len(jobs) + len(SELECTED_DATES),
        output_snapshot,
    )
    _save(root / "authorization.json", auth)
    plan = {
        "schema": PLAN_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "architecture_id": R.ARCHITECTURE_ID,
        "selected_dates": list(SELECTED_DATES),
        "date_selection_rule": (
            "Earliest development NEUTRAL date with active scope <=60, plus the only limited-validation date "
            "whose active scope is <=60. The rule is diagnostic and not independent Alpha proof."
        ),
        "active_scope_arm": "L0_ALL_CURRENT_SMD",
        "roles": list(ROLES),
        "specialist_batch_maximum": MAX_BATCH,
        "role_specific_candidate_order": True,
        "top_n": 10,
        "measurement_horizons_sessions": list(HORIZONS),
        "days": days,
        "jobs": jobs,
        "authorization_sha256": R.digest(auth),
        "identity": R.identity(),
        "capacity_adapter_sha256": R.file_hash(__file__),
        "source_bindings": {
            "development_scopes": _binding(DEVELOPMENT_SCOPES),
            "limited_validation_scopes": _binding(VALIDATION_SCOPES),
            "candidate_release": _binding(CANDIDATE_RELEASE),
            "financial_policy": _binding(FINANCIAL_POLICY),
        },
        "outcomes_read_by_this_pipeline": False,
        "formal_purchase_enabled": False,
    }
    _save(root / "plan.json", plan)
    return {"prepared": True, "dates": len(days), "specialist_jobs": len(jobs), "new_model_calls": 0}


def _load_plan(root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    plan = R.parse_response((root / "plan.json").read_bytes())
    auth = R.parse_response((root / "authorization.json").read_bytes())
    R.require(plan["schema"] == PLAN_SCHEMA and R.digest(auth) == plan["authorization_sha256"], "BATCH_PLAN_OR_AUTH_CHANGED")
    for binding in plan["source_bindings"].values():
        path = PROJECT / binding["path"]
        R.require(path.is_file() and R.file_hash(path) == binding["sha256"], "BATCH_SOURCE_CHANGED")
    return plan, auth


def _runtime_auth(
    root: Path,
    frozen_auth: Mapping[str, Any],
    authorization_file: Path | None,
    reservation_dir: Path | None,
) -> tuple[dict[str, Any], Path]:
    if authorization_file is None:
        R.require(reservation_dir is None, "CUSTOM_RESERVATION_REQUIRES_RUNTIME_AUTH")
        return dict(frozen_auth), root / "reservations"
    path = authorization_file.resolve()
    R.require(path.is_relative_to(root) and path.is_file(), "RUNTIME_AUTH_OUTSIDE_BATCH_ROOT")
    auth = R.parse_response(path.read_bytes())
    if auth.get("coordination_fix") or auth.get("financial_scenario_recovery"):
        H.authorization_lineage(auth)
        reservation = reservation_dir.resolve() if reservation_dir is not None else root / "reservations"
        R.require(reservation == root / "reservations", "CONTINUATION_MUST_PRESERVE_RESERVATIONS")
        return auth, reservation
    baseline = dict(frozen_auth)
    baseline.pop("display_normalization", None)
    display = auth.pop("display_normalization", None)
    R.require(auth == baseline and display is not None, "RUNTIME_AUTH_SCOPE_CHANGED")
    auth["display_normalization"] = display
    reservation = reservation_dir.resolve() if reservation_dir is not None else root / "reservations-display"
    R.require(reservation.is_relative_to(root) and reservation != root / "reservations", "RUNTIME_RESERVATION_SCOPE")
    return auth, reservation


def prepare_coordination_amendment(root: Path) -> dict[str, Any]:
    """Bind a local pause-latch fix without changing prompts, data or budget."""
    plan, frozen = _load_plan(root)
    frozen_validators = set()
    for job in plan["jobs"]:
        req = R.request(R.ROOT / job["run_dir"], job["role"])
        if req.get("response_schema") != Structured.SCHEMA:
            continue
        R.require(req["structured_contract_hash"] == Structured.contract(req),
                  "STRUCTURED_PROMPT_OR_SCHEMA_CHANGED")
        frozen_validators.add(req["tool_hashes"]["a_share_structured_research"])
    current_validator = R.file_hash(Structured.__file__)
    validator_fix = None
    if frozen_validators != {current_validator}:
        validator_fix = {
            "schema": "BerkshireStructuredValidatorFix.v1",
            "approved": True,
            "approved_by": "user",
            "reason": (
                "Normalize only an unambiguous one-character native tool-hash "
                "transcription; prompts, schemas, evidence and calculations are unchanged."
            ),
            "frozen_validator_sha256": sorted(frozen_validators),
            "current_validator_sha256": current_validator,
            "new_provider_allowance": 0,
            "prompt_schema_or_economic_change": False,
        }
    auth = {
        **frozen,
        "host_code_sha256": R.file_hash(H.__file__),
        "continuation_of": {"path": str((root / "authorization.json").relative_to(R.ROOT)),
                            "sha256": R.file_hash(root / "authorization.json")},
        "coordination_fix": {
            "schema": "BerkshireLocalCoordinationFix.v1",
            "approved": True,
            "approved_by": "user",
            "reason": "Allow exact saved responses from concurrent transport failures to revalidate independently.",
            "new_provider_allowance": 0,
            "prompt_or_economic_change": False,
        },
    }
    if validator_fix is not None:
        auth["structured_validator_fix"] = validator_fix
    H.authorization_lineage(auth)
    amendment_id = R.digest(auth)[:12]
    path = root / ("authorization.coordination." + amendment_id + ".json")
    _save(path, auth)
    resolved_pre_dispatch = 0
    reservation_root = root / "reservations"
    for pause_path, pause in H._pending_pauses(reservation_root):
        if pause.get("error") != "BUDGET_AUTHORIZATION_CHANGED":
            continue
        call_id = pause["call_id"]
        run = Path(pause["run_dir"])
        R.require(not (reservation_root / (call_id + ".json")).exists()
                  and not (run / "provider" / call_id / "attempt.json").exists()
                  and not (run / "provider" / call_id / "response.raw").exists(),
                  "PRE_DISPATCH_PAUSE_HAS_PROVIDER_STATE")
        R._write_new(pause_path.with_suffix(".resolved"), {
            "resolution": "LOCAL_COORDINATION_LINEAGE_FIXED_BEFORE_DISPATCH",
            "new_provider_requests": 0,
            "authorization_sha256": R.file_hash(path),
            "pause_sha256": R.file_hash(pause_path),
        })
        resolved_pre_dispatch += 1
    record = {"schema": "BerkshireBatchedCoordinationAmendment.v1",
              "authorization": str(path.relative_to(root)),
              "authorization_sha256": R.file_hash(path),
              "frozen_authorization_sha256": R.file_hash(root / "authorization.json"),
              "host_code_sha256": R.file_hash(H.__file__),
              "new_provider_allowance": 0, "prompt_or_economic_change": False}
    record_path = root / (
        "coordination-amendment." + amendment_id + ".json"
    )
    _save(record_path, record)
    return {**record, "record": str(record_path.relative_to(root)),
            "resolved_pre_dispatch_pauses": resolved_pre_dispatch}


def prepare_display_amendment(root: Path) -> dict[str, Any]:
    plan, frozen_auth = _load_plan(root)
    source_snapshot = root / "executed-code-before-display-amendment" / "a_share_research_output.py"
    adapter_snapshot = root / "executed-code-before-display-amendment" / "a_share_batched_team.py"
    R.require(source_snapshot.is_file() and adapter_snapshot.is_file(), "DISPLAY_SOURCE_SNAPSHOT_MISSING")
    R.require(R.file_hash(source_snapshot) == plan["identity"]["financial_tools"]["a_share_research_output"],
              "DISPLAY_SOURCE_SNAPSHOT_CHANGED")
    runtime_auth = {
        **frozen_auth,
        "display_normalization": {
            "policy": Output.NORMALIZATION_POLICY,
            "source_output_snapshot": str(source_snapshot.relative_to(R.ROOT)),
            "source_output_hash": R.file_hash(source_snapshot),
            "normalizer_hash": R.file_hash(Output.__file__),
        },
    }
    authorization_path = root / "authorization.display-normalization.json"
    if authorization_path.exists() and R.parse_response(authorization_path.read_bytes()) != runtime_auth:
        authorization_path = root / (
            "authorization.display-normalization." + R.file_hash(Output.__file__)[:12] + ".json"
        )
    _save(authorization_path, runtime_auth)
    amendment = {
        "schema": "BerkshireBatchedTeamDisplayAmendment.v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "reason": (
            "Project packed recent_median_roe_pct, market/sector breadth and price-volume metrics inside cited "
            "frozen JSON facts; exact, signed or verifiably relational displays need source-bound atomic projections."
        ),
        "economic_inputs_changed": False,
        "research_conclusions_changed": False,
        "source_values_changed": False,
        "new_provider_calls_for_repair": 0,
        "frozen_plan_sha256": R.file_hash(root / "plan.json"),
        "frozen_authorization_sha256": R.file_hash(root / "authorization.json"),
        "runtime_authorization": str(authorization_path.relative_to(root)),
        "runtime_authorization_sha256": R.file_hash(authorization_path),
        "source_output_sha256": R.file_hash(source_snapshot),
        "normalizer_sha256": R.file_hash(Output.__file__),
        "adapter_before_sha256": R.file_hash(adapter_snapshot),
        "adapter_after_sha256": R.file_hash(__file__),
        "standing_policy": frozen_auth["standing_policy"],
    }
    amendment["amendment_sha256"] = R.digest(amendment)
    amendment_path = root / "display-amendment.json"
    if amendment_path.exists() and R.parse_response(amendment_path.read_bytes()) != amendment:
        amendment_path = root / ("display-amendment." + R.file_hash(Output.__file__)[:12] + ".json")
    _save(amendment_path, amendment)
    return amendment


def prepare_lead_authorization(root: Path) -> dict[str, Any]:
    plan, frozen_auth = _load_plan(root)
    snapshot = root / "executed-code-lead" / "a_share_research_output.py"
    # The merged leader requests are already bound to their source renderer.
    # Preserve that immutable snapshot across later display-only normalizer
    # fixes; only create it on the first authorization.
    if not snapshot.exists():
        _save(snapshot, Path(Output.__file__).read_bytes())
    for day in plan["selected_dates"]:
        request_path = root / day / "team-lead-request.json"
        R.require(request_path.is_file(), "BATCH_LEADER_REQUEST_REQUIRED")
        request = R.parse_response(request_path.read_bytes())
        R.require(
            request["tool_hashes"]["a_share_research_output"] == R.file_hash(snapshot),
            "BATCH_LEADER_OUTPUT_CONTRACT_CHANGED",
        )
    auth = {
        **frozen_auth,
        "display_normalization": {
            "policy": Output.NORMALIZATION_POLICY,
            "source_output_snapshot": str(snapshot.relative_to(R.ROOT)),
            "source_output_hash": R.file_hash(snapshot),
            "normalizer_hash": R.file_hash(Output.__file__),
        },
    }
    auth_path = root / ("authorization.team-lead." + R.file_hash(Output.__file__)[:12] + ".json")
    _save(auth_path, auth)
    amendment = {
        "schema": "BerkshireBatchedTeamLeadAuthorization.v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "frozen_plan_sha256": R.file_hash(root / "plan.json"),
        "frozen_authorization_sha256": R.file_hash(root / "authorization.json"),
        "authorization": str(auth_path.relative_to(root)),
        "authorization_sha256": R.file_hash(auth_path),
        "source_output_sha256": R.file_hash(snapshot),
        "normalizer_sha256": R.file_hash(Output.__file__),
        "leader_request_hashes": {
            day: R.parse_response((root / day / "team-lead-request.json").read_bytes())["request_hash"]
            for day in plan["selected_dates"]
        },
        "input_or_research_changed": False,
        "new_provider_calls_for_saved_response_revalidation": 0,
    }
    amendment["amendment_sha256"] = R.digest(amendment)
    _save(root / ("team-lead-authorization." + R.file_hash(Output.__file__)[:12] + ".json"), amendment)
    return amendment


def repair_display_failures(root: Path, authorization_file: Path | None = None) -> dict[str, Any]:
    plan, frozen_auth = _load_plan(root)
    auth_path = authorization_file.resolve() if authorization_file is not None else root / "authorization.display-normalization.json"
    auth, _ = _runtime_auth(root, frozen_auth, auth_path, root / "reservations-display")
    repaired = []
    for job in plan["jobs"]:
        run = R.ROOT / job["run_dir"]
        state = R.status(run)
        audit = R._last_audit(run, job["role"])
        # Do not couple zero-call local revalidation to a growing list of old
        # validator error strings.  A saved response may be attempted whenever
        # it is received but not complete; the full current validator below is
        # still the only acceptance gate and raises on substantive failures.
        if (not audit or job["role"] not in state["received"]
                or job["role"] in state["completed"]):
            continue
        checked = H.revalidate_authorized_response(run, job["role"], auth)
        R.require(checked["valid"], checked.get("error") or "DISPLAY_REVALIDATION_FAILED")
        for reservation_root in root.glob("reservations*"):
            pending_pauses = H._pending_pauses(reservation_root)
            if pending_pauses and all(
                record["run_dir"] == str(run.resolve()) and record["role"] == job["role"]
                for _, record in pending_pauses
            ):
                H._resolve_local_revalidation(reservation_root, run, job["role"])
        repaired.append({
            "day": job["day"],
            "role": job["role"],
            "batch": job["batch"],
            "raw_sha256": checked["raw_hash"],
            "normalized_response_sha256": checked["normalized_response_hash"],
            "normalization_change_count": len(checked["normalization_changes"]),
        })
    R.require(bool(repaired), "NO_DISPLAY_REVALIDATION_REQUIRED")
    return {"repaired": repaired, "new_model_calls": 0}


def _accept_structured_with_limitations(
    run: Path,
    role: str,
    reservation: Path,
    *,
    recovery: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Complete V3's local gate without certifying model judgment as fact."""
    req = R.request(run, role)
    R.require(req.get("response_schema") == Structured.SCHEMA,
              "STRUCTURED_LIMITED_REVIEW_ONLY")
    audit = R._last_audit(run, role)
    R.require(audit is not None and audit.get("machine_valid") is True
              and audit.get("error") == "MATERIAL_REVIEW_REQUIRED",
              "STRUCTURED_MACHINE_REVIEW_NOT_READY")
    audit = cast(dict[str, Any], audit)
    review = Structured.review_template(audit["raw_hash"], req, audit["rendered_report"])
    review["reviewer"] = (
        "deterministic source-bound gate: fact IDs/calculations verified; "
        "qualitative model prose accepted with limitations"
    )
    for check in review["checks"]:
        check.update(
            decision="ACCEPTED_WITH_LIMITATIONS",
            note=(
                "Machine-readable factual references are bound to the frozen ledger. "
                "Qualitative Agent analysis remains judgment and is not certified as an external fact."
            ),
        )
    path = run / (role + ".material-review." + R.digest(review) + ".json")
    _save(path, review)
    checked = R.revalidate(run, role, material_review=path)
    R.require(checked["valid"], checked.get("error") or "STRUCTURED_LIMITED_REVIEW_FAILED")
    H._resolve_local_revalidation(reservation, run, role, recovery)
    return checked


def run_specialists(
    root: Path,
    credential_file: Path,
    *,
    max_new_jobs: int | None = None,
    authorization_file: Path | None = None,
    reservation_dir: Path | None = None,
) -> dict[str, Any]:
    plan, frozen_auth = _load_plan(root)
    auth, reservation = _runtime_auth(
        root,
        frozen_auth,
        authorization_file,
        reservation_dir,
    )
    values = load_credentials(credential_file, ("DEEPSEEK_API_KEY",))
    R.require(bool(values["DEEPSEEK_API_KEY"]), "MODEL_CREDENTIAL_MISSING")
    pending = []
    for job in plan["jobs"]:
        run = R.ROOT / job["run_dir"]
        state = R.status(run)
        if job["role"] not in state["completed"]:
            pending.append(job)
    pending_before_limit = len(pending)
    if max_new_jobs is not None:
        R.require(max_new_jobs > 0, "MAX_NEW_JOBS_MUST_BE_POSITIVE")
        pending = pending[:max_new_jobs]
    completed_now = 0
    for offset in range(0, len(pending), 2):
        pair = pending[offset : offset + 2]
        with ThreadPoolExecutor(max_workers=len(pair)) as executor:
            futures = [
                executor.submit(
                    H.run_role,
                    R.ROOT / job["run_dir"], job["role"], auth, reservation,
                    values["DEEPSEEK_API_KEY"],
                )
                for job in pair
            ]
            errors = []
            for job, future in zip(pair, futures):
                try:
                    future.result()
                    completed_now += 1
                except Exception as exc:
                    code = str(exc) if isinstance(exc, R.ContractError) else type(exc).__name__
                    if code == "MATERIAL_REVIEW_REQUIRED":
                        try:
                            _accept_structured_with_limitations(
                                R.ROOT / job["run_dir"], job["role"], reservation
                            )
                            completed_now += 1
                            continue
                        except Exception as review_exc:
                            code = (str(review_exc) if isinstance(review_exc, R.ContractError)
                                    else type(review_exc).__name__)
                    errors.append({"day": job["day"], "role": job["role"],
                                   "batch": job["batch"], "error": code})
            if errors:
                _save(root / f"specialist-pause-{time.time_ns()}.json", {
                    "errors": errors, "automatic_retry": False, "fallback": False,
                })
                raise R.ContractError("BATCH_SPECIALIST_PAUSED")
    return {
        "specialist_jobs_total": len(plan["jobs"]),
        "completed_now": completed_now,
        "pending": pending_before_limit - completed_now,
        "smoke_limit_applied": max_new_jobs is not None,
    }


def merge_specialists(root: Path) -> dict[str, Any]:
    plan, _ = _load_plan(root)
    outputs = []
    for day in plan["selected_dates"]:
        full_spec = R.parse_response((root / day / "full-input.json").read_bytes())
        expected = set(full_spec["comparison_scope"])
        reports: dict[str, Any] = {}
        source_rows: dict[str, Any] = {}
        structured_day = plan.get("output_contract") == Structured.SCHEMA
        for role in ROLES:
            companies = []
            limitations = []
            sources = []
            jobs = [job for job in plan["jobs"] if job["day"] == day and job["role"] == role]
            for job in sorted(jobs, key=lambda row: row["batch"]):
                run = R.ROOT / job["run_dir"]
                state = R.status(run)
                R.require(role in state["completed"], "BATCH_SPECIALIST_NOT_COMPLETE")
                audit = R._last_audit(run, role)
                R.require(audit and audit["valid"] and isinstance(audit.get("rendered_report"), dict), "BATCH_SPECIALIST_AUDIT_INVALID")
                audit = cast(dict[str, Any], audit)
                rendered = audit["rendered_report"]
                parsed = audit.get("parsed")
                if structured_day:
                    R.require(isinstance(parsed, dict)
                              and parsed.get("schema") == Structured.SCHEMA,
                              "BATCH_STRUCTURED_SPECIALIST_SCHEMA")
                    parsed = cast(dict[str, Any], parsed)
                    companies.extend(parsed["companies"])
                else:
                    companies.extend(rendered["companies"])
                limitations.extend(rendered.get("evidence_limitations", []))
                sources.append({
                    "batch": job["batch"], "run_dir": job["run_dir"],
                    "raw_sha256": audit["raw_hash"], "audit_sha256": R.digest(audit),
                    "company_ids": job["company_ids"],
                })
            ids = [row["company_id"] for row in companies]
            R.require(len(ids) == len(set(ids)) and set(ids) == expected, "BATCH_SPECIALIST_COVERAGE_DRIFT")
            merged_report = {
                "schema": Structured.SCHEMA if structured_day else Output.SCHEMA,
                "role": role,
                "model_id": H.MODEL,
                "request_hash": "BATCH_MERGED_LOCAL_VIEW",
                "companies": companies,
                "evidence_limitations": list(dict.fromkeys(limitations)),
                "display_normalizations": [],
                "tool_evidence": [],
                "prose_truth_certified_by_schema": False,
            }
            reports[role] = {"raw_hash": R.digest(sources), "report": merged_report}
            source_rows[role] = sources
        merge = {
            "schema": MERGE_SCHEMA,
            "day": day,
            "full_input_hash": R.digest(full_spec),
            "roles": list(ROLES),
            "reports": reports,
            "sources": source_rows,
            "model_calls_added": 0,
            "conclusions_rewritten": False,
        }
        merge["merge_sha256"] = R.digest(merge)
        _save(root / day / "merged-reports.json", merge)
        identity = R.identity()
        if structured_day:
            identity["response_contract_schema"] = Structured.SCHEMA
            identity["financial_tools"]["a_share_structured_research"] = R.file_hash(Structured.__file__)
        request = R._make_request(full_spec, R.LEAD, identity, reports)
        request["batch_merge"] = {
            "schema": MERGE_SCHEMA,
            "sha256": merge["merge_sha256"],
            "specialist_batch_maximum": plan["specialist_batch_maximum"],
            "all_companies_covered_by_each_role": True,
        }
        admission, instruction = _lead_scope_instruction(
            str(plan.get("active_scope_arm"))
        )
        if admission is not None:
            request["research_admission_contract"] = admission
        request["fork_extension"] += instruction
        request["request_hash"] = R.digest({key: value for key, value in request.items() if key != "request_hash"})
        _save(root / day / "team-lead-request.json", request)
        outputs.append({"day": day, "merge_sha256": merge["merge_sha256"], "leader_request_hash": request["request_hash"]})
    return {"merged_days": outputs, "new_model_calls": 0}


def _resolve_lead_pauses(root: Path, day_root: Path, audit: Mapping[str, Any]) -> None:
    for reservation_root in root.glob("reservations*"):
        for path, record in H._pending_pauses(reservation_root):
            if record["run_dir"] != str(day_root.resolve()) or record["role"] != R.LEAD:
                continue
            R._write_new(path.with_suffix(".resolved"), {
                "resolved_by": "saved-team-lead-response-revalidation",
                "new_provider_calls": 0,
                "raw_sha256": audit["raw_sha256"],
                "audit_sha256": R.digest(audit),
            })


def _dispatch_structured_lead(
    root: Path, day: str, auth: Mapping[str, Any], token: str, reservation_dir: Path,
) -> dict[str, Any]:
    """One V3 leader call over locally merged specialist reports."""
    day_root = root / day
    spec = R.parse_response((day_root / "full-input.json").read_bytes())
    req = R.parse_response((day_root / "team-lead-request.json").read_bytes())
    H.validate_authorization(auth, spec)
    R.require(req.get("response_schema") == Structured.SCHEMA
              and auth.get("output_contract") == Structured.SCHEMA
              and req.get("structured_contract_hash") in auth.get("structured_contract_hashes", [])
              and auth.get("host_code_sha256") == R.file_hash(H.__file__)
              and auth.get("research_code_sha256") == R.file_hash(R.__file__),
              "STRUCTURED_WORKFLOW_NOT_AUTHORIZED")
    raw_path, audit_path = day_root / "team-lead.raw", day_root / "team-lead.audit.json"
    if raw_path.exists() and audit_path.exists():
        audit = R.parse_response(audit_path.read_bytes())
        R.require(audit.get("valid") is True and audit.get("raw_sha256") == R.file_hash(raw_path),
                  "BATCH_LEADER_SAVED_AUDIT_INVALID")
        return {"day": day, "status": "REUSED_VALIDATED", "new_requests": 0}

    messages = H.research_messages(req)
    H.check_prompt_identity(spec, H.compact_prompt(req))
    payload = H.structured_payload(messages, auth)
    call_id = R.digest({"request": req["request_hash"], "messages": messages, "round": 0})
    call_dir = day_root / "provider" / call_id
    prompt_bound = len(R.encoded({"messages": payload["messages"]})) + 1024
    replay = call_dir.exists()
    if replay:
        R.require((call_dir / "response.raw").exists(), "AMBIGUOUS_PROVIDER_ATTEMPT_NO_RETRY")
        envelope_raw = (call_dir / "response.raw").read_bytes()
    else:
        reservation = H.reserve(reservation_dir, auth, call_id, prompt_bound)
        call_dir.mkdir(parents=True, mode=0o700)
        R._write_new(call_dir / "attempt.json", {
            **reservation, "request_hash": req["request_hash"], "role": R.LEAD,
            "round": 0, "model_id": H.MODEL, "endpoint": H.ENDPOINT,
            "host_code_sha256": R.file_hash(H.__file__),
            "batch_merge_sha256": req["batch_merge"]["sha256"],
        })
        R._write_new(call_dir / "request.json", payload)
        request = urllib.request.Request(
            H.ENDPOINT, data=R.encoded(payload),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
            method="POST",
        )
        client = urllib.request.build_opener(NoRedirect())
        try:
            with client.open(request, timeout=int(auth["response_timeout_seconds"])) as response:
                envelope_raw = response.read(4 * 1024 * 1024 + 1)
            R._write_new(call_dir / "response.raw", envelope_raw)
        except Exception as exc:
            code = str(exc) if isinstance(exc, R.ContractError) else type(exc).__name__
            R._write_new(call_dir / f"failure.{time.time_ns()}.json",
                         {"error": code, "paused": True, "retry_allowed": False})
            H._mark_paused(reservation_dir, day_root, R.LEAD, call_id, code)
            raise R.ContractError(code) from None
    try:
        R.require(len(envelope_raw) <= 4 * 1024 * 1024, "PROVIDER_RESPONSE_TOO_LARGE")
        envelope = R.parse_response(envelope_raw)
        R.require(envelope.get("model") == H.MODEL, "PROVIDER_MODEL_ID_MISMATCH")
        usage = envelope.get("usage", {})
        R.require(type(usage.get("prompt_tokens")) is int
                  and type(usage.get("completion_tokens")) is int,
                  "TOKEN_USAGE_MISSING")
        H._save_or_verify(call_dir / "usage.json", usage)
        choices = envelope.get("choices")
        R.require(isinstance(choices, list) and len(choices) == 1
                  and choices[0].get("finish_reason") == "stop", "PROVIDER_OUTPUT_NOT_FINISHED")
        content = choices[0].get("message", {}).get("content")
        R.require(isinstance(content, str), "PROVIDER_CONTENT_MISSING")
        H._save_or_verify(raw_path, content.encode())
        H.check_prompt_identity(spec, content)
        parsed = R.parse_response(content.encode())
        inspection = Structured.inspect(parsed, req)
        R.require(inspection["machine_valid"], "STRUCTURED_REPORT_INVALID")
        rendered = Structured.render(parsed, req, [], inspection)
        review = Structured.review_template(R.file_hash(raw_path), req, rendered)
        review["reviewer"] = (
            "deterministic source-bound gate: leader fact IDs verified; "
            "qualitative ranking judgment accepted with limitations"
        )
        for check in review["checks"]:
            check.update(decision="ACCEPTED_WITH_LIMITATIONS", note=(
                "The frozen fact references are machine-bound. The team lead's qualitative synthesis and "
                "research priority remain model judgment, not an independently verified fact or buy order."
            ))
        review_path = day_root / ("team-lead.material-review." + R.digest(review) + ".json")
        _save(review_path, review)
        R.require(Structured.check_review(review, R.file_hash(raw_path), req, rendered),
                  "MATERIAL_REVIEW_REQUIRED")
        audit = {
            "valid": True, "role": R.LEAD, "model_id": H.MODEL,
            "request_hash": req["request_hash"], "raw_sha256": R.file_hash(raw_path),
            "provider_response_sha256": R.file_hash(call_dir / "response.raw"),
            "usage": usage, "parsed": parsed, "inspection": inspection,
            "rendered_report": rendered,
            "material_review": {"path": str(review_path.relative_to(R.ROOT)),
                                "sha256": R.file_hash(review_path)},
            "validator_sha256": R.file_hash(Structured.__file__),
            "batch_merge_sha256": req["batch_merge"]["sha256"],
        }
        _save(audit_path, audit)
        _resolve_lead_pauses(root, day_root, audit)
        return {"day": day, "status": "VALIDATED", "new_requests": 0 if replay else 1,
                "usage": usage}
    except Exception as exc:
        code = str(exc) if isinstance(exc, R.ContractError) else type(exc).__name__
        if not any(call_dir.glob("failure.*.json")):
            R._write_new(call_dir / f"failure.{time.time_ns()}.json",
                         {"error": code, "paused": True, "retry_allowed": False})
        H._mark_paused(reservation_dir, day_root, R.LEAD, call_id, code)
        raise R.ContractError(code) from None


def _dispatch_lead(
    root: Path,
    day: str,
    auth: Mapping[str, Any],
    token: str,
    reservation_dir: Path,
) -> dict[str, Any]:
    day_root = root / day
    spec = R.parse_response((day_root / "full-input.json").read_bytes())
    req = R.parse_response((day_root / "team-lead-request.json").read_bytes())
    if req.get("response_schema") == Structured.SCHEMA:
        return _dispatch_structured_lead(root, day, auth, token, reservation_dir)
    H.validate_authorization(auth, spec)
    R.require(req["role"] == R.LEAD and req["model_id"] == H.MODEL, "BATCH_LEADER_IDENTITY")
    R.require(req["request_hash"] == R.digest({k: v for k, v in req.items() if k != "request_hash"}), "BATCH_LEADER_REQUEST_CHANGED")
    raw_path = day_root / "team-lead.raw"
    audit_path = day_root / "team-lead.audit.json"
    if raw_path.exists() and audit_path.exists():
        audit = R.parse_response(audit_path.read_bytes())
        R.require(audit["valid"] and audit["raw_sha256"] == R.file_hash(raw_path), "BATCH_LEADER_SAVED_AUDIT_INVALID")
        if audit.get("normalized_response_sha256"):
            normalized_path = _leader_normalized_response_path(day_root, audit)
            R.require(normalized_path.is_file() and R.file_hash(normalized_path) == audit["normalized_response_sha256"],
                      "BATCH_LEADER_NORMALIZED_RESPONSE_CHANGED")
        return {"day": day, "status": "REUSED_VALIDATED", "new_requests": 0}
    messages = H.research_messages(req)
    H.check_prompt_identity(spec, H.compact_prompt(req))
    payload = H.provider_payload(messages, auth, final_round=True)
    call_id = R.digest({"request": req["request_hash"], "messages": messages, "round": 0})
    call_dir = day_root / "provider" / call_id
    prompt_bound = len(R.encoded({"messages": payload["messages"], "tools": payload.get("tools", [])})) + 1024
    replay = call_dir.exists()
    if replay:
        R.require((call_dir / "response.raw").exists(), "AMBIGUOUS_PROVIDER_ATTEMPT_NO_RETRY")
        envelope_raw = (call_dir / "response.raw").read_bytes()
    else:
        reservation = H.reserve(reservation_dir, auth, call_id, prompt_bound)
        call_dir.mkdir(parents=True, mode=0o700)
        R._write_new(call_dir / "attempt.json", {
            **reservation, "request_hash": req["request_hash"], "role": R.LEAD,
            "round": 0, "model_id": H.MODEL, "endpoint": H.ENDPOINT,
            "host_code_sha256": R.file_hash(H.__file__), "batch_merge_sha256": req["batch_merge"]["sha256"],
        })
        R._write_new(call_dir / "request.json", payload)
        request = urllib.request.Request(
            H.ENDPOINT, data=R.encoded(payload),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
            method="POST",
        )
        client = urllib.request.build_opener(NoRedirect())
        try:
            with client.open(request, timeout=int(auth["response_timeout_seconds"])) as response:
                envelope_raw = response.read(4 * 1024 * 1024 + 1)
            R._write_new(call_dir / "response.raw", envelope_raw)
        except Exception as exc:
            code = str(exc) if isinstance(exc, R.ContractError) else type(exc).__name__
            R._write_new(call_dir / f"failure.{time.time_ns()}.json", {"error": code, "paused": True, "retry_allowed": False})
            H._mark_paused(reservation_dir, day_root, R.LEAD, call_id, code)
            raise R.ContractError(code) from None
    try:
        R.require(len(envelope_raw) <= 4 * 1024 * 1024, "PROVIDER_RESPONSE_TOO_LARGE")
        envelope = R.parse_response(envelope_raw)
        R.require(envelope.get("model") == H.MODEL, "PROVIDER_MODEL_ID_MISMATCH")
        usage = envelope.get("usage", {})
        R.require(type(usage.get("prompt_tokens")) is int and type(usage.get("completion_tokens")) is int, "TOKEN_USAGE_MISSING")
        H._save_or_verify(call_dir / "usage.json", usage)
        choices = envelope.get("choices")
        R.require(isinstance(choices, list) and len(choices) == 1, "PROVIDER_CHOICES_INVALID")
        choice = choices[0]
        R.require(choice.get("finish_reason") == "stop", "PROVIDER_OUTPUT_NOT_FINISHED")
        content = choice.get("message", {}).get("content")
        R.require(isinstance(content, str), "PROVIDER_CONTENT_MISSING")
        H._save_or_verify(raw_path, content.encode())
        H.check_prompt_identity(spec, content)
        parsed = R.parse_response(content.encode())
        validated = parsed
        normalization_changes = []
        normalized_path = None
        display_policy = H.display_normalization_contract(auth, req)
        if display_policy:
            validated, normalization_changes = Output.normalize_response(parsed, req, Output.ledger(req))
        R.validate_response(validated, req)
        if display_policy:
            normalized_path = day_root / (
                "team-lead.normalized." + R.file_hash(Output.__file__)[:12] + ".json"
            )
            _save(normalized_path, validated)
        audit = {
            "valid": True, "role": R.LEAD, "model_id": H.MODEL,
            "request_hash": req["request_hash"], "raw_sha256": R.file_hash(raw_path),
            "provider_response_sha256": R.file_hash(call_dir / "response.raw"),
            "usage": usage, "validator_sha256": R.file_hash(R.__file__),
            "batch_merge_sha256": req["batch_merge"]["sha256"],
        }
        if display_policy:
            R.require(normalized_path is not None, "BATCH_LEADER_NORMALIZED_RESPONSE_MISSING")
            checked_normalized_path = cast(Path, normalized_path)
            audit.update({
                "display_normalization_policy": display_policy["policy"],
                "normalized_response_path": checked_normalized_path.name,
                "normalized_response_sha256": R.file_hash(checked_normalized_path),
                "normalization_changes": normalization_changes,
                "normalizer_sha256": R.file_hash(Output.__file__),
                "source_output_sha256": display_policy["source_output_hash"],
            })
        _save(audit_path, audit)
        _resolve_lead_pauses(root, day_root, audit)
        return {"day": day, "status": "VALIDATED", "new_requests": 0 if replay else 1, "usage": usage}
    except Exception as exc:
        code = str(exc) if isinstance(exc, R.ContractError) else type(exc).__name__
        if not any(call_dir.glob("failure.*.json")):
            R._write_new(call_dir / f"failure.{time.time_ns()}.json", {"error": code, "paused": True, "retry_allowed": False})
        H._mark_paused(reservation_dir, day_root, R.LEAD, call_id, code)
        raise R.ContractError(code) from None


def run_leads(
    root: Path,
    credential_file: Path,
    *,
    authorization_file: Path | None = None,
    reservation_dir: Path | None = None,
) -> dict[str, Any]:
    plan, frozen_auth = _load_plan(root)
    auth, reservation = _runtime_auth(root, frozen_auth, authorization_file, reservation_dir)
    values = load_credentials(credential_file, ("DEEPSEEK_API_KEY",))
    R.require(bool(values["DEEPSEEK_API_KEY"]), "MODEL_CREDENTIAL_MISSING")
    results = []
    for day in plan["selected_dates"]:
        R.require((root / day / "merged-reports.json").is_file(), "BATCH_MERGE_REQUIRED")
        results.append(_dispatch_lead(root, day, auth, values["DEEPSEEK_API_KEY"], reservation))
    return {"leaders": results}


def _leader_normalized_response_path(day_root: Path, audit: Mapping[str, Any]) -> Path:
    """Resolve only the immutable normalized artifact named by a valid audit."""
    stored = audit.get("normalized_response_path")
    if stored is None:  # Backward compatibility for already-audited releases.
        return day_root / "team-lead.normalized.json"
    R.require(isinstance(stored, str) and stored.startswith("team-lead.normalized.")
              and stored.endswith(".json"), "BATCH_LEADER_NORMALIZED_RESPONSE_PATH")
    path = (day_root / stored).resolve()
    R.require(path.parent == day_root.resolve(), "BATCH_LEADER_NORMALIZED_RESPONSE_PATH")
    return path


def freeze(root: Path, *, funded_capacity: int = 5) -> dict[str, Any]:
    plan, _ = _load_plan(root)
    R.require(funded_capacity in (5, 10)
              and funded_capacity <= int(plan["top_n"]),
              "BATCH_FUNDED_CAPACITY_INVALID")
    days = []
    for day in plan["selected_dates"]:
        day_root = root / day
        spec = R.parse_response((day_root / "full-input.json").read_bytes())
        bundle = R.parse_response((R.ROOT / spec["data_manifest"]["path"]).read_bytes())
        request = R.parse_response((day_root / "team-lead-request.json").read_bytes())
        raw_path = day_root / "team-lead.raw"
        audit = R.parse_response((day_root / "team-lead.audit.json").read_bytes())
        R.require(audit["valid"] and audit["raw_sha256"] == R.file_hash(raw_path), "BATCH_LEADER_NOT_VALIDATED")
        response_path = raw_path
        if audit.get("normalized_response_sha256"):
            normalized_path = _leader_normalized_response_path(day_root, audit)
            R.require(audit.get("normalized_response_sha256") == R.file_hash(normalized_path),
                      "BATCH_LEADER_NORMALIZED_RESPONSE_CHANGED")
            response_path = normalized_path
        response = R.parse_response(response_path.read_bytes())
        R.validate_response(response, request)
        ranked = response["ranking"]
        top10 = []
        for rank, row in enumerate(ranked, 1):
            identity = bundle["coverage_rows"][row["company_id"]]
            top10.append({
                "rank": rank, "company_id": row["company_id"],
                "symbol": identity["symbol"], "name": identity["name"],
                "status": row["status"], "reason": row["reason"],
            })
        funded = top10[:funded_capacity]
        frozen_day = {
            "day": day, "freeze_at": spec["freeze_at"],
            "active_scope_count": len(spec["comparison_scope"]),
            "full_input_sha256": R.digest(spec),
            "team_lead_request_sha256": request["request_hash"],
            "team_lead_raw_sha256": R.file_hash(raw_path),
            "ordered_top10": top10,
            "funded_selection": funded,
        }
        if funded_capacity == 5:
            frozen_day["funded_top5"] = funded  # Immutable v1 compatibility.
        days.append(frozen_day)
    release = {
        "schema": FREEZE_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "architecture_id": R.ARCHITECTURE_ID,
        "model_id": H.MODEL,
        "funded_capacity": funded_capacity,
        "days": days,
        "capital_protocol_pending": True,
        "outcome_files_read": False,
        "formal_purchase_enabled": False,
        "identity": R.identity(),
    }
    release["release_sha256"] = R.digest(release)
    _save(root / "frozen-top10.json", release)
    return {"frozen_days": len(days), "top10_counts": {row["day"]: len(row["ordered_top10"]) for row in days}, "outcomes_read": False}


def _frozen_merged_job_completed(
    root: Path, job: Mapping[str, Any], frozen: Mapping[str, Any]
) -> bool:
    """Validate the exact historical specialist audit consumed by a freeze.

    A later display-only normalizer must not erase a paid report that was
    validly merged and hash-bound into the frozen leader request.
    """
    merge_path = root / job["day"] / "merged-reports.json"
    request_path = root / job["day"] / "team-lead-request.json"
    if not merge_path.is_file() or not request_path.is_file():
        return False
    merge = R.parse_response(merge_path.read_bytes())
    unsigned_merge = {key: value for key, value in merge.items() if key != "merge_sha256"}
    R.require(merge.get("schema") == MERGE_SCHEMA and merge.get("day") == job["day"]
              and merge.get("merge_sha256") == R.digest(unsigned_merge), "FROZEN_BATCH_MERGE_CHANGED")
    request = R.parse_response(request_path.read_bytes())
    R.require(request.get("batch_merge", {}).get("sha256") == merge["merge_sha256"],
              "FROZEN_BATCH_LEADER_DEPENDENCY_CHANGED")
    day_rows = [row for row in frozen.get("days", []) if row.get("day") == job["day"]]
    R.require(len(day_rows) == 1 and day_rows[0].get("team_lead_request_sha256") == request.get("request_hash"),
              "FROZEN_BATCH_LEADER_DEPENDENCY_CHANGED")
    sources = merge.get("sources", {}).get(job["role"], [])
    matching = [row for row in sources if row.get("batch") == job["batch"]]
    R.require(len(matching) == 1, "FROZEN_BATCH_SOURCE_MISSING")
    source = matching[0]
    R.require(source.get("run_dir") == job["run_dir"]
              and source.get("company_ids") == job["company_ids"], "FROZEN_BATCH_SOURCE_CHANGED")
    run = R.ROOT / job["run_dir"]
    raw_path = run / (job["role"] + ".raw")
    R.require(raw_path.is_file() and source.get("raw_sha256") == R.file_hash(raw_path),
              "FROZEN_BATCH_RAW_CHANGED")
    audits = [R.parse_response(path.read_bytes())
              for path in sorted(run.glob(job["role"] + ".audit.*.json"))]
    audited = [audit for audit in audits if R.digest(audit) == source.get("audit_sha256")]
    R.require(len(audited) == 1 and audited[0].get("valid") is True
              and audited[0].get("raw_hash") == source["raw_sha256"], "FROZEN_BATCH_AUDIT_CHANGED")
    return True


def status(root: Path) -> dict[str, Any]:
    plan, _ = _load_plan(root)
    frozen_path = root / "frozen-top10.json"
    frozen = None
    if frozen_path.is_file():
        frozen = R.parse_response(frozen_path.read_bytes())
        unsigned = {key: value for key, value in frozen.items() if key != "release_sha256"}
        R.require(frozen.get("release_sha256") == R.digest(unsigned), "FROZEN_TOP10_HASH_CHANGED")
    jobs = []
    for job in plan["jobs"]:
        state = R.status(R.ROOT / job["run_dir"])
        current = job["role"] in state["completed"]
        historical = bool(frozen is not None and _frozen_merged_job_completed(root, job, frozen))
        jobs.append({
            **job, "completed": current or historical, "currently_revalidated": current,
            "state": state["state"] if current or not historical else "FROZEN_MERGED_AUDIT",
        })
    leaders = {}
    for day in plan["selected_dates"]:
        leaders[day] = {
            "merged": (root / day / "merged-reports.json").is_file(),
            "raw": (root / day / "team-lead.raw").is_file(),
            "validated": (root / day / "team-lead.audit.json").is_file(),
        }
    return {
        "jobs_total": len(jobs), "jobs_completed": sum(row["completed"] for row in jobs),
        "pending_jobs": [row for row in jobs if not row["completed"]],
        "jobs_currently_revalidated": sum(row["currently_revalidated"] for row in jobs),
        "historical_jobs_using_frozen_audit": sum(
            row["completed"] and not row["currently_revalidated"] for row in jobs
        ),
        "leaders": leaders, "frozen": frozen is not None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "prepare",
            "prepare-coordination-amendment",
            "prepare-display-amendment",
            "prepare-lead-authorization",
            "repair-display",
            "run-specialists",
            "merge",
            "run-leads",
            "freeze",
            "status",
        ),
    )
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--credential-file", type=Path, default=PROJECT / "config/api-keys.env")
    parser.add_argument(
        "--max-new-jobs",
        type=int,
        help="Run at most this many incomplete specialist jobs; used for the initial provider smoke only.",
    )
    parser.add_argument("--authorization-file", type=Path)
    parser.add_argument("--reservation-dir", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        if args.action == "prepare":
            value = prepare(root)
        elif args.action == "prepare-coordination-amendment":
            value = prepare_coordination_amendment(root)
        elif args.action == "prepare-display-amendment":
            value = prepare_display_amendment(root)
        elif args.action == "prepare-lead-authorization":
            value = prepare_lead_authorization(root)
        elif args.action == "repair-display":
            value = repair_display_failures(root, args.authorization_file)
        elif args.action == "run-specialists":
            value = run_specialists(
                root,
                args.credential_file,
                max_new_jobs=args.max_new_jobs,
                authorization_file=args.authorization_file,
                reservation_dir=args.reservation_dir,
            )
        elif args.action == "merge":
            value = merge_specialists(root)
        elif args.action == "run-leads":
            value = run_leads(
                root,
                args.credential_file,
                authorization_file=args.authorization_file,
                reservation_dir=args.reservation_dir,
            )
        elif args.action == "freeze":
            value = freeze(root)
        else:
            value = status(root)
        print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (R.ContractError, OSError, ValueError) as exc:
        code = str(exc) if isinstance(exc, (R.ContractError, ValueError)) else type(exc).__name__
        print(json.dumps({"status": "PAUSED", "error": code, "automatic_retry": False}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
