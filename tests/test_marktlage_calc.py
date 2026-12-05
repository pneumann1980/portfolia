"""Marktlage 0.124 – Formeln mit Handrechnung, Grenzwerte jeder Stufe, Point-in-time, Hysterese, Versatz."""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pytest

from app.marktlage import calc as C

D0 = date(2015, 1, 2)  # Freitag


def daily(values, start=D0, step=1):
    return [(start + timedelta(days=i * step), float(v)) for i, v in enumerate(values)]


# ---- Grundbausteine ------------------------------------------------------------------------------------------------

def test_expanding_z_by_hand():
    z = C.expanding_z([1, 2, 3, 4], 2)
    assert z[0] is None
    assert z[1] == pytest.approx((2 - 1.5) / math.sqrt(0.5))
    assert z[3] == pytest.approx((4 - 2.5) / math.sqrt(5 / 3))
    assert C.expanding_z([1, None, 2], 2)[1] is None


def test_percentile_rank_and_rolling():
    assert C.percentile_rank([1, 2, 3, 4], 3) == 75.0
    assert C.percentile_rank([1, 2, 3, 4], 0.5) == 0.0
    r = C.rolling_percentile([1, 2, 3, 4, 0], window=4)
    assert r[3] == 100.0 and r[4] == 25.0  # Fenster [2, 3, 4, 0], 0 ist kleinster Wert
    assert C.rolling_percentile([1, 2], window=4, min_n=3) == [None, None]


def test_yoy_growth_and_acceleration():
    s = [(date(2023, 1, 1), 100.0), (date(2023, 10, 2), 104.0), (date(2024, 1, 1), 110.0), (date(2024, 10, 1), 120.0)]
    assert C.yoy(s, date(2024, 1, 1)) == pytest.approx(10.0)
    y, a = C.growth(s, date(2024, 10, 1), 91, max_age_days=200)
    assert y == pytest.approx((120 / 104 - 1) * 100)  # gegen den Wert am/vor 2023-10-02 → 104
    assert a == pytest.approx(y - (110 / 100 - 1) * 100)


def test_net_liquidity_units_and_wednesday():
    wed = date(2026, 12, 2)
    walcl = [(wed, 8_000_000.0)]
    tga = [(wed, 700_000.0)]
    rrp = [(wed - timedelta(days=1), 500.0)]  # Mrd. USD, vom Dienstag (Mittwoch fehlt)
    assert C.net_liquidity(walcl, tga, rrp) == [(wed, 8_000_000 - 700_000 - 500 * 1000)]
    assert C.net_liquidity(walcl, [], rrp) == []  # TGA vom selben Mittwoch fehlt → kein Wert


def test_ma3_requires_consecutive_months():
    s = [(date(2026, m, 1), float(m)) for m in (1, 2, 3, 4, 6, 7, 8)]
    assert C.ma3(s) == [(date(2026, 3, 1), 2.0), (date(2026, 4, 1), 3.0), (date(2026, 8, 1), 7.0)]


def test_point_in_time_gdp_and_cfnai():
    rows = [("2026-04-01", 100.0, "2026-07-30"), ("2026-07-01", 110.0, "2026-10-30")]
    assert C.point_in_time(rows, date(2026, 10, 29)) == [(date(2026, 4, 1), 100.0)]
    assert C.point_in_time(rows, date(2026, 10, 30))[-1] == (date(2026, 7, 1), 110.0)
    cf = [("2026-09-01", -0.8, "2026-10-25"), ("2026-10-01", 0.4, "2026-11-25")]
    assert [v for _, v in C.point_in_time(cf, date(2026, 11, 20))] == [-0.8]


def test_excess_money_uses_only_published_gdp():
    m2 = [(date(2025, 10, 1), 100.0), (date(2026, 10, 1), 106.0)]
    gdp = [(f"{y}-{m:02d}-01", 100.0 + i, f"{y}-{m:02d}-28") for i, (y, m) in
           enumerate([(2025, 1), (2025, 4), (2025, 7), (2025, 10), (2026, 1), (2026, 4), (2026, 7)])]
    # Stichtag vor Veröffentlichung von Q3/2026: letztes bekanntes BIP ist Q2/2026 (105) gegen Q2/2025 (101)
    ex = C.excess_money(m2, gdp, date(2026, 7, 27))
    assert ex is None  # M2 vom 10/2026 noch nicht bekannt
    ex = C.excess_money(m2, gdp, date(2026, 11, 1))
    assert ex == pytest.approx(6.0 - (106 / 102 - 1) * 100)


