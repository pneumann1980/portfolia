"""0.122.3 – KI nur, wenn die Einstellung es erlaubt: Knopf-Aufträge sind nach einem Versuch erledigt (vorher liefen
fehlgeschlagene Aufträge alle 12 h bzw. bei jeder Störung erneut – auch bei „Nur per Knopf“), Zuordnung jeder
KI-Aufgabe zu ihrem Modell, Platzhalterbild statt Fehlerbild."""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.context import AppContext
from app.news import ai as A
from app.news import aiplan
from app.news.analysis import TRANSIENT_ATTEMPTS, AnalysisService, error_info
from app.util.timeutil import iso
from tests.test_news_intel import FakeGateway, add_item, echo_answers, gem_ok, gemini_ctx, store_content

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.now(UTC)
GOOD_VIDEO = {"zusammenfassung": "Der Sprecher erwartet steigende Kurse bei Bitcoin in den nächsten Wochen.",
              "kernaussagen": [{"aussage": f"Aussage {i} zum Markt und zu Bitcoin.", "stelle": "0:10"}
                               for i in range(4)],
              "stimmung": "positiv", "konfidenz": 0.8}


@pytest.fixture
def ctx(config):
    c = AppContext(config)
    c.startup()
    yield c
    c.shutdown()


class VideoGateway(FakeGateway):
    def model_for(self, task="news"):
        return {"video": "gemini-3.6-flash"}.get(task, "gemini-3.5-flash-lite")

    def generate(self, system, user, schema, max_tokens, json_mode=False, **kw):
        n = len(self.calls)
        try:
            return super().generate(system, user, schema, max_tokens, json_mode, **kw)
        finally:
            self.calls[n].update(task=kw.get("task"))


def _video(ctx, *, days=0.0):
    vid = add_item(ctx, "Marktausblick der Woche", f"https://youtube.com/watch?v=v{days}", kind="video",
                   hours=24 * days + 1)
    store_content(ctx, vid, text="Transkript Absatz eins mit Inhalt.\n\nZwei.", reason="transcript:de")
    return vid


def _age(ctx, iid, minutes):
    ctx.db.x("UPDATE news_analysis SET analyzed_at=? WHERE item_id=?",
             (iso(datetime.now(UTC) - timedelta(minutes=minutes)), iid))


def _order(ctx, iid, minutes_ago=1):
    ctx.db.x("UPDATE news_item SET tr_requested_at=? WHERE id=?",
             (iso(datetime.now(UTC) - timedelta(minutes=minutes_ago)), iid))


def _video_calls(gw):
    return [c for c in gw.calls if c.get("task") == "video"]


# ---- Videos „Nur per Knopf“ ----------------------------------------------------------------------------------------

def test_manual_videos_never_analyzed_without_order(ctx):
    ctx.settings.set("news.ai_videos", "manual")
    _video(ctx)
    gw = VideoGateway(GOOD_VIDEO)
    AnalysisService(ctx, gw).run()
    assert _video_calls(gw) == []


def test_failed_order_is_not_retried_by_itself(ctx):
    ctx.settings.set("news.ai_videos", "manual")
    vid = _video(ctx, days=3)
    _order(ctx, vid, minutes_ago=60 * 24 * 2)  # vor zwei Tagen gedrückt
    gw = VideoGateway({"unbrauchbar": True})
    svc = AnalysisService(ctx, gw)
    svc.run()
    assert len(_video_calls(gw)) == 1  # ein Versuch …
    _age(ctx, vid, 60 * 13)
    assert svc.video_candidates(10) == []  # … danach nicht mehr von selbst (vorher: alle 12 h, ohne Ende)
    svc.run()
    assert len(_video_calls(gw)) == 1
    states = __import__("app.news.module", fromlist=["transcript_states"]).transcript_states(ctx, [vid])
    assert states[vid]["state"] == "analysis_failed"


def test_transient_errors_retry_at_most_three_times(ctx):
    ctx.settings.set("news.ai_videos", "manual")
    vid = _video(ctx)
    _order(ctx, vid)
    gw = VideoGateway(A.AiUnavailable("Zeitüberschreitung"))
    svc = AnalysisService(ctx, gw)
    for i in range(1, TRANSIENT_ATTEMPTS + 2):
        svc.run()
        assert len(_video_calls(gw)) == min(i, TRANSIENT_ATTEMPTS)
        _age(ctx, vid, 21)  # Abstand zwischen zwei Versuchen: 20 Minuten
    row = ctx.db.q1("SELECT result_json FROM news_analysis WHERE item_id=?", (vid,))
    assert error_info(row["result_json"]) == ("unavailable", TRANSIENT_ATTEMPTS)
    _age(ctx, vid, 60 * 24)
    assert svc.video_candidates(10) == []  # auch Tage später nicht


