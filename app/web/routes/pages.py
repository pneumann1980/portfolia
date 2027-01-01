"""HTML-Seiten (serverseitig gerendert)."""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app.analytics import periods as P
from app.analytics.colors import asset_colors
from app.ledger.engine import DUST, REALIZED_KINDS
from app.prices.fallback import DEFAULT_MAX_AGE as FB_DEFAULT
from app.prices.fallback import SETTING_KEYS as FB_KEYS
from app.util.timeutil import today_local
from app.web.deps import get_ctx, render
from app.web.svg import sparkline

router = APIRouter()
log = logging.getLogger(__name__)

SORT_KEYS = {
    "name": lambda p: p.asset.name.lower(),
    "qty": lambda p: p.qty,
    "price": lambda p: p.price.price_eur,
    "value": lambda p: p.value,
    "day": lambda p: p.day_change_pct if p.day_change_pct is not None else -1e9,
    "cost": lambda p: p.cost,
    "gain": lambda p: p.unrealized,
    "gain_pct": lambda p: p.unrealized_pct if p.unrealized_pct is not None else -1e9,
    "weight": lambda p: p.weight,
}


def _account_filters(ctx: Any) -> list[dict[str, str]]:
    pf = ctx.portfolio()
    if pf is None:
        return []
    groups: dict[str, list[str]] = defaultdict(list)
    for a in pf.all_accounts():
        groups[pf.depot_group(a)].append(a)
    out = []
    for g in sorted(groups):
        accs = groups[g]
        if len(accs) > 1 or accs[0] != g:
            out.append({"value": f"grp:{g}", "label": f"{g} (Depot)"})
        for a in sorted(accs):
            out.append({"value": f"acc:{a}", "label": f"{a}" if a == g else f"  {a}"})
    return out


def _kpis(ctx: Any, val: Any, hist: Any) -> dict[str, Any]:
    k: dict[str, Any] = {"ytd": None, "irr": None, "ttwror_max": None}
    if hist is None or hist.n < 2:
        return k
    s = P.total_series(hist)
    a, b, inc = P.bounds(hist, "YTD")
    k["ytd"] = P.metrics(hist, s, a, b, inc)
    a, b, inc = P.bounds(hist, "MAX")
    mx = P.metrics(hist, s, a, b, inc)
    k["irr"] = mx.get("irr")
    k["irr_ambiguous"] = mx.get("irr_ambiguous")
    k["ttwror_max"] = mx.get("ttwror")
    return k


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request) -> HTMLResponse:
    ctx = get_ctx(request)
    val = ctx.valuation()
    if val is None:
        return render(request, "empty.html", active="dashboard")
    hist = ctx.history_with_live()
    movers = [p for p in val.positions if p.day_change_pct is not None and not p.asset.is_fiat and p.value > 0]
    gainers = sorted([p for p in movers if p.day_change_pct > 0], key=lambda p: -p.day_change_pct)[:5]
    losers = sorted([p for p in movers if p.day_change_pct < 0], key=lambda p: p.day_change_pct)[:5]
    # absolut: tatsächliche Wertänderung der Position (Menge × Kursänderung), nicht die Kursänderung je Stück
    gainers_eur = sorted([p for p in movers if (p.day_change or 0) > 0], key=lambda p: -(p.day_change or 0))[:5]
    losers_eur = sorted([p for p in movers if (p.day_change or 0) < 0], key=lambda p: p.day_change or 0)[:5]
    # Wertpapiere ohne Handel heute (Wochenende, Feiertag, vor Börsenbeginn): Bewegung am letzten Handelstag
    sm = [p for p in val.positions if p.session_change_pct is not None and p.value > 0]
    sess = {"s_gainers": sorted([p for p in sm if p.session_change_pct > 0], key=lambda p: -p.session_change_pct)[:5],
            "s_losers": sorted([p for p in sm if p.session_change_pct < 0], key=lambda p: p.session_change_pct)[:5],
            "s_gainers_eur": sorted([p for p in sm if (p.session_change or 0) > 0],
                                    key=lambda p: -(p.session_change or 0))[:5],
            "s_losers_eur": sorted([p for p in sm if (p.session_change or 0) < 0],
                                   key=lambda p: p.session_change or 0)[:5]}
    n_news = int(ctx.settings.get("news.dashboard_count", 5))
    news = _latest_news(ctx, n_news)
    try:  # Top-News mit KI-Auswertung (Rückfall: bisherige Liste); Fehler dort dürfen die Startseite nie stören
        from app.news.overview import top_news

        top = top_news(ctx, n_news)
    except Exception as e:  # pragma: no cover
        log.debug("Top-News nicht verfügbar: %s", e)
        top = None
    from app.fullexport import status as restore_status

    watch = None
    try:  # 0.114: Kachel „Beobachtet“ – darf die Startseite nie stören
        from app.discovery import watch as W
        from app.watchlist.service import watchlist_service

        mv = watchlist_service(ctx).movers(3)
        if mv["n"]:
            unique, _amb = W.symbol_index(ctx.db)
            watch = {"up": mv["up"], "down": mv["down"], "count": len(mv["n"]),
                     "link": {i.id: unique.get(i.quote_id.upper()) for i in mv["up"] + mv["down"]
                              if i.quote_source == "yahoo"}}
    except Exception as e:  # pragma: no cover
        log.debug("Beobachtet-Kachel nicht verfügbar: %s", e)
    ignored = set(ctx.settings.get("prices.stale_ignored") or [])
    stale = [p for p in val.stale if p.asset_id not in ignored]  # ausgeblendete Hinweise (Datenqualität) nicht melden
    return render(request, "dashboard.html", active="dashboard", val=val, kpi=_kpis(ctx, val, hist), gainers=gainers,
                  stale=stale, watch=watch,
                  losers=losers, gainers_eur=gainers_eur, losers_eur=losers_eur, news=news, top=top, **sess,
                  threshold=ctx.settings.get("allocation.other_threshold_pct", 1.0),
                  default_range=ctx.settings.get("ui.default_range", "1J"), restore=restore_status(ctx))


