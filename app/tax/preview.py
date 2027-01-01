"""Verkaufsvorschau und Freistellungsauftrag (0.126.0) – liest die Rechnung des Regelwerks, ändert sie nicht.

* **Freistellungsauftrag** (FSA): ein Betrag für die Depots mit inländischem Steuerabzug (Einstellung
  ``tax.freistellungsauftrag``; leer = voller Sparer-Pauschbetrag laut Veranlagung). „Verbraucht“ ist die
  Bemessungsgrundlage dieser Depots im laufenden Jahr laut Portfolia (vor Pauschbetrag), höchstens der Auftrag.
* **Verkaufsvorschau** (Positionsdetail): Die Stückzahl wird – wie im Regelwerk – nach FIFO aus den Lots genommen
  (je Konto, wenn das Regelwerk walletbezogen rechnet, sonst über alle Konten).
  - **Kryptowerte (§ 23 EStG):** je Teil Haltefrist nach dem Regelwerk; steuerpflichtige Gewinne kommen zum Saldo des
    laufenden Jahres, Freigrenze/Verlustvortrag wie im Regelwerk. Steuer nur mit eingetragenem Grenzsteuersatz.
  - **Wertpapiere (§ 20 EStG):** Gewinn nach Abzug früherer Vorabpauschalen, Topf nach Wertpapierart (Aktien,
    Fonds mit Teilfreistellung, Sonstige). Die Steuer ist der Unterschied der Abgeltungsteuer (inkl. Soli und
    Kirchensteuer laut Steuer-Optionen) des laufenden Jahres mit und ohne den Verkauf – mit der Formel des Regelwerks
    (``_pot``). Inland: gegen den Freistellungsauftrag; Ausland: gegen den Rest des Pauschbetrags.
  Nicht enthalten: Verlusttöpfe der Bank aus anderen Quellen, Verkaufskosten, Stückzinsen. Keine Steuerberatung.
"""

from __future__ import annotations

import copy
import logging
from collections import defaultdict
from decimal import Decimal
from typing import Any

from app.tax.base import Meter
from app.util.timeutil import today_local

log = logging.getLogger(__name__)
ZERO = Decimal(0)


def _d(v: Any) -> Decimal:
    if v is None or v == "":
        return ZERO
    return v if isinstance(v, Decimal) else Decimal(str(v))


def fsa_amount(settings: Any, pb_total: Decimal) -> tuple[Decimal, bool]:
    """Eingetragener Freistellungsauftrag (höchstens der Pauschbetrag), sonst der volle Pauschbetrag;
    zweiter Wert: Eintrag lag über dem Pauschbetrag."""
    raw = settings.get("tax.freistellungsauftrag")
    if raw in (None, ""):
        return pb_total, False
    v = max(ZERO, _d(raw))
    return min(v, pb_total), v > pb_total


def _pb_total(P: dict[str, Any], o: dict[str, Any]) -> Decimal:
    return _d(P["capital"]["sparer_pauschbetrag_joint" if o.get("joint") else "sparer_pauschbetrag_single"])


def _pot_with_allowance(pack: Any, kinds: tuple[str, ...], k: dict[str, Any], o: dict[str, Any], P: dict[str, Any],
                        allowance: Decimal) -> dict[str, Any]:
    """``_pot`` des Regelwerks mit einem vorgegebenen verfügbaren Pauschbetrag (FSA bzw. Rest). Inland ohne
    Verlustvorträge aus der Erklärung (die Bank rechnet mit ihren eigenen Töpfen), Ausland mit ihnen."""
    o2 = {**o, "pauschbetrag_used": max(ZERO, _pb_total(P, o) - allowance)}
    if kinds == ("domestic",):
        o2.update(loss_cf_kap_shares=0, loss_cf_kap_other=0)
    return pack._pot(kinds, k, o2, P)


