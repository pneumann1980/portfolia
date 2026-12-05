"""Marktlage 0.124 – Klartexte: jede Stufe × Richtung ergibt einen deutschen Text mit eingesetztem Wert; Bausteine
``treiber``, ``rang``, ``rekord``, ``betrag`` mit festen Beispieldaten."""

from __future__ import annotations

from datetime import date

import pytest

from app.marktlage import calc as C
from app.marktlage import texts as T
from app.marktlage.phrases import betrag, num, rang, rekord, treiber

DIRECTIONS = ("steigend", "fallend", "seitwärts")


def _keys(fn, samples):
    return {fn(v).key for v in samples} - {"none"}


@pytest.mark.parametrize("state,dirs,fn,samples", [
    (T.STATE_IMPULS, T.DIR_IMPULS, C.stage_impulse, [-2, -0.5, 0, 0.5, 2]),
    (T.STATE_KURVE, T.DIR_KURVE, C.stage_curve, [-1, 0.2, 1]),
    (T.STATE_CFNAI, T.DIR_CFNAI, C.stage_cfnai, [-1, -0.3, 0.1, 0.5]),
])
def test_every_stage_and_direction_has_text(state, dirs, fn, samples):
    keys = _keys(fn, samples)
    assert keys == set(state)
    for k in keys:
        for d in DIRECTIONS:
            text = (state[k].format(wert="+1,23") + " " + dirs[d]).strip()
            assert "+1,23" in text and len(text) > 30 and text[0].isupper()


def test_growth_texts_for_all_series():
    keys = {C.stage_growth(y, a).key for y in (-1, 1) for a in (-1, 1)}
    for series in ("netto", "m2", "stable"):
        assert set(T.STATE_GROWTH[series]) == keys
        for k in keys:
            for d in DIRECTIONS:
                text = T.STATE_GROWTH[series][k].format(wert="+4,2 %") + " " + T.DIR_GROWTH[d]
                assert "+4,2 %" in text
        assert T.UP_GROWTH[series] and T.DOWN_GROWTH[series]


def test_market_texts_complete():
    assert set(T.STATE_TREND) == {"aufwaerts", "unklar", "abwaerts"}
    t = T.STATE_TREND["unklar"].format(name="Bitcoin", abstand="3,2 %", lage="unter", neigung="steigt")
    assert "Bitcoin liegt 3,2 % unter" in t
    assert set(T.MAYER) == _keys(C.stage_mayer, [0.5, 1, 2, 3])
    assert set(T.STATE_BREITE) == {"breit", "gemischt", "schmal"}
    assert set(T.STATE_FEAR) == _keys(C.stage_fear, [10, 30, 50, 60, 90])
    assert set(T.VIX) == _keys(C.stage_vix, [10, 17, 25, 40])
    assert set(T.VIX_RATIO) == _keys(C.stage_vix_ratio, [0.8, 0.95, 1.1])
    assert set(T.STATE_KANAL) == {b[0] for b in C.BANDS}
    for sym in T.CORR:
        assert set(T.CORR[sym]) == _keys(C.stage_corr, [0.8, 0.3, 0, -0.5])
    assert "keine Anlageberatung" in T.DISCLAIMER


def test_help_covers_every_card():
    for k in ("kette", "impuls", "kurve", "netto", "m2", "stable", "cfnai", "trend", "breite", "stimmung", "kanal",
              "korrelation", "vergleich"):
        sentences = [s for s in T.HELP[k].split(". ") if s]
        assert len(sentences) >= 5, k


def test_no_brand_names_in_texts():
    import inspect

    src = inspect.getsource(T)
    for brand in ("GMI", "DeMark", "CNN", "Real Vision", "TradingView"):
        assert brand not in src


# ---- Bausteine -------------------------------------------------------------------------------------------------------

def test_num_german():
    assert num(1234.5, 1) == "1.234,5"
    assert num(-0.33, 2, sign=True) == "−0,33"
    assert num(0.004, 2, sign=True) == "0,00"
    assert num(2, 0, sign=True) == "+2"
    assert num(None) == "–"


def test_betrag_thresholds():
    assert betrag("pct", 0.5) == "kaum"
    assert betrag("pct", 1.0) == "leicht"
    assert betrag("pct", -5.0) == "deutlich"
    assert betrag("pct", 15) == "stark"
    assert betrag("pp", 0.5) == "deutlich"
    assert betrag("z", None) == ""


def test_treiber_sorted_by_contribution():
    parts = [("der Dollar", -1.8, "+4 % in sechs Monaten"), ("der Ölpreis", 0.9, "−12 %"),
             ("der Kreditaufschlag", -0.1, "+0,02 %-Pkt.")]
    assert treiber(parts) == "Vor allem der Dollar (+4 % in sechs Monaten) bremst; der Ölpreis (−12 %) entlastet etwas."
    same = [("der Dollar", -1.8, "+4 %"), ("die Zinsrendite", -0.9, "+0,5 %-Pkt.")]
    assert treiber(same) == "Vor allem der Dollar (+4 %) bremst, ebenso die Zinsrendite (+0,5 %-Pkt.)."
    assert treiber([("der Ölpreis", 0.1, "−1 %")]) == "Vor allem der Ölpreis (−1 %) entlastet."


def test_rang_low_high_and_middle():
    hist = list(range(100))
    assert rang(hist, 2, date(2018, 2, 1)) == "nur an 3 % aller Tage seit 2018 so niedrig"
    assert rang(hist, 97, None) == "nur an 3 % aller Tage so hoch"
    assert rang(hist, 50, date(2018, 2, 1)).startswith("etwa in der Mitte")


def test_rekord_last_equally_extreme_date():
    s = [(date(2020, 1, 1), 5.0), (date(2022, 3, 15), 8.0), (date(2023, 1, 1), 40.0), (date(2026, 12, 1), 9.0)]
    assert rekord(s, low=True) == "niedrigster Stand seit März 2022"
    s2 = [(date(2018, 2, 1), 50.0), (date(2026, 12, 1), 3.0)]
    assert rekord(s2, low=True) == "niedrigster Stand seit Beginn der Daten (2018)"
    s3 = [(date(2026, 11, 20), 2.0), (date(2026, 12, 1), 3.0)]
    assert rekord(s3, low=True) == ""  # gleich extremer Wert vor weniger als 45 Tagen: nicht erwähnenswert
