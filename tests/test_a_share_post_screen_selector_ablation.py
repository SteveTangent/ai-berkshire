# pyright: reportMissingImports=false
from datetime import date, timedelta
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import a_share_post_screen_selector_ablation as A


def _json(path: str):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def _sessions(count=321):
    output = []
    current = date(2020, 1, 1)
    while len(output) < count:
        if current.weekday() < 5:
            output.append(current.strftime("%Y%m%d"))
        current += timedelta(days=1)
    return output


def _fixture():
    sessions = _sessions()
    symbols = [f"00000{i}.SZ" for i in range(1, 7)]
    bars = {}
    for number, symbol in enumerate(symbols, start=1):
        price = 10.0 + number
        rows = []
        for index, day in enumerate(sessions):
            price *= 1 + (0.0002 * number) + (0.0005 if index % 7 else -0.0003)
            rows.append({"trade_date": day, "close": price, "amount_cny": 1_000_000 + number * 10_000})
        bars[symbol] = rows
    benchmark = [
        {"trade_date": day, "close": 1000 + index}
        for index, day in enumerate(sessions)
    ]
    industry = {
        symbol: {"industry_code": "10" if index < 3 else "20", "industry_name": "测试"}
        for index, symbol in enumerate(symbols)
    }
    return sessions[-1], symbols, benchmark, bars, industry


def test_six_arms_are_deterministic_and_never_read_outcomes():
    day, symbols, benchmark, bars, industry = _fixture()
    kwargs = {
        "freeze_date": day,
        "n0_symbols": symbols,
        "p3_symbols": symbols[:3],
        "c0_symbols": symbols[3:],
        "industry_by_symbol": industry,
        "benchmark_bars": benchmark,
        "stock_bars": bars,
        "policy": _json(A.POLICY_PATH),
    }
    first = A.build_selector_ablation(**kwargs)
    second = A.build_selector_ablation(**kwargs)
    assert first == second
    assert [arm["arm_id"] for arm in first["arms"]] == list(A.ARM_ORDER)
    assert first["coverage"]["rankable_count"] == len(symbols)
    assert first["outcomes_loaded"] is False
    assert first["agent_calls_made"] == first["model_calls_made"] == 0
    assert all(
        arm["p3_matched_count"] == 3 and arm["top40_count"] <= len(symbols)
        for arm in first["arms"]
    )


def test_future_bars_are_rejected():
    import pytest
    from a_share_top10_research import ContractError

    day, symbols, benchmark, bars, industry = _fixture()
    bars[symbols[0]].append(
        {"trade_date": "20990101", "close": 99.0, "amount_cny": 1_000_000}
    )
    with pytest.raises(ContractError, match="FUTURE_OR_INVALID_BAR"):
        A.build_selector_ablation(
            freeze_date=day,
            n0_symbols=symbols,
            p3_symbols=symbols[:3],
            c0_symbols=symbols[3:],
            industry_by_symbol=industry,
            benchmark_bars=benchmark,
            stock_bars=bars,
            policy=_json(A.POLICY_PATH),
        )


def test_leading_calendar_gaps_are_allowed_when_latest_253_sessions_are_complete():
    day, symbols, benchmark, bars, industry = _fixture()
    for symbol in symbols:
        bars[symbol] = bars[symbol][50:]
    result = A.build_selector_ablation(
        freeze_date=day,
        n0_symbols=symbols,
        p3_symbols=symbols[:3],
        c0_symbols=symbols[3:],
        industry_by_symbol=industry,
        benchmark_bars=benchmark,
        stock_bars=bars,
        policy=_json(A.POLICY_PATH),
    )
    assert result["coverage"]["rankable_count"] == len(symbols)
