from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_batched_team_capacity_recover_coverage as C


def _company(company_id):
    return {"company_id": company_id, "analysis": company_id}


def test_compose_keeps_new_ranked_research_and_reuses_only_unranked_scope():
    new = {
        "companies": [_company("C002"), _company("C001")],
        "ranking": [{"company_id": "C002"}, {"company_id": "C001"}],
    }
    source = {
        "companies": [_company("C001"), _company("C002"), _company("C003")],
        "ranking": [],
    }
    result, reused = C._compose(new, source, ["C003", "C002", "C001"])
    assert [row["company_id"] for row in result["companies"]] == ["C003", "C002", "C001"]
    assert result["companies"][1] is new["companies"][0]
    assert result["ranking"] == new["ranking"]
    assert reused == ["C003"]


def test_compose_refuses_to_guess_when_new_company_set_differs_from_ranking():
    new = {"companies": [_company("C001")], "ranking": [{"company_id": "C002"}]}
    source = {"companies": [_company("C001"), _company("C002")], "ranking": []}
    with pytest.raises(C.R.ContractError, match="CAPACITY_RECOVERY_REQUIRES_RANKED_ONLY_COVERAGE"):
        C._compose(new, source, ["C001", "C002"])
