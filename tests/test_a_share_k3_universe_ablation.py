# pyright: reportMissingImports=false
from datetime import date, timedelta
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import a_share_k3_universe_ablation as A
import a_share_post_screen_selector_ablation as selector


def _json(path: str):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def _fixture():
    sessions = []
    current = date(2020, 1, 1)
    while len(sessions) < 321:
        if current.weekday() < 5:
            sessions.append(current.strftime("%Y%m%d"))
        current += timedelta(days=1)
    symbols = [f"000{i:03d}.SZ" for i in range(1, 13)]
    bars = {}
    for number, symbol in enumerate(symbols, start=1):
        price = 8.0 + number
        rows = []
        for index, day in enumerate(sessions):
            price *= 1 + 0.00015 * number + (0.0004 if index % 9 else -0.0002)
            rows.append(
                {
                    "trade_date": day,
                    "close": price,
                    "amount_cny": 5_000_000 + number * 3_000_000,
                }
            )
        bars[symbol] = rows
    benchmark = [
        {"trade_date": day, "close": 1000 + index}
        for index, day in enumerate(sessions)
    ]
    industry = {
        symbol: {
            "industry_code": "10" if index < 6 else "20",
            "industry_name": "test",
        }
        for index, symbol in enumerate(symbols)
    }
    return sessions[-1], symbols, benchmark, bars, industry


def test_six_universe_arms_are_deterministic_and_outcome_free():
    day, symbols, benchmark, bars, industry = _fixture()
    kwargs = {
        "freeze_date": day,
        "berkshire_symbols": symbols[:6],
        "universe_symbols": symbols,
        "industry_by_symbol": industry,
        "benchmark_bars": benchmark,
        "stock_bars": bars,
        "selector_policy": _json(selector.POLICY_PATH),
        "universe_policy": _json(A.POLICY_PATH),
    }
    first = A.build_universe_ablation(**kwargs)
    second = A.build_universe_ablation(**kwargs)
    assert first == second
    assert [arm["arm_id"] for arm in first["arms"]] == list(A.ARM_ORDER)
    assert first["coverage"]["full_rankable_count"] == len(symbols)
    assert first["coverage"]["berkshire_rankable_count"] == 6
    assert first["outcomes_loaded"] is False
    assert first["agent_calls_made"] == first["model_calls_made"] == 0
    assert all(arm["selected_count"] <= 10 for arm in first["arms"])


def test_berkshire_k3_and_k1_are_identical_to_original_selector_ranking():
    day, symbols, benchmark, bars, industry = _fixture()
    berkshire = symbols[:6]
    selector_policy = _json(selector.POLICY_PATH)
    original = selector.build_selector_ablation(
        freeze_date=day,
        n0_symbols=berkshire,
        p3_symbols=berkshire[:3],
        c0_symbols=berkshire[3:],
        industry_by_symbol=industry,
        benchmark_bars=benchmark,
        stock_bars={symbol: bars[symbol] for symbol in berkshire},
        policy=selector_policy,
    )
    result = A.build_universe_ablation(
        freeze_date=day,
        berkshire_symbols=berkshire,
        universe_symbols=symbols,
        industry_by_symbol=industry,
        benchmark_bars=benchmark,
        stock_bars=bars,
        selector_policy=selector_policy,
        universe_policy=_json(A.POLICY_PATH),
    )
    original_by_id = {arm["arm_id"]: arm for arm in original["arms"]}
    new_by_id = {arm["arm_id"]: arm for arm in result["arms"]}
    assert new_by_id[A.B_K3_ARM]["selected_symbols"] == [
        row["symbol"] for row in original_by_id[selector.K3_ARM]["ranking"][:10]
    ]
    assert new_by_id[A.B_K1_ARM]["selected_symbols"] == [
        row["symbol"] for row in original_by_id[selector.K1_ARM]["ranking"][:10]
    ]


def test_liquidity_sensitivity_only_changes_final_eligibility():
    day, symbols, benchmark, bars, industry = _fixture()
    result = A.build_universe_ablation(
        freeze_date=day,
        berkshire_symbols=symbols[:6],
        universe_symbols=symbols,
        industry_by_symbol=industry,
        benchmark_bars=benchmark,
        stock_bars=bars,
        selector_policy=_json(selector.POLICY_PATH),
        universe_policy=_json(A.POLICY_PATH),
    )
    by_id = {arm["arm_id"]: arm for arm in result["arms"]}
    assert by_id[A.U_K3_ARM]["calibration_scope"] == by_id[A.U_K3_LIQ_ARM][
        "calibration_scope"
    ]
    assert by_id[A.U_K3_LIQ_ARM]["rankable_eligible_count"] < by_id[A.U_K3_ARM][
        "rankable_eligible_count"
    ]
    assert all(
        row["median_amount_20_cny"] >= 20_000_000
        for row in by_id[A.U_K3_LIQ_ARM]["audit_ranking"]
    )
