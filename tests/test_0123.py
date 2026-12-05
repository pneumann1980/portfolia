"""0.123 – Sparplan selbst anlegen (Steckbrief einer Position), auch rückwirkend: jeder Termin wird eine Schätzung
(„Zu prüfen“), erfasste Käufe ersetzen ihre Schätzung, der Import-Abgleich entfernt nichts; löschen nur angelegte
Pläne; die Erkennung beendet oder verdoppelt angelegte Pläne nicht."""

from __future__ import annotations

import os
import shutil
import time
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.jobs import tasks
from app.main import build_app
from app.plans.service import manual_dates, plan_service
from app.util.timeutil import today_local
from tests.test_plans import SAMPLE


@pytest.fixture
def client(config):
    """Beispiel-Import mit Kurshistorie (Stichtag 19.09.2026), Sparpläne erkannt."""
    dst = config.import_dir / "beispiel.zip"
    shutil.copy(SAMPLE, dst)
    old = time.time() - 3600
    os.utime(dst, (old, old))
    app = build_app(config, start_scheduler=False)
    with TestClient(app) as c:
        tasks.import_check(app.state.ctx, "test")
        c.get("/settings")
        c.headers["X-CSRF-Token"] = c.cookies.get("portfolia_csrf")
        yield c

BTC_WEEKLY = {"asset": "BTC", "account": "Börse X", "amount": "25", "fee": "0.25", "freq": "weekly",
              "start": "2026-08-31"}


def _row(**kw):
    base = {"start_date": "2026-03-10", "end_date": None, "freq": "monthly", "weekday": None, "days_json": "[15]",
            "weekend_shift": 1}
    return {**base, **kw}


# ---- Termine -------------------------------------------------------------------------------------------------------

def test_monthly_dates_start_in_start_month_or_next():
    assert manual_dates(_row(), date(2026, 6, 30)) == [date(2026, 3, 16), date(2026, 4, 15), date(2026, 5, 15),
                                                       date(2026, 6, 15)]  # 15.03.2026 ist ein Sonntag → Montag
    assert manual_dates(_row(start_date="2026-04-20"), date(2026, 6, 30)) == [date(2026, 5, 15), date(2026, 6, 15)]


def test_weekly_biweekly_semimonthly_quarterly_and_end():
    weekly = manual_dates(_row(freq="weekly", days_json="[]", start_date="2026-06-03"), date(2026, 6, 30))
    assert weekly == [date(2026, 6, 3), date(2026, 6, 10), date(2026, 6, 17), date(2026, 6, 24)]  # mittwochs
    bi = manual_dates(_row(freq="biweekly", days_json="[]", start_date="2026-06-01"), date(2026, 7, 31))
    assert bi == [date(2026, 6, 1), date(2026, 6, 15), date(2026, 6, 29), date(2026, 7, 13), date(2026, 7, 27)]
    semi = manual_dates(_row(freq="semimonthly", days_json="[1, 16]", start_date="2026-06-05"), date(2026, 7, 20))
    assert semi == [date(2026, 6, 16), date(2026, 7, 1), date(2026, 7, 16)]
    q = manual_dates(_row(freq="quarterly", start_date="2026-01-01"), date(2026, 12, 31))
    assert q == [date(2026, 1, 15), date(2026, 4, 15), date(2026, 7, 15), date(2026, 10, 15)]
    ended = manual_dates(_row(end_date="2026-04-30"), date(2026, 12, 31))
    assert ended == [date(2026, 3, 16), date(2026, 4, 15)]


# ---- Anlegen, Abgleich, Erkennung ----------------------------------------------------------------------------------

