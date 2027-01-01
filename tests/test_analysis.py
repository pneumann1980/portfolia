"""0.125: Risiko-Kennzahlen, Cashflow, Entwicklungsszenario (Performance) und risikofreier Zins (€STR der EZB).

Rechnungen an synthetischen Reihen mit bekannter Lösung; Seite und API im Demo-Modus (keine Netzabrufe).
"""

from __future__ import annotations

import math
import os
import shutil
import time
from datetime import date, timedelta
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.analytics import periods as P
from app.analytics import risk as R
from app.analytics import riskfree as RF
from app.analytics.history import History
from app.main import build_app

SAMPLE = Path(__file__).resolve().parent.parent / "examples" / "beispiel-import.zip"


def _hist(a_vals: np.ndarray, b_vals: np.ndarray, b_in: np.ndarray, start: date = date(2024, 1, 1),
          a_in: np.ndarray | None = None) -> History:
    n = len(a_vals)
    z = np.zeros(n)
    av = np.vstack([a_vals, b_vals])
    ain = np.vstack([z if a_in is None else a_in, b_in])
    aout = np.vstack([z, z])
    return History(start=start, dates=[start + timedelta(days=i) for i in range(n)], value=av.sum(axis=0),
                   inflow=ain.sum(axis=0), outflow=z.copy(), invested=np.cumsum(ain.sum(axis=0)), income=z.copy(),
                   fees=z.copy(),
                   asset_ids=["A", "B"], asset_qty=np.ones((2, n)), asset_price=av.copy(), asset_value=av,
                   asset_in=ain, asset_out=aout)


def _walk(n: int, sd: float, seed: int, v0: float) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return v0 * np.cumprod(1.0 + np.concatenate([[0.0], rng.normal(0.0003, sd, n - 1)]))


def test_volatility_sharpe_and_contributions_sum_to_one():
    n = 400
    h = _hist(_walk(n, 0.01, 1, 6000.0), _walk(n, 0.03, 2, 4000.0), np.zeros(n))
    s = P.total_series(h)
    a, b, inc = P.bounds(h, "MAX")
    m = P.metrics(h, s, a, b, inc)
    rates = np.full(h.n, 2.0)  # 2 % p. a.
    out = R.risk(h, s, a, b, inc, m["ttwror_pa"], rates, None, {"A": "Alpha", "B": "Beta"}, {"available": True})
    r = np.diff(h.value) / h.value[:-1]
    assert out["enough"] and out["days"] == n - 1
    assert out["vol"] == pytest.approx(float(np.std(r, ddof=1)) * math.sqrt(365), rel=1e-9)
    assert out["rf_pa"] == pytest.approx(0.02, abs=1e-6)
    assert out["sharpe"] == pytest.approx((m["ttwror_pa"] - out["rf_pa"]) / out["vol"], rel=1e-9)
    assert out["sortino"] is not None and out["downside"] > 0
    shares = {x["id"]: x["share"] for x in out["items"]}
    assert sum(shares.values()) + out["residual"] == pytest.approx(1.0, abs=1e-9)
    assert abs(out["residual"]) < 0.01  # ohne Flüsse: Zerlegung bis auf Rundung vollständig
    assert shares["B"] > shares["A"]  # kleinere, aber dreimal so volatile Position trägt mehr Risiko
    assert next(x for x in out["items"] if x["id"] == "B")["weight"] < 0.5
    assert out["div_ratio"] is not None and 0 < out["div_ratio"] < 1


def test_booking_jump_excluded_from_risk_but_reported():
    n = 200
    a = _walk(n, 0.01, 3, 10000.0)
    bv = np.zeros(n)
    b_in = np.zeros(n)
    b_in[100] = 1000.0  # Kauf zu 1.000 € …
    bv[100:] = 5000.0 * np.cumprod(np.concatenate([[1.0], np.full(n - 101, 1.0005)]))  # … am selben Tag 5.000 € wert
    h = _hist(a, bv, b_in)
    s = P.total_series(h)
    lo, hi, inc = P.bounds(h, "MAX")
    out = R.risk(h, s, lo, hi, inc, None, np.zeros(h.n), None, {"B": "Beta"}, {"available": False})
    assert [(j["name"], j["date"]) for j in out["jumps"]] == [("Beta", h.dates[100])]
    assert out["jumps"][0]["ret"] == pytest.approx(4.0)
    assert out["skipped_jumps"] == 1 and out["days"] == n - 2
    assert out["best"]["ret"] < 0.1  # der Scheinsprung (+40 % im Depot) ist nicht der „beste Tag“
    assert out["sharpe"] is None  # unter einem Jahr keine Sharpe-Kennzahl


