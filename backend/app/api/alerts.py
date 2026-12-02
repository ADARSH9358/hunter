"""Job alerts: the in-app alerts inbox, settings, optional email delivery (test, send, retry)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import get_current_user
from app.db import get_db
from app.models import AlertedJob, GmailAccount, JobAlertEmail, SearchSession, User
from app.schemas import page
from app.services import job_alerts as svc

router = APIRouter(prefix="/api/alerts", tags=["job alerts"])


class AlertSettingsIn(BaseModel):
    enabled: bool | None = None
    email_enabled: bool | None = None
    recipient_email: str | None = Field(default=None, max_length=320)
    min_score: float | None = Field(default=None, ge=0, le=100)
    max_jobs_per_email: int | None = Field(default=None, ge=1, le=50)
    max_posted_age_days: int | None = Field(default=None, ge=1, le=90)
    check_every_hours: int | None = None
    sender_account_id: int | None = None


async def _unread(db: AsyncSession, user_id: int) -> int:
    return (await db.execute(select(func.count()).select_from(JobAlertEmail).where(
        JobAlertEmail.user_id == user_id, JobAlertEmail.is_read.is_(False)))).scalar_one()


async def _owned(db: AsyncSession, user: User, alert_id: int) -> JobAlertEmail:
    a = await db.get(JobAlertEmail, alert_id)
    if a is None or a.user_id != user.id:
        raise HTTPException(404, "Alert not found")
    return a


async def _settings_out(db: AsyncSession, user: User) -> dict:
    s = get_settings()
    cfg = svc.alert_settings(user)
    accounts = (await db.execute(select(GmailAccount).where(
        GmailAccount.user_id == user.id, GmailAccount.is_connected.is_(True)).order_by(GmailAccount.id))).scalars().all()
    last = (await db.execute(select(func.max(SearchSession.created_at)).where(
        SearchSession.user_id == user.id))).scalar_one_or_none()
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    hours = int(cfg["check_every_hours"] or 0)
    scheduler_on = s.alert_scheduler_enabled
    next_check = None
    if cfg["enabled"] and hours and scheduler_on:
        next_check = max(last + timedelta(hours=hours), datetime.now(timezone.utc)) if last else datetime.now(timezone.utc)
    return {
        **cfg,
        "effective_recipient": svc.recipient_for(user, cfg),
        "gmail_accounts": [{"id": a.id, "email": a.email} for a in accounts],
        "smtp_configured": svc.smtp_configured(),
        "can_send": bool(accounts) or svc.smtp_configured(),
        "unread_count": await _unread(db, user.id),
        "scheduler_enabled": scheduler_on,
        "check_intervals": list(svc.CHECK_INTERVALS),
        "last_search_at": last,
        "next_check_at": next_check,
    }


@router.get("/settings")
async def get_alert_settings(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await _settings_out(db, user)


@router.put("/settings")
async def put_alert_settings(body: AlertSettingsIn, user: User = Depends(get_current_user),
                             db: AsyncSession = Depends(get_db)):
    patch = body.model_dump(exclude_unset=True)
    if patch.get("sender_account_id"):
        acc = await db.get(GmailAccount, patch["sender_account_id"])
        if not acc or acc.user_id != user.id:
            raise HTTPException(404, "Gmail account not found")
    try:
        svc.save_alert_settings(user, patch)
    except svc.AlertError as e:
        raise HTTPException(e.status_code, str(e)) from e
    await db.commit()
    return await _settings_out(db, user)


@router.post("/test")
async def send_test(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    try:
        return await svc.send_test_alert(db, user)
    except svc.AlertError as e:
        raise HTTPException(e.status_code, str(e)) from e


@router.get("/unread-count")
async def unread_count(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return {"unread": await _unread(db, user.id)}


@router.get("")
async def list_alerts(unread_only: bool = False, page_no: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                      user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    base = select(JobAlertEmail).where(JobAlertEmail.user_id == user.id)
    if unread_only:
        base = base.where(JobAlertEmail.is_read.is_(False))
    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    rows = (await db.execute(base.order_by(JobAlertEmail.id.desc())
                             .offset((page_no - 1) * page_size).limit(page_size))).scalars().all()
    return {**page([svc.serialize_alert(a) for a in rows], total, page_no, page_size),
            "unread": await _unread(db, user.id)}


@router.get("/{alert_id}")
async def get_alert(alert_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    a = await _owned(db, user, alert_id)
    return {**svc.serialize_alert(a), "jobs": await svc.alert_jobs(db, user.id, a)}


@router.post("/read-all")
async def read_all(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    res = await db.execute(update(JobAlertEmail).where(JobAlertEmail.user_id == user.id, JobAlertEmail.is_read.is_(False))
                           .values(is_read=True))
    await db.commit()
    return {"marked": res.rowcount or 0}


@router.post("/{alert_id}/read")
async def mark_read(alert_id: int, read: bool = True, user: User = Depends(get_current_user),
                    db: AsyncSession = Depends(get_db)):
    a = await _owned(db, user, alert_id)
    a.is_read = read
    await db.commit()
    return svc.serialize_alert(a)


@router.delete("/{alert_id}", status_code=204)
async def delete_alert(alert_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    a = await _owned(db, user, alert_id)
    # keep the "already alerted" markers so the deleted jobs are never alerted again
    await db.execute(update(AlertedJob).where(AlertedJob.alert_id == a.id).values(alert_id=None))
    await db.delete(a)
    await db.commit()


@router.post("/{alert_id}/email")
async def email_alert(alert_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Email a stored alert, or retry one whose email failed."""
    try:
        a = await svc.retry_alert(db, user, alert_id)
    except svc.AlertError as e:
        raise HTTPException(e.status_code, str(e)) from e
    return svc.serialize_alert(a)


# kept for compatibility with the first version of the page
router.add_api_route("/{alert_id}/retry", email_alert, methods=["POST"])
