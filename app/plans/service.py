"""Sparpläne: Erkennung speichern, Ausführungen seit dem Importstand schätzen, mit neuen Importen abgleichen.

Schätz-Buchungen liegen ausschließlich in der App-Datenbank (Tabelle ``tx_estimate``) – der Import bleibt
unverändert und ist weiterhin die maßgebliche Quelle. Lebenszyklus einer Schätzung:

* ``estimated`` – im Portfolio enthalten und als „geschätzt“ markiert,
* ``confirmed`` – vom Nutzer geprüft (ggf. angepasst) und freigegeben, ohne Markierung,
* ``superseded`` – der Import oder eine manuell erfasste Buchung enthält die echte Ausführung (Datum je Rhythmus
  ±3 bis ±7 Tage, Betrag/Stück ±20 %),
* ``missing`` – der Import deckt den Termin ab, enthält aber keine Ausführung (Schätzung entfällt),
* ``dismissed`` – vom Nutzer verworfen bzw. Sparplan deaktiviert/pausiert.
"""

from __future__ import annotations

import csv
import io
import logging
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any

from app.db import Database
from app.importer.zipbuilder import TX_COLUMNS
from app.ledger.models import Portfolio, Tx
from app.plans.detect import (
    DAY_STEP,
    FREQS,
    GRACE_DAYS,
    MONTH_STEP,
    WEEKDAYS,
    Plan,
    add_months,
    buy_series,
    detect_plans,
    schedule,
)
from app.prices.lookup import price_eur_on
from app.util.numbers import parse_number
from app.util.timeutil import fmt_de_date, iso, local_tz, parse_iso, to_local_date, today_local

log = logging.getLogger(__name__)
ACTIVE = ("estimated", "confirmed")
MAX_PER_PLAN = 60
# Abgleichfenster (Tage) je Rhythmus: kleiner als der halbe Abstand zweier Termine, damit die Ausführung der
# Vorperiode eine Schätzung nie „ersetzt“ (z. B. wöchentlich ±3 statt ±7 Tage)
MATCH_DAYS = {"weekly": 3, "biweekly": 6, "semimonthly": 5, "monthly": 7, "bimonthly": 7, "quarterly": 7}
MATCH_TOL = Decimal("0.20")
CENT = Decimal("0.01")
# Schätzkurs weicht um mehr als diesen Faktor vom letzten Kauf laut Import ab → Hinweis „Kurs prüfen“
# (typische Ursachen: falsche Kursreihe, nicht berücksichtigter Split, GBp statt GBP)
PRICE_JUMP = Decimal(2)
# Selbst angelegte Sparpläne (0.123): Start höchstens so weit zurück, Termine je Plan höchstens so viele
MANUAL_YEARS = 5
MANUAL_LIMIT = 400
STATUS_LABEL = {"estimated": "geschätzt", "confirmed": "bestätigt", "superseded": "durch Import ersetzt",
                "missing": "nicht im Import – entfernt", "dismissed": "verworfen"}


def cutoff_of(pf: Portfolio) -> date:
    """Datenstand: Stichtag des Imports (holdings_check), ohne Import die letzte erfasste Buchung."""
    if pf.valuation_date:
        return pf.valuation_date
    dates = [t.date for t in pf.txs if t.flag != "estimated"]
    return max(dates) if dates else today_local()


def _dec(v: Any) -> Decimal:
    return Decimal(str(v)) if v not in (None, "") else Decimal(0)


# ----------------------------------------------------------------------------------------------------
# Overlay: Schätzungen als Transaktionen für Ledger und Bewertung
# ----------------------------------------------------------------------------------------------------

def overlay_txs(db: Database, assets: Mapping[str, Any], statuses: tuple[str, ...] = ("estimated", "confirmed")
                ) -> list[Tx]:
    """Schätzungen bzw. freigegebene Ausführungen als Buchungen (``origin="plan"``, ``flag`` = Status)."""
    out: list[Tx] = []
    ph = ",".join("?" * len(statuses))
    for r in db.q(f"SELECT * FROM tx_estimate WHERE status IN ({ph}) ORDER BY ts_utc, id", statuses):
        if r["asset_id"] not in assets:
            continue
        ts = parse_iso(r["ts_utc"])
        if ts is None:
            continue
        value, qty, fee = _dec(r["value_eur"]), _dec(r["qty"]), _dec(r["fee_eur"])
        external = r["funding"] == "external" or not r["funding_asset"]
        no_fee_leg = external or not fee
        out.append(Tx(
            seq=1_000_000 + int(r["id"]), tx_id=r["tx_id"], ts=ts, date=to_local_date(ts),
            date_only=bool(r["date_only"]), type="buy", tag=None,
            from_account=None if external else r["account"], from_asset=None if external else r["funding_asset"],
            from_qty=None if external else value,
            to_account=r["account"], to_asset=r["asset_id"], to_qty=qty,
            fee_asset=None if no_fee_leg else r["funding_asset"], fee_qty=None if no_fee_leg else fee,
            fee_eur=fee or None, value_eur=value, orig_price=r["price_eur"], orig_ccy="EUR", source="sparplan",
            source_ref=r["plan_key"], flag=r["status"], note=r["price_source"], origin="plan",
        ))
    return out


