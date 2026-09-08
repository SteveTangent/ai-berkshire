"""Causal signal adapters for the approved September 2026 comparison.

These are public-method-inspired research challengers inside the approved fork,
not private champion replicas or an Agent decision. This module has no I/O.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import math
import statistics

import numpy as np
import pandas as pd


def features(rows, sessions):
    """Calendar-aligned features; only explicit suspensions may carry a close.

    qfq OHLC is used solely for homogeneous price ratios/ranks. Raw VWAP is
    supplied separately. Amount and share volume are never qfq-adjusted.
    """
    frame = pd.DataFrame(rows).set_index('trade_date').reindex(sessions)
    traded = frame.trade_status.eq(1) & frame.amount_cny.gt(0) & frame.close.gt(0)
    suspended = frame.trade_status.eq(0)
    last_close = frame.close.where(traded).ffill()
    for col in ('open', 'high', 'low', 'close'):
        frame[col] = frame[col].where(traded).mask(suspended, last_close)
    amount = frame.amount_cny.where(traded).mask(suspended, 0)
    c, h, l = frame.close, frame.high, frame.low
    out = pd.DataFrame(index=frame.index)
    out['close'], out['traded'], out['is_st'] = c, traded, frame.is_st
    out['amount'], out['volume'] = amount, frame.volume.where(traded)
    for n in (10, 60, 120):
        out[f'return{n}'] = c / c.shift(n) - 1
        # An unknown intermediate bar cannot be bridged silently.
        out.loc[c.rolling(n + 1).count().ne(n + 1), f'return{n}'] = np.nan
    for n in (50, 60, 150, 200):
        out[f'sma{n}'] = c.rolling(n).mean()
    out['sma50_lag20'] = out.sma50.shift(20)
    # EMA updates only on observed traded closes, matching the existing engine.
    for n in (9, 20, 21, 50):
        out[f'ema{n}'] = c.where(traded).dropna().ewm(span=n, adjust=False).mean().reindex(frame.index).ffill()
    below = c[traded] < out.ema20[traded]
    out['exit'] = (below & below.shift(1, fill_value=False)).reindex(frame.index, fill_value=False)
    out['liquidity20'] = amount.rolling(20).median()
    recent = amount.where(amount > 0).rolling(5, min_periods=4).median()
    prior = amount.where(amount > 0).shift(5).rolling(20, min_periods=15).median()
    out['amount_ratio'] = recent / prior
    out['pivot_gap'] = c / h.shift(1).rolling(20).max() - 1
    out['base_depth'] = 1 - l.rolling(20).min() / h.rolling(20).max()
    r20 = h.rolling(20).max() - l.rolling(20).min()
    r5 = h.rolling(5).max() - l.rolling(5).min()
    out['compression'] = (r5 / r20).mask(r20.eq(0), 0)
    out['base_ready'] = (traded & c.gt(out.sma50) & out.sma50.gt(out.sma150)
        & out.sma50.gt(out.sma50_lag20) & out.base_depth.le(.20)
        & out.compression.le(.55) & out.pivot_gap.between(-.05, 0)
        & out.amount_ratio.le(.85))
    return out


def peer_returns(values, industries, minimum=5):
    """Leave-one-out peer medians; missing classifications never form a sector."""
    groups = defaultdict(dict)
    for s, value in values.items():
        code = industries.get(s)
        if code and code != 'UNKNOWN' and math.isfinite(value):
            groups[code][s] = value
    result = {}
    for group in groups.values():
        if len(group) <= minimum:
            continue
        for s in group:
            result[s] = statistics.median(v for other, v in group.items() if other != s)
    return result


def quality_rankings(day_features, native, industries):
    valid = {s: day_features[s] for s in native if s in day_features
        and day_features[s]['traded']
        and all(math.isfinite(day_features[s][k]) for k in ('return10', 'return60', 'sma60'))}
    p10 = peer_returns({s: r['return10'] for s, r in valid.items()}, industries)
    p60 = peer_returns({s: r['return60'] for s, r in valid.items()}, industries)
    common = sorted(p10.keys() & p60.keys())
    relative = {s: {'R10': valid[s]['return10'] - p10[s],
                    'R60': valid[s]['return60'] - p60[s]} for s in common}
    trend = [s for s in common if relative[s]['R60'] > 0
             and valid[s]['close'] > valid[s]['sma60']]
    return {'Q1': sorted(common, key=lambda s: (relative[s]['R10'], s)),
            'Q2': sorted(trend, key=lambda s: (-relative[s]['R60'], s)),
            'Q3': sorted(trend, key=lambda s: (relative[s]['R10'], s))}, relative


def buffered_targets(holdings, ranking, industries, retain=20, cap=2):
    """C1's rules generalized to natural lists shorter than twenty; no filler."""
    assert len(set(ranking)) == len(ranking)
    priority = [s for s in ranking[:retain] if s in holdings]
    priority += [s for s in ranking[:10] if s not in priority]
    selected, counts = [], Counter()
    for s in priority:
        code = industries[s]
        assert code and code != 'UNKNOWN'
        if len(selected) < 10 and (cap is None or counts[code] < cap):
            selected.append(s)
            counts[code] += 1
    return selected


