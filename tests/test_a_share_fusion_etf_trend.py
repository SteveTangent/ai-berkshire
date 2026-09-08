from copy import deepcopy
from pathlib import Path
import sys
import unittest
from decimal import Decimal as D

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from a_share_fusion_benchmark import etf_account
from a_share_fusion_etf_trend import monthly_signals, trend_account


class ETFTrendTests(unittest.TestCase):
    def rows(self):
        return [{'day': f'202001{i:02d}', 'open': '10', 'close': '10'} for i in range(1, 10)]

    def test_always_long_matches_existing_dividend_cash_ledger(self):
        rows = self.rows()
        for r in rows[3:]:
            r.update(open='9', close='9')
        events = [{'record_date': rows[2]['day'], 'ex_date': rows[3]['day'],
                   'pay_date': rows[5]['day'], 'cash_per_unit': '1'}]
        reference = etf_account(rows, events, 10, True)
        actual = trend_account(rows, events, [{'day': rows[0]['day'], 'long': True}], 10)
        for key in ('daily', 'orders', 'actions', 'last_mark', 'final_liquidation'):
            self.assertEqual(actual[key], reference[key], key)

    def test_exit_at_ex_date_preserves_entitlement_and_no_cash_reinvestment(self):
        rows = self.rows()
        for r in rows[3:]:
            r.update(open='9', close='9')
        events = [{'record_date': rows[2]['day'], 'ex_date': rows[3]['day'],
                   'pay_date': rows[5]['day'], 'cash_per_unit': '1'}]
        signals = [{'day': rows[0]['day'], 'long': True}, {'day': rows[2]['day'], 'long': False}]
        result = trend_account(rows, events, signals, 10)
        self.assertEqual(D(result['daily'][3]['receivable']), 9900)
        self.assertEqual(result['daily'][3]['quantity'], 0)
        self.assertEqual(D(result['daily'][5]['receivable']), 0)
        self.assertEqual(result['daily'][5]['quantity'], 0)
        self.assertEqual(len([r for r in result['orders'] if r['side'] == 'BUY']), 1)
        self.assertEqual(D(result['last_mark']['equity']), D('99764.87'))

    def test_execution_delay_never_changes_signal_dates_or_trades_same_day(self):
        rows = self.rows()
        signals = [{'day': rows[0]['day'], 'long': True}, {'day': rows[3]['day'], 'long': False}]
        result = trend_account(rows, [], signals, 10, extra_sessions=2)
        self.assertEqual(result['orders'][0]['day'], rows[3]['day'])
        self.assertEqual(result['orders'][1]['day'], rows[6]['day'])

    def test_causal_monthly_adjustment_and_no_truncated_month_end(self):
        days = [f'2020{m:02d}28' for m in range(1, 13)] + ['20210104']
        rows = [{'day': d, 'open': '10', 'close': '10'} for d in days]
        rows[10].update(open='11', close='11')
        events = []
        result = monthly_signals(rows, events, days, days[0], days[-2])
        cut = monthly_signals(rows[:11], events, days, days[0], days[-2])
        self.assertEqual(cut, result[:2])
        changed = deepcopy(rows)
        changed[11]['close'] = '1000'
        self.assertEqual(monthly_signals(changed, events, days, days[0], days[-2])[:2], result[:2])
        # A distribution cancels a pure ex-date drop in comparable levels.
        adjusted = deepcopy(rows)
        for r in adjusted[9:]:
            r['close'] = '9'
        e = [{'ex_date': days[9], 'cash_per_unit': '1'}]
        compensated = monthly_signals(adjusted, e, days, days[0], days[-2])
        self.assertTrue(all(not s['long'] for s in compensated))
        self.assertEqual(D(compensated[-1]['comparable_close']), D(10))
        # End of the received slice does not manufacture a month-end.
        cal = ['20201028', '20201029', '20201102']
        self.assertEqual(monthly_signals([{'day': cal[0], 'close': '10'}], [], cal, cal[0], cal[-1]), [])


if __name__ == '__main__':
    unittest.main()
