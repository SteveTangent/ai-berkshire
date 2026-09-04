# pyright: reportMissingImports=false
from datetime import date, timedelta
import json
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import a_share_champion_learning_reconstruction as C
from a_share_top10_research import ContractError


def _json(path: str):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def _sessions(count: int = 321) -> list[str]:
    output: list[str] = []
    current = date(2019, 1, 2)
    while len(output) < count:
        if current.weekday() < 5:
            output.append(current.strftime("%Y%m%d"))
        current += timedelta(days=1)
    return output


def _fixture():
    sessions = _sessions()
    symbols = [f"00000{index}.SZ" for index in range(1, 7)]
    stock = {}
    for number, symbol in enumerate(symbols, start=1):
        close = 9.0 + number
        rows = []
        for index, day in enumerate(sessions):
            opening = close
            wave = (0.0020 if index % 6 else -0.0010) + number * 0.00008
            if index >= len(sessions) - 20:
                wave *= 0.35
            close = opening * (1.0 + wave)
            amount = 1_000_000.0 + number * 20_000.0
            if index >= len(sessions) - 5:
                amount *= 0.75
            rows.append(
                {
                    "trade_date": day,
                    "open": opening,
                    "high": max(opening, close) * 1.003,
                    "low": min(opening, close) * 0.997,
                    "close": close,
                    "amount_cny": amount,
                }
            )
        stock[symbol] = rows
    benchmark = [
        {"trade_date": day, "close": 1000.0 + index * 0.5}
        for index, day in enumerate(sessions)
    ]
    industry = {
        symbol: {
            "industry_code": "10" if index < 3 else "20",
            "industry_name": "测试行业",
        }
        for index, symbol in enumerate(symbols)
    }
    return sessions[-1], symbols, benchmark, stock, industry


def _build(stock_override=None):
    day, symbols, benchmark, stock, industry = _fixture()
    if stock_override is not None:
        stock = stock_override(stock, symbols)
    return C.build_champion_learning_reconstruction(
        freeze_date=day,
        n0_symbols=symbols,
        p3_symbols=symbols[:3],
        industry_by_symbol=industry,
        benchmark_bars=benchmark,
        stock_bars=stock,
        policy=_json(C.POLICY_PATH),
    )


def test_three_arms_are_deterministic_natural_and_zero_agent():
    first = _build()
    second = _build()
    assert first == second
    assert [arm["arm_id"] for arm in first["arms"]] == list(C.ARM_ORDER)
    assert first["outcomes_loaded"] is False
    assert first["model_calls_made"] == first["agent_calls_made"] == 0
    for arm in first["arms"]:
        ranked = [row["symbol"] for row in arm["ranking"]]
        assert arm["eligible_count"] == 6
        assert arm["p3_capacity_ranked_count"] == 3
        assert arm["p3_capacity_ranked_symbols"] == ranked[:3]
        assert set(arm["natural_signal_symbols"]) <= set(ranked)
        assert arm["natural_signal_count"] <= arm["eligible_count"]


def test_arm_specific_history_does_not_impute_or_force_fill():
    def shorten(stock, symbols):
        for symbol in symbols:
            stock[symbol] = stock[symbol][-200:]
        return stock

    result = _build(shorten)
    by_id = {arm["arm_id"]: arm for arm in result["arms"]}
    assert by_id[C.M1_ARM]["eligible_count"] == 0
    assert by_id[C.M1_ARM]["p3_capacity_ranked_count"] == 0
    assert by_id[C.A1_ARM]["eligible_count"] == 6
    assert by_id[C.O1_ARM]["eligible_count"] == 6
    assert result["coverage_by_arm"][C.M1_ARM]["excluded_by_reason"] == {
        "INSUFFICIENT_253_SESSION_PRICE_OR_AMOUNT_HISTORY": 6
    }


def test_future_bar_is_rejected_before_any_ranking():
    def add_future(stock, symbols):
        last = dict(stock[symbols[0]][-1])
        last["trade_date"] = "20990101"
        stock[symbols[0]].append(last)
        return stock

    with pytest.raises(ContractError, match="FUTURE_OR_INVALID_BAR"):
        _build(add_future)


def test_market_regime_is_annotation_not_gate():
    result = _build()
    assert result["market_regime"] in {"RISK_ON", "MIXED", "RISK_OFF"}
    assert result["market_regime_used_as_gate"] is False
