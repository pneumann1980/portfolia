"""0.124.2 – Marktlage visuell: Ampel, dann sofort Graph bzw. Tacho, darunter der Text (nichts aufklappen); Zoomen und
Verschieben direkt im Graphen (keine Leiste); Zeitversatz im Vergleich per Ziehen im Graphen; Tacho für beide
Angst-und-Gier-Indizes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import build_app
from app.marktlage.service import CACHE_KEY, marktlage_service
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
