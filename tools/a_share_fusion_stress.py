"""Fixed execution stress over frozen signals, using the unchanged settlement ledger."""
from contextlib import contextmanager
from copy import deepcopy

import a_share_fusion_account as fusion
import a_share_portfolio_parameter_search as legacy


class DelayMixin:
    extra_sessions=0

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.session_index={d:i for i,d in enumerate(self.data['calendar_sessions'])}
        self.target_queue={};self.exit_due={}

    def opening(self,day,targets):
        # Terminal liquidation is a separately reported common next-open mark,
        # not an extra opportunity to trade the strategy beyond its fixed end.
        if day>self.strategy_end:
            return super().opening(day,None)
        i=self.session_index[day]
        if targets is not None:
            due=i+self.extra_sessions
            assert due not in self.target_queue
            self.target_queue[due]=deepcopy(targets)
        matured=self.target_queue.pop(i,None)
        original=dict(self.pending)
        self.exit_due={s:due for s,due in self.exit_due.items() if s in original}
        for s in original:self.exit_due.setdefault(s,i+self.extra_sessions)
        future={s:r for s,r in original.items() if self.exit_due[s]>i}
        self.pending={s:r for s,r in original.items() if s not in future}
        if matured is not None:
            weights,reasons=matured
            # Queued entries cannot add to a now-held position or buy a stock
            # already waiting to exit. Slot/cash checks remain in the ledger.
            held=self.holdings()
            weights={s:w for s,w in weights.items() if s not in original and s not in held}
            matured=(weights,{s:reasons[s] for s in weights})
        try:
            return super().opening(day,matured)
        finally:
            self.pending={**future,**self.pending}
            self.exit_due={s:due for s,due in self.exit_due.items() if s in self.pending}


@contextmanager
def delayed_classes(extra_sessions,strategy_end,legacy_account=False):
    """Single-process adapter injection; no source file or signal is modified."""
    assert extra_sessions in (0,1,2)
    module=legacy if legacy_account else fusion
    names=('SearchAccount',) if legacy_account else ('SearchAccount','EventAccount')
    originals={n:getattr(module,n) for n in names}
    try:
        for name,base in originals.items():
            setattr(module,name,type('Delayed'+name,(DelayMixin,base),{'extra_sessions':extra_sessions,'strategy_end':strategy_end}))
        yield
    finally:
        for name,base in originals.items():setattr(module,name,base)


def simulate(*args,extra_sessions=0,**kwargs):
    end=args[8] if len(args)>8 else kwargs['end']
    with delayed_classes(extra_sessions,end):return fusion.simulate(*args,**kwargs)


def simulate_legacy(*args,extra_sessions=0,**kwargs):
    inputs=args[0] if args else kwargs['inputs'];calendar=inputs['data']['calendar_sessions']
    end=calendar[calendar.index(max(inputs['frozen']))+10]
    with delayed_classes(extra_sessions,end,True):return legacy.simulate(*args,**kwargs)
