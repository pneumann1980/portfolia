"""Freistellungsauftrag und Verkaufsvorschau (0.126.0): rechnet mit dem Regelwerk, bucht nichts."""

import os
import shutil
import time
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import build_app
from app.tax import preview as PV
from app.tax.service import tax_service
from app.util.timeutil import today_local

SAMPLE = Path(__file__).resolve().parent.parent / "examples" / "beispiel-import.zip"
KAPEST_SOLI = Decimal("0.25") * Decimal("1.055")


@pytest.fixture
def client(config):
    dst = config.import_dir / "beispiel.zip"
    shutil.copy(SAMPLE, dst)
    old = time.time() - 3600
    os.utime(dst, (old, old))
    app = build_app(config, start_scheduler=False)
    with TestClient(app) as c:
        r = c.get("/settings")
        token = c.cookies.get("portfolia_csrf")
        assert r.status_code == 200 and token
        assert c.post("/actions/import/check", headers={"X-CSRF-Token": token}).status_code == 200
        c.headers["X-CSRF-Token"] = token
        yield c


def _close(a, b, tol="0.01"):
    return abs(Decimal(a) - Decimal(b)) <= Decimal(tol)


def test_fsa_amount_defaults_and_caps():
    class S(dict):
        def get(self, k, d=None):
            return super().get(k, d)

    assert PV.fsa_amount(S(), Decimal(2000)) == (Decimal(2000), False)
    assert PV.fsa_amount(S({"tax.freistellungsauftrag": "801"}), Decimal(2000)) == (Decimal(801), False)
    assert PV.fsa_amount(S({"tax.freistellungsauftrag": "2500"}), Decimal(2000)) == (Decimal(2000), True)
    assert PV.fsa_amount(S({"tax.freistellungsauftrag": "-5"}), Decimal(1000)) == (Decimal(0), False)


def test_crypto_taxable_matches_rulepack_rule():
    fg = Decimal(1000)
    assert PV.crypto_taxable(Decimal("999.99"), fg, "freigrenze", Decimal(0)) == 0
    assert PV.crypto_taxable(Decimal(1000), fg, "freigrenze", Decimal(0)) == 1000  # Freigrenze: alles
    assert PV.crypto_taxable(Decimal(1500), fg, "freibetrag", Decimal(0)) == 500
    assert PV.crypto_taxable(Decimal(1500), fg, "freigrenze", Decimal(400)) == 1100
    assert PV.crypto_taxable(Decimal(-50), fg, "freigrenze", Decimal(0)) == 0


def test_security_preview_share_fund_and_fsa(client):
    ctx = client.app.state.ctx
    svc = tax_service(ctx)
    pack = svc.pack()
    year = today_local().year
    st = PV.capital_status(pack, svc.compute(year)[2], ctx.settings)
    assert st is not None and st["fsa"] == st["pb_total"] and not st["fsa_set"]
    assert st["used"] + st["left"] == st["fsa"] and st["meter"].limit == st["fsa"]

    # Aktie im Inlandsdepot: Steuer = (Gewinn − übriger FSA) × 25 % × 1,055, nichts gebucht
    n_tx = len(ctx.portfolio().txs)
    pv = PV.sale_preview(ctx, "WKN:716460", Decimal(10), Decimal(500), None, None)
    assert pv["kind"] == "security" and pv["tax_kind"] == "domestic" and pv["type"] == "share"
    assert pv["qty"] == 10 and not pv["capped"] and _close(pv["proceeds"], 5000)
    assert _close(pv["gain"], sum(r["gain"] for r in pv["rows"]))
    assert pv["gain"] == pv["proceeds"] - sum(r["cost"] for r in pv["rows"])
    expected = max(Decimal(0), pv["gain"] - pv["allowance_before"]) * KAPEST_SOLI
    assert _close(pv["tax"], expected)
    assert pv["allowance_after"] == max(Decimal(0), pv["allowance_before"] - pv["gain"])
    assert len(ctx.portfolio().txs) == n_tx

    # Fonds: Vorabpauschalen abgezogen, Teilfreistellung 30 % (Aktien-ETF)
    fd = PV.sale_preview(ctx, "WKN:A0RPWH", Decimal(0), Decimal(200), None, None)
    assert fd["type"] == "etf_equity" and fd["teilfreistellung"] == Decimal("0.3") and fd["qty"] == fd["held"]
    assert _close(fd["gain"], fd["proceeds"] - sum(r["cost"] for r in fd["rows"]) - fd["vp"])
    assert _close(fd["taxable_gain"], fd["gain"] * Decimal("0.7"))
    assert _close(fd["tax"], max(Decimal(0), fd["taxable_gain"] - fd["allowance_before"]) * KAPEST_SOLI)

    # eingetragener Freistellungsauftrag verringert den Rest, Kirchensteuer 9 % erhöht die Steuer nicht linear
    ctx.settings.set("tax.freistellungsauftrag", "100")
    low = PV.sale_preview(ctx, "WKN:716460", Decimal(10), Decimal(500), None, None)
    assert low["allowance_before"] <= 100 and low["tax"] >= pv["tax"]
    svc.save_options(pack, year, {"church_tax": "9"})
    ki = PV.sale_preview(ctx, "WKN:716460", Decimal(10), Decimal(500), None, None)
    taxable = max(Decimal(0), ki["gain"] - ki["allowance_before"])
    est = taxable / (4 + Decimal("0.09"))  # KapESt bei Kirchensteuer: e / (4 + k)
    assert _close(ki["tax"], est * (1 + Decimal("0.055") + Decimal("0.09")))


