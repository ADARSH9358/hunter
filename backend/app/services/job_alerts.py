"""Job alerts: when a RUN (manual or scheduled) finds new matching jobs, store an alert in
the Job Alerts section - and, if the user switched it on, also email it.

* After every search, matches that are NEW for this user, score at least ``min_score``,
  are still active and were not reported before are collected into ONE alert.
* The very first search of an account is a baseline: every job is "new" then, so no
  alert is sent (the user is looking at the dashboard anyway).
* ``alerted_jobs`` has UNIQUE (user, job): a job is never reported twice, even if two
  searches finish at the same time.
* Optional email delivery uses the user's connected Gmail account (gmail.send scope, sent to themselves),
  or the SMTP server configured in ``.env`` when no Gmail account is connected.
* Scraped job text is untrusted: everything is HTML-escaped and only http(s) links are kept.
"""
from __future__ import annotations

import asyncio
import html
import logging
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.models import AlertedJob, GmailAccount, Job, JobAlertEmail, JobMatch, SearchSession, User
from app.services.gmail_email import GmailSendError, _one_line, send_message
from app.services.gmail_oauth import GmailAuthError, GmailNotConfigured, get_access_token
from app.services.hr_email_detection import normalize_email

log = logging.getLogger(__name__)

DEFAULT_ALERT_SETTINGS: dict[str, Any] = {
    "enabled": True,              # store new-job alerts in the Job Alerts section
    "email_enabled": False,       # also email each alert
    "recipient_email": "",        # empty = the account's login email
    "min_score": 60,
    "max_jobs_per_email": 25,
    "max_posted_age_days": 14,    # jobs with a known posting date older than this are skipped
    "check_every_hours": 6,       # automatic re-search interval; 0 = only after RUNs you start
    "sender_account_id": None,    # Gmail account to send from (default: first connected)
}
CHECK_INTERVALS = (0, 1, 3, 6, 12, 24)


class AlertError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


# ------------------------------------------------------------------ settings
def alert_settings(user: User) -> dict[str, Any]:
    return {**DEFAULT_ALERT_SETTINGS, **((user.settings or {}).get("alerts") or {})}


def save_alert_settings(user: User, patch: dict[str, Any]) -> dict[str, Any]:
    cur = alert_settings(user)
    cur.update({k: v for k, v in patch.items() if k in DEFAULT_ALERT_SETTINGS})
    if cur["recipient_email"]:
        addr = normalize_email(cur["recipient_email"])
        if not addr:
            raise AlertError("That alert email address is not valid", 422)
        cur["recipient_email"] = addr
    if cur["check_every_hours"] not in CHECK_INTERVALS:
        raise AlertError(f"Check interval must be one of {', '.join(map(str, CHECK_INTERVALS))} hours", 422)
    cur["min_score"] = max(0.0, min(float(cur["min_score"]), 100.0))
    cur["max_jobs_per_email"] = max(1, min(int(cur["max_jobs_per_email"]), 50))
    cur["max_posted_age_days"] = max(1, min(int(cur["max_posted_age_days"]), 90))
    user.settings = {**(user.settings or {}), "alerts": cur}
    return cur


def recipient_for(user: User, cfg: dict[str, Any] | None = None) -> str:
    cfg = cfg or alert_settings(user)
    return cfg.get("recipient_email") or user.email


def smtp_configured() -> bool:
    s = get_settings()
    return bool(s.smtp_host and (s.smtp_from or s.smtp_username))


# ------------------------------------------------------------------ email content
def _safe_url(url: str | None) -> str | None:
    if url and url.strip().lower().startswith(("https://", "http://")):
        return url.strip()
    return None


def _job_line(job: Job) -> dict[str, str]:
    loc = job.location or ("Remote" if job.work_mode == "remote" else "Location not specified")
    if job.work_mode in ("remote", "hybrid") and job.work_mode not in loc.lower():
        loc = f"{loc} · {job.work_mode}"
    return {"title": job.title, "company": job.company_name, "location": loc,
            "salary": job.salary_text or "", "experience": job.experience_text or "",
            "url": _safe_url(job.apply_url) or _safe_url(job.canonical_url) or ""}


