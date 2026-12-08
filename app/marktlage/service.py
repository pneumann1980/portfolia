"""Marktlage: Kennzahlen aus den gespeicherten Reihen berechnen, Stufen (mit Hysterese) bestimmen, Klartexte
zusammensetzen und das Ergebnis im Cache ablegen (``app_state['marktlage.cache']``). Die Seite liest nur den Cache.

Fehler einer Kennzahl bleiben auf ihre Karte beschränkt (Status „missing“/„error“); die Seite bleibt benutzbar.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app.marktlage import calc as C
from app.marktlage import texts as T
from app.marktlage.phrases import betrag, date_de, num, rang, rekord, treiber
from app.marktlage.sources import FRED, YAHOO, series_key
from app.util.timeutil import iso, today_local

log = logging.getLogger(__name__)
CACHE_KEY = "marktlage.cache"
CACHE_VERSION = 3  # bei geändertem Karteninhalt erhöhen (0.124.3 Tachos, 0.124.5 Börsenkurse früher „veraltet“)
_LAG_MEMO: dict[tuple[str, str], tuple[Any, dict[str, Any]]] = {}  # bester Versatz je Paar bis zum nächsten Cache
# übliche Frequenz inkl. normalem Veröffentlichungsverzug (Tage) – „veraltet“ ab dem Doppelten
USUAL_DAYS = {"t": 2, "d": 4, "w": 12, "m": 60, "q": 125}  # t: Börsenkurse (0.124.5) – veraltet nach > 4 Tagen
SOURCE = {"fred": "FRED (St. Louis Fed)", "yahoo": "Yahoo Finance", "fng": T.CRYPTO_SOURCE.replace("Quelle: ", ""),
          "stable": "DefiLlama", "cboe": "Cboe"}


# ----------------------------------------------------------------------------------------------------
# Daten
# ----------------------------------------------------------------------------------------------------

class Data:
    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.db = ctx.db

    def bad(self, sid: str) -> str | None:
        return self.db.get_state(f"marktlage.bad.fred:{sid}")

    def fred(self, sid: str) -> C.Series:
        if self.bad(sid):
            return []
        return C.to_series(self.db.q("SELECT date, value FROM macro_series WHERE series=? ORDER BY date",
                                     (f"fred:{sid}",)))

    def fred_rows(self, sid: str) -> list[tuple[str, float, str]]:
        if self.bad(sid):
            return []
        return [(r[0], float(r[1]), r[2]) for r in self.db.q(
            "SELECT date, value, published FROM macro_series WHERE series=? ORDER BY date", (f"fred:{sid}",))]

    def macro(self, series: str) -> C.Series:
        return C.to_series(self.db.q("SELECT date, value FROM macro_series WHERE series=? ORDER BY date", (series,)))

    def yahoo(self, sym: str) -> C.Series:
        return C.to_series([(d, v) for d, v, _ in self.ctx.store.daily_closes(series_key(sym))])


# ----------------------------------------------------------------------------------------------------
# Hilfen
# ----------------------------------------------------------------------------------------------------

def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def thin(s: C.Series, start: date | None = None, weekly: bool = True, dec: int = 4) -> list[list[Any]]:
    """Für Charts: ab ``start``, bei Tagesreihen auf Wochenschlüsse (Freitag) ausgedünnt; letzter Wert immer dabei."""
    pts = [p for p in s if start is None or p[0] >= start]
    if weekly and len(pts) > 400:
        keep = C.weekly(pts)
        if keep and pts and keep[-1][0] != pts[-1][0]:
            keep.append(pts[-1])
        pts = keep
    return [[d.isoformat(), round(v, dec)] for d, v in pts]


def stale(last: date | None, freq: str, today: date) -> bool:
    return last is None or (today - last).days > 2 * USUAL_DAYS[freq]


def held(raw: list[C.Stage], current: C.Stage) -> tuple[C.Stage, bool]:
    """Hysterese: gezeigte Stufe und ob ein Wechsel noch unbestätigt ist."""
    if not raw:
        return current, False
    by_key = {s.key: s for s in raw}
    by_key[current.key] = current
    key = C.hysteresis([s.key for s in raw])
    shown = by_key.get(key or current.key, current)
    return shown, shown.key != current.key


def _pend(shown: C.Stage, current: C.Stage) -> str:
    """Hinweis, wenn der Satz (aktueller Wert) schon eine neue Stufe beschreibt, die gezeigte Stufe aber noch die alte
    ist (Hysterese) – so widerspricht der Klartext nie der Zahl (0.124.1)."""
    if shown.key == current.key:
        return ""
    return _fill(T.PENDING, alt=shown.word, neu=current.word)


def arrow(direction: str) -> str:
    return {"steigend": "↗", "fallend": "↘", "seitwärts": "→"}.get(direction, "")


def card(key: str, layer: str, **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"key": key, "layer": layer, "title": T.TITLE.get(key, key), "intro": T.INTRO.get(key, ""),
            "status": "ok", "stage": C.NONE.as_dict(), "value_text": "–", "date": None, "source": "",
            "direction": "unbekannt", "arrow": "", "now": "", "up": "", "down": "", "lines": [], "notes": [],
            "chart": None, "compare": None, "stale": False, "pending": False}
    base.update(kw)
    return base


def missing(key: str, layer: str, why: str, source: str = "") -> dict[str, Any]:
    return card(key, layer, status="missing", now=T.MISSING.format(fehler=why), source=source)


def pct_txt(v: float | None, dec: int = 1) -> str:
    return f"{num(v, dec, sign=True)} %" if v is not None else "–"


def pp_txt(v: float | None, dec: int = 2) -> str:
    return f"{num(v, dec, sign=True)} %-Pkt." if v is not None else "–"


def bio(v_mio: float | None) -> str:
    return f"{num(v_mio / 1e6, 2)} Bio. USD" if v_mio is not None else "–"


def _five_years(today: date) -> date:
    return date(today.year - 5, today.month, min(today.day, 28))


def _fill(tpl: str, **kw: Any) -> str:
    try:
        return tpl.format(**kw)
    except (KeyError, IndexError, ValueError):
        return tpl


# ----------------------------------------------------------------------------------------------------
# Ebene 1 – Finanzbedingungen
# ----------------------------------------------------------------------------------------------------

def card_impulse(data: Data, today: date) -> dict[str, Any]:
    parts = {"dollar": data.fred("DTWEXBGS"), "rate": data.fred("DGS10"), "oil": data.fred("DCOILWTICO"),
             "spread": data.fred("BAA10Y")}
    bad = [sid for sid in ("DTWEXBGS", "DGS10", "DCOILWTICO", "BAA10Y") if data.bad(sid)]
    if bad:
        return card("impuls", "fc", status="error", now=T.BAD_SERIES + f" ({', '.join(bad)})", source=SOURCE["fred"])
    if any(not v for v in parts.values()):
        return missing("impuls", "fc", "FRED-Reihen fehlen noch", SOURCE["fred"])
    r = C.fc_impulse(parts)
    s = r["series"]
    if not s:
        return card("impuls", "fc", status="missing", now=f"Finanzbedingungs-Impuls: {T.TOO_SHORT}.",
                    source=SOURCE["fred"])
    d, v = s[-1]
    raw = [C.stage_impulse(x) for _, x in s[-30:]]
    cur = C.stage_impulse(v)
    st, pending = held(raw, cur)
    direction = C.direction(s, d, 91, 0.1)
    lines: list[str] = []
    tre: list[tuple[str, float, str]] = []
    for k, _ in C.IMPULSE_PARTS:
        ch = C.value_at(r["parts"][k]["change"], d, 7)
        z = C.value_at(r["parts"][k]["z"], d, 7)
        if ch is None or z is None:
            continue
        chg = pct_txt((math.exp(ch) - 1) * 100, 0) if k in ("dollar", "oil") else pp_txt(ch)
        chg_full = f"{chg} in sechs Monaten"
        lines.append(f"{T.IMPULS_PART_LABEL[k]} {chg} → {T.IMPULS_EFFECT[z > 0]}")
        tre.append((T.IMPULS_PARTS[k], z, chg_full if not tre else chg))
    wert = num(v, 2, sign=True)
    now = " ".join(x for x in (_fill(T.STATE_IMPULS[cur.key], wert=wert), treiber(tre), T.DIR_IMPULS[direction],
                                  _pend(st, cur)) if x)
    notes = [T.IMPULS_LEAD]
    nfci = data.fred("NFCI")
    nf_line = None
    if nfci:
        nd, nv = nfci[-1]
        ndir = C.direction(nfci, nd, 91, 0.05)
        nf_line = _fill(T.NFCI_TEXT["pos" if nv > 0 else "neg"], wert=num(nv, 2, sign=True))
        lines.append(nf_line + " " + T.NFCI_SIGN)
        if (v >= 0.25 and nv > 0 and ndir == "steigend") or (v <= -0.25 and nv < 0 and ndir == "fallend"):
            notes.insert(0, T.MIXED)
    start = _five_years(today)
    chart: dict[str, Any] = {"kind": "line", "series": [{"name": "Impuls (positiv = lockerer)",
                                                         "data": thin(s, start, False, 3)}],
                             "marks": [0.25, -0.25], "unit": ""}
    if nfci:
        chart["series"].append({"name": "NFCI (über 0 = straffer)", "data": thin(nfci, start, False, 3),
                                "dash": True})
    return card("impuls", "fc", stage=st.as_dict(), value_text=wert, value=v, date=_iso(d), source=SOURCE["fred"],
                direction=direction, arrow=arrow(direction), now=now, up=T.UP_IMPULS, down=T.DOWN_IMPULS,
                lines=lines, notes=notes, chart=chart, compare="impuls", pending=pending,
                stale=stale(d, "w", today), nfci=nf_line)


def card_curve(data: Data, today: date) -> dict[str, Any]:
    if data.bad("T10Y2Y"):
        return card("kurve", "fc", status="error", now=T.BAD_SERIES, source=SOURCE["fred"])
    s = data.fred("T10Y2Y")
    if not s:
        return missing("kurve", "fc", "FRED-Reihe T10Y2Y fehlt noch", SOURCE["fred"])
    d, v = s[-1]
    raw = [C.stage_curve(x) for _, x in s[-30:]]
    cur = C.stage_curve(v)
    st, pending = held(raw, cur)
    direction = C.direction(s, d, 91, 0.1)
    notes = []
    recent = [x for dd, x in s if dd >= d - timedelta(days=730)]
    if v > 0 and recent and min(recent) < 0:
        notes.append(T.KURVE_REVERT)
    wert = pp_txt(v)
    now = " ".join(x for x in (_fill(T.STATE_KURVE[cur.key], wert=wert), T.DIR_KURVE[direction], _pend(st, cur))
                   if x)
    chart = {"kind": "line", "series": [{"name": "10 J. − 2 J. (%-Punkte)", "data": thin(s, _five_years(today))}],
             "marks": [0, 0.5], "unit": " %-Pkt."}
    return card("kurve", "fc", stage=st.as_dict(), value_text=wert, value=v, date=_iso(d), source=SOURCE["fred"],
                direction=direction, arrow=arrow(direction), now=now, up=T.UP_KURVE, down=T.DOWN_KURVE,
                notes=notes, chart=chart, compare="kurve", pending=pending, stale=stale(d, "d", today))


# ----------------------------------------------------------------------------------------------------
# Ebene 2 – Liquidität
# ----------------------------------------------------------------------------------------------------

def _growth_stages(s: C.Series, days: list[date], accel_days: int, max_age: int, yoy_days: int = 365
                   ) -> list[C.Stage]:
    out = []
    for d in days:
        y, a = C.growth(s, d, accel_days, yoy_days=yoy_days, max_age_days=max_age)
        if y is not None and a is not None:
            out.append(C.stage_growth(y, a))
    return out


def card_net(data: Data, today: date) -> dict[str, Any]:
    bad = [x for x in ("WALCL", "WDTGAL", "RRPONTSYD") if data.bad(x)]
    if bad:
        return card("netto", "liq", status="error", now=T.BAD_SERIES + f" ({', '.join(bad)})", source=SOURCE["fred"])
    s = C.net_liquidity(data.fred("WALCL"), data.fred("WDTGAL"), data.fred("RRPONTSYD"))
    if len(s) < 70:
        return missing("netto", "liq", "Bilanzsumme, TGA oder Reverse Repo fehlen noch", SOURCE["fred"])
    d, v = s[-1]
    y, a = C.growth(s, d, 91, max_age_days=10)
    cur = C.stage_growth(y, a)
    st, pending = held(_growth_stages(s, [x for x, _ in s[-20:]], 91, 10), cur)
    yoy_s: C.Series = [(x, yv) for x, _ in s if x >= _five_years(today) - timedelta(days=400)
                       if (yv := C.yoy(s, x, max_age_days=10)) is not None]
    direction = C.direction(yoy_s, d, 91, 0.5) if yoy_s else "unbekannt"
    wert = pct_txt(y)
    now = " ".join(x for x in (_fill(T.STATE_GROWTH["netto"].get(cur.key, ""), wert=wert), T.DIR_GROWTH[direction],
                                  _pend(st, cur))
                   if x)
    lines = [_fill(T.NETTO_LEVEL, stand=bio(v), datum=date_de(d), beschl=pp_txt(a, 1))]
    yd = thin(yoy_s, _five_years(today), False, 2)
    chart = {"kind": "line", "series": [{"name": "Vorjahresrate (%)", "data": yd}], "marks": [0], "unit": " %"}
    return card("netto", "liq", stage=st.as_dict(), value_text=wert, value=y, accel=a, date=_iso(d),
                source=SOURCE["fred"], direction=direction, arrow=arrow(direction), now=now,
                up=T.UP_GROWTH["netto"], down=T.DOWN_GROWTH["netto"], lines=lines, chart=chart, compare="netto",
                pending=pending, stale=stale(d, "w", today))


def card_m2(data: Data, today: date) -> dict[str, Any]:
    if data.bad("M2SL"):
        return card("m2", "liq", status="error", now=T.BAD_SERIES, source=SOURCE["fred"])
    m2 = data.fred("M2SL")
    if len(m2) < 20:
        return missing("m2", "liq", "FRED-Reihe M2SL fehlt noch", SOURCE["fred"])
    yoy_s = [(d, y) for d, _ in m2 if (y := C.monthly_yoy(m2, d)) is not None]
    if len(yoy_s) < 4:
        return missing("m2", "liq", "zu wenig Historie", SOURCE["fred"])
    d, y = yoy_s[-1]
    accel = y - yoy_s[-4][1]
    stages = [C.stage_growth(yoy_s[i][1], yoy_s[i][1] - yoy_s[i - 3][1]) for i in range(max(3, len(yoy_s) - 12),
                                                                                       len(yoy_s))]
    cur = C.stage_growth(y, accel)
    st, pending = held(stages, cur)
    direction = "steigend" if accel > 0.3 else "fallend" if accel < -0.3 else "seitwärts"
    wert = pct_txt(y)
    now = " ".join(x for x in (_fill(T.STATE_GROWTH["m2"].get(cur.key, ""), wert=wert), T.DIR_GROWTH[direction],
                                  _pend(st, cur)) if x)
    lines = [_fill(T.M2_LEVEL, stand=f"{num(m2[-1][1] / 1000, 2)} Bio. USD", datum=m2[-1][0].strftime("%m/%Y"),
                   beschl=pp_txt(accel, 1))]
    ex = C.excess_money(m2, data.fred_rows("GDP"), today)
    notes = []
    if ex is not None:
        lines.append(_fill(T.EXCESS["pos" if ex > 0 else "neg"], wert=pp_txt(ex, 1)))
        notes.append(T.EXCESS_NOTE)
    chart = {"kind": "line", "series": [{"name": "M2 zum Vorjahr (%)", "data": thin(yoy_s, _five_years(today),
                                                                                    False, 2)}],
             "marks": [0], "unit": " %"}
    return card("m2", "liq", stage=st.as_dict(), value_text=wert, value=y, accel=accel, excess=ex, date=_iso(d),
                source=SOURCE["fred"], direction=direction, arrow=arrow(direction), now=now,
                up=T.UP_GROWTH["m2"], down=T.DOWN_GROWTH["m2"], lines=lines, notes=notes, chart=chart, compare="m2",
                pending=pending, stale=stale(d, "m", today))


def card_stable(data: Data, today: date) -> dict[str, Any]:
    s = data.macro("stable:usd")
    if len(s) < 500:
        return missing("stable", "liq", "DefiLlama-Daten fehlen noch", SOURCE["stable"])
    d, v = s[-1]
    y, a = C.growth(s, d, 90, max_age_days=5)
    chg90 = C.pct_change(s, d, 90, 5)
    days = [x for x, _ in s[-30:]]
    cur = C.stage_growth(y, a)
    st, pending = held(_growth_stages(s, days, 90, 5), cur)
    direction = "steigend" if (a or 0) > 0.5 else "fallend" if (a or 0) < -0.5 else "seitwärts"
    wert = pct_txt(y)
    now = " ".join(x for x in (_fill(T.STATE_GROWTH["stable"].get(cur.key, ""), wert=wert), T.DIR_GROWTH[direction],
                                  _pend(st, cur))
                   if x)
    lines = [_fill(T.STABLE_LEVEL, stand=f"{num(v / 1e9, 1)} Mrd. USD", chg90=pct_txt(chg90))]
    sd = [[p[0], round(p[1] / 1e9, 2)] for p in thin(s, _five_years(today))]
    chart = {"kind": "line", "series": [{"name": "Stablecoins (Mrd. USD)", "data": sd}], "unit": " Mrd."}
    return card("stable", "liq", stage=st.as_dict(), value_text=wert, value=y, accel=a, date=_iso(d),
                source=SOURCE["stable"], direction=direction, arrow=arrow(direction), now=now,
                up=T.UP_GROWTH["stable"], down=T.DOWN_GROWTH["stable"], lines=lines, chart=chart, compare="stable",
                pending=pending, stale=stale(d, "d", today))


# ----------------------------------------------------------------------------------------------------
# Ebene 3 – Konjunktur
# ----------------------------------------------------------------------------------------------------

def card_cfnai(data: Data, today: date) -> dict[str, Any]:
    if data.bad("CFNAI"):
        return card("cfnai", "konj", status="error", now=T.BAD_SERIES, source=SOURCE["fred"])
    pit = C.point_in_time(data.fred_rows("CFNAI"), today)
    m = C.ma3(pit)
    if len(m) < 4:
        return missing("cfnai", "konj", "FRED-Reihe CFNAI fehlt noch", SOURCE["fred"])
    d, v = m[-1]
    cur = C.stage_cfnai(v)
    st, pending = held([C.stage_cfnai(x) for _, x in m[-12:]], cur)
    direction = C.direction(m, d, 92, 0.1)
    prev12 = [x for dd, x in m[:-1] if dd >= d - timedelta(days=366)]
    notes = []
    if v < -0.70 and prev12 and max(prev12) >= 0:
        notes.append(T.CFNAI_RECESSION)
    if v > 0.20 and prev12 and min(prev12) < -0.70:
        notes.append(T.CFNAI_RECOVERY)
    if v > 0.70:
        notes.append(T.CFNAI_INFLATION)
    notes.append(T.CFNAI_NOTE)
    wert = num(v, 2, sign=True)
    now = " ".join(x for x in (_fill(T.STATE_CFNAI[cur.key], wert=wert), T.DIR_CFNAI[direction], _pend(st, cur))
                   if x)
    chart = {"kind": "line", "series": [{"name": "CFNAI, 3-Monats-Schnitt", "data": thin(m, _five_years(today),
                                                                                         False, 2)}],
             "marks": [0.2, 0, -0.7], "unit": ""}
    return card("cfnai", "konj", stage=st.as_dict(), value_text=wert, value=v, date=_iso(d), source=SOURCE["fred"],
                direction=direction, arrow=arrow(direction), now=now, up=T.UP_CFNAI, down=T.DOWN_CFNAI, notes=notes,
                chart=chart, compare="cfnai", pending=pending, stale=stale(d, "m", today))


# ----------------------------------------------------------------------------------------------------
# Ebene 4 – Märkte
# ----------------------------------------------------------------------------------------------------

def _trend_row(name: str, closes: C.Series) -> dict[str, Any] | None:
    t = C.trend(closes)
    if t is None:
        return None
    cur = t["stage"]
    st, pending = held([C.Stage(k, cur.word, cur.tone) if k == cur.key else C.stage_trend(k == "aufwaerts", 1 if
                        k == "aufwaerts" else -1 if k == "abwaerts" else 0) for k in C.trend_stages(closes)], cur)
    lage = "über" if t["above"] else "unter"
    neigung = "steigt" if t["slope"] > 0 else "fällt"
    text = _fill(T.STATE_TREND[cur.key], name=name, abstand=f"{num(abs(t['distance']), 1)} %", lage=lage,
                 neigung=neigung)
    text = " ".join(x for x in (text, _pend(st, cur)) if x)
    return {"name": name, "stage": st.as_dict(), "distance": t["distance"], "slope_pct": t["slope_pct"],
            "text": text, "date": _iso(t["date"]), "pending": pending, "above": t["above"]}


def card_trend(data: Data, today: date) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    charts: list[dict[str, Any]] = []
    dates: list[date] = []
    for sym in ("^NDX", "^GSPC", "BTC-USD"):
        s = data.yahoo(sym)
        r = _trend_row(T.TREND_NAMES[sym], s) if s else None
        if r is None:
            rows.append({"name": T.TREND_NAMES[sym], "stage": C.NONE.as_dict(), "text": "Kurshistorie fehlt noch.",
                         "sym": sym})
            continue
        r["sym"] = sym
        rd = date.fromisoformat(r["date"])
        if stale(rd, "t", today):  # 0.124.1: je Reihe (veraltetes Bitcoin geht nicht hinter aktuellen Indizes unter)
            r["text"] += " " + _fill(T.STALE, datum=date_de(rd)).capitalize() + "."
            r["stale"] = True
        rows.append(r)
        dates.append(rd)
        if sym in ("^NDX", "BTC-USD"):
            t = C.trend(s)
            start = _five_years(today)
            charts.append({"kind": "line", "title": T.TREND_NAMES[sym], "log": True, "compare": sym,
                           "series": [{"name": "Kurs", "data": thin(s, start, True, 2)},
                                      {"name": "200-Tage-Linie", "data": thin(t["ma_series"], start, True, 2),
                                       "dash": True}] if t else []})
    btc = data.yahoo("BTC-USD")
    lines = []
    mayer_v = C.mayer(C.calendar_daily(btc)) if btc else None
    ms = C.stage_mayer(mayer_v)
    if mayer_v is not None:
        lines.append(_fill(T.MAYER[ms.key], wert=num(mayer_v, 2)))
    by = {r.get("sym"): r for r in rows}
    ndx_k, btc_k = (by.get("^NDX") or {}).get("stage", {}).get("key"), (by.get("BTC-USD") or {}).get("stage", {}).get(
        "key")
    tone = "good" if ndx_k == btc_k == "aufwaerts" else "bad" if ndx_k == btc_k == "abwaerts" else \
        "none" if not (ndx_k and btc_k) or "none" in (ndx_k, btc_k) else "warn"
    word = T.LAYER_PHRASE["markt"][tone]
    if all(r["stage"]["key"] == "none" for r in rows):
        return missing("trend", "markt", "Kurshistorie (Yahoo) fehlt noch", SOURCE["yahoo"])
    now = " ".join(r["text"] for r in rows)
    return card("trend", "markt", stage={"key": tone, "word": word, "tone": tone}, value_text="",
                date=_iso(max(dates)) if dates else None, source=SOURCE["yahoo"], now=now, up=T.UP_TREND,
                down=T.DOWN_TREND, rows=rows, lines=lines, notes=[T.MAYER_NOTE], charts=charts, compare="^NDX",
                mayer={"value": mayer_v, "stage": ms.as_dict()},
                stale=any(r.get("stale") for r in rows) or not dates,
                stale_date=_iso(min(dates)) if dates else None)


def _ath_text(name: str, st: dict[str, Any]) -> str:
    mx = f"{num(abs(st['max']), 0)} %"
    if st["current"] > -1:
        return _fill(T.ATH_TOP, name=name, hoch=date_de(st["peak_date"]), seit=st["since"], max=mx)
    return _fill(T.ATH_LINE, name=name, abstand=f"{num(abs(st['current']), 0)} %", hoch=date_de(st["peak_date"]),
                 seit=st["since"], max=mx)


def card_ath(data: Data, today: date) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    charts: list[dict[str, Any]] = []
    for sym in ("^NDX", "BTC-USD"):
        s = data.yahoo(sym)
        st = C.drawdown_stats(s) if s else None
        if st is None:
            rows.append({"name": T.TREND_NAMES[sym], "text": "Kurshistorie fehlt noch."})
            continue
        st["since"] = str(s[0][0].year)
        rows.append({"name": T.TREND_NAMES[sym], "current": st["current"], "peak_date": _iso(st["peak_date"]),
                     "days": st["days_since_peak"], "max": st["max"], "max_date": _iso(st["max_date"]),
                     "text": _ath_text(T.TREND_NAMES[sym], st)})
        charts.append({"kind": "area", "title": T.TREND_NAMES[sym], "unit": " %",
                       "series": [{"name": "unter dem Hoch (%)", "data": thin(st["series"], None, True, 1)}]})
    if not charts:
        return missing("ath", "markt", "Kurshistorie (Yahoo) fehlt noch", SOURCE["yahoo"])
    return card("ath", "markt", stage={"key": "info", "word": "Einordnung", "tone": "none"}, source=SOURCE["yahoo"],
                now=" ".join(r["text"] for r in rows), up=T.UP_ATH, down=T.DOWN_ATH, rows=rows, charts=charts,
                date=_iso(today), compare="BTC-USD")


def card_breadth(data: Data, today: date) -> dict[str, Any]:
    r = C.ratio(data.yahoo("RSP"), data.yahoo("SPY"))
    t = C.trend(r)
    if t is None:
        return missing("breite", "markt", "Kurse von RSP/SPY fehlen noch", SOURCE["yahoo"])
    d = r[-1][0]
    cur = C.stage_breadth(t["above"], t["slope"])
    vals = [v for _, v in r]
    ma = C.sma(vals, 200)
    raw = [C.stage_breadth(vals[i] > m, m - p) for i in range(max(219, len(vals) - 30), len(vals))
           if (m := ma[i]) is not None and (p := ma[i - 20]) is not None]
    st, pending = held(raw, cur)
    chg3, chg12 = C.pct_change(r, d, 91), C.pct_change(r, d, 365)
    direction = "steigend" if (chg3 or 0) > 1 else "fallend" if (chg3 or 0) < -1 else "seitwärts"
    now = " ".join(x for x in (_fill(T.STATE_BREITE[cur.key], chg3=pct_txt(chg3), chg12=pct_txt(chg12)),
                               _pend(st, cur)) if x)
    start = _five_years(today)
    chart = {"kind": "line", "series": [{"name": "RSP ÷ SPY", "data": thin(r, start, True, 4)},
                                        {"name": "200-Tage-Linie", "data": thin(t["ma_series"], start, True, 4),
                                         "dash": True}], "unit": ""}
    return card("breite", "markt", stage=st.as_dict(), value_text=num(t["distance"], 1, sign=True) + " % zur Linie",
                date=_iso(d), source=SOURCE["yahoo"], direction=direction, arrow=arrow(direction), now=now,
                up=T.UP_BREITE, down=T.DOWN_BREITE, chart=chart, compare=None, pending=pending,
                stale=stale(d, "t", today))


def card_mood(data: Data, today: date) -> dict[str, Any]:
    out_rows: list[dict[str, Any]] = []
    lines: list[str] = []
    notes: list[str] = []
    charts: list[dict[str, Any]] = []
    gauges: list[dict[str, Any]] = []
    extreme_fear = extreme_greed = False
    fng = data.macro("fng:crypto")
    if fng:
        d, v = fng[-1]
        cls = data.db.get_state("marktlage.fng_class") or {}
        st = C.stage_crypto_fear(v, cls.get("class") if cls.get("date") == d.isoformat() else None)
        hist = [x for _, x in fng]
        extra = ", ".join(x for x in (rang(hist[:-1], v, fng[0][0]), rekord(fng)) if x)
        out_rows.append({"name": "Krypto", "stage": st.as_dict(), "value": v, "date": _iso(d),
                         "text": _fill(T.STATE_FEAR[st.key], markt="Krypto", wert=num(v, 0)) +
                         (f" Das ist {extra}." if extra else ""), "source": T.CRYPTO_SOURCE})
        extreme_fear |= st.key == "extreme_angst"
        extreme_greed |= st.key == "extreme_gier"
        gauges.append(_gauge(fng, "Krypto", st.word, T.CRYPTO_SOURCE, today, "d"))
        charts.append({"kind": "line", "title": "Krypto-Angst-Index (1 Jahr)", "marks": [25, 75], "unit": "",
                       "series": [{"name": "Krypto Fear & Greed", "data": thin(fng, today - timedelta(days=366),
                                                                               False, 0)}]})
    fg = C.fear_greed(data.yahoo("^GSPC"), data.yahoo("^VIX"), data.yahoo("SPY"), data.yahoo("TLT"),
                      data.yahoo("HYG"), data.yahoo("IEF"), data.yahoo("RSP"), data.macro("cboe:pc_total"))
    if fg["series"]:
        d, v = fg["series"][-1]
        cur = C.stage_fear(v)
        st, pending = held([C.stage_fear(x) for _, x in fg["series"][-30:]], cur)
        parts = []
        for k in C.FEAR_PARTS:
            p = fg["parts"].get(k)
            if p is None:
                continue
            word = next(w for lim, w in T.FEAR_PART_WORD if p < lim)
            parts.append({"name": T.FEAR_PART[k], "value": p, "word": word})
        out_rows.append({"name": "Aktien", "stage": st.as_dict(), "value": v, "date": _iso(d), "parts": parts,
                         "text": _fill(T.STATE_FEAR[cur.key], markt="Aktien (eigener Index)", wert=num(v, 0)) +
                         f" Aus {fg['n_used']} von {fg['n_total']} Bestandteilen." +
                         (" " + _pend(st, cur) if pending else ""), "pending": pending})
        extreme_fear |= v < 25
        extreme_greed |= v > 75
        gauges.append(_gauge(fg["series"], "Aktien", cur.word, "eigener Index", today, "t"))
        charts.append({"kind": "line", "title": "Aktien-Angst-Index (1 Jahr)", "marks": [25, 75], "unit": "",
                       "series": [{"name": "Aktien-Angst-&-Gier",
                                   "data": thin(fg["series"], today - timedelta(days=366), False, 0)}]})
        notes.append(T.FEAR_SELF)
    vix, vix3 = data.yahoo("^VIX"), data.yahoo("^VIX3M")
    if vix:
        vs = C.stage_vix(vix[-1][1])
        lines.append(_fill(T.VIX[vs.key], wert=num(vix[-1][1], 1)))
        if vix3:
            r = C.ratio(vix, vix3)
            if r:
                rs = C.stage_vix_ratio(r[-1][1])
                lines.append(_fill(T.VIX_RATIO[rs.key], wert=num(r[-1][1], 2)))
                extreme_fear |= r[-1][1] > 1
    if extreme_fear:
        notes.insert(0, T.FEAR_EXTREME)
    if extreme_greed:
        notes.insert(0, T.GREED_EXTREME)
    if not out_rows:
        return missing("stimmung", "markt", "Stimmungsdaten fehlen noch", "alternative.me, Yahoo")
    main = next((r for r in out_rows if r["name"] == "Aktien"), out_rows[0])
    return card("stimmung", "markt", stage=main["stage"], value_text=f"{main['name']} {num(main['value'], 0)}",
                date=main["date"],
                source="alternative.me (Krypto), Yahoo/Cboe (Aktien)", now=" ".join(r["text"] for r in out_rows),
                up=T.UP_FEAR, down=T.DOWN_FEAR, rows=out_rows, lines=lines, notes=notes, charts=charts, gauges=gauges,
                compare="fear_equity", stale=stale(date.fromisoformat(main["date"]), "t", today))


GAUGE_BACK = (("vor 1 Woche", 7), ("vor 1 Monat", 30), ("vor 1 Jahr", 365))


def _gauge(s: C.Series, title: str, word: str, note: str, today: date | None = None, freq: str = "d"
           ) -> dict[str, Any]:
    """Tacho (0.124.2): aktueller Wert mit Wort (Stufe des aktuellen Werts) und Vergleichswerte von früher."""
    d, v = s[-1]
    then = [{"label": lbl, "value": round(x)} for lbl, days in GAUGE_BACK
            if (x := C.value_at(s, d - timedelta(days=days), 7)) is not None]
    return {"kind": "gauge", "title": title, "value": round(v, 1), "word": word, "note": note, "date": _iso(d),
            "stale": stale(d, freq, today) if today else False,
            "then": then, "zones": [[25, "extreme Angst"], [45, "Angst"], [55, "neutral"], [75, "Gier"],
                                    [100, "extreme Gier"]]}


def card_channel(data: Data, today: date) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    charts: list[dict[str, Any]] = []
    for sym, xfun, start, extra in (("^NDX", C.ndx_x, date(1985, 10, 1), None),
                                    ("BTC-USD", C.btc_x, date(2014, 9, 17), T.KANAL_BTC)):
        w = C.weekly(data.yahoo(sym))
        ch = C.channel_robust(w, xfun, start)
        name = T.TREND_NAMES[sym]
        if ch is None:
            rows.append({"name": name, "stage": C.NONE.as_dict(), "text": "Kurshistorie fehlt noch."})
            continue
        st = C.stage_channel(ch["dev"])
        lo, hi = ch["range"]
        text = _fill(T.STATE_KANAL[st.key], name=name) + " " + _fill(T.KANAL_RANGE, von=num(lo, 1, sign=True),
                                                                      bis=num(hi, 1, sign=True))
        rows.append({"name": name, "stage": st.as_dict(), "sigma": ch["dev"], "range": [lo, hi], "text": text,
                     "note": extra})
        step = max(1, len(ch["fit"]) // 700)  # höchstens ~700 Punkte je Linie (Seite bleibt leicht)
        fit = ch["fit"][::step] + ([ch["fit"][-1]] if (len(ch["fit"]) - 1) % step else [])
        bands = [[[d.isoformat(), round(f * math.exp(k * ch["sigma"]), 2)] for d, f in fit] for k in (-2, -1, 0, 1, 2)]
        px = [(d, v) for d, v in w if d >= ch["start"]]
        px = px[::step] + ([px[-1]] if (len(px) - 1) % step else [])
        charts.append({"kind": "rainbow", "title": name, "log": True, "bands": bands,
                       "price": [[d.isoformat(), round(v, 2)] for d, v in px], "labels": [b[1] for b in C.BANDS]})
    if not charts:
        return missing("kanal", "markt", "Kurshistorie (Yahoo) fehlt noch", SOURCE["yahoo"])
    main = rows[0]
    return card("kanal", "markt", stage=main["stage"], value_text=f"{num(main.get('sigma'), 1, sign=True)} σ"
                if main.get("sigma") is not None else "–", source=SOURCE["yahoo"],
                now=" ".join(r["text"] for r in rows), up=T.UP_KANAL, down=T.DOWN_KANAL, rows=rows, charts=charts,
                notes=[T.KANAL_NOTE] + [r["note"] for r in rows if r.get("note")], date=_iso(today), compare="^NDX")


def card_corr(data: Data, today: date) -> dict[str, Any]:
    btc = data.yahoo("BTC-USD")
    if not btc:
        return missing("korrelation", "markt", "Bitcoin-Kurse fehlen noch", SOURCE["yahoo"])
    rows: list[dict[str, Any]] = []
    series: list[dict[str, Any]] = []
    for sym in ("^NDX", "GC=F", "DX-Y.NYB"):
        other = data.yahoo(sym)
        rc = C.rolling_corr(btc, other) if other else []
        if not rc:
            continue
        v = rc[-1][1]
        st = C.stage_corr(v)
        wk = C.weekly_corr(btc, other)
        ws = C.stage_corr(wk)
        text = T.CORR[sym][st.key]
        mixed = wk is not None and ws.key != st.key
        rows.append({"name": T.CORR_NAMES[sym], "value": v, "weekly": wk, "stage": st.as_dict(), "text": text,
                     "mixed": T.CORR_MIXED if mixed else None, "date": _iso(rc[-1][0])})
        series.append({"name": f"mit {T.CORR_NAMES[sym]}", "data": thin(rc, today - timedelta(days=3 * 366), True, 2)})
    if not rows:
        return missing("korrelation", "markt", "Vergleichskurse fehlen noch", SOURCE["yahoo"])
    main = rows[0]
    chart = {"kind": "line", "series": series, "marks": [0.5, 0.2, -0.2], "unit": "", "min": -1, "max": 1}
    return card("korrelation", "markt", stage=main["stage"], value_text=num(main["value"], 2, sign=True),
                date=main["date"], source=SOURCE["yahoo"], now=" ".join(r["text"] for r in rows), rows=rows,
                chart=chart, notes=[T.CORR_NOTE], stale=stale(date.fromisoformat(main["date"]), "t", today),
                compare="BTC-USD")


# ----------------------------------------------------------------------------------------------------
# Gesamtbild
# ----------------------------------------------------------------------------------------------------

def overall(cards: dict[str, dict[str, Any]]) -> dict[str, Any]:
    def tone(c: dict[str, Any] | None) -> str:
        return (c or {}).get("stage", {}).get("tone", "none") if c and c.get("status") == "ok" else "none"

    fc = tone(cards.get("impuls"))
    n, m = tone(cards.get("netto")), tone(cards.get("m2"))
    liq = "good" if n == m == "good" else "bad" if n == m == "bad" else "none" if "none" in (n, m) else "warn"
    konj_c = cards.get("cfnai")
    konj = tone(konj_c)
    konj_t = "good" if konj == "good" else konj
    markt = tone(cards.get("trend"))
    tones = {"fc": fc, "liq": liq, "konj": konj_t, "markt": markt}
    layers = []
    for k, label in T.LAYERS:
        layers.append({"key": k, "label": label, "tone": tones[k], "word": T.TONE_WORD[tones[k]],
                       "symbol": T.TONE_SYMBOL[tones[k]]})
    konj_word = (konj_c or {}).get("stage", {}).get("word", "ohne Daten")
    phrases = [_fill(T.LAYER_PHRASE[k][tones[k]], wort=konj_word) for k, _ in T.LAYERS]
    sentence = ", ".join(phrases) + "."
    mood = cards.get("stimmung")
    if mood and mood.get("status") == "ok":
        words = [f"{r['name']} {r['stage']['word']}" for r in mood.get("rows", [])]
        sentence += " Stimmung: " + ", ".join(words) + "."
    stable = cards.get("stable")
    crypto = None
    if stable and stable.get("status") == "ok":
        crypto = f"Für Krypto: Stablecoin-Menge {stable['stage']['word']} ({stable['value_text']} zum Vorjahr)."
    key = (fc, liq, konj_t, markt)
    meaning = T.MEANING.get(key) or " ".join(
        T.LAYER_MEANING[k][t] for k, t in (("fc", fc), ("markt", markt)) if t in T.LAYER_MEANING[k])
    return {"layers": layers, "sentence": sentence, "meaning": meaning, "crypto": crypto,
            "watch": watch(cards, tones)}


def watch(cards: dict[str, dict[str, Any]], tones: dict[str, str]) -> str:
    """Kennzahl, deren Stufenwechsel das Gesamtbild am ehesten drehen würde: oberste Ebene der Kette mit Gegenwind,
    darin die Kennzahl am nächsten an ihrer nächsten Schwelle."""
    for layer in ("fc", "liq", "konj", "markt"):
        if tones.get(layer) != "bad":
            continue
        if layer == "fc":
            return _fill(T.WATCH["fc"], wert=cards["impuls"]["value_text"])
        if layer == "liq":
            cands = [(abs(cards[k].get("accel") or 99), k) for k in ("netto", "m2")
                     if cards.get(k, {}).get("stage", {}).get("tone") == "bad"]
            k = min(cands)[1] if cands else "netto"
            return _fill(T.WATCH[k], wert=pp_txt(cards[k].get("accel"), 1))
        if layer == "konj":
            return _fill(T.WATCH["konj"], wert=cards["cfnai"]["value_text"])
        rows = [r for r in cards["trend"].get("rows", []) if r.get("sym") in ("^NDX", "BTC-USD")
                and r.get("distance") is not None and r["stage"]["key"] == "abwaerts"]
        if rows:
            r = min(rows, key=lambda x: abs(x["distance"]))
            return _fill(T.WATCH["markt"], name=r["name"], wert=pct_txt(r["distance"]))
    if tones.get("fc") == "good" and cards.get("impuls", {}).get("status") == "ok":
        return _fill(T.WATCH["fc_good"], wert=cards["impuls"]["value_text"])
    if cards.get("impuls", {}).get("status") == "ok":
        return _fill(T.WATCH["fc"], wert=cards["impuls"]["value_text"])
    return T.WATCH["none"]


# ----------------------------------------------------------------------------------------------------
# Vergleichsdaten
# ----------------------------------------------------------------------------------------------------

COMPARE = (  # (Schlüssel, Bezeichnung, Vorjahresveränderung als „pct“ oder „diff“, Preis (log-Achse wählbar))
    ("impuls", "Finanzbedingungs-Impuls", "diff", False),
    ("nfci", "NFCI", "diff", False),
    ("kurve", "Zinskurve 10 − 2 J.", "diff", False),
    ("netto", "Netto-Fed-Liquidität", "pct", False),
    ("m2", "Geldmenge M2", "pct", False),
    ("stable", "Stablecoins", "pct", False),
    ("cfnai", "CFNAI (3-Monats-Schnitt)", "diff", False),
    ("^NDX", "Nasdaq 100", "pct", True),
    ("^GSPC", "S&P 500", "pct", True),
    ("BTC-USD", "Bitcoin", "pct", True),
    ("GC=F", "Gold", "pct", True),
    ("DX-Y.NYB", "Dollar-Index", "pct", False),
    ("fear_equity", "Aktien-Angst-Index", "diff", False),
    ("fear_crypto", "Krypto-Angst-Index", "diff", False),
)


def compare_series(data: Data, today: date) -> dict[str, C.Series]:
    out: dict[str, C.Series] = {}
    parts = {"dollar": data.fred("DTWEXBGS"), "rate": data.fred("DGS10"), "oil": data.fred("DCOILWTICO"),
             "spread": data.fred("BAA10Y")}
    out["impuls"] = C.fc_impulse(parts)["series"] if all(parts.values()) else []
    out["nfci"] = data.fred("NFCI")
    out["kurve"] = C.weekly(data.fred("T10Y2Y"))
    out["netto"] = C.net_liquidity(data.fred("WALCL"), data.fred("WDTGAL"), data.fred("RRPONTSYD"))
    out["m2"] = data.fred("M2SL")
    out["stable"] = C.weekly(data.macro("stable:usd"))
    out["cfnai"] = C.ma3(C.point_in_time(data.fred_rows("CFNAI"), today))
    for sym in ("^NDX", "^GSPC", "BTC-USD", "GC=F", "DX-Y.NYB"):
        out[sym] = C.weekly(data.yahoo(sym))
    fg = C.fear_greed(data.yahoo("^GSPC"), data.yahoo("^VIX"), data.yahoo("SPY"), data.yahoo("TLT"),
                      data.yahoo("HYG"), data.yahoo("IEF"), data.yahoo("RSP"), data.macro("cboe:pc_total"))
    out["fear_equity"] = C.weekly(fg["series"])
    out["fear_crypto"] = C.weekly(data.macro("fng:crypto"))
    # 0.124.1: alle Reihen auf dasselbe Raster (Freitag = Wochenschluss) – der Browser vergleicht nur gleiche Daten;
    # vorher lagen Netto-Liquidität (Mittwoch), M2 und CFNAI (Monatserster) daneben und waren nicht vergleichbar.
    # Monatsreihen gelten bis zum nächsten Monatswert (höchstens 45 Tage).
    monthly = {"m2", "cfnai"}
    return {k: C.weekly(v, max_age_days=45 if k in monthly else 10) for k, v in out.items()}


def yoy_series(key: str, s: C.Series) -> C.Series:
    kind = next((k for c, _, k, _ in COMPARE if c == key), "pct")
    return C.weekly_yoy(s) if kind == "pct" else C.weekly_diff_yoy(s)


# ----------------------------------------------------------------------------------------------------
# Service
# ----------------------------------------------------------------------------------------------------

BUILDERS: tuple[tuple[str, Callable[[Data, date], dict[str, Any]]], ...] = (
    ("impuls", card_impulse), ("kurve", card_curve), ("netto", card_net), ("m2", card_m2),
    ("stable", card_stable), ("cfnai", card_cfnai), ("trend", card_trend), ("ath", card_ath),
    ("breite", card_breadth), ("stimmung", card_mood), ("kanal", card_channel), ("korrelation", card_corr),
)


class MarktlageService:
    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.data = Data(ctx)

    def compute(self, today: date | None = None) -> dict[str, Any]:
        today = today or today_local()
        t0 = time.monotonic()
        cards: dict[str, dict[str, Any]] = {}
        layer_of = {"impuls": "fc", "kurve": "fc", "netto": "liq", "m2": "liq", "stable": "liq", "cfnai": "konj"}
        for key, fn in BUILDERS:
            try:
                cards[key] = fn(self.data, today)
            except Exception as e:  # Fehler bleiben auf die Karte beschränkt
                log.exception("Marktlage: Kennzahl %s fehlgeschlagen", key)
                cards[key] = card(key, layer_of.get(key, "markt"), status="error",
                                  now=f"Berechnung fehlgeschlagen ({type(e).__name__}).")
        res = {"version": CACHE_VERSION, "computed_at": iso(datetime.now(UTC)), "today": today.isoformat(),
               "cards": cards, "overall": overall(cards), "sources": self.source_status(),
               "seconds": round(time.monotonic() - t0, 2)}
        return res

    def refresh_cache(self) -> dict[str, Any]:
        res = self.compute()
        self.ctx.db.set_state(CACHE_KEY, res)
        cmp_ = self.compare_payload()
        self.ctx.db.set_state("marktlage.compare", cmp_)
        return {"cards": len(res["cards"]), "seconds": res["seconds"]}

    def cached(self) -> dict[str, Any] | None:
        c = self.ctx.db.get_state(CACHE_KEY)
        return c if isinstance(c, dict) and c.get("version") == CACHE_VERSION else None

    def has_data(self) -> bool:
        return bool(self.ctx.db.scalar("SELECT 1 FROM macro_series LIMIT 1")) or bool(
            self.ctx.db.scalar("SELECT 1 FROM price_daily WHERE series LIKE 'marktlage:%' LIMIT 1"))

    def source_status(self) -> list[dict[str, Any]]:
        rows = self.ctx.db.q("SELECT source_id, name, last_success, last_error, consecutive_failures FROM "
                             "source_status WHERE kind='macro' ORDER BY source_id")
        return [{"id": r[0], "name": r[1] or r[0], "ok": not r[4], "last": r[2], "error": r[3]} for r in rows]

    # -- Vergleich ---------------------------------------------------------------------------------
    def compare_payload(self) -> dict[str, Any]:
        today = today_local()
        ser = compare_series(self.data, today)
        out = []
        for key, label, kind, price in COMPARE:
            s = ser.get(key) or []
            out.append({"key": key, "label": label, "yoy": kind, "price": price,
                        "data": [[d.isoformat(), round(v, 6)] for d, v in s]})
        return {"series": out, "computed_at": iso(datetime.now(UTC))}

    def best_lag(self, a: str, b: str) -> dict[str, Any]:
        stamp = (self.ctx.db.get_state(CACHE_KEY) or {}).get("computed_at")
        memo = _LAG_MEMO.get((a, b))
        if memo and memo[0] == stamp:
            return memo[1]
        res = self._best_lag(a, b)
        _LAG_MEMO[(a, b)] = (stamp, res)
        return res

    def _best_lag(self, a: str, b: str) -> dict[str, Any]:
        today = today_local()
        ser = compare_series(self.data, today)
        sa, sb = ser.get(a) or [], ser.get(b) or []
        res = C.lag_stability(yoy_series(a, sa), yoy_series(b, sb))
        for w in res.get("windows", []):
            w["start"], w["end"] = w["start"].isoformat(), w["end"].isoformat()
        return res

    # -- eigene Positionen -------------------------------------------------------------------------
    def positions(self, limit: int | None = 10) -> list[dict[str, Any]]:
        val = self.ctx.valuation()
        if val is None:
            return []
        total = val.total_value or 0.0
        start = today_local() - timedelta(days=500)
        out = []
        pos = sorted((p for p in val.positions if not p.asset.is_fiat and p.value > 0), key=lambda p: -p.value)
        for p in pos[:limit] if limit else pos:
            series = self.ctx.prices.series_for(p.asset)
            closes = C.to_series([(r["date"], r["close"]) for r in self.ctx.store.daily_range(series, start)]) \
                if series else []
            row: dict[str, Any] = {"name": p.asset.name, "asset_id": p.asset_id,
                                   "weight": (p.value / total) if total else None}
            t = C.trend(closes) if len(closes) >= 220 else None
            if t is None:
                row["trend"] = "zu wenig Historie"
            else:
                row["trend"] = T.POSITION_TREND[t["stage"].key]
                row["distance"] = t["distance"]
                row["distance_text"] = pct_txt(t["distance"])
            out.append(row)
        return out

    def portfolio_drawdown(self) -> dict[str, Any] | None:
        from app.analytics import periods as P

        hist = self.ctx.history_with_live()
        if hist is None or len(hist.dates) < 30:
            return None
        dates, idx = P.index_series(hist, P.total_series(hist), 0, len(hist.dates) - 1, True)
        s = [(d, float(x) + 1.0) for d, x in zip(dates, idx, strict=True)]
        st = C.drawdown_stats(s)
        if st is None:
            return None
        st["since"] = str(s[0][0].year)
        return {"text": _ath_text("Dein Portfolio", st), "current": st["current"], "max": st["max"],
                "days": st["days_since_peak"], "chart": {"kind": "area", "title": "Dein Portfolio", "unit": " %",
                                                         "series": [{"name": "unter dem Hoch (%)",
                                                                     "data": thin(st["series"], None, True, 1)}]}}


def marktlage_service(ctx: Any) -> MarktlageService:
    return MarktlageService(ctx)


def headline(ctx: Any) -> str | None:
    """Gesamtbild-Satz für die Übersicht (nur aus dem Cache)."""
    c = MarktlageService(ctx).cached()
    return (c or {}).get("overall", {}).get("sentence")


__all__ = ["COMPARE", "FRED", "YAHOO", "MarktlageService", "betrag", "headline", "marktlage_service"]
