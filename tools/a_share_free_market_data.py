#!/usr/bin/env python3
"""Free, dual-source A-share daily-bar collection and comparison helpers.

This module is deliberately market-data only.  It does not select or rank
companies, call a model, read ASV3 strategy state, or emit a trading action.
BaoStock is the fixed primary source and AKShare's Tencent adapter is the fixed
independent comparison source.  Callers must freeze the company list first.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping


class FreeMarketDataError(ValueError):
    """A source response or immutable snapshot failed its contract."""


def require(condition: Any, message: str) -> None:
    if not condition:
        raise FreeMarketDataError(message)


def canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def number(value: Any, label: str, *, positive: bool = False) -> Decimal:
    require(value not in (None, "") and not isinstance(value, bool), f"missing {label}")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise FreeMarketDataError(f"invalid {label}") from exc
    require(parsed.is_finite() and (not positive or parsed > 0), f"invalid {label}")
    return parsed


def market_symbol(ts_code: str) -> str:
    """Convert Tushare-style symbols to the provider market prefix form."""
    require(
        isinstance(ts_code, str)
        and len(ts_code) == 9
        and ts_code[6] == "."
        and ts_code[:6].isdigit()
        and ts_code[7:] in {"SH", "SZ"},
        f"unsupported A-share symbol: {ts_code}",
    )
    return f"{ts_code[7:].lower()}{ts_code[:6]}"


def baostock_code(ts_code: str) -> str:
    symbol = market_symbol(ts_code)
    return f"{symbol[:2]}.{symbol[2:]}"


def _day(value: Any) -> str:
    text = str(value)[:10].replace("-", "")
    require(len(text) == 8 and text.isdigit(), f"invalid trade date: {value}")
    return text


def normalize_baostock(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for row in rows:
        day = _day(row.get("date"))
        normalized = {
            "trade_date": day,
            "open": row.get("open"),
            "high": row.get("high"),
            "low": row.get("low"),
            "close": row.get("close"),
            "pre_close": row.get("preclose"),
            "volume": row.get("volume"),
            "amount": row.get("amount"),
            "trade_status": row.get("tradestatus"),
            "is_st": row.get("isST"),
        }
        result.append(normalized)
    result.sort(key=lambda item: item["trade_date"])
    require(
        len({row["trade_date"] for row in result}) == len(result),
        "duplicate BaoStock trade date",
    )
    return result


def normalize_tencent(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for row in rows:
        result.append(
            {
                "trade_date": _day(row.get("date")),
                "open": row.get("open"),
                "high": row.get("high"),
                "low": row.get("low"),
                "close": row.get("close"),
                "volume": row.get("volume", row.get("amount")),
                "amount": row.get("amount"),
            }
        )
    result.sort(key=lambda item: item["trade_date"])
    require(
        len({row["trade_date"] for row in result}) == len(result),
        "duplicate Tencent trade date",
    )
    return result


def indexed(rows: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    sequence = list(rows)
    result = {str(row["trade_date"]): row for row in sequence}
    require(len(result) == len(sequence), "duplicate indexed trade date")
    return result


def open_return(rows: Iterable[Mapping[str, Any]], entry: str, exit_day: str) -> Decimal:
    by_day = indexed(rows)
    require(entry in by_day and exit_day in by_day, f"adjusted open missing: {entry}/{exit_day}")
    start = number(by_day[entry].get("open"), f"{entry}.open", positive=True)
    end = number(by_day[exit_day].get("open"), f"{exit_day}.open", positive=True)
    return end / start - Decimal(1)


def compare_raw_stock(
    primary_rows: Iterable[Mapping[str, Any]],
    secondary_rows: Iterable[Mapping[str, Any]],
    sessions: Iterable[str],
    *,
    price_tolerance: Decimal,
    volume_relative_tolerance: Decimal,
    volume_absolute_tolerance: Decimal,
    amount_relative_tolerance: Decimal,
    amount_absolute_tolerance: Decimal,
) -> dict[str, Any]:
    primary, secondary = indexed(primary_rows), indexed(secondary_rows)
    session_list = list(sessions)
    missing_traded: list[str] = []
    price_mismatches: list[dict[str, str]] = []
    volume_mismatches: list[dict[str, str]] = []
    amount_mismatches: list[dict[str, str]] = []
    compared = 0
    suspended = 0

    volume_pairs = [
        (
            number(primary[day].get("volume"), f"{day}.volume"),
            number(secondary[day].get("volume"), f"{day}.volume"),
        )
        for day in session_list
        if day in primary
        and day in secondary
        and str(primary[day].get("trade_status")) == "1"
    ]
    require(bool(volume_pairs), "no common traded volume observations")

    def volume_error(multiplier: Decimal) -> Decimal:
        return sum(
            abs(left - right * multiplier) / max(abs(left), abs(right * multiplier), Decimal(1))
            for left, right in volume_pairs
        ) / Decimal(len(volume_pairs))

    # Tencent stock history exposes volume in shares for most symbols but in
    # lots for some Shenzhen symbols.  Infer only this documented unit scale;
    # do not fit an arbitrary multiplier or relax the economic tolerance.
    volume_multiplier = min((Decimal(1), Decimal(100)), key=lambda value: (volume_error(value), value))

    def too_far(left: Decimal, right: Decimal, relative: Decimal, absolute: Decimal) -> bool:
        difference = abs(left - right)
        denominator = max(abs(left), abs(right), Decimal(1))
        return difference > absolute and difference / denominator > relative

    for day in session_list:
        left = primary.get(day)
        if left is None:
            missing_traded.append(day)
            continue
        if str(left.get("trade_status")) != "1":
            suspended += 1
            continue
        right = secondary.get(day)
        if right is None:
            missing_traded.append(day)
            continue
        compared += 1
        for field in ("open", "high", "low", "close"):
            left_value = number(left.get(field), f"{day}.{field}")
            right_value = number(right.get(field), f"{day}.{field}")
            difference = abs(left_value - right_value)
            if difference > price_tolerance:
                price_mismatches.append(
                    {"trade_date": day, "field": field, "absolute_difference": str(difference)}
                )
        left_volume = number(left.get("volume"), f"{day}.volume")
        right_volume = number(right.get("volume"), f"{day}.volume") * volume_multiplier
        if too_far(left_volume, right_volume, volume_relative_tolerance, volume_absolute_tolerance):
            volume_mismatches.append(
                {"trade_date": day, "absolute_difference": str(abs(left_volume - right_volume))}
            )
        left_amount = number(left.get("amount"), f"{day}.amount")
        right_amount = number(right.get("amount"), f"{day}.amount")
        if too_far(left_amount, right_amount, amount_relative_tolerance, amount_absolute_tolerance):
            amount_mismatches.append(
                {"trade_date": day, "absolute_difference": str(abs(left_amount - right_amount))}
            )
    passed = not (missing_traded or price_mismatches or volume_mismatches or amount_mismatches)
    return {
        "status": "PASSED" if passed else "FAILED",
        "requested_sessions": len(session_list),
        "compared_traded_sessions": compared,
        "primary_suspended_sessions": suspended,
        "secondary_volume_unit_multiplier": str(volume_multiplier),
        "missing_traded_dates": missing_traded,
        "price_mismatches": price_mismatches,
        "volume_mismatches": volume_mismatches,
        "amount_mismatches": amount_mismatches,
    }


def compare_raw_index(
    primary_rows: Iterable[Mapping[str, Any]],
    secondary_rows: Iterable[Mapping[str, Any]],
    sessions: Iterable[str],
    *,
    price_tolerance: Decimal,
) -> dict[str, Any]:
    primary, secondary = indexed(primary_rows), indexed(secondary_rows)
    missing: list[str] = []
    mismatches: list[dict[str, str]] = []
    session_list = list(sessions)
    for day in session_list:
        if day not in primary or day not in secondary:
            missing.append(day)
            continue
        for field in ("open", "high", "low", "close"):
            difference = abs(
                number(primary[day].get(field), f"{day}.{field}")
                - number(secondary[day].get(field), f"{day}.{field}")
            )
            if difference > price_tolerance:
                mismatches.append(
                    {"trade_date": day, "field": field, "absolute_difference": str(difference)}
                )
    passed = not missing and not mismatches
    return {
        "status": "PASSED" if passed else "FAILED",
        "requested_sessions": len(session_list),
        "missing_dates": missing,
        "price_mismatches": mismatches,
        "volume_compared": False,
        "volume_note": "provider index-volume units differ; price fields are the migration gate",
    }


def snapshot_payload(
    *, source_id: str, query: Mapping[str, Any], rows: list[dict[str, Any]], fetched_at: str,
    package_version: str, source_url: str,
) -> dict[str, Any]:
    body = {
        "schema_version": "AshareFreeDailyBarsSnapshot.v1",
        "source_id": source_id,
        "source_url": source_url,
        "package_version": package_version,
        "fetched_at": fetched_at,
        "query": dict(query),
        "rows": rows,
    }
    return {**body, "payload_sha256": canonical_sha256(body)}


def validate_snapshot(value: Any, query: Mapping[str, Any]) -> dict[str, Any]:
    require(isinstance(value, Mapping), "snapshot must be an object")
    body = dict(value)
    digest = body.pop("payload_sha256", None)
    require(
        value.get("schema_version") == "AshareFreeDailyBarsSnapshot.v1"
        and value.get("query") == dict(query)
        and digest == canonical_sha256(body)
        and isinstance(value.get("rows"), list),
        "snapshot identity drift",
    )
    return dict(value)


def write_immutable(path: Path, value: Mapping[str, Any]) -> None:
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        require(existing == value, f"immutable snapshot conflict: {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