def _latest_news(ctx: Any, n: int) -> list[Any]:
    min_rel = float(ctx.settings.get("news.min_relevance", 0.2))
    return ctx.db.q(
        "SELECT * FROM news_item WHERE hidden_reason IS NULL AND relevance>=? ORDER BY published_at DESC LIMIT ?",
        (min_rel, n))


@router.get("/positions", response_class=HTMLResponse)
def positions(request: Request, account: str = "", segment: str = "", category: str = "", sort: str = "value",
              dir: str = "desc", view: str = "table") -> HTMLResponse:
    ctx = get_ctx(request)
    val = ctx.valuation(account or None)
    if val is None:
        return render(request, "empty.html", active="positions")
    rows = [p for p in val.positions if (not segment or p.segment == segment)
            and (not category or p.category == category)]
    keyf = SORT_KEYS.get(sort, SORT_KEYS["value"])
    rows.sort(key=keyf, reverse=(dir != "asc"))
    hist = ctx.history_with_live()
    sparks: dict[str, Any] = {}
    if hist is not None and hist.n > 1:
        idx = hist.asset_index()
        lo = max(0, hist.n - 31)
        for p in rows:
            k = idx.get(p.asset_id)
            if k is not None and not p.asset.is_fiat:
                sparks[p.asset_id] = sparkline(hist.asset_price[k][lo:].tolist(), label=p.asset.symbol)
    segments = sorted({p.segment for p in val.positions})
    categories = sorted({p.category for p in val.positions if not segment or p.segment == segment})
    totals = {
        "value": sum(p.value for p in rows), "cost": sum(p.cost for p in rows if not p.asset.is_fiat),
        "gain": sum(p.unrealized for p in rows), "day": sum(p.day_change or 0 for p in rows),
        "weight": sum(p.weight for p in rows),
    }
    params = {"account": account, "segment": segment, "category": category, "sort": sort, "dir": dir, "view": view}
    tpl = "partials/positions_table.html" if request.headers.get("hx-target") == "positions-body" else "positions.html"
    return render(request, tpl, active="positions", val=val, rows=rows, sparks=sparks, segments=segments,
                  categories=categories, accounts=_account_filters(ctx), params=params, totals=totals)


# -- Detailansicht ---------------------------------------------------------------------------------

def tax_lots(ctx: Any, a: Any) -> tuple[list[Any], Any, str | None]:
    """Lots und Haltefrist-Regel des aktiven Steuer-Regelwerks (z. B. FIFO je Wallet); Fallback: Anzeige-Ledger."""
    try:
        from app.tax.service import tax_service

        svc = tax_service(ctx)
        pack = svc.pack()
        led = svc.ledger(pack, svc.options(pack))
        return led.lots_for(a.asset_id), pack.holding_end, pack.name
    except Exception as e:  # Steuermodul optional – Detailansicht darf nicht daran scheitern
        log.debug("Steuer-Lots nicht verfügbar: %s", e)
        led = ctx.ledger()
        # keine eigene Haltefrist-Regel neben dem Regelwerk: ohne Regelwerk kein Steuerfrei-Datum
        return (led.lots_for(a.asset_id) if led else [], lambda asset, acq: None, None)


