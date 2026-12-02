"""New Indian startups: headline parsing, YC directory filtering, saving and the API."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.services import startup_discovery as sd
from app.services.locations import canonical_city


@pytest.mark.parametrize("title,name,amount,rnd", [
    ("Spacetech startup Cosmoserve raises $6M in seed round", "Cosmoserve", "$6M", "Seed"),
    ("[Update] Greenjoules Closes Series B Round At ₹150 Cr", "Greenjoules", "₹150 Cr", "Series B"),
    ("Former Flipkart Exec Anil Goteti’s Scapia Raises $9 Mn In Seed Funding", "Scapia", "$9 Mn", "Seed"),
    ("Y Combinator-Backed Fintech Karbon Card Raises $15 Mn; Plans Neobank", "Karbon Card", "$15 Mn", None),
    ("Tiger Global Leads $32 Mn Round In Gold Investment Startup Jar At $200 Mn Valuation", "Jar", "$32 Mn", None),
    ("Healthy snack brand Troovy raises Rs 100 Cr in Series B round led by Fireside Ventures", "Troovy", "Rs 100 Cr", "Series B"),
    ("Sachin Tendulkar backs Hitwicket maker Metasports Interactive", "Metasports Interactive", None, None),
    ("Ex-Ultrahuman executive launches AI ring startup Aina for agentic interactions", "Aina", None, None),
])
def test_funding_headlines(title, name, amount, rnd):
    got = sd.parse_headline(title)
    assert got and got["name"] == name and got["amount"] == amount and got["round"] == rnd


@pytest.mark.parametrize("title", [
    "Daksham Capital raises Rs 125 Cr in first close of Rs 300 Cr fund",     # a fund, not a startup
    "ValueQuest Tristar Fund raises over Rs 2,100 Cr for advanced manufacturing",
    "InMobi Secures Naming Rights For Bengaluru’s Metro Station For ₹65 Cr",  # not funding
    "(Weekly funding roundup Oct 31-Nov 6) Sharp rise in capital inflow",
    "VC funding into Indian startups plunges 66% in October",
    "Rentomojo Q2 Revenue Jumps 53% YoY To ₹142 Cr, Net Profit Slumps 63%",
    "IIFL Finance to raise Rs 6,414 Cr led by Blackstone",
])
def test_non_startup_headlines_are_ignored(title):
    assert sd.parse_headline(title) is None


def test_canonical_city():
    assert canonical_city("Bangalore, KA, India") == "Bengaluru"
    assert canonical_city("Navi Mumbai, MH") == "Navi Mumbai"
    assert canonical_city("Gurgaon") == "Gurugram"
    assert canonical_city("San Francisco, CA") is None


def test_parse_yc_keeps_active_indian_startups():
    rows = [
        {"name": "Adalat AI", "all_locations": "Bengaluru, KA, India; Remote", "regions": ["India"], "status": "Active",
         "batch": "Fall 2026", "team_size": 80, "isHiring": True, "industry": "Government", "tags": ["AI", "Legal"],
         "website": "https://adalat.ai/", "url": "https://www.ycombinator.com/companies/adalat-ai"},
        {"name": "Old Co", "all_locations": "Mumbai, MH, India", "regions": ["India"], "status": "Inactive"},
        {"name": "US Co", "all_locations": "San Francisco, CA, USA", "regions": ["United States"], "status": "Active"},
        {"name": "State Only", "all_locations": "MH, India", "regions": ["India"], "status": "Active", "batch": "W24"},
    ]
    out = {s.name: s for s in sd.parse_yc(rows)}
    assert set(out) == {"Adalat AI", "State Only"}
    a = out["Adalat AI"]
    assert a.city == "Bengaluru" and a.founded_year == 2026 and a.is_hiring and a.team_size == 80
    assert out["State Only"].city == "Maharashtra"


FEED = """<?xml version="1.0"?><rss><channel><title>Funding</title>
<item><title>Spacetech startup Cosmoserve raises $6M in seed round</title><link>https://example.com/a</link>
<description>&lt;p&gt;Hyderabad-based Cosmoserve will hire engineers.&lt;/p&gt;</description>
<pubDate>Thu, 05 Nov 2026 13:35:19 GMT</pubDate></item>
<item><title>Lenskart Q2 net profit more than doubles to Rs 232 crore</title><link>https://example.com/b</link></item>
</channel></rss>"""


def test_parse_feed():
    items = sd.parse_feed(FEED.encode(), "yourstory")
    assert len(items) == 1
    i = items[0]
    assert i.name == "Cosmoserve" and i.city == "Hyderabad" and i.sector == "Spacetech"
    assert i.funding_date == datetime(2026, 11, 5, 13, 35, 19, tzinfo=timezone.utc)
    assert sd.parse_feed(b"<not xml", "x") == []


@pytest.fixture
async def client():
    from app import db as dbmod
    from app.main import app
    async with dbmod.engine.begin() as conn:
        await conn.run_sync(dbmod.Base.metadata.drop_all)
        await conn.run_sync(dbmod.Base.metadata.create_all)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            yield c


async def _user(client) -> dict:
    from app import db as dbmod
    from app.core.security import create_token
    from app.models import User
    async with dbmod.SessionLocal() as db:
        u = User(email="st@example.com", password_hash="x", full_name="St User", settings={})
        db.add(u)
        await db.commit()
        return {"Authorization": f"Bearer {create_token(u.id)}"}


@pytest.mark.asyncio
async def test_refresh_and_list(client, monkeypatch):
    recent = datetime.now(timezone.utc) - timedelta(days=5)
    yc = sd.StartupInfo(name="Adalat AI", source="yc", city="Bengaluru", founded_year=datetime.now().year,
                        is_hiring=True, team_size=80, tags=["AI", "Python"], one_liner="AI OS for courts",
                        website="https://adalat.ai")
    old = sd.StartupInfo(name="Oldie", source="yc", city="Pune", founded_year=2012)
    news = [sd.StartupInfo(name="Cosmoserve", source="yourstory", city="Hyderabad", funding_date=recent,
                           funding_amount="$6M", funding_round="Seed", news_title="Cosmoserve raises $6M"),
            # the same startup under a longer name from another outlet is merged, not duplicated
            sd.StartupInfo(name="Cosmoserve Space", source="entrackr", funding_date=recent, funding_amount="$6 Mn")]

    async def fake_fetch(http, sources=None):
        return [yc, old, *news], {"yc": "ok: 2 startups", "yourstory": "ok: 1 startups"}
    monkeypatch.setattr(sd, "fetch_all", fake_fetch)

    h = await _user(client)
    r = await client.post("/api/startups/refresh", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["new"] == 3

    body = (await client.get("/api/startups", headers=h)).json()
    names = [s["name"] for s in body["items"]]
    assert set(names) == {"Adalat AI", "Cosmoserve"}  # 'Oldie' (2012) is older than the default 2 years
    cs = next(s for s in body["items"] if s["name"] == "Cosmoserve")
    assert set(cs["sources"]) == {"YourStory funding news", "Entrackr funding news"}

    assert [s["name"] for s in (await client.get("/api/startups", headers=h, params={"age": "any"})).json()["items"]].count("Oldie") == 1
    blr = (await client.get("/api/startups", headers=h, params={"city": "Bangalore"})).json()["items"]
    assert [s["name"] for s in blr] == ["Adalat AI"]
    hiring = (await client.get("/api/startups", headers=h, params={"hiring_only": True})).json()["items"]
    assert [s["name"] for s in hiring] == ["Adalat AI"]
    news_only = (await client.get("/api/startups", headers=h, params={"source": "news"})).json()["items"]
    assert [s["name"] for s in news_only] == ["Cosmoserve"]

    meta = (await client.get("/api/startups/meta", headers=h)).json()
    assert meta["total"] == 3 and {"name": "Bengaluru", "count": 1} in meta["cities"]

    # startups are registered as companies, so normal searches crawl their career pages
    from sqlalchemy import select
    from app import db as dbmod
    from app.models import Company
    async with dbmod.SessionLocal() as db:
        c = (await db.execute(select(Company).where(Company.name == "Adalat AI"))).scalar_one()
        assert c.company_type == "Startup" and c.domain == "adalat.ai" and c.employee_count == 80