def capital_status(pack: Any, res: Any, settings: Any) -> dict[str, Any] | None:
    """Freistellungsauftrag im Jahr von ``res``: Betrag, verbraucht (Inland), übrig; Rest des Pauschbetrags fürs
    Ausland."""
    if res is None or not hasattr(pack, "_pot"):
        return None
    k = (res.data or {}).get("capital")
    if not k or "B" not in k:
        return None
    o, P = res.options, pack.p(res.year)
    total = _pb_total(P, o)
    fsa, over = fsa_amount(settings, total)
    dom = _pot_with_allowance(pack, ("domestic",), k, o, P, ZERO)
    used = min(fsa, dom["base"])
    return {"year": res.year, "pb_total": total, "fsa": fsa, "fsa_over": over,
            "fsa_set": settings.get("tax.freistellungsauftrag") not in (None, ""), "used": used, "left": fsa - used,
            "ratio": float(used / fsa) if fsa > 0 else (1.0 if used > 0 else 0.0), "domestic_base": dom["base"],
            "exceeded": dom["base"] > fsa, "rest_foreign": max(ZERO, total - used), "joint": bool(o.get("joint")),
            "church": _d(o.get("church_tax") or 0),
            "meter": Meter("fsa", f"Freistellungsauftrag {res.year}", dom["base"], fsa, kind="freibetrag",
                           note="Erträge der Depots mit inländischem Steuerabzug laut Portfolia, ohne Verlusttöpfe "
                                "der Bank aus Vorjahren")}


def _lots(led: Any, asset_id: str, account: str | None, per_account: bool) -> list[Any]:
    lots = led.lots_for(asset_id, account if per_account else None)
    return sorted((x for x in lots if x.qty > 0), key=lambda x: x.sort_key())


def _take(lots: list[Any], qty: Decimal) -> tuple[list[dict[str, Any]], Decimal]:
    """FIFO: Teile (Lot, Menge, anteilige Kosten); Rest, falls die Lots nicht reichen."""
    parts, rest = [], qty
    for lot in lots:
        if rest <= 0:
            break
        q = min(rest, lot.qty)
        parts.append({"lot": lot, "qty": q, "cost": lot.cost * q / lot.qty if lot.qty else ZERO})
        rest -= q
    return parts, max(ZERO, rest)


def crypto_taxable(net_x: Decimal, fg: Decimal, fg_mode: str, lcf: Decimal) -> Decimal:
    """Steuerpflichtiger Betrag nach Freigrenze und Verlustvortrag – dieselbe Regel wie ``_crypto`` im Regelwerk."""
    if net_x <= 0 or net_x < fg:
        taxable = ZERO
    elif fg_mode == "freibetrag":
        taxable = net_x - fg
    else:
        taxable = net_x
    return max(ZERO, taxable - lcf) if taxable > 0 else ZERO


