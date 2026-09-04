#!/usr/bin/env python3
"""Checkpointed Berkshire team runner, five dates per batch at most."""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
import json
import math
from pathlib import Path
import time
from typing import Any, Mapping, Sequence, cast

import a_share_batched_team as B
import a_share_flash_host as H
import a_share_research_output as Output
import a_share_structured_research as Structured
import a_share_top10_entry_semantics as Entry
import a_share_top10_entry_semantics_recovery as Recovery
import a_share_top10_history_coverage as Coverage
import a_share_top10_research as R
import a_share_research_data as Data
from a_share_research_data import load_credentials


CONFIG_SCHEMAS = frozenset(("BerkshireTop10HistoryTeamConfig.v1",
                            "BerkshireTop10HistoryTeamConfig.v3"))
ACTIVE_SCOPE_ARMS = frozenset((
    "L0_ALL_CURRENT_SMD",
    "P3_PIT_DEFENSIVE_ONLY",
    "K3_COMMON5_SEQUENTIAL_FUNNEL",
))
FINANCIAL_SLICE_SCHEMAS = frozenset((
    "BerkshireP3AgentFinancialSlice.v1",
    "BerkshireK3AgentFinancialSlice.v1",
))
BATCH_FREEZE_SCHEMA = "BerkshireTop10HistoryBatchFreeze.v1"
PROJECT = R.ROOT.parent.parent
ROLES = R.RESEARCHERS
FINANCIAL_SOURCE_CONFIG = R.ROOT / "config/a_share_top10_acceptance.json"


def _load_config(path: Path) -> dict[str, Any]:
    path = path.resolve()
    R.require(path.is_file() and path.is_relative_to(R.ROOT / "config"),
              "HISTORY_TEAM_CONFIG_PATH")
    value = R.parse_response(path.read_bytes())
    R.require(value.get("schema") in CONFIG_SCHEMAS and value.get("approved_by") == "user",
              "HISTORY_TEAM_CONFIG_NOT_APPROVED")
    batches = value.get("date_batches")
    expected = value.get("expected_date_count", 20)
    R.require(type(expected) is int and 1 <= expected <= 252
              and isinstance(batches, list) and len(batches) == math.ceil(expected / 5)
              and all(isinstance(rows, list) and 1 <= len(rows) <= 5 for rows in batches),
              "HISTORY_TEAM_DATE_BATCHES")
    dates = [day for rows in batches for day in rows]
    R.require(len(dates) == len(set(dates)) == expected and dates == sorted(dates),
              "HISTORY_TEAM_DATE_SET")
    v3 = value["schema"].endswith(".v3")
    R.require(value.get("active_scope_arm") in ACTIVE_SCOPE_ARMS
              and value.get("operational_scope_minimum") == 11
              and value.get("operational_scope_maximum") == 64
              and value.get("specialist_batch_maximum") in ((20, 32) if v3 else (12,))
              and value.get("maximum_dates_per_batch") == 5
              and value.get("top_n") == 10,
              "HISTORY_TEAM_CAPACITY_POLICY")
    if v3:
        R.require(value.get("output_contract") == Structured.SCHEMA
                  and value.get("reused_complete_dates") == {},
                  "HISTORY_TEAM_V3_POLICY")
    agent = value.get("agent", {})
    R.require(agent.get("model") == H.MODEL and agent.get("maximum_concurrency") == 2
              and agent.get("retries") == 0 and agent.get("fallback") is False
              and agent.get("maximum_calls_per_role_company_batch") == 1,
              "HISTORY_TEAM_AGENT_POLICY")
    R.require(value.get("formal_purchase_enabled") is False,
              "HISTORY_TEAM_PURCHASE_FORBIDDEN")
    return value


def _batch(config: Mapping[str, Any], index: int) -> tuple[list[str], list[str], list[str]]:
    batches = config["date_batches"]
    R.require(type(index) is int and 1 <= index <= len(batches), "HISTORY_TEAM_BATCH_INDEX")
    requested = list(batches[index - 1])
    reused = sorted(set(requested) & set(config["reused_complete_dates"]))
    pending = [day for day in requested if day not in reused]
    R.require(requested == sorted(requested) and 1 <= len(requested) <= 5 and pending,
              "HISTORY_TEAM_EMPTY_BATCH")
    return requested, pending, reused


def _root(config: Mapping[str, Any], index: int) -> Path:
    root = (R.ROOT / (str(config["run_root_prefix"]) + f"{index:02d}")).resolve()
    R.require(root.is_relative_to(R.ROOT / "local"), "HISTORY_TEAM_ROOT")
    return root


