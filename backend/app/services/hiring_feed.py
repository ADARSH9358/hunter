"""Live hiring feed: LinkedIn "we're hiring" posts in India, fetched every few minutes.

Each user turns the feed on and picks an interval (1–60 minutes). Every fetch runs the Apify
post-search actor (``APIFY_LINKEDIN_POSTS_ACTOR``) for ONE query, rotating through queries built
from the user's resume (roles, skills, preferred cities) and their own keywords. After the first
fetch of a query, only posts newer than its previous fetch are requested, so the same post is
rarely paid for twice.

The actor bills per post returned (about $0.002), so each user has a daily post cap; the feed
pauses itself when the cap is reached and resumes when the rolling 24-hour window frees up.

Posts are filtered with the same rules as the ``linkedin_posts`` search source: they must
announce an opening, target India, and not be a job seeker's #OpenToWork post. LinkedIn itself
is never scraped from this app and no connection requests or messages are sent automatically:
the user opens the author's profile and connects themselves.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import db as dbmod
from app.config import get_settings
from app.connectors.job_boards import LinkedInHiringPostsConnector as LI
from app.models import CandidateProfile, HiringFeedRun, HiringPost, User
from app.services.text_utils import parse_datetime

log = logging.getLogger(__name__)

INTERVALS = (1, 2, 5, 10, 15, 30, 60)  # minutes
DEFAULT_FEED_SETTINGS: dict[str, Any] = {
    "enabled": False,
    "interval_minutes": 2,
    "posts_per_fetch": 10,
    "daily_post_limit": 500,
    "keywords": [],  # extra search phrases, e.g. "hiring react developer pune"
}
FEED_LOCK = asyncio.Lock()  # one actor run at a time per API process
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ACTOR_TIMEOUT_SECONDS = 150


class FeedError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ settings

def feed_settings(user: User) -> dict[str, Any]:
    return {**DEFAULT_FEED_SETTINGS, **((user.settings or {}).get("hiring_feed") or {})}


def save_feed_settings(user: User, patch: dict[str, Any]) -> dict[str, Any]:
    cur = feed_settings(user)
    cur.update({k: v for k, v in patch.items() if k in DEFAULT_FEED_SETTINGS and v is not None})
    if int(cur["interval_minutes"]) not in INTERVALS:
        raise FeedError(f"Interval must be one of {', '.join(map(str, INTERVALS))} minutes", 422)
    cur["interval_minutes"] = int(cur["interval_minutes"])
    cur["posts_per_fetch"] = max(1, min(int(cur["posts_per_fetch"]), 50))
    cur["daily_post_limit"] = max(10, min(int(cur["daily_post_limit"]), get_settings().hiring_feed_max_daily_posts))
    kws = [re.sub(r"\s+", " ", str(k)).strip()[:120] for k in cur["keywords"] or []]
    cur["keywords"] = list(dict.fromkeys(k for k in kws if k))[:10]
    user.settings = {**(user.settings or {}), "hiring_feed": cur}
    return cur


# ------------------------------------------------------------------ queries

def build_queries(cfg: dict[str, Any], profile: CandidateProfile | None) -> list[str]:
    data = (profile.data or {}) if profile else {}
    prefs = (profile.preferences or {}) if profile else {}
    roles = [r for r in (prefs.get("preferred_roles") or data.get("job_roles") or []) if isinstance(r, str) and r.strip()]
    roles = roles[:3] or ["software developer"]
    cities = [c for c in (prefs.get("preferred_locations") or []) if isinstance(c, str) and c.strip()
              and c.strip().lower() not in ("remote", "anywhere", "india")][:2]
    skills = [s.canonical for s in profile.skills][:2] if profile and profile.skills else []
    qs = [f"hiring {r} India" for r in roles]
    qs += [f"hiring {roles[0]} {c}" for c in cities]
    if skills:
        qs.append(f"we are hiring {' '.join(skills)} developer India")
    qs += list(cfg.get("keywords") or [])
    seen, out = set(), []
    for q in qs:
        q = re.sub(r"\s+", " ", q).strip()[:255]
        if q and q.lower() not in seen:
            seen.add(q.lower())
            out.append(q)
    return out[:12]


async def next_query(db: AsyncSession, user_id: int, queries: list[str]) -> tuple[str, datetime | None]:
    """The query fetched longest ago (never-fetched first) and when it last succeeded."""
    rows = dict((await db.execute(
        select(HiringFeedRun.query, func.max(HiringFeedRun.started_at))
        .where(HiringFeedRun.user_id == user_id, HiringFeedRun.error.is_(None), HiringFeedRun.query.in_(queries))
        .group_by(HiringFeedRun.query))).all())
    q = min(queries, key=lambda x: (rows.get(x) is not None, _aware(rows.get(x)) or datetime.min.replace(tzinfo=timezone.utc)))
    return q, _aware(rows.get(q))


# ------------------------------------------------------------------ parsing

def _aware(d: datetime | None) -> datetime | None:
    return d.replace(tzinfo=timezone.utc) if d is not None and d.tzinfo is None else d


def author_key(url: str | None, name: str | None) -> str:
    if url:
        p = urlsplit(url.strip())
        return urlunsplit((p.scheme.lower() or "https", p.netloc.lower().removeprefix("www."),
                           p.path.rstrip("/").lower(), "", ""))[:512]
    return f"name:{(name or 'unknown').strip().lower()}"[:512]


def _avatar(author: dict) -> str | None:
    a = author.get("avatar") or author.get("picture") or author.get("profilePicture")
    if isinstance(a, dict):
        a = a.get("url")
    return a if isinstance(a, str) and a.startswith("https://") else None


def parse_items(items: list[dict], query: str) -> list[dict[str, Any]]:
    """Actor output → India hiring posts, one per distinct text."""
    out, seen = [], set()
    for p in items if isinstance(items, list) else []:
        if not isinstance(p, dict):
            continue
        text = (p.get("content") or "").strip()
        url = p.get("linkedinUrl") or p.get("shareLinkedinUrl")
        if not url or not str(url).startswith("https://") or not LI.is_india_hiring_post(text):
            continue
        sig = re.sub(r"\W+", "", text.lower())[:300]
        if sig in seen:  # the same post copy-pasted from several accounts
            continue
        seen.add(sig)
        author = p.get("author") or {}
        loc = next((m.group(0) for m in [LI.INDIA.search(text)] if m), None)
        posted = p.get("postedAt") or {}
        links = [a.get("hyperlink") for a in (p.get("contentAttributes") or [])
                 if isinstance(a, dict) and str(a.get("hyperlink") or "").startswith("http")]
        emails = list(dict.fromkeys(e.lower().rstrip(".") for e in EMAIL_RE.findall(text)))
        out.append({
            "post_key": str(p.get("id") or p.get("entityId") or hashlib.sha1(sig.encode()).hexdigest())[:255],
            "post_url": str(url)[:1024],
            "author_key": author_key(author.get("linkedinUrl"), author.get("name")),
            "author_name": (author.get("name") or None) and str(author["name"])[:255],
            "author_headline": (author.get("info") or author.get("position") or None) and str(author.get("info") or author.get("position"))[:500],
            "author_url": author.get("linkedinUrl") if str(author.get("linkedinUrl") or "").startswith("https://") else None,
            "author_avatar": _avatar(author),
            "author_type": (author.get("type") or "profile")[:20],
            "title": LI.extract_title(text)[:300],
            "company": (LI.extract_company(text, author) or None),
            "location": loc.title() if loc and not loc.startswith("₹") and "lpa" not in loc.lower() else "India",
            "text": text[:20000],
            "emails": emails[:5],
            "links": links[:5],
            "query": query,
            "posted_at": parse_datetime(posted.get("date") if isinstance(posted, dict) else posted),
        })
    return out


# ------------------------------------------------------------------ fetching

async def posts_fetched_last_24h(db: AsyncSession, user_id: int) -> int:
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    return int((await db.execute(select(func.coalesce(func.sum(HiringFeedRun.fetched), 0)).where(
        HiringFeedRun.user_id == user_id, HiringFeedRun.started_at >= since))).scalar_one())


APIFY_HINTS = {
    "user-or-token-not-found": "the token is wrong or was regenerated - copy it again from Apify Console → Settings → API & Integrations",
    "token-not-valid": "the token is wrong or was regenerated - copy it again from Apify Console → Settings → API & Integrations",
    "insufficient-permissions": "this token has limited permissions - create a token with full access, or allow it to run this actor",
    "actor-is-not-rented": "this actor needs a rental/subscription on Apify - open its page in Apify Store and start it once",
    "not-enough-usage-to-run-paid-actor": "your Apify account is out of credit or the plan doesn't allow paid actors",
    "platform-feature-disabled": "this Apify plan doesn't allow running this actor",
}


def apify_error(r: httpx.Response) -> str:
    """Apify's own error (type + message) with a hint, instead of a bare HTTP status."""
    try:
        body = r.json()
    except ValueError:
        body = None
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, str):
        err = {"message": err}
    err = err if isinstance(err, dict) else {}
    etype, msg = str(err.get("type") or ""), str(err.get("message") or "").strip()
    if r.status_code == 402 and not etype:
        etype = "not-enough-usage-to-run-paid-actor"
    hint = APIFY_HINTS.get(etype)
    detail = msg or f"HTTP {r.status_code}"
    if etype:
        detail = f"{detail} [{etype}]"
    return f"Apify: {detail}" + (f" - {hint}" if hint else "")


