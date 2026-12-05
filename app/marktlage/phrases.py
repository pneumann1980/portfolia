"""Berechnete Einsätze für die Klartexte der Marktlage (deterministisch, ohne KI).

* :func:`treiber` – Bestandteile eines zusammengesetzten Index nach Beitrag sortiert,
* :func:`rang` – Rang des aktuellen Werts in der eigenen Historie,
* :func:`rekord` – letztes Datum mit gleich extremem Wert,
* :func:`betrag` – Größenwort einer Veränderung nach festen Schwellen je Kennzahl.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November",
          "Dezember")

# Schwellen je Art der Veränderung: (leicht ab, deutlich ab, stark ab) – darunter „kaum“
BETRAG = {
    "pct": (1.0, 5.0, 15.0),  # Kurse, Geldmengen: Veränderung in %
    "pp": (0.10, 0.50, 1.00),  # Zinsen, Aufschläge: %-Punkte
    "z": (0.25, 1.0, 2.0),  # Z-Score/Impuls
    "idx": (0.10, 0.30, 0.70),  # CFNAI, NFCI
    "pts": (3.0, 10.0, 20.0),  # Indexpunkte 0–100 (Angst-Indizes)
}


def num(v: float | None, dec: int = 1, sign: bool = False) -> str:
    """Deutsche Schreibweise (1.234,5; Minus als „−“)."""
    if v is None:
        return "–"
    s = f"{abs(v):,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if s.strip("0,.") == "":  # nach Rundung null: ohne Vorzeichen
        return s
    if v < 0:
        return "−" + s
    return ("+" + s) if sign else s


def month_year(d: date) -> str:
    return f"{MONTHS[d.month - 1]} {d.year}"


def date_de(d: date | None) -> str:
    return d.strftime("%d.%m.%Y") if d else "–"


def betrag(kind: str, delta: float | None) -> str:
    """„kaum“, „leicht“, „deutlich“ oder „stark“ nach den Schwellen der Art ``kind`` (Betrag der Veränderung)."""
    if delta is None:
        return ""
    a, b, c = BETRAG[kind]
    x = abs(delta)
    return "stark" if x >= c else "deutlich" if x >= b else "leicht" if x >= a else "kaum"


def treiber(parts: Sequence[tuple[str, float, str]], *, plus: str = "entlastet", minus: str = "bremst") -> str:
    """Bestandteile nach Beitrag sortiert: ``parts`` = (Name im Satz, Beitrag, Veränderung als Text); positiver
    Beitrag entlastet (Rückenwind), negativer bremst. Beispiel: „Vor allem der Dollar (+4 % in sechs Monaten) bremst;
    der gefallene Ölpreis (−12 %) entlastet etwas.“"""
    ps = sorted((p for p in parts if p[1] is not None), key=lambda p: -abs(p[1]))
    if not ps:
        return ""
    name, val, chg = ps[0]
    first = f"Vor allem {name} ({chg}) {plus if val > 0 else minus}"
    rest = [p for p in ps[1:] if abs(p[1]) >= 0.25]
    if not rest:
        return first + "."
    opp = next((p for p in rest if (p[1] > 0) != (val > 0)), None)
    if opp is not None:
        return f"{first}; {opp[0]} ({opp[2]}) {plus if opp[1] > 0 else minus} etwas."
    n2, _, c2 = rest[0]
    return f"{first}, ebenso {n2} ({c2})."


def rang(history: Sequence[float], current: float, since: date | None, *, unit: str = "Tage") -> str:
    """Rang in der eigenen Historie: „nur an 3 % aller Tage seit 2018 so niedrig“ (bzw. „so hoch“)."""
    if not history:
        return ""
    n = len(history)
    low = sum(1 for h in history if h <= current) / n
    high = sum(1 for h in history if h >= current) / n
    seit = f" seit {since.year}" if since else ""
    if low <= 0.5:
        share, word = low, "niedrig"
    else:
        share, word = high, "hoch"
    p = max(1, round(share * 100))
    if p >= 40:
        return f"etwa in der Mitte seiner bisherigen Werte{seit}"
    return f"nur an {p} % aller {unit}{seit} so {word}"


def rekord(series: Sequence[tuple[date, float]], *, low: bool | None = None) -> str:
    """Letztes Datum mit gleich extremem Wert: „niedrigster Stand seit März 2022“; ohne früheren gleich extremen Wert
    „niedrigster Stand seit Beginn der Daten (2018)“. ``low`` = Richtung (Standard: nach Lage in der Historie)."""
    if len(series) < 2:
        return ""
    d0, cur = series[-1]
    hist = series[:-1]
    if low is None:
        low = sum(1 for _, v in hist if v <= cur) / len(hist) <= 0.5
    prev = next(((d, v) for d, v in reversed(hist) if (v <= cur if low else v >= cur)), None)
    word = "niedrigster" if low else "höchster"
    if prev is None:
        return f"{word} Stand seit Beginn der Daten ({series[0][0].year})"
    if (d0 - prev[0]).days < 45:
        return ""
    return f"{word} Stand seit {month_year(prev[0])}"
