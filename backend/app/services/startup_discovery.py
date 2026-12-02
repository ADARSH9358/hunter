"""Find new Indian startups.

Sources (all free and public, no scraping of login-gated sites):
  * Y Combinator's public company directory, via the community-maintained yc-oss JSON
    mirror (https://github.com/yc-oss/api). Active YC companies based in India.
  * Startup-funding news RSS feeds from Inc42, YourStory, Entrackr and ET Tech. A startup that just raised
    money is usually about to hire; the startup's name, round and amount are read from
    the headline ("Spacetech startup Cosmoserve raises $6M in seed round").

Every startup is also registered as a ``Company`` (company_type "Startup"), so normal
searches probe it for a public ATS board / career page and pick up its open jobs.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Startup
from app.services.company_discovery import upsert_company
from app.services.http import PoliteHttp
from app.services.locations import canonical_city
from app.services.text_utils import normalize_company

log = logging.getLogger(__name__)

YC_URL = "https://yc-oss.github.io/api/companies/all.json"
NEWS_FEEDS: dict[str, list[str]] = {
    "inc42": ["https://inc42.com/feed/", "https://inc42.com/buzz/feed/"],
    "yourstory": ["https://yourstory.com/category/funding/feed"],
    "entrackr": ["https://entrackr.com/rss"],
    "ettech": ["https://economictimes.indiatimes.com/tech/funding/rssfeeds/78570540.cms"],
}
SOURCE_LABELS = {"yc": "Y Combinator directory", "inc42": "Inc42 funding news", "yourstory": "YourStory funding news",
                 "entrackr": "Entrackr funding news", "ettech": "ET Tech funding news"}
# YC writes "MH, India" when only the state is known
_STATES = {"MH": "Maharashtra", "KA": "Karnataka", "TS": "Telangana", "TG": "Telangana", "DL": "Delhi",
           "HR": "Haryana", "UP": "Uttar Pradesh", "TN": "Tamil Nadu", "WB": "West Bengal", "GJ": "Gujarat",
           "KL": "Kerala", "RJ": "Rajasthan", "AP": "Andhra Pradesh", "CH": "Chandigarh", "CT": "Chhattisgarh",
           "BR": "Bihar", "PB": "Punjab", "MP": "Madhya Pradesh", "OR": "Odisha", "GA": "Goa"}


@dataclass
class StartupInfo:
    name: str
    source: str
    website: str | None = None
    logo_url: str | None = None
    one_liner: str | None = None
    description: str | None = None
    city: str | None = None
    sector: str | None = None
    tags: list[str] = field(default_factory=list)
    team_size: int | None = None
    stage: str | None = None
    batch: str | None = None
    founded_year: int | None = None
    is_hiring: bool | None = None
    funding_round: str | None = None
    funding_amount: str | None = None
    funding_date: datetime | None = None
    news_title: str | None = None
    news_url: str | None = None
    profile_url: str | None = None


# ----------------------------------------------------------------------------- YC directory

def _batch_year(batch: str | None) -> int | None:
    m = re.search(r"(20\d\d)", batch or "")
    return int(m.group(1)) if m else None


def _yc_city(loc: str) -> str | None:
    known = canonical_city(loc)
    if known:
        return known
    first = loc.split(",")[0].strip()
    if first.lower() == "india":
        return None
    return _STATES.get(first, first)[:100] or None


def parse_yc(companies: list[dict]) -> list[StartupInfo]:
    out: list[StartupInfo] = []
    for c in companies:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        locs = str(c.get("all_locations") or "")
        if "India" not in (c.get("regions") or []) and "india" not in locs.lower():
            continue
        if (c.get("status") or "Active") != "Active":
            continue  # skip shut-down, acquired and public companies
        india_loc = next((p.strip() for p in locs.split(";") if "india" in p.lower()), locs)
        industry = " / ".join(x for x in (c.get("industry"), (c.get("subindustry") or "").split(" -> ")[-1]) if x)
        team = c.get("team_size")
        out.append(StartupInfo(
            name=str(c["name"])[:255], source="yc", website=c.get("website") or None,
            logo_url=c.get("small_logo_thumb_url") or None,
            one_liner=(c.get("one_liner") or None) and str(c["one_liner"])[:500],
            description=(c.get("long_description") or None) and str(c["long_description"])[:2000],
            city=_yc_city(india_loc),
            sector=industry[:100] or None, tags=[str(t) for t in (c.get("tags") or [])][:12],
            team_size=team if isinstance(team, int) and team > 0 else None,
            stage=c.get("stage") or None, batch=c.get("batch") or None, founded_year=_batch_year(c.get("batch")),
            is_hiring=bool(c.get("isHiring")), profile_url=c.get("url") or None,
        ))
    return out


# ----------------------------------------------------------------------------- funding news

_VERB = r"(?:raises|raised|bags|secures|gets|lands|closes|nets|mops up|picks up|scoops up|receives)"
_BACKER = r"(?:backs|invests in|invest in|funds|leads [^,;]*?(?:round|investment) in)"
_FUNDING_WORDS = re.compile(r"\b(funding|round|seed|series|investment|funds|capital|crore|cr|mn|million|bn|billion)\b|\$|₹", re.I)
AMOUNT = re.compile(r"(?:\$|₹|\brs\.?\s?|\binr\s?)\s?\d[\d.,]*\s?(?:mn|m|million|bn|b|billion|cr|crore|lakh)?\b", re.I)
ROUND = re.compile(r"\b(pre-seed|seed|pre-series [a-h]|series [a-h]\d?|bridge|angel|debt|growth|pre-ipo)\b", re.I)
# a headline whose "company" is really an investor, fund or regulator
_NOT_A_STARTUP = re.compile(
    r"\b(funds?|capital|ventures|partners|vcs?|investors?|bank|government|govt|centre|sebi|rbi|nbfc|finance|fincap|"
    r"holdings|pe|amc|angels?|accelerator|incubator|ministry|startups)\b|startup funding|funding roundup", re.I)
_SKIP_TITLE = re.compile(r"roundup|funding into|funding (?:falls|plunges|drops|rises|jumps)|weekly funding|this week", re.I)
# words that describe a startup ("Spacetech startup X", "Jewellery brand Y"); the name follows the last one
_DESCRIPTORS = {
    "startup", "startups", "brand", "platform", "company", "maker", "firm", "player", "unicorn", "app", "provider",
    "marketplace", "operator", "manufacturer", "chain", "label", "network", "aggregator", "lender", "neobank",
    "soonicorn", "venture", "developer", "solutions", "major",
}
SECTORS = {
    "fintech": "Fintech", "edtech": "Edtech", "healthtech": "Healthtech", "agritech": "Agritech",
    "spacetech": "Spacetech", "deeptech": "Deeptech", "insurtech": "Insurtech", "proptech": "Proptech",
    "legaltech": "Legaltech", "cleantech": "Cleantech", "climatetech": "Climate tech", "foodtech": "Foodtech",
    "traveltech": "Traveltech", "hrtech": "HR tech", "martech": "Martech", "adtech": "Adtech", "biotech": "Biotech",
    "medtech": "Medtech", "gaming": "Gaming", "saas": "SaaS", "d2c": "D2C", "ev": "EV", "ecommerce": "Ecommerce",
    "e-commerce": "Ecommerce", "logistics": "Logistics", "ai": "AI", "genai": "AI", "robotics": "Robotics",
    "cybersecurity": "Cybersecurity", "quick commerce": "Quick commerce", "b2b": "B2B", "wealthtech": "Fintech",
    "mobility": "Mobility", "drone": "Drones", "semiconductor": "Semiconductors", "beauty": "Beauty",
    "jewellery": "Jewellery", "snack": "Food & beverage", "nutrition": "Food & beverage",
}
_LAUNCH = re.compile(r"\b(?:launches|launched|floats|unveils|starts|founds)\s+(?:an?\s+|new\s+|own\s+)*"
                     r"(?P<pre>[^,;:]*?\bstartup\s+\S+(?:\s+\S+){0,3})", re.I)
_TRAIL = re.compile(r"\s+(?:to|in|at|for|with|from|as|via|led|amid|after|and|on|,|;|:|–|-)\s.*$", re.I)


def _clean(s: str) -> str:
    s = html.unescape(s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _strip_descriptors(phrase: str) -> tuple[str, str | None]:
    """'Former Flipkart Exec X's Scapia' -> 'Scapia'; 'Spacetech startup Cosmoserve' -> ('Cosmoserve', 'Spacetech')."""
    phrase = re.sub(r"^\s*(?:\[[^\]]*\]\s*)*(?:exclusive\s*:\s*)?", "", phrase, flags=re.I)
    phrase = re.split(r"[’']s\s+", phrase)[-1]
    tokens = phrase.split()
    low = [t.lower().strip(",.:;\"'‘’“”") for t in tokens]
    sector = next((SECTORS[w] for w in low if w in SECTORS), None)
    if sector is None:
        sector = next((SECTORS[k] for k in SECTORS if " " in k and k in " ".join(low)), None)
    cut = 0
    for i, w in enumerate(low[:-1]):  # never strip the last word: it is (part of) the name
        if w in _DESCRIPTORS or w in SECTORS or w.endswith("-backed") or w.endswith("-based") or w.endswith("-focused") \
                or w.endswith("-focussed") or w.endswith("-led"):
            cut = i + 1
    name = " ".join(tokens[cut:]).strip(" ,.:;\"'‘’“”")
    return name, sector


