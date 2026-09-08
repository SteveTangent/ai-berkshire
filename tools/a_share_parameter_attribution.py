"""Attribute selected saved accounts; prove instrumentation leaves results equal."""
import argparse
from collections import defaultdict
from pathlib import Path
import hashlib
import a_share_portfolio_parameter_search as S
from a_share_portfolio_industry_diagnostic import asset_by_symbol
from a_share_portfolio_parameter_analysis import export_gzip_csv
from a_share_portfolio_io import atomic_write_json,read_json,read_gzip_json
from a_share_portfolio_run import write_csv


def run(config):
    x=S.load_inputs(config);selection=read_json(x['work']/'selection.json')
    comparison=read_json(x['work']/'grid-comparison.json')
    ids=list(dict.fromkeys([S.parameter_id(S.BASE_PARAMETERS),selection['recommended']['parameter_id'],selection['retrospective_max_return']]))
    stats={s['parameter_id']:s for s in comparison['summaries'] if int(s['slippage_bps'])==5}
    original=S.SearchAccount;allrows=[];checks=[]
    for ident in ids:
        rows=[];p=stats[ident]['parameters'];saved=read_gzip_json(x['work']/stats[ident]['result_path'])
        class Trace(original):
            def opening(self,day,targets):
                self._order_start=len(self.orders)
                self._pre=[(e['activated'],e['paid'],e['deferred_sale_tax']) for e in self.distributions]
                super().opening(day,targets)

            def closing(self,day):
                super().closing(day)
                if day>saved['last_mark']['day']:return
                previous=getattr(self,'_previous_assets',{})
                oldnav=getattr(self,'_previous_nav',S.D(x['policy']['capital']['initial_cny']))
                cash=defaultdict(lambda:S.D(0));fees=defaultdict(lambda:S.D(0))
                for o in self.orders[self._order_start:]:
                    if not o['filled_qty']:continue
                    s=o['symbol'];sign=1 if o['side']=='BUY' else -1
                    cash[s]-=sign*o['notional']+o['fees']['total']+o['dividend_tax']
                    fees[s]+=o['fees']['total']
                for i,e in enumerate(self.distributions):
                    active,paid,deferred=self._pre[i] if i<len(self._pre) else (False,False,S.D(0))
                    if e['paid'] and not paid:cash[e['symbol']]+=e['gross_cash']
                    if e['activated'] and not active:cash[e['symbol']]-=deferred
                assets=asset_by_symbol(self,day);total=S.D(0)
                ctx=getattr(self,'_context',None)
                for s in sorted(set(assets)|set(previous)|set(cash)):
                    pnl=assets.get(s,S.D(0))-previous.get(s,S.D(0))+cash.get(s,S.D(0))
                    if not(pnl or assets.get(s) or previous.get(s)):continue
                    assert ctx is not None
                    rows.append({'parameter_id':ident,'slippage_bps':5,'day':day,'symbol':s,**ctx['industry'][s],
                        'regime':ctx['regime'],'net_pnl_cny':pnl,'trading_cost_cny':fees[s]})
                    total+=pnl
                assert total==self.daily[-1]['equity']-oldnav,(ident,day,total,self.daily[-1]['equity']-oldnav)
                self._previous_assets=dict(assets);self._previous_nav=self.daily[-1]['equity']
                if day in x['context']:self._context=x['context'][day]
        S.SearchAccount=Trace
        try:result=S.simulate(x,p,5)
        finally:S.SearchAccount=original
        for key in ('daily','orders','actions','last_mark','final_liquidation','review_decisions'):
            assert result[key]==saved[key],(ident,key)
        total=sum((r['net_pnl_cny'] for r in rows),S.D(0))
        assert total==S.D(saved['last_mark']['equity'])-S.D(x['policy']['capital']['initial_cny'])
        checks.append({'parameter_id':ident,'status':'EXACT_REPLAY_AND_DAILY_PNL_RECONCILED',
            'net_pnl_cny':str(total),'source_result':stats[ident]['result_path'],
            'source_result_file_sha256':stats[ident]['result_file_sha256']})
        allrows.extend(rows);print('Attributed',ident,total,flush=True)
    aggregates={}
    for group in ('symbol','industry_code','regime'):
        totals=defaultdict(lambda:{'net_pnl_cny':S.D(0),'trading_cost_cny':S.D(0),'symbols':set()})
        for r in allrows:
            a=totals[(r['parameter_id'],r[group])]
            for field in ('net_pnl_cny','trading_cost_cny'):a[field]+=r[field]
            a['symbols'].add(r['symbol'])
            if group=='industry_code':a['industry_name']=r['industry_name']
        aggregates[group]=[{'parameter_id':p,group:key,**{k:(len(v) if k=='symbols' else str(v) if isinstance(v,S.D) else v) for k,v in value.items()}} for (p,key),value in totals.items()]
        write_csv(x['report']/f'selected-{group}-attribution.csv',aggregates[group])
    atomic_write_json(x['report']/'selected-attribution.json',S.P.plain(aggregates))
    export_gzip_csv(x['report']/'selected-daily-attribution.csv.gz',S.P.plain(allrows))
    atomic_write_json(x['report']/'attribution-verification.json',{'checks':checks,'program_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'interpretation':'Account profit contributions, not industry-index returns or causal sentiment effects. Regime uses preceding available review context. Trading expenses exclude dividend tax, already in net PnL; adding them back describes this realized path, not a zero-cost counterfactual.'})

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);run(p.parse_args().config)
