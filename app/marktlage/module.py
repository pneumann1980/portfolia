"""Marktlage: Routen und Jobs (registriert sich beim Import in main).

Jobs: FRED täglich 23:15 (inkrementell; Wochen-/Monatsreihen nur bei fälligem Wert), Cboe werktags 23:30,
alternative.me, DefiLlama und Yahoo täglich 02:30, einmaliger Langzeit-Nachlade-Job beim ersten Start. Nach jedem Abruf
wird der Cache neu berechnet; die Seiten lesen nur den Cache.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from apscheduler.triggers.cron import CronTrigger
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from app.jobs.scheduler import Scheduler, extra_jobs, startup_job
from app.marktlage import texts as T
from app.marktlage.service import COMPARE, marktlage_service
from app.marktlage.sources import YAHOO, Fetcher, series_key
from app.web.app import register_router
from app.web.deps import get_ctx, render

log = logging.getLogger(__name__)
INITIAL_KEY = "marktlage.initial_done"
MOVED_KEY = "marktlage.series_moved"  # 0.124.1: alte yahoo:<Symbol>-Zeilen aufgeräumt


def _skip(ctx: Any) -> dict[str, Any] | None:
    return {"skipped": "Demo-Modus: keine externen Abrufe"} if ctx.config.demo_mode else None


def _steps(steps: list[tuple[str, Callable[[], Any]]]) -> dict[str, Any]:
    """Schritte nacheinander, jeder einzeln abgesichert (0.124.1): ein Fehler in einer Quelle bricht den Rest des
    Laufs (übrige Quellen, Neuberechnung des Cache) nicht ab."""
    res: dict[str, Any] = {}
    for name, fn in steps:
        try:
            res[name] = fn()
        except Exception as e:  # Schritt isoliert; Fehler wird protokolliert und im Ergebnis vermerkt
            log.exception("Marktlage: Schritt %s fehlgeschlagen", name)
            res[name] = {"error": f"{type(e).__name__}: {e}"[:200]}
    return res


def cleanup_old_series(ctx: Any) -> int:
    """Einmalig nach dem Umzug auf ``marktlage:<Symbol>`` (Migration 51): alte ``yahoo:<Symbol>``-Zeilen löschen,
    sofern weder eine Position noch die Watchlist diese Reihe nutzt."""
    if ctx.db.get_state(MOVED_KEY):
        return 0
    used: set[str] = set()
    pf = ctx.portfolio()
    for a in (pf.assets.values() if pf is not None else []):
        if (series := ctx.prices.series_for(a)) is not None:
            used.add(series)
    used |= {f"yahoo:{r[0]}" for r in ctx.db.q("SELECT quote_id FROM watchlist_item WHERE quote_source='yahoo'")}
    n = 0
    for sym in YAHOO:
        old = f"yahoo:{sym}"
        if old in used:
            continue
        if ctx.db.scalar("SELECT COUNT(*) FROM price_daily WHERE series=?", (series_key(sym),)):
            n += ctx.db.x("DELETE FROM price_daily WHERE series=? AND source='yahoo'", (old,)).rowcount
    ctx.db.set_state(MOVED_KEY, True)
    if n:
        log.info("Marktlage: %d alte Kurszeilen (yahoo:<Symbol>) entfernt", n)
    return n


def job_fred(ctx: Any) -> dict[str, Any]:
    if (s := _skip(ctx)) is not None:
        return s
    return _steps([("fred", Fetcher(ctx).fred), ("cache", marktlage_service(ctx).refresh_cache)])


def job_cboe(ctx: Any) -> dict[str, Any]:
    if (s := _skip(ctx)) is not None:
        return s
    f = Fetcher(ctx)
    steps: list[tuple[str, Callable[[], Any]]] = [("archive", f.cboe_archive), ("today", f.cboe_today)]
    if ctx.settings.get("marktlage.cboe_backfill", False):
        steps.append(("backfill", f.cboe_backfill))
    return _steps(steps)


def job_daily(ctx: Any) -> dict[str, Any]:
    if (s := _skip(ctx)) is not None:
        return s
    f = Fetcher(ctx)
    return _steps([("cleanup", lambda: cleanup_old_series(ctx)), ("fng", f.fng), ("stablecoins", f.stablecoins),
                   ("yahoo", f.yahoo), ("cache", marktlage_service(ctx).refresh_cache)])


def job_evening(ctx: Any) -> dict[str, Any]:
    """0.124.5: zweiter Kursabruf nach US-Börsenschluss (werktags 23:45) – der Tag steht noch am selben Abend da, und
    fällt der Nachtabruf (02:30) aus, gibt es eine zweite Gelegenheit."""
    if (s := _skip(ctx)) is not None:
        return s
    f = Fetcher(ctx)
    return _steps([("yahoo", f.yahoo), ("cache", marktlage_service(ctx).refresh_cache)])


def job_initial(ctx: Any, force: bool = False) -> dict[str, Any]:
    """Einmalig: gesamte Historie aller Reihen laden (Yahoo „max“, FRED vollständig, Archiv Put/Call)."""
    if (s := _skip(ctx)) is not None:
        return s
    if ctx.db.get_state(INITIAL_KEY) and not force:
        return _steps([("cleanup", lambda: cleanup_old_series(ctx))]) | {"skipped": "bereits geladen"}
    f = Fetcher(ctx)
    res = _steps([("yahoo", lambda: f.yahoo(full=True)), ("fred", lambda: f.fred(force=True)), ("fng", f.fng),
                  ("stablecoins", f.stablecoins), ("cboe_archive", f.cboe_archive),
                  ("cleanup", lambda: cleanup_old_series(ctx))])
    ctx.db.set_state(INITIAL_KEY, True)
    res |= _steps([("cache", marktlage_service(ctx).refresh_cache)])
    return res


@extra_jobs
def _register_jobs(s: Scheduler) -> None:
    # eigener Ausführungsplatz: der einmalige Langzeit-Abruf blockiert keine Kurs-/Importjobs; Läufe nacheinander
    s.register("marktlage_fred", job_fred, CronTrigger(hour=23, minute=15), executor="marktlage")
    s.register("marktlage_cboe", job_cboe, CronTrigger(day_of_week="mon-fri", hour=23, minute=30), executor="marktlage")
    s.register("marktlage_daily", job_daily, CronTrigger(hour=2, minute=30), executor="marktlage")
    s.register("marktlage_evening", job_evening, CronTrigger(day_of_week="mon-fri", hour=23, minute=45),
               executor="marktlage")
    s.register("marktlage_initial", job_initial, None, executor="marktlage")


startup_job("marktlage_initial", 90)


def _back(request: Request, target: str) -> Response:
    if request.headers.get("hx-request") == "true":
        return Response(status_code=204, headers={"HX-Redirect": target})
    return Response(status_code=303, headers={"Location": target})


def _cache(ctx: Any) -> dict[str, Any] | None:
    svc = marktlage_service(ctx)
    c = svc.cached()
    if c is None and svc.has_data():
        svc.refresh_cache()  # erster Aufruf nach dem Update: einmal berechnen
        c = svc.cached()
    return c


def make_router() -> APIRouter:
    router = APIRouter()

    @router.get("/marktlage", response_class=HTMLResponse)
    async def page(request: Request, saved: str | None = None) -> HTMLResponse:
        ctx = get_ctx(request)
        c = await run_in_threadpool(_cache, ctx)
        return render(request, "marktlage.html", active="marktlage", c=c, T=T, saved=saved,
                      demo=ctx.config.demo_mode, cboe_backfill=bool(ctx.settings.get("marktlage.cboe_backfill", False)))

    @router.post("/marktlage/aktualisieren")
    async def refresh(request: Request) -> Response:
        ctx = get_ctx(request)
        if ctx.scheduler is not None:
            ctx.scheduler.trigger("marktlage_initial" if not ctx.db.get_state(INITIAL_KEY) else "marktlage_daily", 0.5)
            ctx.scheduler.trigger("marktlage_fred", 5)
        else:
            await run_in_threadpool(marktlage_service(ctx).refresh_cache)
        return _back(request, "/marktlage?saved=refresh")

    @router.post("/marktlage/einstellungen")
    async def settings(request: Request) -> Response:
        ctx = get_ctx(request)
        f = await request.form()
        ctx.settings.set("marktlage.cboe_backfill", f.get("cboe_backfill") == "1")
        return _back(request, "/marktlage?saved=settings#quellen")

    @router.get("/marktlage/positionen", response_class=HTMLResponse)
    async def positions(request: Request, alle: int = 0, nur: str = "") -> HTMLResponse:
        ctx = get_ctx(request)
        svc = marktlage_service(ctx)
        rows = [] if nur == "dd" else await run_in_threadpool(svc.positions, None if alle else 10)
        dd = await run_in_threadpool(svc.portfolio_drawdown) if nur == "dd" else None
        return render(request, "partials/marktlage_positions.html", rows=rows, dd=dd, alle=bool(alle), T=T)

    @router.get("/marktlage/zeile", response_class=HTMLResponse)
    def headline_row(request: Request) -> HTMLResponse:
        c = marktlage_service(get_ctx(request)).cached()
        return render(request, "partials/marktlage_line.html", c=c)

    @router.get("/marktlage/vergleich", response_class=HTMLResponse)
    def compare_page(request: Request, a: str = "impuls", b: str = "^NDX") -> HTMLResponse:
        keys = [k for k, *_ in COMPARE]
        a = a if a in keys else "impuls"
        b = b if b in keys and b != a else ("^NDX" if a != "^NDX" else "BTC-USD")
        return render(request, "marktlage_vergleich.html", active="marktlage", series=COMPARE, a=a, b=b, T=T)

    @router.get("/marktlage/vergleich/daten.json")
    async def compare_data(request: Request) -> JSONResponse:
        ctx = get_ctx(request)
        data = ctx.db.get_state("marktlage.compare")
        if not data:
            data = await run_in_threadpool(marktlage_service(ctx).compare_payload)
        return JSONResponse(data, headers={"Cache-Control": "private, max-age=300"})

    @router.get("/marktlage/vergleich/versatz")
    async def compare_lag(request: Request, a: str, b: str) -> JSONResponse:
        keys = {k for k, *_ in COMPARE}
        if a not in keys or b not in keys:
            return JSONResponse({"error": "unbekannte Reihe"}, status_code=400)
        res = await run_in_threadpool(marktlage_service(get_ctx(request)).best_lag, a, b)
        return JSONResponse(res)

    @router.get("/marktlage/hilfe", response_class=HTMLResponse)
    def help_page(request: Request) -> HTMLResponse:
        return render(request, "marktlage_hilfe.html", active="marktlage", T=T)

    return router


register_router(make_router)