def anchored_signals(rows, sessions, action_days=(), eligible_days=None):
    """Same anchor/valid days, arithmetic daily VWAP versus cumulative VWAP.

    Input OHLC is raw, volume is shares and amount is CNY. Action days end the
    signal episode; they never remove a held asset from the separate ledger.
    A used anchor stays active to prevent favourable repeated re-anchoring.
    """
    byday = {r['trade_date']: r for r in rows}
    actions = set(action_days)
    output = {'AV0': {}, 'AV1': {}}
    episodes, failures = [], []
    closes, amounts, tr = [], [], []
    ema = {9: None, 21: None, 50: None}
    active = None
    previous_close = None
    previous_refs = None
    for i, day in enumerate(sessions):
        row = byday.get(day)
        if day in actions:
            if active:
                episodes.append({**active, 'end': day, 'reason': 'CORPORATE_ACTION'})
            active = None
            # Rebase historical prices to today's exchange reference using
            # information available on this day, never a future adjustment.
            # The anchor ends; the trend history need not lose sixty sessions.
            if row is not None and previous_close is not None:
                reference = float(row['pre_close'])
                assert reference > 0
                ratio = reference / previous_close
                closes = [v*ratio for v in closes]
                tr = [v*ratio for v in tr]
                ema = {n:v*ratio if v is not None else None for n,v in ema.items()}
                previous_close = reference
            else:
                closes, amounts, tr = [], [], []
                ema = dict.fromkeys(ema)
                previous_close = None
            previous_refs = None
        if active and i - active['index'] > 20:
            episodes.append({**active, 'end': day, 'reason': 'EXPIRED'})
            active = None
            previous_refs = None
        if row is None:
            # A missing source row is unknown, not an evidenced suspension.
            if active:
                failures.append({'day': day, 'reason': 'ANCHOR_SOURCE_GAP', 'anchor': active['day']})
            active = None
            closes, amounts, tr = [], [], []
            ema = dict.fromkeys(ema)
            previous_close = previous_refs = None
            continue
        if int(row['trade_status']) == 0:
            continue
        c, h, l, amount, volume = (float(row[k]) for k in ('close', 'high', 'low', 'amount_cny', 'volume'))
        assert all(math.isfinite(v) for v in (c, h, l, amount, volume))
        assert volume > 0 and amount > 0 and 0 < l <= c <= h, 'INVALID_AV_RAW_BAR'
        daily_vwap = amount / volume
        # One cent accommodates source rounding, not a unit conversion guess.
        assert l - .01 <= daily_vwap <= h + .01, 'AMOUNT_VOLUME_NOT_SAME_ECONOMIC_UNITS'
        true_range = h - l if previous_close is None else max(h-l, abs(h-previous_close), abs(l-previous_close))
        tr.append(true_range)
        for n in ema:
            ema[n] = c if ema[n] is None else ema[n] + (c-ema[n]) * 2/(n+1)
        anchor = len(closes) >= 60 and c > max(closes[-60:]) and amount >= 2 * statistics.median(amounts[-20:])
        if active is None and anchor:
            active = {'day': day, 'index': i, 'amount': 0., 'volume': 0., 'daily_vwap_sum': 0.,
                      'valid_days': 0, 'used': {'AV0': False, 'AV1': False}}
            previous_refs = None
        if active:
            active['amount'] += amount
            active['volume'] += volume
            active['daily_vwap_sum'] += daily_vwap
            active['valid_days'] += 1
            refs = {'AV0': active['daily_vwap_sum']/active['valid_days'],
                    'AV1': active['amount']/active['volume']}
            for arm, ref in refs.items():
                qualifies = ((eligible_days is None or day in eligible_days)
                    and i > active['index'] and previous_refs is not None
                    and previous_close > previous_refs[arm] and len(tr) >= 14
                    and abs(l-ref) <= .5 * statistics.mean(tr[-14:]) and c >= ref
                    and ema[9] > ema[21] > ema[50])
                if qualifies and not active['used'][arm]:
                    output[arm][day] = {'anchor': active['day'], 'reference': ref, 'valid_days': active['valid_days']}
                    active['used'][arm] = True
            previous_refs = refs
        closes.append(c)
        amounts.append(amount)
        previous_close = c
    return output, episodes, failures
