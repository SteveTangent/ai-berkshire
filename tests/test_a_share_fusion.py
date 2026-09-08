from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from a_share_fusion_signals import features, peer_returns, quality_rankings, buffered_targets, anchored_signals
from a_share_fusion_account import EventAccount, ARM, simulate
from a_share_fusion_run import SignalDays
import a_share_ten_session_portfolio as P
from a_share_fusion_prepare import is_a_mainboard
from test_a_share_ten_session_portfolio import fixture, POLICY, SYMBOL


def bars(n=300):
    days=[(date(2020,1,1)+timedelta(days=i)).strftime('%Y%m%d') for i in range(n)]
    rows=[]
    for i,day in enumerate(days):
        close=10+i*.03+np.sin(i/3)*.1
        rows.append({'trade_date':day,'open':close,'high':close+.2,'low':close-.2,
                     'close':close,'pre_close':close-.03,'trade_status':1,'is_st':0,
                     'volume':100000.,'amount_cny':close*100000})
    return days,rows


class FusionTests(unittest.TestCase):
    def test_universe_excludes_b_shares_and_other_boards(self):
        for s in ('900901.SH','200002.SZ','688001.SH','300001.SZ','302132.SZ','830001.BJ'):
            self.assertFalse(is_a_mainboard(s))
        for s in ('600001.SH','000001.SZ','001965.SZ','605001.SH'):
            self.assertTrue(is_a_mainboard(s))

    def test_future_rows_cannot_change_old_features(self):
        days,rows=bars()
        pd.testing.assert_frame_equal(features(rows,days).loc[days[:240]],features(rows[:240],days[:240]))

    def test_future_uniform_adjustment_does_not_change_rules_or_returns(self):
        days,rows=bars();scaled=deepcopy(rows)
        for r in scaled:
            for k in ('open','high','low','close'):r[k]*=3.7
        a,b=features(rows,days),features(scaled,days)
        for k in ('return10','return60','return120','base_depth','compression','pivot_gap'):
            np.testing.assert_allclose(a[k],b[k],rtol=1e-10,atol=1e-12,equal_nan=True)
        self.assertEqual(a.base_ready.tolist(),b.base_ready.tolist())
        self.assertEqual(a.exit.tolist(),b.exit.tolist())

    def test_unexplained_gap_is_not_suspension(self):
        days,rows=bars();del rows[220]
        a=features(rows,days)
        self.assertTrue(np.isnan(a.loc[days[220],'close']))
        self.assertTrue(np.isnan(a.loc[days[225],'return10']))

    def test_peer_median_excludes_self_and_requires_five_others(self):
        v={str(i):float(i) for i in range(6)};g=dict.fromkeys(v,'A')
        p=peer_returns(v,g)
        self.assertEqual(p['0'],3);self.assertEqual(p['5'],2)
        self.assertEqual(peer_returns({str(i):float(i) for i in range(5)},g),{})

    def test_q2_q3_share_exact_eligibility(self):
        f={str(i):{'traded':True,'close':12.,'sma60':10.,'return60':i/10,'return10':-i/100} for i in range(8)}
        rankings,_=quality_rankings(f,list(f),dict.fromkeys(f,'A'))
        self.assertEqual(set(rankings['Q2']),set(rankings['Q3']))
        self.assertLess(len(rankings['Q2']),len(rankings['Q1']))

    def test_short_natural_list_keeps_cash_and_industry_cap(self):
        self.assertEqual(buffered_targets({},['a','b','c'],dict.fromkeys(['a','b','c'],'A')),['a','b'])

    def test_anchor_prefix_and_single_use(self):
        days,rows=bars(110)
        rows[65]['amount_cny']*=3;rows[65]['volume']*=3
        rows[65]['close']+=.15;rows[65]['high']+=.15
        # Set traded VWAP within the adjusted actual range.
        rows[65]['amount_cny']=rows[65]['close']*rows[65]['volume']
        result,episodes,gaps=anchored_signals(rows,days)
        prefix=anchored_signals(rows[:85],days[:85])[0]
        for arm in result:
            self.assertEqual({d:r for d,r in result[arm].items() if d<=days[84]},prefix[arm])
            anchors=[r['anchor'] for r in result[arm].values()]
            self.assertEqual(len(anchors),len(set(anchors)))
        self.assertFalse(gaps)

    def test_wrong_volume_units_and_zero_volume_fail(self):
        days,rows=bars(3);rows[1]['volume']/=100
        with self.assertRaisesRegex(AssertionError,'ECONOMIC_UNITS'):anchored_signals(rows,days)
        rows[1]['volume']=0
        with self.assertRaisesRegex(AssertionError,'INVALID_AV_RAW_BAR'):anchored_signals(rows,days)

    def test_anchor_actual_touch_and_volume_weight_difference(self):
        days,rows=bars(90)
        for i in range(65,90):
            close=13+(i-65)*.04
            vwap=close-.03 if i!=65 else close-.01
            volume=500000 if i==65 else 100000
            rows[i].update(close=close,open=close,high=close+.1,low=12.93,
                pre_close=rows[i-1]['close'],volume=volume,amount_cny=vwap*volume)
        result,_,_=anchored_signals(rows,days)
        for arm in result:
            self.assertGreater(len(result[arm]),0)
            first=next(iter(result[arm]))
            self.assertEqual(first,days[66])
            self.assertEqual(result[arm][first]['anchor'],days[65])
        self.assertNotEqual(result['AV0'][days[66]]['reference'],result['AV1'][days[66]]['reference'])
        interrupted=anchored_signals(rows,days,[days[66]])[0]
        self.assertFalse(any(r['anchor']==days[65] for arm in interrupted.values() for r in arm.values()))
        prefix=anchored_signals(rows[:75],days[:75],[days[66]])[0]
        for arm in interrupted:
            self.assertEqual({d:r for d,r in interrupted[arm].items() if d<=days[74]},prefix[arm])

    def test_signal_array_view_matches_original_causal_engine(self):
        days,rows=bars()
        rows[130]['trade_status']=0;rows[130]['amount_cny']=0
        f=features(rows,days)
        view=SignalDays(0,{d:i for i,d in enumerate(days)},f[['close']].to_numpy(),f[['traded']].to_numpy(),f[['exit']].to_numpy())
        old=P.causal_signals(rows)
        self.assertEqual(set(view),set(old))
        for d in view:
            self.assertEqual(view[d]['close'],old[d]['close'])
            self.assertEqual(view[d]['exit'],old[d]['exit'])

    def test_full_account_flat_path_costs_and_daily_attribution(self):
        a,days=fixture()
        periods=[{'day':d,'entries':{'X4':[SYMBOL] if i==0 else []},'industry':{SYMBOL:'A'}} for i,d in enumerate(days)]
        result=simulate('X4',POLICY,a.data,a.signals,{},periods,10,days[0],days[-2],days[-1])
        costs=sum(Decimal(o['fees']['total']) for o in result['orders'] if Decimal(o['filled_qty']))
        self.assertEqual(Decimal(result['last_mark']['equity']),Decimal(100000)-costs)
        self.assertEqual(sum(Decimal(r['pnl_cny']) for r in result['attributions']),-costs)
        self.assertEqual(len(result['daily']),len(days)-1)
        self.assertEqual(result['orders'][0]['day'],days[1])
        self.assertTrue(result['final_liquidation']['fully_executable'])

    def test_full_account_dividend_receivable_and_tax_attribution(self):
        a,days=fixture()
        a.data['securities'][SYMBOL]['dividend']=[{'ts_code':SYMBOL,'record_date':days[5],'ex_date':days[6],
            'pay_date':days[10],'div_listdate':None,'div_proc':'实施','cash_div_tax':'1','stk_div':'0','stk_bo_rate':'0','stk_co_rate':'0'}]
        for row in a.data['securities'][SYMBOL]['daily'][6:]:row.update(open='9',high='9.1',low='8.9',close='9',pre_close='9')
        for row in a.data['securities'][SYMBOL]['stk_limit'][6:]:row.update(up_limit='9.9',down_limit='8.1')
        periods=[{'day':d,'entries':{'X4':[SYMBOL] if i==0 else []},'industry':{SYMBOL:'A'}} for i,d in enumerate(days)]
        result=simulate('X4',POLICY,a.data,a.signals,{},periods,10,days[0],days[-2],days[-1])
        self.assertEqual(sum(Decimal(r['pnl_cny']) for r in result['attributions']),Decimal(result['last_mark']['equity'])-Decimal(100000))
        self.assertGreater(Decimal(result['daily'][6]['cash_receivable']),0)
        self.assertEqual(Decimal(result['daily'][10]['cash_receivable']),0)

    def event_account(self):
        a,days=fixture()
        return EventAccount(POLICY,ARM,a.data,a.signals),days

    def test_loss_trigger_retries_and_never_reenters_same_open(self):
        a,days=self.event_account()
        a.trade(SYMBOL,Decimal(100),days[0],'BUY','test');a.closing(days[0])
        a.signals[SYMBOL][days[1]]['close']=9.1
        a.closing(days[1])
        self.assertEqual(a.pending[SYMBOL],'LOSS_8PCT_CLOSE_TRIGGER')
        self.assertEqual(a.opportunities(days[1],[SYMBOL]),({},{}))
        a.signals[SYMBOL][days[2]]['close']=10.2
        a.closing(days[2])
        self.assertIn(SYMBOL,a.pending)

    def test_event_disappearance_does_not_sell_or_resize(self):
        a,days=self.event_account()
        a.trade(SYMBOL,Decimal(100),days[0],'BUY','test');a.closing(days[0])
        self.assertEqual(a.opportunities(days[0],[]),({},{}))
        a.opening(days[1],a.opportunities(days[0],[]));a.closing(days[1])
        self.assertEqual(a.holdings()[SYMBOL],100)
        self.assertEqual(len(a.orders),1)


if __name__=='__main__':unittest.main()