# ---- Finanzbedingungs-Impuls ----------------------------------------------------------------------------------------

def _weekly(n, f):
    return [(D0 + timedelta(days=7 * i), f(i)) for i in range(n)]


def test_impulse_sign_rising_dollar_is_tighter():
    n = 7 * 52
    wobble = lambda i: 1 + 0.01 * math.sin(i / 3.0)  # noqa: E731
    parts = {"dollar": _weekly(n, lambda i: 100 * wobble(i) * (1.15 if i > n - 26 else 1.0) ** ((i - (n - 26)) / 26
                                                                                          if i > n - 26 else 0)),
             "rate": _weekly(n, lambda i: 3 + 0.05 * math.sin(i / 5.0)),
             "oil": _weekly(n, lambda i: 70 * wobble(i + 7)),
             "spread": _weekly(n, lambda i: 2 + 0.03 * math.cos(i / 4.0))}
    r = C.fc_impulse(parts)
    assert r["series"], r["reason"]
    last = r["series"][-1][1]
    assert last < 0  # Dollar +15 % in sechs Monaten → straffer
    z_dollar = r["parts"]["dollar"]["z"][-1][1]
    assert z_dollar < -1 and last == pytest.approx(
        np.mean([r["parts"][k]["z"][-1][1] for k in ("dollar", "rate", "oil", "spread")]))


def test_impulse_needs_five_years():
    parts = {k: _weekly(3 * 52, lambda i: 100 + math.sin(i)) for k in ("dollar", "rate", "oil", "spread")}
    r = C.fc_impulse(parts)
    assert r["series"] == [] and "5 Jahre" in r["reason"]


# ---- Trend, Mayer, Drawdown, Breite ----------------------------------------------------------------------------------

def test_trend_200_day_line_and_slope():
    closes = daily(range(1, 301))
    t = C.trend(closes)
    assert t["ma"] == pytest.approx(np.mean(range(101, 301)))
    assert t["distance"] == pytest.approx((300 / t["ma"] - 1) * 100)
    assert t["slope"] == pytest.approx(20.0)  # Linie steigt um 1 je Tag
    assert t["stage"].key == "aufwaerts"
    falling = daily(range(300, 0, -1))
    assert C.trend(falling)["stage"].key == "abwaerts"
    assert C.trend(daily(range(100))) is None


def test_mayer_multiple_calendar_days():
    s = [(D0 + timedelta(days=i), 100.0) for i in range(199)] + [(D0 + timedelta(days=199), 300.0)]
    assert C.mayer(s) == pytest.approx(300 / ((199 * 100 + 300) / 200))
    filled = C.calendar_daily([(D0, 1.0), (D0 + timedelta(days=3), 2.0)])
    assert [v for _, v in filled] == [1.0, 1.0, 1.0, 2.0]


def test_drawdown_stats_by_hand():
    s = daily([100, 120, 90, 110])
    st = C.drawdown_stats(s)
    assert st["current"] == pytest.approx((110 / 120 - 1) * 100)
    assert st["max"] == pytest.approx(-25.0) and st["max_date"] == D0 + timedelta(days=2)
    assert st["peak_date"] == D0 + timedelta(days=1) and st["days_since_peak"] == 2


def test_breadth_ratio_and_stages():
    r = C.ratio(daily([10, 20, 30]), [(D0, 5.0), (D0 + timedelta(days=2), 10.0)])
    assert r == [(D0, 2.0), (D0 + timedelta(days=2), 3.0)]  # nur gemeinsame Tage
    assert C.stage_breadth(True, 0.1).key == "breit"
    assert C.stage_breadth(False, -0.1).key == "schmal"
    assert C.stage_breadth(True, -0.1).key == "gemischt" and C.stage_breadth(False, 0.1).key == "gemischt"


# ---- Aktien-Angst-&-Gier ---------------------------------------------------------------------------------------------

def _market(n=800, seed=3):
    rng = np.random.RandomState(seed)
    days = [D0 + timedelta(days=i) for i in range(n) if (D0 + timedelta(days=i)).weekday() < 5][:n]
    walk = lambda s: list(100 * np.exp(np.cumsum(rng.normal(0, s, len(days)))))  # noqa: E731
    mk = lambda v: list(zip(days, v, strict=True))  # noqa: E731
    return days, {"gspc": mk(walk(0.01)), "vix": mk([15 + 5 * abs(math.sin(i / 20)) for i in range(len(days))]),
                  "spy": mk(walk(0.01)), "tlt": mk(walk(0.008)), "hyg": mk(walk(0.004)), "ief": mk(walk(0.003)),
                  "rsp": mk(walk(0.01))}


