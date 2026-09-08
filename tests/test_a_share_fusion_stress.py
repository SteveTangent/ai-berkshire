from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from a_share_fusion_account import simulate as baseline
from a_share_fusion_stress import simulate
from test_a_share_ten_session_portfolio import fixture,POLICY,SYMBOL


class StressTests(unittest.TestCase):
    def arguments(self,entry=0,arm='X4'):
        a,days=fixture()
        periods=[{'day':d,'entries':{arm:[SYMBOL] if i==entry else []},'industry':{SYMBOL:'A'}} for i,d in enumerate(days)]
        return (arm,POLICY,a.data,a.signals,{},periods,10,days[0],days[-2],days[-1]),days

    def test_zero_delay_matches_every_result_field(self):
        for arm in ('X4','Q1'):
            args,days=self.arguments(arm=arm)
            self.assertEqual(baseline(*deepcopy(args)),simulate(*deepcopy(args),extra_sessions=0))

    def test_entry_and_stop_delayed_but_exit_stays_pending(self):
        args,days=self.arguments()
        for d in days[4:]:args[3][SYMBOL][d]['exit']=True
        for delay in (0,1,2):
            r=simulate(*deepcopy(args),extra_sessions=delay)
            filled=[o for o in r['orders'] if Decimal(o['filled_qty'])]
            self.assertEqual([(o['side'],o['day']) for o in filled],[('BUY',days[1+delay]),('SELL',days[5+delay])])
            self.assertEqual(sum(Decimal(a['pnl_cny']) for a in r['attributions']),Decimal(r['last_mark']['equity'])-100000)

    def test_queued_repeated_entry_cannot_top_up_a_position(self):
        args,days=self.arguments()
        for p in args[5][:5]:p['entries']['X4']=[SYMBOL]
        r=simulate(*args,extra_sessions=2)
        self.assertEqual(len([o for o in r['orders'] if o['side']=='BUY' and Decimal(o['filled_qty'])]),1)

    def test_end_queue_is_not_executed_during_comparison_liquidation(self):
        args,days=self.arguments(entry=len(fixture()[1])-3)
        r=simulate(*args,extra_sessions=2)
        self.assertEqual(r['orders'],[])
        self.assertEqual(r['final_liquidation']['orders'],[])
        self.assertEqual(Decimal(r['last_mark']['equity']),100000)


if __name__=='__main__':unittest.main()
