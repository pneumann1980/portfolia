"""Marktlage 0.124 – Seiten aus dem Cache mit synthetischen Reihen: jede Karte zeigt Wert, Stichtag, Quelle, Zustand und
Klartext; ausgefallene Quelle lässt die Seite benutzbar; Vergleichsansicht, Infoseite, Zeile in der Übersicht."""

from __future__ import annotations

import math
import time
from datetime import date, timedelta
from html import escape

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.main import build_app
from app.marktlage import texts as T
from app.marktlage.service import CACHE_KEY, COMPARE, marktlage_service
from app.marktlage.sources import YAHOO, published_for, series_key, store_points
from app.prices.models import Bar
from app.util.timeutil import today_local

TODAY = today_local()


def _days(start: date, step: int = 1, weekdays_only: bool = False):
    d = start
    while d <= TODAY:
        if not weekdays_only or d.weekday() < 5:
            yield d
        d += timedelta(days=step)


def seed(ctx) -> None:
    rng = np.random.RandomState(11)
    db = ctx.db
    start = date(2010, 1, 4)
    bd = list(_days(start, weekdays_only=True))
    n = len(bd)

    def walk(vol: float, base: float, drift: float = 0.0002):
        return base * np.exp(np.cumsum(rng.normal(drift, vol, n)))

    fred_daily = {"DTWEXBGS": walk(0.003, 100), "DGS10": 3 + np.cumsum(rng.normal(0, 0.03, n)) * 0.2,
                  "DCOILWTICO": walk(0.02, 70), "BAA10Y": 2 + 0.5 * np.sin(np.arange(n) / 200),
                  "T10Y2Y": 0.8 * np.sin(np.arange(n) / 400), "RRPONTSYD": 300 + 200 * np.sin(np.arange(n) / 300)}
    for sid, vals in fred_daily.items():
        store_points(db, f"fred:{sid}", [(d.isoformat(), float(v)) for d, v in zip(bd, vals, strict=True)], "fred")
    weds = [d for d in _days(start) if d.weekday() == 2]
    store_points(db, "fred:WALCL", [(d.isoformat(), 7e6 + 3e3 * i) for i, d in enumerate(weds)], "fred")
    store_points(db, "fred:WDTGAL", [(d.isoformat(), 6e5 + 1e5 * math.sin(i / 20)) for i, d in enumerate(weds)],
                 "fred")
    fris = [d for d in _days(start) if d.weekday() == 4]
    store_points(db, "fred:NFCI", [(d.isoformat(), -0.3 + 0.2 * math.sin(i / 30)) for i, d in enumerate(fris)], "fred")
    months = [date(y, m, 1) for y in range(2010, TODAY.year + 1) for m in range(1, 13) if date(y, m, 1) < TODAY]
    store_points(db, "fred:M2SL", [(d.isoformat(), 9000 * 1.004 ** i) for i, d in enumerate(months)], "fred")
    store_points(db, "fred:CFNAI", [(d.isoformat(), 0.3 * math.sin(i / 7)) for i, d in enumerate(months)], "fred",
                 lambda d: published_for("CFNAI", d))
    quarters = [d for d in months if d.month in (1, 4, 7, 10)]
    store_points(db, "fred:GDP", [(d.isoformat(), 15000 * 1.01 ** i) for i, d in enumerate(quarters)], "fred",
                 lambda d: published_for("GDP", d))
    cal = list(_days(date(2018, 2, 1)))
    store_points(db, "fng:crypto", [(d.isoformat(), 50 + 40 * math.sin(i / 50)) for i, d in enumerate(cal)],
                 "alternative.me")
    store_points(db, "stable:usd", [(d.isoformat(), 1e10 * 1.001 ** i) for i, d in enumerate(cal)], "defillama")
    for sym in YAHOO:
        days = list(_days(date(2014, 9, 17))) if sym == "BTC-USD" else bd
        vals = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, len(days))))
        if sym in ("^VIX", "^VIX3M"):
            vals = 18 + 6 * np.sin(np.arange(len(days)) / 40) + (1 if sym == "^VIX3M" else 0)
        ctx.store.upsert_daily(series_key(sym), [Bar(date=d, close=float(v)) for d, v in zip(days, vals, strict=True)],
                               "yahoo", "USD")


@pytest.fixture
def client(config):
    app = build_app(config, start_scheduler=False)
    with TestClient(app) as c:
        c.get("/settings")
        c.headers["X-CSRF-Token"] = c.cookies.get("portfolia_csrf")
        yield c