def test_fear_greed_with_and_without_put_call():
    days, m = _market()
    fg = C.fear_greed(m["gspc"], m["vix"], m["spy"], m["tlt"], m["hyg"], m["ief"], m["rsp"])
    assert fg["n_used"] == 5 and fg["n_total"] == 6
    v = fg["series"][-1][1]
    parts = [p for k, p in fg["parts"].items() if k != "putcall"]
    assert v == pytest.approx(sum(parts) / 5) and 0 <= v <= 100
    few = [(d, 0.9) for d in days[-100:]]  # weniger als 252 Werte → Bestandteil fehlt
    assert C.fear_greed(m["gspc"], m["vix"], m["spy"], m["tlt"], m["hyg"], m["ief"], m["rsp"], few)["n_used"] == 5
    many = [(d, 0.8 + 0.2 * math.sin(i / 7)) for i, d in enumerate(days)]
    fg6 = C.fear_greed(m["gspc"], m["vix"], m["spy"], m["tlt"], m["hyg"], m["ief"], m["rsp"], many)
    assert fg6["n_used"] == 6


def test_fear_greed_missing_component_series():
    _, m = _market()
    fg = C.fear_greed(m["gspc"], m["vix"], m["spy"], [], m["hyg"], m["ief"], m["rsp"])  # TLT fehlt
    assert fg["n_used"] == 4 and fg["series"]


# ---- Trendkanal ------------------------------------------------------------------------------------------------------

def test_channel_exponential_series():
    w = [(date(1990, 1, 5) + timedelta(days=7 * i), 10 * math.exp(0.1 * i / 52.18) * (1 + 0.05 * math.sin(i / 9)))
         for i in range(52 * 30)]
    ch = C.channel(w, C.ndx_x)
    assert ch["b"] == pytest.approx(0.1, rel=0.02)
    resid = math.log(w[-1][1]) - (ch["a"] + ch["b"] * C.ndx_x(w[-1][0]))
    assert ch["dev"] == pytest.approx(resid / ch["sigma"])
    w2 = [*w[:-1], (w[-1][0], w[-1][1] * math.exp(3 * ch["sigma"]))]
    assert C.channel(w2, C.ndx_x)["dev"] > 2


def test_channel_power_law_btc_and_robustness():
    start = date(2014, 9, 19)
    w = [(start + timedelta(days=7 * i), 1e-12 * ((start + timedelta(days=7 * i) - C.GENESIS).days ** 5.5)
          * (1 + 0.1 * math.sin(i / 11))) for i in range(52 * 10)]
    ch = C.channel_robust(w, C.btc_x, start)
    assert ch["b"] == pytest.approx(5.5, rel=0.05)
    lo, hi = ch["range"]
    assert lo <= ch["dev"] <= hi
    assert C.stage_channel(ch["dev"]).key in {b[0] for b in C.BANDS}


# ---- Korrelation und Versatz -----------------------------------------------------------------------------------------

def test_correlation_on_common_days_only():
    a = daily([100, 101, 103, 102, 105, 107, 106, 108])
    b = [(d, v * 2) for d, v in a if d.day % 3]  # b fehlt an einigen Tagen
    days, (ra, rb) = C.log_returns_common([a, b])
    assert all(d in dict(b) for d in days)
    assert C.corr(ra, rb) == pytest.approx(1.0)  # gleiche Renditen über die gemeinsamen Tage
    rc = C.rolling_corr(a, b, window=3)
    assert rc and all(abs(v - 1) < 1e-9 for _, v in rc)


def _smooth(n, seed):
    rng = np.random.RandomState(seed)
    x = np.convolve(rng.normal(0, 1, n + 20), np.ones(8) / 8, mode="same")[10:n + 10]
    return [(D0 + timedelta(days=7 * i), float(v)) for i, v in enumerate(x)]


def test_best_lag_finds_known_13_week_lead():
    b = _smooth(600, 7)
    a = [(d + timedelta(days=7 * 13), v) for d, v in b]  # a folgt b mit 13 Wochen Verzug
    best = C.best_lag(a, b, max_weeks=30)
    assert best[0] == 13 and best[1] == pytest.approx(1.0)
    st = C.lag_stability(a, b, max_weeks=30)
    assert st["total"]["lag"] == 13 and st["stable"] is True and st["windows"]