def _marginal_rate(ctx: Any) -> Any:
    """Grenzsteuersatz aus den Steuer-Optionen des laufenden Jahres (Vorbelegung der Verkaufsvorschau)."""
    try:
        from app.tax.service import tax_service

        svc = tax_service(ctx)
        return svc.options(svc.pack(), today_local().year).get("marginal_rate")
    except Exception as e:  # Steuermodul optional
        log.debug("Grenzsteuersatz nicht verfügbar: %s", e)
        return None


def asset_context(ctx: Any, asset_id: str) -> dict[str, Any]:
    pf = ctx.portfolio()
    led = ctx.ledger()
    if pf is None or led is None or asset_id not in pf.assets:
        raise HTTPException(status_code=404, detail="Asset nicht gefunden")
    a = pf.assets[asset_id]
    val = ctx.valuation()
    pos = val.by_id().get(asset_id) if val else None
    prices = ctx.prices.latest_eur_many([a], pf)
    pi = prices.get(asset_id)
    today = today_local()
    lots = []
    lot_list, holding_end, pack_name = tax_lots(ctx, a) if a.is_crypto else (led.lots_for(asset_id), None, None)
    for lot in lot_list:
        tf = holding_end(a, lot.acq_date) if holding_end is not None and lot.origin != "phantom" else None
        cur = float(lot.qty) * (pi.price_eur if pi and pi.valued else 0)
        lots.append({"lot": lot, "tax_free": tf, "is_free": tf is not None and tf <= today, "value": cur,
                     "gain": cur - float(lot.cost), "days_left": (tf - today).days if tf and tf > today else 0})
    by_account: dict[str, dict[str, float]] = defaultdict(lambda: {"qty": 0.0, "cost": 0.0})
    for lot in led.lots_for(asset_id):
        by_account[lot.account]["qty"] += float(lot.qty)
        by_account[lot.account]["cost"] += float(lot.cost)
    balances = {acc: float(q) for (acc, asset), q in led.balances.items() if asset == asset_id and abs(q) > DUST}
    realized = sum(float(d.gain) for d in led.disposals if d.asset == asset_id and d.kind in REALIZED_KINDS)
    income = led.income_by_asset().get(asset_id, 0)
    fees = sum(float(f.eur) for f in led.fees if f.asset == asset_id)
    txids = set(led.tx_by_asset.get(asset_id, []))
    txs = [t for t in pf.txs if t.tx_id in txids]
    txs.sort(key=lambda t: t.ts, reverse=True)
    info, info_at = ctx.prices.asset_info(a)
    series = ctx.prices.series_for(a)
    meta = ctx.store.meta(series) if series else None
    perf = None
    hist = ctx.history_with_live()
    if hist is not None and asset_id in hist.asset_index():
        s = P.group_series(hist, [asset_id])
        k = hist.asset_index()[asset_id]
        nz = [i for i in range(hist.n) if hist.asset_qty[k][i] != 0]
        if nz:
            first = nz[0]
            # ab Erstzugang: Basis = Vortag (Wert 0), damit der erste Tag mitzählt
            a_i, b_i, inc = (first - 1, hist.n - 1, False) if first > 0 else P.bounds(hist, "MAX")
            perf = P.metrics(hist, s, a_i, b_i, inc)
    news = ctx.db.q(
        """SELECT n.* FROM news_item n JOIN news_asset na ON na.item_id=n.id
           WHERE na.asset_id=? AND n.hidden_reason IS NULL ORDER BY n.published_at DESC LIMIT 12""", (asset_id,))
    from app.documentimport import txdocs

    tx_docs = txdocs.for_page(ctx.db, [t.tx_id for t in txs[:60]])
    return {
        "tx_docs": tx_docs, "a": a, "pos": pos, "pi": pi, "lots": lots, "by_account": dict(by_account),
        "balances": balances,
        "realized": realized, "income": float(income), "fees": fees, "txs": txs[:60], "tx_total": len(txs),
        "info": info or {}, "info_at": info_at, "series": series, "meta": meta, "perf": perf, "news": news,
        "colors": asset_colors(asset_id, a.segment), "account_scope": ctx.settings.get("ledger.scope", "global"),
        "tax_pack": pack_name, "quality": hist.quality.get(asset_id) if hist is not None else None,
        "sec": _sec_brief(ctx, a),
        # 0.126: Verkaufsvorschau (Steuer) – nur für Kryptowerte und Wertpapiere mit offenen Lots
        "sale_preview": bool(lot_list) and (a.is_crypto or a.is_security),
        "marginal_rate": _marginal_rate(ctx) if a.is_crypto else None,
    }


