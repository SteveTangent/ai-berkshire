"""Freeze inference choices before computing new strategy account outcomes."""
from datetime import datetime, timezone

from a_share_fusion_prepare import WORK, REPORT, CONFIG, sha
from a_share_portfolio_io import atomic_write_json, digest


def register():
    path=WORK/'statistical-protocol.json'
    assert not path.exists()
    assert not list((WORK/'results').glob('*/*.json.gz'))
    arms=['Q1','Q2','Q3','X1','X2','X3','X4','J1','J2','AV0','AV1']
    comparisons=[{'id':f'{a}_vs_C1','weights':{a:1,'C1':-1},'purpose':'whole_system_legacy_reference'} for a in arms]
    pairs=[('Q1','C1_Q_MATCH'),('Q2','C1_Q_MATCH'),('Q3','C1_Q_MATCH'),('Q3','Q1'),('Q3','Q2'),
        ('X2','X1'),('X3','X1'),('X4','X2'),('X4','X3'),('J1','X4_MATCHED_INDUSTRY'),
        ('J2','X4_MATCHED_BREADTH'),('AV1','AV0')]
    comparisons += [{'id':f'{a}_vs_{b}','weights':{a:1,b:-1},'purpose':'registered_component_comparison'} for a,b in pairs]
    comparisons += [{'id':'X_factorial_interaction','weights':{'X4':1,'X3':-1,'X2':-1,'X1':1},'purpose':'frequency_by_universe_interaction'}]
    body={'schema':'BerkshireFusionStatisticalProtocol.v1','registered_at':datetime.now(timezone.utc).isoformat(),
        'config_sha256':sha(CONFIG),'comparisons':comparisons,
        'primary_cost_bps':10,'secondary_cost_bps':5,'stress_cost_bps':20,
        'primary_statistic':'252 times mean of same-session paired net daily simple-return contrast; two-sided test',
        'daily_initial_nav':'100000 CNY before first signal; first study day has no overnight stock holdings',
        'bootstrap':{'method':'joint circular contiguous calendar-session blocks','block_lengths':[30,60],
            'repetitions':5000,'seed':20260907,'interval':'unadjusted paired percentile 95% CI',
            'p_value':'two-sided centered-null resampling with +1 numerator/denominator correction',
            'primary_block':30,'robustness_block':60},
        'multiplicity':{'method':'Holm across all 24 preregistered comparisons within each block length',
            'family_size':24,'blocked_comparisons':'remain in family with p=1; no result imputation',
            'promotion':'both 30 and 60 session sensitivity, economic effect and data gates required; statistical significance alone is insufficient'},
        'secondary_metrics':['net cumulative return','calendar-year CAGR','Sharpe RF0','Sharpe RF2pct assumed',
            'Sortino','Calmar','maximum drawdown','benchmark excess','exposure','turnover','fees',
            'annual returns','same ten-session return table','symbol and contemporaneous industry PnL'],
        'Q_coverage':'Q1/Q2/Q3 and C1_Q_MATCH require common traded R10/R60/SMA60 coverage and at least five other native-quality industry peers. Q2 and Q3 share the same trend-eligible set. Natural shortlists retain cash.',
        'industry_availability':'Strictly before signal date for new arms; original C0/C1 remain exact legacy controls. New matched comparison uses conservative lagged industry classifications.',
        'causality':'Signals at completed close; new entry one next-open attempt; exits persist when blocked; no same-open anticipated sales create additional slots.',
        'stationarity':'ADF + KPSS on daily returns (constant) and log NAV (constant+trend), descriptive unadjusted diagnostics, no certificate of tradable mean reversion',
        'overfitting':'All history is development. Report all attempts including failures and repairs. Prior 259 parameter-search accounts already observed. Current-arm DSR/PBO, if feasible, are exploratory and cannot represent the entire search history.',
        'stability':'Fixed calendar years, 252-session rolling risk and leave-one-calendar-year-out mean-return contrasts; no reselecting signal thresholds.',
        'stress':['20 bps cost','one/two extra sessions of entry-and-exit delay','remove top five profitable symbol contributions as attribution diagnostic, not a self-financing counterfactual',
            'industry concentration','block30/60 intervals','same-source replay audit','unfilled liquidation and source-integrity failures'],
        'benchmark_gate':'CSI300 price is available. CSI300 total-return and one preselected historical ETF buy-and-hold plus X6 remain required before architectural promotion.',
        'ETf_preselection':'510300.SH, established before this interval; chosen by prior existence and benchmark identity, before looking at new ETF returns. Missing source coverage is a blocker, not a reason to select the best-performing ETF.',
        'formal_purchase_enabled':False,'new_strategy_outcomes_observed_at_registration':False,
        'no_return_guarantee':True,'actual_brokerage_returns':False}
    assert len(comparisons)==24
    body['content_sha256']=digest(body)
    atomic_write_json(path,body);atomic_write_json(REPORT/'statistical-protocol.json',body)
    print('STATISTICAL PROTOCOL FROZEN',body['content_sha256'])


if __name__=='__main__':register()
