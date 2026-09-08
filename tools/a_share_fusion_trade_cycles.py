"""Reconcile completed economic holding cycles, including outstanding dividends."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal as D
import statistics

from a_share_fusion_analysis import load_accounts
from a_share_fusion_prepare import FORK, WORK, REPORT, sha
from a_share_portfolio_io import read_json, read_gzip_json, atomic_write_json, digest
from a_share_portfolio_run import write_csv


def economic_cycles(result, event_dates):
    days = [r['day'] for r in result['daily']]
    di = {d: i for i, d in enumerate(days)}
    fills = defaultdict(list)
    for order in result['orders']:
        if D(order.get('filled_qty', '0')) > 0:
            fills[(order['day'], order['symbol'])].append(order)
    attr = defaultdict(dict)
    for row in result['attributions']:
        assert row['day'] not in attr[row['symbol']]
        attr[row['symbol']][row['day']] = row
    all_cycles = []
    for symbol, contributions in sorted(attr.items()):
        intervals = []
        active = None
        for i, row in enumerate(result['daily']):
            quantity = D(row['positions'].get(symbol, '0'))
            traded = bool(fills[(row['day'], symbol)])
            if active is None and (quantity > 0 or traded):
                active = {'start': i, 'end': i, 'settles_after_end': False, 'joined_share_cycles': 1}
            if active is not None:
                active['end'] = i
                if quantity == 0:
                    intervals.append(active)
                    active = None
        if active is not None:
            intervals.append(active)
        original_share_intervals = [(c['start'], c['end'], c) for c in intervals]
        # A held record-date entitlement survives a later stock exit. Include
        # cash payment/new-share listing in the economic cycle. A re-entry
        # overlapping an old claim is intentionally one dependent cycle.
        for action in result['actions']:
            if action.get('symbol') != symbol or D(action.get('entitled_shares', '0')) == 0:
                continue
            record = di[action['record']]
            owners = [c for a, z, c in original_share_intervals if a <= record <= z]
            assert len(owners) == 1, (symbol, action, 'RECORD_OWNER_UNRESOLVED')
            owner = owners[0]
            dates = event_dates[(symbol, action['ex'])]
            settlement = max(action['ex'], dates['pay_date'] or action['ex'],
                             (dates['div_listdate'] or action['ex']) if D(action['new_shares']) > 0 else action['ex'])
            if settlement > days[-1]:
                owner['end'] = len(days) - 1
                owner['settles_after_end'] = True
            else:
                owner['end'] = max(owner['end'], di[settlement])
        merged = []
        for c in sorted(intervals, key=lambda r: r['start']):
            if merged and c['start'] <= merged[-1]['end']:
                prior = merged[-1]
                prior['end'] = max(prior['end'], c['end'])
                prior['settles_after_end'] |= c['settles_after_end']
                prior['joined_share_cycles'] += c['joined_share_cycles']
            else:
                merged.append(dict(c))
        used = set()
        for number, cycle in enumerate(merged, 1):
            pnl = cashflow = D(0)
            maximum = minimum = peak_cash = D(0)
            fees = tax = gross_buys = D(0)
            fill_count = 0
            for i in range(cycle['start'], cycle['end'] + 1):
                day = days[i]
                row = contributions.get(day)
                if row:
                    assert day not in used
                    used.add(day)
                    pnl += D(row['pnl_cny'])
                    cashflow += D(row['cashflow_cny'])
                    maximum = max(maximum, pnl)
                    minimum = min(minimum, pnl)
                    peak_cash = max(peak_cash, -cashflow)
                for order in fills[(day, symbol)]:
                    fill_count += 1
                    fees += D(order['fees']['total'])
                    tax += D(order['dividend_tax'])
                    if order['side'] == 'BUY':
                        gross_buys += D(order['notional'])
            final_day = days[cycle['end']]
            last_asset = D(contributions.get(final_day, {}).get('asset_end_cny', '0'))
            closed = (not cycle['settles_after_end'] and last_asset == 0
                      and D(result['daily'][cycle['end']]['positions'].get(symbol, '0')) == 0)
            all_cycles.append({'symbol': symbol, 'cycle': number, 'start': days[cycle['start']],
                'end': final_day, 'status': 'CLOSED_SETTLED' if closed else 'OPEN_MARKED',
                'economic_sessions': cycle['end'] - cycle['start'] + 1,
                'joined_share_cycles': cycle['joined_share_cycles'], 'filled_order_count': fill_count,
                'net_pnl_cny': str(pnl), 'fees_cny': str(fees), 'dividend_tax_paid_cny': str(tax),
                'gross_buy_notional_cny': str(gross_buys), 'peak_net_cash_contributed_cny': str(peak_cash),
                'net_pnl_over_peak_net_cash_contributed': float(pnl / peak_cash) if peak_cash else None,
                'maximum_daily_net_pnl_excursion_cny': str(maximum),
                'minimum_daily_net_pnl_excursion_cny': str(minimum),
                'giveback_from_maximum_net_pnl_cny': str(maximum - pnl)})
        unmapped = [r for d, r in contributions.items() if d not in used
                    and (D(r['pnl_cny']) != 0 or D(r['asset_end_cny']) != 0 or D(r['cashflow_cny']) != 0)]
        assert not unmapped, (symbol, 'UNMAPPED_ECONOMIC_ACTIVITY', unmapped[:2])
    assert sum(D(c['net_pnl_cny']) for c in all_cycles) == D(result['last_mark']['equity']) - 100000
    return all_cycles


def register(version):
    accounts, _, bindings = load_accounts()
    relevant = [b for b in bindings if b['bps'] == 10]
    controls = read_json(REPORT / 'control-attribution-parity.json')
    sources = {}
    for (arm, bps), r in accounts.items():
        if bps != 10:
            continue
        for e in r['actions']:
            p = WORK / 'securities-v1' / f"{e['symbol']}.json.gz"
            sources[str(p.relative_to(FORK))] = sha(p)
    reg = {'schema': 'BerkshireEconomicHoldingCycleDiagnostic.v1',
        'at': datetime.now(timezone.utc).isoformat(), 'accounts': relevant, 'controls': controls,
        'event_date_sources': sources, 'script_sha256': sha(__file__),
        'test_sha256': sha(FORK / 'tests/test_a_share_fusion_trade_cycles.py'),
        'unit': 'One symbol from initial filled exposure until flat with all earned dividend/new-share claims settled. Partial buys/sells remain one cycle. Re-entry before an earlier earned claim settles is merged into the same dependent economic cycle. Closed-settled and still-open marked cycles are reported separately.',
        'metrics': 'Net completed-cycle win fraction, average gain/loss CNY, payoff ratio, profit factor=sum positive net PnL / abs(sum negative net PnL), net expectancy CNY per settled cycle. Net PnL already includes modeled fees and dividend tax; do not deduct them twice. Closed plus open PnL must reconcile the full account.',
        'excursion': 'Maximum/minimum cumulative DAILY net marked cycle PnL in CNY, including varying quantities, fees and claims. Not intraday high/low price MFE/MAE, not an ideal stop fill, not constant-R risk units.',
        'streak': 'Closed cycles sorted by end/start/symbol; ties broken mechanically. Descriptive only; contemporaneous stocks and successive cycles are dependent.',
        'all_history_is_development': True, 'new_trading_rules': False}
    p = WORK / f'trade-cycle-registration-{version}.json'
    assert not p.exists()
    atomic_write_json(p, reg)
    print('CYCLE DIAGNOSTIC REGISTERED', len(relevant), flush=True)


def run(version):
    reg = read_json(WORK / f'trade-cycle-registration-{version}.json')
    assert sha(__file__) == reg['script_sha256']
    events = {}
    for rel, expected in reg['event_date_sources'].items():
        p = FORK / rel
        assert sha(p) == expected
        security = read_gzip_json(p)
        for row in security['dividend']:
            key = (row['ts_code'], row['ex_date'])
            fact = {k: row.get(k) for k in ('record_date', 'pay_date', 'div_listdate')}
            assert key not in events or events[key] == fact
            events[key] = fact
    control = {r['arm']: r for r in reg['controls']}
    summaries, cycles = [], []
    for b in reg['accounts']:
        p = FORK / b['path']
        assert sha(p) == b['sha256']
        result = read_gzip_json(p)
        arm = b['arm']
        if arm in control:
            c = control[arm]
            cp = FORK / c['instrumented_path']
            assert sha(cp) == c['instrumented_sha256']
            augmented = read_gzip_json(cp)
            for key in ('daily', 'orders', 'actions', 'last_mark', 'final_liquidation'):
                assert augmented[key] == result[key]
            result = augmented
        rows = economic_cycles(result, events)
        cycles.extend({'arm': arm, **r} for r in rows)
        settled = sorted([r for r in rows if r['status'] == 'CLOSED_SETTLED'],
                         key=lambda r: (r['end'], r['start'], r['symbol']))
        pnls = [D(r['net_pnl_cny']) for r in settled]
        wins, losses = [v for v in pnls if v > 0], [v for v in pnls if v < 0]
        mean_win = statistics.mean(wins) if wins else D(0)
        mean_loss = -statistics.mean(losses) if losses else D(0)
        streak = maximum_streak = 0
        for v in pnls:
            streak = streak + 1 if v < 0 else 0
            maximum_streak = max(maximum_streak, streak)
        stat = {'arm': arm, 'closed_cycles': len(settled), 'open_cycles': len(rows) - len(settled),
            'closed_net_pnl_cny': str(sum(pnls)),
            'open_marked_pnl_cny': str(sum(D(r['net_pnl_cny']) for r in rows if r['status'] != 'CLOSED_SETTLED')),
            'net_win_fraction': len(wins) / len(pnls), 'average_net_gain_cny': float(mean_win),
            'average_net_loss_cny': float(mean_loss), 'payoff_ratio': float(mean_win / mean_loss) if mean_loss else None,
            'profit_factor': float(sum(wins) / -sum(losses)) if losses else None,
            'net_expectancy_cny_per_closed_cycle': float(statistics.mean(pnls)),
            'median_net_pnl_cny': float(statistics.median(pnls)),
            'median_economic_sessions': statistics.median(r['economic_sessions'] for r in settled),
            'maximum_consecutive_losing_cycles_by_exit_order': maximum_streak,
            'merged_overlapping_claim_cycles': sum(r['joined_share_cycles'] > 1 for r in rows),
            'full_account_PnL_reconciles': True}
        summaries.append(stat)
        print('CYCLES', arm, len(settled), 'PF', stat['profit_factor'], 'NET_WIN', stat['net_win_fraction'], flush=True)
    out = WORK / f'trade-cycle-results-{version}.json'
    assert not out.exists()
    final = {'status': 'COMPLETE', 'registration_sha256': digest(reg), 'summaries': summaries,
             'unit': reg['unit'], 'excursion': reg['excursion'], 'streak': reg['streak'],
             'intraday_price_MFE_MAE_computed': False, 'all_history_is_development': True}
    atomic_write_json(out, final)
    atomic_write_json(REPORT / 'trade-cycle-diagnostics.json', final)
    write_csv(REPORT / 'tables/trade-cycle-summary.csv', summaries)
    write_csv(REPORT / 'tables/trade-cycles.csv', cycles)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('stage', choices=['register', 'run'])
    p.add_argument('--version', required=True)
    a = p.parse_args()
    register(a.version) if a.stage == 'register' else run(a.version)