def parse_headline(title: str) -> dict | None:
    """Pull the startup name, round and amount out of a funding headline. None if it is not one."""
    t = _clean(title)
    if not t or _SKIP_TITLE.search(t):
        return None
    m = re.match(rf"^(?P<pre>.+?)\s+{_VERB}\b(?P<rest>.*)$", t, re.I)
    if m:
        pre, rest = m.group("pre"), m.group("rest")
        verb = t[len(pre):len(t) - len(rest)].strip().lower()
        if not _FUNDING_WORDS.search(rest):
            return None
        # "X secures naming rights for ₹65 Cr" is not a funding round: for these verbs the
        # thing received must be money or funding, named within the first few words
        head = " ".join(rest.split()[:4])
        if verb not in ("raises", "raised", "closes") and not (AMOUNT.search(head) or re.search(
                r"\b(funding|round|seed|series|investment|funds|backing|capital|grant)\b", head, re.I)):
            return None
    elif m := re.match(rf"^(?P<investor>.+?)\s+{_BACKER}\s+(?P<pre>.+)$", t, re.I):
        pre, rest = _TRAIL.sub("", m.group("pre")), t
    elif m := _LAUNCH.search(t):  # "Ex-Ultrahuman executive launches AI ring startup Aina ..."
        pre, rest = _TRAIL.sub("", m.group("pre")), ""
    else:
        return None
    name, sector = _strip_descriptors(pre)
    words = name.split()
    if not name or len(name) < 2 or len(words) > 5 or _NOT_A_STARTUP.search(name) or AMOUNT.search(name):
        return None
    if not re.search(r"[A-Za-z]", name) or name.lower() in {"it", "the startup", "startup", "this startup"}:
        return None
    amount = AMOUNT.search(rest)
    rnd = ROUND.search(rest)
    return {"name": name[:255], "sector": sector,
            "amount": re.sub(r"\s+", " ", amount.group(0)).strip()[:50] if amount else None,
            "round": rnd.group(1).title().replace("Pre-Ipo", "Pre-IPO")[:50] if rnd else None}


