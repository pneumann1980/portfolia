"""Schreibende Aktionen (nur App-eigene Daten – niemals Portfolio-Daten, niemals Broker/Börsen)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from app.jobs import tasks
from app.prices.budget import CRYPTO_PRESETS, SECURITY_PRESETS, THROTTLED_PRESETS, snap
from app.settings_store import DEFAULTS
from app.util.numbers import parse_number
from app.util.timeutil import iso, parse_iso
from app.web.deps import get_ctx, render

log = logging.getLogger(__name__)
router = APIRouter()


@router.post("/actions/import/check", response_class=HTMLResponse)
async def import_check(request: Request) -> HTMLResponse:
    ctx = get_ctx(request)
    form = await request.form()
    force = form.get("force") == "1"
    out = await run_in_threadpool(tasks.import_check, ctx, "manual", force)
    return render(request, "partials/import_result.html", alerts=[], out=out)


MANUAL_REFRESH_COOLDOWN_S = 60


@router.post("/actions/prices/refresh", response_class=HTMLResponse)
def refresh_prices(request: Request) -> HTMLResponse:
    ctx = get_ctx(request)
    # Sperrzeit gegen Mehrfachklicks: jeder erzwungene Abruf kostet Kontingent (CoinGecko, Yahoo)
    last = parse_iso(ctx.db.get_state("last_manual_refresh"))
    now = datetime.now(UTC)
    if last is not None and (now - last).total_seconds() < MANUAL_REFRESH_COOLDOWN_S:
        wait = int(MANUAL_REFRESH_COOLDOWN_S - (now - last).total_seconds()) + 1
        return HTMLResponse(f'<span class="badge warn">Bitte {wait} s warten – Kurse werden gerade '
                            'aktualisiert.</span>')
    ctx.db.set_state("last_manual_refresh", iso(now))
    if ctx.scheduler is not None:
        ctx.scheduler.trigger("prices_crypto", 0.5, force=True)
        ctx.scheduler.trigger("prices_securities", 0.5, force=True)
        msg = "Kursaktualisierung gestartet – die Werte aktualisieren sich in wenigen Sekunden."
    else:
        tasks.refresh_prices(ctx, force=True)
        msg = "Kurse aktualisiert."
    return HTMLResponse(f'<span class="badge info">{msg}</span>')


@router.post("/actions/prices/stale-ignore")
async def stale_ignore(request: Request) -> Response:
    """„Kurs veraltet“ für ein Asset in der Übersicht ausblenden bzw. wieder anzeigen. Ändert keinen Kurs und keine
    Bewertung – der letzte bekannte Kurs wird weiter verwendet; Datenqualität listet ausgeblendete Assets."""
    ctx = get_ctx(request)
    form = await request.form()
    aid = str(form.get("asset_id") or "").strip()[:120]
    show = form.get("show") == "1"
    ignored = [a for a in (ctx.settings.get("prices.stale_ignored") or []) if isinstance(a, str)]
    if aid:
        ignored = [a for a in ignored if a != aid] + ([] if show else [aid])
        ctx.settings.set("prices.stale_ignored", sorted(set(ignored)))
    back = str(form.get("back") or "")
    target = back if back in ("/", "/quality/technik") else "/quality/technik"
    row = str(form.get("row") or "")
    anchor = f"#stale-{row}" if row.isdigit() and len(row) <= 4 else "#prices"
    return Response(status_code=303, headers={"Location": target + (anchor if target == "/quality/technik" else "")})


@router.post("/actions/backfill", response_class=HTMLResponse)
async def backfill(request: Request) -> HTMLResponse:
    ctx = get_ctx(request)
    form = await request.form()
    force = form.get("force") == "1"
    if ctx.scheduler is not None:
        ctx.scheduler.trigger("history_backfill", 0.5, force=force)
    return HTMLResponse('<span class="badge info">Historie wird im Hintergrund geladen …</span>')


def _float(v: Any, default: float, lo: float, hi: float) -> float:
    try:
        f = float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, f))


def _int(v: Any, default: int, lo: int, hi: int) -> int:
    return int(_float(v, default, lo, hi))


def _save_ai(ctx: Any, f: Any) -> None:
    """KI & Modelle speichern (0.113). Es wird nur gesetzt, was das Formular enthält: Felder eines ausgeblendeten
    Anbieters oder einer anderen Modellstrategie werden nicht gesendet und bleiben gespeichert. Kontrollkästchen
    tragen ein ``has_…``-Feld, damit „nicht angehakt“ von „nicht im Formular“ unterscheidbar ist."""
    from app.news.ai import GEMINI_DEFAULT, model_allowed

    s = ctx.settings
    if "has_llm_enabled" in f:
        s.set("llm.enabled", f.get("llm_enabled") == "1")
    if "llm_provider" in f:
        s.set("llm.provider", "gemini" if f.get("llm_provider") == "gemini" else "claude")
    model = str(f.get("llm_model") or "").strip()
    if model:
        s.set("llm.model", model[:80])
    if "llm_budget" in f:
        s.set("llm.daily_token_budget", _int(f.get("llm_budget"), 60000, 0, 5_000_000))
    if "gemini_model" in f:
        gm = str(f.get("gemini_model") or "").strip().lower()
        s.set("llm.gemini_model", gm if gm and model_allowed(gm) else GEMINI_DEFAULT)  # nie kostenpflichtig
    for name, key, default, lo, hi in (("gemini_rpm", "llm.gemini_rpm", 5, 1, 1000),
                                       ("gemini_tpm", "llm.gemini_tpm", 100000, 1000, 10_000_000),
                                       ("gemini_rpd", "llm.gemini_rpd", 100, 1, 100000),
                                       ("gemini_budget", "llm.gemini_daily_token_budget", 200000, 1000, 50_000_000)):
        if name in f:
            s.set(key, _int(f.get(name), default, lo, hi))
    if "has_gemini_unlimited" in f:
        s.set("llm.gemini_tokens_unlimited", f.get("gemini_unlimited") == "1")
    _save_ai_models(ctx, f)


def _save_ai_models(ctx: Any, f: Any) -> None:
    """Modellzuordnung je Aufgabe, Grenzen weiterer Modelle und Rücklage speichern (0.111). Unbekannte oder nicht
    freigegebene Modelle werden verworfen; Pausen bleiben bestehen, außer sie werden ausdrücklich aufgehoben."""
    from app.news.ai import MANUAL_RESERVE_PCT, PROFILES, TASKS, AiGateway, model_allowed

    s = ctx.settings
    if "gemini_profile" in f:
        prof = str(f.get("gemini_profile") or "")
        s.set("llm.gemini_profile", prof if prof in PROFILES else "einzeln")
    if any(f"task_model_{t}" in f for t in TASKS):  # nur wenn das Formular die Zuordnung enthält
        own = {}
        for t in TASKS:
            m = str(f.get(f"task_model_{t}") or "").strip().lower()
            if m and model_allowed(m):
                own[t] = m
        s.set("llm.task_models", own)
    if "manual_reserve_pct" in f:
        s.set("llm.manual_reserve_pct", _int(f.get("manual_reserve_pct"), MANUAL_RESERVE_PCT, 0, 50))
    limits = dict(s.get("llm.model_limits") or {})
    for i in range(20):  # Zeilen ohne alle vier Felder (z. B. ausgeblendet) ändern nichts
        m = str(f.get(f"lim_model_{i}") or "").strip().lower()
        if not m:
            break
        if not model_allowed(m) or any(f"lim_{k}_{i}" not in f for k in ("rpm", "tpm", "rpd", "tpd")):
            continue
        limits[m] = {"rpm": _int(f.get(f"lim_rpm_{i}"), 0, 0, 100_000),
                     "tpm": _int(f.get(f"lim_tpm_{i}"), 0, 0, 100_000_000),
                     "rpd": _int(f.get(f"lim_rpd_{i}"), 0, 0, 1_000_000),
                     "tpd": _int(f.get(f"lim_tpd_{i}"), 0, 0, 1_000_000_000)}
    s.set("llm.model_limits", limits)
    if f.get("clear_pauses") == "1":
        AiGateway(ctx).clear_pauses()
    if f.get("forget_learned") == "1":
        AiGateway(ctx).forget_learned()


@router.post("/settings/ai-models")
async def refresh_ai_models(request: Request) -> Response:
    """Verfügbare Gemini-Modelle bei Google abrufen (``models.list``: kein Kontingentverbrauch, kein Prompt)."""
    from app.news.ai import AiError, AiGateway

    ctx = get_ctx(request)

    def work() -> Response:
        msg, err = "", ""
        try:
            st = AiGateway(ctx).refresh_models()
            msg = str(len(st["models"]))
        except AiError as e:
            err = e.text[:200]
        if request.headers.get("hx-request") == "true":  # nur den Kasten ersetzen – Formular bleibt unberührt
            from app.web.routes.pages import _ai_cfg, _gemini_models

            return render(request, "partials/ai_models_box.html", ai_cfg=_ai_cfg(ctx),
                          gemini_models=_gemini_models(ctx), secrets=ctx.config.secrets.status(),
                          models_msg=msg, models_err=err)
        q = f"models={msg}" if not err else "models_err=" + quote(err)
        return Response(status_code=303, headers={"Location": f"/settings/ki?{q}#ki-modellliste"})

    return await run_in_threadpool(work)


@router.post("/performance/einkommen")
async def save_income(request: Request) -> Response:
    """0.125: Nettoeinkommen des Haushalts je Monat für die Sparquote (optional, bleibt lokal; leer = entfernen)."""
    ctx = get_ctx(request)
    f = await request.form()
    n = parse_number(f.get("net_income"))  # „2.500,50“, „2500,50“ und „2500.50“
    v = round(float(n), 2) if n is not None and n.is_finite() else None
    ctx.settings.set("cashflow.net_income_month", v if v and 0 < v < 10_000_000 else None)
    back = str(f.get("back") or "/performance")
    return RedirectResponse(back if back.startswith("/performance") else "/performance", status_code=303)


@router.post("/settings/save")
async def save_settings(request: Request) -> Response:
    ctx = get_ctx(request)
    s = ctx.settings
    f = await request.form()

    def work() -> Response:
        section = f.get("section", "general")
        if section == "general":
            s.set("allocation.other_threshold_pct", _float(f.get("other_threshold_pct"), 1.0, 0.0, 20.0))
            rng = str(f.get("default_range") or "1J").upper()
            s.set("ui.default_range", rng if rng in ("1M", "3M", "6M", "YTD", "1J", "3J", "5J", "MAX") else "1J")
        elif section == "ledger":
            scope = f.get("scope")
            s.set("ledger.scope", scope if scope in ("global", "account") else "global")
            s.set("ledger.unmatched_transfers_as_flows", f.get("unmatched_flows") == "1")
            overrides = {}
            pf = ctx.portfolio()
            for acc in (pf.all_accounts() if pf else []):
                v = f.get(f"cash__{acc}")
                if v in ("yes", "no"):
                    overrides[acc] = v == "yes"
            s.set("ledger.cash_overrides", overrides)
            ctx.invalidate_data()
        elif section == "prices":
            crypto = snap(f.get("crypto_interval_min"), CRYPTO_PRESETS, 10)
            s.set("prices.crypto_interval_min", crypto)
            throttled = snap(f.get("crypto_throttled_interval_min"), THROTTLED_PRESETS, 30)
            s.set("prices.crypto_throttled_interval_min", max(throttled, crypto))  # gedrosselt nie häufiger
            s.set("prices.stock_interval_min", snap(f.get("stock_interval_min"), SECURITY_PRESETS, 15))
            s.set("prices.stale_crypto_minutes", _int(f.get("stale_crypto_minutes"), 60, 5, 1440))
            s.set("prices.stale_crypto_market_hours", _int(f.get("stale_crypto_market_hours"), 24, 1, 720))
            s.set("prices.stale_security_hours", _int(f.get("stale_security_hours"), 24, 1, 240))
            s.set("prices.coingecko_monthly_limit", _int(f.get("coingecko_monthly_limit"), 10000, 100, 10_000_000))
            s.set("prices.coingecko_throttle_pct", _int(f.get("coingecko_throttle_pct"), 80, 10, 100))
            s.set("prices.fallback_max_age_crypto_days", _int(f.get("fallback_max_age_crypto_days"), 30, 0, 3650))
            s.set("prices.fallback_max_age_security_days", _int(f.get("fallback_max_age_security_days"), 365, 0, 3650))
            am = str(f.get("auto_map") or "hoch")
            s.set("prices.auto_map", am if am in ("hoch", "mittel", "aus") else "hoch")
            mapping = {}
            for line in str(f.get("crypto_history_fallback") or "").splitlines():
                if "=" in line:
                    k, _, v = line.partition("=")
                    if k.strip() and v.strip():
                        mapping[k.strip().upper()] = v.strip()
            auto_hist = f.get("crypto_history_auto") == "1"
            if mapping != (s.get("prices.crypto_history_fallback") or {}) \
                    or auto_hist != bool(s.get("prices.crypto_history_auto", True)):
                # geänderte Zuordnung: Ersatzhistorie beim nächsten Backfill neu prüfen (statt erst nach 7 Tagen)
                ctx.db.x("UPDATE series_meta SET alt_checked_at=NULL WHERE alt_checked_at IS NOT NULL")
            s.set("prices.crypto_history_fallback", mapping)
            s.set("prices.crypto_history_auto", auto_hist)
            benches = []
            for i, line in enumerate(str(f.get("benchmarks") or "").splitlines()):
                if "|" in line:
                    name, _, series = line.partition("|")
                    series = series.strip()
                    if series and ":" in series:
                        benches.append({"id": f"b{i}", "name": name.strip() or series, "series": series})
            s.set("performance.benchmarks", benches or DEFAULTS["performance.benchmarks"])
            if ctx.prices.cg is not None:
                ctx.prices.cg.monthly_limit = int(s.get("prices.coingecko_monthly_limit", 10000))
            if ctx.scheduler is not None:
                ctx.scheduler.reschedule_prices()
                ctx.scheduler.trigger("history_backfill", 1)
        elif section == "ai":  # 0.113: KI & Modelle – eigener Bereich, nur übermittelte Felder
            _save_ai(ctx, f)
        elif section == "news_ai":  # 0.119: KI je Bereich (Artikel, Community, Videos)
            from app.news import aiplan

            aiplan.save(ctx, f)
        elif section == "news":  # nur News-Schlüssel; Anbieter, Modelle und KI-Budgets: Bereich „ai“
            s.set("news.min_relevance", _float(f.get("min_relevance"), 0.2, 0.0, 5.0))
            s.set("news.dashboard_count", _int(f.get("dashboard_count"), 5, 1, 20))
            s.set("news.enrich", f.get("news_enrich") == "1")
            s.set("news.content_mode", "excerpt" if f.get("content_mode") == "excerpt" else "full")
            s.set("news.analysis", f.get("news_analysis") == "1")
            s.set("news.group", f.get("news_group") == "1")
            s.set("news.group_llm", f.get("news_group_llm") == "1")
            s.set("news.report", f.get("news_report") == "1")
            s.set("news.report_hour", _int(f.get("report_hour"), 22, 0, 23))
            s.set("news.report_minute", _int(f.get("report_minute"), 15, 0, 59))
            if f.get("retention_days") is not None:  # 0.120: Aufbewahrung der Meldungen (gemerkte bleiben)
                s.set("news.retention_days", _int(f.get("retention_days"), 7, 3, 90))
        elif section == "backup":
            s.set("backup.keep", _int(f.get("keep"), 14, 1, 365))
            s.set("backup.hour", _int(f.get("hour"), 3, 0, 23))
            try:
                from app.jobs.maintenance import prune_backups, reschedule_backup

                reschedule_backup(ctx)
                prune_backups(ctx, int(s.get("backup.keep", 14)))
            except ImportError:  # pragma: no cover
                pass
        else:
            handler = _EXTRA_SECTIONS.get(str(section))
            if handler is not None:
                handler(ctx, f)
        log.info("Einstellungen gespeichert (%s)", section)
        try:  # Einstellungen gehören zum Gesamtexport → datierte Sicherung wie nach Buchungsänderungen
            from app.jobs.exports import schedule as schedule_export

            schedule_export(ctx)
        except Exception as e:  # pragma: no cover – Sicherung darf das Speichern nie verhindern
            log.debug("Sicherung nicht eingeplant: %s", e)
        target = ("/settings/ki?saved=ai#ki" if section == "ai" else "/settings/ki?saved=news_ai#ki-bereiche"
                  if section == "news_ai" else f"/settings?saved={section}#{section}")
        if request.headers.get("hx-request") == "true":
            return Response(status_code=204, headers={"HX-Redirect": target})
        return Response(status_code=303, headers={"Location": target})

    return await run_in_threadpool(work)


_EXTRA_SECTIONS: dict[str, Any] = {}


def settings_section(name: str) -> Any:
    def deco(fn: Any) -> Any:
        _EXTRA_SECTIONS[name] = fn
        return fn

    return deco