def test_stability_detects_unreliable_relation():
    a, b = _smooth(600, 1), _smooth(600, 2)  # unabhängig
    st = C.lag_stability(a, b, max_weeks=30)
    assert st["stable"] is False


def test_weekly_yoy_pct_and_diff():
    s = [(D0 + timedelta(days=7 * i), 100.0 + i) for i in range(60)]
    y = C.weekly_yoy(s)
    assert y[0][1] == pytest.approx((152 / 100 - 1) * 100)
    d = C.weekly_diff_yoy(s)
    assert d[0][1] == pytest.approx(52.0)


# ---- Hysterese ------------------------------------------------------------------------------------------------------

def test_hysteresis_three_in_a_row():
    assert C.hysteresis(["a", "a", "b", "b", "a", "b", "b"]) == "a"
    assert C.hysteresis(["a", "b", "b", "b"]) == "b"
    assert C.hysteresis(["a", "b", "c", "c", "c"]) == "c"
    assert C.hysteresis([]) is None


def test_direction():
    s = [(D0, 1.0), (D0 + timedelta(days=91), 1.05), (D0 + timedelta(days=182), 2.0)]
    assert C.direction(s, D0 + timedelta(days=91), 91, 0.1) == "seitwärts"
    assert C.direction(s, D0 + timedelta(days=182), 91, 0.1) == "steigend"


# ---- Grenzwerte jeder Stufe ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("fn,cases", [
    (C.stage_impulse, [(1.0, "deutlich_lockerer"), (0.999, "lockerer"), (0.25, "lockerer"),
                       (0.249, "unveraendert"), (-0.249, "unveraendert"), (-0.25, "straffer"), (-0.999, "straffer"),
                       (-1.0, "deutlich_straffer")]),
    (C.stage_curve, [(-0.01, "invers"), (0.0, "flach"), (0.5, "flach"), (0.51, "normal")]),
    (C.stage_cfnai, [(0.21, "ueber_trend"), (0.20, "im_trend"), (0.0, "im_trend"), (-0.01, "unter_trend"),
                     (-0.70, "unter_trend"), (-0.71, "schwach")]),
    (C.stage_mayer, [(0.79, "guenstig"), (0.8, "normal"), (1.5, "normal"), (1.51, "erhitzt"), (2.4, "erhitzt"),
                     (2.41, "ueberhitzt")]),
    (C.stage_fear, [(24.9, "extreme_angst"), (25, "angst"), (44.9, "angst"), (45, "neutral"), (55, "neutral"),
                    (55.1, "gier"), (75, "gier"), (75.1, "extreme_gier")]),
    (C.stage_vix, [(14.9, "ruhig"), (15, "normal"), (19.9, "normal"), (20, "nervoes"), (30, "nervoes"),
                   (30.1, "stress")]),
    (C.stage_vix_ratio, [(0.89, "entspannt"), (0.9, "angespannt"), (1.0, "angespannt"), (1.01, "akute_angst")]),
    (C.stage_corr, [(0.51, "stark_mit"), (0.5, "eher_mit"), (0.2, "eher_mit"), (0.19, "eigenstaendig"),
                    (-0.2, "eigenstaendig"), (-0.21, "gegenlaeufig")]),
    (C.stage_channel, [(-2.0, "ausverkauf"), (-1.99, "guenstig"), (-1.0, "unter_trend"), (-0.01, "unter_trend"),
                       (0.0, "ueber_trend"), (0.99, "ueber_trend"), (1.0, "teuer"), (1.99, "teuer"),
                       (2.0, "ueberhitzung")]),
])
def test_stage_thresholds(fn, cases):
    for v, key in cases:
        assert fn(v).key == key, (fn.__name__, v)
    assert fn(None).key == "none"


def test_growth_and_trend_stage_matrix():
    assert C.stage_growth(2, 0.1).key == "waechst_zunehmend"
    assert C.stage_growth(2, 0).key == "waechst_langsamer"
    assert C.stage_growth(0, 0.1).key == "schrumpft_weniger"
    assert C.stage_growth(-1, -0.1).key == "schrumpft_zunehmend"
    assert C.stage_trend(True, 0.1).key == "aufwaerts"
    assert C.stage_trend(True, -0.1).key == "unklar" and C.stage_trend(False, 0.1).key == "unklar"
    assert C.stage_trend(False, -0.1).key == "abwaerts"
    assert C.stage_crypto_fear(9, "extreme Angst").word == "extreme Angst"
    assert C.stage_crypto_fear(60, None).key == "gier"