def build_alert_content(rows: list[tuple[Job, float]], total: int, frontend_url: str,
                        name: str | None = None) -> tuple[str, str, str]:
    """Returns (subject, plain text, html) for a digest of new jobs (best match first)."""
    n = total
    top_job = rows[0][0]
    subject = _one_line(f"{n} new job{'s' if n != 1 else ''} matching your resume – "
                        f"{top_job.title} at {top_job.company_name}")[:290]
    dash = f"{frontend_url.rstrip('/')}/jobs"
    hello = f"Hi {name.split()[0]}," if name else "Hi,"
    more = total - len(rows)

    text = [hello, "", f"JobHunt AI found {n} new job{'s' if n != 1 else ''} that match your resume:", ""]
    for job, score in rows:
        j = _job_line(job)
        text.append(f"• {j['title']} — {j['company']} ({round(score)}% match)")
        text.append(f"  {j['location']}" + (f" · {j['salary']}" if j["salary"] else ""))
        if j["url"]:
            text.append(f"  Apply: {j['url']}")
        text.append("")
    if more > 0:
        text.append(f"…and {more} more. ")
    text += [f"See all new jobs: {dash}", "",
             "You get this email because job alerts are on. Turn them off in JobHunt AI → Job Alerts."]

    e = html.escape
    items = []
    for job, score in rows:
        j = _job_line(job)
        color = "#15803d" if score >= 75 else "#2563eb" if score >= 60 else "#64748b"
        title = (f'<a href="{e(j["url"], quote=True)}" style="color:#0f172a;text-decoration:none">{e(j["title"])}</a>'
                 if j["url"] else e(j["title"]))
        meta = " · ".join(e(x) for x in (j["location"], j["experience"], j["salary"]) if x)
        button = (f'<a href="{e(j["url"], quote=True)}" style="display:inline-block;margin-top:8px;padding:6px 12px;'
                  f'background:#0f172a;color:#ffffff;border-radius:6px;font-size:13px;text-decoration:none">Apply</a>'
                  if j["url"] else "")
        items.append(
            '<tr><td style="padding:14px 0;border-bottom:1px solid #e2e8f0">'
            f'<div style="font-size:16px;font-weight:600">{title}</div>'
            f'<div style="font-size:14px;color:#334155;margin-top:2px">{e(j["company"])}'
            f' <span style="display:inline-block;margin-left:6px;padding:1px 8px;border-radius:999px;'
            f'background:{color};color:#fff;font-size:12px">{round(score)}% match</span></div>'
            f'<div style="font-size:13px;color:#64748b;margin-top:4px">{meta}</div>{button}</td></tr>')
    more_html = f'<p style="color:#334155">…and {more} more new matching jobs.</p>' if more > 0 else ""
    body_html = (
        '<!doctype html><html><body style="margin:0;background:#f8fafc;font-family:Segoe UI,Arial,sans-serif">'
        '<div style="max-width:640px;margin:0 auto;padding:24px;background:#ffffff">'
        f'<p style="font-size:15px;color:#0f172a">{e(hello)}</p>'
        f'<p style="font-size:15px;color:#0f172a">JobHunt AI found <b>{n} new job{"s" if n != 1 else ""}</b> '
        'that match your resume:</p>'
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0">{"".join(items)}</table>'
        f'{more_html}'
        f'<p style="margin-top:20px"><a href="{e(dash, quote=True)}" style="color:#2563eb">See all new jobs in JobHunt AI</a></p>'
        '<p style="font-size:12px;color:#94a3b8;margin-top:24px">You get this email because job alerts are on. '
        'Turn them off in JobHunt AI → Job Alerts.</p></div></body></html>')
    return subject, "\n".join(text), body_html


