"""Portfolio-UX: Top-Bewegungen (% | €), Treemap (Farbe, „Sonstige“), Positionsdetail, Schnellkauf/-verkauf über die
normale Buchungserfassung, Watchlist (Einträge, Reihenfolge, Marktdaten über die gemeinsame Ablage, Position erstellen).

Demo-Modus: Kurse aus dem Demo-Anbieter, keine Netzabrufe.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import build_app
from app.util.timeutil import today_local

SAMPLE = Path(__file__).resolve().parent.parent / "examples" / "beispiel-import.zip"


@pytest.fixture
def client(config):
    dst = config.import_dir / "beispiel.zip"
    shutil.copy(SAMPLE, dst)
    old = time.time() - 3600
    os.utime(dst, (old, old))
    with TestClient(build_app(config, start_scheduler=False)) as c:
        c.token = c.get("/settings") and c.cookies.get("portfolia_csrf")
        r = c.post("/actions/import/check", headers={"X-CSRF-Token": c.token})
        assert r.status_code == 200
        from app.jobs import tasks

        ctx = c.app.state.ctx
        tasks.refresh_prices(ctx, force=True)
        tasks.backfill(ctx)
        yield c


def post(c, url, data=None, **kw):
    return c.post(url, data={**(data or {}), "csrf_token": c.token}, follow_redirects=False, **kw)


def ctx(c):
    return c.app.state.ctx


# -- Top-Bewegungen, Treemap, Detail ------------------------------------------------------------------------

def test_top_movers_percent_and_absolute(client):
    html = client.get("/").text
    assert 'data-movers-toggle' in html and 'data-movers="pct"' in html and 'data-movers="eur" hidden' in html
    val = ctx(client).valuation()
    movers = [p for p in val.positions if p.day_change is not None and not p.asset.is_fiat and p.value > 0]
    by_eur = sorted([p for p in movers if p.day_change > 0], key=lambda p: -p.day_change)
    eur_block = html.split('data-movers="eur"', 1)[1].split("</section>", 1)[0]
    if by_eur:  # absolute Sortierung: größte Wertänderung zuerst, beide Werte sichtbar
        first = eur_block.split('class="title">', 1)[1].split("<", 1)[0]
        assert first == by_eur[0].asset.name
        assert "%" in eur_block and "€" in eur_block


def test_treemap_color_modes_and_small_positions(client):
    day = client.get("/api/treemap").json()
    assert day["metric"] == "day" and day["data"]
    total = client.get("/api/treemap?color=total").json()
    assert total["metric"] == "total" and total["scale"] == 50
    c = ctx(client)
    c.settings.set("allocation.other_threshold_pct", 30.0)
    grouped = client.get("/api/treemap").json()
    others = [n for g in grouped["data"] for n in g["children"] if n.get("other")]
    assert others and all(n["members"] for n in others)
    full = client.get("/api/treemap?expand=all").json()
    assert not [n for g in full["data"] for n in g["children"] if n.get("other")]
    html = client.get("/").text
    assert 'data-mode="treemap"' in html and "data-tm-color" in html


def test_treemap_split_threshold_per_segment_and_toggle(client):
    """0.124.6: „Getrennt“ – je Segment eine Treemap; „Sonstige“ nach Anteil am Segment, Gewicht am Segment dabei."""
    joint = client.get("/api/treemap").json()
    assert joint["split"] is False
    full = client.get("/api/treemap?expand=all&split=1").json()
    assert full["split"] is True and len(full["data"]) >= 2
    for g in full["data"]:
        assert abs(sum(n["seg_weight"] for n in g["children"]) - 100) < 0.01
        assert all(0 < n["seg_weight"] <= 100 and n["weight"] <= n["seg_weight"] + 1e-9 for n in g["children"])
    # Schwelle zwischen Depot- und Segmentanteil einer Position: gemeinsam „Sonstige“, getrennt einzeln
    pick = next(n for g in full["data"] for n in g["children"] if n["seg_weight"] - n["weight"] > 2)
    c = ctx(client)
    c.settings.set("allocation.other_threshold_pct", (pick["weight"] + pick["seg_weight"]) / 2)
    names = lambda d: {n["name"] for g in d["data"] for n in g["children"]}  # noqa: E731
    assert pick["name"] not in names(client.get("/api/treemap").json())
    assert pick["name"] in names(client.get("/api/treemap?split=1").json())
    html = client.get("/").text
    assert "data-tm-split" in html and 'data-split="1"' in html and "data-tm-controls" in html
    # 0.124.7: kurze Farb-Beschriftung, damit beide Leisten mobil in eine Zeile passen
    assert '#i-clock"/></svg>24h</button>' in html and '#i-sigma"/></svg>Gesamt</button>' in html
    assert "Farbe: 24h<" not in html
    # 0.124.8: Gemeinsam/Getrennt als Kachel-Icons, Name bleibt für Screenreader und Tooltip
    assert '#i-tm-joint' in html and '#i-tm-split' in html and 'id="i-tm-split"' in html
    assert 'aria-label="Gemeinsam"' in html and 'aria-label="Getrennt"' in html
    js = client.get("/static/js/charts.js").text
    assert '"color", "split"' in js and "tmBaseHeight" in js


def test_icons_menu_and_toggles(client):
    """0.124.8: eigene Menü-Icons (Konten, Watchlist) und Icon-Umschalter; Namen bleiben für Screenreader/Tooltip."""
    html = client.get("/").text
    for sym in ("wallet", "star", "sunburst", "donut", "line", "candles", "table", "sparkle", "doc", "stack"):
        assert f'id="i-{sym}"' in html
    assert 'href="/accounts"' in html and "#i-wallet" in html and "#i-star" in html
    for name in ("Sunburst", "Donut", "Treemap"):
        assert f'aria-label="{name}"' in html
    pos = client.get("/positions").text
    assert "#i-table" in pos and '<span class="t">Tabelle</span></a>' in pos and 'aria-label="Tabelle"' in pos
    det = client.get("/asset/BTC").text
    assert 'aria-label="Linie"' in det and 'aria-label="Kerzen"' in det and "#i-candles" in det


def test_asset_detail_ranges_and_quick_buttons(client):
    html = client.get("/asset/BTC").text
    for r in ("1T", "7T", "1M", "3M", "1J", "MAX"):
        assert f'data-range="{r}"' in html
    assert "/journal/quick?asset=BTC&amp;side=buy" in html and "/journal/quick?asset=BTC&amp;side=sell" in html
    assert "Investiert" in html
    assert client.get("/api/asset/BTC/chart?range=7T").status_code == 200
    pos = client.get("/positions").text
    assert "qt-buy" in pos and "qt-sell" in pos


# -- Schnellkauf/-verkauf -----------------------------------------------------------------------------------

def test_quick_buy_uses_market_price_and_normal_journal(client):
    r = client.get("/journal/quick?asset=BTC&side=buy", headers={"HX-Request": "true"})
    assert r.status_code == 200 and 'name="qty"' in r.text and "Börse X" in r.text  # Konto mit Bestand vorbelegt
    d = (today_local() - timedelta(days=3)).isoformat()
    r = post(client, "/journal/quick", {"asset": "BTC", "kind": "buy", "qty": "0,01", "date": d, "time": "10:00",
                                        "account": "Börse X"})
    assert r.status_code == 303, r.text
    row = ctx(client).db.q1("SELECT * FROM journal_tx WHERE status='active' ORDER BY id DESC LIMIT 1")
    assert row["type"] == "buy" and row["to_asset"] == "BTC" and row["source"] == "manual"
    assert "Schlusskurs" in (row["value_source"] or "") or "Kurs" in (row["value_source"] or "")
    close = ctx(client).store.close_on_or_before(ctx(client).prices.series_for(ctx(client).portfolio().asset("BTC")),
                                                 today_local() - timedelta(days=3))
    assert float(row["value_eur"]) == pytest.approx(round(close["close"] * 0.01, 2), abs=0.01)
    form = json.loads(row["form_json"])
    assert form["price_source"] == "market"


def test_quick_sell_same_validation_as_manual_entry(client):
    r = post(client, "/journal/quick", {"asset": "BTC", "kind": "sell", "qty": "", "date": today_local().isoformat(),
                                        "account": "Börse X"}, headers={"HX-Request": "true"})
    assert r.status_code == 400 and "Stückzahl" in r.text
    r = post(client, "/journal/quick", {"asset": "BTC", "kind": "sell", "qty": "0.001", "price": "50000",
                                        "date": today_local().isoformat(), "account": "Börse X", "fee": "1,5"})
    assert r.status_code == 303
    row = ctx(client).db.q1("SELECT * FROM journal_tx WHERE status='active' ORDER BY id DESC LIMIT 1")
    assert row["type"] == "sell" and float(row["value_eur"]) == 50.0 and float(row["fee_qty"]) == 1.5


# -- Watchlist ----------------------------------------------------------------------------------------------

def test_watchlist_add_order_remove_and_market_data(client):
    page = client.get("/watchlist")
    assert page.status_code == 200 and "Noch keine Einträge" in page.text
    assert post(client, "/watchlist/add", {"kind": "crypto", "value": "https://www.coingecko.com/de/munze/kaspa"}
                ).status_code == 303
    assert post(client, "/watchlist/add", {"kind": "security", "value": "sap.de"}).status_code == 303
    assert post(client, "/watchlist/add", {"kind": "asset", "value": "SOL"}).status_code == 303
    r = post(client, "/watchlist/add", {"kind": "crypto", "value": "kaspa"})
    assert r.status_code == 400 and "Bereits in der Watchlist" in r.text
    r = post(client, "/watchlist/add", {"kind": "security", "value": "../etc"})
    assert r.status_code == 400 and "Ungültiges Yahoo-Symbol" in r.text
    items = ctx(client).db.q("SELECT id, quote_source, quote_id, asset_id FROM watchlist_item ORDER BY position")
    assert [(r["quote_source"], r["quote_id"]) for r in items] == [("coingecko", "kaspa"), ("yahoo", "SAP.DE"),
                                                                   ("coingecko", "solana")]
    assert items[0]["asset_id"] == "KAS" and items[2]["asset_id"] == "SOL"  # Bezug zum Portfolio-Asset
    html = client.get("/watchlist").text
    assert html.count("<polyline") == 3  # Sparkline je Eintrag (Demo-Historie)
    assert "im Portfolio" in html
    snap_rows = re.findall(r'id="wl-(\d+)"', html)
    assert len(snap_rows) == 3
    post(client, f"/watchlist/item/{items[2]['id']}/move", {"dir": "up"})
    order = [r["quote_id"] for r in ctx(client).db.q("SELECT quote_id FROM watchlist_item ORDER BY position")]
    assert order == ["kaspa", "solana", "SAP.DE"]
    sorted_html = client.get("/watchlist?sort=name").text
    assert "↑" not in sorted_html  # Verschieben nur in eigener Reihenfolge
    post(client, f"/watchlist/item/{items[1]['id']}/remove")
    assert ctx(client).db.scalar("SELECT COUNT(*) FROM watchlist_item") == 2


def test_watchlist_detail_chart_and_create_position(client):
    post(client, "/watchlist/add", {"kind": "crypto", "value": "dogecoin"})
    it = ctx(client).db.q1("SELECT id FROM watchlist_item WHERE quote_id='dogecoin'")
    r = client.get(f"/watchlist/item/{it['id']}")
    assert r.status_code == 200 and "Position erstellen" in r.text
    ch = client.get(f"/api/watchlist/{it['id']}/chart?range=1M").json()
    assert ch["points"] and ch["source"].endswith("cg:dogecoin")
    r = post(client, f"/watchlist/item/{it['id']}/position")
    assert r.status_code == 303 and r.headers["location"].startswith("/journal/quick?asset=")
    aid = ctx(client).db.scalar("SELECT asset_id FROM watchlist_item WHERE id=?", (it["id"],))
    asset = ctx(client).db.q1("SELECT * FROM journal_asset WHERE asset_id=?", (aid,))
    assert asset is not None and asset["quote_source"] == "coingecko" and asset["quote_id"] == "dogecoin"
    # keine Buchung ohne ausdrückliches Speichern
    assert not ctx(client).db.scalar("SELECT COUNT(*) FROM journal_tx WHERE to_asset=?", (aid,))


def test_watchlist_quotes_bundled_with_regular_price_update(client):
    """Watchlist-Coins laufen im gebündelten CoinGecko-Abruf mit (kein Zusatzaufruf)."""
    post(client, "/watchlist/add", {"kind": "crypto", "value": "dogecoin"})
    assert ctx(client).prices.watch_ids("coingecko") == ["dogecoin"]
    from app.jobs import tasks

    tasks.refresh_prices(ctx(client), force=True, which="crypto")
    assert ctx(client).store.latest("demo:cg:dogecoin") is not None


def test_watchlist_index_symbols_like_sp500(client):
    """Indizes (^GSPC = S&P 500), Devisen (EURUSD=X) – auch bei vorausgewählter Art „Krypto“ als Yahoo-Symbol."""
    assert post(client, "/watchlist/add", {"kind": "security", "value": "^GSPC"}).status_code == 303
    assert post(client, "/watchlist/add", {"kind": "crypto", "value": "^gdaxi"}).status_code == 303
    assert post(client, "/watchlist/add", {"kind": "crypto", "value": "EURUSD=X"}).status_code == 303
    rows = ctx(client).db.q("SELECT quote_source, quote_id, asset_class FROM watchlist_item ORDER BY position")
    assert [(r["quote_source"], r["quote_id"]) for r in rows] == [("yahoo", "^GSPC"), ("yahoo", "^GDAXI"),
                                                                  ("yahoo", "EURUSD=X")]
    for bad in ("^", "^^GSPC", "GS^PC", "^GSPC/../x"):
        r = post(client, "/watchlist/add", {"kind": "security", "value": bad})
        assert r.status_code == 400 and "Ungültiges Yahoo-Symbol" in r.text, bad
    it = ctx(client).db.q1("SELECT id FROM watchlist_item WHERE quote_id='^GSPC'")
    html = client.get(f"/watchlist/item/{it['id']}").text
    assert "Index" in html and "Position erstellen" not in html  # nur beobachten, nicht kaufbar
    assert "Pkt." in html or "–" in html  # Stand in Punkten, nie als Euro-Preis
    row = client.get("/watchlist").text.split(f'id="wl-{it["id"]}"')[1].split("</tr>")[0]
    assert ">Position erstellen<" not in row
    r = post(client, f"/watchlist/item/{it['id']}/position")
    assert r.status_code == 400 and "Index" in r.text


def test_web_app_manifest_for_home_screen(client):
    """Als Web-App vom Home-Bildschirm (standalone, ohne Browserleisten) – Manifest und Icons sind erreichbar."""
    html = client.get("/").text
    assert 'rel="manifest" href="/static/manifest.webmanifest"' in html and "apple-touch-icon" in html
    r = client.get("/static/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m["display"] == "standalone" and m["start_url"] == "/"
    sizes = {i["sizes"] for i in m["icons"]}
    assert {"192x192", "512x512"} <= sizes
    for i in m["icons"]:
        assert client.get(i["src"]).status_code == 200
    assert client.get("/static/img/apple-touch-icon.png").status_code == 200


def test_asset_detail_links_analysis_only_for_exact_us_symbols(client):
    assert "/discovery/t/" not in client.get("/asset/WKN:716460").text  # SAP.DE: anderer Börsenplatz
    assert 'href="/discovery/t/AAPL"' in client.get("/asset/WKN:865985").text


def test_dashboard_tile_shows_watched_movers(client):
    assert 'id="beobachtet-kachel"' not in client.get("/").text  # ohne beobachtete Titel keine Kachel
    post(client, "/watchlist/add", {"kind": "crypto", "value": "dogecoin"})
    post(client, "/watchlist/add", {"kind": "security", "value": "sap.de"})
    second = post(client, "/watchlist/lists", {"name": "Zwei"}).headers["location"].split("list=")[1]
    post(client, "/watchlist/add", {"kind": "crypto", "value": "dogecoin", "list": second})  # zählt nur einmal
    tile = client.get("/").text.split('id="beobachtet-kachel"')[1].split("</section>")[0]
    assert 'Watchlist <span class="badge">2</span>' in tile and 'href="/watchlist"' in tile
    assert tile.count('class="list-item"') <= 2 and "/watchlist/item/" in tile
    mv = ctx(client).db.scalar("SELECT COUNT(*) FROM watchlist_item")
    assert mv == 3


def test_single_title_shows_sec_block_only_for_us_symbols(client):
    us = client.get("/asset/WKN:865985").text  # AAPL: US-Symbol, noch nicht abgeglichen
    assert 'id="sec-kennzahlen"' in us and "noch keine SEC-Daten" in us
    assert 'id="sec-kennzahlen"' not in client.get("/asset/WKN:716460").text   # SAP.DE
    assert 'id="sec-kennzahlen"' not in client.get("/asset/WKN:A0RPWH").text   # EUNL.DE (ETF)
    assert 'id="sec-kennzahlen"' in client.get("/panel/asset/WKN:865985").text  # auch in der Seitenleiste