def _sec_brief(ctx: Any, asset: Any) -> dict[str, Any] | None:
    """SEC-Kennzahlen für den Einzeltitel (0.114) – nur gespeicherte Daten; ein Fehler dort stört die Seite nie."""
    try:
        from app.discovery import holdings as H

        return H.brief_for_asset(ctx, asset)
    except Exception as e:  # pragma: no cover
        log.debug("SEC-Kennzahlen für %s nicht verfügbar: %s", getattr(asset, "asset_id", "?"), e)
        return None


@router.get("/progress/active", response_class=HTMLResponse)
def progress_active(request: Request) -> HTMLResponse:
    """Laufende Synchronisierungen und Importe (einheitliche Anzeige, app.progress)."""
    from app.progress import active

    return render(request, "partials/progress_active.html", items=active(get_ctx(request)))


@router.get("/asset/{asset_id:path}", response_class=HTMLResponse)
def asset_page(request: Request, asset_id: str) -> HTMLResponse:
    ctx = get_ctx(request)
    return render(request, "asset.html", active="positions", **asset_context(ctx, asset_id))


@router.get("/panel/asset/{asset_id:path}", response_class=HTMLResponse)
def asset_panel(request: Request, asset_id: str) -> HTMLResponse:
    ctx = get_ctx(request)
    return render(request, "partials/asset_panel.html", alerts=[], in_panel=True, **asset_context(ctx, asset_id))


# -- Performance -------------------------------------------------------------------------------------

def scope_options(ctx: Any) -> list[dict[str, str]]:
    pf = ctx.portfolio()
    val = ctx.valuation()
    if pf is None or val is None:
        return []
    opts = [{"value": "total", "label": "Gesamtportfolio"}]
    held_ever = {ev.asset for ev in ctx.ledger().qty_events}
    segs = sorted({pf.asset(a).segment for a in held_ever})
    opts += [{"value": f"segment:{s}", "label": f"Segment: {s}"} for s in segs]
    cats = sorted({pf.asset(a).category_label for a in held_ever if not pf.asset(a).is_fiat})
    opts += [{"value": f"category:{c}", "label": f"Kategorie: {c}"} for c in cats]
    assets = sorted((pf.asset(a) for a in held_ever if not pf.asset(a).is_fiat), key=lambda x: x.name.lower())
    opts += [{"value": f"asset:{a.asset_id}", "label": f"Position: {a.name}"} for a in assets]
    return opts


def scope_assets(ctx: Any, scope: str) -> list[str] | None:
    pf = ctx.portfolio()
    held_ever = {ev.asset for ev in ctx.ledger().qty_events}
    kind, _, name = scope.partition(":")
    if kind == "segment":
        return [a for a in held_ever if pf.asset(a).segment == name]
    if kind == "category":
        return [a for a in held_ever if pf.asset(a).category_label == name]
    if kind == "asset":
        return [name]
    return None


def parse_d(s: str | None) -> date | None:
    try:
        return date.fromisoformat(s) if s else None
    except ValueError:
        return None


@router.get("/performance", response_class=HTMLResponse)
def performance(request: Request, period: str = "1J", scope: str = "total", start: str = "",
                end: str = "") -> HTMLResponse:
    ctx = get_ctx(request)
    hist = ctx.history_with_live()
    if hist is None:
        return render(request, "empty.html", active="performance")
    assets = scope_assets(ctx, scope)
    s = P.total_series(hist) if assets is None else P.group_series(hist, assets)
    rows = []
    # Kennzahlen je tatsächlich ermittelten Grenzen (Startindex, Endindex, ab Depotstart) – nur für diesen Aufruf:
    # derselbe Zeitraum (z. B. der gewählte Standardzeitraum oder gleiche eigene Grenzen) wird einmal berechnet
    done: dict[tuple[int, int, bool], dict[str, Any]] = {}

    def metrics_for(a: int, b: int, inc: bool) -> dict[str, Any]:
        if (a, b, inc) not in done:
            done[(a, b, inc)] = P.metrics(hist, s, a, b, inc)
        return dict(done[(a, b, inc)])  # Kopie: die Auswahl wird unten ergänzt

    for key in P.PERIODS:
        a, b, inc = P.bounds(hist, key)
        rows.append({"key": key, "label": P.PERIOD_LABELS[key], **metrics_for(a, b, inc)})
    sd, ed = parse_d(start), parse_d(end)
    if sd or ed:
        a, b, inc = P.bounds(hist, start=sd, end=ed)
        sel = metrics_for(a, b, inc)
        sel_label = f"{(sd or hist.start).strftime('%d.%m.%Y')} – {(ed or hist.dates[-1]).strftime('%d.%m.%Y')}"
    else:
        a, b, inc = P.bounds(hist, period)
        sel = metrics_for(a, b, inc)
        sel_label = P.PERIOD_LABELS.get(period.upper(), period)
    sel["quality"] = P.valuation_state(hist, a, b, assets)
    est = {k: v for k, v in hist.estimated_days.items() if v and (assets is None or k in assets)}
    val = ctx.valuation()
    # nur heute gehaltene Positionen ohne gültigen Kurs (wie Übersicht); verkaufte stehen unter Datenqualität
    unvalued = [p.asset_id for p in (val.unvalued if val else []) if assets is None or p.asset_id in assets]
    pf = ctx.portfolio()
    ana = _analysis(ctx, hist, s, a, b, inc, sel, assets, pf)
    return render(request, "performance.html", active="performance", rows=rows, sel=sel, sel_label=sel_label, **ana,
                  period=period.upper(), scope=scope, scopes=scope_options(ctx), start=start, end=end,
                  estimated=[(pf.asset(k).name, v) for k, v in est.items()],
                  unvalued=[pf.asset(x).name for x in unvalued],
                  benchmarks=ctx.settings.get("performance.benchmarks") or [], periods=P.PERIODS,
                  period_labels=P.PERIOD_LABELS, hist_start=hist.start, hist_end=hist.dates[-1])


