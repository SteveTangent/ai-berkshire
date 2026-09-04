from copy import deepcopy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import a_share_k3_agent_scope as K3
import a_share_top10_research as R


def _signed(value):
    body = deepcopy(value)
    body["output_sha256"] = R.digest(body)
    return body


def test_k3_scope_preserves_top40_and_only_exposes_normalized_selector_evidence():
    symbols = [f"{index:06d}.SZ" for index in range(1, 12)]
    companies = [
        {
            "symbol": symbol,
            "name": symbol,
            "research_disposition": "RESEARCH",
            "industry_code": "01",
            "industry_name": "sample",
            "sector_state": "MIXED",
            "leader_labels": [],
            "financial_evidence_sha256": f"hash-{symbol}",
        }
        for symbol in symbols
    ]
    pit = _signed({
        "freeze_date": "20200102",
        "baseline": {"classification": {}},
        "arms": [{"arm_id": K3.N0_ARM, "research_symbols": symbols, "companies": companies}],
        "coverage": {},
        "market": {},
        "sectors": [],
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
    })
    candidate = _signed({
        "freeze_date": "20200102",
        "arms": [{"arm_id": K3.N0_ARM, "research_symbols": symbols}],
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
    })
    ranking = [
        {
            "symbol": symbol,
            "rank": index,
            "stage": 4 if index <= 3 else 2,
            "strict_ready": index <= 3,
            "common5_bottleneck": 0.4,
            "common5_median": 0.6,
        }
        for index, symbol in enumerate(symbols, 1)
    ]
    metrics = {
        symbol: {key: 0.5 for key in K3.SAFE_PERCENTILES}
        for symbol in symbols
    }
    selected = _signed({
        "freeze_date": "20200102",
        "policy_id": "frozen-k3",
        "arms": [{
            "arm_id": K3.K3_ARM,
            "top40_symbols": symbols,
            "top40_count": len(symbols),
            "top40_target_count": 40,
            "ranking": ranking,
        }],
        "metrics_by_symbol": metrics,
        "returns_loaded": False,
        "model_calls_made": 0,
        "agent_calls_made": 0,
    })
    financial = {
        "records": [
            {"symbol": symbol, "metrics": {}, "name": symbol}
            for symbol in symbols
        ]
    }
    result = K3.build_period(
        day="20200102",
        freeze_at="2020-01-02T15:30:00+08:00",
        input_sha256="input",
        screen_output_sha256="screen",
        financial_evidence=financial,
        pit_scopes=pit,
        candidate_selection=candidate,
        selector_result=selected,
    )
    arm = result["scopes"]["arms"][0]
    assert arm["research_symbols"] == symbols
    assert arm["strict_ready_count"] == 3
    evidence = arm["companies"][0]["k3_selector_evidence"]
    assert set(evidence["percentiles"]) == set(K3.SAFE_PERCENTILES)
    assert "close" not in evidence and "sma200" not in evidence
    assert result["returns_loaded"] is False
    assert result["model_calls_made"] == result["agent_calls_made"] == 0
