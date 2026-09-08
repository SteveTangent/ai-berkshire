"""Selection transitions for the separate industry diagnostic, not new base rules."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))

from a_share_portfolio_industry_diagnostic import capped_targets


def test_no_cap_preserves_retention_and_does_not_buy_rank_eleven():
    ranking=[f'S{i:02}' for i in range(1,21)]
    targets=capped_targets({'S15':100,'S23':100},ranking[:10],ranking,{},None)
    assert targets==['S15']+ranking[:9]
    assert 'S11' not in targets and 'S23' not in targets


def test_industry_cap_keeps_existing_positions_first_and_leaves_cash():
    ranking=[f'S{i:02}' for i in range(1,21)]
    industry={s:{'industry_code':'A' if int(s[1:])<=15 else 'B'} for s in ranking}
    # All new Top10 names are industry A; two existing A holdings exhaust its cap.
    assert capped_targets({'S12':100,'S14':100},ranking[:10],ranking,industry,2)==['S12','S14']


def test_industry_cap_exits_worse_ranked_third_incumbent():
    ranking=[f'S{i:02}' for i in range(1,21)]
    industry={s:{'industry_code':'A' if s in ['S11','S12','S13'] else s} for s in ranking}
    selected=capped_targets({'S11':100,'S12':100,'S13':100},ranking[:10],ranking,industry,2)
    assert selected==['S11','S12']+ranking[:8]
    assert 'S13' not in selected
