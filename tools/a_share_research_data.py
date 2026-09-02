#!/usr/bin/env python3
"""Neutral records for the native Berkshire team. No ASV3 runtime imports.

Existing ledgers are read-only. Supplements are append-only in fork/local.
Query date semantics are endpoint-specific (income uses disclosure dates;
fina_indicator documents report-period dates). Filter row disclosure dates too.
Never rewrite retrieval timestamps to simulate archived historical knowledge.
"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request

from a_share_top10_research import ContractError, encoded, digest, require, _write_new

ALLOWED_APIS = {
    "income": 5000, "cashflow": 5000, "balancesheet": 5000,
    "fina_indicator": 100, "daily": 6000, "daily_basic": 6000,
    "adj_factor": 6000, "stock_basic": 6000, "trade_cal": 6000,
    "index_daily": 6000, "sw_daily": 4000, "index_member_all": 2000,
    "anns_d": 2000, "news": 1500, "forecast": 1000, "express": 1000, "dividend": 2000,
    "stk_limit": 5800, "suspend_d": 5000,
}
API_DOCS = {"income": 33, "cashflow": 44, "balancesheet": 36,
            "fina_indicator": 79, "daily": 27, "adj_factor": 28,
            "stock_basic": 25, "trade_cal": 26, "daily_basic": 32,
            "stk_limit": 183, "suspend_d": 214}
METRICS = {
    "roe_pct": ("fina_indicator", "roe_waa", "percent"),
    "revenue_cny": ("income", "revenue", "CNY"),
    "net_profit_total_cny": ("income", "n_income", "CNY"),
    "operating_cost_cny": ("income", "oper_cost", "CNY"),
    "operating_cash_flow_cny": ("cashflow", "n_cashflow_act", "CNY"),
    "capital_expenditure_cash_paid_cny": ("cashflow", "c_pay_acq_const_fiolta", "CNY"),
    "ebit_cny": ("fina_indicator", "ebit", "CNY"),
    "total_profit_cny": ("income", "total_profit", "CNY"),
    "interest_expense_cny": ("income", "fin_exp_int_exp", "CNY"),
}


def iso_date(value):
    value = str(value or "")
    require(bool(re.fullmatch(r"\d{8}", value)), "SOURCE_DATE_INVALID")
    return datetime.strptime(value, "%Y%m%d").date()


def load_credentials(path, allowed_names):
    """Read the user-designated private env file without logging any values."""
    from dotenv import dotenv_values
    path = Path(path)
    require(path.is_file(), "CREDENTIAL_FILE_MISSING")
    require(path.stat().st_mode & 0o077 == 0, "CREDENTIAL_FILE_NOT_PRIVATE")
    values = dotenv_values(path)
    return {name: os.environ.get(name) or values.get(name) or "" for name in allowed_names}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ContractError("CREDENTIAL_REDIRECT_FORBIDDEN")


def read_rows(ledgers, api, symbol, *, start=None, end=None):
    """Indexed api+symbol lookup only; retain source rows, not old derived scores."""
    require(api in ALLOWED_APIS and isinstance(symbol, str), "SOURCE_QUERY_INVALID")
    output = []
    for ledger in ledgers:
        path = Path(ledger).resolve()
        require(path.is_file(), "SOURCE_LEDGER_MISSING")
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as connection:
            records = connection.execute(
                "SELECT row_id,retrieved_at,payload_json FROM source_rows WHERE api_name=? AND symbol=?",
                (api, symbol),
            )
            for row_id, retrieved_at, raw in records:
                payload = json.loads(raw)
                day = str(payload.get("trade_date") or payload.get("end_date") or "")
                if day and ((start and day < start) or (end and day > end)):
                    continue
                output.append({"row_id": row_id, "api_name": api,
                               "retrieved_at": retrieved_at, "payload": payload,
                               "source_hash": hashlib.sha256(raw.encode()).hexdigest(),
                               "ledger": str(path)})
    return output


def selected_financial(records, freeze_date):
    """Per-field latest declared disclosure, preserving same-vintage conflicts.

    This is announcement reconstruction, not an archived-first-seen PIT claim.
    Type 5 (original before adjustment) is eligible alongside 1 and 4 ONLY with
    its own disclosure date. Never use a later adjustment before publication.
    """
    grouped = defaultdict(list)
    excluded = {"future_disclosure": 0, "missing_disclosure": 0, "nonconsolidated": 0}
    for record in records:
        p = record["payload"]
        pub = p.get("f_ann_date") or p.get("ann_date")
        if not pub:
            excluded["missing_disclosure"] += 1
            continue
        pub_date = iso_date(pub)
        if pub_date >= iso_date(freeze_date):
            # Date-only disclosure becomes eligible next session. Strictly
            # before the freeze day avoids pretending an intraday time is known.
            excluded["future_disclosure"] += 1
            continue
        if str(p.get("report_type", "1")) not in ("1", "4", "5"):
            excluded["nonconsolidated"] += 1
            continue
        period = str(p.get("end_date", ""))
        iso_date(period)
        require(period <= freeze_date, "FUTURE_FINANCIAL_PERIOD")
        for field in p:
            grouped[(period, field)].append((str(pub), record))
    periods = defaultdict(dict)
    conflicts = []
    for (period, field), versions in grouped.items():
        latest = max(v[0] for v in versions)
        same = [r for pub, r in versions if pub == latest]
        # Ignore response metadata in arithmetic conflict checks.
        if field in ("update_flag", "report_type", "ann_date", "f_ann_date"):
            continue
        values = {str(r["payload"][field]) for r in same}
        comparable = set()
        for value in values:
            try:
                numeric = Decimal(value)
                require(numeric.is_finite(), "SOURCE_NONFINITE_VALUE")
                comparable.add(numeric)
            except InvalidOperation:
                comparable.add(value)
        if len(comparable) != 1:
            conflicts.append({"period": period, "field": field,
                              "row_ids": [r["row_id"] for r in same], "values": sorted(values)})
            continue
        source = min(same, key=lambda r: (r["retrieved_at"], r["row_id"]))
        if source["payload"][field] is None:
            # An explicit newer null is not permission to backfill an older
            # value silently. Omitted columns from a narrow query are distinct.
            continue
        periods[period][field] = {"value": str(source["payload"][field]),
                                 "published_date": latest,
                                 "observed_at": source["retrieved_at"],
                                 "row_id": source["row_id"], "source_hash": source["source_hash"],
                                 "independent_sources_verified": False}
    return {"periods": dict(periods), "conflicts": conflicts, "excluded": excluded,
            "mode": "HISTORICAL_DISCLOSURE_RECONSTRUCTION"}


def financial_coverage(ledgers, symbol, freeze_date, listing_date):
    tables = {api: selected_financial(read_rows(ledgers, api, symbol), freeze_date)
              for api in ("income", "cashflow", "fina_indicator", "balancesheet")}
    annual = [p for p in tables["income"]["periods"] if p.endswith("1231")]
    anchor = max(annual) if annual else None
    observations, missing = {}, []
    if anchor:
        year = int(anchor[:4])
        for metric, (api, field, unit) in METRICS.items():
            count = 10 if metric in ("roe_pct", "revenue_cny", "net_profit_total_cny") else 1 if metric in ("ebit_cny", "total_profit_cny", "interest_expense_cny") else 5
            start = max(iso_date(listing_date).year, year - count + 1)
            items = {}
            for y in range(start, year + 1):
                found = tables[api]["periods"].get(f"{y}1231", {}).get(field)
                if found is None:
                    if metric != "ebit_cny":  # Retained raw diagnostic field, not the active EBIT basis.
                        missing.append({"metric": metric, "api": api, "field": field, "period": f"{y}1231"})
                else:
                    items[str(y)] = {**found, "unit": unit}
            observations[metric] = items
    else:
        missing.append({"metric": "annual_anchor", "api": "income", "field": "end_date", "period": None})
    return {"symbol": symbol, "freeze_date": freeze_date, "listing_date": listing_date,
            "annual_anchor": anchor, "observations": observations, "missing": missing,
            "source_tables": tables, "independent_sources_verified": False}


def market_slice(ledgers, symbol, freeze_date, *, start="20200101"):
    """Join only raw daily and adjustment records by exact session date."""
    def by_date(api):
        grouped = defaultdict(list)
        for row in read_rows(ledgers, api, symbol, start=start, end=freeze_date):
            grouped[row["payload"]["trade_date"]].append(row)
        output = {}
        for day, rows in grouped.items():
            needed = ("close", "vol") if api == "daily" else ("adj_factor",)
            for field in needed:
                require(all(r["payload"].get(field) is not None for r in rows), "MARKET_VALUE_MISSING")
                require(len({Decimal(str(r["payload"][field])) for r in rows}) == 1, "MARKET_VINTAGE_CONFLICT")
            output[day] = min(rows, key=lambda r: (r["retrieved_at"],r["row_id"]))
        return output
    daily, adjustments = by_date("daily"), by_date("adj_factor")
    require(bool(daily), "MARKET_SLICE_EMPTY")
    missing = sorted(set(daily) - set(adjustments))
    require(not missing, "ADJUSTMENT_SLICE_INCOMPLETE")
    return [{"trade_date": day, "close": daily[day]["payload"]["close"],
             "vol": daily[day]["payload"]["vol"], "adj_factor": adjustments[day]["payload"]["adj_factor"],
             "source_rows": [daily[day]["row_id"], adjustments[day]["row_id"]]}
            for day in sorted(daily)]


def native_quality(coverage, ledgers):
    """Call the actual fork's seven-rule evaluator, not a copied outside score."""
    import a_share_pit_quality_screen as native
    symbol, freeze_date = coverage["symbol"], coverage["freeze_date"]
    freeze = datetime.fromisoformat(iso_date(freeze_date).isoformat()+"T15:30:00+08:00")
    facts = []
    for metric, annual in coverage["observations"].items():
        for year, item in annual.items():
            value = Decimal(item["value"])
            require(value.is_finite(), "NONFINITE_FINANCIAL_VALUE")
            facts.append({"metric": metric, "report_period": f"{year}-12-31", "revision": 1,
                          "validation_status": "passed", "value_decimal": value,
                          "source_ref_id": item["row_id"]})
    snapshots = []
    for row in read_rows(ledgers, "daily_basic", symbol, end=freeze_date):
        p = row["payload"]
        if p.get("total_share") is None:
            continue
        shares = Decimal(str(p["total_share"])) * 10000
        require(shares.is_finite() and shares > 0, "INVALID_TOTAL_SHARES")
        snapshots.append({"as_of_date_value": iso_date(p["trade_date"]),
                          "total_shares_decimal": shares, "source_ref_id": row["row_id"]})
    by_day = defaultdict(set)
    for row in snapshots:
        by_day[row["as_of_date_value"]].add(row["total_shares_decimal"])
    require(all(len(values)==1 for values in by_day.values()), "SHARE_SNAPSHOT_CONFLICT")
    types = [period["comp_type"]["value"] for period in coverage["source_tables"]["income"]["periods"].values() if "comp_type" in period]
    require(len(set(types)) <= 1, "COMPANY_TYPE_CONFLICT")
    company_type = {"1":"industrial","2":"bank","3":"insurance","4":"other_financial"}.get(types[0] if types else "", "unknown")
    # Raw <=20% dilution needs no neutral-action assumption. If it exceeds
    # 20%, the native tool reports UNKNOWN until an audited action chain exists.
    record = {"symbol":symbol, "name":symbol, "company_type":company_type,
              "listing_date_value":iso_date(coverage["listing_date"]),
              "facts_validated":facts, "share_snapshots_validated":snapshots,
              "actions_validated":[], "share_action_reconciliation_validated":None,
              "required_annual_year":int(coverage["annual_anchor"][:4]) if coverage["annual_anchor"] else None,
              "annual_anchor_complete":coverage["annual_anchor"] is not None,
              "security_master_validated":{"source_ref_id":"neutral-listing-date"},
              "annual_period_anchor_validated":{"source_ref_id":"neutral-income-annual-index",
                  "required_annual_period_at_freeze":coverage["annual_anchor"]}}
    # Preserve the approved fork's existing input basis (its historical neutral
    # export supplied total_profit + fin_exp_int_exp, not provider fina.ebit).
    # Merely downloading another field must not silently replace that formula.
    # Provider EBIT stays in source_tables for investigation, never hidden.
    result = native.evaluate_company(record, freeze_at=freeze,
        history_policy="native_available_listing_history", ebit_basis="profit_plus_disclosed_interest")
    result.update(data_mode="HISTORICAL_DISCLOSURE_RECONSTRUCTION", independent_sources_verified=False,
                  evaluator_sha256=native._file_sha256(Path(native.__file__)),
                  raw_source_rows_sha256=digest(sorted(r["source_ref_id"] for r in facts)))
    return result


