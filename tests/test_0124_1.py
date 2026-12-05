"""0.124.1 – Korrekturen der Marktlage nach Code-Prüfung: einheitliches Wochenraster im Vergleich, Put/Call-Fenster nach
Handelstagen, Klartext folgt dem aktuellen Wert (Hysterese nur fürs Stufenwort), gelöschte eigene Sparpläne bleiben dem
Abgleich bekannt, Zeitraum-Kopplung nach Datum, isolierte Job-Schritte, „veraltet“ je Reihe, Cboe-Feiertage, eigene
Reihennamen."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.context import AppContext
from app.db import MIGRATIONS
from app.main import build_app
from app.marktlage import calc as C
from app.marktlage import module as M
from app.marktlage import sources as S
from app.marktlage import texts as T
from app.marktlage.service import CACHE_KEY, Data, card_curve, compare_series, marktlage_service
from app.prices.models import Bar
from app.util.timeutil import today_local
from tests.test_marktlage_web import seed

DATA = Path(__file__).resolve().parent / "data" / "marktlage"
ROOT = Path(__file__).resolve().parents[1]
D0 = date(2016, 1, 4)


@pytest.fixture
def client(config):
    app = build_app(config, start_scheduler=False)
    with TestClient(app) as c:
        c.get("/settings")
        c.headers["X-CSRF-Token"] = c.cookies.get("portfolia_csrf")
        yield c


@pytest.fixture
def live(config):
    c = AppContext(replace(config, demo_mode=False))
    c.startup()
    yield c
    c.shutdown()


# ---- 1 Vergleich: ein Raster ----------------------------------------------------------------------------------------

def test_compare_series_share_the_friday_grid(client):
    ctx = client.app.state.ctx
    seed(ctx)
    ser = compare_series(Data(ctx), today_local())
    for key, s in ser.items():
        assert s, key
        assert {d.weekday() for d, _ in s} == {4}, key  # alles Freitage (Wochenschluss)
    ndx = dict(ser["^NDX"])
    for key in ("netto", "m2", "cfnai"):
        common = [d for d, _ in ser[key] if d in ndx]
        assert len(common) > 100, key  # vorher: keine gemeinsamen Tage → Korrelation „nicht berechenbar“
        yoy = C.weekly_yoy(ser[key]) if key != "cfnai" else C.weekly_diff_yoy(ser[key])
        assert len(yoy) > 100, key


# ---- 2 Put/Call: Fenster nach Handelstagen --------------------------------------------------------------------------

def test_rolling_percentile_counts_trading_days_not_values():
    vals = [1.0, 2.0, 3.0] + [None] * 10 + [2.5]
    r = C.rolling_percentile(vals, window=5)
    assert r[-1] == 100.0  # im Fenster der letzten 5 Tage nur der eine Wert – ältere Werte füllen nicht auf
    assert C.rolling_percentile(vals, window=5, min_n=2)[-1] is None


def test_put_call_with_old_history_and_gap_is_not_used():
    days = [d for d in (D0 + timedelta(days=i) for i in range(2600)) if d.weekday() < 5]
    walk = [(d, 100 * math.exp(0.0002 * i + 0.01 * math.sin(i / 9))) for i, d in enumerate(days)]
    vix = [(d, 18 + 4 * math.sin(i / 30)) for i, d in enumerate(days)]
    old = [(d, 0.9 + 0.1 * math.sin(i / 5)) for i, d in enumerate(days[:900])]  # Archiv, dann Lücke
    pc = [*old, (days[-1], 0.8)]  # ein aktueller Wert
    fg = C.fear_greed(walk, vix, walk, walk, walk, walk, walk, pc)
    assert fg["n_used"] == 5 and fg["parts"]["putcall"] is None
    recent = [(d, 0.9 + 0.1 * math.sin(i / 5)) for i, d in enumerate(days[-300:])]  # 300 aktuelle Tage
    assert C.fear_greed(walk, vix, walk, walk, walk, walk, walk, [*old, *recent])["n_used"] == 6


# ---- 3 Klartext folgt dem Wert -------------------------------------------------------------------------------------

def test_text_describes_current_value_while_stage_is_held(client):
    ctx = client.app.state.ctx
    start = today_local() - timedelta(days=200)
    pts = [((start + timedelta(days=i)).isoformat(), 0.8) for i in range(198)]
    pts += [((start + timedelta(days=198)).isoformat(), -0.1), ((start + timedelta(days=199)).isoformat(), -0.1)]
    S.store_points(ctx.db, "fred:T10Y2Y", pts, "fred")
    c = card_curve(Data(ctx), today_local())
    assert c["stage"]["key"] == "normal" and c["pending"]  # Stufenwort bleibt (zwei Beobachtungen reichen nicht)
    assert c["now"].startswith("Kurzfristige Zinsen liegen über langfristigen (Abstand −0,10 %-Pkt.)")
    assert "bleibt „normal“, bis „invers“" in c["now"]


# ---- 4 Gelöschter eigener Sparplan ----------------------------------------------------------------------------------

def test_deleted_manual_plan_keeps_its_bookings_known(config):
    import os
    import shutil
    import time

    from app.jobs import tasks
    from app.plans.service import plan_service
    from tests.test_0123 import client as plans_client  # noqa: F401 – nur für den Fixture-Aufbau
    from tests.test_plans import SAMPLE

    dst = config.import_dir / "beispiel.zip"
    shutil.copy(SAMPLE, dst)
    old = time.time() - 3600
    os.utime(dst, (old, old))
    app = build_app(config, start_scheduler=False)
    with TestClient(app):
        ctx = app.state.ctx
        tasks.import_check(ctx, "test")
        svc = plan_service(ctx)
        key, _ = svc.create_manual({"asset": "SOL", "account": "Börse X", "amount": "50", "freq": "monthly",
                                    "day": "10", "start": "2026-06-01"})
        svc.confirm_all()
        assert svc.delete_manual(key) is True
        row = ctx.db.q1("SELECT status FROM plan WHERE key=?", (key,))
        assert row["status"] == "deleted"  # ausgeblendet, nicht entfernt
        assert all(p["key"] != key for p in svc.plans())
        svc.reconcile()
        flagged = ctx.db.scalar("SELECT COUNT(*) FROM tx_estimate WHERE plan_key=? AND missing_import_id IS NOT NULL",
                                (key,))
        assert flagged == 0  # vorher: „fehlt im Import“ für Termine vor dem Importstand
        ids = svc._manual_tx_ids()
        assert ids and all(t in ids for (t,) in ctx.db.q("SELECT tx_id FROM tx_estimate WHERE plan_key=?", (key,)))
        svc.update()
        assert ctx.db.q1("SELECT status FROM plan WHERE key=?", (key,))["status"] == "deleted"
        assert svc.delete_manual(key) is False
        key2, _ = svc.create_manual({"asset": "SOL", "account": "Börse X", "amount": "50", "freq": "monthly",
                                     "day": "12", "start": "2026-06-01"})
        svc.delete_manual(key2)  # nichts freigegeben → Zeile wird entfernt
        assert ctx.db.q1("SELECT 1 FROM plan WHERE key=?", (key2,)) is None


# ---- 5 Kopplung nach Datum -------------------------------------------------------------------------------------------

def test_chart_coupling_by_date_not_percent():
    js = (ROOT / "app/static/js/marktlage.js").read_text(encoding="utf-8")
    assert "echarts.connect(" not in js and "inst.group" not in js
    assert 'inst.on("datazoom"' in js and "startValue: a, endValue: b" in js


# ---- 6 Job-Schritte isoliert -----------------------------------------------------------------------------------------

def test_unexpected_response_shapes_are_source_errors(live):
    live.http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=["nicht", "erwartet"])
                                                           if r.url.host == "api.alternative.me" else
                                                           httpx.Response(200, json={"kein": "array"})))
    f = S.Fetcher(live)
    f._get = lambda url, **kw: S.request_with_retry(live.http, "GET", url, retries=0, sleep=lambda s: None, **kw)
    assert f.fng() == 0 and f.stablecoins() == 0
    st = {r["source_id"]: r["last_error"] for r in live.db.q("SELECT source_id, last_error FROM source_status")}
    assert "unerwartete Antwort" in st["alternative.me:fng"] and "unerwartete Antwort" in st["defillama:stablecoins"]


def test_daily_job_continues_after_a_failing_step(live, monkeypatch):
    calls = []

    def boom(self):
        raise RuntimeError("kaputt")

    monkeypatch.setattr(S.Fetcher, "fng", boom)
    monkeypatch.setattr(S.Fetcher, "stablecoins", lambda self: calls.append("stable") or 1)
    monkeypatch.setattr(S.Fetcher, "yahoo", lambda self, full=False: calls.append("yahoo") or {})
    res = M.job_daily(live)
    assert "RuntimeError" in res["fng"]["error"] and calls == ["stable", "yahoo"] and "cache" in res


# ---- 7 „veraltet“ je Reihe -------------------------------------------------------------------------------------------

def test_trend_card_flags_a_single_stale_series(client):
    ctx = client.app.state.ctx
    seed(ctx)
    cutoff = today_local() - timedelta(days=30)
    ctx.db.x("DELETE FROM price_daily WHERE series=? AND date>?", (S.series_key("BTC-USD"), cutoff.isoformat()))
    marktlage_service(ctx).refresh_cache()
    trend = ctx.db.get_state(CACHE_KEY)["cards"]["trend"]
    btc = next(r for r in trend["rows"] if r.get("sym") == "BTC-USD")
    assert trend["stale"] is True and btc.get("stale") and "veraltet" in btc["text"].lower()
    assert trend["stale_date"] <= cutoff.isoformat()
    assert f"veraltet – letzter Wert vom {date.fromisoformat(trend['stale_date']).strftime('%d.%m.%Y')}" in \
        client.get("/marktlage").text


# ---- Cboe: Feiertag und Datum ---------------------------------------------------------------------------------------

def test_cboe_page_dates_and_holiday():
    day = S.parse_cboe_page((DATA / "cboe_daily.html").read_text(encoding="utf-8"))
    assert (day.value, day.selected, day.prev_trading, day.empty) == (0.91, "2026-12-04", "2026-12-04", False)
    hol = S.parse_cboe_page((DATA / "cboe_holiday.html").read_text(encoding="utf-8"))
    assert hol.value is None and hol.empty and hol.selected == "2026-11-26" and hol.prev_trading == "2026-12-04"


def test_cboe_today_falls_back_to_last_trading_day(live, monkeypatch):
    pages = {"2026-12-07": (DATA / "cboe_holiday.html").read_text(encoding="utf-8"),
             "2026-12-04": (DATA / "cboe_daily.html").read_text(encoding="utf-8")}
    seen = []

    def handler(req):
        seen.append(req.url.params["dt"])
        return httpx.Response(200, text=pages[req.url.params["dt"]])

    monkeypatch.setattr(S, "today_local", lambda: date(2026, 12, 7))  # Montag, Werte noch nicht veröffentlicht
    live.http = httpx.Client(transport=httpx.MockTransport(handler))
    f = S.Fetcher(live)
    assert f.cboe_today() == pytest.approx(0.91)
    assert seen == ["2026-12-07", "2026-12-04"]
    assert live.db.q1("SELECT date FROM macro_series WHERE series='cboe:pc_total'")["date"] == "2026-12-04"
    seen.clear()
    assert f.cboe_today() is None and seen == ["2026-12-07"]  # schon gespeichert: kein zweiter Abruf
    st = live.db.q1("SELECT last_error FROM source_status WHERE source_id='cboe:putcall'")
    assert st["last_error"] is None  # Feiertag/noch keine Daten ist kein Fehler


def test_cboe_wrong_date_is_not_stored(live, monkeypatch):
    monkeypatch.setattr(S, "today_local", lambda: date(2026, 12, 8))
    page = (DATA / "cboe_daily.html").read_text(encoding="utf-8")  # zeigt 04.12.
    live.http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=page)))
    assert S.Fetcher(live).cboe_today() is None
    assert live.db.scalar("SELECT COUNT(*) FROM macro_series WHERE series='cboe:pc_total'") == 0


# ---- Eigene Reihennamen ---------------------------------------------------------------------------------------------

def test_migration_copies_old_yahoo_rows(db):
    db.x("DELETE FROM price_daily")
    db.xmany("INSERT INTO price_daily(series, date, close, source, fetched_at) VALUES (?,?,?,?,?)",
             [("yahoo:^NDX", "2026-12-04", 100.0, "yahoo", "x"), ("yahoo:SPY", "2026-12-04", 5.0, "yahoo:QQQ", "x"),
              ("yahoo:AAPL", "2026-12-04", 7.0, "yahoo", "x")])
    sql = dict(MIGRATIONS)[51]
    db.x(sql)
    rows = {r[0]: r[1] for r in db.q("SELECT series, close FROM price_daily WHERE series LIKE 'marktlage:%'")}
    assert rows == {"marktlage:^NDX": 100.0}  # nur Marktlage-Symbole mit Quelle „yahoo“


def test_cleanup_keeps_series_used_by_watchlist(live):
    st = live.store
    for sym in ("SPY", "TLT"):
        st.upsert_daily(f"yahoo:{sym}", [Bar(date=date(2026, 12, 4), close=1.0)], "yahoo", "USD")
        st.upsert_daily(S.series_key(sym), [Bar(date=date(2026, 12, 4), close=1.0)], "yahoo", "USD")
    lid = live.db.x("INSERT INTO watchlist(name, created_at) VALUES ('W', '2026-12-01')").lastrowid
    live.db.x("INSERT INTO watchlist_item(list_id, quote_source, quote_id, added_at) VALUES (?,?,?,?)",
              (lid, "yahoo", "SPY", "2026-12-01"))
    assert M.cleanup_old_series(live) == 1
    assert live.db.scalar("SELECT COUNT(*) FROM price_daily WHERE series='yahoo:SPY'") == 1
    assert live.db.scalar("SELECT COUNT(*) FROM price_daily WHERE series='yahoo:TLT'") == 0
    assert M.cleanup_old_series(live) == 0  # nur einmal
    assert T.PENDING
