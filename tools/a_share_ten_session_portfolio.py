"""Causal ten-session portfolios with raw-price settlement and a daily ledger.

This is a user-approved deterministic fork extension, not a full Agent run.
Share lots persist across reviews. Corporate action rights are fixed at record
close; receivables, unlisted shares and deferred dividend taxes remain explicit.
"""
from __future__ import annotations

from collections import defaultdict
from copy import copy, deepcopy
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_FLOOR
import statistics

import a_share_candidate_event_study as E

D = Decimal
ZERO = D(0)


def plain(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(v) for v in value]
    return value


def protocol(policy, slippage=None):
    costs = policy['costs']
    return {
        'commission_rate': costs['commission_rate'], 'minimum_commission': costs['minimum_commission_cny'],
        'slippage_bps': str(slippage or costs['slippage_bps_per_side']),
        'transfer_fee_rates': [{'effective_from': '20000101', 'rate': costs['transfer_fee_before_20220429']},
                               {'effective_from': '20220429', 'rate': costs['transfer_fee_from_20220429']}],
        'sell_stamp_tax_rates': [{'effective_from': '20000101', 'rate': costs['sell_stamp_duty_before_20230828']},
                                {'effective_from': '20230828', 'rate': costs['sell_stamp_duty_from_20230828']}],
        'dividend_tax_effective_from': '20150908',
        'dividend_tax_rates': {'up_to_one_month': '0.2', 'up_to_one_year': '0.1', 'over_one_year': '0'},
    }


def causal_signals(rows):
    """Only a row's prefix can affect its signal; scale invariant price features."""
    result, closes, amounts, returns = {}, [], [], []
    ema10 = ema20 = None
    previous_below10 = previous_below20 = False
    for row in rows:
        if str(row.get('trade_status', '1')) == '0':
            continue  # Provider-evidenced suspension; no available traded close.
        E._need(row.get('amount_cny') is not None, 'TRADED_SIGNAL_AMOUNT_MISSING', row['trade_date'])
        close, amount = float(row['close']), float(row['amount_cny'])
        if close <= 0 or amount <= 0:
            continue
        ema10 = close if ema10 is None else ema10 + (close - ema10) * 2 / 11
        ema20 = close if ema20 is None else ema20 + (close - ema20) * 2 / 21
        below10, below20 = close < ema10, close < ema20
        entry = len(returns) >= 60 and close > max(closes[-20:]) and (
            statistics.pstdev(returns[-20:]) < statistics.pstdev(returns[-60:])
        ) and amount >= statistics.median(amounts[-20:])
        result[row['trade_date']] = {
            'close': close, 'ema10': ema10, 'ema20': ema20, 'entry': bool(entry),
            'exit': below20 and previous_below20, 'reduce': below10 and previous_below10,
        }
        if closes:
            returns.append(close / closes[-1] - 1)
        closes.append(close)
        amounts.append(amount)
        previous_below10, previous_below20 = below10, below20
    return result


