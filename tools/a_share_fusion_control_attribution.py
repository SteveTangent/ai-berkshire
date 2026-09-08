"""Instrument sealed controls without changing any account action or mark."""
from collections import defaultdict
from decimal import Decimal as D

import a_share_portfolio_parameter_search as legacy
import a_share_ten_session_portfolio as P
from a_share_fusion_account import asset_values,settlement_cashflows
from a_share_fusion_prepare import FORK,WORK,REPORT,sha
from a_share_portfolio_io import read_gzip_json,atomic_write_json,write_gzip_json,digest


def run():
    x=legacy.load_inputs(FORK/'config/a_share_portfolio_parameter_search_20260906_v7.json')
    settings={'C0':{'review_sessions':10,'retain_rank':20,'industry_cap':None,'rebalance':'TARGET'},
        'C1':{'review_sessions':20,'retain_rank':20,'industry_cap':2,'rebalance':'KEEP_SHARES'}}
    receipts=[]
    for name,params in settings.items():
        instances=[];base=legacy.SearchAccount
        class Instrumented(base):
            def __init__(self,*args,**kwargs):
                super().__init__(*args,**kwargs)
                self.audit_assets={};self.audit_equity=D(100000);self.audit_rows=[];instances.append(self)
            def opening(self,day,targets):
                if day<='20260317':
                    self.audit_flows=settlement_cashflows(self,day);self.audit_order_start=len(self.orders)
                return super().opening(day,targets)
            def closing(self,day):
                super().closing(day)
                if day>'20260317':return
                flows=self.audit_flows
                for order in self.orders[self.audit_order_start:]:
                    if order['filled_qty']:
                        flows[order['symbol']]+=(order['notional'] if order['side']=='SELL' else -order['notional'])-order['fees']['total']-order['dividend_tax']
                assets=asset_values(self,day)
                pnl={s:assets.get(s,D(0))-self.audit_assets.get(s,D(0))+flows.get(s,D(0))
                    for s in assets.keys()|self.audit_assets.keys()|flows.keys()}
                assert sum(pnl.values(),D(0))==self.daily[-1]['equity']-self.audit_equity
                self.audit_rows.extend({'day':day,'symbol':s,'pnl_cny':v,'asset_end_cny':assets.get(s,D(0)),
                    'cashflow_cny':flows.get(s,D(0))} for s,v in sorted(pnl.items()))
                self.audit_assets=dict(assets);self.audit_equity=self.daily[-1]['equity']
        try:
            legacy.SearchAccount=Instrumented
            result=legacy.simulate(x,params,10)
        finally:legacy.SearchAccount=base
        reference_path=WORK/'controls'/f'{name}-10bps.json.gz';reference=read_gzip_json(reference_path)
        for key in ('daily','orders','actions','last_mark','final_liquidation','review_decisions'):
            assert result[key]==reference[key],(name,key,'INSTRUMENTATION_CHANGED_ACCOUNT')
        result['attributions']=P.plain(instances[0].audit_rows)
        output=WORK/'control-attribution'/f'{name}-10bps.json.gz';assert not output.exists();write_gzip_json(output,result)
        receipts.append({'arm':name,'original_path':str(reference_path.relative_to(FORK)),'original_sha256':sha(reference_path),
            'instrumented_path':str(output.relative_to(FORK)),'instrumented_sha256':sha(output),'whole_account_parity':True,
            'attribution_reconciles_daily_and_total':True,'script_sha256':sha(__file__)})
        print('CONTROL ATTRIBUTION VERIFIED',name,len(result['attributions']),flush=True)
    atomic_write_json(REPORT/'control-attribution-parity.json',receipts)


if __name__=='__main__':run()