def test_crypto_preview_holding_period_and_freigrenze(client):
    ctx = client.app.state.ctx
    # hoher Kurs: jeder Teil in der Haltefrist wird steuerpflichtig, steuerfreie Teile bleiben frei
    pv = PV.sale_preview(ctx, "ETH", Decimal(0), Decimal(100000), None, Decimal(40))
    assert pv["kind"] == "crypto" and pv["per_account"] and pv["account"] == "Börse X"
    tax_rows = [r for r in pv["rows"] if r["taxable"]]
    free_rows = [r for r in pv["rows"] if not r["taxable"]]
    assert _close(pv["taxable_gain"], sum(r["gain"] for r in tax_rows))
    assert _close(pv["free_gain"], sum(r["gain"] for r in free_rows))
    assert pv["year_net_after"] == pv["year_net_before"] + pv["taxable_gain"]
    assert pv["taxable_after"] == PV.crypto_taxable(pv["year_net_after"], pv["freigrenze"], pv["fg_mode"], pv["lcf"])
    assert _close(pv["tax"], pv["delta_taxable"] * Decimal("0.4"))
    for r in free_rows:
        assert r["free_from"] is not None and r["free_from"] <= today_local()
    # ohne Grenzsteuersatz keine Steuersumme; unbekannter Kurs → Hinweis statt Fehler
    assert PV.sale_preview(ctx, "ETH", Decimal(0), Decimal(100000), None, None)["tax"] is None
    assert "Kurs" in PV.sale_preview(ctx, "MUSTER#mt1", Decimal(1), None, None, None)["error"]
    # mehr als vorhanden: gedeckelt und markiert
    big = PV.sale_preview(ctx, "ETH", Decimal(10**6), Decimal(1000), None, None)
    assert big["capped"] and big["qty"] == big["held"]


def test_pages_forms_and_csrf(client):
    ctx = client.app.state.ctx
    r = client.get("/tax")
    assert r.status_code == 200 and 'id="fsa"' in r.text and "Freistellungsauftrag" in r.text
    r = client.post("/tax/fsa", data={"amount": "2.500,00"}, follow_redirects=False)
    assert r.status_code == 303 and "saved=fsa" in r.headers["location"]
    assert ctx.settings.get("tax.freistellungsauftrag") == "2500"
    assert "über dem Sparer-Pauschbetrag" in client.get("/tax").text
    client.post("/tax/fsa", data={"amount": ""})
    assert ctx.settings.get("tax.freistellungsauftrag") is None

    page = client.get("/asset/ETH").text
    assert 'id="verkaufsvorschau"' in page and 'hx-post="/tax/preview"' in page and 'name="rate"' in page
    sec = client.get("/asset/WKN:716460").text
    assert 'id="verkaufsvorschau"' in sec and 'name="rate"' not in sec
    r = client.post("/tax/preview", data={"asset_id": "ETH", "qty": "0,5", "price": "100.000", "rate": "42"})
    assert r.status_code == 200 and "Steuer (Schätzung)" in r.text and "Verbrauchte Lots" in r.text
    svc = tax_service(ctx)
    assert svc.options(svc.pack(), today_local().year)["marginal_rate"] == "42"  # Option „Schätzung“ gemerkt
    assert 'value="42"' in client.get("/asset/ETH").text
    client.post("/tax/preview", data={"asset_id": "ETH", "rate": "70"})  # ungültig: gespeicherter Satz bleibt
    assert svc.options(svc.pack(), today_local().year)["marginal_rate"] == "42"
    client.post("/tax/preview", data={"asset_id": "ETH", "rate": ""})  # leer: entfernt
    assert svc.options(svc.pack(), today_local().year)["marginal_rate"] is None
    r = client.post("/tax/preview", data={"asset_id": "WKN:716460", "qty": "10", "price": "500"})
    assert r.status_code == 200 and "Abgeltungsteuer + Soli" in r.text
    r = client.post("/tax/preview", data={"asset_id": "gibt-es-nicht"})
    assert r.status_code == 200 and "nicht gefunden" in r.text
    del client.headers["X-CSRF-Token"]
    assert client.post("/tax/fsa", data={"amount": "1"}).status_code == 403
    assert client.post("/tax/preview", data={"asset_id": "ETH"}).status_code == 403