def _scope_sources(config: Mapping[str, Any]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    binding = config["coverage_config"]
    path = (R.ROOT / binding["path"]).resolve()
    R.require(path.is_file() and R.file_hash(path) == binding["sha256"],
              "HISTORY_TEAM_COVERAGE_CONFIG_CHANGED")
    coverage = Coverage._load_config(path)
    periods, sources = Coverage._scope_periods(coverage)
    return periods, sources


def _financial_ledgers() -> tuple[Path, ...]:
    """Neutral raw ledgers used only through indexed symbol lookups."""
    plan = R.parse_response(FINANCIAL_SOURCE_CONFIG.read_bytes())
    ledgers = tuple((R.ROOT / item).resolve() for item in plan["ledgers"])
    R.require(all(path.is_file() for path in ledgers), "HISTORY_TEAM_FINANCIAL_LEDGER_MISSING")
    return ledgers


def _source_financial_records(
    day: str, source: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    embedded = source.get("financial_evidence")
    if embedded is None:
        return B._financial_records(day)
    R.require(isinstance(embedded, Mapping), "HISTORY_TEAM_FINANCIAL_SLICE_INVALID")
    body = dict(embedded)
    supplied = body.pop("output_sha256", None)
    records = embedded.get("records")
    R.require(
        supplied == R.digest(body)
        and embedded.get("schema_version") in FINANCIAL_SLICE_SCHEMAS
        and embedded.get("freeze_at") == source.get("freeze_at")
        and isinstance(records, list)
        and embedded.get("returns_loaded") is False
        and embedded.get("model_calls_made") == 0
        and embedded.get("agent_calls_made") == 0,
        "HISTORY_TEAM_FINANCIAL_SLICE_IDENTITY_INVALID",
    )
    by_symbol = {
        str(row.get("symbol")): dict(row)
        for row in records
        if isinstance(row, Mapping)
    }
    R.require(len(by_symbol) == len(records), "HISTORY_TEAM_FINANCIAL_SLICE_DUPLICATE")
    return by_symbol, {
        "freeze_at": source["freeze_at"],
        "input_sha256": source["candidate_input_sha256"],
        "screen_output_sha256": source["candidate_screen_sha256"],
    }


@lru_cache(maxsize=2048)
def _financial_tool_input(symbol: str, day: str) -> dict[str, Any]:
    """Build honest V3 calculator inputs; absence remains explicit, never imputed."""
    ledgers = _financial_ledgers()
    snapshots = [row for row in Data.read_rows(ledgers, "daily_basic", symbol, end=day)
                 if all(row["payload"].get(field) is not None
                        for field in ("trade_date", "close", "total_share", "total_mv"))]
    R.require(bool(snapshots), "HISTORY_TEAM_DAILY_VALUATION_MISSING")
    price_day = max(str(row["payload"]["trade_date"]) for row in snapshots)
    latest = [row for row in snapshots if str(row["payload"]["trade_date"]) == price_day]
    values: dict[str, Decimal] = {}
    for field in ("close", "total_share", "total_mv"):
        observed = {R.number(row["payload"][field]) for row in latest}
        R.require(len(observed) == 1 and next(iter(observed)) > 0,
                  "HISTORY_TEAM_DAILY_VALUATION_CONFLICT")
        values[field] = next(iter(observed))
    snapshot = min(latest, key=lambda row: (row["retrieved_at"], row["row_id"]))
    shares = values["total_share"] * Decimal(10000)
    market_cap = values["total_mv"] * Decimal(10000)

    income = Data.selected_financial(Data.read_rows(ledgers, "income", symbol), day)
    annual = sorted(period for period in income["periods"] if period.endswith("1231"))
    eps_item = income["periods"].get(annual[-1], {}).get("basic_eps") if annual else None
    eps = eps_item["value"] if eps_item is not None else None
    eps_period = annual[-1] if eps_item is not None else None
    eps_basis = "latest annual basic EPS disclosed before T; not TTM" if eps_item is not None else None
    # Older broad-universe pulls omitted basic_eps for many issuers, while the
    # exact T-close daily_basic record retained pe_ttm.  Its algebraic implied
    # EPS is a vendor TTM valuation input, explicitly labelled as such; it is
    # not presented as an issuer-reported annual EPS or an independent check.
    pe_values = {R.number(row["payload"]["pe_ttm"]) for row in latest
                 if row["payload"].get("pe_ttm") is not None}
    R.require(len(pe_values) <= 1, "HISTORY_TEAM_PE_TTM_CONFLICT")
    pe_ttm = next(iter(pe_values)) if pe_values else None
    if eps is None and pe_ttm is not None and pe_ttm != 0:
        eps = str(values["close"] / pe_ttm)
        eps_period = "TTM_AT_T"
        eps_basis = "vendor-implied TTM EPS = same-record close / pe_ttm; not issuer-reported annual EPS"

    eps_source_rows = [eps_item["row_id"]] if eps_item is not None else []
    if eps is None:
        periods = income["periods"]
        disclosed = sorted(period for period, fields in periods.items()
                           if fields.get("n_income_attr_p") is not None)
        if disclosed:
            latest_period = disclosed[-1]
            current = periods[latest_period]["n_income_attr_p"]
            suffix = latest_period[4:]
            ttm_income = None
            components = [current]
            if suffix == "1231":
                ttm_income = R.number(current["value"])
            else:
                year = int(latest_period[:4])
                prior_annual = periods.get(f"{year - 1}1231", {}).get("n_income_attr_p")
                prior_ytd = periods.get(f"{year - 1}{suffix}", {}).get("n_income_attr_p")
                if prior_annual is not None and prior_ytd is not None:
                    ttm_income = (R.number(current["value"])
                                  + R.number(prior_annual["value"])
                                  - R.number(prior_ytd["value"]))
                    components.extend((prior_annual, prior_ytd))
            if ttm_income is not None:
                eps = str(ttm_income / shares)
                eps_period = "TTM_THROUGH_" + latest_period
                eps_basis = (
                    "locally reconstructed TTM attributable net income / T-close total shares; "
                    "not issuer basic EPS and not weighted-average-share EPS"
                )
                eps_source_rows = [item["row_id"] for item in components]

    balance = Data.selected_financial(Data.read_rows(ledgers, "balancesheet", symbol), day)
    balance_periods = sorted(balance["periods"])
    bvps = None
    bvps_basis = None
    balance_rows: list[str] = []
    if balance_periods:
        current = balance["periods"][balance_periods[-1]]
        equity, period_shares = (current.get("total_hldr_eqy_exc_min_int"),
                                 current.get("total_share"))
        if equity is not None and period_shares is not None and R.number(period_shares["value"]) > 0:
            bvps = str(R.number(equity["value"]) / R.number(period_shares["value"]))
            bvps_basis = "latest disclosed consolidated equity excluding minority / same-period shares"
            balance_rows = [equity["row_id"], period_shares["row_id"]]

    return {
        "price": str(values["close"]),
        "price_date": price_day,
        "price_is_last_available_on_or_before_freeze": True,
        "shares": str(shares),
        "reported_market_cap": str(market_cap),
        "market_cap_basis": (
            "Tushare daily_basic A-price-equivalent total market cap; arithmetic check, "
            "not independent economic confirmation"
        ),
        "eps": eps,
        "eps_period": eps_period,
        "eps_basis": eps_basis or "EPS unavailable before T",
        "bvps": bvps,
        "bvps_basis": bvps_basis,
        "cross_checks": {},
        "crosscheck_status": "NOT_AVAILABLE_SINGLE_TUSHARE_RECONSTRUCTION",
        "source_rows": {
            "daily_basic": [snapshot["row_id"]],
            "eps": eps_source_rows,
            "bvps": balance_rows,
        },
    }


def _material(day: str, source: Mapping[str, Any], source_binding: Mapping[str, Any],
              *, active_scope_arm: str, maximum_scope: int) -> dict[str, Any]:
    scopes = source["scopes"]
    R.require(scopes["active_scope_arm"] == active_scope_arm,
              "HISTORY_TEAM_ACTIVE_SCOPE_IDENTITY_DRIFT")
    active = next(arm for arm in scopes["arms"] if arm["arm_id"] == active_scope_arm)
    symbols = list(active["research_symbols"])
    R.require(symbols == sorted(set(symbols)) and 11 <= len(symbols) <= maximum_scope,
              "HISTORY_TEAM_ACTIVE_SCOPE_CAPACITY")
    companies = {str(row["symbol"]): row for row in active["companies"]}
    financial, release_period = _source_financial_records(day, source)
    R.require(set(symbols) <= set(companies) and set(symbols) <= set(financial),
              "HISTORY_TEAM_COMPANY_EVIDENCE_MISSING")
    freeze_at = str(release_period["freeze_at"])
    ids = B._masked_company_ids(symbols, day=day, scope_hash=str(scopes["output_sha256"]))
    return_60 = B._midrank_percentiles({
        symbol: ((companies[symbol].get("price_metrics") or {}).get("returns") or {}).get("60")
        for symbol in symbols
    })
    return_120 = B._midrank_percentiles({
        symbol: ((companies[symbol].get("price_metrics") or {}).get("returns") or {}).get("120")
        for symbol in symbols
    })
    drawdown = B._midrank_percentiles({
        symbol: (companies[symbol].get("price_metrics") or {}).get("max_drawdown252")
        for symbol in symbols
    })
    public: list[dict[str, Any]] = []
    alpha: list[dict[str, Any]] = []
    coverage: dict[str, Any] = {}
    eligibility: dict[str, Any] = {}
    financial_inputs: dict[str, Any] = {}
    for symbol in symbols:
        cid, company, record = ids[symbol], companies[symbol], financial[symbol]
        source_hash = str(company["financial_evidence_sha256"])
        metrics = {key: value for key, value in record["metrics"].items()
                   if key not in {"required_annual_period_at_freeze", "analysis_years"}}
        metrics["annual_window_count"] = len(record["metrics"].get("analysis_years") or [])
        financial_view = {
            "native_quality_status": record["native_status"],
            "pillar_states": record["pillar_states"],
            "strong_pillar_count": record["strong_pillar_count"],
            "severe_recent_deterioration": record["severe_recent_deterioration"],
            "reason_codes": record["reason_codes"],
            "metrics": metrics,
            "business_and_news_limit": (
                "Historical business narrative, complete announcements and news are not reconstructed "
                "for this capacity diagnostic. Do not infer moat, catalyst or management quality from model memory."
            ),
        }
        sector = next((row for row in scopes["sectors"]
                       if row["industry_code"] == company["industry_code"]), None)
        R.require(sector is not None, "HISTORY_TEAM_SECTOR_EVIDENCE_MISSING")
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
        price = company.get("price_metrics") or {}
        alpha_view = {
            "returns": price.get("returns"),
            "max_drawdown_252": price.get("max_drawdown252"),
            "downside_capture_252": price.get("downside_capture252"),
            "benchmark_down_days_252": price.get("benchmark_down_days252"),
            "factor_confirmation": company.get("factor_confirmation"),
            "macd_state": (company.get("macd") or {}).get("status"),
            "leader_labels": company.get("leader_labels"),
            "k3_selector_evidence": company.get("k3_selector_evidence"),
            "methodology_limitations": list(scopes.get("known_methodology_limitations") or []),
            "interpretation": "Backward-looking evidence at T close, not a forecast, score, gate or buy signal.",
        }
        regime = {
            "scope_size": len(symbols),
            "percentile_method": "tie-aware empirical midrank: (count_less + 0.5*count_equal) / observed_count",
            "trailing_return_60_scope_percentile": return_60[symbol],
            "trailing_return_120_scope_percentile": return_120[symbol],
            "max_drawdown_252_scope_percentile": drawdown[symbol],
            "macd_state": (company.get("macd") or {}).get("status"),
            "factor_confirmation_state": (company.get("factor_confirmation") or {}).get("status"),
            "market_regime": scopes["market"]["regime"],
            "interpretation": "Pre-freeze comparison evidence only; high trailing return may be continuation or overextension.",
        }
        public.append(B._fact(company_id=cid, suffix="financial_quality", value=financial_view,
                              unit="structured financial-quality evidence", freeze_at=freeze_at,
                              source_hash=source_hash, core=True))
        public.append(B._fact(company_id=cid, suffix="industry_context", value=industry_view,
                              unit="structured industry and market evidence", freeze_at=freeze_at,
                              source_hash=B._facts_hash({"scope": scopes["output_sha256"],
                                                        "sector": sector}), core=True))
        alpha.append(B._fact(company_id=cid, suffix="price_volume", value=alpha_view,
                             unit="structured short-mid-term price-volume evidence", freeze_at=freeze_at,
                             source_hash=B._facts_hash({"scope": scopes["output_sha256"],
                                                       "symbol": symbol, "alpha": alpha_view}),
                             core=False, alpha=True))
        alpha.append(B._fact(company_id=cid, suffix="overextension_regime", value=regime,
                             unit="structured cross-sectional overextension and regime evidence",
                             freeze_at=freeze_at,
                             source_hash=B._facts_hash({"scope": scopes["output_sha256"],
                                                       "symbol": symbol,
                                                       "source_price_metrics": price,
                                                       "derived_view": regime}), core=False, alpha=True))
        name = str(company.get("name") or symbol)
        coverage[cid] = {"symbol": symbol, "name": name,
                         "aliases": [] if name == symbol else [name]}
        eligibility[cid] = {"status": "PASS_STRICT", "exemptions": []}
        financial_inputs[cid] = _financial_tool_input(symbol, day)
    return {
        "day": day,
        "freeze_at": freeze_at,
        "symbols": symbols,
        "ids": ids,
        "scope_output_sha256": scopes["output_sha256"],
        "scope_source": dict(source_binding),
        "candidate_input_sha256": release_period["input_sha256"],
        "candidate_screen_sha256": release_period["screen_output_sha256"],
        "public_facts": public,
        "alpha": {"public_facts_hash": R.digest(public), "facts": alpha},
        "coverage_rows": coverage,
        "native_eligibility": eligibility,
        "financial_inputs": financial_inputs,
    }


def _source_for_day(periods: Mapping[str, Any], bindings: Sequence[Mapping[str, Any]],
                    day: str) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    R.require(day in periods, "HISTORY_TEAM_SCOPE_DATE_MISSING")
    matches = [binding for binding in bindings if day in binding["dates"]]
    R.require(len(matches) == 1, "HISTORY_TEAM_SCOPE_SOURCE_AMBIGUOUS")
    return periods[day], matches[0]


def prepare(config_path: Path, index: int) -> dict[str, Any]:
    config = _load_config(config_path)
    v3 = config["schema"].endswith(".v3")
    requested, dates, reused = _batch(config, index)
    root = _root(config, index)
    R.require(not root.exists(), "HISTORY_TEAM_BATCH_ALREADY_EXISTS")
    root.mkdir(parents=True, mode=0o700)
    periods, bindings = _scope_sources(config)
    jobs, specs, request_hashes, structured_contracts, day_rows = [], [], [], [], []
    for period_index, day in enumerate(dates, 1):
        source, source_binding = _source_for_day(periods, bindings, day)
        material = _material(
            day,
            source,
            source_binding,
            active_scope_arm=str(config["active_scope_arm"]),
            maximum_scope=int(config["operational_scope_maximum"]),
        )
        day_root = root / day
        masked_root = root / "masked-inputs" / f"P{period_index:02d}"
        full_scope = B._permute(material["coverage_rows"], f"{day}|team-lead")
        full_bundle = B._bundle(material, full_scope)
        full_bundle_path = masked_root / "full-data-bundle.json"
        B._save(full_bundle_path, full_bundle)
        full_spec = B._spec(full_bundle_path, full_bundle)
        full_spec["top_n"] = 10
        R.validate_input(full_spec)
        B._save(day_root / "full-input.json", full_spec)
        specs.append(full_spec)
        day_jobs = []
        for role in ROLES:
            ordered = B._permute(material["coverage_rows"], f"{day}|{role}")
            for batch_number, scope in enumerate(
                    B._chunks(ordered, int(config["specialist_batch_maximum"])), 1):
                run = day_root / "specialists" / role / f"batch-{batch_number:02d}"
                bundle = B._bundle(material, scope)
                bundle_path = masked_root / "bundles" / role / f"batch-{batch_number:02d}.json"
                B._save(bundle_path, bundle)
                spec = B._spec(bundle_path, bundle)
                R.prepare(spec, run, output_contract=None if v3 else Output.SCHEMA)
                request = R.request(run, role)
                specs.append(spec)
                request_hashes.append(request["request_hash"])
                if v3:
                    R.require(request["response_schema"] == Structured.SCHEMA,
                              "HISTORY_TEAM_V3_CONTRACT_DRIFT")
                    structured_contracts.append(request["structured_contract_hash"])
                job = {
                    "day": day, "role": role, "batch": batch_number,
                    "company_ids": scope, "run_dir": str(run.relative_to(R.ROOT)),
                    "input_hash": R.digest(spec), "request_hash": request["request_hash"],
                }
                jobs.append(job)
                day_jobs.append(job)
        day_rows.append({
            "day": day, "freeze_at": material["freeze_at"],
            "active_scope_count": len(material["symbols"]),
            "active_scope_sha256": material["scope_output_sha256"],
            "full_input": str((day_root / "full-input.json").relative_to(R.ROOT)),
            "full_input_hash": R.digest(full_spec),
            "company_mapping_sha256": R.digest(material["coverage_rows"]),
            "specialist_job_count": len(day_jobs),
        })
        if v3:
            identity = R.identity()
            identity["response_contract_schema"] = Structured.SCHEMA
            lead = R._make_request(full_spec, R.LEAD, identity, reports={})
            structured_contracts.append(lead["structured_contract_hash"])
    snapshot_source = Structured.__file__ if v3 else Output.__file__
    snapshot = root / "executed-code" / Path(snapshot_source).name
    B._save(snapshot, Path(snapshot_source).read_bytes())
    financial_jobs = sum(job["role"] == "financial-analyst" for job in jobs)
    auth = B._auth(
        root, specs, request_hashes,
        len(jobs) + len(dates) + (financial_jobs if v3 else 0), snapshot,
        output_contract=Structured.SCHEMA if v3 else Output.SCHEMA,
        structured_contract_hashes=structured_contracts,
    )
    B._save(root / "authorization.json", auth)
    coverage_path = (R.ROOT / str(config["coverage_config"]["path"])).resolve()
    coverage_config = Coverage._load_config(coverage_path)
    candidate_binding = coverage_config["candidate_release"]
    candidate_path = (PROJECT / str(candidate_binding["path"])).resolve()
    R.require(candidate_path.is_relative_to(PROJECT)
              and candidate_path.is_file()
              and R.file_hash(candidate_path) == candidate_binding["sha256"],
              "HISTORY_TEAM_CANDIDATE_RELEASE_CHANGED")
    source_bindings = {
        "history_team_config": B._binding(config_path.resolve()),
        **{f"scope_{offset}": {"path": row["path"], "sha256": row["sha256"],
                                "bytes": (PROJECT / row["path"]).stat().st_size}
           for offset, row in enumerate(bindings, 1)},
        "candidate_release": B._binding(candidate_path),
        "financial_policy": B._binding(B.FINANCIAL_POLICY),
        "v3_financial_source_config": B._binding(FINANCIAL_SOURCE_CONFIG),
    }
    plan = {
        "schema": B.PLAN_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "architecture_id": R.ARCHITECTURE_ID,
        "batch_index": index,
        "requested_dates": requested,
        "selected_dates": dates,
        "reused_complete_dates": reused,
        "date_selection_rule": (
            f"User-approved {len([day for batch in config['date_batches'] for day in batch])}-date "
            "retrospective restricted diagnostic, checkpointed in batches of at most five dates."
        ),
        "active_scope_arm": config["active_scope_arm"],
        "roles": list(ROLES),
        "specialist_batch_maximum": config["specialist_batch_maximum"],
        "role_specific_candidate_order": True,
        "top_n": 10,
        "output_contract": Structured.SCHEMA if v3 else Output.SCHEMA,
        "material_review_policy": (
            "SOURCE_BOUND_FACTS_VALIDATED_QUALITATIVE_PROSE_ACCEPTED_WITH_LIMITATIONS"
            if v3 else "LEGACY_V2"
        ),
        "measurement_horizons_sessions": [30, 60, 90, 120],
        "days": day_rows,
        "jobs": jobs,
        "authorization_sha256": R.digest(auth),
        "identity": R.identity(),
        "capacity_adapter_sha256": R.file_hash(__file__),
        "source_bindings": source_bindings,
        "outcomes_read_by_this_pipeline": False,
        "formal_purchase_enabled": False,
    }
    B._save(root / "plan.json", plan)
    return {"status": "PREPARED", "batch_index": index, "requested_dates": requested,
            "new_dates": dates, "reused_dates": reused, "specialist_jobs": len(jobs),
            "new_model_calls": 0}


def _load_plan(config_path: Path, index: int) -> tuple[dict[str, Any], dict[str, Any], Path, dict[str, Any]]:
    config = _load_config(config_path)
    root = _root(config, index)
    plan, auth = B._load_plan(root)
    R.require(plan.get("batch_index") == index
              and plan.get("capacity_adapter_sha256") == R.file_hash(__file__)
              and plan.get("authorization_sha256") == R.digest(auth),
              "HISTORY_TEAM_PLAN_CHANGED")
    return plan, auth, root, config


def run_specialists(config_path: Path, index: int, credential_file: Path,
                    max_new_jobs: int | None) -> dict[str, Any]:
    _, _, root, _ = _load_plan(config_path, index)
    return B.run_specialists(root, credential_file, max_new_jobs=max_new_jobs)


def merge_and_prepare_leads(config_path: Path, index: int) -> dict[str, Any]:
    plan, _, root, config = _load_plan(config_path, index)
    merged = B.merge_specialists(root)
    if config["schema"].endswith(".v3"):
        return {"status": "V3_LEADS_PREPARED", "batch_index": index,
                "dates": plan["selected_dates"], "new_model_calls": 0,
                "specialist_merge": merged}
    lead_root = root / "entry-leads"
    requests, specs, rows = [], [], []
    for day in plan["selected_dates"]:
        source_day = root / day
        target_day = lead_root / day
        spec = R.parse_response((source_day / "full-input.json").read_bytes())
        merge = R.parse_response((source_day / "merged-reports.json").read_bytes())
        source_path = source_day / "team-lead-request.json"
        source_request = R.parse_response(source_path.read_bytes())
        request = Entry._entry_request(source_request,
                                       source_file_sha256=R.file_hash(source_path))
        H.check_prompt_identity(spec, H.compact_prompt(request))
        B._save(target_day / "full-input.json", spec)
        B._save(target_day / "merged-reports.json", merge)
        B._save(target_day / "team-lead-request.json", request)
        specs.append(spec)
        requests.append(request)
        rows.append({"day": day, "full_input_sha256": R.digest(spec),
                     "merge_sha256": merge["merge_sha256"],
                     "entry_request_sha256": request["request_hash"]})
    lead_policy = {"agent": {
        "maximum_new_team_lead_calls": len(plan["selected_dates"]),
        "maximum_concurrency": config["agent"]["maximum_concurrency"],
    }}
    lead_auth = Entry._authorization(lead_policy, specs, requests)
    B._save(lead_root / "authorization.json", lead_auth)
    lead_plan = {
        "schema": "BerkshireTop10HistoryLeadPlan.v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "batch_plan_sha256": R.file_hash(root / "plan.json"),
        "selected_dates": plan["selected_dates"],
        "days": rows,
        "authorization_sha256": R.digest(lead_auth),
        "history_adapter_sha256": R.file_hash(__file__),
        "entry_adapter_sha256": R.file_hash(Entry.__file__),
        "provider_outcome_fields_included": False,
        "formal_purchase_enabled": False,
    }
    B._save(lead_root / "plan.json", lead_plan)
    return {"status": "LEADS_PREPARED", "batch_index": index,
            "dates": plan["selected_dates"], "new_model_calls": 0,
            "specialist_merge": merged}


def _load_leads(config_path: Path, index: int) -> tuple[dict[str, Any], dict[str, Any], Path]:
    _, _, root, _ = _load_plan(config_path, index)
    lead_root = root / "entry-leads"
    plan = R.parse_response((lead_root / "plan.json").read_bytes())
    auth = R.parse_response((lead_root / "authorization.json").read_bytes())
    R.require(plan.get("schema") == "BerkshireTop10HistoryLeadPlan.v1"
              and plan.get("batch_plan_sha256") == R.file_hash(root / "plan.json")
              and plan.get("authorization_sha256") == R.digest(auth)
              and plan.get("history_adapter_sha256") == R.file_hash(__file__)
              and plan.get("entry_adapter_sha256") == R.file_hash(Entry.__file__),
              "HISTORY_TEAM_LEAD_PLAN_CHANGED")
    return plan, auth, lead_root


def run_leads(config_path: Path, index: int, credential_file: Path) -> dict[str, Any]:
    _, _, batch_root, config = _load_plan(config_path, index)
    if config["schema"].endswith(".v3"):
        result = B.run_leads(batch_root, credential_file)
        return {"status": "COMPLETE", **result,
                "new_model_calls": sum(row["new_requests"] for row in result["leaders"])}
    plan, auth, root = _load_leads(config_path, index)
    values = load_credentials(credential_file, ("DEEPSEEK_API_KEY",))
    R.require(bool(values["DEEPSEEK_API_KEY"]), "MODEL_CREDENTIAL_MISSING")
    results = [Entry._dispatch(root, day, auth, values["DEEPSEEK_API_KEY"])
               for day in plan["selected_dates"]]
    return {"status": "COMPLETE", "leaders": results,
            "new_model_calls": sum(row["new_requests"] for row in results)}


def revalidate_lead(config_path: Path, index: int, day: str) -> dict[str, Any]:
    _, _, _, config = _load_plan(config_path, index)
    R.require(not config["schema"].endswith(".v3"),
              "V3_LEAD_REVALIDATION_USES_STRUCTURED_MATERIAL_REVIEW")
    plan, _, root = _load_leads(config_path, index)
    R.require(day in plan["selected_dates"], "HISTORY_TEAM_UNKNOWN_LEAD_DATE")
    day_root = root / day
    request = R.parse_response((day_root / "team-lead-request.json").read_bytes())
    spec = R.parse_response((day_root / "full-input.json").read_bytes())
    raw_path = day_root / "team-lead.raw"
    R.require(raw_path.is_file(), "HISTORY_TEAM_SAVED_LEAD_REQUIRED")
    H.check_prompt_identity(spec, raw_path.read_text(encoding="utf-8"))
    normalized, changes, missing = Recovery.validate(
        R.parse_response(raw_path.read_bytes()), request
    )
    providers = []
    for path in (day_root / "provider").glob("*/response.raw"):
        attempt = R.parse_response((path.parent / "attempt.json").read_bytes())
        if attempt.get("request_hash") == request["request_hash"]:
            providers.append(path)
    R.require(len(providers) == 1, "HISTORY_TEAM_PROVIDER_RESPONSE_AMBIGUOUS")
    envelope = R.parse_response(providers[0].read_bytes())
    R.require(envelope.get("model") == H.MODEL
              and envelope.get("choices", [{}])[0].get("finish_reason") == "stop"
              and envelope.get("choices", [{}])[0].get("message", {}).get("content", "").encode()
              == raw_path.read_bytes(), "HISTORY_TEAM_PROVIDER_RESPONSE_MISMATCH")
    usage = R.parse_response((providers[0].parent / "usage.json").read_bytes())
    normalized_path = day_root / (
        "team-lead.entry-normalized.optional-trigger." + R.file_hash(Output.__file__)[:12] + ".json"
    )
    B._save(normalized_path, normalized)
    audit = {
        "valid": True, "role": R.LEAD, "model_id": H.MODEL,
        "request_hash": request["request_hash"], "raw_sha256": R.file_hash(raw_path),
        "provider_response_sha256": R.file_hash(providers[0]),
        "normalized_response_path": normalized_path.name,
        "normalized_response_sha256": R.file_hash(normalized_path),
        "normalization_changes": changes, "usage": usage,
        "entry_validator_sha256": R.file_hash(Entry.__file__),
        "reference_validator_sha256": R.file_hash(R.__file__),
        "normalizer_sha256": R.file_hash(Output.__file__),
        "local_recovery_sha256": R.file_hash(Recovery.__file__),
        "local_recovery_policy": Recovery.POLICY,
        "missing_structured_entry_trigger_company_ids": missing,
        "missing_trigger_rows_remain_cash": True,
        "trigger_based_entry_authorized": False,
        "new_provider_calls": 0, "provider_bytes_changed": False,
        "batch_merge_sha256": request["batch_merge"]["sha256"],
    }
    B._save(day_root / "team-lead.audit.json", audit)
    Entry._resolve_pauses(root, day_root, audit)
    return {"status": "LOCALLY_REVALIDATED", "day": day,
            "missing_structured_triggers": len(missing), "new_model_calls": 0}


def freeze(config_path: Path, index: int) -> dict[str, Any]:
    _, _, batch_root, config = _load_plan(config_path, index)
    if config["schema"].endswith(".v3"):
        return {
            "status": "FROZEN", "batch_index": index,
            **B.freeze(batch_root, funded_capacity=int(config["top_n"])),
        }
    plan, _, lead_root = _load_leads(config_path, index)
    days = []
    for day in plan["selected_dates"]:
        day_root = lead_root / day
        spec = R.parse_response((day_root / "full-input.json").read_bytes())
        request = R.parse_response((day_root / "team-lead-request.json").read_bytes())
        audit = R.parse_response((day_root / "team-lead.audit.json").read_bytes())
        raw_path = day_root / "team-lead.raw"
        response_path = day_root / audit["normalized_response_path"]
        R.require(audit.get("valid") is True and audit.get("raw_sha256") == R.file_hash(raw_path)
                  and audit.get("normalized_response_sha256") == R.file_hash(response_path),
                  "HISTORY_TEAM_LEAD_NOT_VALIDATED")
        response = R.parse_response(response_path.read_bytes())
        checked, _, missing = Recovery.validate(response, request)
        R.require(checked == response, "HISTORY_TEAM_LEAD_NOT_IDEMPOTENT")
        bundle = R.parse_response((R.ROOT / spec["data_manifest"]["path"]).read_bytes())
        ranking = []
        for rank, item in enumerate(response["ranking"], 1):
            identity = bundle["coverage_rows"][item["company_id"]]
            ranking.append({
                "rank": rank, "company_id": item["company_id"],
                "symbol": identity["symbol"], "name": identity["name"],
                "research_status": item["research_status"],
                "paper_entry_posture": item["paper_entry_posture"],
                "entry_trigger": item["entry_trigger"],
                "entry_trigger_structured": item["company_id"] not in missing,
                "reason": item["reason"],
            })
        build = Entry.arm_company_ids(ranking, "BUILD_READY_TOP10")
        days.append({
            "day": day, "freeze_at": spec["freeze_at"],
            "active_scope_count": len(spec["comparison_scope"]),
            "full_input_sha256": R.digest(spec),
            "team_lead_request_sha256": request["request_hash"],
            "team_lead_raw_sha256": R.file_hash(raw_path),
            "team_lead_response_sha256": R.file_hash(response_path),
            "ordered_top10": ranking,
            "research_top10_event_company_ids": Entry.arm_company_ids(
                ranking, "RESEARCH_TOP10_EVENT"),
            "build_ready_top10_company_ids": build,
            "build_ready_count": len(build), "cash_slot_count": 10 - len(build),
            "missing_structured_entry_trigger_count": len(missing),
        })
    release = {
        "schema": BATCH_FREEZE_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "batch_index": index, "architecture_id": R.ARCHITECTURE_ID,
        "model_id": H.MODEL, "days": days,
        "provider_prompt_outcome_fields_included": False,
        "outcome_files_read": False,
        "ranking_frozen_before_outcome_measurement": True,
        "top10_is_not_ten_orders": True,
        "unfilled_build_ready_slots_remain_cash": True,
        "trigger_based_entry_authorized": False,
        "formal_purchase_enabled": False,
        "identity": R.identity(),
    }
    release["release_sha256"] = R.digest(release)
    B._save(lead_root / "frozen-batch.json", release)
    return {"status": "FROZEN", "batch_index": index,
            "dates": [row["day"] for row in days],
            "ranking_counts": {row["day"]: len(row["ordered_top10"]) for row in days},
            "build_ready_counts": {row["day"]: row["build_ready_count"] for row in days},
            "outcomes_read": False}


def status(config_path: Path, index: int) -> dict[str, Any]:
    plan, _, root, config = _load_plan(config_path, index)
    batch = B.status(root)
    if config["schema"].endswith(".v3"):
        return {"batch_index": index, "v3": True, **batch}
    lead_root = root / "entry-leads"
    leaders = {}
    for day in plan["selected_dates"]:
        leaders[day] = {
            "prepared": (lead_root / day / "team-lead-request.json").is_file(),
            "raw": (lead_root / day / "team-lead.raw").is_file(),
            "validated": (lead_root / day / "team-lead.audit.json").is_file(),
        }
    return {"batch_index": index, "specialists": batch, "entry_leaders": leaders,
            "frozen": (lead_root / "frozen-batch.json").is_file()}


def preflight(config_path: Path) -> dict[str, Any]:
    """Validate every future request input without building or sending requests."""
    config = _load_config(config_path)
    periods, bindings = _scope_sources(config)
    dates = [day for batch in config["date_batches"] for day in batch]
    rows = []
    missing_eps = missing_bvps = 0
    for day in dates:
        source, source_binding = _source_for_day(periods, bindings, day)
        material = _material(
            day, source, source_binding,
            active_scope_arm=str(config["active_scope_arm"]),
            maximum_scope=int(config["operational_scope_maximum"]),
        )
        tool_inputs = cast(Mapping[str, Mapping[str, Any]], material["financial_inputs"])
        R.require(set(tool_inputs) == set(material["coverage_rows"])
                  and all(item.get("price_is_last_available_on_or_before_freeze") is True
                          for item in tool_inputs.values()),
                  "HISTORY_TEAM_PREFLIGHT_FINANCIAL_INPUT_DRIFT")
        missing_eps_ids = [cid for cid, item in tool_inputs.items()
                           if item.get("eps") is None]
        missing_bvps_ids = [cid for cid, item in tool_inputs.items()
                            if item.get("bvps") is None]
        missing_eps += len(missing_eps_ids)
        missing_bvps += len(missing_bvps_ids)
        specialist_batches = len(B._chunks(
            list(material["coverage_rows"]), int(config["specialist_batch_maximum"])
        ))
        rows.append({
            "date": day,
            "scope_count": len(material["symbols"]),
            "specialist_batches_per_role": specialist_batches,
            "financial_tool_input_count": len(tool_inputs),
            "missing_eps_count": len(missing_eps_ids),
            "missing_eps_symbols": sorted(
                material["coverage_rows"][cid]["symbol"] for cid in missing_eps_ids
            ),
            "missing_bvps_count": len(missing_bvps_ids),
            "missing_bvps_symbols": sorted(
                material["coverage_rows"][cid]["symbol"] for cid in missing_bvps_ids
            ),
        })
    result = {
        "status": "READY", "date_count": len(rows), "dates": rows,
        "company_date_count": sum(row["scope_count"] for row in rows),
        "missing_eps_count": missing_eps, "missing_bvps_count": missing_bvps,
        "missing_financial_values_are_explicit_not_imputed": True,
        "outcomes_read": False, "network_calls": 0, "model_calls": 0,
        "formal_purchase_enabled": False,
    }
    result["preflight_sha256"] = R.digest(result)
    output = (PROJECT / str(config["preflight_output"])).resolve()
    R.require(output.is_relative_to(PROJECT / "docs" / "evaluation"),
              "HISTORY_TEAM_PREFLIGHT_OUTPUT_PATH")
    B._save(output, result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight", "prepare", "run-specialists", "merge",
                                           "run-leads", "revalidate-lead", "freeze", "status"))
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--batch-index", type=int)
    parser.add_argument("--credential-file", type=Path,
                        default=PROJECT / "config/api-keys.env")
    parser.add_argument("--max-new-jobs", type=int)
    parser.add_argument("--day")
    args = parser.parse_args()
    try:
        if args.action == "preflight":
            result = preflight(args.config)
        else:
            R.require(type(args.batch_index) is int,
                      "HISTORY_TEAM_BATCH_INDEX_REQUIRED")
            batch_index = cast(int, args.batch_index)
            if args.action == "prepare":
                result = prepare(args.config, batch_index)
            elif args.action == "run-specialists":
                result = run_specialists(args.config, batch_index, args.credential_file,
                                         args.max_new_jobs)
            elif args.action == "merge":
                result = merge_and_prepare_leads(args.config, batch_index)
            elif args.action == "run-leads":
                result = run_leads(args.config, batch_index, args.credential_file)
            elif args.action == "revalidate-lead":
                R.require(isinstance(args.day, str), "HISTORY_TEAM_DAY_REQUIRED")
                result = revalidate_lead(args.config, batch_index, args.day)
            elif args.action == "freeze":
                result = freeze(args.config, batch_index)
            else:
                result = status(args.config, batch_index)
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (R.ContractError, OSError, ValueError) as exc:
        code = str(exc) if isinstance(exc, (R.ContractError, ValueError)) else type(exc).__name__
        print(json.dumps({"status": "PAUSED", "error": code,
                          "automatic_retry": False}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