def test_too_short_period_and_tiny_base_days():
    n = 20
    h = _hist(_walk(n, 0.01, 4, 1000.0), np.zeros(n), np.zeros(n))
    s = P.total_series(h)
    out = R.risk(h, s, *P.bounds(h, "MAX"), None, np.zeros(h.n), None, {}, {})
    assert not out["enough"] and "vol" not in out
    # Aufbauphase: 50 Tage mit 10 €, danach 10.000 € – die Kleinsttage zählen nicht
    n = 150
    a = np.concatenate([np.full(50, 10.0), _walk(100, 0.01, 5, 10000.0)])
    a_in = np.zeros(n)
    a_in[50] = a[50] - a[49]
    h = _hist(a, np.zeros(n), np.zeros(n), a_in=a_in)
    s = P.total_series(h)
    out = R.risk(h, s, *P.bounds(h, "MAX"), None, np.zeros(h.n), None, {}, {})
    assert out["skipped_small"] == 49 and out["days"] == 100 and not out["jumps"]


def test_cashflow_buckets_quota_and_plan_monthly():
    n = 70
    start = date(2024, 1, 1)
    z = np.zeros(n)
    inflow = z.copy()
    inflow[5], inflow[40] = 1000.0, 500.0  # Januar, Februar
    h = History(start=start, dates=[start + timedelta(days=i) for i in range(n)], value=np.full(n, 1.0),
                inflow=inflow, outflow=np.where(np.arange(n) == 45, 200.0, 0.0), invested=z, income=z + 1.0,
                fees=z, asset_ids=[], asset_qty=np.zeros((0, n)), asset_price=np.zeros((0, n)),
                asset_value=np.zeros((0, n)), asset_in=np.zeros((0, n)), asset_out=np.zeros((0, n)))
    cf = R.cashflow(h, 0, n - 1, True, 2000.0)
    assert [r["key"] for r in cf["rows"]] == ["2024-01", "2024-02", "2024-03"]
    jan, feb = cf["rows"][0], cf["rows"][1]
    assert (jan["in"], jan["net"], jan["income"], jan["quota"]) == (1000.0, 1000.0, 31.0, 0.5)
    assert (feb["in"], feb["out"], feb["net"]) == (500.0, 200.0, 300.0)
    assert cf["net"] == 1300.0 and cf["quota"] == pytest.approx(1300.0 / 6000.0)
    assert R.cashflow(h, 0, n - 1, True, None)["quota"] is None
    plans = [{"status": "active", "effective_enabled": True, "amount": 100, "freq": "monthly"},
             {"status": "active", "effective_enabled": True, "amount": 12, "freq": "weekly"},
             {"status": "paused", "effective_enabled": True, "amount": 999, "freq": "monthly"},
             {"status": "active", "effective_enabled": False, "amount": 999, "freq": "monthly"}]
    assert R.plan_monthly(plans) == pytest.approx(100 + 12 * 52 / 12)


def test_scenario_fixed_and_hist():
    fx = R.scenario_fixed(1000.0, 100.0, 2, [0.0, 0.12])
    assert fx["paths"][0]["values"][-1] == pytest.approx(1000 + 2400)
    assert fx["paths"][0]["name"] == "0,0 % p. a." and fx["paths"][1]["name"] == "12,0 % p. a."
    g = 1.12 ** (1 / 12)
    exp = 1000 * g ** 24 + 100 * sum(g ** k for k in range(24))
    assert fx["paths"][1]["values"][-1] == pytest.approx(exp)
    assert fx["paid"][-1] == 3400.0
    h1 = R.scenario_hist(10000.0, 0.0, 10, 0.06, 0.15)
    h2 = R.scenario_hist(10000.0, 0.0, 10, 0.06, 0.15)
    assert h1["paths"][1]["values"] == h2["paths"][1]["values"]  # fester Startwert → reproduzierbar
    lo, mid, hi = (p["values"][-1] for p in h1["paths"])
    assert lo < mid < hi
    assert mid == pytest.approx(10000 * 1.06 ** 10, rel=0.05)  # Median wächst mit ln(1+μ)
    assert len(R.month_labels(date(2026, 11, 15), 1)) == 13 and R.month_labels(date(2026, 11, 15), 1)[2] == "2027-01"


def test_riskfree_parse_and_daily_rates(db):
    text = ("KEY,FREQ,TIME_PERIOD,OBS_VALUE\nEST.B,B,2024-01-02,3.9\nEST.B,B,2024-01-03,3.905\n"
            "EST.B,B,2024-01-04,\nEST.B,B,kaputt,1\n")
    assert RF.parse_csv(text) == [("2024-01-02", 3.9), ("2024-01-03", 3.905)]
    rates, info = RF.daily_rates(db, date(2024, 1, 1), 5)
    assert not info["available"] and rates.tolist() == [0.0] * 5
    from app.marktlage.sources import store_points

    store_points(db, RF.ESTR, RF.parse_csv(text), "ecb")
    store_points(db, RF.DFR, [("2019-09-30", -0.5), ("2024-01-01", 4.0)], "ecb")  # DFR nach €STR-Start: ignoriert
    rates, info = RF.daily_rates(db, date(2024, 1, 1), 5)
    # 01.01.: letzter bekannter Satz davor (Einlagesatz 2019); 04./05.: letzter €STR
    assert rates.tolist() == [-0.5, 3.9, 3.905, 3.905, 3.905] and info["last"] == date(2024, 1, 3)
    rates, _ = RF.daily_rates(db, date(2019, 9, 28), 3)
    assert rates.tolist() == [-0.5, -0.5, -0.5]  # vor dem ersten Wert: der erste