def _city_from_text(text: str) -> str | None:
    based = re.search(r"([A-Z][A-Za-z]+(?: [A-Z][A-Za-z]+)?)-based", text)
    if based:
        c = canonical_city(based.group(1))
        if c:
            return c
    return canonical_city(text)


def parse_feed(xml_bytes: bytes, source: str) -> list[StartupInfo]:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []
    out: list[StartupInfo] = []
    for item in root.iter("item"):
        title = _clean(item.findtext("title") or "")
        info = parse_headline(title)
        if not info:
            continue
        desc = _clean(item.findtext("description") or "")
        desc = re.sub(r"The post .*? appeared first on .*$", "", desc).strip()
        try:
            date = parsedate_to_datetime(item.findtext("pubDate") or "")
            date = date if date.tzinfo else date.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError, IndexError):
            date = None
        out.append(StartupInfo(
            name=info["name"], source=source, sector=info["sector"], description=desc[:1000] or None,
            city=_city_from_text(f"{title}. {desc}"), funding_round=info["round"], funding_amount=info["amount"],
            funding_date=date, founded_year=None, news_title=title[:500],
            news_url=(item.findtext("link") or "").strip()[:1024] or None,
        ))
    return out


# ----------------------------------------------------------------------------- fetching + saving

async def fetch_all(http: PoliteHttp, sources: set[str] | None = None) -> tuple[list[StartupInfo], dict[str, str]]:
    """Returns the startups found and a status per source ("ok: 12 startups" / "error: ...")."""
    sources = sources or {"yc", *NEWS_FEEDS}
    found: list[StartupInfo] = []
    status: dict[str, str] = {}
    if "yc" in sources:
        try:
            r = await http.get(YC_URL, timeout=90)
            r.raise_for_status()
            items = parse_yc(r.json())
            found += items
            status["yc"] = f"ok: {len(items)} startups"
        except Exception as e:  # noqa: BLE001 - one broken source must not stop the others
            log.warning("YC directory fetch failed: %s", e)
            status["yc"] = f"error: {type(e).__name__}"
    for src, urls in NEWS_FEEDS.items():
        if src not in sources:
            continue
        n, errors = 0, []
        for url in urls:
            try:
                r = await http.get(url, headers={"Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.5"})
                r.raise_for_status()
                items = parse_feed(r.content, src)
                found += items
                n += len(items)
            except Exception as e:  # noqa: BLE001
                log.warning("funding feed %s failed: %s", url, e)
                errors.append(type(e).__name__)
        status[src] = f"ok: {n} startups" if not errors or n else f"error: {', '.join(errors)}"
    return found, status


