"""Abruf und Parser der öffentlichen Reihen der Marktlage.

* **FRED** (St. Louis Fed): CSV ohne Schlüssel (``fredgraph.csv``); mit ``FRED_API_KEY`` die offizielle API. Die Einheit
  jeder Reihe ist fest hinterlegt und wird beim Abruf gegen die Metadaten geprüft – weicht sie ab, wird die Reihe als
  fehlerhaft markiert und nicht gespeichert (lieber keine Zahl als eine um Faktor 1000 falsche).
* **alternative.me** Crypto Fear & Greed (gesamte Historie), **DefiLlama** Stablecoins (an den US-Dollar gekoppelt),
  **Cboe** Total Put/Call (Tageswert aus der Statistikseite; Historie bis 04.10.2019 aus der Archivdatei).
* **Yahoo** über die vorhandene Anbindung (``YahooProvider.history``) in die Kursablage ``price_daily``.

Anfragen enthalten nur Reihen-IDs bzw. Symbole – nie Bestände, Werte oder Konten.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

from app.util.http import HttpError, SourceGuard, request_with_retry
from app.util.timeutil import iso, today_local

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FredSeries:
    id: str
    label: str
    freq: str  # d | w | m | q
    units: tuple[str, ...]  # erwartete Einheit(en) laut FRED-Metadaten (normalisiert verglichen)


FRED: dict[str, FredSeries] = {s.id: s for s in (
    FredSeries("DTWEXBGS", "Breiter US-Dollar-Index", "d", ("Index Jan 2006=100",)),
    FredSeries("DGS10", "Rendite 10-jährige US-Staatsanleihe", "d", ("Percent",)),
    FredSeries("DCOILWTICO", "Ölpreis WTI", "d", ("Dollars per Barrel",)),
    FredSeries("BAA10Y", "Kreditaufschlag Baa − 10 Jahre", "d", ("Percent",)),
    FredSeries("T10Y2Y", "Zinskurve 10 − 2 Jahre", "d", ("Percent",)),
    FredSeries("NFCI", "Finanzbedingungsindex der Chicago Fed", "w", ("Index",)),
    FredSeries("WALCL", "Bilanzsumme der Fed", "w", ("Millions of U.S. Dollars",)),
    FredSeries("WDTGAL", "Konto des US-Finanzministeriums (TGA)", "w", ("Millions of U.S. Dollars",)),
    FredSeries("RRPONTSYD", "Reverse Repo der Fed", "d", ("Billions of US Dollars", "Billions of U.S. Dollars")),
    FredSeries("M2SL", "Geldmenge M2", "m", ("Billions of Dollars",)),
    FredSeries("GDP", "Nominales BIP (Jahresrate)", "q", ("Billions of Dollars",)),
    FredSeries("CFNAI", "Chicago Fed National Activity Index", "m", ("Index",)),
)}
# Start des Langzeit-Abrufs: Yahoo liefert für Bitcoin bei einem Start vor Datenbeginn (17.09.2014) nur 30 Tage
FULL_START = {"BTC-USD": date(2014, 9, 1)}
def series_key(sym: str) -> str:
    """Kursreihe eines Marktlage-Symbols in ``price_daily`` – eigener Name, nie die Reihe einer Position (0.124.1)."""
    return f"marktlage:{sym}"


NEW_YORK = ZoneInfo("America/New_York")
SETTLED_NY = dtime(17, 15)  # 0.124.5: Tag fertig nach Börsenschluss (16:00) und Abrechnung (Futures 17:00)


def complete_bars(sym: str, bars: list[Any], now: datetime | None = None) -> list[Any]:
    """Nur abgeschlossene Tage speichern (0.124.5): ein während des Handels abgerufener Wert ist kein Schlusskurs.
    Bitcoin: Tag nach UTC (Yahoo-Tageskerze), erst am Folgetag vollständig; übrige: Handelstag New York ab 17:15."""
    now = now or datetime.now(UTC)
    if sym.endswith("-USD"):
        return [b for b in bars if b.date < now.astimezone(UTC).date()]
    ny = now.astimezone(NEW_YORK)
    last_ok = ny.date() if ny.time() >= SETTLED_NY else ny.date() - timedelta(days=1)
    return [b for b in bars if b.date <= last_ok]


YAHOO = ("^NDX", "^GSPC", "BTC-USD", "GC=F", "DX-Y.NYB", "^VIX", "^VIX3M", "SPY", "TLT", "HYG", "IEF", "RSP")
FNG_URL = "https://api.alternative.me/fng/?limit=0"
STABLE_URL = "https://stablecoins.llama.fi/stablecoincharts/all"
CBOE_DAILY = "https://www.cboe.com/markets/us/options/market-statistics/daily?dt={d}"
CBOE_ARCHIVE = "https://cdn.cboe.com/resources/options/volume_and_call_put_ratios/totalpc.csv"
FNG_CLASS = {"Extreme Fear": "extreme Angst", "Fear": "Angst", "Neutral": "neutral", "Greed": "Gier",
             "Extreme Greed": "extreme Gier"}
PUBLISH_LAG = {"GDP": ("q", 30), "CFNAI": ("m", 25)}  # Tage nach Periodenende, ab denen der Wert bekannt war


class UnitMismatch(Exception):
    pass


# ----------------------------------------------------------------------------------------------------
# Parser (rein, ohne Netz – getestet mit gespeicherten Antworten)
# ----------------------------------------------------------------------------------------------------

def parse_fred_csv(text: str) -> list[tuple[str, float]]:
    """FRED-CSV (``observation_date,<ID>``); „.“ oder leer = fehlender Wert (übersprungen)."""
    out: list[tuple[str, float]] = []
    rows = csv.reader(io.StringIO(text))
    header = next(rows, None)
    if not header or len(header) < 2:
        raise ValueError("FRED-CSV ohne Kopfzeile")
    for r in rows:
        if len(r) < 2 or not r[0].strip():
            continue
        v = r[1].strip()
        if v in ("", "."):
            continue
        try:
            out.append((date.fromisoformat(r[0].strip()).isoformat(), float(v)))
        except ValueError:
            continue
    return out


def parse_fred_api(obj: dict[str, Any]) -> list[tuple[str, float]]:
    out = []
    for o in obj.get("observations") or []:
        v = str(o.get("value", "")).strip()
        if v in ("", "."):
            continue
        try:
            out.append((date.fromisoformat(str(o["date"])).isoformat(), float(v)))
        except (KeyError, ValueError):
            continue
    return out


def _norm_units(u: str) -> str:
    return re.sub(r"[^a-z0-9=]+", "", u.lower().replace("u.s.", "us"))


def check_units(series_id: str, units: str | None) -> None:
    """Einheit laut Metadaten gegen die feste Erwartung prüfen (``UnitMismatch`` bei Abweichung oder ohne Angabe)."""
    want = FRED[series_id].units
    if not units or _norm_units(units) not in {_norm_units(w) for w in want}:
        raise UnitMismatch(f"{series_id}: Einheit „{units or 'unbekannt'}“ statt „{want[0]}“")


def units_from_graph(obj: dict[str, Any]) -> str | None:
    try:
        return str(obj["chart_series"][0]["series_objects"]["a"]["units"])
    except (KeyError, IndexError, TypeError):
        return None


def units_from_api(obj: dict[str, Any]) -> str | None:
    try:
        return str(obj["seriess"][0]["units"])
    except (KeyError, IndexError, TypeError):
        return None


def published_for(series_id: str, obs: str) -> str:
    """Ab wann ein Wert bekannt war: BIP ≈ 30 Tage nach Quartalsende, CFNAI ≈ 25 Tage nach Monatsende (Regel, in
    docs/MARKTLAGE.md begründet); alle anderen Reihen ab dem Beobachtungstag."""
    d = date.fromisoformat(obs)
    rule = PUBLISH_LAG.get(series_id)
    if rule is None:
        return obs
    kind, lag = rule
    months = 3 if kind == "q" else 1
    y, m = divmod(d.month - 1 + months, 12)
    end = date(d.year + y, m + 1, 1) - timedelta(days=1)
    return (end + timedelta(days=lag)).isoformat()


def _publisher(series_id: str) -> Callable[[str], str]:
    return lambda d: published_for(series_id, d)


def parse_fng(obj: dict[str, Any]) -> tuple[list[tuple[str, float]], dict[str, str]]:
    """alternative.me: ``[(Datum, Wert)]`` und Einstufung je Datum (deutsch)."""
    vals: list[tuple[str, float]] = []
    cls: dict[str, str] = {}
    if not isinstance(obj, dict):
        raise ValueError("unerwartete Antwort (kein Objekt)")
    for o in obj.get("data") or []:
        if not isinstance(o, dict):
            continue
        try:
            d = datetime.fromtimestamp(int(o["timestamp"]), UTC).date().isoformat()
            vals.append((d, float(o["value"])))
        except (KeyError, ValueError, TypeError):
            continue
        cls[d] = FNG_CLASS.get(str(o.get("value_classification") or ""), str(o.get("value_classification") or ""))
    vals.sort()
    return vals, cls


def parse_stablecoins(obj: Any) -> list[tuple[str, float]]:
    """DefiLlama ``stablecoincharts/all``: Summe der an den US-Dollar gekoppelten Stablecoins je Tag (USD)."""
    out = []
    if not isinstance(obj, list):
        raise ValueError("unerwartete Antwort (keine Liste)")
    for o in obj:
        if not isinstance(o, dict):
            continue
        try:
            d = datetime.fromtimestamp(int(o["date"]), UTC).date().isoformat()
            v = float((o.get("totalCirculatingUSD") or {})["peggedUSD"])
        except (KeyError, ValueError, TypeError):
            continue
        if v > 0:
            out.append((d, v))
    return out


_PC_RE = re.compile(r'TOTAL PUT/CALL RATIO\\?"\s*,\s*\\?"value\\?"\s*:\s*\\?"([0-9]+(?:\.[0-9]+)?)')
_SEL_RE = re.compile(r'selectedDate\\?"\s*:\s*\\?"(\d{4}-\d{2}-\d{2})')
_PREV_RE = re.compile(r'prevTradingDay\\?"\s*:\s*\\?"(\d{4}-\d{2}-\d{2})')
_EMPTY_RE = re.compile(r'optionsData\\?"\s*:\s*null')


@dataclass(frozen=True)
class CboeDay:
    value: float | None  # Total Put/Call; None = für den Tag keine Daten (Feiertag, noch nicht veröffentlicht)
    selected: str | None  # Datum, für das die Seite Werte zeigt
    prev_trading: str | None  # letzter Handelstag mit Daten laut Seite
    empty: bool  # Seite meldet ausdrücklich „keine Daten“ (kein Fehler)


def parse_cboe_page(html: str) -> CboeDay:
    m, sel, prev = _PC_RE.search(html), _SEL_RE.search(html), _PREV_RE.search(html)
    v = float(m.group(1)) if m else None
    return CboeDay(v if v is not None and 0.05 < v < 10 else None, sel.group(1) if sel else None,
                   prev.group(1) if prev else None, bool(_EMPTY_RE.search(html)))


def parse_cboe_daily(html: str) -> float | None:
    """Total Put/Call aus der Cboe-Tagesstatistik (eingebettete Seitendaten); ``None``, wenn nicht gefunden."""
    return parse_cboe_page(html).value


def parse_cboe_archive(text: str) -> list[tuple[str, float]]:
    """Archivdatei ``totalpc.csv`` (Kopfzeilen, dann ``DATE,CALLS,PUTS,TOTAL,P/C Ratio``; Datum M/D/YYYY)."""
    out = []
    started = False
    for r in csv.reader(io.StringIO(text)):
        if not started:
            started = bool(r) and r[0].strip().upper() == "DATE"
            continue
        if len(r) < 5:
            continue
        try:
            d = datetime.strptime(r[0].strip(), "%m/%d/%Y").date().isoformat()
            out.append((d, float(r[4])))
        except ValueError:
            continue
    return out


# ----------------------------------------------------------------------------------------------------
# Ablage
# ----------------------------------------------------------------------------------------------------

def store_points(db: Any, series: str, points: Iterable[tuple[str, float]], source: str,
                 published: Callable[[str], str] | None = None) -> int:
    now = iso(datetime.now(UTC))
    rows = [(series, d, float(v), published(d) if published else d, source, now) for d, v in points]
    if not rows:
        return 0
    db.xmany("""INSERT INTO macro_series(series, date, value, published, source, fetched_at) VALUES (?,?,?,?,?,?)
                ON CONFLICT(series, date) DO UPDATE SET value=excluded.value, published=excluded.published,
                    source=excluded.source, fetched_at=excluded.fetched_at""", rows)
    return len(rows)


def last_date(db: Any, series: str) -> date | None:
    v = db.scalar("SELECT MAX(date) FROM macro_series WHERE series=?", (series,))
    return date.fromisoformat(v) if v else None


# ----------------------------------------------------------------------------------------------------
# Abruf
# ----------------------------------------------------------------------------------------------------

FREQ_DAYS = {"d": 1, "w": 7, "m": 31, "q": 92}
REVISION_DAYS = {"d": 14, "w": 60, "m": 400, "q": 800}  # erneut geladener Zeitraum (Revisionen der Quelle)
MIN_LAG = {"d": 0, "w": 0, "m": 14, "q": 25}


def fred_due(db: Any, s: FredSeries, today: date) -> bool:
    """Tagesreihen immer; Wochen-/Monats-/Quartalsreihen erst, wenn ein neuer Wert fällig sein kann."""
    last = last_date(db, f"fred:{s.id}")
    if last is None or s.freq == "d":
        return True
    return last + timedelta(days=FREQ_DAYS[s.freq] + MIN_LAG[s.freq]) <= today


class Fetcher:
    """Abrufe mit dem gemeinsamen HTTP-Client der App; Fehler je Reihe isoliert, Status in ``source_status``."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.db = ctx.db
        self.http = ctx.http
        self.guard = SourceGuard(ctx.db)

    def _get(self, url: str, **kw: Any) -> Any:
        return request_with_retry(self.http, "GET", url, retries=2, **kw)

    # -- FRED --------------------------------------------------------------------------------------
    def fred(self, only: Iterable[str] | None = None, force: bool = False) -> dict[str, Any]:
        key = self.ctx.config.secrets.fred_api_key
        today = today_local()
        res: dict[str, Any] = {"ok": [], "failed": {}, "skipped": []}
        for sid in only or FRED:
            s = FRED[sid]
            src = f"fred:{sid}"
            if not force and not fred_due(self.db, s, today):
                res["skipped"].append(sid)
                continue
            if not self.guard.allowed(src) and not force:
                res["skipped"].append(sid)
                continue
            try:
                last = last_date(self.db, src)
                start = (last - timedelta(days=REVISION_DAYS[s.freq])) if last else None
                if key:
                    meta = self._get("https://api.stlouisfed.org/fred/series",
                                     params={"series_id": sid, "api_key": key, "file_type": "json"}).json()
                    check_units(sid, units_from_api(meta))
                    params = {"series_id": sid, "api_key": key, "file_type": "json"}
                    if start:
                        params["observation_start"] = start.isoformat()
                    pts = parse_fred_api(self._get("https://api.stlouisfed.org/fred/series/observations",
                                                   params=params).json())
                else:
                    meta = self._get("https://fred.stlouisfed.org/graph/api/series/", params={"id": sid}).json()
                    check_units(sid, units_from_graph(meta))
                    params = {"id": sid}
                    if start:
                        params["cosd"] = start.isoformat()
                    pts = parse_fred_csv(self._get("https://fred.stlouisfed.org/graph/fredgraph.csv",
                                                   params=params).text)
                if start:
                    pts = [p for p in pts if p[0] >= start.isoformat()]
                n = store_points(self.db, src, pts, "fred", _publisher(sid))
                self.db.set_state(f"marktlage.bad.{src}", None)
                self.guard.success(src, "macro", f"FRED {sid}", items=n)
                res["ok"].append(sid)
            except UnitMismatch as e:
                self.db.set_state(f"marktlage.bad.{src}", str(e))
                self.guard.failure(src, "macro", f"Einheit abweichend: {e}", f"FRED {sid}")
                res["failed"][sid] = str(e)
            except (HttpError, ValueError, KeyError, TypeError) as e:
                self.guard.failure(src, "macro", f"{type(e).__name__}: {e}"[:300], f"FRED {sid}")
                res["failed"][sid] = str(e)[:200]
        return res

    # -- Stimmung, Stablecoins ---------------------------------------------------------------------
    def fng(self) -> int:
        try:
            vals, cls = parse_fng(self._get(FNG_URL).json())
            n = store_points(self.db, "fng:crypto", vals, "alternative.me")
            if cls:
                last = max(cls)
                self.db.set_state("marktlage.fng_class", {"date": last, "class": cls[last]})
            self.guard.success("alternative.me:fng", "macro", "alternative.me Crypto Fear & Greed", items=n)
            return n
        except (HttpError, ValueError, TypeError, KeyError) as e:
            self.guard.failure("alternative.me:fng", "macro", f"{type(e).__name__}: {e}"[:300],
                               "alternative.me Crypto Fear & Greed")
            return 0

    def stablecoins(self) -> int:
        try:
            pts = parse_stablecoins(self._get(STABLE_URL).json())
            n = store_points(self.db, "stable:usd", pts, "defillama")
            self.guard.success("defillama:stablecoins", "macro", "DefiLlama Stablecoins", items=n)
            return n
        except (HttpError, ValueError, TypeError, KeyError) as e:
            self.guard.failure("defillama:stablecoins", "macro", f"{type(e).__name__}: {e}"[:300],
                               "DefiLlama Stablecoins")
            return 0

    # -- Cboe --------------------------------------------------------------------------------------
    def cboe_day(self, d: date) -> float | None:
        """Wert genau für den Tag ``d`` – nur wenn die Seite ihn für dieses Datum zeigt (sonst ``None``)."""
        page = parse_cboe_page(self._get(CBOE_DAILY.format(d=d.isoformat()), headers={"Accept": "text/html"}).text)
        if page.value is None or (page.selected and page.selected != d.isoformat()):
            return None
        return page.value

    def cboe_today(self) -> float | None:
        """Wert des letzten Handelstags. An Feiertagen oder vor der Veröffentlichung meldet die Seite „keine Daten“
        und den letzten Handelstag mit Daten – dann wird dieser geladen (falls noch nicht gespeichert), ohne
        Fehlerstatus. Gespeichert wird nur unter dem Datum, für das die Seite die Werte ausweist."""
        d = today_local()
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        try:
            page = parse_cboe_page(self._get(CBOE_DAILY.format(d=d.isoformat()), headers={"Accept": "text/html"}).text)
            if page.value is None and page.empty and page.prev_trading and page.prev_trading < d.isoformat():
                prev = date.fromisoformat(page.prev_trading)
                if last_date(self.db, "cboe:pc_total") == prev:
                    self.guard.success("cboe:putcall", "macro", "Cboe Put/Call", items=0)
                    return None
                d = prev
                page = parse_cboe_page(self._get(CBOE_DAILY.format(d=d.isoformat()),
                                                 headers={"Accept": "text/html"}).text)
            if page.value is None:
                if page.empty:  # kein Handelstag bzw. noch keine Daten – kein Fehler
                    self.guard.success("cboe:putcall", "macro", "Cboe Put/Call", items=0)
                    return None
                raise ValueError("Put/Call-Verhältnis auf der Seite nicht gefunden")
            if page.selected and page.selected != d.isoformat():
                raise ValueError(f"Seite zeigt {page.selected} statt {d.isoformat()}")
            store_points(self.db, "cboe:pc_total", [(d.isoformat(), page.value)], "cboe")
            self.guard.success("cboe:putcall", "macro", "Cboe Put/Call", items=1)
            return page.value
        except (HttpError, ValueError) as e:
            self.guard.failure("cboe:putcall", "macro", f"{type(e).__name__}: {e}"[:300], "Cboe Put/Call")
            return None

    def cboe_archive(self) -> int:
        if self.db.get_state("marktlage.cboe_archive_done"):
            return 0
        try:
            n = store_points(self.db, "cboe:pc_total", parse_cboe_archive(self._get(CBOE_ARCHIVE).text), "cboe")
            self.db.set_state("marktlage.cboe_archive_done", True)
            return n
        except (HttpError, ValueError) as e:
            self.guard.failure("cboe:archive", "macro", f"{type(e).__name__}: {e}"[:300], "Cboe Put/Call-Archiv")
            return 0

    def cboe_backfill(self, max_days: int = 400, pause_s: float = 2.0, sleep: Callable[[float], None] = time.sleep
                      ) -> int:
        """Optional (Einstellung ``marktlage.cboe_backfill``): Lücke ab 07.10.2019 rückwärts von heute füllen,
        höchstens eine Anfrage je ``pause_s`` Sekunden und ``max_days`` Tage je Lauf."""
        have = {r[0] for r in self.db.q("SELECT date FROM macro_series WHERE series='cboe:pc_total'")}
        d = today_local() - timedelta(days=1)
        n = asked = 0
        while d >= date(2019, 10, 7) and asked < max_days:
            if d.weekday() < 5 and d.isoformat() not in have:
                asked += 1
                try:
                    v = self.cboe_day(d)
                except HttpError as e:
                    log.debug("Cboe Put/Call %s nicht abrufbar: %s", d, e)
                    v = None
                if v is not None:
                    store_points(self.db, "cboe:pc_total", [(d.isoformat(), v)], "cboe")
                    n += 1
                sleep(pause_s)
            d -= timedelta(days=1)
        return n

    # -- Yahoo -------------------------------------------------------------------------------------
    def yahoo(self, full: bool = False) -> dict[str, Any]:
        """Tagesschlüsse der Marktlage-Symbole in die Kursablage (``marktlage:<Symbol>``); ``full`` = alles."""
        prov = getattr(self.ctx.prices, "yahoo", None)
        res: dict[str, Any] = {"ok": [], "failed": {}}
        if prov is None:
            return {"skipped": "Yahoo nicht verfügbar (Demo-Modus)"}
        store = self.ctx.store
        today = today_local()
        for sym in YAHOO:
            series = series_key(sym)
            try:
                last = store.last_daily(series)
                start = FULL_START.get(sym, date(1970, 1, 1)) if full or last is None else \
                    date.fromisoformat(str(last["date"])) - timedelta(days=7)
                bars, ccy = prov.history(sym, start, today)
                bars = complete_bars(sym, bars)
                store.upsert_daily(series, bars, "yahoo", ccy)
                self.guard.success(f"yahoo:marktlage:{sym}", "macro", f"Yahoo {sym}", items=len(bars))
                res["ok"].append(sym)
            except Exception as e:  # Fehler je Symbol isoliert (yfinance wirft vielfältige Ausnahmen)
                log.warning("Marktlage: Yahoo %s nicht geladen: %s: %s", sym, type(e).__name__, e)
                self.guard.failure(f"yahoo:marktlage:{sym}", "macro", f"{type(e).__name__}: {e}"[:300], f"Yahoo {sym}")
                res["failed"][sym] = str(e)[:200]
        return res