def pending_count(db: Database) -> int:
    return int(db.scalar("SELECT COUNT(*) FROM tx_estimate WHERE status='estimated'", default=0) or 0)


def missing_confirmed_count(db: Database) -> int:
    return int(db.scalar("SELECT COUNT(*) FROM tx_estimate WHERE status='confirmed' AND missing_import_id IS NOT NULL",
                         default=0) or 0)


def estimated_assets(db: Database) -> set[str]:
    return {r[0] for r in db.q("SELECT DISTINCT asset_id FROM tx_estimate WHERE status='estimated'")}


def plan_days(row: Any) -> tuple[int, ...]:
    return tuple(int(x) for x in str(row["days_json"] or "[]").strip("[]").split(",") if x.strip())


def manual_dates(row: Any, until: date, limit: int = MANUAL_LIMIT) -> list[date]:
    """Termine eines angelegten Plans von ``start_date`` bis ``until`` bzw. ``end_date`` (je früher).

    Nutzt dieselbe Terminberechnung wie die Erkennung; der Anker liegt eine Periode vor dem Start, damit der erste
    Termin im Startmonat bzw. am Starttag selbst liegen kann."""
    start = date.fromisoformat(str(row["start_date"]))
    stop = until
    if row["end_date"]:
        stop = min(stop, date.fromisoformat(str(row["end_date"])))
    if stop < start:
        return []
    freq = str(row["freq"])
    weekday = row["weekday"]
    if freq in DAY_STEP:
        anchor = start - timedelta(days=DAY_STEP[freq])
        weekday = start.weekday() if weekday is None else int(weekday)
    elif freq == "semimonthly":
        anchor = date(start.year, start.month, 1) - timedelta(days=1)
    else:
        anchor = add_months(date(start.year, start.month, 1), -MONTH_STEP.get(freq, 1), 1)
    return schedule(freq, plan_days(row), weekday, anchor, bool(row["weekend_shift"]), start - timedelta(days=1),
                    stop, limit)


def _manual_plan(row: Any) -> Plan:
    """Angelegten Plan als ``Plan`` (für die Schätzung – ohne Ausführungen)."""
    return Plan(key=row["key"], account=row["account"], asset_id=row["asset_id"], freq=row["freq"],
                days=plan_days(row), weekday=row["weekday"], time_local=row["time_local"] or "12:00",
                date_only=bool(row["date_only"]), amount=_dec(row["amount_eur"]), fee=_dec(row["fee_eur"]),
                qty_decimals=int(row["qty_decimals"]), funding_asset=row["funding_asset"], funding=row["funding"],
                weekend_shift=bool(row["weekend_shift"]), confidence="hoch", status=row["status"])


# ----------------------------------------------------------------------------------------------------
# Service
# ----------------------------------------------------------------------------------------------------

