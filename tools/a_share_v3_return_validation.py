#!/usr/bin/env python3
"""Combine frozen V3 Berkshire lists and report audited historical returns.

This tool does not select, rerank, call a model, or create orders.  It binds
the four immutable V3 releases, reuses the native execution engine for the
funded Top5, and measures the full ordered Top10 only as an event diagnostic.
"""
from __future__ import annotations

import argparse
import csv
from decimal import Decimal, localcontext
import io
import json
import math
from pathlib import Path
import random
from statistics import median
from typing import Any, Iterable, cast

import a_share_batched_team_public_outcomes as P
import a_share_batched_team_return as B
import a_share_candidate_event_study as E
import a_share_top10_research as R
import a_share_top10_return_test as T


def _read(path: Path) -> dict[str, Any]:
    return R.parse_response(path.read_bytes())


def _save_text(path: Path, value: str) -> None:
    raw = value.encode("utf-8")
    if path.exists():
        R.require(path.read_bytes() == raw, "IMMUTABLE_REPORT_CHANGED")
    else:
        R._write_new(path, raw)


def combine(batch_paths: list[Path], capital_path: Path, destination: Path) -> dict[str, Any]:
    """Create one hash-bound view without changing any constituent day."""
    capital = _read(capital_path)
    T.execution_protocol(capital, 1)
    R.require(len(batch_paths) == 4, "V3_REQUIRES_FOUR_FROZEN_BATCHES")
    values: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    days: list[dict[str, Any]] = []
    for path in batch_paths:
        value = _read(path)
        raw_days = value.get("days")
        R.require(isinstance(raw_days, list) and raw_days, "EMPTY_FROZEN_BATCH")
        batch_days = cast(list[dict[str, Any]], raw_days)
        scoped = {**capital, "freeze_dates": [row["day"] for row in batch_days]}
        B.validate_frozen(value, scoped)
        values.append(value)
        days.extend(batch_days)
        sources.append({
            "path": str(path.relative_to(R.ROOT)),
            "file_sha256": R.file_hash(path),
            "release_sha256": value["release_sha256"],
            "fork_commit": value["identity"]["fork_commit"],
            "freeze_dates": scoped["freeze_dates"],
        })
    first = values[0]
    stable_identity = {key: value for key, value in first["identity"].items()
                       if key != "fork_commit"}
    for value in values[1:]:
        other_stable = {key: item for key, item in value["identity"].items()
                        if key != "fork_commit"}
        R.require(other_stable == stable_identity
                  and value["model_id"] == first["model_id"]
                  and value["architecture_id"] == first["architecture_id"],
                  "V3_BATCH_STABLE_IDENTITY_CHANGED")
    expected = capital["freeze_dates"]
    R.require([row["day"] for row in days] == expected and len(expected) == len(set(expected)),
              "V3_COMBINED_DATE_ORDER_CHANGED")
    combined = {
        "schema": "BerkshireBatchedTop10Freeze.v1",
        "created_at": max(value["created_at"] for value in values),
        "architecture_id": first["architecture_id"],
        "identity": stable_identity,
        "execution_fork_commits": list(dict.fromkeys(
            source["fork_commit"] for source in sources
        )),
        "single_execution_commit": len({source["fork_commit"] for source in sources}) == 1,
        "model_id": first["model_id"],
        "days": days,
        "source_batch_releases": sources,
        "capital_protocol_pending": False,
        "outcome_files_read": False,
        "formal_purchase_enabled": False,
    }
    combined["release_sha256"] = R.digest(combined)
    B.validate_frozen(combined, capital)
    destination.parent.mkdir(parents=True, exist_ok=True)
    B.save(destination, combined)
    return combined


def _quantile(sorted_values: list[float], probability: float) -> float:
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * probability
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return sorted_values[low]
    weight = position - low
    return sorted_values[low] * (1 - weight) + sorted_values[high] * weight


def _block_ci(values: list[float], *, seed: int, repetitions: int, block: int) -> list[float] | None:
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    n = len(values)
    width = min(block, n)
    draws = []
    for _ in range(repetitions):
        sample: list[float] = []
        while len(sample) < n:
            start = rng.randrange(n)
            sample.extend(values[(start + offset) % n] for offset in range(width))
        draws.append(sum(sample[:n]) / n)
    draws.sort()
    return [_quantile(draws, 0.025), _quantile(draws, 0.975)]


