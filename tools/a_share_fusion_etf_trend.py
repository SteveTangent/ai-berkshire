"""Separately registered X6 monthly ETF trend and an auditable cash ledger."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal as D, ROUND_FLOOR
from fractions import Fraction
from pathlib import Path
import subprocess

import numpy as np

from a_share_fusion_prepare import ROOT, FORK, WORK, REPORT, CONFIG, sha
from a_share_fusion_benchmark import BASE, money, etf_account
from a_share_fusion_analysis import circular_intervals
from a_share_portfolio_io import read_json, read_gzip_json, atomic_write_json, write_gzip_json, digest
from a_share_portfolio_run import write_csv
from a_share_portfolio_validation_diagnostics import metrics

OUT = WORK / 'etf-trend-x6-v1'


def monthly_signals(rows, events, calendar, start, end):
    """Forward-adjust cash distributions only on their ex-dates, never in advance.

    This equals a contemporaneous backward-adjusted history up to a common
    positive scale. All monthly comparisons therefore use one comparable basis.
    Calendar knowledge identifies actual month ends, not a truncated last row.
    """
    ci = {d: i for i, d in enumerate(calendar)}
    dividends = {e['ex_date']: Fraction(e['cash_per_unit']) for e in events}
    assert len(dividends) == len(events)
    factor = Fraction(1)
    monthly = []
    signals = []
    for i, row in enumerate(rows):
        day = row['day']
        if day in dividends:
            assert i > 0
            prior = Fraction(rows[i - 1]['close'])
            assert 0 <= dividends[day] < prior
            factor *= prior / (prior - dividends[day])
        close = Fraction(row['close']) * factor
        k = ci[day]
        is_month_end = k + 1 < len(calendar) and calendar[k + 1][:6] != day[:6]
        if is_month_end:
            monthly.append(close)
            if start <= day <= end and len(monthly) >= 10:
                average = sum(monthly[-10:]) / 10
                display = lambda value: str(D(value.numerator) / D(value.denominator))
                signals.append({'day': day, 'long': close > average,
                                'comparable_close': display(close), 'sma10_months': display(average)})
    return signals


def trend_account(rows, events, signals, bps, extra_sessions=0, initial='100000'):
    """Next-open all-in/cash ETF, with dividend claims surviving an exit."""
    assert extra_sessions in (0, 1, 2)
    days = [r['day'] for r in rows]
    assert days == sorted(set(days)) and len(days) > 3
    index = {d: i for i, d in enumerate(days)}
    for e in events:
        assert e['record_date'] < e['ex_date'] <= e['pay_date']
        assert all(e[k] in index for k in ('record_date', 'ex_date', 'pay_date'))
    scheduled = {}
    for s in signals:
        due_index = index[s['day']] + 1 + extra_sessions
        if due_index < len(days) - 1:
            due_day = days[due_index]
            assert due_day not in scheduled
            scheduled[due_day] = s['long']
    reinvest_days = {days[index[e['pay_date']] + 1] for e in events
                    if index[e['pay_date']] + 1 < len(days) - 1}
    cash = D(initial)
    qty = 0
    receivable = D(0)
    entitled, due = {}, {}
    daily, orders, actions = [], [], []
    target_long = False

    def fee(notional):
        return money(max(D(5), notional * D('.00025'))) + money(notional * D(str(bps)) / 10000)

    for i, row in enumerate(rows):
        day, op, cl = row['day'], D(row['open']), D(row['close'])
        assert min(op, cl) > 0
        previous_qty = qty
        previous_equity = D(daily[-1]['equity']) if daily else D(initial)
        recognized = D(0)
        cost = D(0)
        buy_qty = sell_qty = 0
        for e in events:
            if e['ex_date'] == day:
                amount = money(D(entitled[e['ex_date']]) * D(e['cash_per_unit']))
                receivable += amount
                recognized += amount
                due[e['ex_date']] = amount
                actions.append({'day': day, 'type': 'DIVIDEND_RECEIVABLE',
                                'amount': str(amount), 'ex_date': e['ex_date']})
            if e['pay_date'] == day:
                amount = due.pop(e['ex_date'])
                cash += amount
                receivable -= amount
                actions.append({'day': day, 'type': 'DIVIDEND_CASH_RECEIVED',
                                'amount': str(amount), 'ex_date': e['ex_date']})
        if i == len(rows) - 1:
            assert not due and receivable == 0
            notional = D(qty) * op
            cost = fee(notional) if qty else D(0)
            orders.append({'day': day, 'side': 'SELL_FINAL_LIQUIDATION', 'quantity': qty,
                           'price': str(op), 'fees': str(cost)})
            cash += notional - cost
            qty = 0
            liquidation = {'day': day, 'equity': str(cash), 'fully_executable': True}
            break
        if day in scheduled:
            target_long = scheduled[day]
        if not target_long and qty:
            sell_qty = qty
            notional = D(qty) * op
            cost = fee(notional)
            cash += notional - cost
            orders.append({'day': day, 'side': 'SELL', 'quantity': qty,
                           'price': str(op), 'fees': str(cost)})
            qty = 0
        if target_long and (qty == 0 or day in reinvest_days):
            buy_qty = int((cash / op / 100).to_integral_value(rounding=ROUND_FLOOR)) * 100
            while buy_qty and D(buy_qty) * op + fee(D(buy_qty) * op) > cash:
                buy_qty -= 100
            if buy_qty:
                notional = D(buy_qty) * op
                cost = fee(notional)
                cash -= notional + cost
                qty += buy_qty
                orders.append({'day': day, 'side': 'BUY', 'quantity': buy_qty,
                               'price': str(op), 'fees': str(cost)})
        equity = cash + D(qty) * cl + receivable
        prior_close = D(rows[i - 1]['close']) if i else cl
        pnl = D(previous_qty) * (cl - prior_close) + D(buy_qty - sell_qty) * (cl - op) + recognized - cost
        assert equity - previous_equity == pnl, 'ETF_TREND_DAILY_RECONCILIATION'
        assert cash >= 0 and receivable >= 0
        daily.append({'day': day, 'equity': str(equity), 'cash': str(cash), 'quantity': qty,
                      'close': str(cl), 'receivable': str(receivable),
                      'exposure': float(D(qty) * cl / equity), 'pnl_cny': str(pnl)})
        for e in events:
            if e['record_date'] == day:
                entitled[e['ex_date']] = qty
    return {'daily': daily, 'orders': orders, 'actions': actions, 'last_mark': daily[-1],
            'final_liquidation': liquidation, 'slippage_bps': bps, 'extra_execution_sessions': extra_sessions,
            'brokerage_account': False}


def register():
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / 'registration.json'
    assert not p.exists()
    parent = read_json(BASE / 'account-registration.json')
    assert read_json(REPORT / 'benchmark-results.json')['status'] == 'COMPLETE'
    warm_path = WORK / 'issuer-evidence/510300-201912-dividend.pdf'
    warm_event = {'record_date': '20191210', 'ex_date': '20191211', 'pay_date': '20191216',
                  'cash_per_unit': '.062', 'primary_document_path': str(warm_path.relative_to(FORK)),
                  'source_sha256': sha(warm_path)}
    sources = [dict(path=str(p.relative_to(FORK)) if p.is_relative_to(FORK) else str(p), sha256=sha(p)) for p in (
        BASE / 'normalized-inputs.json.gz', BASE / 'account-registration.json',
        BASE / 'tencent-510300-2019-raw.response', WORK / 'market-manifest.json.gz',
        REPORT / 'benchmark-results.json')]
    sources += parent['sources']
    code_paths = [__file__, FORK / 'tools/a_share_fusion_benchmark.py',
                  FORK / 'tools/a_share_fusion_analysis.py',
                  FORK / 'tools/a_share_portfolio_validation_diagnostics.py',
                  FORK / 'tests/test_a_share_fusion_etf_trend.py']
    check = subprocess.run([str(ROOT / '.venv/bin/python'), '-m', 'unittest', 'discover',
                            '-s', str(FORK / 'tests'), '-p', 'test_a_share_fusion_etf_trend.py', '-q'],
                           capture_output=True, text=True)
    assert check.returncode == 0, check.stderr
    reg = {'schema': 'BerkshireX6ETFTrendExtension.v1', 'registered_at': datetime.now(timezone.utc).isoformat(),
           'parent_config_sha256': sha(CONFIG), 'parent_main_family_unchanged': True,
           'sources': sources, 'events': [warm_event] + parent['events'],
           'code_bindings': {str(Path(p).relative_to(FORK)): sha(p) for p in code_paths},
           'warm_start': '20190201', 'start': '20200817', 'end': '20260317', 'liquidation_day': '20260318',
           'rule': 'Preselected510300. At actual month-end close, strictly above SMA of latest10month-end contemporaneously comparable closes => long, else cash. Earliest in-period review20200831; start as cash, no partial initial-month review. Execute next trading open. No intramonth discretionary signal. No leverage,100unit lots,100000CNY,commission2.5bps/min5,slippage5/10/20bps. New long target invests available cash; otherwise keep units. Cash dividends become receivable at ex-date, cash at pay-date and may be reinvested next trading session only while long; an exited position keeps its earned dividend claim. Cash interest0. Final liquidation separately reported.',
           'adjustment': 'Forward comparable level applies prior_raw_close/(prior_raw_close-cash_distribution) only on ex-date. Warm period begins20190201 after2019January distribution; one2019December and six in-period distributions are bound. Prefix and future-mutation invariance required.',
           'cases': [{'bps': 5, 'delay': 0}, {'bps': 10, 'delay': 0}, {'bps': 20, 'delay': 0},
                     {'bps': 10, 'delay': 1}, {'bps': 10, 'delay': 2}],
           'primary_comparison': 'X6-10bps minus same ETF buy-hold dividend-reinvest10bps daily net return; mean annualized252 and compounded return difference reported.',
           'inference': {'repetitions': 5000, 'seed': 20260907, 'blocks': [30, 60],
                         'scope': 'Separate one-arm extension after main results visible; no new Alpha claim. Also report conservative Bonferroni25 p including original24 comparisons.'},
           'full_history_is_development': True, 'formal_purchase_enabled': False,
           'new_X6_account_outcomes_computed': False, 'tests': check.stderr,
           'reference': 'https://mebfaber.com/2016/09/14/episode-20-listener-qa/',
           'identity': 'Faber public rule, single A-share ETF adaptation; not a USIC champion or private-strategy reproduction.'}
    atomic_write_json(p, reg)
    atomic_write_json(REPORT / 'x6-registration.json', reg)
    print('X6 REGISTERED', digest(reg), flush=True)


def run():
    reg = read_json(OUT / 'registration.json')
    assert sha(CONFIG) == reg['parent_config_sha256']
    for p, h in reg['code_bindings'].items():
        assert sha(FORK / p) == h, p
    for b in reg['sources']:
        assert sha(FORK / b['path']) == b['sha256']
    for e in reg['events']:
        assert sha(FORK / e['primary_document_path']) == e['source_sha256']
    normalized = read_gzip_json(BASE / 'normalized-inputs.json.gz')
    meta = read_gzip_json(WORK / 'market-manifest.json.gz')
    raw = {}
    for y in range(2019, 2027):
        src = read_json(BASE / f'tencent-510300-{y}-raw.response')
        assert src['code'] == 0
        for r in src['data']['sh510300']['day']:
            day = r[0].replace('-', '')
            if not reg['warm_start'] <= day <= reg['liquidation_day']:
                continue
            row = {'day': day, 'open': r[1], 'close': r[2], 'high': r[3], 'low': r[4]}
            assert D(row['low']) <= min(D(row['open']), D(row['close'])) <= max(D(row['open']), D(row['close'])) <= D(row['high'])
            assert day not in raw or raw[day] == row
            raw[day] = row
    cal = meta['calendar']
    assert sorted(raw) == [d for d in cal if reg['warm_start'] <= d <= reg['liquidation_day']]
    rows = [raw[d] for d in sorted(raw)]
    signals = monthly_signals(rows, reg['events'], cal, reg['start'], reg['end'])
    assert signals[0]['day'] == '20200831' and signals[-1]['day'] == '20260227'
    for cut in ('20200831', '20211231', '20231229', '20250228'):
        prefix = monthly_signals([r for r in rows if r['day'] <= cut], reg['events'], cal, reg['start'], reg['end'])
        assert prefix == [s for s in signals if s['day'] <= cut]
    signal_path = OUT / 'frozen-signals.json'
    assert not signal_path.exists()
    atomic_write_json(signal_path, {'registration_sha256': digest(reg), 'signals': signals,
                                   'prefix_checks_passed': True, 'signal_accounts_computed': False})
    inperiod = [r for r in rows if r['day'] >= reg['start']]
    assert inperiod == normalized['ETF']
    events = normalized['events']
    # Validate the new ledger on the actual same-price always-long path.
    always = trend_account(inperiod, events, [{'day': reg['start'], 'long': True}], 10)
    reference = read_gzip_json(BASE / '510300-reinvest-10bps.json.gz')
    for k in ('daily', 'orders', 'actions', 'last_mark', 'final_liquidation'):
        assert always[k] == reference[k], ('ALWAYS_LONG_ACTUAL_PARITY', k)
    results = []
    primary = None
    prices = [r['close'] for r in normalized['indices']['000300'][:-1]]
    for case in reg['cases']:
        result = trend_account(inperiod, events, signals, case['bps'], case['delay'])
        ident = f"X6-{case['bps']}bps-delay{case['delay']}"
        result.update(registration_sha256=digest(reg), signal_sha256=sha(signal_path), signals=signals)
        out = OUT / (ident + '.json.gz')
        assert not out.exists()
        write_gzip_json(out, result)
        days = [r['day'] for r in result['daily']]
        stat = metrics(days, [r['equity'] for r in result['daily']], prices)
        stat.update(id=ident, slippage_bps=case['bps'], extra_execution_sessions=case['delay'],
                    average_exposure=float(np.mean([r['exposure'] for r in result['daily']])),
                    order_count_before_liquidation=len(result['orders']) - 1,
                    trading_costs_cny_before_liquidation=float(sum(D(r['fees']) for r in result['orders'][:-1])),
                    liquidation_net_total_return=float(D(result['final_liquidation']['equity']) / 100000 - 1),
                    result_path=str(out.relative_to(FORK)), result_sha256=sha(out))
        results.append(stat)
        write_csv(REPORT / 'tables' / (ident + '-daily.csv'), result['daily'])
        write_csv(REPORT / 'tables' / (ident + '-orders.csv'), result['orders'])
        chunks = []
        for a in range(0, len(days) - 1, 10):
            z = min(a + 10, len(days) - 1)
            chunks.append({'start': days[a], 'end': days[z], 'sessions': z - a,
                           'net_return': float(D(result['daily'][z]['equity']) / D(result['daily'][a]['equity']) - 1)})
        write_csv(REPORT / 'tables' / (ident + '-ten-session.csv'), chunks)
        if case == {'bps': 10, 'delay': 0}:
            primary = result
        print('X6 COMPLETE', ident, stat['net_total_return'], stat['sharpe_rf0'], flush=True)
    def returns(account):
        nav = np.array([float(r['equity']) for r in account['daily']])
        return nav[1:] / nav[:-1] - 1
    diff = (returns(primary) - returns(reference))[:, None]
    inference = []
    for block in reg['inference']['blocks']:
        point, interval, p = circular_intervals(diff, block, 5000, 20260907)
        inference.append({'block_sessions': block, 'annualized_mean_net_difference': float(point[0]),
                          'ci95_lower': float(interval[0, 0]), 'ci95_upper': float(interval[1, 0]),
                          'p_two_sided': float(p[0]), 'p_bonferroni25': min(1., float(p[0]) * 25)})
    atomic_write_json(REPORT / 'x6-results.json', {'status': 'COMPLETE', 'registration_sha256': digest(reg),
                       'results': results, 'primary_inference': inference, 'always_long_whole_account_parity': True,
                       'prefix_checks_passed': True, 'brokerage_account': False, 'formal_purchase_enabled': False})
    write_csv(REPORT / 'tables/x6-comparison.csv', results)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('stage', choices=['register', 'run'])
    a = p.parse_args()
    register() if a.stage == 'register' else run()