def _merge(s: Startup, i: StartupInfo) -> None:
    for attr in ("website", "logo_url", "one_liner", "description", "city", "sector", "team_size", "stage", "batch",
                 "founded_year", "profile_url"):
        val = getattr(i, attr)
        if val and (not getattr(s, attr) or i.source == "yc"):  # YC data is the most reliable
            setattr(s, attr, val)
    if i.tags:
        s.tags = list(dict.fromkeys([*(s.tags or []), *i.tags]))[:15]
    if i.is_hiring is not None:
        s.is_hiring = i.is_hiring
    # keep the most recent funding news
    if i.funding_date and (s.funding_date is None or _aware(i.funding_date) > _aware(s.funding_date)):
        s.funding_date, s.funding_round, s.funding_amount = i.funding_date, i.funding_round, i.funding_amount
        s.news_title, s.news_url = i.news_title, i.news_url
    if i.source not in (s.sources or []):
        s.sources = [*(s.sources or []), i.source]


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


async def save_startups(db: AsyncSession, items: list[StartupInfo]) -> tuple[int, int]:
    """Upsert startups (and their Company rows). Returns (new, updated)."""
    existing = {s.normalized_name: s for s in (await db.execute(select(Startup))).scalars().all()}
    new = updated = 0
    company_cache: dict = {}
    for i in items:
        norm = normalize_company(i.name)
        if not norm:
            continue
        s = existing.get(norm)
        if s is None and i.source != "yc":
            # news outlets disagree on names: "Cosmoserve" vs "Cosmoserve Space"
            s = next((e for k, e in existing.items() if k.startswith(norm + " ") or norm.startswith(k + " ")), None)
        if s is None:
            s = Startup(normalized_name=norm[:255], name=i.name, tags=[], sources=[],
                        first_seen_at=datetime.now(timezone.utc))
            db.add(s)
            existing[norm] = s
            new += 1
        else:
            updated += 1
        _merge(s, i)
        c = await upsert_company(db, name=s.name, website=s.website, logo=s.logo_url,
                                 discovered_via=f"startup: {SOURCE_LABELS.get(i.source, i.source)}",
                                 employees=s.team_size, size_source="YC directory" if s.team_size else None,
                                 company_type="Startup", cache=company_cache)
        if c is not None:
            await db.flush()
            s.company_id = c.id
    await db.flush()
    return new, updated


REFRESH_LOCK = asyncio.Lock()
LAST_RESULT: dict = {}


async def refresh_startups(db: AsyncSession, sources: set[str] | None = None) -> dict:
    """Fetch every source and save the startups. Caller commits; one refresh at a time."""
    async with REFRESH_LOCK:
        async with PoliteHttp() as http:
            items, status = await fetch_all(http, sources)
        new, updated = await save_startups(db, items)
    result = {"found": len(items), "new": new, "updated": updated, "sources": status,
              "at": datetime.now(timezone.utc).isoformat()}
    LAST_RESULT.clear()
    LAST_RESULT.update(result)
    return result


async def refresh_if_stale(session_factory, max_age_hours: int = 24) -> dict | None:
    """Daily background refresh (called by the scheduler loop)."""
    if REFRESH_LOCK.locked():
        return None
    async with session_factory() as db:
        last = (await db.execute(select(func.max(Startup.updated_at)))).scalar_one()
        if last is not None and datetime.now(timezone.utc) - _aware(last) < timedelta(hours=max_age_hours):
            return None
        result = await refresh_startups(db)
        await db.commit()
    log.info("Startups refreshed: %s new, %s updated", result["new"], result["updated"])
    return result


# ----------------------------------------------------------------------------- resume relevance

def _norm(s: str) -> str:
    return " " + re.sub(r"[^a-z0-9+#.]+", " ", (s or "").lower()) + " "


_GENERIC = {"ai": ["ai", "artificial intelligence", "llm", "genai", "generative ai", "machine learning"],
            "backend": ["api", "infrastructure", "developer tools", "backend"],
            "frontend": ["frontend", "web", "consumer", "design"],
            "data": ["data", "analytics"]}


def relevance(s: Startup, skills: list[str], roles: list[str]) -> list[str]:
    """Resume skills / role areas that this startup's description or tags mention."""
    text = _norm(" ".join([s.name or "", s.one_liner or "", s.description or "", s.sector or "", " ".join(s.tags or [])]))
    hits: list[str] = []
    for sk in skills:
        k = _norm(sk)
        if len(k.strip()) >= 2 and k in text and sk not in hits:
            hits.append(sk)
    role_text = " ".join(roles).lower()
    for area, words in _GENERIC.items():
        if re.search(rf"\b{area}\b|{'|'.join(map(re.escape, words))}", role_text) and \
                any(_norm(w) in text for w in words) and area.upper() not in hits:
            hits.append(area.upper() if area == "ai" else area.title())
    return hits[:6]
