"""Marktlage 0.124 – Parser mit gespeicherten Beispielantworten (FRED, alternative.me, DefiLlama, Cboe),
Einheitenprüfung (abweichende Metadaten → Reihe fehlerhaft, keine Zahlen), Abruf mit Netz-Attrappe, Point-in-time."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

import httpx
import pytest

from app.context import AppContext
from app.marktlage import sources as S

DATA = Path(__file__).resolve().parent / "data" / "marktlage"


def _read(name: str) -> str:
    return (DATA / name).read_text(encoding="utf-8")


def test_parse_fred_csv_skips_missing():
    pts = S.parse_fred_csv(_read("fred_dcoilwtico.csv"))
    assert pts[0] == ("1986-01-02", 25.56)
    assert ("1986-01-31", 0.0) not in pts and all(d != "1986-01-31" for d, _ in pts)  # leerer Wert übersprungen
    assert pts[-1] == ("2026-12-01", 86.72)
    assert S.parse_fred_csv("observation_date,X\n2026-01-01,.\n2026-01-02,1.5\n") == [("2026-01-02", 1.5)]
    with pytest.raises(ValueError):
        S.parse_fred_csv("")


def test_units_check_against_metadata():
    meta = json.loads(_read("fred_graph_rrpontsyd.json"))
    S.check_units("RRPONTSYD", S.units_from_graph(meta))  # „Billions of US Dollars“ passt
    with pytest.raises(S.UnitMismatch):
        S.check_units("RRPONTSYD", "Millions of US Dollars")
    with pytest.raises(S.UnitMismatch):
        S.check_units("WALCL", None)
    S.check_units("WALCL", "Millions of U.S. Dollars")
    S.check_units("WALCL", "Millions of US Dollars")  # Schreibweise U.S./US gleichwertig
    assert S.units_from_api({"seriess": [{"units": "Percent"}]}) == "Percent"


def test_published_rule_for_gdp_and_cfnai():
    assert S.published_for("GDP", "2026-07-01") == "2026-10-30"  # Quartalsende 30.09. + 30 Tage
    assert S.published_for("CFNAI", "2026-10-01") == "2026-11-25"  # Monatsende 31.10. + 25 Tage
    assert S.published_for("DGS10", "2026-12-03") == "2026-12-03"


def test_parse_fng_with_german_classes():
    vals, cls = S.parse_fng(json.loads(_read("fng.json")))
    assert vals[0] == ("2018-02-01", 52.0) and vals[-1][1] == 9.0
    assert cls[vals[-1][0]] == "extreme Angst" and cls["2018-02-01"] == "neutral"


def test_parse_stablecoins_usd_only():
    pts = S.parse_stablecoins(json.loads(_read("stablecoins.json")))
    assert len(pts) == 3 and pts[-1][1] == pytest.approx(278887668134.73)  # nur peggedUSD, fehlerhafte Zeile weg
    with pytest.raises(ValueError):  # 0.124.1: unerwartete Antwortform ist ein Quellenfehler
        S.parse_stablecoins({"not": "a list"})


def test_parse_cboe_daily_and_archive():
    assert S.parse_cboe_daily(_read("cboe_daily.html")) == pytest.approx(0.91)
    assert S.parse_cboe_daily("<html>nichts</html>") is None
    arc = S.parse_cboe_archive(_read("cboe_totalpc.csv"))
    assert arc[0] == ("2006-11-01", 0.91) and arc[-1] == ("2019-10-04", 1.05) and len(arc) == 8


def test_fred_due_rules(db):
    class Ctx:
        pass

    S.store_points(db, "fred:CFNAI", [("2026-10-01", 0.1)], "fred")
    s = S.FRED["CFNAI"]
    assert S.fred_due(db, s, date(2026, 11, 10)) is False  # 01.10. + 31 + 14 Tage = 15.11.
    assert S.fred_due(db, s, date(2026, 11, 15)) is True
    assert S.fred_due(db, S.FRED["DGS10"], date(2026, 11, 10)) is True  # Tagesreihen immer


@pytest.fixture
def ctx(config):
    c = AppContext(replace(config, demo_mode=False))
    c.startup()
    yield c
    c.shutdown()


def _fred_handler(units: str, seen: list[str]):
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        if req.url.path.endswith("/graph/api/series/"):
            return httpx.Response(200, json={"chart_series": [{"series_objects": {"a": {"units": units}}}]})
        if req.url.path.endswith("fredgraph.csv"):
            sid = req.url.params["id"]
            return httpx.Response(200, text=f"observation_date,{sid}\n2026-04-01,.\n2026-07-01,100\n2026-10-01,101\n")
        return httpx.Response(404)
    return handler


def test_fetch_with_wrong_units_marks_series_bad(ctx):
    seen: list[str] = []
    ctx.http = httpx.Client(transport=httpx.MockTransport(_fred_handler("Thousands of Bananas", seen)))
    res = S.Fetcher(ctx).fred(only=["WALCL"], force=True)
    assert "WALCL" in res["failed"] and "Einheit" in res["failed"]["WALCL"]
    assert ctx.db.scalar("SELECT COUNT(*) FROM macro_series WHERE series='fred:WALCL'") == 0  # keine falschen Zahlen
    assert ctx.db.get_state("marktlage.bad.fred:WALCL")
    from app.marktlage.service import Data, card_net

    assert card_net(Data(ctx), date(2026, 12, 5))["status"] == "error"
    st = ctx.db.q1("SELECT last_error FROM source_status WHERE source_id='fred:WALCL'")
    assert "Einheit" in st["last_error"]


def test_fetch_stores_points_with_published_and_only_ids_in_urls(ctx):
    seen: list[str] = []
    ctx.http = httpx.Client(transport=httpx.MockTransport(_fred_handler("Billions of Dollars", seen)))
    res = S.Fetcher(ctx).fred(only=["GDP"], force=True)
    assert res["ok"] == ["GDP"]
    rows = ctx.db.q("SELECT date, value, published FROM macro_series WHERE series='fred:GDP' ORDER BY date")
    assert [tuple(r) for r in rows] == [("2026-07-01", 100.0, "2026-10-30"), ("2026-10-01", 101.0, "2027-01-30")]
    assert all("id=GDP" in u for u in seen) and not any("api_key" in u for u in seen)
    assert ctx.db.get_state("marktlage.bad.fred:GDP") is None


def test_fetch_with_api_key_uses_official_api(ctx):
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        if req.url.path.endswith("/fred/series"):
            return httpx.Response(200, json={"seriess": [{"units": "Percent"}]})
        if req.url.path.endswith("/fred/series/observations"):
            return httpx.Response(200, json={"observations": [{"date": "2026-12-03", "value": "4.12"},
                                                              {"date": "2026-12-04", "value": "."}]})
        return httpx.Response(404)

    ctx.config = replace(ctx.config, secrets=replace(ctx.config.secrets, fred_api_key="k" * 32))
    ctx.http = httpx.Client(transport=httpx.MockTransport(handler))
    assert S.Fetcher(ctx).fred(only=["DGS10"], force=True)["ok"] == ["DGS10"]
    assert seen == ["/fred/series", "/fred/series/observations"]
    assert ctx.db.scalar("SELECT value FROM macro_series WHERE series='fred:DGS10'") == 4.12


def test_other_sources_isolated_failures(ctx, monkeypatch):
    monkeypatch.setattr(S, "today_local", lambda: date(2026, 12, 5))  # Samstag → Freitag 04.12. (Beispielseite)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.alternative.me":
            return httpx.Response(200, text=_read("fng.json"))
        if req.url.host == "stablecoins.llama.fi":
            return httpx.Response(500)
        if req.url.host == "www.cboe.com":
            return httpx.Response(200, text=_read("cboe_daily.html"))
        return httpx.Response(404)

    ctx.http = httpx.Client(transport=httpx.MockTransport(handler))
    f = S.Fetcher(ctx)
    f._get = lambda url, **kw: S.request_with_retry(ctx.http, "GET", url, retries=0, sleep=lambda s: None, **kw)
    assert f.fng() == 4
    assert ctx.db.get_state("marktlage.fng_class")["class"] == "extreme Angst"
    assert f.stablecoins() == 0  # Ausfall bleibt auf die Quelle beschränkt
    assert f.cboe_today() == pytest.approx(0.91)
    st = {r["source_id"]: r["last_error"] for r in ctx.db.q("SELECT source_id, last_error FROM source_status")}
    assert st["alternative.me:fng"] is None and st["defillama:stablecoins"] and st["cboe:putcall"] is None