class PlanService:
    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.db: Database = ctx.db
        self._refs: tuple[Portfolio, dict[tuple[str, str], tuple[Decimal, date]]] | None = None

    def _ref_prices(self, base: Portfolio) -> dict[tuple[str, str], tuple[Decimal, date]]:
        """Letzter erfasster Kaufkurs (EUR) je Konto und Asset – Referenz für die Plausibilitätsprüfung."""
        if self._refs is not None and self._refs[0] is base:
            return self._refs[1]
        out = {k: (ex[-1].amount / ex[-1].qty, ex[-1].date) for k, ex in buy_series(base).items() if ex[-1].qty > 0}
        self._refs = (base, out)
        return out

    # -- Kurse ------------------------------------------------------------------------------------------
    def price_on(self, pf: Portfolio, asset_id: str, d: date, today: date) -> tuple[Decimal, str, bool] | None:
        """(Kurs in EUR, Quelle, endgültig) für den Ausführungstag."""
        return price_eur_on(self.ctx, pf, asset_id, d, today)

    # -- Erkennung & Schätzungen ------------------------------------------------------------------------
    def _plan_enabled(self, row: Any) -> bool:
        if row["enabled"] is not None:
            return bool(row["enabled"])
        return row["confidence"] in ("hoch", "mittel")

    def _store_plans(self, plans: list[Plan], now: str) -> dict[str, Any]:
        seen = set()
        with self.db.transaction() as c:
            for p in plans:
                seen.add(p.key)
                c.execute(
                    """INSERT INTO plan(key, account, asset_id, freq, days_json, weekday, time_local, date_only,
                           amount_eur, fee_eur, qty_decimals, funding_asset, funding, weekend_shift, executions,
                           first_date, last_date, next_due, confidence, status, detected_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(key) DO UPDATE SET freq=excluded.freq, days_json=excluded.days_json,
                           weekday=excluded.weekday, time_local=excluded.time_local, date_only=excluded.date_only,
                           amount_eur=excluded.amount_eur, fee_eur=excluded.fee_eur,
                           qty_decimals=excluded.qty_decimals, funding_asset=excluded.funding_asset,
                           funding=excluded.funding, weekend_shift=excluded.weekend_shift,
                           executions=excluded.executions, first_date=excluded.first_date,
                           last_date=excluded.last_date, next_due=excluded.next_due, confidence=excluded.confidence,
                           status=excluded.status, updated_at=excluded.updated_at""",
                    (p.key, p.account, p.asset_id, p.freq, str(list(p.days)), p.weekday, p.time_local,
                     int(p.date_only), str(p.amount), str(p.fee), p.qty_decimals, p.funding_asset, p.funding,
                     int(p.weekend_shift), len(p.executions), p.first_date.isoformat(), p.last_date.isoformat(),
                     p.next_due.isoformat() if p.next_due else None, p.confidence, p.status, now, now),
                )
            if seen:
                ph = ",".join("?" * len(seen))
                c.execute(f"UPDATE plan SET status='ended', updated_at=? WHERE status!='ended' AND origin='detected' "
                          f"AND key NOT IN ({ph})", (now, *seen))
            else:
                c.execute("UPDATE plan SET status='ended', updated_at=? WHERE status!='ended' AND origin='detected'",
                          (now,))
        return {r["key"]: r for r in self.db.q("SELECT * FROM plan")}

    def _estimate_values(self, amount: Decimal, price: Decimal, decimals: int) -> tuple[Decimal, Decimal]:
        q = Decimal(1).scaleb(-decimals)
        qty = (amount / price).quantize(q, rounding=ROUND_DOWN)
        return qty, amount

    def _manual_tx_ids(self) -> set[str]:
        return {r[0] for r in self.db.q("SELECT e.tx_id FROM tx_estimate e JOIN plan p ON p.key=e.plan_key "
                                        "WHERE p.origin='manual'")}

    def update(self, today: date | None = None, now: datetime | None = None) -> dict[str, Any]:
        base = self.ctx.recorded_portfolio()
        if base is None:
            return {"skipped": "keine Buchungen"}
        tz = local_tz()
        now = now or datetime.now(UTC)
        today = today or now.astimezone(tz).date()
        cut = cutoff_of(base)
        plans = detect_plans(base, cut)
        # Freigegebene Ausführungen angelegter Pläne zählen als erfasst – daraus „erkennt“ die Erkennung sonst einen
        # zweiten Plan für dieselben Termine (doppelte Schätzungen). Solche Folgen gehören zum angelegten Plan.
        manual_ids = self._manual_tx_ids()
        if manual_ids:
            plans = [p for p in plans if 2 * sum(e.tx_id in manual_ids for e in p.executions) < len(p.executions)]
        if base.valuation_date is None:
            # Ohne Import gibt es keinen Stichtag, bis zu dem die Daten vollständig sind: noch ungeprüfte Schätzungen
            # gelten als Ausführung, bis der Nutzer sie verwirft – sonst würde jede spätere manuelle Buchung
            # laufende Pläne als „ausgesetzt“ erscheinen lassen.
            pending = {r[0]: date.fromisoformat(r[1]) for r in self.db.q(
                "SELECT plan_key, MAX(due_date) FROM tx_estimate WHERE status='estimated' GROUP BY plan_key")}
            for p in plans:
                if p.key in pending:
                    p.assess(cut, last_seen=pending[p.key])
        stamp = iso(datetime.now(UTC))
        rows = self._store_plans(plans, stamp)
        count = {"created": 0, "refreshed": 0}
        no_price: list[str] = []
        for p in plans:
            row = rows[p.key]
            if p.status != "active" or not self._plan_enabled(row):
                continue
            amount = _dec(row["user_amount"]) if row["user_amount"] else p.amount
            grace = GRACE_DAYS[p.freq]
            for d in p.schedule(max(p.last_date, cut - timedelta(days=grace)), today, limit=MAX_PER_PLAN):
                self._estimate(p, row, d, amount, base, today, now, stamp, count, no_price)
        for row in rows.values():
            if row["origin"] != "manual" or not self._plan_enabled(row):
                continue
            p = _manual_plan(row)
            amount = _dec(row["user_amount"]) if row["user_amount"] else p.amount
            for d in manual_dates(row, today):
                self._estimate(p, row, d, amount, base, today, now, stamp, count, no_price)
        self._refresh_manual(today)
        # Unbestätigte Schätzungen deaktivierter oder pausierter Pläne zurückziehen (angelegte: nur deaktivierte)
        dismissed = 0
        for key, row in rows.items():
            off = not self._plan_enabled(row)
            if off or (row["origin"] != "manual" and row["status"] != "active"):
                note = "Sparplan deaktiviert" if off else "Sparplan laut Import pausiert/beendet"
                dismissed += self.db.x("UPDATE tx_estimate SET status='dismissed', note=?, updated_at=? "
                                       "WHERE plan_key=? AND status='estimated'", (note, stamp, key)).rowcount
        created, refreshed = count["created"], count["refreshed"]
        if created or refreshed or dismissed:
            self.ctx.invalidate_overlay()
        res = {"plans": len(plans), "active": sum(1 for p in plans if p.status == "active"), "created": created,
               "refreshed": refreshed, "dismissed": dismissed, "no_price": no_price[:20]}
        if created or dismissed:
            log.info("Sparpläne: %s", res)
        return res

    def _estimate(self, p: Plan, row: Any, d: date, amount: Decimal, base: Portfolio, today: date, now: datetime,
                  stamp: str | None, count: dict[str, int], no_price: list[str]) -> None:
        """Schätzung für den Termin ``d`` anlegen bzw. ihren Kurs auffrischen (idempotent je Plan und Termin)."""
        hh, mm = (int(x) for x in (p.time_local or "12:00").split(":"))
        when = datetime.combine(d, time(12, 0) if p.date_only else time(hh, mm), tzinfo=local_tz())
        if when > now:
            return  # Ausführungszeitpunkt noch nicht erreicht
        ex = self.db.q1("SELECT * FROM tx_estimate WHERE plan_key=? AND due_date=?", (p.key, d.isoformat()))
        if ex is not None:
            if ex["status"] == "estimated" and not ex["user_edited"] and not ex["price_final"]:
                pr = self.price_on(base, p.asset_id, d, today)
                if pr and (pr[2] or pr[1] != ex["price_source"]):
                    qty, _ = self._estimate_values(_dec(ex["value_eur"]), pr[0], p.qty_decimals)
                    self.db.x("UPDATE tx_estimate SET qty=?, price_eur=?, price_source=?, price_final=?, "
                              "updated_at=? WHERE id=?",
                              (str(qty), str(pr[0].quantize(Decimal("0.000001"))), pr[1], int(pr[2]), stamp,
                               ex["id"]))
                    count["refreshed"] += 1
            return
        pr = self.price_on(base, p.asset_id, d, today)
        if pr is None:
            no_price.append(f"{p.asset_id} {d.isoformat()}")
            return
        price, source, final = pr
        qty, value = self._estimate_values(amount, price, p.qty_decimals)
        if qty <= 0:
            return
        self.db.x(
            """INSERT INTO tx_estimate(plan_key, tx_id, due_date, ts_utc, date_only, account, asset_id, qty,
                   price_eur, value_eur, fee_eur, funding_asset, funding, price_source, price_final, status,
                   import_id, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'estimated',?,?,?)""",
            (p.key, f"SP-{row['id']}-{d.strftime('%Y%m%d')}", d.isoformat(), iso(when.astimezone(UTC)),
             int(p.date_only), p.account, p.asset_id, str(qty), str(price.quantize(Decimal("0.000001"))),
             str(value.quantize(CENT)), str(p.fee.quantize(CENT)), p.funding_asset, p.funding, source,
             int(final), base.import_id, stamp, stamp),
        )
        count["created"] += 1

    def _refresh_manual(self, today: date) -> None:
        """Anzeige angelegter Pläne: Ausführungen, letzter/nächster Termin, läuft/beendet (Ende erreicht)."""
        for row in self.db.q("SELECT * FROM plan WHERE origin='manual' AND status!='deleted'"):
            done = self.db.q1("SELECT COUNT(*) AS n, MAX(due_date) AS last FROM tx_estimate WHERE plan_key=? "
                              "AND status IN ('estimated','confirmed','superseded')", (row["key"],))
            nxt = manual_dates(row, today + timedelta(days=400))
            nxt = [d for d in nxt if d > today][:1]
            ended = bool(row["end_date"]) and date.fromisoformat(str(row["end_date"])) < today
            self.db.x("UPDATE plan SET executions=?, last_date=?, next_due=?, status=? WHERE id=?",
                      (int(done["n"] or 0) if done else 0, (done["last"] if done else None) or row["start_date"],
                       nxt[0].isoformat() if nxt and not ended else None, "ended" if ended else "active", row["id"]))

    # -- Abgleich mit neuem Import ----------------------------------------------------------------------
    def reconcile(self) -> dict[str, Any]:
        """Schätzungen mit erfassten Buchungen (Import oder manuell) abgleichen."""
        base = self.ctx.recorded_portfolio()
        if base is None:
            return {"skipped": "keine Buchungen"}
        # „fehlt im Import“ nur mit Import-Stichtag – ohne Import ist unbekannt, bis wann die Daten vollständig sind
        cut = base.valuation_date
        freq_of = {r["key"]: r["freq"] for r in self.db.q("SELECT key, freq FROM plan")}
        manual = {r[0] for r in self.db.q("SELECT key FROM plan WHERE origin='manual'")}
        buys: dict[tuple[str, str], list[Tx]] = defaultdict(list)
        for t in base.txs:
            if t.origin in ("import", "journal") and t.type == "buy" and t.to_asset and t.to_account and t.to_qty:
                buys[(t.to_account, t.to_asset)].append(t)
        used = {r[0] for r in self.db.q("SELECT matched_tx_id FROM tx_estimate WHERE matched_tx_id IS NOT NULL")}
        stamp = iso(datetime.now(UTC))
        superseded = missing = flagged = 0
        for r in self.db.q("SELECT * FROM tx_estimate WHERE status IN ('estimated','confirmed') ORDER BY ts_utc"):
            ts = parse_iso(r["ts_utc"])
            est_date = to_local_date(ts) if ts else date.fromisoformat(r["due_date"])
            value, qty, fee = _dec(r["value_eur"]), _dec(r["qty"]), _dec(r["fee_eur"])
            best: tuple[tuple[int, Decimal], Tx] | None = None
            for t in buys.get((r["account"], r["asset_id"]), []):
                if t.tx_id in used:
                    continue
                dd = abs((t.date - est_date).days)
                if dd > MATCH_DAYS.get(freq_of.get(r["plan_key"], "monthly"), 7):
                    continue
                tot_t = (t.value_eur or Decimal(0)) + (t.fee_eur or Decimal(0))
                tot_e = value + fee
                ok_value = tot_e > 0 and abs(tot_t - tot_e) <= tot_e * MATCH_TOL
                ok_qty = qty > 0 and abs(t.to_qty - qty) <= qty * MATCH_TOL
                if ok_value or ok_qty:
                    score = (dd, abs(tot_t - tot_e))
                    if best is None or score < best[0]:
                        best = (score, t)
            if best is not None:
                used.add(best[1].tx_id)
                what = "Import-Buchung" if best[1].origin == "import" else "erfasste Buchung"
                self.db.x("UPDATE tx_estimate SET status='superseded', matched_tx_id=?, missing_import_id=NULL, "
                          "note=?, updated_at=? WHERE id=?",
                          (best[1].tx_id, f"ersetzt durch {what} {best[1].tx_id}", stamp, r["id"]))
                superseded += 1
                continue
            if r["plan_key"] in manual:
                continue  # angelegter Plan (0.123): ergänzt bewusst, was im Import fehlt – nie „fehlt im Import“
            grace = GRACE_DAYS.get(freq_of.get(r["plan_key"], "monthly"), 5)
            if cut is not None and max(est_date, date.fromisoformat(r["due_date"])) <= cut - timedelta(days=grace):
                if r["status"] == "estimated":
                    self.db.x("UPDATE tx_estimate SET status='missing', note=?, updated_at=? WHERE id=?",
                              (f"Import (Stand {fmt_de_date(cut)}) enthält keine Ausführung – Schätzung entfernt",
                               stamp, r["id"]))
                    missing += 1
                elif r["missing_import_id"] != base.import_id:
                    self.db.x("UPDATE tx_estimate SET missing_import_id=?, updated_at=? WHERE id=?",
                              (base.import_id, stamp, r["id"]))
                    flagged += 1
        if superseded or missing or flagged:
            self.ctx.invalidate_overlay()
        res = {"superseded": superseded, "missing": missing, "confirmed_missing": flagged}
        if superseded or missing or flagged:
            log.info("Sparplan-Abgleich mit Import: %s", res)
        return res

    # -- Nutzeraktionen ---------------------------------------------------------------------------------
    def _get(self, eid: int) -> Any:
        return self.db.q1("SELECT * FROM tx_estimate WHERE id=?", (eid,))

    def confirm(self, eid: int) -> bool:
        stamp = iso(datetime.now(UTC))
        n = self.db.x("UPDATE tx_estimate SET status='confirmed', confirmed_at=?, updated_at=? "
                      "WHERE id=? AND status='estimated'", (stamp, stamp, eid)).rowcount
        if n:
            self.ctx.invalidate_overlay()
        return bool(n)

    def confirm_all(self) -> int:
        stamp = iso(datetime.now(UTC))
        n = self.db.x("UPDATE tx_estimate SET status='confirmed', confirmed_at=?, updated_at=? "
                      "WHERE status='estimated'", (stamp, stamp)).rowcount
        if n:
            self.ctx.invalidate_overlay()
        return int(n)

    def dismiss(self, eid: int) -> bool:
        n = self.db.x("UPDATE tx_estimate SET status='dismissed', note='vom Nutzer verworfen', updated_at=? "
                      "WHERE id=? AND status IN ('estimated','confirmed')", (iso(datetime.now(UTC)), eid)).rowcount
        if n:
            self.ctx.invalidate_overlay()
        return bool(n)

    def edit(self, eid: int, form: dict[str, Any], confirm: bool) -> list[str]:
        """Werte übernehmen (und optional freigeben). Rückgabe: Fehlermeldungen (leer = gespeichert)."""
        r = self._get(eid)
        if r is None or r["status"] not in ACTIVE:
            return ["Buchung nicht gefunden oder bereits abgeglichen."]
        errors: list[str] = []
        tz = local_tz()
        try:
            d = date.fromisoformat(str(form.get("date") or "").strip())
        except ValueError:
            d = None
            errors.append("Datum ungültig (TT.MM.JJJJ bzw. JJJJ-MM-TT).")
        t_raw = str(form.get("time") or "").strip() or "12:00"
        try:
            hh, mm = (int(x) for x in t_raw.split(":")[:2])
            t_val = time(hh, mm)
        except ValueError:
            t_val = None
            errors.append("Uhrzeit ungültig (HH:MM).")
        price = parse_number(form.get("price"))
        qty = parse_number(form.get("qty"))
        amount = parse_number(form.get("amount"))
        fee = parse_number(form.get("fee")) or Decimal(0)
        if price is None or price <= 0:
            errors.append("Kurs muss größer als 0 sein.")
        if qty is None and amount is not None and price and price > 0:
            qty = amount / price
        if qty is None or qty <= 0:
            errors.append("Stückzahl muss größer als 0 sein.")
        if fee < 0:
            errors.append("Gebühr darf nicht negativ sein.")
        base = self.ctx.recorded_portfolio()
        if d is not None and d > today_local() + timedelta(days=1):
            errors.append("Datum liegt in der Zukunft.")
        manual = bool(self.db.scalar("SELECT 1 FROM plan WHERE key=? AND origin='manual'", (r["plan_key"],)))
        if d is not None and base is not None and base.valuation_date is not None and not manual:
            cut = base.valuation_date
            if d < cut - timedelta(days=10):
                errors.append(f"Datum liegt vor dem Importstand ({fmt_de_date(cut)}) – solche Buchungen gehören in den "
                              "Import oder werden unter „Buchungen“ manuell erfasst.")
        if errors:
            return errors
        if not (d is not None and t_val is not None and (price is not None) and (qty is not None)):
            raise RuntimeError('Interne Annahme verletzt (Pflichtwerte fehlen)')
        qty = qty.quantize(Decimal("1e-8")).normalize()
        value = (qty * price).quantize(CENT)
        when = datetime.combine(d, t_val, tzinfo=tz).astimezone(UTC)
        stamp = iso(datetime.now(UTC))
        self.db.x(
            """UPDATE tx_estimate SET ts_utc=?, date_only=0, qty=?, price_eur=?, value_eur=?, fee_eur=?, user_edited=1,
                   price_source='vom Nutzer angepasst', price_final=1, updated_at=?,
                   status=CASE WHEN ? THEN 'confirmed' ELSE status END,
                   confirmed_at=CASE WHEN ? THEN ? ELSE confirmed_at END
               WHERE id=?""",
            (iso(when), format(qty, "f"), str(price), str(value), str(fee.quantize(CENT)), stamp, int(confirm),
             int(confirm), stamp, eid),
        )
        self.ctx.invalidate_overlay()
        return []

    # -- Angelegte Sparpläne (0.123) --------------------------------------------------------------------
    def create_manual(self, form: Mapping[str, Any]) -> tuple[str | None, list[str]]:
        """Sparplan anlegen (auch rückwirkend). Rückgabe: (Schlüssel, Fehler). Danach werden alle Termine ab Start bis
        heute geschätzt und mit erfassten Käufen abgeglichen (vorhandene Ausführungen ersetzen ihre Schätzung)."""
        errors: list[str] = []
        base = self.ctx.recorded_portfolio()
        assets = base.assets if base is not None else {}
        asset_id = str(form.get("asset") or "").strip()
        info = assets.get(asset_id)
        if info is None or getattr(info, "is_fiat", False):
            errors.append("Position nicht gefunden.")
        account = str(form.get("account") or "").strip()
        if not account:
            errors.append("Bitte ein Konto (Börse/Depot) angeben.")
        amount = parse_number(form.get("amount"))
        if amount is None or amount <= 0:
            errors.append("Sparrate muss größer als 0 sein.")
        fee = parse_number(form.get("fee")) or Decimal(0)
        if fee < 0:
            errors.append("Gebühr darf nicht negativ sein.")
        freq = str(form.get("freq") or "monthly")
        if freq not in FREQS:
            errors.append("Rhythmus unbekannt.")
        today = today_local()
        try:
            start = date.fromisoformat(str(form.get("start") or "").strip())
        except ValueError:
            start = None
            errors.append("Startdatum ungültig.")
        end: date | None = None
        if str(form.get("end") or "").strip():
            try:
                end = date.fromisoformat(str(form.get("end")).strip())
            except ValueError:
                errors.append("Enddatum ungültig.")
        if start is not None:
            if start < add_months(today, -12 * MANUAL_YEARS):
                errors.append(f"Start liegt mehr als {MANUAL_YEARS} Jahre zurück.")
            if start > add_months(today, 12):
                errors.append("Start liegt mehr als ein Jahr in der Zukunft.")
            if end is not None and end < start:
                errors.append("Ende liegt vor dem Start.")
        days: tuple[int, ...] = ()
        if freq not in DAY_STEP:
            raw = [str(form.get("day") or ""), str(form.get("day2") or "")] if freq == "semimonthly" else \
                [str(form.get("day") or "")]
            try:
                days = tuple(sorted({int(x) for x in raw if x.strip()}))
            except ValueError:
                days = ()
            if not days or any(not 1 <= x <= 31 for x in days) or (freq == "semimonthly" and len(days) != 2):
                errors.append("Ausführungstag 1–31 angeben" + (" (zwei verschiedene Tage)." if freq == "semimonthly"
                                                                  else "."))
        funding = "external" if form.get("funding") == "external" else "cash"
        if errors or start is None or amount is None:
            return None, errors
        key = f"manual|{account}|{asset_id}|{datetime.now(UTC).strftime('%Y%m%d%H%M%S%f')}"
        stamp = iso(datetime.now(UTC))
        decimals = 8 if getattr(info, "asset_class", "") == "crypto" else 6
        self.db.x(
            """INSERT INTO plan(key, account, asset_id, freq, days_json, weekday, time_local, date_only, amount_eur,
                   fee_eur, qty_decimals, funding_asset, funding, weekend_shift, executions, first_date, last_date,
                   next_due, confidence, status, enabled, detected_at, updated_at, origin, start_date, end_date)
               VALUES (?,?,?,?,?,?,'12:00',1,?,?,?,?,?,1,0,?,?,NULL,'hoch','active',1,?,?,'manual',?,?)""",
            (key, account, asset_id, freq, str(list(days)), start.weekday() if freq in DAY_STEP else None,
             str(amount.quantize(CENT)), str(fee.quantize(CENT)), decimals, "EUR", funding, start.isoformat(),
             start.isoformat(), stamp, stamp, start.isoformat(), end.isoformat() if end else None))
        self.update()
        self.reconcile()
        return key, []

    def delete_manual(self, key: str, with_confirmed: bool = False) -> bool:
        """Angelegten Plan löschen: offene Schätzungen entfallen; freigegebene bleiben als Buchungen, außer
        ``with_confirmed`` (dann verworfen – im Verlauf sichtbar). Erkannte Pläne lassen sich nur deaktivieren.

        Bleiben freigegebene Buchungen, wird der Plan nur ausgeblendet (Status ``deleted``, 0.124.1): Der
        Import-Abgleich behandelt sie dann weiter als Ergänzung (nie „fehlt im Import“) und die Erkennung macht aus
        ihnen keinen neuen Plan. Ohne verbleibende Buchungen wird die Zeile entfernt."""
        row = self.db.q1("SELECT * FROM plan WHERE key=? AND origin='manual' AND status!='deleted'", (key,))
        if row is None:
            return False
        stamp = iso(datetime.now(UTC))
        with self.db.transaction() as c:
            c.execute("DELETE FROM tx_estimate WHERE plan_key=? AND status='estimated'", (key,))
            if with_confirmed:
                c.execute("UPDATE tx_estimate SET status='dismissed', note='Sparplan gelöscht', updated_at=? "
                          "WHERE plan_key=? AND status='confirmed'", (stamp, key))
            kept = c.execute("SELECT COUNT(*) FROM tx_estimate WHERE plan_key=? AND status='confirmed'",
                             (key,)).fetchone()[0]
            if kept:
                c.execute("UPDATE plan SET status='deleted', enabled=0, next_due=NULL, updated_at=? WHERE id=?",
                          (stamp, row["id"]))
            else:
                c.execute("DELETE FROM plan WHERE id=?", (row["id"],))
        self.ctx.invalidate_overlay()
        return True

    def detected_for(self, account: str, asset_id: str) -> Any:
        """Laufender erkannter Plan für Konto und Position (Hinweis vor dem Anlegen eines zweiten)."""
        return self.db.q1("SELECT * FROM plan WHERE origin='detected' AND status='active' AND account=? AND asset_id=?",
                          (account, asset_id))

    def set_enabled(self, key: str, value: str) -> None:
        enabled = None if value == "auto" else (1 if value == "on" else 0)
        self.db.x("UPDATE plan SET enabled=?, updated_at=? WHERE key=?", (enabled, iso(datetime.now(UTC)), key))
        row = self.db.q1("SELECT * FROM plan WHERE key=?", (key,))
        if row is not None and self._plan_enabled(row):
            # zuvor wegen Deaktivierung zurückgezogene Schätzungen neu erzeugen lassen
            self.db.x("DELETE FROM tx_estimate WHERE plan_key=? AND status='dismissed' AND note='Sparplan deaktiviert'",
                      (key,))
        self.update()

    def set_amount(self, key: str, amount: Decimal | None) -> None:
        stamp = iso(datetime.now(UTC))
        self.db.x("UPDATE plan SET user_amount=?, updated_at=? WHERE key=?",
                  (str(amount.quantize(CENT)) if amount else None, stamp, key))
        row = self.db.q1("SELECT * FROM plan WHERE key=?", (key,))
        if row is None:
            return
        new_amount = _dec(row["user_amount"]) if row["user_amount"] else _dec(row["amount_eur"])
        for r in self.db.q("SELECT * FROM tx_estimate WHERE plan_key=? AND status='estimated' AND user_edited=0",
                           (key,)):
            qty, value = self._estimate_values(new_amount, _dec(r["price_eur"]), int(row["qty_decimals"]))
            self.db.x("UPDATE tx_estimate SET qty=?, value_eur=?, updated_at=? WHERE id=?",
                      (str(qty), str(value.quantize(CENT)), stamp, r["id"]))
        self.ctx.invalidate_overlay()

    # -- Anzeige & Export -------------------------------------------------------------------------------
    def plans(self) -> list[dict[str, Any]]:
        out = []
        for r in self.db.q("SELECT * FROM plan WHERE status!='deleted' "  # gelöschte angelegte Pläne (0.124.1)
                           "ORDER BY status='ended', status='paused', account, asset_id"):
            d = dict(r)
            days = [int(x) for x in (r["days_json"] or "[]").strip("[]").split(",") if x.strip()]
            if r["freq"] in ("weekly", "biweekly") and r["weekday"] is not None:
                d["label"] = f"{FREQS.get(r['freq'], r['freq'])} ({WEEKDAYS[int(r['weekday'])]})"
            elif days:
                d["label"] = f"{FREQS.get(r['freq'], r['freq'])} am " + " und ".join(f"{x}." for x in days)
            else:
                d["label"] = FREQS.get(r["freq"], r["freq"])
            d["effective_enabled"] = self._plan_enabled(r)
            d["amount"] = _dec(r["user_amount"]) if r["user_amount"] else _dec(r["amount_eur"])
            out.append(d)
        return out

    def estimates(self, statuses: tuple[str, ...], limit: int = 500) -> list[dict[str, Any]]:
        ph = ",".join("?" * len(statuses))
        rows = self.db.q(f"SELECT * FROM tx_estimate WHERE status IN ({ph}) ORDER BY ts_utc DESC, id DESC LIMIT ?",
                         (*statuses, limit))
        out = []
        tz = local_tz()
        refs: dict[tuple[str, str], tuple[Decimal, date]] | None = None
        for r in rows:
            d = dict(r)
            ts = parse_iso(r["ts_utc"])
            d["local"] = ts.astimezone(tz) if ts else None
            d["qty_d"], d["price_d"] = _dec(r["qty"]), _dec(r["price_eur"])
            d["value_d"], d["fee_d"] = _dec(r["value_eur"]), _dec(r["fee_eur"])
            d["status_label"] = STATUS_LABEL.get(r["status"], r["status"])
            d["price_warn"] = None
            if r["status"] in ACTIVE and not r["user_edited"] and d["price_d"] > 0:
                if refs is None:
                    base = self.ctx.recorded_portfolio()
                    refs = self._ref_prices(base) if base is not None else {}
                ref = refs.get((r["account"], r["asset_id"]))
                if ref is not None and ref[0] > 0:
                    ratio = d["price_d"] / ref[0]
                    if ratio > PRICE_JUMP or ratio < 1 / PRICE_JUMP:
                        d["price_warn"] = {"ref": ref[0], "date": ref[1], "ratio": ratio}
            out.append(d)
        return out

    def export_csv(self, statuses: tuple[str, ...] = ("confirmed",)) -> str:
        """Buchungen im Format von transactions.csv (zur Übernahme in den kuratierten Import)."""
        cols = TX_COLUMNS
        buf = io.StringIO(newline="")
        w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        for r in reversed(self.estimates(statuses, limit=10000)):
            external = r["funding"] == "external" or not r["funding_asset"]
            fee = r["fee_d"]
            w.writerow({
                "tx_id": r["tx_id"], "datetime": r["ts_utc"], "type": "buy", "tag": "",
                "from_account": "" if external else r["account"], "from_asset": "" if external else r["funding_asset"],
                "from_qty": "" if external else r["value_eur"],
                "to_account": r["account"], "to_asset": r["asset_id"], "to_qty": r["qty"],
                "fee_asset": r["funding_asset"] if (fee and not external) else "",
                "fee_qty": str(fee) if (fee and not external) else "",
                "fee_eur": str(fee) if fee else "", "value_eur": r["value_eur"], "orig_price": r["price_eur"],
                "orig_ccy": "EUR", "source": "portfolia-sparplan", "source_ref": r["plan_key"], "flag": "",
                "note": f"Sparplan ({r['status_label']})", "related_asset": "",
            })
        return buf.getvalue()


def plan_service(ctx: Any) -> PlanService:
    svc = getattr(ctx, "_plan_service", None)
    if svc is None:
        svc = PlanService(ctx)
        ctx._plan_service = svc
    return svc
