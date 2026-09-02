from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import a_share_sector_leadership as S
import a_share_sector_leadership_ablation as A
from a_share_top10_research import ContractError
from test_a_share_sector_leadership import bars, fixture


def baseline_policy():
    return json.loads((ROOT / S.POLICY_PATH).read_text(encoding="utf-8"))


def ablation_policy():
    return json.loads((ROOT / A.POLICY_PATH).read_text(encoding="utf-8"))


def published_fixture():
    evidence, context = fixture()
    days = [row["trade_date"] for row in context["benchmark_bars"]]
    context["sector_price_method"] = "PUBLISHED_INDUSTRY_INDEX"
    context["industry_bars"] = {
        "10": bars(days, -0.004, 0.012),
        "20": bars(days, -0.012, 0.001),
    }
    context["universe_bars"]["S1A"] = bars(days, -0.004, 0.016)
    context["universe_bars"]["S1B"] = bars(days, -0.010, 0.021)
    context["universe_bars"]["S1C"] = bars(days, -0.003, 0.015)
    return evidence, context


def by_arm(result):
    return {arm["arm_id"]: arm for arm in result["arms"]}


def test_policy_has_exact_six_arm_order_and_one_primary_candidate():
    policy = A.validate_policy(ablation_policy())
    assert tuple(arm["arm_id"] for arm in policy["arms"]) == A.ARM_ORDER
    assert sum(arm["role"] == "PRESPECIFIED_PRIMARY_CANDIDATE" for arm in policy["arms"]) == 1


def test_r0_is_identical_to_frozen_policy_a_scope():
    evidence, context = published_fixture()
    result = A.build_six_arm_ablation(
        evidence, context, baseline_policy(), ablation_policy()
    )
    r0 = result["arms"][0]
    assert r0["research_symbols"] == result["baseline"]["research_symbols"]
    assert r0["observation_symbols"] == result["baseline"]["observation_symbols"]
    assert result["returns_loaded"] is False
    assert result["model_calls_made"] == 0


def test_ablation_admission_changes_do_not_delete_auditable_baseline_labels():
    evidence, context = published_fixture()
    arms = by_arm(
        A.build_six_arm_ablation(
            evidence, context, baseline_policy(), ablation_policy()
        )
    )
    r2_rows = {row["symbol"]: row for row in arms["R2_NO_MARKET_RELATIVE_ADMISSION"]["companies"]}
    current_market = next(
        row
        for row in r2_rows.values()
        if "MARKET_RELATIVE_LEADER" in row["baseline_leader_labels"]
    )
    assert "MARKET_RELATIVE_LEADER" in current_market["baseline_leader_labels"]
    assert "MARKET_RELATIVE_LEADER" not in current_market["admission_labels"]
    r3 = arms["R3_NO_DEFENSIVE_ADMISSION"]
    assert not r3["observation_symbols"]


def test_relative_trend_replaces_current_market_label_with_one_industry_leader():
    evidence, context = published_fixture()
    result = A.build_six_arm_ablation(
        evidence, context, baseline_policy(), ablation_policy()
    )
    arms = by_arm(result)
    r4 = arms["R4_SINGLE_RELATIVE_TREND"]
    trend_rows = [
        row
        for row in r4["companies"]
        if A.RELATIVE_LABEL in row["arm_leader_labels"]
    ]
    assert len({row["industry_code"] for row in trend_rows}) == len(trend_rows)
    assert all(row["relative_trend_evidence"]["positive_direction"] for row in trend_rows)
    assert all(
        "MARKET_RELATIVE_LEADER" not in row["arm_leader_labels"]
        for row in r4["companies"]
    )


def test_r5_structural_cannot_admit_strong_company_alone_but_weak_observation_survives():
    evidence, context = published_fixture()
    arms = by_arm(
        A.build_six_arm_ablation(
            evidence, context, baseline_policy(), ablation_policy()
        )
    )
    r5 = arms["R5_MINIMAL_REVISED"]
    rows = {row["symbol"]: row for row in r5["companies"]}
    for row in rows.values():
        if (
            row["sector_state"] == "STRONG"
            and row["arm_leader_labels"] == ["STRUCTURAL_FINANCIAL_CANDIDATE"]
        ):
            assert row["research_disposition"] == "NOT_SELECTED"
    assert all(
        "DEFENSIVE_LEADER" not in row["admission_labels"]
        for row in rows.values()
        if row["research_disposition"] == "RESEARCH"
    )


def test_future_bar_remains_blocked_before_any_arm_is_built():
    evidence, context = published_fixture()
    future = deepcopy(context["universe_bars"]["S1A"][-1])
    future["trade_date"] = "20990101"
    context["universe_bars"]["S1A"].append(future)
    with pytest.raises(ContractError, match="FUTURE_BAR"):
        A.build_six_arm_ablation(
            evidence, context, baseline_policy(), ablation_policy()
        )