def collect_task(task, target_dir, credentials, *, opener=None):
    """Exactly one attempt; even an ambiguous transport error reserves the task."""
    require(set(task) == {"api_name", "params", "fields"}, "COLLECTION_TASK_SHAPE")
    api, params, fields = task["api_name"], task["params"], task["fields"]
    require(api in ALLOWED_APIS and type(params) is dict and type(fields) is list, "COLLECTION_TASK_SHAPE")
    require(all(re.fullmatch(r"[a-zA-Z0-9_]+", str(k)) and type(v) is str for k, v in params.items()), "SOURCE_PARAMS_INVALID")
    require(all(type(f) is str and re.fullmatch(r"[a-zA-Z0-9_]+", f) for f in fields), "SOURCE_FIELDS_INVALID")
    require(not {"token", "api_key", "password"} & set(params), "SECRET_IN_SOURCE_PARAMS")
    origin = credentials.get("ASV3_OFFICIAL_TUSHARE_API_URL") or credentials.get("ASV3_TUSHARE_PIT_API_URL")
    require(origin in ("https://tuaremax.top", "https://api.tushare.pro"), "SOURCE_ENDPOINT_NOT_APPROVED")
    token = credentials.get("ASV3_OFFICIAL_TUSHARE_TOKEN")
    require(bool(token), "SOURCE_CREDENTIAL_MISSING")
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    task_id = digest({"task": task, "origin": origin})
    task_dir = target_dir / task_id
    if task_dir.exists():
        receipt = task_dir / "receipt.json"
        if receipt.exists():
            saved = json.loads(receipt.read_text())
            require(saved["status"] == "COLLECTED", "PRIOR_FAILED_TASK_MANUAL_DECISION_REQUIRED")
            return saved
        raise ContractError("PRIOR_AMBIGUOUS_TASK_MANUAL_DECISION_REQUIRED")
    task_dir.mkdir(mode=0o700)
    _write_new(task_dir / "task.json", {**task, "origin": origin, "token_saved": False})
    started = datetime.now(timezone.utc).isoformat()
    _write_new(task_dir / "attempt.json", {"started_at": started, "attempt": 1, "retry_allowed": False})
    receipt = {"task_id": task_id, "api": api, "status": "PAUSED", "row_count": 0,
               "origin": origin, "source_class": "official_origin" if origin == "https://api.tushare.pro" else "user_attested_official_mirror",
               "independent_of_tushare": False, "error": None}
    try:
        payload = {"api_name": api, "token": token, "params": params, "fields": ",".join(fields)}
        request = urllib.request.Request(origin, data=encoded(payload), method="POST",
                                         headers={"Content-Type": "application/json", "User-Agent": "Berkshire-neutral-source/1"})
        client = opener or urllib.request.build_opener(NoRedirect())
        with client.open(request, timeout=30) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
        retrieved_at = datetime.now(timezone.utc).isoformat()
        _write_new(task_dir / "response.raw", raw)
        require(len(raw) <= 8 * 1024 * 1024, "SOURCE_RESPONSE_TOO_LARGE")
        result = json.loads(raw)
        require(result.get("code") == 0, "PROVIDER_RESPONSE_ERROR")
        body = result.get("data") or {}
        columns, items = body.get("fields"), body.get("items")
        if not isinstance(columns,list) or not isinstance(items,list):
            raise ContractError("SOURCE_RESPONSE_SHAPE")
        require(all(isinstance(c,str) for c in columns) and len(columns)==len(set(columns)), "SOURCE_RESPONSE_SHAPE")
        require(set(fields) <= set(columns), "SOURCE_FIELDS_OMITTED")
        require(len(items) < ALLOWED_APIS[api], "POSSIBLE_SOURCE_ROW_TRUNCATION")
        require(all(type(row) is list and len(row) == len(columns) for row in items), "SOURCE_ROW_SHAPE")
        db = target_dir / "source.sqlite"
        with sqlite3.connect(db) as connection:
            connection.executescript('''CREATE TABLE IF NOT EXISTS source_rows (
                row_id TEXT PRIMARY KEY, api_name TEXT NOT NULL, symbol TEXT NOT NULL,
                record_date TEXT, report_period TEXT, retrieved_at TEXT NOT NULL, payload_json TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS source_rows_api_symbol_date ON source_rows(api_name,symbol,record_date,report_period);''')
            for row in items:
                if not isinstance(row,list):
                    raise ContractError("SOURCE_ROW_SHAPE")
                p = dict(zip(columns, row))
                symbol = str(p.get("ts_code") or p.get("symbol") or p.get("exchange") or "COMMON")
                if params.get("ts_code"):
                    require(symbol == params["ts_code"], "SOURCE_SYMBOL_MISMATCH")
                connection.execute("INSERT OR IGNORE INTO source_rows VALUES (?,?,?,?,?,?,?)",
                                   (digest({"task_id": task_id, "row": p}), api, symbol,
                                    p.get("trade_date") or p.get("cal_date"), p.get("end_date"),
                                    retrieved_at, encoded(p).decode()))
        os.chmod(db, 0o600)
        receipt.update(status="COLLECTED", row_count=len(items), retrieved_at=retrieved_at,
                       content_status="EMPTY_QUERY_RESULT" if not items else "ROWS_RECEIVED_NOT_YET_VERIFIED",
                       response_sha256=hashlib.sha256(raw).hexdigest(), response_bytes=len(raw))
    except Exception as exc:
        # Provider messages / network exception strings may echo secrets. Only
        # controlled codes and class names enter public receipts or stdout.
        receipt["error"] = str(exc) if isinstance(exc, ContractError) else type(exc).__name__
    _write_new(task_dir / "receipt.json", receipt)
    require(receipt["status"] == "COLLECTED", receipt["error"] or "COLLECTION_FAILED")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", type=Path, required=True)
    parser.add_argument("--target-dir", type=Path, required=True)
    parser.add_argument("--credential-file", type=Path, required=True)
    args = parser.parse_args()
    tasks = json.loads(args.tasks.read_text())
    require(type(tasks) is list and 0 < len(tasks) <= 100, "BOUNDED_COLLECTION_REQUIRED")
    credentials = load_credentials(args.credential_file, ("ASV3_OFFICIAL_TUSHARE_TOKEN", "ASV3_OFFICIAL_TUSHARE_API_URL", "ASV3_TUSHARE_PIT_API_URL"))
    for task in tasks:
        try:
            print(json.dumps(collect_task(task, args.target_dir, credentials), ensure_ascii=False), flush=True)
        except ContractError as exc:
            print(json.dumps({"status": "PAUSED", "error": str(exc), "no_more_dispatch": True}))
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
