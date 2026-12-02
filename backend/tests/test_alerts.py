"""Job alerts: new matching jobs found by a search are emailed to the user exactly once."""
import base64
import email
import email.policy
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
from sqlalchemy import func, select

from app.models import Job

SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


@pytest.fixture
async def client(monkeypatch):
    from app import db as dbmod
    from app.config import get_settings
    from app.main import app

    s = get_settings()
    for k in ("smtp_host", "smtp_username", "smtp_password", "smtp_from"):
        monkeypatch.setattr(s, k, None)
    async with dbmod.engine.begin() as conn:
        await conn.run_sync(dbmod.Base.metadata.drop_all)
        await conn.run_sync(dbmod.Base.metadata.create_all)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            yield c


async def _user(client, with_profile=False) -> dict:
    """Created directly (not via /auth/register) so the shared in-memory rate limiter
    used by the other test modules is not exhausted."""
    from app import db as dbmod
    from app.core.security import create_token
    from app.models import CandidateProfile, User
    async with dbmod.SessionLocal() as db:
        u = User(email="deep@example.com", password_hash="x", full_name="Deep Sen", settings={})
        db.add(u)
        await db.flush()
        if with_profile:
            db.add(CandidateProfile(user_id=u.id, data={}, preferences={}))
        await db.commit()
        return {"Authorization": f"Bearer {create_token(u.id)}"}


async def _session(status="completed") -> int:
    from app import db as dbmod
    from app.models import SearchSession, User
    async with dbmod.SessionLocal() as db:
        uid = (await db.execute(select(User.id))).scalar_one()
        s = SearchSession(user_id=uid, status=status)
        db.add(s)
        await db.commit()
        return s.id


async def _job(session_id, title, score, *, company="Tiny Startup", is_new=True, hidden=False, posted_days_ago=1,
               url="https://jobs.example.org/x") -> int:
    from app import db as dbmod
    from app.models import JobMatch, User
    async with dbmod.SessionLocal() as db:
        uid = (await db.execute(select(User.id))).scalar_one()
        job = Job(fingerprint=f"fp-{title}-{company}", title=title, normalized_title=title.lower(), company_name=company,
                  location="Bengaluru, India", apply_url=url,
                  date_posted=datetime.now(timezone.utc) - timedelta(days=posted_days_ago))
        db.add(job)
        await db.flush()
        db.add(JobMatch(user_id=uid, job_id=job.id, score=score, session_id=session_id, is_new=is_new, hidden=hidden))
        await db.commit()
        return job.id


async def _run_alerts(session_id):
    from app import db as dbmod
    from app.models import User
    from app.services.job_alerts import after_search
    async with dbmod.SessionLocal() as db:
        uid = (await db.execute(select(User.id))).scalar_one()
    return await after_search(dbmod.session_factory(), uid, session_id)


def test_alert_content_escapes_scraped_text():
    from app.services.job_alerts import build_alert_content
    job = Job(title="<script>alert(1)</script> Engineer", company_name="Evil & Co", location="Pune",
              work_mode="remote", apply_url="javascript:alert(1)")
    subject, text, body = build_alert_content([(job, 82.0)], 3, "http://localhost:3000", "Deep Sen")
    assert "<script>" not in body and "&lt;script&gt;" in body and "Evil &amp; Co" in body
    assert "javascript:" not in body and "javascript:" not in text
    assert subject.startswith("3 new jobs matching your resume")
    assert "…and 2 more" in text and "Hi Deep," in text and "http://localhost:3000/jobs" in body


@pytest.mark.asyncio
async def test_settings_validation(client):
    h = await _user(client)
    r = (await client.get("/api/alerts/settings", headers=h)).json()
    assert r["enabled"] is True and r["email_enabled"] is False and r["unread_count"] == 0 and r["effective_recipient"] == "deep@example.com" and r["can_send"] is False
    assert (await client.put("/api/alerts/settings", headers=h, json={"check_every_hours": 5})).status_code == 422
    assert (await client.put("/api/alerts/settings", headers=h, json={"recipient_email": "nope"})).status_code == 422
    r = await client.put("/api/alerts/settings", headers=h, json={"enabled": True, "recipient_email": "Me@Mail.com",
                                                                   "min_score": 70, "check_every_hours": 12})
    assert r.status_code == 200 and r.json()["effective_recipient"] == "me@mail.com" and r.json()["min_score"] == 70


