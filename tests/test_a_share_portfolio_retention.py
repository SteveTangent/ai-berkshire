import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from a_share_portfolio_retention import targets_for


def test_keeps_existing_top20_and_admits_only_top10():
    ranking=[f'S{i}' for i in range(20)]
    held=['S0','S12','S19','OUT']
    selected=targets_for(held,ranking[:10],ranking)
    assert selected==['S0','S12','S19',*ranking[1:8]]
    assert 'OUT' not in selected and len(selected)==10
    assert all(s in held or s in ranking[:10] for s in selected)


def test_no_forced_replacement_when_ten_existing_names_remain_top20():
    ranking=[f'S{i}' for i in range(20)]
    assert targets_for(ranking[10:],ranking[:10],ranking)==ranking[10:]


def test_first_review_is_original_top10():
    ranking=[f'S{i}' for i in range(20)]
    assert targets_for([],ranking[:10],ranking)==ranking[:10]
