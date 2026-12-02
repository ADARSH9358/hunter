"""Live hiring feed: parsing actor output, query rotation, daily cap, scheduler and the API."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
from sqlalchemy import select

from app.services import hiring_feed as hf

ACTOR_URL = "https://api.apify.com/v2/acts/harvestapi~linkedin-post-search/run-sync-get-dataset-items"


def _item(pid: str, text: str, author="Asha Rao", url="https://www.linkedin.com/in/asha-rao/", **kw) -> dict:
    return {"id": pid, "content": text, "linkedinUrl": f"https://www.linkedin.com/posts/{pid}",
            "author": {"name": author, "info": "Talent Acquisition at Zeta", "linkedinUrl": url,
                       "avatar": {"url": "https://media.licdn.com/a.jpg"}},
            "postedAt": {"date": "2026-11-12T08:00:00.000Z"}, **kw}


HIRING = ("We're hiring! Role: Python Developer\nLocation: Bengaluru\nExperience: 2-4 years\n"
          "Share your CV at jobs@zeta.example.com #hiring")
SEEKER = "I'm actively looking for a Python developer role in Bengaluru. #OpenToWork hiring managers please help"
US_ONLY = "We are hiring a Python Developer - US citizens only, W2, New York"


def test_parse_items_keeps_india_hiring_posts():
    items = [_item("1", HIRING), _item("2", SEEKER), _item("3", US_ONLY),
             _item("4", HIRING, author="Copy Cat", url="https://www.linkedin.com/in/copycat"),  # duplicate text
             {"id": "5", "content": HIRING}]  # no post URL
    out = hf.parse_items(items, "hiring python developer India")
    assert len(out) == 1
    p = out[0]
    assert p["title"] == "Python Developer" and p["location"] == "Bengaluru"
    assert p["emails"] == ["jobs@zeta.example.com"]
    assert p["author_key"] == "https://linkedin.com/in/asha-rao"
    assert p["author_avatar"] == "https://media.licdn.com/a.jpg"
    assert p["posted_at"] == datetime(2026, 11, 12, 8, 0, tzinfo=timezone.utc)


def test_author_key_normalises_urls():
    assert hf.author_key("https://www.LinkedIn.com/in/Asha-Rao/?utm=x", "A") == "https://linkedin.com/in/asha-rao"
    assert hf.author_key(None, " Asha ") == "name:asha"


def test_settings_validation():
    from app.models import User
    u = User(email="a@b.c", password_hash="x", settings={})
    cfg = hf.save_feed_settings(u, {"enabled": True, "interval_minutes": 2, "posts_per_fetch": 500,
                                    "keywords": [" hiring  react pune ", "hiring react pune", ""]})
    assert cfg["posts_per_fetch"] == 50 and cfg["keywords"] == ["hiring react pune"]
    assert u.settings["hiring_feed"]["enabled"] is True
    with pytest.raises(hf.FeedError):
        hf.save_feed_settings(u, {"interval_minutes": 3})


@pytest.fixture
async def client(monkeypatch):
    from app import db as dbmod
    from app.config import get_settings
    from app.main import app

    monkeypatch.setattr(get_settings(), "apify_token", "test-token")
    async with dbmod.engine.begin() as conn:
        await conn.run_sync(dbmod.Base.metadata.drop_all)
        await conn.run_sync(dbmod.Base.metadata.create_all)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            yield c


async def _user() -> dict:
    from app import db as dbmod
    from app.core.security import create_token
    from app.models import CandidateProfile, User
    async with dbmod.SessionLocal() as db:
        u = User(email="feed@example.com", password_hash="x", settings={})
        db.add(u)
        await db.flush()
        db.add(CandidateProfile(user_id=u.id, data={"job_roles": ["Python Developer", "Backend Engineer"]},
                                preferences={"preferred_locations": ["Pune", "Remote"]}))
        await db.commit()
        return {"Authorization": f"Bearer {create_token(u.id)}"}


@respx.mock
async def test_feed_api_flow(client):
    h = await _user()
    bodies = []

    def actor(request):
        bodies.append(json.loads(request.content))
        n = len(bodies)
        return httpx.Response(200, json=[
            _item(f"p{n}", HIRING.replace("Python Developer", f"Python Developer {n}")),
            _item("same", HIRING.replace("Python", "Django")),  # seen again on every fetch
            _item(f"s{n}", SEEKER),
        ])
    respx.post(ACTOR_URL).mock(side_effect=actor)

    st = (await client.get("/api/hiring-feed/status", headers=h)).json()
    assert st["queries"][:3] == ["hiring Python Developer India", "hiring Backend Engineer India", "hiring Python Developer Pune"]
    assert st["settings"]["enabled"] is False and st["next_fetch_at"] is None

    r = await client.post("/api/hiring-feed/fetch", headers=h)
    assert r.status_code == 200, r.text
    assert r.json() == {"query": "hiring Python Developer India", "fetched": 3, "kept": 2, "new_posts": 2}
    assert bodies[0]["postedLimit"] == "24h" and bodies[0]["maxPosts"] == 10

    r = (await client.post("/api/hiring-feed/fetch", headers=h)).json()
    assert r["query"] == "hiring Backend Engineer India" and r["new_posts"] == 1  # "same" not re-added

    posts = (await client.get("/api/hiring-feed", headers=h)).json()
    assert posts["total"] == 3
    first = posts["items"][-1]
    assert first["author"]["posts_30d"] == 3 and first["author"]["frequent"] is True
    assert first["emails"] == ["jobs@zeta.example.com"]

    rec = (await client.get("/api/hiring-feed/recruiters", headers=h)).json()
    assert rec["total"] == 1 and rec["items"][0]["posts"] == 3

    key = first["author"]["key"]
    assert (await client.put("/api/hiring-feed/authors/status", headers=h,
                             json={"author_key": key, "status": "contacted"})).status_code == 200
    assert (await client.get("/api/hiring-feed", headers=h, params={"show": "contacted"})).json()["total"] == 3
    await client.put("/api/hiring-feed/authors/status", headers=h, json={"author_key": key, "status": "hidden"})
    assert (await client.get("/api/hiring-feed", headers=h)).json()["total"] == 0
    assert (await client.get("/api/hiring-feed/recruiters", headers=h)).json()["total"] == 0

    # turn it on: the scheduler fetches the next query, only newer posts than its last fetch
    r = await client.put("/api/hiring-feed/settings", headers=h, json={"enabled": True, "interval_minutes": 1})
    assert r.status_code == 200 and r.json()["enabled"] is True
    from app.models import HiringFeedRun
    from app import db as dbmod
    async with dbmod.SessionLocal() as db:  # pretend the last fetches were 2 minutes ago
        for run in (await db.execute(select(HiringFeedRun))).scalars():
            run.started_at -= timedelta(minutes=2)
        await db.commit()
    assert await hf.tick() == 1
    assert bodies[2]["searchQueries"] == ["hiring Python Developer Pune"]
    assert await hf.tick() == 0  # not due again yet


@respx.mock
async def test_daily_cap_and_failures(client):
    h = await _user()
    await client.put("/api/hiring-feed/settings", headers=h, json={"daily_post_limit": 10, "posts_per_fetch": 8})
    route = respx.post(ACTOR_URL).mock(side_effect=lambda req: httpx.Response(200, json=[
        _item(f"x{i}", SEEKER) for i in range(json.loads(req.content)["maxPosts"])]))
    assert (await client.post("/api/hiring-feed/fetch", headers=h)).json()["fetched"] == 8
    await client.post("/api/hiring-feed/fetch", headers=h)
    assert json.loads(route.calls[-1].request.content)["maxPosts"] == 2  # only what's left of the cap
    r = await client.post("/api/hiring-feed/fetch", headers=h)
    assert r.status_code == 429
    st = (await client.get("/api/hiring-feed/status", headers=h)).json()
    assert st["limit_reached"] and st["posts_fetched_24h"] == 10 and st["cost_24h_usd"] == 0.02

    await client.put("/api/hiring-feed/settings", headers=h, json={"daily_post_limit": 100})
    respx.post(ACTOR_URL).mock(return_value=httpx.Response(402, json={"error": "no credit"}))
    r = await client.post("/api/hiring-feed/fetch", headers=h)
    assert r.status_code == 502 and "out of credit" in r.json()["detail"]
    st = (await client.get("/api/hiring-feed/status", headers=h)).json()
    assert "out of credit" in st["runs"][0]["error"]

    respx.post(ACTOR_URL).mock(return_value=httpx.Response(403, json={"error": {
        "type": "insufficient-permissions", "message": "Insufficient permissions for the Actor"}}))
    r = await client.post("/api/hiring-feed/fetch", headers=h)
    d = r.json()["detail"]
    assert "Insufficient permissions for the Actor [insufficient-permissions]" in d and "full access" in d
