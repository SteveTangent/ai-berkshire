"""Audit the actual report against source-bound facts, including report_audit."""
import argparse
from datetime import datetime,timezone
from pathlib import Path
import hashlib
import re
from a_share_portfolio_io import read_json,atomic_write_json
from a_share_portfolio_parameter_search import paths,FORK
from report_audit import extract_data_points,sample_points,render_verdict


def run(config_path):
    config=read_json(config_path);work,report=paths(config)
    path=report/'FINAL_REPORT.md';body=path.read_text()
    sources=read_json(report/'report-numeric-sources.json')
    points=extract_data_points(body);financial=[];metadata=[]
    selection=read_json(report/'selection.json')
    for p in points:
        if p['label'] in sources:
            source=sources[p['label']]
            assert p['reported_value']==source['published_precision_value'],p
            financial.append({**p,'fetched_value':source['published_precision_value'],
                'unrounded_source_value':source['unrounded_value'],
                'fetched_source':source['source']+'; rounded only to report precision'})
        else:
            # The upstream extractor also finds years and the first digit in
            # a parameter identifier. Validate them, then label as metadata.
            label=p['label']
            if '算法选择的参数编号' in label:
                year=label[:4];ident=selection['annual_and_full_choices'][year+'1231']['chosen']['parameter_id']
                assert p['reported_value']==int(ident[1:3])
            elif '应用年度' in label:
                assert p['reported_value']==int(label[:4])+1
            elif label=='研究完成日':assert p['reported_value']==2026
            elif label=='回测区间':assert p['reported_value']==2020
            elif label=='复核周期':assert p['reported_value']==config['grid']['review_sessions'][0]
            elif '短期选股优势' in label:assert p['reported_value']==config['shortlist_stress_slippage_bps']
            else:raise AssertionError(('Unmapped report point',p))
            metadata.append({**p,'classification':'validated parameter/date metadata, not a financial measurement'})
    assert {p['label'] for p in financial}==set(sources),'Unextracted numeric financial table cells'
    random_sample=sample_points(financial,ratio=.15,seed=20260906)
    verdict=render_verdict(financial,report_name=str(path))
    assert verdict['verdict']=='PASS'
    checks=read_json(report/'independent-metrics-verification.json')
    assert len(checks['accounts'])==259 and checks['status']=='PASS'
    targets=read_json(report/'target-boundary-verification.json')
    assert len(targets)==259 and all(r['status']=='PASS' for r in targets)
    attr=read_json(report/'attribution-verification.json')
    assert len(attr['checks'])==3
    # Verify the financial identity behind the prose, without accepting it
    # merely because the same number appears in a generated paragraph.
    baseline=next(s for s in read_json(work/'grid-comparison.json')['summaries'] if s['parameter_id']=='D10_R20_C0_TARGET' and s['slippage_bps']==5)
    candidate=next(s for s in read_json(work/'grid-comparison.json')['summaries'] if s['parameter_id']==selection['recommended']['parameter_id'] and s['slippage_bps']==5)
    fee_reduction=1-candidate['trading_costs_cny']/baseline['trading_costs_cny']
    order_reduction=1-candidate['filled_orders']/baseline['filled_orders']
    assert f'{fee_reduction:.2%}' in body and f'{order_reduction:.2%}' in body
    facts=read_json(report/'selected-attribution.json')
    stocks=[r for r in facts['symbol'] if r['parameter_id']==candidate['parameter_id']]
    assert len(stocks)==336 and sum(float(r['net_pnl_cny'])<0 for r in stocks)==174
    assert sum(float(r['net_pnl_cny'])+float(r['trading_cost_cny'])<0 for r in stocks)==168
    highest=max(float(r['net_pnl_cny']) for r in stocks)
    concentration=highest/(candidate['ending_nav_cny']-100000)
    assert f'{concentration:.2%}' in body
    atomic_write_json(report/'report-audit-extracted.json',{'all_extracted_points':points,'random_15_percent_sample_capped_at_30':random_sample,
        'validated_nonfinancial_metadata':metadata,'all_financial_points_also_checked':True})
    atomic_write_json(report/'report-audit-results.json',financial)
    atomic_write_json(report/'report-audit.json',{'created_at':datetime.now(timezone.utc).isoformat(),**verdict,
        'report_file_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'audit_program_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'financial_points_verified':len(financial),'metadata_points_verified':len(metadata),'random_sample_count':len(random_sample),
        'precision':'Original independent values retained; report_audit compares published precision. No fetched value was taken from report text.',
        'prose_checks':{'fee_reduction':fee_reduction,'order_count_reduction':order_reduction,'symbols_traded':len(stocks),'negative_symbols':174,'negative_before_expense_symbols':168,'largest_stock_share_of_net_profit':concentration},
        'limitations':'Internal data/ledger/report consistency, not third-party brokerage certification, universal source accuracy, or Alpha significance.'})
    print('AUDIT_COMPLETE',len(financial),'financial facts and',len(metadata),'metadata facts',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);run(p.parse_args().config)
