"""Job für den risikofreien Zins (€STR, EZB) – eigenes Modul, damit die Berechnung ohne den Scheduler importierbar
bleibt (keine Importschleife über ``app.jobs``)."""

from __future__ import annotations

from apscheduler.triggers.cron import CronTrigger

from app.analytics.riskfree import fetch
from app.jobs.scheduler import Scheduler, extra_jobs, startup_job


@extra_jobs
def _register(s: Scheduler) -> None:
    # €STR erscheint gegen 08:00 Uhr für den Vortag
    s.register("riskfree_ecb", lambda ctx, force=False: fetch(ctx, force), CronTrigger(hour=9, minute=20))


startup_job("riskfree_ecb", 40)