async def call_actor(query: str, max_posts: int, since: datetime | None, client: httpx.AsyncClient | None = None) -> list[dict]:
    s = get_settings()
    actor = (s.apify_linkedin_posts_actor or "harvestapi/linkedin-post-search").replace("/", "~")
    run_input: dict[str, Any] = {"searchQueries": [query], "maxPosts": max_posts, "sortBy": "date",
                                 "profileScraperMode": "short"}
    if since is not None:  # only posts newer than the previous fetch of this query (15 min overlap)
        run_input["postedLimitDate"] = (since - timedelta(minutes=15)).astimezone(timezone.utc).isoformat()
    else:
        run_input["postedLimit"] = "24h"
    own = client is None
    client = client or httpx.AsyncClient(timeout=httpx.Timeout(ACTOR_TIMEOUT_SECONDS + 30.0))
    try:
        r = await client.post(f"https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items",
                              params={"token": s.apify_token, "timeout": ACTOR_TIMEOUT_SECONDS}, json=run_input)
        if r.status_code >= 400:
            raise FeedError(apify_error(r), 502 if r.status_code != 402 else 402)
        data = r.json()
        return data if isinstance(data, list) else []
    finally:
        if own:
            await client.aclose()


async def fetch_once(db: AsyncSession, user: User, client: httpx.AsyncClient | None = None) -> HiringFeedRun:
    """Run one fetch for this user (one query) and save new posts. Commits."""
    if not get_settings().apify_token:
        raise FeedError("Set APIFY_TOKEN in .env to use the live hiring feed", 400)
    cfg = feed_settings(user)
    remaining = cfg["daily_post_limit"] - await posts_fetched_last_24h(db, user.id)
    if remaining <= 0:
        raise FeedError(f"Daily limit of {cfg['daily_post_limit']} posts reached; the feed resumes as the 24-hour window frees up", 429)
    profile = (await db.execute(select(CandidateProfile).where(
        CandidateProfile.user_id == user.id, CandidateProfile.is_active.is_(True)))).scalars().first()
    query, since = await next_query(db, user.id, build_queries(cfg, profile))
    run = HiringFeedRun(user_id=user.id, query=query, started_at=datetime.now(timezone.utc), fetched=0, kept=0, new_posts=0)
    db.add(run)
    await db.flush()
    try:
        items = await call_actor(query, min(cfg["posts_per_fetch"], remaining), since, client)
    except Exception as e:  # noqa: BLE001 - a failed fetch is recorded, the feed keeps going
        run.error = (str(e) or e.__class__.__name__)[:500]
        run.finished_at = datetime.now(timezone.utc)
        await db.commit()
        log.warning("hiring feed fetch failed for user %s: %s", user.id, run.error)
        return run
    run.fetched = len(items)
    posts = parse_items(items, query)
    run.kept = len(posts)
    if posts:
        existing = set((await db.execute(select(HiringPost.post_key).where(
            HiringPost.user_id == user.id, HiringPost.post_key.in_([p["post_key"] for p in posts])))).scalars())
        for p in posts:
            if p["post_key"] not in existing:
                db.add(HiringPost(user_id=user.id, **p))
                run.new_posts += 1
    run.finished_at = datetime.now(timezone.utc)
    await db.commit()
    return run


