import copy
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import a_share_alpha as A
from a_share_top10_research import ContractError


def bars():
    return [{"trade_date": d.strftime("%Y%m%d"), "close": 10 + i / 10 + (i%5)/20,
             "vol": 1000+i*17+(i%7)*8, "adj_factor": 1.0}
            for i,d in enumerate(pd.bdate_range("2021-09-01", periods=80))]


def test_fourteen_features_match_independent_pandas_and_regression():
    rows = bars()
    r = A.compute_alpha(rows, freeze_date=rows[-1]["trade_date"])
    assert len(r["features"]) == 14
    for w in (20,60):
        p = pd.Series([b["close"] for b in rows[-w:]])
        v = pd.Series([b["vol"] * 100 for b in rows[-w:]])
        expected = {"ROC": rows[-w-1]["close"]/rows[-1]["close"],
                    "MA": p.mean()/p.iloc[-1], "STD": p.std()/p.iloc[-1],
                    "BETA": np.polyfit(np.arange(w),p,1)[0]/p.iloc[-1],
                    "RSQR": np.corrcoef(np.arange(w),p)[0,1]**2,
                    "VMA": v.mean()/(v.iloc[-1]+1e-12), "CORR": p.corr(np.log(v+1))}
        for k,value in expected.items():
            assert r["features"][f"{k}{w}"]["value"] == pytest.approx(value, abs=1e-10)


def test_future_and_duplicate_rows_rejected():
    rows = bars()
    with pytest.raises(ContractError, match="FUTURE"):
        A.compute_alpha(rows, freeze_date=rows[-2]["trade_date"])
    with pytest.raises(ContractError, match="DUPLICATE"):
        A.compute_alpha(rows + [rows[-1]], freeze_date=rows[-1]["trade_date"])


def test_missing_session_cannot_shorten_twenty_exchange_days_to_twenty_prints():
    rows=bars()
    with pytest.raises(ContractError,match="MISSING_EXCHANGE_SESSION"):
        A.compute_alpha(rows[:20]+rows[21:],freeze_date=rows[-1]["trade_date"],sessions=[r['trade_date'] for r in rows])


def test_known_split_not_false_negative_price_action():
    rows = bars()
    original = A.compute_alpha(rows, freeze_date=rows[-1]["trade_date"])
    split = copy.deepcopy(rows)
    for row in split[-10:]:
        row["close"] /= 2
        row["vol"] *= 2
        row["adj_factor"] *= 2
    result = A.compute_alpha(split, freeze_date=split[-1]["trade_date"])
    for key in ("ROC20","MA20","STD20","BETA60"):
        assert result["features"][key]["value"] == pytest.approx(original["features"][key]["value"])


def test_short_window_does_not_fill_missing_with_zero():
    rows = bars()[-5:]
    result = A.compute_alpha(rows, freeze_date=rows[-1]["trade_date"])
    assert all(f["value"] is None and f["status"]=="UNKNOWN" for f in result["features"].values())


def test_zero_volume_and_constant_series_are_explicit():
    rows = bars()
    for r in rows:
        r["close"],r["vol"] = 10,0
    result = A.compute_alpha(rows, freeze_date=rows[-1]["trade_date"])
    assert result["quality_flags"] == ["ZERO_CURRENT_VOLUME"]
    assert result["features"]["RSQR20"]["value"] is None
    assert result["features"]["CORR20"]["value"] is None
    assert result["features"]["VMA20"]["value"] == 0


def test_high_rsquare_is_not_upward_direction():
    rows = bars()
    for i,r in enumerate(rows): r["close"]=100-i
    result = A.compute_alpha(rows, freeze_date=rows[-1]["trade_date"])
    assert result["features"]["RSQR20"]["value"] == pytest.approx(1)
    assert result["features"]["BETA20"]["value"] < 0
    assert result["features"]["ROC20"]["value"] > 1
