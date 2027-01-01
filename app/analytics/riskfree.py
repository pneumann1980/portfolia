"""Risikofreier Zins für Sharpe/Sortino (0.125.0): €STR der EZB, vor dessen Start der Einlagesatz.

* **€STR** (Euro Short-Term Rate, ``EST/B.EU000A2X2A25.WT``): Tageszins unbesicherter Übernachtgeschäfte, je
  Bankarbeitstag, veröffentlicht am Folgetag gegen 08:00 Uhr. Beginn 01.10.2019.
* **Einlagesatz** (Deposit Facility Rate, ``FM/D.U2.EUR.4F.KR.DFR.LEV``) nur für Tage vor dem €STR-Start. Der damalige
  Übernachtzins lag rund 0,05 Prozentpunkte darunter – für eine Kennzahl über mehrere Monate vernachlässigbar.

Abruf über die Daten-API der EZB (CSV, ohne Schlüssel); die Anfrage enthält nur die Reihen-ID und ein Startdatum –
nie Bestände, Werte oder Konten. Gespeichert in ``macro_series`` (``ecb:ESTR`` / ``ecb:DFR``, Prozent p. a.).
Lücken (Wochenende, Feiertage, noch nicht veröffentlichte Tage) werden mit dem letzten bekannten Satz gefüllt.
"""

from __future__ import annotations

import csv
import io
import logging
from datetime import date, timedelta
from typing import Any

import numpy as np

from app.marktlage.sources import last_date, store_points
from app.util.http import HttpError, SourceGuard, request_with_retry
from app.util.timeutil import today_local

log = logging.getLogger(__name__)

ESTR, DFR = "ecb:ESTR", "ecb:DFR"
ESTR_START = date(2019, 10, 1)
DFR_START = date(1999, 1, 1)
URL = "https://data-api.ecb.europa.eu/service/data/{flow}/{key}"
SERIES = {ESTR: ("EST", "B.EU000A2X2A25.WT"), DFR: ("FM", "D.U2.EUR.4F.KR.DFR.LEV")}
REVISION_DAYS = 10  # letzte Tage erneut laden (Korrekturen, Nachlieferungen)
SOURCE = "EZB (€STR, vor 10/2019 Einlagesatz)"


def parse_csv(text: str) -> list[tuple[str, float]]:
    """``TIME_PERIOD``/``OBS_VALUE`` aus dem CSV der EZB-Daten-API; leere bzw. nicht numerische Werte entfallen."""
    out: list[tuple[str, float]] = []
    for row in csv.DictReader(io.StringIO(text)):
        d, v = (row.get("TIME_PERIOD") or "").strip(), (row.get("OBS_VALUE") or "").strip()
        try:
            date.fromisoformat(d)
            x = float(v)
        except ValueError:
            continue
        if -5.0 < x < 25.0:  # Plausibilität: Prozent p. a.
            out.append((d, x))
    return out


def fetch(ctx: Any, force: bool = False) -> dict[str, Any]:
    """€STR inkrementell; den Einlagesatz nur einmal (bis zum €STR-Start, danach nicht mehr benötigt)."""
    if ctx.config.demo_mode:
        return {"skipped": "Demo-Modus"}
    guard = SourceGuard(ctx.db)
    res: dict[str, Any] = {"ok": [], "failed": {}, "skipped": []}
    today = today_local()
    for sid, (flow, key) in SERIES.items():
        last = last_date(ctx.db, sid)
        if sid == DFR:
            if last is not None and last >= ESTR_START - timedelta(days=1) and not force:
                res["skipped"].append(sid)
                continue
            params = {"format": "csvdata", "startPeriod": DFR_START.isoformat(),
                      "endPeriod": (ESTR_START - timedelta(days=1)).isoformat()}
        else:
            start = max(ESTR_START, last - timedelta(days=REVISION_DAYS)) if last else ESTR_START
            if last is not None and last >= today - timedelta(days=1) and not force:
                res["skipped"].append(sid)
                continue
            params = {"format": "csvdata", "startPeriod": start.isoformat()}
        if not guard.allowed(sid) and not force:
            res["skipped"].append(sid)
            continue
        label = "EZB €STR" if sid == ESTR else "EZB Einlagesatz"
        try:
            r = request_with_retry(ctx.http, "GET", URL.format(flow=flow, key=key), retries=2, params=params)
            pts = parse_csv(r.text)
            n = store_points(ctx.db, sid, pts, "ecb")
            guard.success(sid, "macro", label, items=n)
            res["ok"].append(sid)
        except (HttpError, ValueError, KeyError, TypeError) as e:
            guard.failure(sid, "macro", f"{type(e).__name__}: {e}"[:300], label)
            res["failed"][sid] = str(e)[:200]
    return res


def daily_rates(db: Any, start: date, n: int) -> tuple[np.ndarray, dict[str, Any]]:
    """Satz in Prozent p. a. je Kalendertag ab ``start`` (Länge ``n``), Lücken mit dem letzten bekannten Satz gefüllt,
    Tage vor dem ersten Wert mit dem ersten. ``info``: ``available`` (überhaupt Daten), ``source``, ``last`` (Datum)."""
    rows = db.q("SELECT series, date, value FROM macro_series WHERE series IN (?, ?) ORDER BY date", (ESTR, DFR))
    pts: dict[str, float] = {}
    for r in rows:
        if r["series"] == DFR and r["date"] >= ESTR_START.isoformat():
            continue
        if r["series"] == ESTR or r["date"] not in pts:
            pts[r["date"]] = float(r["value"])
    out = np.full(n, np.nan)
    if not pts:
        return np.zeros(n), {"available": False, "source": SOURCE, "last": None}
    keys = sorted(pts)
    first = pts[keys[0]]
    j, cur = 0, first
    for i in range(n):
        d = (start + timedelta(days=i)).isoformat()
        while j < len(keys) and keys[j] <= d:
            cur = pts[keys[j]]
            j += 1
        out[i] = cur
    return out, {"available": True, "source": SOURCE, "last": date.fromisoformat(keys[-1])}