class Account:
    def __init__(self, policy, arm, data, signals, approved_facts=None, slippage=None):
        self.policy, self.arm, self.data, self.signals = policy, arm, data, signals
        self.fees = protocol(policy, slippage)
        self.proofs = approved_facts or {}
        self.cash = D(policy['capital']['initial_cny'])
        self.lots, self.distributions, self.orders, self.daily, self.action_audit = [], [], [], [], []
        self.last, self.position_basis, self.promoted, self.pending = {}, {}, {}, {}
        self.pending_reductions = {}
        self.index = {s: {api: E._index(sec[api], s, api, multiple=api == 'suspend_d')
                          for api in ('daily', 'stk_limit', 'suspend_d')}
                      for s, sec in data['securities'].items()}
        self.record_actions = defaultdict(list)
        for symbol, security in data['securities'].items():
            E._coverage(security, 'dividend', data['calendar_sessions'][0])
            for raw in security['dividend']:
                if raw.get('div_proc') == '实施':
                    E._day(raw.get('record_date'), 'record_date')
                    self.record_actions[raw['record_date']].append((symbol, raw))
        self.cost_total = ZERO
        self.tax_paid = ZERO
        self.next_lot_id = 1
        self._seen_record_actions = set()

    def holdings(self):
        values = defaultdict(lambda: ZERO)
        for lot in self.lots:
            if lot['qty'] > 0:
                values[lot['symbol']] += lot['qty']
        return dict(values)

    def new_lot(self, symbol, qty, acquired, tradable, origin='purchase'):
        lot = {'id': self.next_lot_id, 'symbol': symbol, 'qty': qty,
               'acquired': acquired, 'tradable': tradable, 'origin': origin}
        self.next_lot_id += 1
        self.lots.append(lot)
        return lot

    def action_at_record(self, symbol, raw, day):
        entitled = [lot for lot in self.lots if lot['symbol'] == symbol and lot['qty'] > 0]
        if not entitled:
            return
        identity = (symbol, raw['ex_date'])
        assert identity not in self._seen_record_actions, f'DUPLICATE_ACTION:{identity}'
        self._seen_record_actions.add(identity)
        security = {**self.data['securities'][symbol], 'dividend': [raw]}
        action = E._actions(security, symbol, day, raw['ex_date'], self.proofs.get(symbol, {}))[0]
        proof = action['evidence']
        bonus = action['stk_bo_rate'] or ZERO
        reserve = action['stk_co_rate'] or ZERO
        if bonus > 0:
            E._need('bonus_share_taxable_value_per_share' in proof, 'BONUS_SHARE_TAX_BASIS_UNKNOWN', f'{symbol}:{raw["ex_date"]}')
        if reserve > 0:
            E._need(proof.get('share_premium_capital_reserve_non_taxable') is True, 'CAPITAL_RESERVE_TAX_BASIS_UNKNOWN', f'{symbol}:{raw["ex_date"]}')
        taxable = action['cash_div_tax'] + bonus * D(str(proof.get('bonus_share_taxable_value_per_share', 0)))
        total = sum((lot['qty'] for lot in entitled), ZERO)
        new_qty = total * action['stk_div']
        E._need(new_qty == new_qty.to_integral_value(), 'FRACTIONAL_ACCOUNT_ALLOCATION_UNKNOWN', f'{symbol}:{raw["ex_date"]}:{new_qty}')
        ent = {'symbol': symbol, 'record': day, 'ex': action['ex_date'],
               'pay': action['pay_date'], 'listing': action['div_listdate'],
               'gross_cash': E._money(total * action['cash_div_tax']), 'new_qty': new_qty,
               'taxbase': taxable, 'parts': [
                   {'lot_id': lot['id'], 'remaining': lot['qty'], 'acquired': lot['acquired']}
                   for lot in entitled],
               'activated': False, 'paid': False, 'deferred_sale_tax': ZERO,
               'proof_sha256': E._canonical_sha256(proof),
               'raw_sha256': E._canonical_sha256(raw)}
        ent['entry_basis'] = self.position_basis.get(symbol)
        ent['reference_cash'] = action['reference_cash_div_tax']
        ent['reference_stock'] = action['reference_stk_div']
        # New shares start their own statutory holding period. This policy has
        # source evidence registered in the experiment, rather than inheriting age.
        if new_qty:
            E._need(self.data.get('new_share_holding_period_evidence_sha256') is not None,
                    'NEW_SHARE_HOLDING_PERIOD_EVIDENCE_MISSING', symbol)
        self.distributions.append(ent)
        self.action_audit.append({'symbol': symbol, 'record': day, 'ex': action['ex_date'],
                                  'entitled_shares': total, 'new_shares': new_qty,
                                  'gross_cash': ent['gross_cash'], 'raw_sha256': ent['raw_sha256'],
                                  'proof_sha256': ent['proof_sha256']})

    def settle_calendar(self, day):
        for ent in self.distributions:
            if not ent['activated'] and ent['ex'] <= day:
                ent['activated'] = True
                if ent['symbol'] in self.last:
                    self.last[ent['symbol']] = (self.last[ent['symbol']] - ent['reference_cash']) / (1 + ent['reference_stock'])
                if ent['new_qty']:
                    self.new_lot(ent['symbol'], ent['new_qty'], ent['listing'], ent['listing'], 'corporate_action')
                    self.position_basis.setdefault(ent['symbol'], ent['entry_basis'])
                    if ent['symbol'] in self.pending_reductions:
                        target, reason = self.pending_reductions[ent['symbol']]
                        self.pending_reductions[ent['symbol']] = (target * (1 + ent['reference_stock']), reason)
                self.cash -= ent['deferred_sale_tax']
                self.tax_paid += ent['deferred_sale_tax']
                ent['deferred_sale_tax'] = ZERO
            if ent['activated'] and not ent['paid'] and ent['gross_cash'] and ent['pay'] <= day:
                self.cash += ent['gross_cash']
                ent['paid'] = True

    def pending_tax(self, day):
        next_day = (datetime.strptime(day, '%Y%m%d') + timedelta(days=1)).strftime('%Y%m%d')
        total = ZERO
        for ent in self.distributions:
            if not ent['activated']:
                continue
            for part in ent['parts']:
                if part['remaining']:
                    total += E._money(part['remaining'] * ent['taxbase'] * E._dividend_tax_rate(part['acquired'], next_day, self.fees))
        return total

    def equity(self, day, prices=None):
        marks = self.last if prices is None else prices
        stock = sum((qty * marks[symbol] for symbol, qty in self.holdings().items()), ZERO)
        receivable = sum((ent['gross_cash'] for ent in self.distributions if ent['activated'] and not ent['paid']), ZERO)
        liability = self.pending_tax(day)
        return self.cash + stock + receivable - liability, stock, receivable, liability

    def trade(self, symbol, qty, day, side, reason):
        if qty <= 0:
            return ZERO
        price, failure = E._open(self.data['securities'][symbol], self.index[symbol], day, side, D('.01'))
        if price is None:
            self.orders.append({'day': day, 'symbol': symbol, 'side': side, 'requested_qty': qty,
                                'filled_qty': ZERO, 'reason': reason, 'failure': failure})
            return ZERO
        if side == 'SELL':
            available = sum((lot['qty'] for lot in self.lots if lot['symbol'] == symbol
                             and (lot['acquired'] < day or lot['origin'] == 'corporate_action')
                             and lot['tradable'] <= day), ZERO)
            qty = min(qty, available)
            if qty == 0:
                self.orders.append({'day': day, 'symbol': symbol, 'side': side, 'requested_qty': qty,
                                    'filled_qty': ZERO, 'reason': reason, 'failure': 'T_PLUS_ONE_OR_UNLISTED'})
                return ZERO
        else:
            qty = (qty / 100).to_integral_value(rounding=ROUND_FLOOR) * 100
            if self.cash > 0:
                qty = min(qty, E.affordable_lot_shares(self.cash, price, day, self.fees))
            else:
                qty = ZERO
            if qty == 0:
                self.orders.append({'day': day, 'symbol': symbol, 'side': side, 'requested_qty': qty,
                                    'filled_qty': ZERO, 'reason': reason, 'failure': 'CASH_OR_LOT_LIMIT'})
                return ZERO
        E._check_reported_volume(self.index[symbol], day, qty, side)
        notional = E._money(qty * price)
        fees = E._fees(notional, day, side, self.fees)
        tax = ZERO
        if side == 'BUY':
            self.cash -= notional + fees['total']
            self.new_lot(symbol, qty, day, day)
            if symbol not in self.position_basis:
                qfq = self.signals[symbol][day]['close']
                raw_close = D(self.index[symbol]['daily'][day]['close'])
                self.position_basis[symbol] = D(str(qfq)) * price / raw_close
                self.promoted[symbol] = False
        else:
            remaining = qty
            for lot in sorted(self.lots, key=lambda x: (x['acquired'], x['id'])):
                if lot['symbol'] != symbol or (lot['acquired'] >= day and lot['origin'] != 'corporate_action') or lot['tradable'] > day:
                    continue
                sold = min(remaining, lot['qty'])
                if sold == 0:
                    continue
                for ent in self.distributions:
                    for part in ent['parts']:
                        if part['lot_id'] == lot['id']:
                            entitled_sold = min(sold, part['remaining'])
                            part['remaining'] -= entitled_sold
                            due = E._money(entitled_sold * ent['taxbase'] * E._dividend_tax_rate(part['acquired'], day, self.fees))
                            if ent['activated']:
                                tax += due
                            else:
                                ent['deferred_sale_tax'] += due
                lot['qty'] -= sold
                remaining -= sold
                if remaining == 0:
                    break
            assert remaining == 0
            self.cash += notional - fees['total'] - tax
            self.tax_paid += tax
            if symbol not in self.holdings():
                self.position_basis.pop(symbol, None)
                self.promoted.pop(symbol, None)
        self.cost_total += fees['total']
        E._need(self.cash >= 0, 'NEGATIVE_CASH', f'{day}:{symbol}')
        self.orders.append({'day': day, 'symbol': symbol, 'side': side, 'filled_qty': qty,
                            'price': price, 'notional': notional, 'fees': fees, 'dividend_tax': tax,
                            'cash_after': self.cash, 'reason': reason, 'failure': None})
        return qty

    def review(self, day, selected):
        """Create target weights at the signal close. No future raw prices read."""
        assert len(selected) == len(set(selected)) <= 10
        weights, reasons = {}, {}
        held = self.holdings()
        for symbol in held:
            if symbol not in selected:
                self.pending[symbol] = 'RANKING_EXIT'
        for symbol in selected:
            signal = self.signals.get(symbol, {}).get(day)
            E._need(signal is not None, 'REVIEW_SIGNAL_MISSING', f'{day}:{symbol}')
            if self.arm['trend_exit'] and signal['exit']:
                if symbol in held:
                    self.pending[symbol] = 'EMA20_EXIT'
                continue
            if symbol in self.pending:
                continue
            if symbol not in held and self.arm['entry_filter'] and not signal['entry']:
                continue
            weight = D('.10') if self.arm['sizing'] == 'FULL' else D('.05')
            reason = 'TARGET_REVIEW'
            if self.arm['sizing'] == 'PYRAMID' and symbol in held:
                gain = D(str(signal['close'])) / self.position_basis[symbol] - 1
                qualify = gain >= D('.05') and signal['close'] > signal['ema20']
                if self.arm['reduce'] and signal['reduce'] and self.promoted.get(symbol):
                    self.promoted[symbol] = False
                    reason = 'EMA10_REDUCE'
                elif qualify:
                    self.promoted[symbol] = True
                    reason = 'PROFIT_PYRAMID'
                if self.promoted.get(symbol):
                    weight = D('.10')
                # Stored explicitly for execution: a losing retained position is
                # never topped back up simply because its target weight fell.
                if gain <= 0:
                    reason = 'NO_AVERAGE_DOWN'
            weights[symbol], reasons[symbol] = weight, reason
        return weights, reasons

    def opening(self, day, targets):
        self.settle_calendar(day)
        marks = dict(self.last)
        for symbol in self.holdings():
            row = self.index[symbol]['daily'].get(day)
            if row is not None:
                bar = E._bar(row, day)
                if symbol in self.last:
                    E._need(abs(bar['pre_close'] - self.last[symbol]) <= D('.01'),
                            'UNEXPLAINED_REFERENCE_PRICE_CHANGE', f'{symbol}:{day}:expected={self.last[symbol]};raw={bar["pre_close"]}')
                marks[symbol] = bar['open']
        nav = self.equity(day, marks)[0]
        for symbol, reason in list(self.pending.items()):
            qty = self.holdings().get(symbol, ZERO)
            if qty:
                self.trade(symbol, qty, day, 'SELL', reason)
            if symbol not in self.holdings():
                self.pending.pop(symbol, None)
                self.pending_reductions.pop(symbol, None)
        for symbol, (target, reason) in list(self.pending_reductions.items()):
            if symbol in self.pending:
                continue
            qty = self.holdings().get(symbol, ZERO)
            excess = ((qty - target) / 100).to_integral_value(rounding=ROUND_FLOOR) * 100
            if excess > 0:
                self.trade(symbol, excess, day, 'SELL', reason + '_RETRY')
            if self.holdings().get(symbol, ZERO) - target < 100:
                self.pending_reductions.pop(symbol, None)
        if targets is None:
            return
        weights, reasons = targets
        quantities = {}
        for symbol, weight in weights.items():
            # Opening notional sizing is an explicit bar-simulation convention.
            # It does not claim access to an executable auction quotation.
            raw = self.index[symbol]['daily'].get(day)
            suspended, _ = E._suspension(self.index[symbol]['suspend_d'].get(day, []), day)
            if raw is None or suspended:
                self.orders.append({'day': day, 'symbol': symbol, 'side': 'BUY', 'filled_qty': ZERO,
                                    'reason': reasons[symbol], 'failure': 'OPEN_NOT_BUYABLE'})
                continue
            price = E._bar(raw, day)['open']
            quantities[symbol] = E.affordable_lot_shares(nav * weight, price, day, self.fees)
        for symbol, target in quantities.items():
            qty = self.holdings().get(symbol, ZERO)
            excess = ((qty - target) / 100).to_integral_value(rounding=ROUND_FLOOR) * 100
            if excess > 0:
                self.trade(symbol, excess, day, 'SELL', reasons[symbol])
                if self.holdings().get(symbol, ZERO) - target >= 100:
                    self.pending_reductions[symbol] = (target, reasons[symbol])
        for symbol, target in quantities.items():
            held = self.holdings()
            if symbol in self.pending or symbol in self.pending_reductions or (symbol not in held and len(held) >= 10):
                continue
            missing = target - held.get(symbol, ZERO)
            if missing > 0 and reasons[symbol] != 'NO_AVERAGE_DOWN':
                self.trade(symbol, missing, day, 'BUY', reasons[symbol])

    def closing(self, day):
        stale = []
        for symbol in self.holdings():
            raw = self.index[symbol]['daily'].get(day)
            if raw is None:
                _, full = E._suspension(self.index[symbol]['suspend_d'].get(day, []), day)
                E._need(full and symbol in self.last, 'HELD_MARK_MISSING_WITHOUT_SUSPENSION', f'{day}:{symbol}')
                stale.append(symbol)
            else:
                self.last[symbol] = E._bar(raw, day)['close']
            terminal = self.data.get('terminal_dates', {}).get(symbol)
            E._need(terminal is None or day < terminal, 'TERMINAL_RECOVERY_UNRESOLVED', f'{day}:{symbol}')
        for symbol, raw in self.record_actions.get(day, []):
            self.action_at_record(symbol, raw, day)
        equity, stock, receivable, tax = self.equity(day)
        E._need(equity > 0 and self.cash >= 0 and len(self.holdings()) <= 10, 'ACCOUNT_INVARIANT', day)
        self.daily.append({'day': day, 'equity': equity, 'cash': self.cash, 'stock_value': stock,
                           'cash_receivable': receivable, 'estimated_liquidation_dividend_tax': tax,
                           'positions': self.holdings(), 'stale_symbols': stale,
                           'trading_costs_cumulative': self.cost_total, 'dividend_tax_paid': self.tax_paid})
        if self.arm['trend_exit']:
            for symbol in self.holdings():
                if self.signals.get(symbol, {}).get(day, {}).get('exit'):
                    self.pending[symbol] = 'EMA20_EXIT'