@pytest.mark.asyncio
async def test_alerts_are_stored_in_app_and_never_repeated(client):
    h = await _user(client)
    first = await _session()
    await _job(first, "Old Job From First Run", 90)
    assert (await _run_alerts(first))["status"] == "baseline"
    sid = await _session()
    good = await _job(sid, "Backend Developer", 88)
    await _job(sid, "Sales Executive", 30, company="Other")
    res = await _run_alerts(sid)
    assert res["status"] == "stored" and res["jobs"] == 1  # saved in Job Alerts, not emailed

    lst = (await client.get("/api/alerts", headers=h)).json()
    assert lst["total"] == 1 and lst["unread"] == 1
    a = lst["items"][0]
    assert a["is_read"] is False and a["email_status"] is None and a["title"].startswith("1 new job matching your resume")
    d = (await client.get(f"/api/alerts/{a['id']}", headers=h)).json()
    assert [j["job_id"] for j in d["jobs"]] == [good] and d["jobs"][0]["score"] == 88
    assert d["jobs"][0]["apply_url"] == "https://jobs.example.org/x"

    assert (await client.post(f"/api/alerts/{a['id']}/read", headers=h)).json()["is_read"] is True
    assert (await client.get("/api/alerts/unread-count", headers=h)).json() == {"unread": 0}
    assert (await _run_alerts(sid))["status"] == "nothing_new"

    # deleting an alert keeps the job from ever being alerted again
    assert (await client.delete(f"/api/alerts/{a['id']}", headers=h)).status_code == 204
    assert (await client.get("/api/alerts", headers=h)).json()["total"] == 0
    assert (await _run_alerts(sid))["status"] == "nothing_new"

    # turning alerts off stores nothing
    await client.put("/api/alerts/settings", headers=h, json={"enabled": False})
    sid3 = await _session()
    await _job(sid3, "Another Role", 90, company="Third Co")
    assert (await _run_alerts(sid3))["status"] == "disabled"


@pytest.mark.asyncio
async def test_new_jobs_are_alerted_once_via_smtp(client, monkeypatch):
    from app.config import get_settings
    from app.services import job_alerts
    h = await _user(client)
    first = await _session()
    await _job(first, "Old Job From First Run", 90)
    await client.put("/api/alerts/settings", headers=h, json={"email_enabled": True, "min_score": 60})
    # the first search of an account is the baseline - everything is "new" then
    assert (await _run_alerts(first))["status"] == "baseline"

    sid = await _session()
    good = await _job(sid, "Backend Developer", 88)
    ok = await _job(sid, "Python Engineer", 65, company="Data Corp")
    await _job(sid, "Sales Executive", 30, company="Other")                      # below min score
    await _job(sid, "Hidden Role", 95, company="Hidden Co", hidden=True)        # user hid it
    await _job(sid, "Ancient Posting", 90, company="Old Co", posted_days_ago=60)  # too old
    await _job(sid, "Seen Before", 90, company="Seen Co", is_new=False)           # not new

    # no Gmail account and no SMTP -> the alert is still saved; its email fails with a clear reason
    res = await _run_alerts(sid)
    assert res["status"] == "failed" and "connect a Gmail account" in res["error"]
    assert (await client.get("/api/alerts", headers=h)).json()["items"][0]["email_status"] == "failed"

    sent: list = []
    s = get_settings()
    monkeypatch.setattr(s, "smtp_host", "smtp.example.org")
    monkeypatch.setattr(s, "smtp_username", "alerts@example.org")
    monkeypatch.setattr(job_alerts, "_smtp_send", lambda msg: sent.append(msg))
    r = await client.post(f"/api/alerts/{res['alert_id']}/email", headers=h)
    assert r.status_code == 200 and r.json()["email_status"] == "sent" and r.json()["channel"] == "smtp"
    assert sorted(r.json()["job_ids"]) == sorted([good, ok])
    msg = sent[0]
    assert msg["To"] == "deep@example.com" and msg["Subject"].startswith("2 new jobs matching your resume – Backend Developer")
    html_part = msg.get_body(preferencelist=("html",)).get_content()
    assert "Backend Developer" in html_part and "88% match" in html_part and "Sales Executive" not in html_part
    assert (await client.post(f"/api/alerts/{res['alert_id']}/retry", headers=h)).status_code == 409

    # the same jobs are never alerted twice
    assert (await _run_alerts(sid))["status"] == "nothing_new"
    from app import db as dbmod
    from app.models import AlertedJob
    async with dbmod.SessionLocal() as db:
        assert (await db.execute(select(func.count()).select_from(AlertedJob))).scalar_one() == 2
    hist = (await client.get("/api/alerts", headers=h)).json()
    assert hist["total"] == 1 and hist["items"][0]["job_count"] == 2