def sale_preview(ctx: Any, asset_id: str, qty: Decimal, price: Decimal | None, account: str | None,
                 marginal_rate: Decimal | None) -> dict[str, Any]:
    from app.tax.service import tax_service

    svc = tax_service(ctx)
    pack: Any = svc.pack()
    opts = svc.options(pack)
    today = today_local()
    year = today.year
    _pack, inp, res = svc.compute(year)
    if inp is None or res is None:
        return {"error": "Keine Steuerdaten (Import fehlt)."}
    a = inp.pf.assets.get(asset_id)
    if a is None:
        return {"error": "Position nicht gefunden."}
    per_account = pack.engine_options(ctx.engine_options(), opts, []).scope == "account"
    led = inp.ledger
    held_by_acc: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for lot in led.lots_for(asset_id):
        if lot.qty > 0:
            held_by_acc[lot.account] += lot.qty
    accounts = sorted(held_by_acc, key=lambda x: -held_by_acc[x])
    if per_account and (account is None or account not in held_by_acc):
        account = accounts[0] if accounts else None
    lots = _lots(led, asset_id, account, per_account)
    held = sum((x.qty for x in lots), ZERO)
    if price is None:
        price = inp.current_prices.get(asset_id)
    if price is None:
        return {"error": "Kein aktueller Kurs – bitte Verkaufspreis angeben.", "accounts": accounts, "held": held}
    capped = qty > held
    qty = min(qty, held) if qty > 0 else held
    parts, missing = _take(lots, qty)
    P = pack.p(year)
    base = {"asset": a.name, "year": year, "qty": qty, "price": price, "proceeds": qty * price, "held": held,
            "account": account, "accounts": [{"name": x, "qty": held_by_acc[x]} for x in accounts],
            "per_account": per_account, "missing_qty": missing, "capped": capped, "pack": pack.name}
    rows = []
    if a.is_crypto:
        taxable_gain = free_gain = ZERO
        for p in parts:
            lot = p["lot"]
            proceeds = p["qty"] * price
            gain = proceeds - p["cost"]
            free_from = pack.holding_end(a, lot.acq_date) if lot.origin != "phantom" else None
            taxable = free_from is None or today < free_from
            if taxable:
                taxable_gain += gain
            else:
                free_gain += gain
            rows.append({"acq": lot.acq_date, "qty": p["qty"], "cost": p["cost"], "proceeds": proceeds, "gain": gain,
                         "free_from": free_from, "taxable": taxable, "account": lot.account})
        c = (res.data or {}).get("crypto") or {}
        net_x, fg, mode, lcf = _d(c.get("net_x")), _d(c.get("freigrenze")), str(c.get("fg_mode") or "freigrenze"), \
            _d(c.get("lcf"))
        before = crypto_taxable(net_x, fg, mode, lcf)
        after = crypto_taxable(net_x + taxable_gain, fg, mode, lcf)
        nxt = sorted({r["free_from"] for r in rows if r["taxable"] and r["free_from"]})
        out = {**base, "kind": "crypto", "rows": rows, "taxable_gain": taxable_gain, "free_gain": free_gain,
               "year_net_before": net_x, "year_net_after": net_x + taxable_gain, "freigrenze": fg, "fg_mode": mode,
               "lcf": lcf, "taxable_before": before, "taxable_after": after, "delta_taxable": after - before,
               "next_free": nxt[0] if nxt else None, "rate": marginal_rate,
               "tax": (after - before) * marginal_rate / 100 if marginal_rate is not None else None}
        if missing:
            out["note"] = "Die Lots reichen nicht für die ganze Menge (Fehlbestand) – gerechnet mit dem Vorhandenen."
        return out
    if not a.is_security:
        return {**base, "error": "Für diese Position gibt es keine Steuervorschau (weder Kryptowert noch Wertpapier)."}
    if not hasattr(pack, "_pot") or "B" not in ((res.data or {}).get("capital") or {}):
        return {**base, "error": "Das aktive Regelwerk bietet keine Vorschau für Kapitalerträge."}
    from app.tax.packs.de import FUND_TYPES, _Vp

    t = inp.asset_types.get(asset_id) or "share"
    kind = inp.account_kinds.get(account or (parts[0]["lot"].account if parts else ""), "domestic")
    kind = kind if kind in ("domestic", "foreign") else "domestic"
    vp = _Vp(pack, inp)
    tf = _d(P["capital"]["teilfreistellung"].get(t, 0)) if t in FUND_TYPES else ZERO
    gain_total = vp_total = ZERO
    for p in parts:
        lot = p["lot"]
        proceeds = p["qty"] * price
        ded = p["qty"] * vp.accumulated(asset_id, lot.acq_date, year) if t in FUND_TYPES and lot.acq_date else ZERO
        gain = proceeds - p["cost"] - ded
        gain_total += gain
        vp_total += ded
        rows.append({"acq": lot.acq_date, "qty": p["qty"], "cost": p["cost"], "proceeds": proceeds, "vp": ded,
                     "gain": gain, "account": lot.account})
    k = res.data["capital"]
    o = res.options
    st = capital_status(pack, res, ctx.settings) or {}
    # Inland: der Freistellungsauftrag fürs ganze Jahr (die Erträge des Jahres stecken schon im Topf);
    # Ausland: was vom Pauschbetrag nach dem Inland übrig bleibt (Erklärung)
    avail = _d(st.get("fsa")) if kind == "domestic" else _d(st.get("rest_foreign", _pb_total(P, o)))
    k2 = {**k, "B": copy.deepcopy(k["B"])}
    b = k2["B"][kind]
    if t == "share":
        b["share_gain" if gain_total >= 0 else "share_loss"] += gain_total
    elif t in FUND_TYPES:
        b["fund_gain"] = {**b["fund_gain"], t: b["fund_gain"].get(t, ZERO) + gain_total}
    else:
        b["other_gain" if gain_total >= 0 else "other_loss"] += gain_total
    kinds = (kind,)
    pot0 = _pot_with_allowance(pack, kinds, k, o, P, avail)
    pot1 = _pot_with_allowance(pack, kinds, k2, o, P, avail)

    def tax_of(x: dict[str, Any]) -> Decimal:
        return _d(x["est"]) + _d(x["soli"]) + _d(x["kist"])

    return {**base, "kind": "security", "type": t, "tax_kind": kind, "rows": rows, "gain": gain_total,
            "vp": vp_total, "teilfreistellung": tf, "taxable_gain": gain_total * (1 - tf),
            "allowance_before": pot0["pb_left"] - pot0["pb_used"],
            "allowance_after": pot1["pb_left"] - pot1["pb_used"],
            "tax_before": tax_of(pot0), "tax_after": tax_of(pot1), "tax": tax_of(pot1) - tax_of(pot0),
            "share_carry_after": pot1["share_carry"], "other_carry_after": pot1["other_carry"],
            "church": _d(o.get("church_tax") or 0), "fsa": st}