def _analysis(ctx: Any, hist: Any, s: Any, a: int, b: int, inc: bool, sel: dict[str, Any], assets: list[str] | None,
              pf: Any) -> dict[str, Any]:
    """0.125: Risiko (Zeitraum und Betrachtung der Seite), Cashflow (nur Gesamtdepot) und Vorgaben fürs Szenario."""
    from app.analytics import risk as R
    from app.analytics import riskfree as RF
    from app.plans.service import plan_service

    rk: dict[str, Any] | None = None
    try:  # Zusatzkarten dürfen die Performance-Seite nicht abbrechen
        rates, rf_info = RF.daily_rates(ctx.db, hist.start, hist.n)
        names = {x: pf.asset(x).name for x in hist.asset_ids} if pf is not None else {}
        rk = R.risk(hist, s, a, b, inc, sel.get("ttwror_pa"), rates, assets, names, rf_info)
    except Exception as e:
        log.warning("Risikokennzahlen nicht berechenbar: %s", e, exc_info=True)
    income = ctx.settings.get("cashflow.net_income_month")
    income_f = float(income) if income else None
    cf = None
    if assets is None:
        try:
            cf = R.cashflow(hist, a, b, inc, income_f)
        except Exception as e:
            log.warning("Cashflow nicht berechenbar: %s", e, exc_info=True)
    try:
        monthly = R.plan_monthly(plan_service(ctx).plans())
    except Exception as e:  # Sparpläne optional – Szenario startet dann mit 0 €
        log.warning("Sparpläne für Cashflow/Szenario nicht lesbar: %s", e)
        monthly = 0.0
    return {"risk": rk, "cashflow": cf,
            "net_income": income_f, "plan_monthly": monthly}


# -- Datenqualität ------------------------------------------------------------------------------------

