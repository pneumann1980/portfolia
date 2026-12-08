"""0.124.2 – Marktlage visuell: Ampel, dann sofort Graph bzw. Tacho, darunter der Text (nichts aufklappen); Zoomen und
Verschieben direkt im Graphen (keine Leiste); Zeitversatz im Vergleich per Ziehen im Graphen; Tacho für beide
Angst-und-Gier-Indizes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import build_app
from app.marktlage.service import CACHE_KEY, CACHE_VERSION, marktlage_service
from tests.test_marktlage_web import seed

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app/static/js/marktlage.js").read_text(encoding="utf-8")


@pytest.fixture
def client(config):
    app = build_app(config, start_scheduler=False)
    with TestClient(app) as c:
        c.get("/settings")
        c.headers["X-CSRF-Token"] = c.cookies.get("portfolia_csrf")
        yield c


def _card(html: str, key: str) -> str:
    start = html.index(f'id="ml-{key}"')
    return html[start:html.index("</article>", start)]


def test_chart_comes_before_text_and_nothing_is_collapsed(client):
    ctx = client.app.state.ctx
    seed(ctx)
    marktlage_service(ctx).refresh_cache()
    html = client.get("/marktlage").text
    assert "ml-more" not in html  # kein Klappbereich mehr
    for key in ("impuls", "kurve", "netto", "m2", "stable", "cfnai", "breite"):
        card = _card(html, key)
        badge, chart, text = card.index("ml-word"), card.index("data-ml-chart"), card.index("Was heißt das gerade?")
        assert badge < chart < text, key
        assert "Wenn es steigt …" in card and "Wenn es fällt …" in card and "<details" not in card, key
    for key in ("trend", "kanal", "ath", "korrelation"):
        card = _card(html, key)
        assert card.index("data-ml-chart") < card.index('class="ml-rows"'), key


def test_gauges_for_both_fear_and_greed_indices(client):
    ctx = client.app.state.ctx
    seed(ctx)
    marktlage_service(ctx).refresh_cache()
    mood = ctx.db.get_state(CACHE_KEY)["cards"]["stimmung"]
    gauges = {g["title"]: g for g in mood["gauges"]}
    assert set(gauges) == {"Krypto", "Aktien"}
    for g in gauges.values():
        assert 0 <= g["value"] <= 100 and g["word"] and [z[0] for z in g["zones"]] == [25, 45, 55, 75, 100]
        assert [t["label"] for t in g["then"]] == ["vor 1 Woche", "vor 1 Monat", "vor 1 Jahr"]
    card = _card(client.get("/marktlage").text, "stimmung")
    assert card.count('data-ml-chart="mlgauge"') == 2 and "vor 1 Monat:" in card
    assert card.index("mlgauge") < card.index('data-ml-chart="ml"') < card.index('class="ml-rows"')


def test_zoom_and_pan_inside_the_chart_without_slider():
    assert 'type: "slider"' not in JS
    assert re.search(r'type: "inside".*moveOnMouseMove: true', JS)
    assert "IntersectionObserver" in JS  # erst zeichnen, wenn sichtbar
    css = (ROOT / "app/static/css/app.css").read_text(encoding="utf-8")
    assert ".ml-chart { margin-top: var(--sp-2); touch-action: pan-y; }" in css


def test_compare_shift_by_dragging_in_the_chart(client):
    html = client.get("/marktlage/vergleich").text
    assert 'type="range"' not in html and 'data-shift="-1"' in html and 'data-shift="0"' in html
    assert "im Graphen mit Finger oder Maus nach links oder rechts ziehen" in html
    assert 'zr.on("mousedown"' in JS and "convertFromPixel" in JS and "Math.round((t - drag.t0) / WEEK)" in JS


def test_old_cache_version_is_recomputed_with_gauges(client):
    """0.124.3: Cache aus 0.124.1 (ohne Tachos) wird beim ersten Aufruf neu berechnet, nicht weiter angezeigt."""
    ctx = client.app.state.ctx
    seed(ctx)
    svc = marktlage_service(ctx)
    svc.refresh_cache()
    old = ctx.db.get_state(CACHE_KEY)
    old["version"] = 1
    old["cards"]["stimmung"].pop("gauges", None)
    ctx.db.set_state(CACHE_KEY, old)
    html = client.get("/marktlage").text
    assert 'data-ml-chart="mlgauge"' in html and ctx.db.get_state(CACHE_KEY)["version"] == CACHE_VERSION


def test_range_buttons_grouped():
    """0.124.3: Zeitraum-Knöpfe als feste Gruppe – „Max“ bricht nicht allein in die nächste Zeile."""
    root = Path(__file__).resolve().parent.parent
    for tpl in ("marktlage.html", "marktlage_vergleich.html"):
        assert '<span class="ml-range-btns">' in (root / "app/templates" / tpl).read_text(encoding="utf-8")
    assert ".ml-range-btns { display: grid; grid-template-columns: repeat(5, auto);" in (
        root / "app/static/css/app.css").read_text(encoding="utf-8")


def test_order_now_then_why_then_long_term(client):
    """0.124.4: Gesamtbild → Jetzt am Markt (Stimmung zuerst) → Positionen → Ursachenkette → Langfristig."""
    seed(client.app.state.ctx)
    marktlage_service(client.app.state.ctx).refresh_cache()
    html = client.get("/marktlage").text
    marks = ["Gesamtbild", "Jetzt am Markt", 'id="ml-stimmung"', 'id="ml-trend"', 'id="ml-positionen"',
             "Was dahinter steckt", 'id="ml-impuls"', 'id="ml-netto"', 'id="ml-cfnai"', "Langfristig",
             'id="ml-kanal"', 'id="ml-korrelation"', 'id="quellen"']
    pos = [html.index(m) for m in marks]
    assert pos == sorted(pos)
    for key in ("impuls", "kurve", "netto", "m2", "stable", "cfnai", "trend", "ath", "breite", "stimmung", "kanal",
                "korrelation"):
        assert html.count(f'id="ml-{key}"') == 1, key  # jede Karte genau einmal


# ---- 0.124.5: Aktualität ------------------------------------------------------------------------------------------

def test_complete_bars_drop_unfinished_days():
    from datetime import UTC, date, datetime

    from app.marktlage.sources import complete_bars
    from app.prices.models import Bar

    bars = [Bar(date=date(2026, 12, d), close=1.0) for d in (4, 7, 8)]
    during = datetime(2026, 12, 8, 16, 0, tzinfo=UTC)  # 11:00 New York: 08.12. läuft noch
    assert [b.date.day for b in complete_bars("^GSPC", bars, during)] == [4, 7]
    after = datetime(2026, 12, 8, 22, 45, tzinfo=UTC)  # 17:45 New York: 08.12. abgeschlossen
    assert [b.date.day for b in complete_bars("^GSPC", bars, after)] == [4, 7, 8]
    night = datetime(2026, 12, 8, 1, 30, tzinfo=UTC)  # 02:30 Berlin: Montag 07.12. fertig
    assert [b.date.day for b in complete_bars("^GSPC", bars, night)] == [4, 7]
    assert [b.date.day for b in complete_bars("BTC-USD", bars, after)] == [4, 7]  # UTC-Tag 08.12. noch offen


def test_evening_job_registered_and_skips_demo(client):
    from app.marktlage import module as M

    assert "skipped" in M.job_evening(client.app.state.ctx)
    seen: dict[str, object] = {}

    class FakeScheduler:
        def register(self, name, fn, trigger, executor=None):
            seen[name] = trigger

    M._register_jobs(FakeScheduler())  # type: ignore[arg-type]
    trig = str(seen["marktlage_evening"])
    assert "mon-fri" in trig and "hour='23'" in trig and "minute='45'" in trig


def test_stale_market_data_flagged_after_four_days():
    from datetime import date

    from app.marktlage.service import stale

    tue = date(2026, 12, 8)
    assert not stale(date(2026, 12, 4), "t", tue)  # Freitag → Dienstag (Montag Feiertag möglich)
    assert stale(date(2026, 12, 3), "t", tue)
    assert not stale(date(2026, 12, 3), "d", tue)  # FRED-Tagesreihen behalten die großzügigere Regel


def test_layers_label_beside_badge(client):
    seed(client.app.state.ctx)
    marktlage_service(client.app.state.ctx).refresh_cache()
    html = client.get("/marktlage").text
    li = re.search(r'<li class="ml-layer">(.*?)</li>', html).group(1)
    assert li.index("ml-layer-name") < li.index("badge")
    assert "Stand " in html and 'data-ml-chart="mlgauge"' in html
