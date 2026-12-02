"""Automatic re-searching for job alerts.

Every ``ALERT_CHECK_INTERVAL_MINUTES`` the scheduler starts a RUN for each user who has job
alerts on with a check interval (``check_every_hours`` > 0), whose last search started at
least that long ago and who has no search running. When that RUN finishes the orchestrator
emails any new matching jobs (see ``job_alerts.after_search``).

TASK_BACKEND=inprocess: an asyncio task inside the API process (started in ``main.lifespan``).
TASK_BACKEND=celery:    the ``jobhunt.alert_check`` Celery beat task.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import db as dbmod
from app.config import get_settings
from app.models import CandidateProfile, SearchSession, User
from app.services.job_alerts import alert_settings
from app.services.search_service import SearchConflict, create_session, reap_stale

log = logging.getLogger(__name__)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


async def due_user_ids(db: AsyncSession, now: datetime | None = None) -> list[int]:
    now = now or datetime.now(timezone.utc)
    users = (await db.execute(select(User).join(CandidateProfile, CandidateProfile.user_id == User.id)
                              .where(User.is_active.is_(True), CandidateProfile.is_active.is_(True))
                              .distinct())).scalars().all()
    due = []
    for u in users:
        cfg = alert_settings(u)
        hours = int(cfg.get("check_every_hours") or 0)
        if not cfg["enabled"] or hours <= 0:
            continue
        last = _aware((await db.execute(select(func.max(SearchSession.created_at)).where(
            SearchSession.user_id == u.id))).scalar_one_or_none())
        if last is None or now - last >= timedelta(hours=hours):
            due.append(u.id)
    return due


async def tick(session_factory: async_sessionmaker | None = None, dispatch=None) -> list[int]:
    """Start alert searches for every due user. Returns the new search session ids."""
    from app.worker.runner import dispatch_search
    dispatch = dispatch or dispatch_search
    Session = session_factory or dbmod.session_factory()
    started: list[int] = []
    async with Session() as db:
        await reap_stale(db)
        await db.commit()
        for uid in await due_user_ids(db):
            try:
                sess = await create_session(db, uid, {"trigger": "alert"})
            except SearchConflict:
                continue
            started.append(sess.id)
    for sid in started:
        dispatch(sid)
    if started:
        log.info("Job alerts: started %s scheduled search(es)", len(started))
    return started


async def scheduler_loop() -> None:
    interval = max(1, get_settings().alert_check_interval_minutes) * 60
    await asyncio.sleep(30)  # let the app finish starting up
    while True:
        try:
            await tick()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the scheduler must survive any single failure
            log.exception("job alert scheduler tick failed")
        try:  # keep the "new startups" list fresh (once a day; cheap, free public sources)
            from app.services.startup_discovery import refresh_if_stale
            await refresh_if_stale(dbmod.SessionLocal)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("startup refresh failed")
        await asyncio.sleep(interval)


async def tick_own_engine() -> int:
    """Celery beat entry point (inside ``asyncio.run``): uses a loop-local DB engine."""
    from sqlalchemy.ext.asyncio import AsyncSession as _AS
    engine = dbmod._make_engine(get_settings().database_url)
    try:
        return len(await tick(async_sessionmaker(engine, expire_on_commit=False, class_=_AS)))
    finally:
        await engine.dispose()
