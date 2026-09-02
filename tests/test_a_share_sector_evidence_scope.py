# pyright: reportMissingImports=false
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import a_share_sector_evidence_scope as E
import a_share_sector_leadership as S
import a_share_sector_leadership_ablation as A
from a_share_top10_research import ContractError, digest
from test_a_share_sector_leadership_ablation import published_fixture


def load(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def build():
    evidence, context = published_fixture()
    return E.build_evidence_scopes(
        evidence,
        context,
        load(S.POLICY_PATH),
        load(A.POLICY_PATH),
        load(E.POLICY_PATH),
    )


def by_arm(result):
    return {arm["arm_id"]: arm for arm in result["arms"]}


def test_policy_freezes_evidence_not_veto_semantics_and_arm_order():
    policy = E.validate_policy(load(E.POLICY_PATH))
    assert tuple(policy["arm_order"]) == E.ARM_ORDER
    assert policy["active_scope_arm"] == "L0_ALL_CURRENT_SMD"
    assert policy["semantics"]["sector_state_is_evidence_only"] is True
    assert policy["scope"]["automatic_truncation"] is False


def test_active_scope_is_exact_union_of_unique_s_m_d_leaders():
    result = build()
    arms = by_arm(result)
    union = set(arms["S0_STRUCTURAL_ONLY"]["research_symbols"])
    union |= set(arms["M0_MARKET_RELATIVE_ONLY"]["research_symbols"])
    union |= set(arms["D0_DEFENSIVE_ONLY"]["research_symbols"])
    assert set(arms["L0_ALL_CURRENT_SMD"]["research_symbols"]) == union
    assert result["active_research_symbols"] == arms["L0_ALL_CURRENT_SMD"]["research_symbols"]


def test_sector_state_does_not_delete_a_labeled_active_company():
    active = by_arm(build())["L0_ALL_CURRENT_SMD"]
    labeled = [row for row in active["companies"] if row["leader_labels"]]
    assert labeled
    assert all(row["research_disposition"] == "RESEARCH" for row in labeled)
    assert {row["sector_state"] for row in labeled}


def test_historical_hard_gate_is_preserved_as_subset_control():
    result = build()
    arms = by_arm(result)
    hard = set(arms["G0_HISTORICAL_HARD_GATE"]["research_symbols"])
    active = set(arms["L0_ALL_CURRENT_SMD"]["research_symbols"])
    assert hard <= active
    assert arms["G0_HISTORICAL_HARD_GATE"]["role"] == "HISTORICAL_POLICY_CONTROL"


def test_scope_never_ranks_or_loads_returns_or_calls_models():
    result = build()
    assert result["rank"] is None
    assert result["predicted_return"] is None
    assert result["returns_loaded"] is False
    assert result["model_calls_made"] == result["agent_calls_made"] == 0
    assert result["formal_purchase_enabled"] is False


def test_future_price_still_stops_before_any_scope_is_built():
    evidence, context = published_fixture()
    future = deepcopy(context["universe_bars"]["S1A"][-1])
    future["trade_date"] = "20990101"
    context["universe_bars"]["S1A"].append(future)
    with pytest.raises(ContractError, match="FUTURE_BAR"):
        E.build_evidence_scopes(
            evidence,
            context,
            load(S.POLICY_PATH),
            load(A.POLICY_PATH),
            load(E.POLICY_PATH),
        )


def test_pit_adapter_accepts_median_member_proxy_without_running_r4():
    evidence, context = published_fixture()
    context["sector_price_method"] = "MEDIAN_MEMBER_PROXY"
    context["industry_bars"] = {}
    sector = S.build_sector_leadership(evidence, context, load(S.POLICY_PATH))
    result = E.build_pit_evidence_scopes(evidence, sector, load(E.POLICY_PATH))
    arms = by_arm(result)
    expected = {
        row["symbol"]
        for row in sector["companies"]
        if row["leader_labels"]
    }
    assert set(arms["L0_ALL_CURRENT_SMD"]["research_symbols"]) == expected
    assert arms["L1_ALL_SINGLE_TREND_SRD"]["research_symbols"] == []
    assert result["source_mode"] == "DIRECT_FROM_VERIFIED_PIT_SECTOR_MAP"
    assert result["prior_ablation_output_sha256"] is None
    assert result["returns_loaded"] is False
    assert result["model_calls_made"] == result["agent_calls_made"] == 0


def test_pit_adapter_rejects_future_classification_availability():
    evidence, context = published_fixture()
    context["sector_price_method"] = "MEDIAN_MEMBER_PROXY"
    context["industry_bars"] = {}
    sector = S.build_sector_leadership(evidence, context, load(S.POLICY_PATH))
    sector["classification"]["published_at"] = "20990101"
    body = deepcopy(sector)
    body.pop("output_sha256")
    sector["output_sha256"] = digest(body)
    with pytest.raises(ContractError, match="CLASSIFICATION_IDENTITY_INVALID"):
        E.build_pit_evidence_scopes(evidence, sector, load(E.POLICY_PATH))