@router.get("/quality/log.txt", include_in_schema=False)
def quality_log() -> Response:
    """Die letzten Logzeilen seit dem Start (ab INFO, Geheimnisse entfernt) – falls ``docker logs`` unbequem ist."""
    from app.logging_setup import recent_lines

    lines = recent_lines()
    body = "\n".join(lines) + "\n" if lines else "Noch keine Einträge.\n"
    return Response(body, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="portfolia-log.txt"'})


def audit_files(db: Any, import_id: int | None, lines: int = 6) -> list[dict[str, Any]]:
    """Archivierte Prüfunterlagen des Kurators (Ordner ``kuration/`` der Import-ZIP): Name, Größe, erste Zeilen."""
    if not import_id:
        return []
    from app.importer.contract import AUDIT_PREFIX

    out = []
    for r in db.q("SELECT name, data FROM import_extra WHERE import_id=? AND name LIKE ? ORDER BY name",
                  (import_id, AUDIT_PREFIX + "%")):
        raw = bytes(r["data"])
        text = raw[:8192].decode("utf-8", "replace")
        head = [ln[:300] for ln in text.splitlines()[:lines]]
        out.append({"name": r["name"][len(AUDIT_PREFIX):], "size": len(raw), "head": head,
                    "binary": "\x00" in text})
    return out


@router.get("/quality", response_class=HTMLResponse)
def quality(request: Request) -> HTMLResponse:
    """Startseite „Prüfen“: Aufgaben des Assistenten je Thema (nachgeladen), Knöpfe – ohne Fachbegriffe."""
    resp = render(request, "quality.html", active="quality")
    for c in ("dq_flow", "dq_cur", "dq_skip"):  # Übersicht erreicht = Flow-Modus des Assistenten endet
        resp.delete_cookie(c, path="/")
    return resp


@router.get("/quality/technik", response_class=HTMLResponse)
def quality_tech(request: Request, import_id: int | None = None) -> HTMLResponse:
    """Nachweise → Import und Kurse: Import, Kursqualität, Datenquellen, Ledger- und Steuerhinweise, Jobs, Protokoll."""
    ctx = get_ctx(request)
    imports = ctx.db.q("SELECT * FROM imports ORDER BY id DESC LIMIT 25")
    active = ctx.active_import_id()
    sel = import_id or active or (imports[0]["id"] if imports else None)
    cur = ctx.db.q1("SELECT * FROM imports WHERE id=?", (sel,)) if sel else None
    report = json.loads(cur["report_json"]) if cur and cur["report_json"] else None
    diff = json.loads(cur["diff_json"]) if cur and cur["diff_json"] else None
    check = json.loads(cur["check_json"]) if cur and cur["check_json"] else None
    issue_rows = ctx.db.q("SELECT data_json FROM issues WHERE import_id=? ORDER BY seq", (active,)) if active else []
    issues = [json.loads(r["data_json"]) for r in issue_rows]
    val = ctx.valuation()
    led = ctx.ledger()
    ledger_issues = [i for i in (led.issues if led else []) if i.severity in ("warning", "info")]
    sources = ctx.db.q("SELECT * FROM source_status ORDER BY kind, source_id")
    events = ctx.db.q("SELECT * FROM event_log ORDER BY id DESC LIMIT 150")
    jobs = ctx.job_status()
    next_runs = ctx.scheduler.next_runs() if ctx.scheduler else {}
    hist = ctx.history()
    pf = ctx.portfolio()
    meta_rows = ctx.db.q("SELECT series, history_from, history_to, history_status, history_error, last_history_fetch, "
                         "alt_series, alt_status, alt_note, alt_checked_at FROM series_meta "
                         "WHERE history_status IS NOT NULL ORDER BY history_status DESC, series")
    price_quality = sorted((q for q in (hist.quality.values() if hist else []) if q.state != "complete" or q.alt_days),
                           key=lambda q: ({"failed": 0, "estimated": 1, "gaps": 2}.get(q.state, 3),
                                          -(q.estimated_days + q.gap_days), q.asset_id))
    usage = ctx.db.q("SELECT * FROM api_usage ORDER BY period DESC, provider LIMIT 40")
    journal: dict[str, Any] | None = None
    try:
        from app.journal.service import journal_service

        js = journal_service(ctx)
        journal = {"count": ctx.db.scalar("SELECT COUNT(*) FROM journal_tx WHERE status='active' AND source='manual'",
                                          default=0),
                   "csv_count": ctx.db.scalar("SELECT COUNT(*) FROM journal_tx WHERE status='active' AND "
                                              "source<>'manual'", default=0),
                   "dups": js.duplicates(), "log": js.log(15)}
    except Exception as e:  # Journal-Modul optional
        log.debug("Journal nicht verfügbar: %s", e)
    return render(request, "quality_tech.html", active="quality", imports=imports, cur=cur, journal=journal,
                  audit=audit_files(ctx.db, sel),
                  stale_ignored=set(ctx.settings.get("prices.stale_ignored") or []),
                  active_id=active,
                  report=report, diff=diff, check=check, issues=issues, val=val, ledger_issues=ledger_issues[:300],
                  sources=sources, events=events, jobs=jobs, next_runs=next_runs, cg=ctx.prices.cg_budget(),
                  hist=hist, meta_rows=meta_rows, usage=usage, secrets=ctx.config.secrets.status(),
                  price_quality=price_quality,
                  cash_tracked=(led.cash_tracked if led else {}),
                  asset_name=lambda aid: pf.asset(aid).name if pf else aid,
                  src_suggested=ctx.db.scalar("SELECT COUNT(*) FROM asset_source WHERE status='suggested'", default=0),
                  s_age={k: _age_label(ctx.settings.get(FB_KEYS[k], FB_DEFAULT[k])) for k in FB_KEYS})


def _age_label(v: Any) -> str:
    try:
        return f"{int(v)} Tage" if int(v) > 0 else "unbegrenzt"
    except (TypeError, ValueError):
        return "–"


# -- Einstellungen ---------------------------------------------------------------------------------------

@router.get("/settings/ki", response_class=HTMLResponse)
def settings_ai_page(request: Request, saved: str = "", models: str = "", models_err: str = "") -> HTMLResponse:
    """Einstellungen → KI & Modelle (0.113): Anbieter, Modellstrategie, wirksame Modelle, Kontingent; Technik unter
    „Erweitert“."""
    ctx = get_ctx(request)
    from app.news import aiplan

    return render(request, "settings_ai.html", active="settings", s=ctx.settings.all(), areas=aiplan.overview(ctx),
                  secrets=ctx.config.secrets.status(), gemini_models=_gemini_models(ctx), ai_cfg=_ai_cfg(ctx),
                  saved=saved, models_msg=models[:6], models_err=models_err[:240])


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, saved: str = "", err: str = "") -> HTMLResponse:
    ctx = get_ctx(request)
    # 0.121: Konten, erkannte Cash-Führung und Abrufkennzahlen aus dem vorgerechneten Stand (Hintergrund-Job) – nach
    # dem Speichern der Ledger-Karte frisch berechnet, damit die eigene Änderung sofort sichtbar ist
    from app.jobs.warm import settings_inputs

    si, _current = settings_inputs(ctx, fresh=saved == "ledger")
    accounts = si.accounts
    backups: list[dict[str, Any]] = []
    try:
        from app.jobs.maintenance import list_backups

        backups = list_backups(ctx)
    except Exception as e:  # Wartungsmodul optional
        log.debug("Backups nicht lesbar: %s", e)
    exports: list[dict[str, Any]] = []
    archive: list[dict[str, Any]] = []
    try:
        from app.jobs.exports import list_archive, list_exports

        exports, archive = list_exports(ctx), list_archive(ctx)
    except Exception as e:  # Exportmodul optional / Verzeichnis nicht lesbar
        log.debug("Exporte nicht lesbar: %s", e)
    job = ctx.db.q1("SELECT last_end, last_ok, last_error FROM job_status WHERE job='auto_export'")
    ds_rows = ctx.db.q("SELECT kind, status, enabled FROM data_source")
    from app.datasources.vault import Vault

    ds_summary = {"total": len(ds_rows), "vault": Vault.load().status(),
                  "exchange": sum(1 for r in ds_rows if r["kind"] == "exchange"),
                  "wallet": sum(1 for r in ds_rows if r["kind"] == "wallet"),
                  "error": sum(1 for r in ds_rows if r["status"] == "error" and r["enabled"])}
    from app.fullexport import status as restore_status
    from app.prices.budget import plan_view

    price_plan = plan_view(ctx.settings, si.budget_inputs, ctx.prices.cg_budget(),
                           ctx.config.coingecko_plan, bool(ctx.config.secrets.coingecko_api_key))
    next_runs = ctx.scheduler.next_runs() if ctx.scheduler else {}
    return render(request, "settings.html", active="settings", s=ctx.settings.all(), accounts=accounts,
                  has_tx=si.has_tx, detected_cash=si.detected_cash, secrets=ctx.config.secrets.status(),
                  config=ctx.config, saved=saved, err=err[:400], backups=backups, exports=exports, archive=archive,
                  export_job=job, ds_summary=ds_summary, pp=price_plan, next_runs=next_runs,
                  restore=restore_status(ctx))


