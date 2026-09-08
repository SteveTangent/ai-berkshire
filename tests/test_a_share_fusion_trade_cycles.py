from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from a_share_fusion_trade_cycles import economic_cycles


class HoldingCyclesTests(unittest.TestCase):
    def fixture(self):
        days = ['20200102', '20200103', '20200106', '20200107', '20200108', '20200109']
        positions = [100, 50, 0, 0, 0, 0]
        pnl = ['-5', '10', '20', '5', '0', '0']
        asset = ['1000', '510', '0', '5', '0', '0']
        daily = [{'day': d, 'positions': {'S': str(q)} if q else {}} for d, q in zip(days, positions)]
        orders = [{'day': days[i], 'symbol': 'S', 'filled_qty': str(q), 'side': side,
                   'notional': str(q * 10), 'fees': {'total': '0'}, 'dividend_tax': '0'}
                  for i, q, side in [(0, 100, 'BUY'), (1, 50, 'SELL'), (2, 50, 'SELL')]]
        result = {'daily': daily, 'orders': orders,
            'actions': [{'symbol': 'S', 'record': days[1], 'ex': days[3], 'entitled_shares': '50', 'new_shares': '0'}],
            'attributions': [{'day': d, 'symbol': 'S', 'pnl_cny': p, 'asset_end_cny': a, 'cashflow_cny': '0'}
                             for d, p, a in zip(days, pnl, asset)], 'last_mark': {'equity': '100030'}}
        dates = {('S', days[3]): {'record_date': days[1], 'pay_date': days[4], 'div_listdate': None}}
        return result, dates, days

    def test_partial_sales_and_late_dividend_are_one_net_cycle(self):
        result, dates, days = self.fixture()
        rows = economic_cycles(result, dates)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['net_pnl_cny'], '30')
        self.assertEqual(rows[0]['end'], days[4])
        self.assertEqual(rows[0]['filled_order_count'], 3)
        self.assertEqual(rows[0]['status'], 'CLOSED_SETTLED')
        self.assertEqual(rows[0]['minimum_daily_net_pnl_excursion_cny'], '-5')

    def test_reentry_before_claim_settles_is_dependent_merged_cycle(self):
        result, dates, days = self.fixture()
        result['daily'][3]['positions'] = {'S': '100'}
        result['orders'] += [{'day': days[i], 'symbol': 'S', 'filled_qty': '100', 'side': side,
                              'notional': '1000', 'fees': {'total': '0'}, 'dividend_tax': '0'}
                             for i, side in [(3, 'BUY'), (4, 'SELL')]]
        rows = economic_cycles(result, dates)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['joined_share_cycles'], 2)


if __name__ == '__main__':
    unittest.main()
