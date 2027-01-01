"""Risiko-Kennzahlen, Cashflow und Entwicklungsszenario (0.125.0) – reine Rechnungen auf der Tageshistorie.

Risiko (Zeitraum der Performance-Seite, TTWROR-Tagesrenditen, Bewertungslücken neutral wie bei der Rendite):

* **Volatilität p. a.** = Standardabweichung der Tagesrenditen × √365. Die Historie hat Kalendertage; an Tagen ohne
  Handel (Wochenende) ist die Rendite von Wertpapieren 0 – deshalb √365 und nicht √252, sonst wäre die Schwankung
  eines Wertpapierdepots um √(365/252) zu hoch. Krypto handelt täglich; beides zusammen bleibt so vergleichbar.
* **Sharpe** = (TTWROR p. a. − risikofreier Zins p. a.) / Volatilität; **Sortino** teilt durch die
  Abwärtsschwankung (nur Tage unter dem risikofreien Tageszins). Beide erst ab einem Jahr (wie die TTWROR p. a.).
* **Risikobeitrag je Position** (Euler-Zerlegung der Varianz auf den realisierten Tagesreihen): Beitrag zur
  Tagesrendite c_k = Gewicht am Vortag × Rendite der Position; Anteil am Risiko = Cov(c_k, r_Depot) / Var(r_Depot).
  Die Anteile summieren sich bis auf einen Rest (Umschichtungen am selben Tag, Gebühren) zu 100 %.

Alle Kennzahlen beschreiben die Vergangenheit; sie sind keine Prognose und keine Empfehlung.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date
from typing import Any

import numpy as np

from app.analytics.history import History
from app.analytics.performance import daily_returns
from app.analytics.periods import Series

MIN_DAYS = 30  # kürzere Zeiträume: keine Schwankungskennzahlen
SMALL_ABS, SMALL_REL = 100.0, 0.02  # Basis darunter: Tag bleibt für die Schwankung außen vor
JUMP_UP, JUMP_DOWN, JUMP_SIZE = 0.5, -0.35, 0.005  # Bewertungssprung am Buchungstag (siehe booking_jumps)
SQ = math.sqrt(365.0)
TOP = 10


def _window(s: Series, a: int, b: int, inc: bool) -> tuple[int, np.ndarray, np.ndarray]:
    """(erster Index, Tagesrenditen der Tage lo+1..b, gültig = Vortageswert + Zufluss > 0)."""
    pi, po = s.perf_flows()
    lo = 0 if inc else a
    v, i, o = s.values[lo:b + 1], pi[lo:b + 1], po[lo:b + 1]
    r = daily_returns(v, i, o)[1:]
    base = v[:-1] + i[1:]
    valid = base > 1e-9
    if valid.any():
        # Tage mit winziger Basis (Aufbauphase, erste Einzahlung, Reste nach Verkauf) liefern Scheinrenditen von
        # ±50 % und mehr, die jede Schwankungskennzahl dominieren: unter 2 % des mittleren Depotwerts (mind. 100 €)
        floor = max(SMALL_ABS, SMALL_REL * float(np.median(base[valid])))
        valid &= base >= floor
    return lo, r, valid


def booking_jumps(h: History, s: Series, lo: int, b: int, asset_ids: list[str] | None,
                  names: dict[str, str]) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """Tage mit Bewertungssprung beim Kauf/Verkauf: Die Position hat am Tag einen Zu- oder Abfluss und ihre
    Tagesrendite liegt über +50 % bzw. unter −35 % – Buchungswert und Tagesbewertung passen nicht zusammen (falscher
    Kurs oder Betrag in der Buchung, Einheitenfehler). Nur wesentliche Positionen (≥ 0,5 % des Depots am Vortag)."""
    idx = h.asset_index()
    rows = [idx[x] for x in (asset_ids if asset_ids is not None else h.asset_ids) if x in idx]
    bad = np.zeros(max(0, b - lo), dtype=bool)
    found: list[dict[str, Any]] = []
    base = s.values[lo:b]
    for k in rows:
        val, ain, aout = h.asset_value[k][lo:b + 1], h.asset_in[k][lo:b + 1], h.asset_out[k][lo:b + 1]
        rk = daily_returns(val, ain, aout)[1:]
        flow = (ain[1:] + aout[1:]) > 0.005
        size = np.maximum(val[:-1] + ain[1:], aout[1:]) >= JUMP_SIZE * np.maximum(base, 1e-9)
        hit = flow & size & ((rk > JUMP_UP) | (rk < JUMP_DOWN))
        for t in np.nonzero(hit)[0]:
            bad[t] = True
            found.append({"date": h.dates[lo + 1 + int(t)], "id": h.asset_ids[k],
                          "name": names.get(h.asset_ids[k], h.asset_ids[k]), "ret": float(rk[t])})
    found.sort(key=lambda x: x["date"])
    return bad, found


def risk(h: History, s: Series, a: int, b: int, inc: bool, ttwror_pa: float | None, rates_pct: np.ndarray,
         asset_ids: list[str] | None, names: dict[str, str], rf_info: dict[str, Any]) -> dict[str, Any]:
    lo, r, valid = _window(s, a, b, inc)
    total = int(valid.sum())
    bad, jumps = booking_jumps(h, s, lo, b, asset_ids, names)
    valid = valid & ~bad
    n = int(valid.sum())
    all_days = int(((s.values[lo:b] + s.perf_flows()[0][lo + 1:b + 1]) > 1e-9).sum())
    out: dict[str, Any] = {"days": n, "rf": rf_info, "enough": n >= MIN_DAYS, "skipped_small": all_days - total,
                           "jumps": jumps, "skipped_jumps": total - n}
    if n < MIN_DAYS:
        return out
    rv = r[valid]
    rf_d = (1.0 + rates_pct[lo + 1:b + 1] / 100.0) ** (1.0 / 365.0) - 1.0
    rf_v = rf_d[valid]
    vol = float(np.std(rv, ddof=1) * SQ)
    ex = rv - rf_v
    down = float(math.sqrt(float(np.mean(np.minimum(ex, 0.0) ** 2))) * SQ)
    rf_pa = float(np.prod(1.0 + rf_v) ** (365.0 / len(rf_v)) - 1.0)
    days = [h.dates[k] for k in range(lo + 1, b + 1)]
    vdays = [d for d, ok in zip(days, valid, strict=True) if ok]
    wi, bi = int(np.argmin(rv)), int(np.argmax(rv))
    out.update({
        "vol": vol, "downside": down, "rf_pa": rf_pa,
        "sharpe": (ttwror_pa - rf_pa) / vol if ttwror_pa is not None and vol > 1e-9 else None,
        "sortino": (ttwror_pa - rf_pa) / down if ttwror_pa is not None and down > 1e-9 else None,
        "worst": {"date": vdays[wi], "ret": float(rv[wi])}, "best": {"date": vdays[bi], "ret": float(rv[bi])},
        "neg_share": float(np.mean(rv < 0)),
        # Rendite p. a. aus denselben (bereinigten) Tagen – Grundlage der Szenario-Bandbreite
        "ret_pa_clean": float(np.prod(1.0 + rv) ** (365.0 / n) - 1.0) if n >= 365 else None,
    })
    out["items"], out["residual"], out["div_ratio"] = _contributions(h, s, lo, b, r, valid, asset_ids, names, vol)
    return out


def _contributions(h: History, s: Series, lo: int, b: int, rp: np.ndarray, valid: np.ndarray,
                   asset_ids: list[str] | None, names: dict[str, str],
                   vol_p: float) -> tuple[list[dict[str, Any]], float | None, float | None]:
    idx = h.asset_index()
    rows = [idx[x] for x in (asset_ids if asset_ids is not None else h.asset_ids) if x in idx]
    if not rows:
        return [], None, None
    v_prev = s.values[lo:b]
    var = float(np.var(rp[valid], ddof=1))
    if var <= 1e-18:
        return [], None, None
    gi = h.asset_gap_in if h.asset_gap_in is not None else np.zeros_like(h.asset_in)
    go = h.asset_gap_out if h.asset_gap_out is not None else np.zeros_like(h.asset_out)
    items: list[dict[str, Any]] = []
    wsig = 0.0
    rpv = rp[valid] - float(np.mean(rp[valid]))
    for k in rows:
        val = h.asset_value[k][lo:b + 1]
        if float(np.max(np.abs(val))) < 0.005:
            continue
        rk = daily_returns(val, h.asset_in[k][lo:b + 1] + gi[k][lo:b + 1],
                           h.asset_out[k][lo:b + 1] + go[k][lo:b + 1])[1:]
        with np.errstate(divide="ignore", invalid="ignore"):
            w = np.where(v_prev > 1e-9, val[:-1] / v_prev, 0.0)
        c = (w * rk)[valid]
        rc = float(np.sum((c - float(np.mean(c))) * rpv) / (len(c) - 1) / var)
        held = (val[:-1] > 1e-9)[valid]
        own = float(np.std(rk[valid][held], ddof=1) * SQ) if int(held.sum()) >= MIN_DAYS else None
        wm = float(np.mean(w[valid]))
        if own is not None:
            wsig += wm * own
        items.append({"id": h.asset_ids[k], "name": names.get(h.asset_ids[k], h.asset_ids[k]), "share": rc,
                      "weight": wm, "vol": own})
    items.sort(key=lambda x: -x["share"])
    total = sum(x["share"] for x in items)
    head, tail = items[:TOP], items[TOP:]
    if tail:
        head.append({"id": "other", "name": f"Sonstige ({len(tail)})", "share": sum(x["share"] for x in tail),
                     "weight": sum(x["weight"] for x in tail), "vol": None})
    div = vol_p / wsig if wsig > 1e-9 and vol_p < wsig else None  # nur ein echter Streuungseffekt
    return head, 1.0 - total, div


# -- Cashflow ---------------------------------------------------------------------------------------------------

PLAN_PER_MONTH = {"weekly": 52 / 12, "biweekly": 26 / 12, "semimonthly": 2.0, "monthly": 1.0, "bimonthly": 0.5,
                  "quarterly": 1 / 3}


def plan_monthly(plans: list[dict[str, Any]]) -> float:
    """Summe der aktiven Sparpläne je Monat (Ausführungen je Monat × Sparrate)."""
    tot = 0.0
    for p in plans:
        if p.get("status") != "active" or not p.get("effective_enabled"):
            continue
        tot += float(p.get("amount") or 0) * PLAN_PER_MONTH.get(str(p.get("freq")), 0.0)
    return tot


def cashflow(h: History, a: int, b: int, inc: bool, net_income: float | None) -> dict[str, Any]:
    """Ein-/Auszahlungen, Erträge und Gebühren je Monat im Zeitraum (Gesamtdepot). Über 36 Monate: je Jahr.
    Sparquote = Netto-Zufluss / Nettoeinkommen (nur wenn ein Einkommen hinterlegt ist)."""
    lo = 0 if inc else a + 1
    buckets: dict[str, dict[str, float]] = defaultdict(lambda: {"in": 0.0, "out": 0.0, "income": 0.0, "fees": 0.0})
    for i in range(lo, b + 1):
        d = h.dates[i]
        bk = buckets[f"{d.year:04d}-{d.month:02d}"]
        bk["in"] += float(h.inflow[i])
        bk["out"] += float(h.outflow[i])
        bk["income"] += float(h.income[i])
        bk["fees"] += float(h.fees[i])
    months = sorted(buckets)
    if not months:
        return {"rows": [], "unit": "month"}
    unit = "month"
    keys = months
    if len(months) > 36:
        unit = "year"
        yb: dict[str, dict[str, float]] = defaultdict(lambda: {"in": 0.0, "out": 0.0, "income": 0.0, "fees": 0.0})
        for m in months:
            for k2, x in buckets[m].items():
                yb[m[:4]][k2] += x
        buckets, keys = yb, sorted(yb)
    n_months = dict.fromkeys(keys, 1)
    if unit == "year":  # angebrochene Jahre: nur die Monate im Zeitraum
        for k in keys:
            n_months[k] = sum(1 for m in months if m.startswith(k))
    rows: list[dict[str, Any]] = []
    for k in keys:
        bx = buckets[k]
        net = bx["in"] - bx["out"]
        quota = net / (net_income * n_months[k]) if net_income else None
        rows.append({"key": k, "in": bx["in"], "out": bx["out"], "net": net, "income": bx["income"], "fees": bx["fees"],
                     "quota": quota})
    tot_in, tot_out = sum(r["in"] for r in rows), sum(r["out"] for r in rows)
    nm = len(months)
    return {"rows": rows, "unit": unit, "months": nm, "in": tot_in, "out": tot_out, "net": tot_in - tot_out,
            "income": sum(r["income"] for r in rows), "fees": sum(r["fees"] for r in rows),
            "avg_net": (tot_in - tot_out) / nm if nm else None,
            "quota": ((tot_in - tot_out) / (net_income * nm)) if net_income and nm else None}


# -- Szenario --------------------------------------------------------------------------------------------------

SEED = 20250101
PATHS = 2000


def scenario_fixed(start: float, monthly: float, years: int, rates: list[float]) -> dict[str, Any]:
    """Deterministische Pfade mit festen Renditen p. a. (monatlich verzinst, Sparrate am Monatsende)."""
    n = years * 12
    out = []
    for r in rates:
        g = (1.0 + r) ** (1.0 / 12.0)
        v, vals = start, [start]
        for _ in range(n):
            v = v * g + monthly
            vals.append(v)
        out.append({"name": f"{r * 100:.1f}".replace(".", ",") + " % p. a.", "rate": r, "values": vals})
    return {"paths": out, "paid": [start + monthly * m for m in range(n + 1)]}


def scenario_hist(start: float, monthly: float, years: int, mu: float, sigma: float) -> dict[str, Any]:
    """Bandbreite aus der eigenen Historie: log-normale Monatsrenditen mit Median-Wachstum ln(1+μ) p. a. und
    Schwankung σ p. a.; 2.000 Pfade mit festem Startwert des Zufallsgenerators (gleiche Eingaben → gleiches Bild).
    Ausgabe: 10-, 50- und 90-%-Quantil je Monat."""
    n = years * 12
    rng = np.random.default_rng(SEED)
    m_mu, m_sd = math.log1p(mu) / 12.0, sigma / math.sqrt(12.0)
    g = np.exp(rng.normal(m_mu, m_sd, size=(PATHS, n)))
    v = np.full(PATHS, start, dtype=float)
    q = [np.quantile(v, [0.1, 0.5, 0.9])]
    for m in range(n):
        v = v * g[:, m] + monthly
        q.append(np.quantile(v, [0.1, 0.5, 0.9]))
    qa = np.array(q)
    return {"paths": [{"name": "ungünstig (10 %)", "values": qa[:, 0].tolist()},
                      {"name": "mittel (Median)", "values": qa[:, 1].tolist()},
                      {"name": "günstig (90 %)", "values": qa[:, 2].tolist()}],
            "paid": [start + monthly * k for k in range(n + 1)], "mu": mu, "sigma": sigma}


def month_labels(today: date, years: int) -> list[str]:
    out = []
    y, m = today.year, today.month
    for _ in range(years * 12 + 1):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out