def test_retry_waits_twenty_minutes(ctx):
    ctx.settings.set("news.ai_videos", "manual")
    vid = _video(ctx)
    _order(ctx, vid)
    svc = AnalysisService(ctx, VideoGateway(A.AiUnavailable("Serverfehler")))
    svc.run()
    assert svc.video_candidates(10) == []
    _age(ctx, vid, 21)
    assert [r["id"] for r in svc.video_candidates(10)] == [vid]


def test_pressing_again_restarts_a_finished_order(ctx):
    from app.news.module import request_transcript

    ctx.settings.set("news.ai_videos", "manual")
    vid = _video(ctx, days=3)
    _order(ctx, vid, minutes_ago=60)
    svc = AnalysisService(ctx, VideoGateway({"unbrauchbar": True}))
    svc.run()
    assert svc.video_candidates(10) == []
    request_transcript(ctx, vid)
    assert [r["id"] for r in svc.video_candidates(10)] == [vid]


def test_successful_order_not_redone_when_transcript_changes(ctx):
    ctx.settings.set("news.ai_videos", "manual")
    vid = _video(ctx, days=3)
    _order(ctx, vid, minutes_ago=60)
    gw = VideoGateway(GOOD_VIDEO)
    svc = AnalysisService(ctx, gw)
    svc.run()
    assert len(_video_calls(gw)) == 1
    ctx.db.x("UPDATE news_content SET content_hash='neu', content=content || ' Nachtrag.' WHERE item_id=?", (vid,))
    assert svc.video_candidates(10) == []  # erneuter Abruf des Transkripts löst keine neue KI-Anfrage aus


def test_favorites_mode_keeps_automatic_retry(ctx):
    vid = _video(ctx)  # Standard „Lieblingskanäle automatisch“: Fehlschlag nach 12 h erneut (wie bisher)
    svc = AnalysisService(ctx, VideoGateway({"unbrauchbar": True}))
    svc.run()
    assert svc.video_candidates(10) == []
    _age(ctx, vid, 60 * 13)
    assert [r["id"] for r in svc.video_candidates(10)] == [vid]


# ---- Artikel-Aufträge ----------------------------------------------------------------------------------------------

def test_old_article_order_runs_once(ctx):
    iid = add_item(ctx, "Ältere Meldung zu Zinsen", "https://a.example.com/alt", hours=24 * 5)
    store_content(ctx, iid, text="Der Markt bewegte sich deutlich.\n\nZweiter Absatz.")
    aiplan.request(ctx, iid)
    ctx.db.x("UPDATE news_item SET ai_requested_at=? WHERE id=?", (iso(NOW - timedelta(hours=14)), iid))
    gw = FakeGateway({"analysen": []})  # ohne verwertbares Ergebnis
    svc = AnalysisService(ctx, gw)
    svc.run(flush=True)
    assert len(gw.calls) == 1
    _age(ctx, iid, 60 * 13)
    svc.run(flush=True)
    assert len(gw.calls) == 1  # vorher alle 12 h erneut
    gemini_ctx(ctx, lambda r: gem_ok())  # Anzeige: KI eingeschaltet
    assert aiplan.item_states(ctx, [iid])[iid]["state"] == "failed"
    aiplan.request(ctx, iid)  # Knopf „erneut“
    svc.run(flush=True)
    assert len(gw.calls) == 2


def test_article_order_answer_is_stored(ctx):
    iid = add_item(ctx, "Ältere Meldung zu Zinsen", "https://a.example.com/alt2", hours=24 * 5)
    store_content(ctx, iid, text="Der Markt bewegte sich deutlich.\n\nZweiter Absatz.")
    aiplan.request(ctx, iid)
    AnalysisService(ctx, FakeGateway(echo_answers)).run(flush=True)
    gemini_ctx(ctx, lambda r: gem_ok())
    assert aiplan.item_states(ctx, [iid])[iid]["state"] == "done"
    assert AnalysisService(ctx, FakeGateway(echo_answers))._raw_candidates() == []