def simulate(policy, arm, data, signals, frozen, approved_facts=None, slippage=None):
    account = Account(policy, arm, data, signals, approved_facts, slippage)
    calendar = data['calendar_sessions']
    days = sorted(frozen)
    indexes = [calendar.index(day) for day in days]
    assert all(b-a == 10 for a, b in zip(indexes, indexes[1:])), 'NON_TEN_SESSION_GRID'
    assert indexes[-1] + 11 < len(calendar), 'FINAL_TEN_SESSION_PATH_INCOMPLETE'
    start, end = indexes[0], indexes[-1] + 10
    targets = None
    for day in calendar[start:end+1]:
        account.opening(day, targets)
        account.closing(day)
        targets = account.review(day, frozen[day][arm['selector']]) if day in frozen else None
    marked = deepcopy(account.daily[-1])
    liquidation_day = calendar[end+1]
    liquidation = copy(account)
    for field in ('lots','distributions','orders','daily','action_audit','last',
                  'position_basis','promoted','pending','pending_reductions'):
        setattr(liquidation, field, deepcopy(getattr(account, field)))
    liquidation.pending = dict.fromkeys(liquidation.holdings(), 'FINAL_LIQUIDATION')
    liquidation.opening(liquidation_day, None)
    liquidation.closing(liquidation_day)
    result = {
        'schema': 'BerkshireTenSessionAccount.v1', 'arm': arm,
        'status': 'COMPLETE_HISTORICAL_SIMULATION', 'slippage_bps': account.fees['slippage_bps'],
        'first_signal': days[0], 'last_signal': days[-1], 'last_mark': marked,
        'daily': account.daily, 'orders': account.orders, 'actions': account.action_audit,
        'final_liquidation': {'day': liquidation_day, 'nav': liquidation.daily[-1],
                              'remaining_positions': liquidation.holdings(),
                              'orders': liquidation.orders[len(account.orders):],
                              'fully_executable': not liquidation.holdings()},
        'formal_purchase_enabled': False, 'actual_brokerage_returns': False,
    }
    return plain(result)
