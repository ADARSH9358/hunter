"""New Indian startups: list, refresh from public sources, find a startup's careers page."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.resume import active_profile
from app.connectors.ats import ATS_CONNECTORS
from app.connectors.base import SearchContext
from app.core.security import get_current_user
from app.db import get_db
from app.models import Company, Startup, User
from app.schemas import page
from app.services.company_discovery import CompanyDiscoveryService, domain_of
from app.services.http import PoliteHttp
from app.services.locations import names_for
from app.services.startup_discovery import LAST_RESULT, NEWS_FEEDS, REFRESH_LOCK, SOURCE_LABELS, refresh_startups, relevance

router = APIRouter(prefix="/api/startups", tags=["startups"])

AGE_DAYS = {"3m": 92, "6m": 183, "1y": 366, "2y": 731, "3y": 1096, "any": None}


def _aware(d: datetime | None) -> datetime | None:
    return d.replace(tzinfo=timezone.utc) if d and d.tzinfo is None else d


def _is_new(s: Startup, cutoff: datetime | None) -> bool:
    """Founded (YC batch) or funded after the cutoff."""
    if cutoff is None:
        return True
    if s.founded_year and s.founded_year >= cutoff.year:
        return True
    fd = _aware(s.funding_date)
    return bool(fd and fd >= cutoff)


def _out(s: Startup, company: Company | None, matched: list[str]) -> dict:
    return {
        "id": s.id, "name": s.name, "website": s.website, "logo_url": s.logo_url, "one_liner": s.one_liner,
        "description": s.description, "city": s.city, "sector": s.sector, "tags": s.tags or [],
        "team_size": s.team_size, "stage": s.stage, "batch": s.batch, "founded_year": s.founded_year,
        "is_hiring": s.is_hiring, "funding_round": s.funding_round, "funding_amount": s.funding_amount,
        "funding_date": s.funding_date, "news_title": s.news_title, "news_url": s.news_url,
        "profile_url": s.profile_url, "sources": [SOURCE_LABELS.get(x, x) for x in s.sources or []],
        "careers_url": s.careers_url or (company.careers_url if company else None),
        "careers_checked": bool(s.careers_checked_at or (company and company.last_checked_at)),
        "company_id": s.company_id, "open_jobs_count": company.open_jobs_count if company else 0,
        "first_seen_at": s.first_seen_at, "matched": matched,
    }


@router.get("")
async def list_startups(
    q: str | None = Query(None, max_length=100),
    city: str | None = Query(None, max_length=100),
    sector: str | None = Query(None, max_length=100),
    source: Literal["", "yc", "inc42", "yourstory", "entrackr", "ettech", "news"] = "",
    age: Literal["3m", "6m", "1y", "2y", "3y", "any"] = "2y",
    hiring_only: bool = False,
    matching_only: bool = False,
    sort: Literal["relevance", "newest", "funding", "name"] = "relevance",
    page_no: int = Query(1, ge=1), page_size: int = Query(24, ge=1, le=100),
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(select(Startup, Company).outerjoin(Company, Company.id == Startup.company_id))).all()
    prof = await active_profile(db, user.id)
    skills = [sk.canonical for sk in prof.skills] if prof else []
    roles = list((prof.data or {}).get("job_roles") or []) + list((prof.preferences or {}).get("preferred_roles") or []) if prof else []
    days = AGE_DAYS[age]
    cutoff = datetime.now(timezone.utc) - timedelta(days=days) if days else None
    city_names = names_for(city) if city else set()
    ql = (q or "").lower().strip()

    items = []
    for s, c in rows:
        if not _is_new(s, cutoff):
            continue
        if city_names and (s.city or "").lower() not in city_names:
            continue
        if sector and sector.lower() not in f"{s.sector or ''} {' '.join(s.tags or [])}".lower():
            continue
        srcs = s.sources or []
        if source == "news" and not any(x in NEWS_FEEDS for x in srcs) or source and source != "news" and source not in srcs:
            continue
        if hiring_only and not (s.is_hiring or (c and c.open_jobs_count)):
            continue
        if ql and ql not in f"{s.name} {s.one_liner or ''} {s.sector or ''} {' '.join(s.tags or [])}".lower():
            continue
        matched = relevance(s, skills, roles)
        if matching_only and not matched:
            continue
        items.append((s, c, matched))

    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

    def recency(s: Startup) -> datetime:
        fy = datetime(s.founded_year, 1, 1, tzinfo=timezone.utc) if s.founded_year else epoch
        return max(_aware(s.funding_date) or epoch, fy)

    if sort == "relevance":
        items.sort(key=lambda t: (len(t[2]), bool(t[0].is_hiring), recency(t[0])), reverse=True)
    elif sort == "newest":
        items.sort(key=lambda t: recency(t[0]), reverse=True)
    elif sort == "funding":
        items.sort(key=lambda t: _aware(t[0].funding_date) or epoch, reverse=True)
    else:
        items.sort(key=lambda t: t[0].name.lower())
    total = len(items)
    chunk = items[(page_no - 1) * page_size: page_no * page_size]
    return page([_out(s, c, m) for s, c, m in chunk], total, page_no, page_size)


@router.get("/meta")
async def startups_meta(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    total = (await db.execute(select(func.count(Startup.id)))).scalar_one()
    cities = (await db.execute(select(Startup.city, func.count(Startup.id)).where(Startup.city.is_not(None))
                               .group_by(Startup.city).order_by(func.count(Startup.id).desc()))).all()
    last = (await db.execute(select(func.max(Startup.updated_at)))).scalar_one()
    return {
        "total": total, "last_refreshed_at": last, "refreshing": REFRESH_LOCK.locked(),
        "cities": [{"name": c, "count": n} for c, n in cities],
        "sources": [{"key": k, "name": v} for k, v in SOURCE_LABELS.items()],
        "last_result": LAST_RESULT or None,
    }


@router.post("/refresh")
async def refresh(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Fetch the YC directory and the funding-news feeds now (takes ~10–40 seconds)."""
    if REFRESH_LOCK.locked():
        raise HTTPException(409, "A startup refresh is already running")
    result = await refresh_startups(db)
    await db.commit()
    return result


@router.post("/{startup_id}/careers")
async def find_careers(startup_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Look for the startup's public job board (Greenhouse/Lever/Ashby) or careers page.

    Once found, normal job searches read its openings like any other company's.
    """
    s = await db.get(Startup, startup_id)
    if s is None:
        raise HTTPException(404, "Startup not found")
    c = await db.get(Company, s.company_id) if s.company_id else None
    async with PoliteHttp() as http:
        svc = CompanyDiscoveryService(db, http, SearchContext(keywords=[]))
        try:
            _, ats, careers, _status = await asyncio.wait_for(
                svc._probe_one(s.name, s.normalized_name, domain_of(s.website)), 60)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001 - slow or broken sites
            ats, careers = None, None
    now = datetime.now(timezone.utc)
    if ats and not careers:
        careers = ATS_CONNECTORS[ats[0]].board_url(ats[1])
    s.careers_checked_at = now
    if careers:
        s.careers_url = careers[:512]
    if c is not None:
        if ats:
            c.ats_type, c.ats_slug = ats
        elif not careers and not c.ats_type:
            c.ats_type = "none"
        if careers:
            c.careers_url = c.careers_url or careers[:512]
            await svc._add_career_page(c, careers, ats)
        c.last_checked_at = None if careers else now  # found: crawl it first in the next search
    await db.commit()
    return {"careers_url": s.careers_url, "ats": ats[0] if ats else None, "found": bool(careers)}