# Aufgaben in der Reihenfolge und mit den Namen der Einstellungsseite (interne Schlüssel unverändert)
TASK_UI = {"news": "Nachrichtenanalyse", "community": "Community-Beiträge", "events": "Ereignisgruppierung",
           "report": "Tagesbericht",
           "discovery": "KI-Discovery", "company": "Unternehmensanalyse", "video": "Video-Kernaussagen"}
STRATEGIES = {"free_tier": ("Kostenbewusst optimiert", "passende Modelle für jede Aufgabe (empfohlen)"),
              "einzeln": ("Ein Modell für alles", "einfachste Konfiguration"),
              "eigen": ("Individuell", "Modell je Aufgabe festlegen")}


def _model_kind(model: str) -> str:
    m = model.lower()
    return "Flash-Lite" if "flash-lite" in m else "Flash" if "flash" in m else model


def _ai_status(ctx: Any) -> dict[str, Any]:
    """Zugang auf einen Blick: (Bezeichnung, Ton, Erklärung) – ohne Schlüssel oder Inhalte."""
    from app.news.ai import AiGateway

    gw = AiGateway(ctx)
    p = gw.provider_name()
    name = "Google Gemini" if p == "gemini" else "Anthropic Claude"
    if not gw.key_present():
        return {"label": "Schlüssel fehlt", "tone": "warn",
                "text": f"Für {name} ist kein API-Schlüssel hinterlegt (Umgebungsvariable des Containers)."}
    if not ctx.settings.get("llm.enabled", False):
        return {"label": "Aus", "tone": "",
                "text": f"Schlüssel für {name} vorhanden – KI-Funktionen sind ausgeschaltet."}
    until, why = gw.access_paused(p)
    if until:
        return {"label": "Zugang pausiert", "tone": "crit", "text": f"Bis {until:%d.%m. %H:%M} UTC: {why}"}
    blocked = [t for t in TASK_UI if gw.blocked(t)]
    if blocked:
        return {"label": "Teilweise pausiert", "tone": "warn",
                "text": "Wartet: " + ", ".join(TASK_UI[t] for t in blocked) + " – andere Aufgaben laufen weiter."}
    return {"label": "Bereit", "tone": "good", "text": f"Schlüssel für {name} vorhanden, keine Pause."}