def test_retroactive_plan_creates_estimates_kept_by_reconcile(client):
    ctx = client.app.state.ctx
    svc = plan_service(ctx)
    key, errors = svc.create_manual({"asset": "SOL", "account": "Börse X", "amount": "50", "freq": "monthly",
                                     "day": "10", "start": "2026-06-01"})
    assert errors == [] and key
    want = manual_dates(ctx.db.q1("SELECT * FROM plan WHERE key=?", (key,)), today_local())
    rows = ctx.db.q("SELECT due_date, status, value_eur FROM tx_estimate WHERE plan_key=? ORDER BY due_date", (key,))
    assert [r["due_date"] for r in rows] == [d.isoformat() for d in want]
    assert {r["status"] for r in rows} == {"estimated"} and {r["value_eur"] for r in rows} == {"50.00"}
    assert any(date.fromisoformat(r["due_date"]) < date(2026, 9, 19) for r in rows)  # vor dem Importstand
    svc.reconcile()
    svc.update()
    assert {r["status"] for r in ctx.db.q("SELECT status FROM tx_estimate WHERE plan_key=?", (key,))} == {"estimated"}
    plan = ctx.db.q1("SELECT * FROM plan WHERE key=?", (key,))
    assert (plan["origin"], plan["status"], plan["executions"]) == ("manual", "active", len(want))
    est = [e for e in svc.estimates(("estimated",)) if e["plan_key"] == key]
    assert est  # erscheinen unter „Zu prüfen“


def test_existing_buys_replace_their_estimates(client):
    ctx = client.app.state.ctx
    svc = plan_service(ctx)
    key, errors = svc.create_manual(BTC_WEEKLY)
    assert errors == []
    st = {r["due_date"]: r["status"] for r in ctx.db.q("SELECT * FROM tx_estimate WHERE plan_key=?", (key,))}
    assert [st[d] for d in ("2026-08-31", "2026-09-07", "2026-09-14")] == ["superseded"] * 3  # schon im Import


def test_confirmed_manual_estimates_do_not_spawn_detected_plan(client):
    ctx = client.app.state.ctx
    svc = plan_service(ctx)
    key, _ = svc.create_manual({"asset": "SUI", "account": "Börse X", "amount": "30", "freq": "weekly",
                                "start": (today_local() - timedelta(days=70)).isoformat()})
    svc.confirm_all()
    ctx.invalidate_overlay()
    svc.update()
    detected = ctx.db.q("SELECT key FROM plan WHERE origin='detected' AND asset_id='SUI' AND status='active'")
    assert detected == []
    est = ctx.db.q("SELECT due_date, COUNT(*) AS n FROM tx_estimate WHERE asset_id='SUI' "
                   "AND status IN ('estimated','confirmed') GROUP BY due_date HAVING n > 1")
    assert est == []  # kein Termin doppelt geschätzt
    assert ctx.db.q1("SELECT status FROM plan WHERE key=?", (key,))["status"] == "active"


def test_validation_errors(client):
    svc = plan_service(client.app.state.ctx)
    _, errors = svc.create_manual({"asset": "EUR", "account": "", "amount": "0", "freq": "semimonthly", "day": "5",
                                   "start": "2010-01-01", "end": "2009-01-01"})
    joined = " ".join(errors)
    for part in ("Position nicht gefunden", "Konto", "Sparrate", "Jahre zurück", "Ende liegt vor dem Start",
                 "zwei verschiedene Tage"):
        assert part in joined


def test_manual_estimate_before_cutoff_can_be_edited(client):
    ctx = client.app.state.ctx
    svc = plan_service(ctx)
    key, _ = svc.create_manual({"asset": "SOL", "account": "Börse X", "amount": "50", "freq": "monthly", "day": "10",
                                "start": "2026-06-01"})
    e = ctx.db.q1("SELECT * FROM tx_estimate WHERE plan_key=? AND due_date='2026-06-10'", (key,))
    errs = svc.edit(e["id"], {"date": "2026-06-10", "time": "09:00", "qty": "0.4", "price": "120", "fee": "0"},
                    confirm=True)
    assert errs == [] and ctx.db.q1("SELECT status FROM tx_estimate WHERE id=?", (e["id"],))["status"] == "confirmed"


# ---- Löschen, Aktivieren -------------------------------------------------------------------------------------------

