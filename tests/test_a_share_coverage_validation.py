"""Regression checks for new cadence routing and source-only adjudication."""
from copy import deepcopy
from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from a_share_coverage_run import simulate
from a_share_coverage_repair import adjudicate
from a_share_portfolio_io import digest
from test_a_share_ten_session_portfolio import fixture,POLICY,SYMBOL


@pytest.mark.parametrize('cadence,expected_indices',[(10,[0,10,20,30,40]),(20,[0,20,40]),(30,[0,30])])
def test_registered_cadence_and_next_session_execution(cadence,expected_indices):
    original,days=fixture()
    periods=[dict(day=days[i],entries={'K1':[SYMBOL]},industry={SYMBOL:'A'}) for i in [0,10,20,30,40]]
    cfg=dict(start=days[0],end=days[-2],liquidation_day=days[-1],industry_cap=2,rebalance='KEEP_SHARES')
    result=simulate(dict(id='CADENCE_TEST',selection='K1',review_sessions=cadence,retain_rank=20),
        POLICY,original.data,original.signals,{},periods,10,cfg)
    assert [r['day'] for r in result['review_decisions']]==[days[i] for i in expected_indices]
    buys=[o for o in result['orders'] if o['side']=='BUY' and o['filled_qty']]
    assert len(buys)==1 and buys[0]['day']==days[1]
    assert result['daily'][0]['positions']=={}
    assert float(result['daily'][0]['equity'])==100000


def repair_fixture(existing=True):
    kept=dict(ts_code='A',ex_date='20200102',cash_div_tax='.08',stk_div='0',stk_bo_rate='0',stk_co_rate='0')
    zero={**kept,'cash_div_tax':'0'};proof={**kept,'raw_row_sha256':digest(kept),'source_sha256':'old-source'}
    new={**proof,'source_sha256':'new-source'}
    data=dict(securities={'A':dict(dividend=[zero,kept],corporate_action_evidence=[proof] if existing else [])})
    repair=dict(records=[dict(ts_code='A',ex_date='20200102',before_row_sha256s=[digest(zero),digest(kept)],exclude_row_sha256s=[digest(zero)],evidence=new)])
    return data,repair,kept


def test_duplicate_repair_keeps_valid_previous_issuer_proof():
    data,repair,kept=repair_fixture();old=deepcopy(data['securities']['A']['corporate_action_evidence'])
    audit=adjudicate(data,repair)
    assert data['securities']['A']['dividend']==[kept]
    assert data['securities']['A']['corporate_action_evidence']==old
    assert audit[0]['existing_proof_retained'] is True and audit[0]['excluded_original_rows'][0]['cash_div_tax']=='0'


def test_repair_rejects_economic_conflict():
    data,repair,_=repair_fixture();repair['records'][0]['evidence']['cash_div_tax']='.09'
    with pytest.raises(AssertionError,match='ISSUER_CONFLICT'):adjudicate(data,repair)


def test_repair_rejects_changed_original_source():
    data,repair,_=repair_fixture();data['securities']['A']['dividend'][0]['cash_div_tax']='.01'
    with pytest.raises(AssertionError):adjudicate(data,repair)