def _ai_cfg(ctx: Any) -> dict[str, Any]:
    """Modellzuordnung je Aufgabe (0.111): Profile, eigene Zuordnung, Grenzen je Modell (außer dem Grundmodell, dessen
    Grenzen die bisherigen Felder sind), Rücklage für manuelle Starts."""
    from app.news.ai import MANUAL_RESERVE_PCT, PROFILES, TASKS, AiGateway

    gw = AiGateway(ctx)
    base = gw.base_model()
    own = ctx.settings.get("llm.task_models") or {}
    models: list[str] = []
    for m in [*PROFILES["free_tier"]["models"].values(), *own.values(), *gw.models_in_use()]:
        if m and m != base and m not in models:
            models.append(m)
    av = gw.models_available()
    learned = gw.learned_all()
    return {"profiles": {k: v["label"] for k, v in PROFILES.items()}, "profile": gw.profile(), "tasks": TASKS,
            "free_tier": PROFILES["free_tier"]["models"], "own": own, "effective": gw.task_models(), "base": base,
            "limit_models": [{"model": m, **gw.limits(m, learned=False),
                              "own": m in (ctx.settings.get("llm.model_limits") or {}), "learned": learned.get(m)}
                             for m in models],
            "base_learned": learned.get(base), "learned": learned,
            "available": {x["id"]: x for x in (av or {}).get("models") or []}, "available_at": (av or {}).get("at"),
            "reserve_pct": int(ctx.settings.get("llm.manual_reserve_pct", MANUAL_RESERVE_PCT) or 0),
            **_ai_overview(ctx, gw)}


def _ai_overview(ctx: Any, gw: Any) -> dict[str, Any]:
    """Wirksame Modelle je Aufgabe (Reihenfolge der Einstellungsseite) und vereinfachtes Tageskontingent je Modell."""
    eff = gw.task_models()
    rows = [{"task": t, "label": lbl, "model": eff[t], "kind": _model_kind(eff[t])} for t, lbl in TASK_UI.items()]
    quota: list[dict[str, Any]] = []
    if gw.provider_name() == "gemini":
        seen: dict[str, dict[str, Any]] = {}
        for r in gw.task_status():
            q = seen.get(r["model"])
            if q is None:
                q = seen[r["model"]] = {"model": r["model"], "kind": _model_kind(r["model"]), "tasks": [],
                                        "rpd": r["limits"]["rpd"], "used": r["usage_model"]["requests"],
                                        "left": r["requests_left"], "wait": r["wait"]}
                quota.append(q)
            q["tasks"].append(TASK_UI.get(r["task"], r["label"]))
    else:
        left = gw.tokens_left()
        quota.append({"model": eff["news"], "kind": eff["news"], "tasks": list(TASK_UI.values()), "rpd": 0,
                      "used": 0, "left": None, "tokens_left": left, "wait": None})
    return {"rows": rows, "quota": quota, "strategies": STRATEGIES, "task_ui": TASK_UI, "status": _ai_status(ctx),
            "provider": gw.provider_name()}


def _gemini_models(ctx: Any) -> list[str]:
    """Wählbare Modelle: feste Liste, ergänzt um die von Google für diesen Schlüssel gemeldeten Flash-/Flash-Lite-
    Modelle (Einstellungen → „Modelle bei Google abrufen“); nur freigegebene Modellnamen."""
    from app.news.ai import GEMINI_MODELS, AiGateway, model_allowed

    out = list(GEMINI_MODELS)
    for m in (AiGateway(ctx).models_available() or {}).get("models") or []:
        mid = str(m.get("id") or "")
        if model_allowed(mid) and mid not in out:
            out.append(mid)
    cur = str(ctx.settings.get("llm.gemini_model") or "")
    return out if cur in out or not cur else [cur, *out]