def test_delete_manual_keeps_or_drops_confirmed(client):
    ctx = client.app.state.ctx
    svc = plan_service(ctx)
    key, _ = svc.create_manual({"asset": "SOL", "account": "Börse X", "amount": "50", "freq": "monthly", "day": "10",
                                "start": "2026-06-01"})
    first = ctx.db.q1("SELECT id FROM tx_estimate WHERE plan_key=? ORDER BY due_date", (key,))["id"]
    svc.confirm(first)
    assert svc.delete_manual(key) is True
    left = ctx.db.q("SELECT status FROM tx_estimate WHERE plan_key=?", (key,))
    assert [r["status"] for r in left] == ["confirmed"]  # freigegebene Buchung bleibt
    # 0.124.1: mit behaltenen Buchungen nur ausgeblendet (bleibt Abgleich und Erkennung bekannt)
    assert ctx.db.q1("SELECT status FROM plan WHERE key=?", (key,))["status"] == "deleted"
    assert all(p["key"] != key for p in svc.plans())
    key2, _ = svc.create_manual({"asset": "SOL", "account": "Börse X", "amount": "50", "freq": "monthly", "day": "12",
                                 "start": "2026-06-01"})
    svc.confirm_all()
    svc.delete_manual(key2, with_confirmed=True)
    assert {r["status"] for r in ctx.db.q("SELECT status FROM tx_estimate WHERE plan_key=?", (key2,))} == {"dismissed"}


def test_detected_plan_cannot_be_deleted_but_toggled(client):
    ctx = client.app.state.ctx
    svc = plan_service(ctx)
    det = ctx.db.q1("SELECT key FROM plan WHERE origin='detected'")
    assert det is not None and svc.delete_manual(det["key"]) is False
    key, _ = svc.create_manual({"asset": "SOL", "account": "Börse X", "amount": "50", "freq": "monthly", "day": "10",
                                "start": "2026-06-01"})
    svc.set_enabled(key, "off")
    assert {r["status"] for r in ctx.db.q("SELECT status FROM tx_estimate WHERE plan_key=?", (key,))} == {"dismissed"}
    svc.set_enabled(key, "on")
    assert "estimated" in {r["status"] for r in ctx.db.q("SELECT status FROM tx_estimate WHERE plan_key=?", (key,))}


# ---- Oberfläche ----------------------------------------------------------------------------------------------------

def test_form_buttons_and_routes(client):
    ctx = client.app.state.ctx
    detail = client.get("/asset/SOL")
    assert detail.status_code == 200 and "/plans/new?asset=SOL" in detail.text and "↻ Sparplan" in detail.text
    assert "/plans/new?asset=" in client.get("/positions").text
    form = client.get("/plans/new?asset=BTC&account=Börse X", headers={"HX-Request": "true"})
    assert form.status_code == 200 and 'name="freq"' in form.text and "bereits ein Sparplan erkannt" in form.text
    r = client.post("/plans/new", data={"asset": "SOL", "amount": "", "freq": "monthly", "day": "10",
                                        "start": "2026-06-01", "account": "Börse X"})
    assert r.status_code == 400 and "Sparrate" in r.text
    r = client.post("/plans/new", data={"asset": "SOL", "amount": "40", "freq": "monthly", "day": "10",
                                        "start": "2026-06-01", "account": "Börse X"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/plans?saved=created")
    page = client.get("/plans").text
    assert "angelegt" in page and "Sparplan löschen" in page
    key = ctx.db.q1("SELECT key FROM plan WHERE origin='manual'")["key"]
    r = client.post("/plans/plan/delete", data={"key": key}, follow_redirects=False)
    assert r.status_code == 303 and ctx.db.q1("SELECT 1 FROM plan WHERE key=?", (key,)) is None
    assert client.post("/plans/plan/delete", data={"key": "Börse X|BTC"}).status_code == 404
    assert client.get("/plans/new?asset=EUR").status_code == 404