def build_mime(sender: str, sender_name: str | None, to: str, subject: str, text: str, body_html: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((_one_line(sender_name or ""), sender)) if sender_name else sender
    msg["To"] = _one_line(to)
    msg["Subject"] = _one_line(subject)
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    msg.set_content(text)
    msg.add_alternative(body_html, subtype="html")
    return msg


# ------------------------------------------------------------------ delivery
def _smtp_send(msg: EmailMessage) -> None:
    s = get_settings()
    ctx = ssl.create_default_context()
    if s.smtp_port == 465:
        server: smtplib.SMTP = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=30, context=ctx)
    else:
        server = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30)
    with server:
        if s.smtp_port != 465 and s.smtp_use_tls:
            server.starttls(context=ctx)
        if s.smtp_username and s.smtp_password:
            server.login(s.smtp_username, s.smtp_password)
        server.send_message(msg)


async def _gmail_account(db: AsyncSession, user: User, cfg: dict[str, Any]) -> GmailAccount | None:
    if cfg.get("sender_account_id"):
        acc = await db.get(GmailAccount, int(cfg["sender_account_id"]))
        if acc and acc.user_id == user.id and acc.is_connected:
            return acc
    return (await db.execute(select(GmailAccount).where(
        GmailAccount.user_id == user.id, GmailAccount.is_connected.is_(True))
        .order_by(GmailAccount.id).limit(1))).scalar_one_or_none()


async def deliver(db: AsyncSession, user: User, to: str, subject: str, text: str,
                  body_html: str) -> tuple[str, str, str]:
    """Send through Gmail (preferred) or SMTP. Returns (channel, sender, message_id)."""
    cfg = alert_settings(user)
    acc = await _gmail_account(db, user, cfg)
    if acc is not None:
        try:
            token = await get_access_token(db, acc)
            msg = build_mime(acc.email, "JobHunt AI", to, subject, text, body_html)
            mid = await send_message(token, msg)
            acc.last_used_at = datetime.now(timezone.utc)
            return "gmail", acc.email, mid
        except (GmailAuthError, GmailNotConfigured, GmailSendError) as e:
            if not smtp_configured():
                raise AlertError(f"Gmail could not send the alert: {e}", 422) from e
            log.info("Gmail alert delivery failed (%s); falling back to SMTP", type(e).__name__)
    if smtp_configured():
        s = get_settings()
        sender = s.smtp_from or s.smtp_username or ""
        msg = build_mime(sender, "JobHunt AI", to, subject, text, body_html)
        try:
            await asyncio.to_thread(_smtp_send, msg)
        except (smtplib.SMTPException, OSError) as e:
            raise AlertError(f"SMTP server refused the alert: {type(e).__name__}: {e}"[:400], 422) from e
        return "smtp", sender, msg["Message-ID"] or ""
    raise AlertError("No way to send alerts yet: connect a Gmail account in Applications → Settings, "
                     "or set SMTP_HOST / SMTP_USERNAME / SMTP_PASSWORD in the backend .env", 422)


# ------------------------------------------------------------------ alert selection
async def _is_baseline(db: AsyncSession, user_id: int, session_id: int) -> bool:
    earlier = (await db.execute(select(func.count()).select_from(SearchSession).where(
        SearchSession.user_id == user_id, SearchSession.id < session_id,
        SearchSession.status.in_(("completed", "cancelled"))))).scalar_one()
    return earlier == 0


async def new_alert_jobs(db: AsyncSession, user: User, session_id: int, cfg: dict[str, Any]) -> list[tuple[Job, float]]:
    already = select(AlertedJob.job_id).where(AlertedJob.user_id == user.id)
    rows = (await db.execute(
        select(JobMatch).join(Job, Job.id == JobMatch.job_id).where(
            JobMatch.user_id == user.id, JobMatch.session_id == session_id, JobMatch.is_new.is_(True),
            JobMatch.hidden.is_(False), JobMatch.score >= float(cfg["min_score"]), Job.status == "active",
            JobMatch.job_id.not_in(already))
        .order_by(JobMatch.score.desc(), JobMatch.job_id))).unique().scalars().all()
    cutoff = datetime.now(timezone.utc) - timedelta(days=int(cfg["max_posted_age_days"]))
    out = []
    for m in rows:
        posted = m.job.date_posted
        if posted is not None and posted.tzinfo is None:
            posted = posted.replace(tzinfo=timezone.utc)
        if posted is not None and posted < cutoff:
            continue
        out.append((m.job, float(m.score)))
    return out


