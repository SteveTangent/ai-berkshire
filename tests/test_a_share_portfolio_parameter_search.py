import sys
from pathlib import Path
from decimal import Decimal as D
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from a_share_portfolio_parameter_search import select_targets, SearchAccount, BASE_PARAMETERS
from a_share_portfolio_parameter_analysis import prefix_metrics, family_max_mean_test


def test_general_buffer_has_exact_boundary_and_no_rank_eleven_new_buy():
    ranking=[f'S{i:02}' for i in range(1,41)];industry={s:{'industry_code':s} for s in ranking}
    for limit in (10,15,20,30,40):
        held={ranking[limit-1]:D(100),'EXPIRED':D(100)}
        selected=select_targets(held,ranking,limit,industry,None)
        assert ranking[limit-1] in selected and 'EXPIRED' not in selected and len(selected)==10
        assert all(s in ranking[:10] or s in held for s in selected)
        if limit<40:assert ranking[limit] not in selected


def test_sector_cap_does_not_fill_from_rank_eleven():
    ranking=[f'S{i:02}' for i in range(1,41)];industry={s:{'industry_code':'A' if int(s[1:])<=30 else 'B'} for s in ranking}
    selected=select_targets({'S25':100,'S30':100},ranking,30,industry,2)
    assert selected==['S25','S30']


def account_stub(weight,mode,signal=9):
    a=object.__new__(SearchAccount);a.arm={'trend_exit':False,'entry_filter':False,'sizing':'FULL','reduce':False}
    a.lots=[{'symbol':'OLD','qty':D(1000)}];a.last={'OLD':D(str(weight))*100}
    a.daily=[{'equity':D(100000)}];a.signals={'OLD':{'20200101':{'close':signal}},'NEW':{'20200101':{'close':10}}}
    a.pending={};a.position_basis={'OLD':D(10)}
    return a.review_parameters('20200101',['OLD','NEW'],{**BASE_PARAMETERS,'rebalance':mode})


def test_no_trade_band_is_inclusive_and_applies_only_to_incumbents():
    for weight in (.08,.10,.12):
        weights,_=account_stub(weight,'BAND_2PP');assert 'OLD' not in weights and weights['NEW']==D('.10')
    weights,_=account_stub(.121,'BAND_2PP');assert weights['OLD']==D('.10')


def test_no_loss_topup_keeps_reduction_target_and_marks_buy_prohibition():
    weights,reasons=account_stub(.08,'NO_LOSS_TOPUP',9)
    assert weights['OLD']==D('.10') and reasons['OLD']=='NO_AVERAGE_DOWN'
    assert reasons['NEW']=='TARGET_REVIEW'
    _,reasons=account_stub(.12,'NO_LOSS_TOPUP',11);assert reasons['OLD']=='TARGET_REVIEW'


def test_keep_shares_does_not_adjust_old_target():
    weights,_=account_stub(.20,'KEEP_SHARES');assert list(weights)==['NEW']


def test_training_metrics_do_not_depend_on_future_nav_or_orders():
    base={'daily':[{'day':'20200101','equity':'100','trading_costs_cumulative':'0'},{'day':'20210101','equity':'110','trading_costs_cumulative':'1'}],
          'orders':[{'day':'20200601','notional':'50'}]}
    future={'daily':base['daily']+[{'day':'20220101','equity':'1','trading_costs_cumulative':'99'}],
            'orders':base['orders']+[{'day':'20220101','notional':'99999'}]}
    assert prefix_metrics(base,'20211231')==prefix_metrics(future,'20211231')


def test_no_family_advantage_has_unit_bootstrap_p_value():
    assert family_max_mean_test([[0,0]]*12,3,repetitions=20)['family_p_value']==1


def test_source_reuse_rejects_held_or_entitled_changed_action():
    from a_share_parameter_reuse_verified import unaffected
    change=[{'symbol':'A','record':'20200102','ex':'20200103'}]
    base={'daily':[{'day':'20200101','positions':{'A':'100'}}],
          'actions':[],'final_liquidation':{'nav':{'day':'20200104','positions':{}}}}
    assert unaffected(base,change)
    held={**base,'daily':base['daily']+[{'day':'20200102','positions':{'A':'100'}}]}
    assert not unaffected(held,change)
    entitled={**base,'actions':[{'symbol':'A','ex':'20200103'}]}
    assert not unaffected(entitled,change)


def test_source_reuse_never_allows_a_price_input_change():
    from a_share_parameter_reuse_verified import changed_actions
    import pytest
    a={'payload_sha256':'old','source_lineage':{},'securities':{'A':{'daily':[1],'dividend':[]}}}
    b={'payload_sha256':'new','source_lineage':{},'securities':{'A':{'daily':[2],'dividend':[]}}}
    with pytest.raises(AssertionError):changed_actions(a,b)
