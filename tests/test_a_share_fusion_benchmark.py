from pathlib import Path
import sys
import unittest
from decimal import Decimal as D

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from a_share_fusion_benchmark import etf_account


class ETFTests(unittest.TestCase):
    def rows(self):
        return [{'day':f'202001{i:02d}','open':'10','close':'10'} for i in range(1,10)]

    def test_flat_no_dividend_closed_form_cost(self):
        result=etf_account(self.rows(),[],10,False)
        self.assertEqual(result['orders'][0]['quantity'],9900)
        self.assertEqual(D(result['last_mark']['equity']),D(100000)-D('123.75'))
        self.assertEqual(D(result['final_liquidation']['equity']),D(100000)-D('247.50'))

    def test_dividend_receivable_pay_and_reinvestment_timing(self):
        rows=self.rows()
        for r in rows[3:]:r.update(open='9',close='9')
        events=[{'record_date':rows[2]['day'],'ex_date':rows[3]['day'],'pay_date':rows[5]['day'],'cash_per_unit':'1'}]
        cash=etf_account(rows,events,10,False)
        result=etf_account(rows,events,10,True)
        self.assertEqual(D(cash['daily'][3]['receivable']),D(9900))
        self.assertEqual(cash['daily'][2]['equity'],cash['daily'][3]['equity'])
        self.assertEqual(D(result['daily'][5]['receivable']),0)
        self.assertEqual(result['orders'][1]['day'],rows[6]['day'])
        self.assertEqual(result['daily'][5]['quantity'],9900)
        self.assertGreater(result['daily'][6]['quantity'],9900)
        self.assertEqual(len(cash['orders']),2)


if __name__=='__main__':unittest.main()