async def _send_alert(db: AsyncSession, user: User, alert: JobAlertEmail) -> JobAlertEmail:
    """Render and deliver an alert row (status already ``sending``)."""
    cfg = alert_settings(user)
    ids = list(alert.job_ids or [])
    scores = dict((await db.execute(select(JobMatch.job_id, JobMatch.score).where(
        JobMatch.user_id == user.id, JobMatch.job_id.in_(ids)))).all()) if ids else {}
    jobs = {j.id: j for j in (await db.execute(select(Job).where(Job.id.in_(ids)))).unique().scalars().all()}
    rows = [(jobs[i], float(scores.get(i, 0))) for i in ids if i in jobs]
    rows.sort(key=lambda r: -r[1])
    if not rows:
        alert.status, alert.error_message = "failed", "The jobs in this alert no longer exist"
        await db.commit()
        return alert
    shown = rows[: int(cfg["max_jobs_per_email"])]
    subject, text, body_html = build_alert_content(shown, len(rows), get_settings().frontend_url, user.full_name)
    alert.subject, alert.attempts = subject, (alert.attempts or 0) + 1
    try:
        channel, sender, mid = await deliver(db, user, alert.recipient_email, subject, text, body_html)
    except AlertError as e:
        alert.status, alert.error_message = "failed", str(e)[:1000]
        await db.commit()
        log.info("Job alert %s failed: %s", alert.id, e)
        return alert
    alert.status, alert.channel, alert.sender_email, alert.message_id = "sent", channel, sender, (mid or "")[:200]
    alert.sent_at, alert.error_message = datetime.now(timezone.utc), None
    await db.commit()
    log.info("Job alert %s sent via %s (%s jobs)", alert.id, channel, len(rows))
    return alert


async def alert_title(db: AsyncSession, user_id: int, job_ids: list[int]) -> str:
    top = (await db.execute(select(Job.title, Job.company_name).join(JobMatch, JobMatch.job_id == Job.id).where(
        JobMatch.user_id == user_id, Job.id.in_(job_ids)).order_by(JobMatch.score.desc()).limit(1))).first()
    n = len(job_ids)
    head = f"{n} new job{'s' if n != 1 else ''} matching your resume"
    return _one_line(f"{head} – {top[0]} at {top[1]}" if top else head)[:290]


async def alert_for_session(db: AsyncSession, user_id: int, session_id: int) -> dict[str, Any]:
    user = await db.get(User, user_id)
    if user is None:
        return {"status": "no_user"}
    cfg = alert_settings(user)
    if not cfg["enabled"]:
        return {"status": "disabled"}
    if await _is_baseline(db, user_id, session_id):
        return {"status": "baseline"}
    found = await new_alert_jobs(db, user, session_id, cfg)
    if not found:
        return {"status": "nothing_new", "jobs": 0}
    email_on = bool(cfg["email_enabled"])
    alert = JobAlertEmail(user_id=user_id, session_id=session_id, status="sending" if email_on else "stored",
                          recipient_email=recipient_for(user, cfg) if email_on else None,
                          job_ids=[], job_count=0, is_read=False)
    db.add(alert)
    await db.flush()
    claimed: list[int] = []
    for job, _ in found:  # claim each job; a concurrent alert that got there first wins it
        try:
            async with db.begin_nested():
                db.add(AlertedJob(user_id=user_id, job_id=job.id, alert_id=alert.id))
            claimed.append(job.id)
        except IntegrityError:
            continue
    if not claimed:
        await db.delete(alert)
        await db.commit()
        return {"status": "nothing_new", "jobs": 0}
    alert.job_ids, alert.job_count = claimed, len(claimed)
    alert.subject = await alert_title(db, user_id, claimed)
    await db.commit()
    if email_on:
        alert = await _send_alert(db, user, alert)
    return {"status": alert.status, "jobs": len(claimed), "alert_id": alert.id, "error": alert.error_message}


