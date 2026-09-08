import json
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest

FORK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FORK/'tools'))
import a_share_ten_session_portfolio as P

SYMBOL='600001.SH'
POLICY=json.loads((FORK/'config/a_share_ten_session_portfolio_policy.json').read_text())


def fixture(arm=0):
    days=[(date(2024,1,2)+timedelta(days=i)).strftime('%Y%m%d') for i in range(50)]
    daily=[{'ts_code': SYMBOL, 'trade_date': day, 'open':'10','high':'10.1','low':'9.9','close':'10','pre_close':'10','vol':'1000000','adjustment':'raw_unadjusted'} for day in days]
    limits=[{'ts_code':SYMBOL,'trade_date':day,'up_limit':'11','down_limit':'9'} for day in days]
    sec={'daily':daily,'stk_limit':limits,'suspend_d':[],'dividend':[],
         'query_coverage':{api:{'complete_query':True,'start_date':days[0],'end_date':days[-1]} for api in ('daily','stk_limit','suspend_d','dividend')}}
    signals={SYMBOL:{day:{'close':10.,'ema20':9.,'ema10':9.,'entry':True,'exit':False,'reduce':False} for day in days}}
    data={'calendar_sessions':days,'securities':{SYMBOL:sec},'new_share_holding_period_evidence_sha256':'test-only-proof'}
    return P.Account(POLICY,POLICY['arms'][arm],data,signals),days


def action(account, record, ex, pay, ratio='0', listing=None):
    raw={'ts_code':SYMBOL,'record_date':record,'ex_date':ex,'pay_date':pay,'div_listdate':listing,
         'div_proc':'实施','cash_div_tax':'1','stk_div':ratio,'stk_bo_rate':'0','stk_co_rate':ratio}
    account.data['securities'][SYMBOL]['dividend']=[raw]
    account.proofs[SYMBOL]={P.E._canonical_sha256(raw):{'share_premium_capital_reserve_non_taxable':True}}
    account.action_at_record(SYMBOL,raw,record)