def test_empty_state_without_data(client):
    r = client.get("/marktlage")
    assert r.status_code == 200 and "Noch keine Daten" in r.text and T.DISCLAIMER in r.text
    assert 'href="/marktlage"' in r.text  # Menüeintrag
    assert client.get("/marktlage/zeile").text.strip() == ""


def test_page_shows_every_card_from_cache(client):
    ctx = client.app.state.ctx
    seed(ctx)
    res = marktlage_service(ctx).refresh_cache()
    assert res["cards"] == 12
    cache = ctx.db.get_state(CACHE_KEY)
    for key, card in cache["cards"].items():
        assert card["status"] == "ok", (key, card["now"])
        assert card["now"] and card["source"] and card["stage"]["word"], key
        if key not in ("ath", "kanal"):
            assert card["date"], key
    t0 = time.monotonic()
    r = client.get("/marktlage")
    assert r.status_code == 200 and time.monotonic() - t0 < 2.0
    html = r.text
    assert T.DISCLAIMER in html and "Gesamtbild" in html and "Worauf achten" in html
    for key in ("impuls", "kurve", "netto", "m2", "stable", "cfnai", "trend", "breite", "stimmung", "kanal"):
        assert escape(T.TITLE[key], quote=False) in html
    assert html.count("Was heißt das gerade?") >= 6 and "Quelle: FRED" in html and T.CRYPTO_SOURCE in html
    assert 'data-ml-chart="mlrainbow"' in html and 'data-ml-chart="ml"' in html and "/static/js/marktlage.js" in html
    o = cache["overall"]
    assert len(o["layers"]) == 4 and o["sentence"].endswith(".") and o["watch"]


def test_failed_source_keeps_page_usable(client):
    ctx = client.app.state.ctx
    seed(ctx)
    ctx.db.x("DELETE FROM macro_series WHERE series='stable:usd'")
    ctx.db.set_state("marktlage.bad.fred:WALCL", "WALCL: Einheit „x“ statt „Millions of U.S. Dollars“")
    marktlage_service(ctx).refresh_cache()
    cards = ctx.db.get_state(CACHE_KEY)["cards"]
    assert cards["stable"]["status"] == "missing" and cards["netto"]["status"] == "error"
    assert cards["impuls"]["status"] == "ok"
    html = client.get("/marktlage").text
    assert "keine Daten" in html and "Reihe fehlerhaft" in html and T.TITLE["impuls"] in html


def test_compare_page_data_and_best_lag(client):
    ctx = client.app.state.ctx
    seed(ctx)
    marktlage_service(ctx).refresh_cache()
    r = client.get("/marktlage/vergleich?a=m2&b=BTC-USD")
    assert r.status_code == 200 and 'data-shift="1"' in r.text and T.COMPARE_HINT in r.text
    data = client.get("/marktlage/vergleich/daten.json").json()
    assert [s["key"] for s in data["series"]] == [k for k, *_ in COMPARE]
    assert all(s["data"] for s in data["series"])
    lag = client.get("/marktlage/vergleich/versatz?a=m2&b=^NDX").json()
    assert lag["total"] is not None and "stable" in lag
    assert client.get("/marktlage/vergleich/versatz?a=x&b=m2").status_code == 400


def test_help_positions_line_and_refresh(client):
    ctx = client.app.state.ctx
    r = client.get("/marktlage/hilfe")
    assert r.status_code == 200 and "Raoul Pal" in r.text and T.HELP["kanal"][:40] in r.text
    seed(ctx)
    r = client.post("/marktlage/aktualisieren", follow_redirects=False)  # ohne Planer: Cache sofort berechnen
    assert r.status_code == 303 and ctx.db.get_state(CACHE_KEY)
    line = client.get("/marktlage/zeile").text
    assert "Marktlage:" in line and 'href="/marktlage"' in line
    pos = client.get("/marktlage/positionen")
    assert pos.status_code == 200 and T.POSITIONS_INTRO in pos.text
    r = client.post("/marktlage/einstellungen", data={"cboe_backfill": "1"}, follow_redirects=False)
    assert r.status_code == 303 and ctx.settings.get("marktlage.cboe_backfill") is True


def test_jobs_skip_in_demo_mode(client):
    from app.marktlage import module as M

    ctx = client.app.state.ctx
    for job in (M.job_fred, M.job_cboe, M.job_daily, M.job_initial):
        assert "skipped" in job(ctx)