# ---- Zuordnung Aufgabe → Modell ------------------------------------------------------------------------------------

def _seen_models(ctx, **settings):
    seen: list[str] = []

    def handler(req):
        seen.append(req.url.path.rsplit("/", 1)[-1].split(":")[0])
        return gem_ok()

    gw = gemini_ctx(ctx, handler, **settings)
    out = {}
    for task in A.TASKS:
        gw.generate("s", "u", None, 50, json_mode=True, task=task)
        out[task] = seen[-1]
    return out


def test_free_tier_profile_routes_every_task_to_its_model(ctx):
    assert _seen_models(ctx, **{"llm.gemini_profile": "free_tier"}) == A.PROFILES["free_tier"]["models"]


def test_own_profile_routes_every_task_and_counts_per_task(ctx):
    own = {"news": "gemini-3.5-flash-lite", "events": "gemini-3.5-flash", "report": "gemini-3.6-flash",
           "discovery": "gemini-3.5-flash-lite", "video": "gemini-3.8-flash", "company": "gemini-3.6-flash",
           "community": "gemini-3.5-flash"}
    seen = _seen_models(ctx, **{"llm.gemini_profile": "eigen", "llm.task_models": own})
    assert seen == own
    rows = {(r["model"], r["task"]): r["requests"] for r in ctx.db.q("SELECT * FROM ai_model_usage")}
    assert rows == {(m, t): 1 for t, m in own.items()}


def test_single_profile_uses_one_model(ctx):
    seen = _seen_models(ctx, **{"llm.gemini_profile": "einzeln", "llm.gemini_model": "gemini-3.5-flash"})
    assert set(seen.values()) == {"gemini-3.5-flash"}


def test_every_ai_call_names_a_known_task():
    """Jeder KI-Aufruf im Code nennt seine Aufgabe – ohne Angabe liefe er still auf dem Modell der Nachrichten."""
    from app.discovery.ai import STEP_TASKS

    assert set(STEP_TASKS.values()) | {"company"} <= set(A.TASKS)
    found = []
    for path in [*(ROOT / "app" / "news").glob("*.py"), *(ROOT / "app" / "discovery").glob("*.py")]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "generate" and len(node.args) >= 4
                    and not (isinstance(node.func.value, ast.Name) and node.func.value.id == "prov")):
                continue
            kw = {k.arg: k.value for k in node.keywords}
            assert "task" in kw, f"{path.name}:{node.lineno} ohne task="
            if isinstance(kw["task"], ast.Constant):
                assert kw["task"].value in A.TASKS, f"{path.name}:{node.lineno}"
            found.append(f"{path.name}:{node.lineno}")
    assert len(found) >= 5


def test_video_model_untouched_by_other_tasks(ctx):
    """Nur Video-Kernaussagen verbrauchen das Video-Modell (Profil „Kostenbewusst optimiert“)."""
    _seen_models(ctx, **{"llm.gemini_profile": "free_tier"})
    rows = ctx.db.q("SELECT task FROM ai_model_usage WHERE model=?", (A.PROFILES["free_tier"]["models"]["video"],))
    assert [r["task"] for r in rows] == ["video"]


# ---- Platzhalterbild -----------------------------------------------------------------------------------------------

def test_placeholder_image_is_valid_svg_and_wired():
    svg = (ROOT / "app/static/img/news-placeholder.svg").read_text(encoding="utf-8")
    assert svg.lstrip().startswith("<svg") and 'viewBox="0 0 320 180"' in svg
    js = (ROOT / "app/static/js/app.js").read_text(encoding="utf-8")
    assert '"/static/img/news-placeholder.svg"' in js and 'addEventListener("error"' in js
    tpl = (ROOT / "app/templates/partials/news_items.html").read_text(encoding="utf-8")
    assert "/static/img/news-placeholder.svg" in tpl


def test_placeholder_served_for_uncached_image(config):
    from tests.test_journal import _client

    with _client(config) as c:
        ctx = c.app.state.ctx
        iid = add_item(ctx, "Bild fehlt noch", "https://n.example.com/x")
        ctx.db.x("UPDATE news_item SET image_url='https://img.example.com/x.jpg' WHERE id=?", (iid,))
        r = c.get(f"/img/news/{iid}")
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
        assert r.headers["cache-control"] == "no-store" and r.headers["x-placeholder"] == "1"
        assert c.get("/static/img/news-placeholder.svg").status_code == 200
