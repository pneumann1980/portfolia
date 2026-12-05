"""Rechenkern der Marktlage – reine Funktionen ohne Datenbank und Netz (Formeln in docs/MARKTLAGE.md).

Reihen sind sortierte Listen ``[(date, float)]``. Stufen sind ``Stage``-Werte mit Wort und Ton (``good`` = Rückenwind,
``warn`` = neutral/gemischt, ``bad`` = Gegenwind). Schwellen: ``≥``/``≤`` gelten jeweils für die äußere Stufe (z. B. ein
Impuls von genau +0,25 ist „lockerer“, genau −0,25 „straffer“); Abweichungen davon stehen an der Funktion.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import numpy as np

from app.analytics.performance import drawdown

Series = list[tuple[date, float]]


@dataclass(frozen=True)
class Stage:
    key: str
    word: str
    tone: str  # good | warn | bad | none

    def as_dict(self) -> dict[str, Any]:
        return {"key": self.key, "word": self.word, "tone": self.tone}


NONE = Stage("none", "keine Daten", "none")


# ----------------------------------------------------------------------------------------------------
# Reihen-Hilfen
# ----------------------------------------------------------------------------------------------------

def to_series(rows: Sequence[tuple[Any, Any]]) -> Series:
    out = []
    for d, v in rows:
        if v is None:
            continue
        dd = d if isinstance(d, date) else date.fromisoformat(str(d)[:10])
        fv = float(v)
        if math.isfinite(fv):
            out.append((dd, fv))
    out.sort(key=lambda x: x[0])
    return out


def on_or_before(s: Series, d: date) -> tuple[date, float] | None:
    i = _bisect(s, d)
    return s[i] if i >= 0 else None


def _bisect(s: Series, d: date) -> int:
    lo, hi = 0, len(s)
    while lo < hi:
        mid = (lo + hi) // 2
        if s[mid][0] <= d:
            lo = mid + 1
        else:
            hi = mid
    return lo - 1


def value_at(s: Series, d: date, max_age_days: int | None = None) -> float | None:
    p = on_or_before(s, d)
    if p is None or (max_age_days is not None and (d - p[0]).days > max_age_days):
        return None
    return p[1]


def fridays(start: date, end: date) -> list[date]:
    d = start + timedelta(days=(4 - start.weekday()) % 7)
    out = []
    while d <= end:
        out.append(d)
        d += timedelta(days=7)
    return out


def weekly(s: Series, weekday: int = 4, max_age_days: int = 6) -> Series:
    """Wochenreihe: letzter Wert am oder vor dem Stichtag (Standard Freitag = Wochenschluss)."""
    if not s:
        return []
    start = s[0][0] + timedelta(days=(weekday - s[0][0].weekday()) % 7)
    out = []
    d = start
    while d <= s[-1][0]:
        v = value_at(s, d, max_age_days)
        if v is not None:
            out.append((d, v))
        d += timedelta(days=7)
    return out


def change(s: Series, d: date, days: int, *, log: bool = False, max_age_days: int = 10) -> float | None:
    """Veränderung über ``days`` Kalendertage bis ``d``: Differenz bzw. log-Änderung."""
    a, b = value_at(s, d - timedelta(days=days), max_age_days), value_at(s, d, max_age_days)
    if a is None or b is None:
        return None
    if log:
        return math.log(b / a) if a > 0 and b > 0 else None
    return b - a


def yoy(s: Series, d: date, *, days: int = 365, max_age_days: int = 45) -> float | None:
    """Veränderung gegenüber dem Vorjahr in % (Wert am/vor ``d`` gegen Wert am/vor ``d`` − 365 Tage)."""
    a, b = value_at(s, d - timedelta(days=days), max_age_days), value_at(s, d, max_age_days)
    if a is None or b is None or a == 0:
        return None
    return (b / a - 1.0) * 100.0


def pct_change(s: Series, d: date, days: int, max_age_days: int = 10) -> float | None:
    return yoy(s, d, days=days, max_age_days=max_age_days)


def expanding_z(values: Sequence[float | None], min_n: int) -> list[float | None]:
    """Z-Score je Zeitpunkt über alle bisherigen Werte (expandierendes Fenster, Stichproben-Standardabweichung);
    ``None`` solange weniger als ``min_n`` Werte vorliegen."""
    out: list[float | None] = []
    n = 0
    mean = m2 = 0.0
    for v in values:
        if v is None:
            out.append(None)
            continue
        n += 1
        delta = v - mean
        mean += delta / n
        m2 += delta * (v - mean)
        if n < min_n or n < 2:
            out.append(None)
            continue
        sd = math.sqrt(m2 / (n - 1))
        out.append((v - mean) / sd if sd > 0 else 0.0)
    return out


def percentile_rank(window: Sequence[float], x: float) -> float:
    """Perzentilrang 0–100: Anteil der Fensterwerte ≤ ``x``."""
    if not window:
        return float("nan")
    return 100.0 * sum(1 for w in window if w <= x) / len(window)


def rolling_percentile(values: Sequence[float | None], window: int, min_n: int | None = None) -> list[float | None]:
    """Perzentilrang je Position über die letzten ``window`` **Positionen** (Handelstage) – fehlende Werte (``None``)
    bleiben Lücken und füllen das Fenster nicht mit älteren Werten auf (0.124.1). ``min_n``: mindestens so viele
    vorhandene Werte im Fenster, sonst ``None``."""
    out: list[float | None] = []
    for i, v in enumerate(values):
        if v is None:
            out.append(None)
            continue
        win = [x for x in values[max(0, i - window + 1):i + 1] if x is not None]
        out.append(percentile_rank(win, v) if len(win) >= (min_n or 1) else None)
    return out


def sma(values: Sequence[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if n <= 0 or len(values) < n:
        return out
    c = np.cumsum(np.asarray(values, dtype=float))
    c = np.concatenate([[0.0], c])
    for i in range(n - 1, len(values)):
        out[i] = float((c[i + 1] - c[i + 1 - n]) / n)
    return out


def hysteresis(stages: Sequence[str], n: int = 3) -> str | None:
    """Gezeigte Stufe: ein Wechsel gilt erst, wenn die neue Stufe an ``n`` aufeinanderfolgenden Beobachtungen gilt."""
    if not stages:
        return None
    cur = stages[0]
    run_key, run = cur, 0
    for s in stages:
        if s == cur:
            run_key, run = cur, 0
            continue
        if s == run_key:
            run += 1
        else:
            run_key, run = s, 1
        if run >= n:
            cur, run = s, 0
    return cur


def direction(s: Series, d: date, days: int, flat: float, *, relative: bool = False) -> str:
    """„steigend“, „fallend“ oder „seitwärts“ über ``days`` Kalendertage (Toleranz ``flat``, absolut oder in %)."""
    a, b = value_at(s, d - timedelta(days=days), 45), value_at(s, d, 45)
    if a is None or b is None:
        return "unbekannt"
    delta = ((b / a - 1.0) * 100.0 if a else 0.0) if relative else b - a
    if abs(delta) <= flat:
        return "seitwärts"
    return "steigend" if delta > 0 else "fallend"


# ----------------------------------------------------------------------------------------------------
# Stufen
# ----------------------------------------------------------------------------------------------------

def stage_impulse(v: float | None) -> Stage:
    if v is None:
        return NONE
    if v >= 1:
        return Stage("deutlich_lockerer", "deutlich lockerer", "good")
    if v >= 0.25:
        return Stage("lockerer", "lockerer", "good")
    if v > -0.25:
        return Stage("unveraendert", "unverändert", "warn")
    if v > -1:
        return Stage("straffer", "straffer", "bad")
    return Stage("deutlich_straffer", "deutlich straffer", "bad")


def stage_curve(v: float | None) -> Stage:
    if v is None:
        return NONE
    if v < 0:
        return Stage("invers", "invers", "bad")
    if v <= 0.5:
        return Stage("flach", "flach", "warn")
    return Stage("normal", "normal", "good")


def stage_growth(yoy_v: float | None, accel: float | None) -> Stage:
    """Wachstum und Beschleunigung (Vorjahresrate heute minus vor 13 Wochen bzw. 3 Monaten)."""
    if yoy_v is None or accel is None:
        return NONE
    if yoy_v > 0:
        return Stage("waechst_zunehmend", "wächst zunehmend", "good") if accel > 0 else \
            Stage("waechst_langsamer", "wächst, aber langsamer", "warn")
    return Stage("schrumpft_weniger", "schrumpft, aber weniger", "warn") if accel > 0 else \
        Stage("schrumpft_zunehmend", "schrumpft zunehmend", "bad")


def stage_cfnai(v: float | None) -> Stage:
    if v is None:
        return NONE
    if v > 0.20:
        return Stage("ueber_trend", "über Trend", "good")
    if v >= 0:
        return Stage("im_trend", "im Trend", "good")
    if v >= -0.70:
        return Stage("unter_trend", "unter Trend", "warn")
    return Stage("schwach", "schwach", "bad")


def stage_trend(above: bool | None, slope: float | None) -> Stage:
    if above is None or slope is None:
        return NONE
    if above and slope > 0:
        return Stage("aufwaerts", "Aufwärtstrend", "good")
    if not above and slope < 0:
        return Stage("abwaerts", "Abwärtstrend", "bad")
    return Stage("unklar", "Trend unklar", "warn")


def stage_mayer(v: float | None) -> Stage:
    if v is None:
        return NONE
    if v < 0.8:
        return Stage("guenstig", "historisch günstig", "good")
    if v <= 1.5:
        return Stage("normal", "normal", "warn")
    if v <= 2.4:
        return Stage("erhitzt", "erhitzt", "warn")
    return Stage("ueberhitzt", "historisch überhitzt", "bad")


def stage_breadth(above: bool | None, slope: float | None) -> Stage:
    if above is None or slope is None:
        return NONE
    if above and slope > 0:
        return Stage("breit", "breit getragen", "good")
    if not above and slope < 0:
        return Stage("schmal", "von wenigen Großen getragen", "bad")
    return Stage("gemischt", "gemischt", "warn")


def stage_fear(v: float | None) -> Stage:
    """Aktien-Angst-&-Gier-Index 0–100 (eigene Festlegung: < 25, 25–45, 45–55, 55–75, > 75)."""
    if v is None:
        return NONE
    if v < 25:
        return Stage("extreme_angst", "extreme Angst", "bad")
    if v < 45:
        return Stage("angst", "Angst", "warn")
    if v <= 55:
        return Stage("neutral", "neutral", "warn")
    if v <= 75:
        return Stage("gier", "Gier", "warn")
    return Stage("extreme_gier", "extreme Gier", "bad")


def stage_crypto_fear(v: float | None, cls: str | None = None) -> Stage:
    """Krypto-Index: Einstufung von alternative.me übernehmen; ohne sie dieselben Grenzen wie der Aktien-Index."""
    if v is None:
        return NONE
    words = {"extreme Angst": "extreme_angst", "Angst": "angst", "neutral": "neutral", "Gier": "gier",
             "extreme Gier": "extreme_gier"}
    if cls in words:
        tone = "bad" if words[cls].startswith("extreme") else "warn"
        return Stage(words[cls], cls, tone)
    return stage_fear(v)


def stage_vix(v: float | None) -> Stage:
    if v is None:
        return NONE
    if v < 15:
        return Stage("ruhig", "ruhig", "good")
    if v < 20:
        return Stage("normal", "normal", "good")
    if v <= 30:
        return Stage("nervoes", "nervös", "warn")
    return Stage("stress", "Stress", "bad")


def stage_vix_ratio(v: float | None) -> Stage:
    if v is None:
        return NONE
    if v < 0.9:
        return Stage("entspannt", "entspannt", "good")
    if v <= 1.0:
        return Stage("angespannt", "angespannt", "warn")
    return Stage("akute_angst", "akute Angst", "bad")


def stage_corr(v: float | None) -> Stage:
    if v is None:
        return NONE
    if v > 0.5:
        return Stage("stark_mit", "läuft stark mit", "warn")
    if v >= 0.2:
        return Stage("eher_mit", "läuft eher mit", "warn")
    if v >= -0.2:
        return Stage("eigenstaendig", "eigenständig", "warn")
    return Stage("gegenlaeufig", "läuft eher gegenläufig", "warn")


BANDS = (("ausverkauf", "Ausverkauf"), ("guenstig", "günstig"), ("unter_trend", "unter Trend"),
         ("ueber_trend", "über Trend"), ("teuer", "teuer"), ("ueberhitzung", "Überhitzung"))


def stage_channel(sigma: float | None) -> Stage:
    if sigma is None:
        return NONE
    idx = 0 if sigma <= -2 else 1 if sigma < -1 else 2 if sigma < 0 else 3 if sigma < 1 else 4 if sigma < 2 else 5
    tone = ("good", "good", "warn", "warn", "warn", "bad")[idx]
    return Stage(BANDS[idx][0], BANDS[idx][1], tone)


# ----------------------------------------------------------------------------------------------------
# Kennzahlen
# ----------------------------------------------------------------------------------------------------

IMPULSE_PARTS = (("dollar", True), ("rate", False), ("oil", True), ("spread", False))  # (Name, log-Änderung)
IMPULSE_WEEKS = 26
IMPULSE_MIN_WEEKS = 5 * 52


def fc_impulse(parts: dict[str, Series], end: date | None = None) -> dict[str, Any]:
    """Finanzbedingungs-Impuls: 26-Wochen-Änderung je Komponente (Wochenschluss Freitag), Z-Score über ein
    expandierendes Fenster (Mindesthistorie 5 Jahre), Vorzeichen umgedreht (positiv = lockerer), Mittelwert der vier.

    Rückgabe: ``series`` [(Freitag, Index)], ``parts`` je Komponente die Reihe der Z-Scores (umgedreht) und der
    Änderungen (Rohwerte: log-Änderung bzw. %-Punkte)."""
    if any(not parts.get(k) for k, _ in IMPULSE_PARTS):
        return {"series": [], "parts": {}, "reason": "Komponenten fehlen"}
    start = max(parts[k][0][0] for k, _ in IMPULSE_PARTS) + timedelta(days=7 * IMPULSE_WEEKS)
    stop = end or min(parts[k][-1][0] for k, _ in IMPULSE_PARTS)
    days = fridays(start, stop)
    changes: dict[str, list[float | None]] = {}
    zs: dict[str, list[float | None]] = {}
    for k, is_log in IMPULSE_PARTS:
        ch = [change(parts[k], d, 7 * IMPULSE_WEEKS, log=is_log) for d in days]
        changes[k] = ch
        zs[k] = [(-z if z is not None else None) for z in expanding_z(ch, IMPULSE_MIN_WEEKS)]
    series: Series = []
    for i, d in enumerate(days):
        vals = [zs[k][i] for k, _ in IMPULSE_PARTS]
        if all(v is not None for v in vals):
            series.append((d, sum(v for v in vals if v is not None) / len(vals)))
    out_parts = {k: {"z": [(d, z) for d, z in zip(days, zs[k], strict=True) if z is not None],
                     "change": [(d, c) for d, c in zip(days, changes[k], strict=True) if c is not None]}
                 for k, _ in IMPULSE_PARTS}
    return {"series": series, "parts": out_parts,
            "reason": None if series else "zu wenig Historie (mindestens 5 Jahre)"}


def net_liquidity(walcl: Series, tga: Series, rrp_bn: Series) -> Series:
    """Netto-Fed-Liquidität (Mio. USD) je Mittwoch: Bilanzsumme − TGA − Reverse Repo × 1000 (RRP in Mrd. USD; Wert
    vom selben Mittwoch, sonst der letzte davor)."""
    tga_d = dict(tga)
    out: Series = []
    for d, w in walcl:
        t = tga_d.get(d)
        r = value_at(rrp_bn, d, 10)
        if t is None or r is None:
            continue
        out.append((d, w - t - r * 1000.0))
    return out


def growth(s: Series, d: date, accel_days: int, *, yoy_days: int = 365, max_age_days: int = 45
           ) -> tuple[float | None, float | None]:
    """(Vorjahresrate %, Beschleunigung in %-Punkten gegenüber der Vorjahresrate vor ``accel_days`` Tagen)."""
    now = yoy(s, d, days=yoy_days, max_age_days=max_age_days)
    before = yoy(s, d - timedelta(days=accel_days), days=yoy_days, max_age_days=max_age_days)
    return now, (now - before) if now is not None and before is not None else None


def point_in_time(rows: Sequence[tuple[Any, Any, Any]], asof: date) -> Series:
    """Werte, die zum Stichtag schon veröffentlicht waren (``rows`` = (Datum, Wert, veröffentlicht))."""
    out = []
    for d, v, pub in rows:
        p = date.fromisoformat(str(pub)[:10]) if pub else date.fromisoformat(str(d)[:10])
        if p <= asof:
            out.append((date.fromisoformat(str(d)[:10]), float(v)))
    out.sort()
    return out


def monthly_yoy(s: Series, d: date, months: int = 12) -> float | None:
    """Vorjahresrate einer Monatsreihe am letzten Monatswert ≤ ``d`` (gegen denselben Monat ``months`` früher)."""
    p = on_or_before(s, d)
    if p is None:
        return None
    y, m = divmod(p[0].month - 1 - months, 12)
    prev = dict(s).get(date(p[0].year + y, m + 1, 1))
    return (p[1] / prev - 1.0) * 100.0 if prev else None


def excess_money(m2: Series, gdp_rows: Sequence[tuple[Any, Any, Any]], asof: date) -> float | None:
    """M2-Vorjahresrate − Vorjahresrate des nominalen BIP (nur BIP-Werte, die zum Stichtag veröffentlicht waren;
    bis zum nächsten Wert konstant)."""
    m2_yoy = monthly_yoy(m2, asof)
    gdp = point_in_time(gdp_rows, asof)
    if m2_yoy is None or len(gdp) < 5:
        return None
    last = gdp[-1]
    prev = dict(gdp).get(date(last[0].year - 1, last[0].month, 1))
    if not prev:
        return None
    return m2_yoy - (last[1] / prev - 1.0) * 100.0


def ma3(s: Series) -> Series:
    """Gleitender 3-Monats-Durchschnitt einer Monatsreihe (nur drei aufeinanderfolgende Monate)."""
    out = []
    for i in range(2, len(s)):
        a, b, c = s[i - 2], s[i - 1], s[i]
        if (c[0].year * 12 + c[0].month) - (a[0].year * 12 + a[0].month) == 2:
            out.append((c[0], (a[1] + b[1] + c[1]) / 3.0))
    return out


def trend(closes: Series, n: int = 200, slope_days: int = 20) -> dict[str, Any] | None:
    """200-Tage-Linie (je Beobachtung, Handels- bzw. Kalendertage je nach Reihe), Abstand in % und Steigung
    (Änderung der Linie über ``slope_days`` Beobachtungen)."""
    if len(closes) < n + slope_days:
        return None
    vals = [v for _, v in closes]
    ma = sma(vals, n)
    last, prev = ma[-1], ma[-1 - slope_days]
    if last is None or prev is None:
        return None
    px = vals[-1]
    above = px > last
    return {"date": closes[-1][0], "close": px, "ma": last, "distance": (px / last - 1.0) * 100.0,
            "slope": last - prev, "slope_pct": (last / prev - 1.0) * 100.0, "above": above,
            "stage": stage_trend(above, last - prev), "ma_series": [(d, m) for (d, _), m in zip(closes, ma, strict=True)
                                                                    if m is not None]}


def trend_stages(closes: Series, n: int = 200, slope_days: int = 20, last: int = 30) -> list[str]:
    """Stufen der letzten ``last`` Beobachtungen (für die Hysterese)."""
    vals = [v for _, v in closes]
    ma = sma(vals, n)
    out = []
    for i in range(max(n - 1 + slope_days, len(vals) - last), len(vals)):
        m, p = ma[i], ma[i - slope_days]
        if m is None or p is None:
            continue
        out.append(stage_trend(vals[i] > m, m - p).key)
    return out


def calendar_daily(closes: Series) -> Series:
    """Auf Kalendertage auffüllen (letzter Schluss gilt weiter) – für Bitcoin-200-Tage auf Kalenderbasis."""
    if not closes:
        return []
    out = []
    d, i = closes[0][0], 0
    while d <= closes[-1][0]:
        while i + 1 < len(closes) and closes[i + 1][0] <= d:
            i += 1
        out.append((d, closes[i][1]))
        d += timedelta(days=1)
    return out


def mayer(closes_calendar: Series) -> float | None:
    if len(closes_calendar) < 200:
        return None
    return closes_calendar[-1][1] / (sum(v for _, v in closes_calendar[-200:]) / 200.0)


def drawdown_stats(s: Series) -> dict[str, Any] | None:
    """Abstand zum Allzeithoch: aktuell (%), Datum des Hochs, Tage seit dem Hoch, größter Rückgang (%) mit Datum des
    Tiefs; ``series`` = Drawdown je Beobachtung (vorhandene Funktion ``analytics.performance.drawdown``)."""
    if len(s) < 2:
        return None
    arr = np.asarray([v for _, v in s], dtype=float)
    dd = drawdown(arr)
    peak_i = int(np.argmax(arr))  # Allzeithoch (erstes Auftreten)
    min_i = int(np.argmin(dd))
    return {"current": float(dd[-1]) * 100.0, "peak_date": s[peak_i][0], "peak": float(arr[peak_i]),
            "days_since_peak": (s[-1][0] - s[peak_i][0]).days, "max": float(dd[min_i]) * 100.0,
            "max_date": s[min_i][0], "series": [(d, float(x) * 100.0) for (d, _), x in zip(s, dd, strict=True)]}


def common(a: Series, b: Series) -> tuple[list[date], list[float], list[float]]:
    db_ = dict(b)
    ds, xa, xb = [], [], []
    for d, v in a:
        if d in db_:
            ds.append(d)
            xa.append(v)
            xb.append(db_[d])
    return ds, xa, xb


def ratio(a: Series, b: Series) -> Series:
    ds, xa, xb = common(a, b)
    return [(d, x / y) for d, x, y in zip(ds, xa, xb, strict=True) if y]


def corr(x: Sequence[float], y: Sequence[float]) -> float | None:
    if len(x) < 3 or len(x) != len(y):
        return None
    ax, ay = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    sx, sy = ax.std(), ay.std()
    if sx == 0 or sy == 0:
        return None
    return float(np.mean((ax - ax.mean()) * (ay - ay.mean())) / (sx * sy))


def log_returns_common(series: Sequence[Series]) -> tuple[list[date], list[list[float]]]:
    """Log-Renditen auf Tagen, an denen **alle** Reihen einen Schluss haben (Bewegungen dazwischen fließen in die
    Rendite des nächsten gemeinsamen Tages ein)."""
    sets = [dict(s) for s in series]
    days = sorted(set.intersection(*(set(s) for s in sets))) if sets else []
    rets: list[list[float]] = [[] for _ in series]
    out_days = []
    for i in range(1, len(days)):
        ok = all(sets[k][days[i - 1]] > 0 and sets[k][days[i]] > 0 for k in range(len(series)))
        if not ok:
            continue
        out_days.append(days[i])
        for k in range(len(series)):
            rets[k].append(math.log(sets[k][days[i]] / sets[k][days[i - 1]]))
    return out_days, rets


def rolling_corr(a: Series, b: Series, window: int = 90) -> Series:
    days, (ra, rb) = log_returns_common([a, b])
    out: Series = []
    for i in range(window - 1, len(days)):
        c = corr(ra[i - window + 1:i + 1], rb[i - window + 1:i + 1])
        if c is not None:
            out.append((days[i], c))
    return out


def weekly_corr(a: Series, b: Series, weeks: int = 52) -> float | None:
    wa, wb = weekly(a), weekly(b)
    days, (ra, rb) = log_returns_common([wa, wb])
    if len(days) < weeks:
        return None
    return corr(ra[-weeks:], rb[-weeks:])


# -- Trendkanal --------------------------------------------------------------------------------------

def channel(weekly_closes: Series, xfun: Callable[[date], float], start: date | None = None) -> dict[str, Any] | None:
    """Regression ln(Kurs) gegen ``xfun(Datum)``; Abweichung des letzten Werts in Standardabweichungen der Residuen."""
    pts = [(d, v) for d, v in weekly_closes if v > 0 and (start is None or d >= start)]
    if len(pts) < 104:
        return None
    x = np.asarray([xfun(d) for d, _ in pts], dtype=float)
    y = np.log(np.asarray([v for _, v in pts], dtype=float))
    b, a = np.polyfit(x, y, 1)
    resid = y - (a + b * x)
    sd = float(resid.std())
    if sd <= 0:
        return None
    return {"a": float(a), "b": float(b), "sigma": sd, "dev": float(resid[-1] / sd), "start": pts[0][0],
            "fit": [(d, float(math.exp(a + b * xi))) for (d, _), xi in zip(pts, x, strict=True)]}


def ndx_x(d: date) -> float:
    return (d - date(1985, 1, 1)).days / 365.25


GENESIS = date(2009, 1, 3)


def btc_x(d: date) -> float:
    return math.log((d - GENESIS).days)


def channel_robust(weekly_closes: Series, xfun: Callable[[date], float], start: date) -> dict[str, Any] | None:
    """Kanal ab ``start`` sowie ab ``start`` + 1 und + 2 Jahre: Spannweite der Abweichung (σ)."""
    base = channel(weekly_closes, xfun, start)
    if base is None:
        return None
    devs = [base["dev"]]
    for k in (1, 2):
        c = channel(weekly_closes, xfun, date(start.year + k, start.month, min(start.day, 28)))
        if c is not None:
            devs.append(c["dev"])
    base["range"] = (min(devs), max(devs))
    return base


# -- Aktien-Angst-&-Gier ------------------------------------------------------------------------------

FEAR_PARTS = ("momentum", "volatilitaet", "haefen", "anleihen", "breite", "putcall")


def _ret(s: dict[date, float], days: list[date], i: int, n: int) -> float | None:
    if i - n < 0:
        return None
    a, b = s.get(days[i - n]), s.get(days[i])
    return (b / a - 1.0) if a and b else None


def fear_greed(gspc: Series, vix: Series, spy: Series, tlt: Series, hyg: Series, ief: Series, rsp: Series,
               putcall: Series | None = None, window: int = 504) -> dict[str, Any]:
    """Eigener Aktien-Angst-&-Gier-Index: Perzentilrang (0–100, hoch = Gier) je Bestandteil über die letzten 504
    Handelstage; Index = Mittelwert der verfügbaren Bestandteile (Put/Call nur mit ≥ 252 Werten im Fenster)."""
    days = [d for d, _ in gspc]
    g = dict(gspc)
    v, sp, tl, hy, ie, rs = (dict(x) for x in (vix, spy, tlt, hyg, ief, rsp))
    gv = [x for _, x in gspc]
    ma125 = sma(gv, 125)
    vix_days = [d for d in days if d in v]
    vix_ma50 = dict(zip(vix_days, sma([v[d] for d in vix_days], 50), strict=True))
    br_days = [d for d in days if d in rs and d in sp and sp[d]]
    br = [rs[d] / sp[d] for d in br_days]
    br_ma = dict(zip(br_days, sma(br, 125), strict=True))
    br_val = dict(zip(br_days, br, strict=True))
    pc = dict(putcall or [])
    pc5: dict[date, float] = {}  # 5-Tage-Schnitt nur aus fünf vorhandenen aufeinanderfolgenden Handelstagen
    for i in range(4, len(days)):
        vals5 = [pc.get(days[k]) for k in range(i - 4, i + 1)]
        if all(x is not None for x in vals5):
            pc5[days[i]] = sum(x for x in vals5 if x is not None) / 5.0
    raw: dict[str, list[float | None]] = {k: [] for k in FEAR_PARTS}
    for i, d in enumerate(days):
        m125 = ma125[i]
        raw["momentum"].append(g[d] / m125 - 1.0 if m125 else None)
        m = vix_ma50.get(d)
        raw["volatilitaet"].append(-(v[d] / m) if m and d in v else None)  # umgekehrt: hoch = Gier
        a, b = _ret(sp, days, i, 20), _ret(tl, days, i, 20)
        raw["haefen"].append(a - b if a is not None and b is not None else None)
        a, b = _ret(hy, days, i, 20), _ret(ie, days, i, 20)
        raw["anleihen"].append(a - b if a is not None and b is not None else None)
        bm = br_ma.get(d)
        raw["breite"].append(br_val[d] / bm - 1.0 if bm and d in br_val else None)
        p = pc5.get(d)
        raw["putcall"].append(-p if p is not None else None)  # umgekehrt: viele Puts = Angst
    pct = {k: rolling_percentile(raw[k], window, 252 if k == "putcall" else None) for k in FEAR_PARTS}
    index: Series = []
    used: list[int] = []
    for i, d in enumerate(days):
        vals = [pct[k][i] for k in FEAR_PARTS]
        avail = [x for x in vals if x is not None]
        if len(avail) >= 3:
            index.append((d, sum(avail) / len(avail)))
            used.append(len(avail))
    last = {k: (pct[k][-1] if pct[k] else None) for k in FEAR_PARTS}
    raw_last = {k: (raw[k][-1] if raw[k] else None) for k in FEAR_PARTS}
    return {"series": index, "parts": last, "raw": raw_last, "n_used": used[-1] if used else 0,
            "n_total": len(FEAR_PARTS)}


# -- Vergleich: Versatz und Stabilität ---------------------------------------------------------------

def weekly_yoy(s: Series) -> Series:
    """Vorjahresveränderung (%) auf Wochenbasis (Freitag), Grundlage der Versatz-Korrelation (nie Niveaus)."""
    w = weekly(s, max_age_days=40)
    out: Series = []
    wd = dict(w)
    for d, v in w:
        prev = wd.get(d - timedelta(days=364))
        if prev:
            out.append((d, (v / prev - 1.0) * 100.0 if prev > 0 and v > 0 else v - prev))
    return out


def weekly_diff_yoy(s: Series) -> Series:
    """Vorjahresveränderung als Differenz (für Reihen mit Vorzeichenwechsel, z. B. Zinskurve, Indizes um 0)."""
    w = weekly(s, max_age_days=40)
    wd = dict(w)
    return [(d, v - wd[d - timedelta(days=364)]) for d, v in w if (d - timedelta(days=364)) in wd]


def lag_corr(a: Series, b: Series, lag_weeks: int, start: date | None = None, end: date | None = None
             ) -> tuple[float | None, int]:
    """Korrelation von ``a`` mit ``b`` um ``lag_weeks`` Wochen nach vorn geschoben (positiv: ``b`` von früher wird
    neben ``a`` gelegt – läuft ``b`` vorweg, ist die Korrelation bei positivem Versatz hoch)."""
    bd = {d + timedelta(days=7 * lag_weeks): v for d, v in b}
    xs, ys = [], []
    for d, v in a:
        if (start and d < start) or (end and d > end):
            continue
        w = bd.get(d)
        if w is not None:
            xs.append(v)
            ys.append(w)
    return corr(xs, ys), len(xs)


def best_lag(a: Series, b: Series, max_weeks: int = 52, start: date | None = None, end: date | None = None,
             min_n: int = 52) -> tuple[int, float] | None:
    best: tuple[int, float] | None = None
    for k in range(-max_weeks, max_weeks + 1):
        c, n = lag_corr(a, b, k, start, end)
        if c is None or n < min_n:
            continue
        if best is None or c > best[1]:
            best = (k, c)
    return best


def lag_stability(a: Series, b: Series, max_weeks: int = 52, window_years: int = 3, tolerance_weeks: int = 9
                  ) -> dict[str, Any]:
    """Bester Versatz über die ganze gemeinsame Historie und je rollierendem 3-Jahres-Fenster (jährlich verschoben);
    „stabil“, wenn alle Fenster höchstens ±2 Monate (9 Wochen) vom Gesamtwert abweichen."""
    total = best_lag(a, b, max_weeks)
    if total is None or not a or not b:
        return {"total": None, "windows": [], "stable": None}
    first = max(a[0][0], b[0][0] + timedelta(days=7 * max_weeks))
    last = min(a[-1][0], b[-1][0] + timedelta(days=7 * max_weeks))
    windows: list[dict[str, Any]] = []
    y = first.year
    while date(y + window_years, first.month, 1) <= last:
        s, e = date(y, first.month, 1), date(y + window_years, first.month, 1)
        bl = best_lag(a, b, max_weeks, s, e, min_n=104)
        if bl is not None:
            windows.append({"start": s, "end": e, "lag": bl[0], "corr": bl[1]})
        y += 1
    stable = bool(windows) and all(abs(w["lag"] - total[0]) <= tolerance_weeks for w in windows)
    return {"total": {"lag": total[0], "corr": total[1]}, "windows": windows, "stable": stable if windows else None}