@pytest.mark.asyncio
async def test_alert_sent_through_connected_gmail(client):
    from app import db as dbmod
    from app.core.crypto import encrypt_secret
    from app.models import GmailAccount, User
    h = await _user(client)
    async with dbmod.SessionLocal() as db:
        uid = (await db.execute(select(User.id))).scalar_one()
        db.add(GmailAccount(user_id=uid, email="deep.sen@gmail.com", encrypted_access_token=encrypt_secret("ya29.tok"),
                            encrypted_refresh_token=encrypt_secret("1//r"),
                            token_expiry=datetime.now(timezone.utc) + timedelta(hours=1)))
        await db.commit()
    await client.put("/api/alerts/settings", headers=h, json={"email_enabled": True})
    await _session()
    sid = await _session()
    await _job(sid, "GenAI Engineer", 91, company="MidCo")
    with respx.mock(assert_all_called=True) as m:
        send = m.post(SEND_URL).respond(200, json={"id": "18alert"})
        res = await _run_alerts(sid)
        assert res["status"] == "sent"
        # test email works too and claims nothing
        r = await client.post("/api/alerts/test", headers=h)
        assert r.status_code == 200 and r.json()["channel"] == "gmail"
    raw = base64.urlsafe_b64decode(json.loads(send.calls[0].request.content)["raw"])
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert msg["To"] == "deep@example.com" and "deep.sen@gmail.com" in msg["From"]
    assert "GenAI Engineer" in msg["Subject"]
    assert send.calls[1].request.headers["authorization"] == "Bearer ya29.tok"


@pytest.mark.asyncio
async def test_scheduler_starts_searches_for_due_users(client):
    from app.services.alert_scheduler import tick
    h = await _user(client, with_profile=True)
    started: list[int] = []
    await client.put("/api/alerts/settings", headers=h, json={"enabled": False})
    assert await tick(dispatch=started.append) == []  # alerts off
    await client.put("/api/alerts/settings", headers=h, json={"enabled": True, "check_every_hours": 0})
    assert await tick(dispatch=started.append) == []  # only after manual runs
    await client.put("/api/alerts/settings", headers=h, json={"enabled": True, "check_every_hours": 6})
    ids = await tick(dispatch=started.append)
    assert len(ids) == 1 and started == ids
    from app import db as dbmod
    from app.models import SearchSession
    async with dbmod.SessionLocal() as db:
        s = await db.get(SearchSession, ids[0])
        assert s.config == {"trigger": "alert"}
        s.status = "completed"
        await db.commit()
    assert await tick(dispatch=started.append) == []  # not due again for 6 hours
    async with dbmod.SessionLocal() as db:
        s = await db.get(SearchSession, ids[0])
        s.created_at = datetime.now(timezone.utc) - timedelta(hours=7)
        await db.commit()
    assert len(await tick(dispatch=started.append)) == 1