def test_riskfree_fetch_requests_only_series_ids(config, monkeypatch):
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        return httpx.Response(200, text="KEY,TIME_PERIOD,OBS_VALUE\nX,2024-01-02,3.9\n")

    import app.context as context_mod

    real = context_mod.make_client
    monkeypatch.setattr(context_mod, "make_client", lambda ua, timeout=20.0: httpx.Client(
        transport=httpx.MockTransport(handler), headers=real(ua).headers))
    from dataclasses import replace

    with TestClient(build_app(replace(config, demo_mode=False), start_scheduler=False)) as c:
        ctx = c.app.state.ctx
        res = RF.fetch(ctx)
        assert sorted(res["ok"]) == [RF.DFR, RF.ESTR]
        assert len(seen) == 2 and all(u.startswith("https://data-api.ecb.europa.eu/service/data/") for u in seen)
        assert any("EST/B.EU000A2X2A25.WT" in u for u in seen) and any("DFR" in u for u in seen)
        seen.clear()
        assert RF.fetch(ctx)["skipped"] == [RF.DFR]  # Einlagesatz nur einmal; €STR inkrementell
        assert len(seen) == 1 and "startPeriod=2023-12-23" in seen[0]  # letzter Wert − 10 Tage (Korrekturen)
    with TestClient(build_app(config, start_scheduler=False)) as c:
        assert RF.fetch(c.app.state.ctx) == {"skipped": "Demo-Modus"}


@pytest.fixture
def client(config):
    dst = config.import_dir / "beispiel.zip"
    shutil.copy(SAMPLE, dst)
    old = time.time() - 3600
    os.utime(dst, (old, old))
    with TestClient(build_app(config, start_scheduler=False)) as c:
        c.token = c.get("/settings") and c.cookies.get("portfolia_csrf")
        assert c.post("/actions/import/check", headers={"X-CSRF-Token": c.token}).status_code == 200
        from app.jobs import tasks

        ctx = c.app.state.ctx
        tasks.refresh_prices(ctx, force=True)
        tasks.backfill(ctx)
        yield c


def test_performance_page_cards_income_and_scenario_api(client, monkeypatch):
    html = client.get("/performance?period=1J").text
    for part in ('id="risiko"', "Volatilität p. a.", "Anteil am Risiko je Position", 'id="cashflow"', "Netto-Zufluss",
                 'data-chart="cashflow"', 'id="szenario"', 'data-chart="scenario"', "€STR noch nicht geladen"):
        assert part in html, part
    assert "keine Prognose" in html
    # Cashflow nur fürs Gesamtdepot
    # Zusatzkarten scheitern nie an der ganzen Seite
    monkeypatch.setattr(R, "risk", lambda *a, **k: 1 / 0)
    broken = client.get("/performance?period=1J")
    assert broken.status_code == 200 and 'id="risiko"' not in broken.text and 'id="cashflow"' in broken.text
    monkeypatch.undo()
    seg = client.get("/performance?scope=segment:Krypto&period=1J").text
    assert 'id="risiko"' in seg and 'id="cashflow"' not in seg
    # Einkommen: speichern → Sparquote; leer → entfernt
    r = client.post("/performance/einkommen", data={"net_income": "4.500", "back": "/performance?period=1J#cashflow",
                                                    "csrf_token": client.token}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/performance?period=1J#cashflow"
    assert client.app.state.ctx.settings.get("cashflow.net_income_month") == 4500.0
    assert "<th class=\"num\">Sparquote</th>" in client.get("/performance?period=1J").text
    for raw, val in (("3.250,50", 3250.5), ("3250.50", 3250.5), ("3250,5", 3250.5)):  # DE und Punkt-Dezimal
        client.post("/performance/einkommen", data={"net_income": raw, "csrf_token": client.token})
        assert client.app.state.ctx.settings.get("cashflow.net_income_month") == val
    client.post("/performance/einkommen", data={"net_income": "", "back": "https://example.org",
                                                "csrf_token": client.token}, follow_redirects=False)
    assert client.app.state.ctx.settings.get("cashflow.net_income_month") is None
    fx = client.get("/api/performance/scenario?mode=fixed&years=1&monthly=0&r1=0&r2=12&r3=5").json()
    assert len(fx["months"]) == 13 and fx["paths"][0]["values"][-1] == pytest.approx(fx["start"], abs=0.01)
    assert fx["paths"][1]["values"][-1] == pytest.approx(fx["start"] * 1.12, rel=1e-4)
    hi = client.get("/api/performance/scenario?mode=hist&years=5&monthly=100").json()
    assert "error" in hi or (len(hi["paths"]) == 3 and hi["paths"][0]["values"][-1] < hi["paths"][2]["values"][-1])
    assert client.get("/api/performance/scenario?years=99").status_code == 422
