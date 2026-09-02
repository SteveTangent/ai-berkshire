"""Seven pinned Qlib Alpha158 families, evidence only, never a rank or gate.

Qlib is MIT licensed, copyright Microsoft. Formulas are from the exact source
revision below. No Qlib/Ridge model, V11 or ASV3 score is imported here.
"""
import math
import statistics

from a_share_top10_research import digest, require

QLIB_COMMIT = "79633dd9506ea689e5400dea0197717b5b3d74b7"
QLIB_SOURCE = f"https://github.com/microsoft/qlib/blob/{QLIB_COMMIT}/qlib/contrib/data/loader.py"
FORMULAS = {
    "ROC": "Ref($close, {w})/$close",
    "MA": "Mean($close, {w})/$close",
    "BETA": "Slope($close, {w})/$close",
    "RSQR": "Rsquare($close, {w})",
    "STD": "Std($close, {w})/$close",
    "VMA": "Mean($volume, {w})/($volume+1e-12)",
    "CORR": "Corr($close, Log($volume+1), {w})",
}
INTERPRETATION = {
    "ROC": "old/current close; below 1 means price rose, not a predicted return",
    "MA": "moving average/current close; not a buy threshold",
    "BETA": "time regression slope/current close, NOT CAPM beta",
    "RSQR": "trend linearity without direction; falling prices can have R2=1",
    "STD": "sample standard deviation of price levels/current close, NOT return volatility",
    "VMA": "average/current adjusted share volume; zero-current-volume has a quality warning",
    "CORR": "price vs log(adjusted share volume+1), NOT return correlation",
}


def _slope_and_rsquare(values):
    n = len(values)
    mx, my = (n - 1) / 2, statistics.mean(values)
    xx = sum((i - mx) ** 2 for i in range(n))
    yy = sum((v - my) ** 2 for v in values)
    xy = sum((i - mx) * (v - my) for i, v in enumerate(values))
    slope = xy / xx
    # Match Qlib Rsquare's near-constant-series mask (ops.py).
    rsquare = None if statistics.stdev(values) <= 2e-5 else xy * xy / (xx * yy)
    return slope, rsquare


def _correlation(left, right):
    if statistics.stdev(left) <= 2e-5 or statistics.stdev(right) <= 2e-5:
        return None
    ml, mr = statistics.mean(left), statistics.mean(right)
    xy = sum((x - ml) * (y - mr) for x, y in zip(left, right))
    xx = sum((x - ml) ** 2 for x in left)
    yy = sum((y - mr) ** 2 for y in right)
    return max(-1.0, min(1.0, xy / math.sqrt(xx * yy)))


def compute_alpha(bars, *, freeze_date, windows=(20, 60), sessions=None):
    """Input rows: date, close(CNY raw), vol(hands raw), adj_factor.

    All rows must already be frozen at or before T. Prices and share volume
    are scaled by factors ending at T only; future factors never enter. Full
    windows are required; a short window yields UNKNOWN, not a zero or veto.
    """
    require(isinstance(bars, list) and bool(bars), "ALPHA_BARS_REQUIRED")
    require(all(type(w) is int and 2 <= w <= 252 for w in windows) and len(set(windows)) == len(windows), "ALPHA_WINDOWS_INVALID")
    dates = [str(row["trade_date"]) for row in bars]
    require(dates == sorted(set(dates)), "ALPHA_DUPLICATE_OR_UNSORTED_DATE")
    require(all(day <= freeze_date for day in dates), "ALPHA_FUTURE_BAR")
    require(dates[-1] == freeze_date, "ALPHA_STALE_LAST_BAR")
    if sessions is not None:
        expected = [d for d in sessions if dates[0] <= d <= freeze_date]
        require(dates == expected, "ALPHA_MISSING_EXCHANGE_SESSION")
    price, volume, factors = [], [], []
    for row in bars:
        numbers = [float(row[k]) for k in ("close", "vol", "adj_factor")]
        require(all(math.isfinite(v) for v in numbers), "ALPHA_NONFINITE_INPUT")
        close, vol, factor = numbers
        require(close > 0 and vol >= 0 and factor > 0, "ALPHA_INVALID_PRICE_VOLUME_OR_FACTOR")
        price.append(close)
        volume.append(vol * 100)  # Tushare vol is hands; use shares before Log(+1).
        factors.append(factor)
    anchor = factors[-1]
    adjusted_close = [p * f / anchor for p, f in zip(price, factors)]
    adjusted_volume = [v * anchor / f for v, f in zip(volume, factors)]
    features = {}
    for w in windows:
        values: dict[str, float | None] = {family: None for family in FORMULAS}
        if len(bars) >= w:
            p, v = adjusted_close[-w:], adjusted_volume[-w:]
            slope, rsquare = _slope_and_rsquare(p)
            values.update(MA=statistics.mean(p) / p[-1], BETA=slope / p[-1],
                          RSQR=rsquare, STD=statistics.stdev(p) / p[-1],
                          VMA=statistics.mean(v) / (v[-1] + 1e-12),
                          CORR=_correlation(p, [math.log1p(x) for x in v]))
        if len(bars) > w:
            values["ROC"] = adjusted_close[-w-1] / adjusted_close[-1]
        for family, value in values.items():
            require(value is None or math.isfinite(value), "ALPHA_NONFINITE_RESULT")
            features[f"{family}{w}"] = {"value": value, "status": "KNOWN" if value is not None else "UNKNOWN",
                "reason": "full window unavailable or near-constant denominator" if value is None else "",
                "expression": FORMULAS[family].format(w=w), "interpretation": INTERPRETATION[family]}
    return {"schema": "BerkshireAlphaEvidence.v1", "qlib_commit": QLIB_COMMIT,
            "formula_hash": digest(FORMULAS), "input_hash": digest(bars),
            "freeze_date": freeze_date, "windows": list(windows), "features": features,
            "price_basis": "raw_close*historical_adj_factor/freeze_adj_factor",
            "volume_basis": "raw_vol_hands*100*freeze_adj_factor/historical_adj_factor",
            "quality_flags": ["ZERO_CURRENT_VOLUME"] if volume[-1] == 0 else [],
            "rank": None, "predicted_return": None}
