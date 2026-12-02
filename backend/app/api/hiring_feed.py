"""Live hiring feed: LinkedIn hiring posts in India, the people who post them most, feed settings."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.resume import active_profile
from app.config import get_settings
from app.core.security import get_current_user
from app.db import get_db
from app.models import HiringContact, HiringFeedRun, HiringPost, User
from app.schemas import page
from app.services import hiring_feed as svc

router = APIRouter(prefix="/api/hiring-feed", tags=["hiring-feed"])

FREQUENT_MIN_POSTS = 2  # posts in the window that make an author a "frequent hirer"


class FeedSettingsIn(BaseModel):
    enabled: bool | None = None
    interval_minutes: int | None = None
    posts_per_fetch: int | None = Field(None, ge=1, le=50)
    daily_post_limit: int | None = Field(None, ge=10)
    keywords: list[str] | None = Field(None, max_length=10)


class AuthorStatusIn(BaseModel):
    author_key: str = Field(min_length=1, max_length=512)
    status: Literal["contacted", "hidden"] | None = None


def _since(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


async def _contacts(db: AsyncSession, user_id: int) -> dict[str, str]:
    return dict((await db.execute(select(HiringContact.author_key, HiringContact.status)
                                  .where(HiringContact.user_id == user_id))).all())


async def _author_counts(db: AsyncSession, user_id: int, days: int) -> dict[str, int]:
    return dict((await db.execute(
        select(HiringPost.author_key, func.count(HiringPost.id))
        .where(HiringPost.user_id == user_id, HiringPost.first_seen_at >= _since(days))
        .group_by(HiringPost.author_key))).all())


def _post_out(p: HiringPost, count: int, status: str | None, skills: list[str]) -> dict:
    low = p.text.lower()
    return {
        "id": p.id, "post_url": p.post_url, "title": p.title, "company": p.company, "location": p.location,
        "text": p.text, "emails": p.emails or [], "links": p.links or [], "query": p.query,
        "posted_at": p.posted_at, "first_seen_at": p.first_seen_at,
        "author": {"key": p.author_key, "name": p.author_name, "headline": p.author_headline, "url": p.author_url,
                   "avatar": p.author_avatar, "type": p.author_type, "posts_30d": count,
                   "frequent": count >= FREQUENT_MIN_POSTS, "status": status},
        "matched_skills": [s for s in skills if s.lower() in low][:8],
    }


@router.get("")
async def list_posts(
    q: str | None = Query(None, max_length=100),
    show: Literal["active", "contacted", "hidden", "all"] = "active",
    frequent_only: bool = False,
    with_email: bool = False,
    matching_only: bool = False,
    page_no: int = Query(1, ge=1), page_size: int = Query(30, ge=1, le=100),
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    stmt = select(HiringPost).where(HiringPost.user_id == user.id)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(HiringPost.text.ilike(like), HiringPost.author_name.ilike(like),
                              HiringPost.company.ilike(like), HiringPost.title.ilike(like)))
    posts = (await db.execute(stmt.order_by(HiringPost.first_seen_at.desc(), HiringPost.id.desc()))).scalars().all()
    contacts = await _contacts(db, user.id)
    counts = await _author_counts(db, user.id, 30)
    prof = await active_profile(db, user.id)
    skills = [s.canonical for s in prof.skills] if prof else []
    items = []
    for p in posts:
        st = contacts.get(p.author_key)
        if show == "active" and st == "hidden" or show in ("contacted", "hidden") and st != show:
            continue
        cnt = counts.get(p.author_key, 1)
        if frequent_only and cnt < FREQUENT_MIN_POSTS or with_email and not p.emails:
            continue
        out = _post_out(p, cnt, st, skills)
        if matching_only and not out["matched_skills"]:
            continue
        items.append(out)
    total = len(items)
    return page(items[(page_no - 1) * page_size: page_no * page_size], total, page_no, page_size)


@router.get("/recruiters")
async def recruiters(
    days: int = Query(30, ge=1, le=365),
    min_posts: int = Query(1, ge=1, le=50),
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    """People and company pages ranked by how many India hiring posts they made recently."""
    posts = (await db.execute(select(HiringPost).where(
        HiringPost.user_id == user.id, HiringPost.first_seen_at >= _since(days))
        .order_by(HiringPost.first_seen_at.desc()))).scalars().all()
    contacts = await _contacts(db, user.id)
    by: dict[str, dict] = {}
    for p in posts:
        a = by.get(p.author_key)
        if a is None:
            a = by[p.author_key] = {
                "key": p.author_key, "name": p.author_name, "headline": p.author_headline, "url": p.author_url,
                "avatar": p.author_avatar, "type": p.author_type, "status": contacts.get(p.author_key),
                "posts": 0, "last_post_at": p.posted_at or p.first_seen_at, "titles": [], "companies": [],
                "emails": [], "latest_post_url": p.post_url,
            }
        a["posts"] += 1
        for k, v in (("titles", p.title), ("companies", p.company)):
            if v and v != "Not specified" and v not in a[k] and len(a[k]) < 5:
                a[k].append(v)
        for e in p.emails or []:
            if e not in a["emails"]:
                a["emails"].append(e)
    rows = [a for a in by.values() if a["posts"] >= min_posts and a["status"] != "hidden"]
    rows.sort(key=lambda a: (a["posts"], a["last_post_at"] or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    return {"items": rows[:200], "total": len(rows), "days": days}


@router.get("/status")
async def status(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    s = get_settings()
    cfg = svc.feed_settings(user)
    prof = await active_profile(db, user.id)
    runs = (await db.execute(select(HiringFeedRun).where(HiringFeedRun.user_id == user.id)
                             .order_by(HiringFeedRun.started_at.desc()).limit(10))).scalars().all()
    used = await svc.posts_fetched_last_24h(db, user.id)
    total = (await db.execute(select(func.count(HiringPost.id)).where(HiringPost.user_id == user.id))).scalar_one()
    last = runs[0].started_at if runs else None
    next_at = None
    if cfg["enabled"] and s.apify_token and s.hiring_feed_scheduler_enabled and used < cfg["daily_post_limit"]:
        next_at = max(datetime.now(timezone.utc), svc._aware(last) + timedelta(minutes=cfg["interval_minutes"])) if last else datetime.now(timezone.utc)
    return {
        "settings": cfg, "intervals": list(svc.INTERVALS), "max_daily_posts": s.hiring_feed_max_daily_posts,
        "apify_configured": bool(s.apify_token), "scheduler_running": s.hiring_feed_scheduler_enabled,
        "fetching": svc.FEED_LOCK.locked(), "queries": svc.build_queries(cfg, prof),
        "posts_total": total, "posts_fetched_24h": used,
        "cost_24h_usd": round(used * s.hiring_feed_price_per_post_usd, 3),
        "price_per_post_usd": s.hiring_feed_price_per_post_usd,
        "limit_reached": used >= cfg["daily_post_limit"], "last_fetch_at": last, "next_fetch_at": next_at,
        "runs": [{"query": r.query, "started_at": r.started_at, "fetched": r.fetched, "kept": r.kept,
                  "new_posts": r.new_posts, "error": r.error} for r in runs],
    }


@router.put("/settings")
async def put_settings(body: FeedSettingsIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    try:
        cfg = svc.save_feed_settings(user, body.model_dump(exclude_unset=True))
    except svc.FeedError as e:
        raise HTTPException(e.status, str(e)) from e
    if cfg["enabled"] and not get_settings().apify_token:
        raise HTTPException(400, "Set APIFY_TOKEN in .env first - the feed uses an Apify actor to read LinkedIn posts")
    await db.commit()
    return cfg


@router.post("/fetch")
async def fetch_now(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Fetch one query now (takes ~20–90 seconds)."""
    if svc.FEED_LOCK.locked():
        raise HTTPException(409, "A fetch is already running - new posts will appear in a moment")
    async with svc.FEED_LOCK:
        try:
            run = await svc.fetch_once(db, user)
        except svc.FeedError as e:
            raise HTTPException(e.status, str(e)) from e
    if run.error:
        raise HTTPException(502, f"Fetch failed: {run.error}")
    return {"query": run.query, "fetched": run.fetched, "kept": run.kept, "new_posts": run.new_posts}


@router.put("/authors/status")
async def set_author_status(body: AuthorStatusIn, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await db.execute(delete(HiringContact).where(HiringContact.user_id == user.id, HiringContact.author_key == body.author_key))
    if body.status:
        db.add(HiringContact(user_id=user.id, author_key=body.author_key, status=body.status))
    await db.commit()
    return {"author_key": body.author_key, "status": body.status}