# ------------------------------------------------------------------ scheduler

async def due_users(db: AsyncSession, now: datetime | None = None) -> list[User]:
    now = now or datetime.now(timezone.utc)
    out = []
    for u in (await db.execute(select(User).where(User.is_active.is_(True)))).scalars():
        cfg = feed_settings(u)
        if not cfg["enabled"]:
            continue
        last = _aware((await db.execute(select(func.max(HiringFeedRun.started_at)).where(
            HiringFeedRun.user_id == u.id))).scalar_one_or_none())
        if last is not None and now - last < timedelta(minutes=cfg["interval_minutes"]) - timedelta(seconds=5):
            continue
        if await posts_fetched_last_24h(db, u.id) >= cfg["daily_post_limit"]:
            continue
        out.append(u)
    return out


async def tick(session_factory: async_sessionmaker | None = None) -> int:
    if FEED_LOCK.locked():
        return 0
    Session = session_factory or dbmod.session_factory()
    n = 0
    async with FEED_LOCK:
        async with Session() as db:
            for u in await due_users(db):
                try:
                    await fetch_once(db, u)
                    n += 1
                except FeedError as e:
                    log.info("hiring feed skipped for user %s: %s", u.id, e)
                    await db.rollback()
    return n


async def scheduler_loop() -> None:
    await asyncio.sleep(20)  # let the app finish starting up
    while True:
        try:
            if get_settings().apify_token:
                await tick()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the scheduler must survive any single failure
            log.exception("hiring feed tick failed")
        await asyncio.sleep(20)
