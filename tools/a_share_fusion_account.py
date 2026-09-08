"""Small execution adapters; settlement remains in the audited fork ledger."""
from copy import copy, deepcopy
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal

import a_share_ten_session_portfolio as P
from a_share_fusion_signals import buffered_targets
from a_share_portfolio_parameter_search import SearchAccount

D = Decimal
ARM = {'id':'FUSION', 'selector':'FUSION', 'entry_filter':False,
       'trend_exit':False, 'sizing':'FULL', 'reduce':False}
Q_PARAMETERS = {'review_sessions':20,'retain_rank':20,'industry_cap':2,'rebalance':'KEEP_SHARES'}


def asset_values(account, day):
    result=defaultdict(lambda:D(0))
    for s,q in account.holdings().items():result[s]+=q*account.last[s]
    next_day=(datetime.strptime(day,'%Y%m%d')+timedelta(days=1)).strftime('%Y%m%d')
    for ent in account.distributions:
        if not ent['activated']:continue
        if not ent['paid']:result[ent['symbol']]+=ent['gross_cash']
        for part in ent['parts']:
            if part['remaining']:
                result[ent['symbol']]-=P.E._money(part['remaining']*ent['taxbase']*P.E._dividend_tax_rate(part['acquired'],next_day,account.fees))
    return result


def settlement_cashflows(account, day):
    result=defaultdict(lambda:D(0))
    for ent in account.distributions:
        if not ent['activated'] and ent['ex']<=day:result[ent['symbol']]-=ent['deferred_sale_tax']
        if ent['ex']<=day and not ent['paid'] and ent['gross_cash'] and ent['pay']<=day:
            result[ent['symbol']]+=ent['gross_cash']
    return result


class EventAccount(P.Account):
    def closing(self, day):
        super().closing(day)
        for s in self.holdings():
            signal = self.signals.get(s,{}).get(day)
            if signal is None:
                continue
            if D(str(signal['close'])) <= self.position_basis[s] * D('.92'):
                self.pending.setdefault(s,'LOSS_8PCT_CLOSE_TRIGGER')
            elif signal['exit']:
                self.pending.setdefault(s,'TWO_CLOSES_BELOW_EMA20')

    def opportunities(self, day, ranking):
        assert len(ranking)==len(set(ranking))
        held = self.holdings()
        # Pending sales occupy slots until filled. No same-open sale/re-entry,
        # no same-open anticipated exit proceeds used to promise an extra slot.
        selected = [s for s in ranking if s not in held and s not in self.pending
                    and not self.signals.get(s,{}).get(day,{}).get('exit',True)]
        selected = selected[:max(0,10-len(held))]
        return ({s:D('.1') for s in selected},{s:'CAUSAL_EVENT_ENTRY' for s in selected})


def simulate(arm_id, policy, data, signals, facts, periods, slippage, start, end, liquidation_day):
    is_q = arm_id.startswith('Q') or arm_id=='C1_Q_MATCH'
    cls = SearchAccount if is_q else EventAccount
    account = cls(policy,{**ARM,'id':arm_id},data,signals,facts,str(slippage))
    decisions = []
    attributions=[]
    previous_assets={}
    previous_equity=D(policy['capital']['initial_cny'])
    targets = None
    byday = {p['day']:p for p in periods}
    qdays = [p['day'] for p in periods if 'Q1' in p['entries']]
    qreviews = set(qdays[::2])
    for day in data['calendar_sessions']:
        if day<start:continue
        if day>end:break
        cashflows=settlement_cashflows(account,day)
        order_start=len(account.orders)
        try:
            account.opening(day,targets)
            account.closing(day)
        except Exception as exc:
            exc.partial_account=P.plain({'day':day,'daily':account.daily,'orders':account.orders,'actions':account.action_audit,
                'status':'INCOMPLETE_NOT_A_COMPARABLE_RETURN'})
            raise
        for o in account.orders[order_start:]:
            if o['filled_qty']:
                cashflows[o['symbol']]+=(o['notional'] if o['side']=='SELL' else -o['notional'])-o['fees']['total']-o['dividend_tax']
        assets=asset_values(account,day)
        pnl={s:assets.get(s,D(0))-previous_assets.get(s,D(0))+cashflows.get(s,D(0))
             for s in assets.keys()|previous_assets.keys()|cashflows.keys()}
        assert sum(pnl.values(),D(0))==account.daily[-1]['equity']-previous_equity,(day,'ATTRIBUTION_DOES_NOT_RECONCILE')
        attributions.extend({'day':day,'symbol':s,'pnl_cny':value,'asset_end_cny':assets.get(s,D(0)),
                             'cashflow_cny':cashflows.get(s,D(0))} for s,value in sorted(pnl.items()))
        previous_assets=dict(assets);previous_equity=account.daily[-1]['equity']
        targets = None
        if day==end:continue
        p = byday[day]
        if arm_id not in p['entries'] or (is_q and day not in qreviews):continue
        ranking = p['entries'][arm_id]
        if is_q:
            selected = buffered_targets(account.holdings(),ranking,p['industry'])
            targets = account.review_parameters(day,selected,Q_PARAMETERS)
        else:
            targets = account.opportunities(day,ranking)
            selected = list(targets[0])
        decisions.append({'day':day,'opportunities':ranking,'held_before_review':list(account.holdings()),
                          'next_open_targets':selected,'pending_exits':dict(account.pending)})
    marked = deepcopy(account.daily[-1])
    liq = copy(account)
    for field in ('lots','distributions','orders','daily','action_audit','last','position_basis',
                  'promoted','pending','pending_reductions','_seen_record_actions'):
        setattr(liq,field,deepcopy(getattr(account,field)))
    liq.pending = dict.fromkeys(liq.holdings(),'FINAL_LIQUIDATION')
    liq.opening(liquidation_day,None)
    liq.closing(liquidation_day)
    return P.plain({'schema':'BerkshireFusionAccount.v1','arm':account.arm,
        'status':'COMPLETE_HISTORICAL_SIMULATION','slippage_bps':account.fees['slippage_bps'],
        'first_signal':start,'last_signal':decisions[-1]['day'] if decisions else None,
        'last_mark':marked,'daily':account.daily,'orders':account.orders,'actions':account.action_audit,
        'attributions':attributions,
        'review_decisions':decisions,'final_liquidation':{'day':liquidation_day,'nav':liq.daily[-1],
            'remaining_positions':liq.holdings(),'orders':liq.orders[len(account.orders):],
            'fully_executable':not liq.holdings()},
        'formal_purchase_enabled':False,'actual_brokerage_returns':False,'outcome_informed_development':True})