def _summary(values: list[float], *, seed: int, bootstrap: dict[str, Any]) -> dict[str, Any]:
    R.require(values and all(math.isfinite(value) for value in values), "INVALID_STATISTIC_INPUT")
    ordered = sorted(values)
    trim = math.floor(len(values) * 0.10)
    trimmed = ordered[trim:len(ordered) - trim] if trim else ordered
    return {
        "count": len(values),
        "mean": sum(values) / len(values),
        "median": median(values),
        "trimmed_mean_10pct": sum(trimmed) / len(trimmed),
        "minimum": ordered[0],
        "maximum": ordered[-1],
        "positive_rate": sum(value > 0 for value in values) / len(values),
        "moving_block_mean_95pct_ci": _block_ci(
            values, seed=seed, repetitions=bootstrap["bootstrap_repetitions"],
            block=bootstrap["moving_block_length_dates"],
        ),
    }


def _top10_events(frozen: dict[str, Any], capital: dict[str, Any], outcomes: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    sessions = outcomes["calendar_sessions"]
    for day in frozen["days"]:
        candidates = [{"symbol": item["symbol"], "name": item["name"], "candidate_rank": item["rank"]}
                      for item in day["ordered_top10"]]
        payload = {
            "periods": [{"as_of": day["day"], "freeze_at": day["freeze_at"],
                         "candidate_output_sha256": day["team_lead_raw_sha256"], "candidates": candidates}],
            "calendar_sessions": sessions,
            "benchmark_daily": outcomes["benchmark_daily"],
            "securities": {item["symbol"]: outcomes["securities"][item["symbol"]] for item in candidates},
        }
        protocol = T.execution_protocol(capital, len(candidates))
        protocol["non_implemented_dividend_policy"] = capital["non_implemented_dividend_policy"]
        B.apply_outcome_evidence_protocol(protocol, payload, capital)
        study = E.run_study(payload, protocol)
        for event in study["events"]:
            rows.append({"date": day["day"], **event})
    return rows


def _event_value(event: dict[str, Any], field: str) -> float:
    value = event.get(field)
    R.require(value is not None, "INCOMPLETE_TOP10_EVENT")
    return float(Decimal(str(value)))


def _analyse(frozen: dict[str, Any], capital: dict[str, Any], funded: dict[str, Any],
             top10_events: list[dict[str, Any]], outcome_sha: str) -> dict[str, Any]:
    R.require(funded.get("status") == "COMPLETE" and not funded.get("blocked_event_reason_counts"),
              "FUNDED_MEASUREMENT_BLOCKED")
    allowed_status = {"COMPLETE", "ENTRY_NOT_EXECUTED_CASH"}
    R.require(all(event.get("status") in allowed_status for event in top10_events), "TOP10_MEASUREMENT_BLOCKED")
    bootstrap = capital["research_list_diagnostic"]
    horizons = capital["measurement_horizons_trading_days"]
    funded_summary, top10_summary, rank_summary, yearly = {}, {}, {}, {}
    for horizon in horizons:
        portfolio_rows = sorted((row for row in funded["rows"] if row["horizon"] == horizon),
                                key=lambda row: row["date"])
        net = [float(Decimal(row["net_return"])) for row in portfolio_rows]
        excess = [float(Decimal(row["net_excess_return"])) for row in portfolio_rows]
        funded_summary[str(horizon)] = {
            "net_return": _summary(net, seed=bootstrap["bootstrap_seed"] + horizon, bootstrap=bootstrap),
            "net_excess_return": _summary(excess, seed=bootstrap["bootstrap_seed"] + 1000 + horizon,
                                           bootstrap=bootstrap),
            "benchmark_mean": sum(float(Decimal(row["benchmark_return"])) for row in portfolio_rows) / len(portfolio_rows),
            "beat_CSI300_rate": sum(value > 0 for value in excess) / len(excess),
            "mean_initial_stock_exposure": sum(float(Decimal(row["initial_stock_exposure"])) for row in portfolio_rows) / len(portfolio_rows),
            "total_costs_cny_across_independent_cohorts": sum(float(Decimal(row["costs_total_cny"])) for row in portfolio_rows),
        }
        events = [event for event in top10_events if event["horizon_sessions"] == horizon]
        by_date: dict[str, list[dict[str, Any]]] = {}
        for event in events:
            by_date.setdefault(event["date"], []).append(event)
        date_net = [sum(_event_value(event, "net_return") for event in values) / len(values)
                    for _, values in sorted(by_date.items())]
        date_excess = [sum(_event_value(event, "net_excess_return") for event in values) / len(values)
                       for _, values in sorted(by_date.items())]
        top10_summary[str(horizon)] = {
            "date_equal_net_return": _summary(date_net, seed=bootstrap["bootstrap_seed"] + 2000 + horizon,
                                                bootstrap=bootstrap),
            "date_equal_net_excess_return": _summary(date_excess, seed=bootstrap["bootstrap_seed"] + 3000 + horizon,
                                                       bootstrap=bootstrap),
            "beat_CSI300_rate": sum(value > 0 for value in date_excess) / len(date_excess),
            "event_count": len(events),
        }
        for rank in range(1, 11):
            values = [_event_value(event, "net_return") for event in events if event["candidate_rank"] == rank]
            rank_summary.setdefault(str(rank), {})[str(horizon)] = {
                "count": len(values), "mean_net_return": sum(values) / len(values) if values else None,
                "median_net_return": median(values) if values else None,
                "positive_rate": sum(value > 0 for value in values) / len(values) if values else None,
            }
        for year in sorted({row["date"][:4] for row in portfolio_rows}):
            subset = [row for row in portfolio_rows if row["date"].startswith(year)]
            yearly.setdefault(year, {})[str(horizon)] = {
                "date_count": len(subset),
                "mean_net_return": sum(float(Decimal(row["net_return"])) for row in subset) / len(subset),
                "mean_benchmark_return": sum(float(Decimal(row["benchmark_return"])) for row in subset) / len(subset),
                "mean_net_excess_return": sum(float(Decimal(row["net_excess_return"])) for row in subset) / len(subset),
            }
    per_date = []
    day_symbols = {row["day"]: [item["symbol"] for item in row["funded_top5"]] for row in frozen["days"]}
    for row in sorted(funded["rows"], key=lambda item: (item["date"], item["horizon"])):
        per_date.append({
            "date": row["date"], "horizon": row["horizon"], "symbols": day_symbols[row["date"]],
            "net_return": float(Decimal(row["net_return"])),
            "benchmark_return": float(Decimal(row["benchmark_return"])),
            "net_excess_return": float(Decimal(row["net_excess_return"])),
            "initial_stock_exposure": float(Decimal(row["initial_stock_exposure"])),
            "costs_cny": float(Decimal(row["costs_total_cny"])),
        })
    event_rows = [{
        "date": event["date"], "horizon": event["horizon_sessions"], "rank": event["candidate_rank"],
        "symbol": event["symbol"], "status": event["status"],
        "net_return": _event_value(event, "net_return"),
        "benchmark_return": _event_value(event, "benchmark_return"),
        "net_excess_return": _event_value(event, "net_excess_return"),
        "costs_cny": float(Decimal(str(event.get("costs_total", "0")))),
    } for event in top10_events]
    return {
        "schema": "BerkshireV3TwentyDateReturnValidation.v1",
        "status": "COMPLETE",
        "architecture_id": frozen["architecture_id"],
        "model_id_used_for_frozen_research": frozen["model_id"],
        "model_calls_in_measurement": 0,
        "freeze_date_count": len(frozen["days"]),
        "research_list_row_count": sum(len(row["ordered_top10"]) for row in frozen["days"]),
        "funded_position_row_count": sum(len(row["funded_top5"]) for row in frozen["days"]),
        "frozen_top10_release_sha256": frozen["release_sha256"],
        "outcome_source_sha256": outcome_sha,
        "funded_top5_independent_cohorts": funded_summary,
        "top10_research_list_event_diagnostic": top10_summary,
        "rank_diagnostic": rank_summary,
        "year_diagnostic": yearly,
        "per_date_funded_rows": per_date,
        "per_security_event_rows": event_rows,
        "benchmark_identity": capital["benchmark"],
        "independent_cohorts_not_continuous_nav": True,
        "statistical_claim": "diagnostic_not_alpha_proof",
        "formal_purchase_enabled": False,
    }


def _csv(rows: Iterable[dict[str, Any]], fields: list[str]) -> str:
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def _percent(value: Any) -> str:
    return "—" if value is None else f"{float(value) * 100:.2f}%"


def _markdown(result: dict[str, Any]) -> str:
    lines = [
        "# Berkshire Agent Top10 V3：20 个历史日期收益验证", "",
        "> 这是冻结名单后的历史诊断，不是连续账户、实盘建议或 Alpha 证明。", "",
        "## 10 万元 Top5 独立组合", "",
        "| 持有期 | 平均净收益 | 中位净收益 | 10%截尾均值 | 沪深300均值 | 平均超额 | 跑赢比例 | 初始仓位 | 总成本 |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for horizon, block in result["funded_top5_independent_cohorts"].items():
        net, excess = block["net_return"], block["net_excess_return"]
        lines.append(
            f"| {horizon}日 | {_percent(net['mean'])} | {_percent(net['median'])} | "
            f"{_percent(net['trimmed_mean_10pct'])} | {_percent(block['benchmark_mean'])} | "
            f"{_percent(excess['mean'])} | {_percent(block['beat_CSI300_rate'])} | "
            f"{_percent(block['mean_initial_stock_exposure'])} | ¥{block['total_costs_cny_across_independent_cohorts']:.2f} |"
        )
    lines += ["", "## Top10 研究名单事件诊断", "",
              "| 持有期 | 日期等权平均净收益 | 中位数 | 10%截尾均值 | 平均超额 | 跑赢比例 | 股票事件数 |",
              "|---:|---:|---:|---:|---:|---:|---:|"]
    for horizon, block in result["top10_research_list_event_diagnostic"].items():
        net, excess = block["date_equal_net_return"], block["date_equal_net_excess_return"]
        lines.append(f"| {horizon}日 | {_percent(net['mean'])} | {_percent(net['median'])} | "
                     f"{_percent(net['trimmed_mean_10pct'])} | {_percent(excess['mean'])} | "
                     f"{_percent(block['beat_CSI300_rate'])} | {block['event_count']} |")
    lines += [
        "", "## 口径与限制", "",
        "- 每个冻结日独立投入 10 万元，负责人排序前 5 名各预留 2 万元；100 股整数手，T+1 开盘买入，持有 30/60/90/120 个交易日后下一交易日开盘卖出。",
        "- 已计佣金、最低佣金、滑点、过户费、印花税、停牌/零成交/一字涨跌停与已实施公司行动；买不成的槽位保留现金，不用第 6 名补位。",
        "- 沪深300为 `000300.SH` 价格指数，不含分红，也不是可交易基金。",
        "- 20 个日期存在窗口重叠；报告同时给出中位数、10% 截尾均值和三日期移动区块 bootstrap，但样本仍不足以证明 Alpha。",
        "- 历史托管模型的预训练知识无法冻结到历史时点，因此 Agent 结果只能作为受限诊断。",
    ]
    return "\n".join(lines) + "\n"


def analyse(run: Path, frozen_path: Path, capital_path: Path) -> dict[str, Any]:
    frozen, capital = _read(frozen_path), _read(capital_path)
    B.validate_frozen(frozen, capital)
    outcomes = P.assemble(run, capital)
    outcome_sha = R.digest(outcomes)
    funded = _read(run / "public-funded-returns.json")
    R.require(funded.get("frozen_top10_release_sha256") == frozen["release_sha256"]
              and funded.get("capital_protocol_file_sha256") == R.file_hash(capital_path)
              and funded.get("outcome_source_sha256") == outcome_sha, "MEASUREMENT_BINDING_CHANGED")
    events = _top10_events(frozen, capital, outcomes)
    result = _analyse(frozen, capital, funded, events, outcome_sha)
    B.save(run / "v3-return-validation.json", result)
    _save_text(run / "v3-per-date-funded.csv", _csv(
        ({**row, "symbols": "|".join(row["symbols"])} for row in result["per_date_funded_rows"]),
        ["date", "horizon", "symbols", "net_return", "benchmark_return", "net_excess_return",
         "initial_stock_exposure", "costs_cny"],
    ))
    _save_text(run / "v3-per-security-events.csv", _csv(
        result["per_security_event_rows"],
        ["date", "horizon", "rank", "symbol", "status", "net_return", "benchmark_return",
         "net_excess_return", "costs_cny"],
    ))
    _save_text(run / "README.md", _markdown(result))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("combine", "analyse"))
    parser.add_argument("--capital-protocol", type=Path, required=True)
    parser.add_argument("--frozen-top10", type=Path, required=True)
    parser.add_argument("--batch", type=Path, action="append", default=[])
    parser.add_argument("--run-root", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "combine":
            result = combine([path.resolve() for path in args.batch], args.capital_protocol.resolve(),
                             args.frozen_top10.resolve())
        else:
            R.require(args.run_root is not None, "RUN_ROOT_REQUIRED")
            result = analyse(args.run_root.resolve(), args.frozen_top10.resolve(),
                             args.capital_protocol.resolve())
        print(json.dumps({key: value for key, value in result.items()
                          if key not in {"days", "per_date_funded_rows", "per_security_event_rows"}},
                         ensure_ascii=False))
        return 0
    except (R.ContractError, E.StudyContractError, FileNotFoundError, ValueError, KeyError) as exc:
        print(json.dumps({"status": "BLOCKED", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