class PortfolioTests(unittest.TestCase):
    def test_fee_and_cash_conservation(self):
        a,days=fixture()
        a.trade(SYMBOL,D(100),days[0],'BUY','test')
        self.assertEqual(a.cash,D('98994.49'))
        a.trade(SYMBOL,D(100),days[1],'SELL','test')
        self.assertEqual(a.cash,D('99988.48'))
        self.assertFalse(a.holdings())

    def test_tplusone_buy_cannot_sell_same_day(self):
        a,days=fixture()
        a.trade(SYMBOL,D(100),days[0],'BUY','test')
        self.assertEqual(a.trade(SYMBOL,D(100),days[0],'SELL','test'),0)
        self.assertEqual(a.holdings()[SYMBOL],100)

    def test_no_full_sell_rebuy_for_unchanged_holdings(self):
        a,days=fixture()
        targets=({SYMBOL:D('.1')},{SYMBOL:'TARGET_REVIEW'})
        a.opening(days[0],targets);a.closing(days[0])
        count=len(a.orders)
        a.opening(days[1],targets)
        self.assertEqual(len(a.orders),count)

    def test_limit_down_retains_and_retries_exposure(self):
        a,days=fixture()
        a.trade(SYMBOL,D(100),days[0],'BUY','test');a.closing(days[0])
        row=a.index[SYMBOL]['daily'][days[1]]
        row.update(open='9',low='9',high='9',close='9')
        a.pending[SYMBOL]='EMA20_EXIT'
        a.opening(days[1],None);a.closing(days[1])
        self.assertEqual(a.holdings()[SYMBOL],100)
        self.assertEqual(a.daily[-1]['stock_value'],900)
        a.index[SYMBOL]['daily'][days[2]].update(pre_close='9',open='9.5',low='9.4',high='9.6',close='9.5')
        a.index[SYMBOL]['stk_limit'][days[2]].update(up_limit='9.9',down_limit='8.1')
        a.opening(days[2],None)
        self.assertFalse(a.holdings())

    def test_dividend_receivable_survives_sale_before_payment(self):
        a,days=fixture()
        a.trade(SYMBOL,D(100),days[0],'BUY','test');a.closing(days[0])
        action(a,days[1],days[2],days[4])
        a.settle_calendar(days[2])
        a.index[SYMBOL]['daily'][days[2]].update(open='9',close='9',low='9',high='9.1',pre_close='9')
        a.index[SYMBOL]['stk_limit'][days[2]].update(up_limit='9.9',down_limit='8.1')
        a.trade(SYMBOL,D(100),days[2],'SELL','test')
        self.assertEqual(a.pending_tax(days[2]),0)
        self.assertEqual(a.equity(days[2])[2],100)
        before=a.cash;a.settle_calendar(days[4])
        self.assertEqual(a.cash-before,100)
        self.assertEqual(a.tax_paid,20)

    def test_share_claim_valued_before_listing_and_sellable_on_listing(self):
        a,days=fixture()
        a.trade(SYMBOL,D(100),days[0],'BUY','test');a.closing(days[0])
        action(a,days[1],days[2],days[2],ratio='.4',listing=days[4])
        a.settle_calendar(days[2])
        self.assertEqual(a.holdings()[SYMBOL],140)
        self.assertEqual(a.trade(SYMBOL,D(140),days[2],'SELL','test'),100)
        self.assertEqual(a.holdings()[SYMBOL],40)
        self.assertEqual(a.trade(SYMBOL,D(40),days[4],'SELL','test'),40)

    def test_fifo_tax_uses_original_acquisition_dates(self):
        a,days=fixture()
        a.new_lot(SYMBOL,D(100),'20230101','20230101')
        a.new_lot(SYMBOL,D(100),days[0],days[0]);a.last[SYMBOL]=D(10)
        action(a,days[1],days[2],days[2]);a.settle_calendar(days[2])
        a.trade(SYMBOL,D(150),days[3],'SELL','test')
        self.assertEqual(a.tax_paid,10)
        self.assertEqual(a.pending_tax(days[3]),10)

    def test_unknown_capital_reserve_tax_blocks(self):
        a,days=fixture();a.new_lot(SYMBOL,D(100),days[0],days[0])
        raw={'ts_code':SYMBOL,'record_date':days[1],'ex_date':days[2],'pay_date':days[2],'div_listdate':days[2],
             'div_proc':'实施','cash_div_tax':'1','stk_div':'.4','stk_bo_rate':'0','stk_co_rate':'.4'}
        with self.assertRaisesRegex(Exception,'CAPITAL_RESERVE_TAX_BASIS_UNKNOWN'):
            a.action_at_record(SYMBOL,raw,days[1])

    def test_two_close_exit_and_future_perturbation(self):
        rows=[{'trade_date':str(i),'close':100+i*.1,'amount_cny':1000} for i in range(100)]
        rows += [{'trade_date':'100','close':90,'amount_cny':1000},{'trade_date':'101','close':90,'amount_cny':1000}]
        result=P.causal_signals(rows)
        self.assertFalse(result['100']['exit']);self.assertTrue(result['101']['exit'])
        future=deepcopy(rows)
        for r in future[80:]:r['close']*=7
        self.assertEqual({k:v for k,v in result.items() if int(k)<80},P.causal_signals(future[:80]))
        scaled=deepcopy(rows)
        for r in scaled:r['close']*=3
        self.assertEqual([v['exit'] for v in result.values()],[v['exit'] for v in P.causal_signals(scaled).values()])

    def test_pyramid_never_tops_up_a_losing_position(self):
        a,days=fixture(6);a.new_lot(SYMBOL,D(400),days[0],days[0]);a.position_basis[SYMBOL]=D(12)
        targets=a.review(days[1],[SYMBOL])
        a.last[SYMBOL]=D(10);a.opening(days[2],targets)
        self.assertEqual(a.holdings()[SYMBOL],400)

    def test_missing_action_cannot_create_synthetic_price_return(self):
        a,days=fixture();a.trade(SYMBOL,D(100),days[0],'BUY','test');a.closing(days[0])
        a.index[SYMBOL]['daily'][days[1]].update(pre_close='7')
        with self.assertRaisesRegex(Exception,'UNEXPLAINED_REFERENCE_PRICE_CHANGE'):
            a.opening(days[1],None)

    def test_only_evidenced_halt_can_omit_missing_traded_amount(self):
        row={'trade_date':'20240102','close':10,'amount_cny':None,'trade_status':0}
        self.assertEqual(P.causal_signals([row]),{})
        row['trade_status']=1
        with self.assertRaisesRegex(Exception,'TRADED_SIGNAL_AMOUNT_MISSING'):
            P.causal_signals([row])

    def test_continuous_flat_market_loses_only_actual_costs(self):
        a,days=fixture()
        frozen={days[i]:{'K3':[SYMBOL],'K1':[SYMBOL]} for i in (0,10,20)}
        r=P.simulate(POLICY,POLICY['arms'][0],a.data,a.signals,frozen)
        filled=[x for x in r['orders'] if D(x['filled_qty'])>0]
        self.assertEqual(len(filled),1)
        self.assertEqual(D(r['last_mark']['equity']),D(100000)-D(filled[0]['fees']['total']))
        self.assertTrue(r['final_liquidation']['fully_executable'])


if __name__=='__main__':unittest.main()