async def after_search(session_factory: async_sessionmaker, user_id: int, session_id: int) -> dict[str, Any]:
    """Called by the orchestrator when a search finishes. Never raises."""
    try:
        async with session_factory() as db:
            return await alert_for_session(db, user_id, session_id)
    except Exception as e:  # noqa: BLE001 - an alert problem must never fail a search
        log.exception("job alert processing failed")
        return {"status": "error", "error": f"{type(e).__name__}: {e}"}


async def retry_alert(db: AsyncSession, user: User, alert_id: int) -> JobAlertEmail:
    alert = await db.get(JobAlertEmail, alert_id)
    if alert is None or alert.user_id != user.id:
        raise AlertError("Alert not found", 404)
    if alert.status not in ("failed", "stored"):
        raise AlertError("This alert was already emailed", 409)
    alert.status = "sending"
    alert.recipient_email = recipient_for(user)
    await db.commit()
    return await _send_alert(db, user, alert)


async def send_test_alert(db: AsyncSession, user: User) -> dict[str, Any]:
    """Send a sample alert with the user's current best active matches (nothing is claimed)."""
    cfg = alert_settings(user)
    rows = (await db.execute(
        select(JobMatch).join(Job, Job.id == JobMatch.job_id).where(
            JobMatch.user_id == user.id, JobMatch.hidden.is_(False), Job.status == "active")
        .order_by(JobMatch.score.desc()).limit(3))).unique().scalars().all()
    if not rows:
        raise AlertError("Run a search first - the test alert shows your current top matches", 422)
    subject, text, body_html = build_alert_content([(m.job, float(m.score)) for m in rows], len(rows),
                                                   get_settings().frontend_url, user.full_name)
    to = recipient_for(user, cfg)
    channel, sender, _ = await deliver(db, user, to, "[Test] " + subject, text, body_html)
    await db.commit()
    return {"sent_to": to, "channel": channel, "sender": sender}


def serialize_alert(a: JobAlertEmail) -> dict[str, Any]:
    return {"id": a.id, "session_id": a.session_id, "title": a.subject, "job_ids": a.job_ids or [],
            "job_count": a.job_count, "is_read": a.is_read, "created_at": a.created_at,
            # email delivery: null when the alert was only stored in-app
            "email_status": None if a.status == "stored" else a.status, "recipient_email": a.recipient_email,
            "channel": a.channel, "sender_email": a.sender_email, "error_message": a.error_message,
            "attempts": a.attempts, "sent_at": a.sent_at}


async def alert_jobs(db: AsyncSession, user_id: int, a: JobAlertEmail) -> list[dict[str, Any]]:
    """The jobs an alert reported, best match first, with their current status."""
    ids = list(a.job_ids or [])
    if not ids:
        return []
    rows = (await db.execute(select(JobMatch).where(JobMatch.user_id == user_id, JobMatch.job_id.in_(ids))
                             .order_by(JobMatch.score.desc()))).unique().scalars().all()
    out = []
    for m in rows:
        j = m.job
        out.append({"job_id": j.id, "title": j.title, "company_name": j.company_name, "location": j.location,
                    "work_mode": j.work_mode, "salary_text": j.salary_text, "experience_text": j.experience_text,
                    "apply_url": _safe_url(j.apply_url) or _safe_url(j.canonical_url), "score": round(float(m.score)),
                    "status": j.status, "date_posted": j.date_posted, "is_official": j.is_official})
    return out
