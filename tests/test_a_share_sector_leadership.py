from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import a_share_sector_leadership as S
from a_share_top10_research import ContractError


def policy():
    return json.loads((ROOT / S.POLICY_PATH).read_text(encoding="utf-8"))


def sessions(count=320):
    values = []
    current = date(2020, 1, 1)
    while len(values) < count:
        if current.weekday() < 5:
            values.append(current.strftime("%Y%m%d"))
        current += timedelta(days=1)
    return values


def bars(days, down_return, up_return):
    price = 100.0
    output = []
    for index, day in enumerate(days):
        if index:
            price *= 1 + (down_return if index % 2 else up_return)
        output.append({"trade_date": day, "close": price})
    return output


def record(symbol, *, roe, native_status="PASS_STRICT"):
    return {
        "symbol": symbol,
        "name": symbol,
        "native_status": native_status,
        "pillar_states": {
            "profitability_durability": "STRONG",
            "cash_quality": "STRONG",
            "growth_consistency": "STRONG",
            "financial_safety": "STRONG",
        },
        "strong_pillar_count": 4,
        "metrics": {
            "recent_median_roe_pct": str(roe),
            "positive_fcf_ratio": "1",
            "earnings_variability": "0.1",
        },
    }


def fixture():
    days = sessions()
    benchmark = bars(days, -0.01, 0.012)
    universe = {
        "S1A": bars(days, -0.002, 0.018),
        "S1B": bars(days, -0.006, 0.014),
        "S1C": bars(days, -0.008, 0.013),
        "S2A": bars(days, -0.002, -0.001),
        "S2B": bars(days, -0.020, 0.003),
        "S2C": bars(days, -0.018, 0.002),
    }
    industry = {
        symbol: {
            "industry_code": "10" if symbol.startswith("S1") else "20",
            "industry_name": "强行业" if symbol.startswith("S1") else "弱行业",
        }
        for symbol in universe
    }
    context = {
        "schema_version": S.CONTEXT_SCHEMA,
        "freeze_date": days[-1],
        "classification": {
            "scheme": "CSRC_COARSE_DIAGNOSTIC",
            "level": "L1",
            "snapshot_available_from": days[-20],
            "published_at": days[-20],
            "source_hash": "a" * 64,
            "point_in_time": True,
        },
        "sector_price_method": "MEDIAN_MEMBER_PROXY",
        "industry_by_symbol": industry,
        "benchmark_bars": benchmark,
        "universe_bars": universe,
        "industry_bars": {},
    }
    evidence = {
        "freeze_at": f"{days[-1][:4]}-{days[-1][4:6]}-{days[-1][6:]}T15:30:00+08:00",
        "records": [
            record("S1A", roe=25), record("S1B", roe=18), record("S1C", roe=15),
            record("S2A", roe=24), record("S2B", roe=16), record("S2C", roe=14),
        ],
    }
    return evidence, context


def test_policy_a_prefers_strong_sector_and_only_observes_weak_defensive_leader():
    evidence, context = fixture()
    result = S.build_sector_leadership(evidence, context, policy())
    sectors = {row["industry_code"]: row for row in result["sectors"]}
    companies = {row["symbol"]: row for row in result["companies"]}

    assert result["market"]["regime"] == "RISK_ON"
    assert sectors["10"]["state"] == "STRONG"
    assert sectors["20"]["state"] == "WEAK"
    assert "S1A" in result["research_symbols"]
    assert "S2A" in result["observation_symbols"]
    assert companies["S2A"]["research_disposition"] == "OBSERVE_WEAK_SECTOR_LEADER"
    assert companies["S2A"]["moat_verification"] == "REQUIRED_FROM_INDUSTRY_RESEARCHER"
    assert result["rank"] is None and result["predicted_return"] is None
    assert result["returns_loaded"] is False and result["model_calls_made"] == 0
    assert not any("score" in key.lower() for row in result["companies"] for key in row)
    assert result["formal_data_ready"] is False


def test_factor_and_macd_are_annotations_not_selection_gates():
    evidence, context = fixture()
    result = S.build_sector_leadership(evidence, context, policy())
    row = next(item for item in result["companies"] if item["symbol"] == "S1A")
    assert row["factor_confirmation"]["status"] == "SUPPORT"
    assert row["macd"]["status"] in ("SUPPORT", "CONFLICT")
    assert row["research_disposition"] == "RESEARCH"
    assert result["factor_confirmation_is_not_validated_alpha"] is True


def test_unclassified_native_price_does_not_bias_classified_market_breadth():
    evidence, context = fixture()
    days = [row["trade_date"] for row in context["benchmark_bars"]]
    evidence["records"].append(record("U1", roe=20))
    context["universe_bars"]["U1"] = bars(days, -0.04, -0.03)

    result = S.build_sector_leadership(evidence, context, policy())

    assert result["market"]["breadth_covered_count"] == 6
    assert result["coverage"]["industry_classified_count"] == 6
    assert result["coverage"]["current_price_covered_count"] == 7
    assert result["coverage"]["return120_history_covered_count"] == 7
    assert result["coverage"]["drawdown252_history_covered_count"] == 7
    company = next(row for row in result["companies"] if row["symbol"] == "U1")
    assert company["research_disposition"] == "DEFER_DATA_GAP"


def test_future_bar_is_rejected():
    evidence, context = fixture()
    future = deepcopy(context["universe_bars"]["S1A"][-1])
    future["trade_date"] = "20990101"
    context["universe_bars"]["S1A"].append(future)
    with pytest.raises(ContractError, match="FUTURE_BAR"):
        S.build_sector_leadership(evidence, context, policy())


def test_retrospective_effective_membership_is_diagnostic_not_formal_pit():
    evidence, context = fixture()
    context["classification"].update(
        scheme="SW2021_L1",
        snapshot_available_from="20260901",
        published_at="20260901",
        point_in_time=False,
    )
    result = S.build_sector_leadership(evidence, context, policy())
    assert result["classification"]["point_in_time"] is False
    assert result["formal_data_ready"] is False
    assert result["ready_for_paid_agents"] is False


def test_claimed_pit_snapshot_published_after_freeze_is_rejected():
    evidence, context = fixture()
    context["classification"].update(
        snapshot_available_from="20260901",
        published_at="20260901",
        point_in_time=True,
    )
    with pytest.raises(ContractError, match="FUTURE_SNAPSHOT"):
        S.build_sector_leadership(evidence, context, policy())


def test_scope_over_cap_is_preserved_for_review_not_silently_truncated():
    evidence, context = fixture()
    days = [row["trade_date"] for row in context["benchmark_bars"]]
    evidence["records"] = []
    context["industry_by_symbol"] = {}
    context["universe_bars"] = {}
    for index in range(31):
        symbol = f"X{index:02d}"
        code = f"{index:02d}"
        evidence["records"].append(record(symbol, roe=30 - index / 10))
        context["industry_by_symbol"][symbol] = {
            "industry_code": code,
            "industry_name": code,
        }
        context["universe_bars"][symbol] = bars(days, -0.002, 0.018)
    result = S.build_sector_leadership(evidence, context, policy())
    assert len(result["research_symbols"]) == 31
    assert result["research_scope_status"] == "REQUIRES_CAPACITY_REVIEW_NO_AUTOMATIC_TRUNCATION"
    assert result["ready_for_paid_agents"] is False
