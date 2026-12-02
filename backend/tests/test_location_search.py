"""Search by location: chosen city/country, every platform, results outside it dropped."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx

from app.connectors.base import SearchContext

NOW = datetime.now(timezone.utc)


# ---------------------------------------------------------------- location matching
@pytest.mark.parametrize("loc,mode,city,country,remote,ok", [
    ("Bangalore, Karnataka", "onsite", "Bengaluru", "India", False, True),       # alias
    ("Bengaluru/Bangalore, Hyderabad", "onsite", "Hyderabad", "India", False, True),
    ("Gurgaon", "onsite", "Delhi", "India", False, True),                         # same metro area
    ("Mumbai", "onsite", "Pune", "India", False, False),
    ("Pune (Hybrid)", "hybrid", "Pune", "India", False, True),
    ("Remote", "remote", "Pune", "India", False, False),                          # remote not asked for
    ("Remote - India", "remote", "Pune", "India", True, True),
    ("Remote - USA only", "remote", "Pune", "India", True, False),                # remote elsewhere
    ("Chennai, Tamil Nadu", "onsite", None, "India", False, True),                # whole country
    ("London, UK", "onsite", None, "India", False, False),
    ("Dubai", "onsite", None, "United Arab Emirates", False, True),
    (None, "unknown", "Pune", "India", True, False),
])
def test_location_matches(loc, mode, city, country, remote, ok):
    from app.services.locations import location_matches
    assert location_matches(loc, mode, city=city, country=country, include_remote=remote) is ok


def test_place_helpers():
    from app.services.locations import country_code, mentions_place, names_for
    assert {"bengaluru", "bangalore"} <= names_for("Bengaluru")
    assert country_code("India") == "in" and country_code("uk") == "gb" and country_code("Atlantis") is None
    assert mentions_place("Hiring Python devs in Bangalore! DM me", "Bengaluru")
    assert not mentions_place("Hiring Python devs in Mumbai", "Pune")


# ---------------------------------------------------------------- Apify portal connectors
class _Resp:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self): ...

    def json(self):
        return self.data


class FakeApify:
    """Records each actor run and answers with the rows given for that actor."""

    def __init__(self, rows: dict[str, list]):
        self.rows, self.calls = rows, []

    async def post(self, url, **kw):
        actor = url.split("/acts/")[1].split("/")[0]
        self.calls.append((actor, kw["json"]))
        return _Resp(self.rows.get(actor, []))


def _ctx(**kw):
    base = dict(keywords=["Python Developer", "Backend Developer", "Django Developer"],
                candidate_skills=["Python", "Django", "PostgreSQL"], location_search=True,
                city="Pune", country="India", posted_within_days=7, locations=["Pune, India"])
    base.update(kw)
    return SearchContext(**base)


NAUKRI_ROW = {
    "id": "nk-1", "title": "Python Developer", "url": "https://www.naukri.com/job-listings-python-developer-nk-1",
    "company": {"name": "Pune Softworks", "logoUrl": "https://img.naukimg.com/logo.png", "websiteUrl": "https://punesoft.example"},
    "locations": [{"label": "Pune"}], "description": {"full": "<p>Python, Django, PostgreSQL, REST APIs</p>"},
    "experience": {"text": "1-3 Yrs"}, "salary": {"label": "Not disclosed"},
    "createdDate": int((NOW - timedelta(days=1)).timestamp() * 1000), "wfhType": "Work from office",
    "skills": {"preferred": ["Python"], "other": ["Django"]},
}


@pytest.mark.asyncio
async def test_naukri_connector_input_and_parse(monkeypatch):
    from app.config import get_settings
    from app.connectors.job_boards import NaukriApifyConnector
    monkeypatch.setattr(get_settings(), "apify_token", "t")
    monkeypatch.setattr(get_settings(), "apify_naukri_actor", None)
    c = NaukriApifyConnector()
    assert c.is_configured() and not c.runs_in_regular_search()  # paid: location searches only
    http = FakeApify({"valig~naukri-jobs-scraper": [NAUKRI_ROW, {"title": "No URL"}, {"title": "Accountant", "url": "https://x/1"}]})
    jobs = await c.search(http, _ctx())
    assert len(http.calls) == 2  # two keywords, run in parallel
    assert http.calls[0][1] == {"keywords": "Python Developer", "sort": "f", "jobAge": "7", "limit": 50, "location": "Pune"}
    assert [j.title for j in jobs] == ["Python Developer"]  # the accountant job is not relevant
    j = jobs[0]
    assert j.company_name == "Pune Softworks" and j.location == "Pune" and j.salary_text is None
    assert j.experience_text == "1-3 Yrs" and j.date_posted and "Django" in j.tags
    # Naukri only covers India
    assert await c.search(FakeApify({}), _ctx(country="United Kingdom", city="London")) == []


@pytest.mark.asyncio
async def test_linkedin_indeed_and_india_boards_inputs(monkeypatch):
    from app.config import get_settings
    from app.connectors.job_boards import IndeedApifyConnector, IndiaJobBoardsApifyConnector, LinkedInJobsApifyConnector
    monkeypatch.setattr(get_settings(), "apify_token", "t")
    for k in ("apify_linkedin_actor", "apify_indeed_actor", "apify_india_boards_actor"):
        monkeypatch.setattr(get_settings(), k, None)
    http = FakeApify({
        "valig~linkedin-jobs-scraper": [{"id": "li-1", "title": "Backend Developer (Python)", "companyName": "MidCo",
                                         "location": "Pune, Maharashtra, India", "url": "https://www.linkedin.com/jobs/view/1",
                                         "description": "Python Django AWS", "postedDate": NOW.isoformat()}],
        "valig~indeed-jobs-scraper": [{"key": "in-1", "title": "Django Developer", "jobUrl": "https://in.indeed.com/viewjob?jk=1",
                                       "employer": {"name": "Deccan Labs"}, "location": {"city": "Pune", "countryName": "India"},
                                       "description": {"text": "Python, Django"}, "datePublished": NOW.isoformat()}],
        "getascraper~india-job-inventory-feed": [{"title": "Python Developer", "company": "Shine Co", "location": "Pune",
                                                  "listingUrl": "https://www.shine.com/jobs/1", "sourcePlatform": "shine",
                                                  "listingKey": "shine:1", "description": "Python Django", "skills": ["Python"]}],
    })
    li = await LinkedInJobsApifyConnector().search(http, _ctx())
    ind = await IndeedApifyConnector().search(http, _ctx())
    feed = await IndiaJobBoardsApifyConnector().search(http, _ctx())
    assert li[0].company_name == "MidCo" and li[0].source_name == "LinkedIn (via Apify)"
    assert ind[0].location == "Pune, India" and ind[0].company_name == "Deccan Labs"
    assert feed[0].source_name == "Shine (via Apify)" and feed[0].url == "https://www.shine.com/jobs/1"
    inputs = {a: i for a, i in http.calls}
    assert inputs["valig~linkedin-jobs-scraper"]["location"] == "Pune, India"
    assert inputs["valig~linkedin-jobs-scraper"]["datePosted"] == "r604800"
    assert inputs["valig~indeed-jobs-scraper"] == {"country": "in", "title": "Backend Developer", "limit": 50,
                                                  "location": "Pune", "datePosted": "7"} or \
        inputs["valig~indeed-jobs-scraper"]["country"] == "in"
    feed_in = inputs["getascraper~india-job-inventory-feed"]
    assert feed_in["locations"] == ["Pune"] and "naukri" not in feed_in["sources"] and "foundit" in feed_in["sources"]
    assert "instahyre" not in feed_in["sources"]  # login-gated, never collected


@pytest.mark.asyncio
async def test_custom_actor_gets_generic_input(monkeypatch):
    from app.config import get_settings
    from app.connectors.job_boards import NaukriApifyConnector
    monkeypatch.setattr(get_settings(), "apify_token", "t")
    monkeypatch.setattr(get_settings(), "apify_naukri_actor", "someone/naukri-scraper")
    c = NaukriApifyConnector()
    assert c.runs_in_regular_search()  # explicitly configured -> used by every search
    http = FakeApify({"someone~naukri-scraper": [{"jobTitle": "Python Developer", "link": "https://n/1",
                                                  "companyName": "X", "location": "Pune"}]})
    jobs = await c.search(http, _ctx())
    assert http.calls[0][1]["keyword"] == "Python Developer" and http.calls[0][1]["location"] == "Pune, India"
    assert jobs[0].url == "https://n/1"


@pytest.mark.asyncio
async def test_curious_coder_linkedin_actor_gets_its_own_input(monkeypatch):
    from app.config import get_settings
    from app.connectors.job_boards import LinkedInJobsApifyConnector
    monkeypatch.setattr(get_settings(), "apify_token", "t")
    monkeypatch.setattr(get_settings(), "apify_linkedin_actor", "curious_coder/linkedin-jobs-scraper")
    http = FakeApify({"curious_coder~linkedin-jobs-scraper": [
        {"id": "9", "title": "Python Developer", "link": "https://www.linkedin.com/jobs/view/9", "companyName": "PCo",
         "location": "Pune, Maharashtra, India", "descriptionHtml": "<p>Python Django</p>", "postedAt": NOW.date().isoformat()}]})
    jobs = await LinkedInJobsApifyConnector().search(http, _ctx())
    assert http.calls[0][1] == {"keywords": "Python Developer", "location": "Pune, India", "datePosted": "pastWeek",
                                "limitPerSource": 50, "scrapeCompany": False}
    assert jobs[0].url == "https://www.linkedin.com/jobs/view/9" and jobs[0].company_name == "PCo"


@pytest.mark.asyncio
async def test_linkedin_posts_follow_city(monkeypatch):
    from app.config import get_settings
    from app.connectors.job_boards import LinkedInHiringPostsConnector
    monkeypatch.setattr(get_settings(), "apify_token", "t")
    posts = [
        {"id": "1", "linkedinUrl": "https://www.linkedin.com/posts/a-1",
         "content": "We're hiring a Python Developer in Pune! Django, PostgreSQL. Share your CV.", "author": {"name": "A"}},
        {"id": "2", "linkedinUrl": "https://www.linkedin.com/posts/b-2",
         "content": "We're hiring a Python Developer in Chennai. Django, PostgreSQL. Share your CV.", "author": {"name": "B"}},
    ]
    http = FakeApify({"harvestapi~linkedin-post-search": posts})
    jobs = await LinkedInHiringPostsConnector().search(http, _ctx())
    assert all("Pune" in q for q in http.calls[0][1]["searchQueries"])
    locs = {j.url: j.location for j in jobs}
    assert locs["https://www.linkedin.com/posts/a-1"] == "Pune"
    assert locs.get("https://www.linkedin.com/posts/b-2") == "India"  # dropped later by the location filter


# ---------------------------------------------------------------- end to end
@pytest.fixture
async def client(monkeypatch):
    from app import db as dbmod
    from app.config import get_settings
    from app.main import app
    s = get_settings()
    monkeypatch.setattr(s, "enabled_sources", "")
    monkeypatch.setattr(s, "apify_token", "test-token")
    for k in ("apify_naukri_actor", "apify_linkedin_actor", "apify_indeed_actor", "apify_india_boards_actor"):
        monkeypatch.setattr(s, k, None)
    async with dbmod.engine.begin() as conn:
        await conn.run_sync(dbmod.Base.metadata.drop_all)
        await conn.run_sync(dbmod.Base.metadata.create_all)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            yield c


async def _user_with_resume(client, resume_docx) -> dict:
    from app import db as dbmod
    from app.core.security import create_token
    from app.models import User
    async with dbmod.SessionLocal() as db:
        u = User(email="loc@example.com", password_hash="x", full_name="Loc User", settings={})
        db.add(u)
        await db.commit()
        h = {"Authorization": f"Bearer {create_token(u.id)}"}
    r = await client.post("/api/resume/upload", headers=h, files={"file": ("cv.docx", resume_docx, "application/octet-stream")})
    assert r.status_code == 201, r.text
    return h


async def _wait(client, h, sid):
    for _ in range(600):
        r = (await client.get(f"/api/search/status/{sid}", headers=h)).json()
        if r["status"] in ("completed", "failed", "cancelled"):
            return r
        await asyncio.sleep(0.1)
    raise AssertionError("search did not finish")


@pytest.mark.asyncio
async def test_location_search_end_to_end(client, resume_docx):
    h = await _user_with_resume(client, resume_docx)
    opts = (await client.get("/api/search/location/options", headers=h)).json()
    assert opts["countries"][0] == "India" and "Pune" in opts["cities"]["India"]
    by_key = {s["key"]: s for s in opts["sources"]}
    assert by_key["apify_naukri"]["configured"] and by_key["apify_naukri"]["paid"]
    assert "career_pages" in by_key
    uk = {s["key"]: s for s in (await client.get("/api/search/location/options", headers=h,
                                                  params={"country": "United Kingdom"})).json()["sources"]}
    assert uk["apify_naukri"]["covers_country"] is False and uk["apify_linkedin"]["covers_country"] is True

    assert (await client.post("/api/search/location", headers=h, json={"country": "India", "city": "Pune<script>"})).status_code == 422
    assert (await client.post("/api/search/location", headers=h, json={"country": "India", "sources": ["nope"]})).status_code == 422

    mumbai = {**NAUKRI_ROW, "id": "nk-2", "title": "Django Developer", "url": "https://www.naukri.com/job-listings-nk-2",
              "company": {"name": "Bombay Bytes"}, "locations": [{"label": "Mumbai"}]}
    with respx.mock(assert_all_called=False) as router:
        actor = router.post(url__regex=r"https://api\.apify\.com/v2/acts/valig~naukri-jobs-scraper/.*").mock(
            return_value=httpx.Response(200, json=[NAUKRI_ROW, mumbai]))
        router.route().mock(return_value=httpx.Response(404))
        r = await client.post("/api/search/location", headers=h, json={
            "country": "India", "city": "Pune", "posted_within_days": 7,
            "sources": ["apify_naukri", "remotive"]})  # remotive is remote-only -> skipped
        assert r.status_code == 202, r.text
        done = await _wait(client, h, r.json()["search_id"])
    assert done["status"] == "completed", done
    assert done["config"]["location_search"]["city"] == "Pune"
    sr = done["source_results"]
    assert sr["apify_naukri"]["status"] == "ok" and sr["remotive"]["status"] == "skipped"
    assert sr["remoteok"]["status"] == "skipped"  # not selected
    assert done["stats"]["outside_location"] == 1 and done["stats"]["companies_checked"] == 0
    body = json.loads(actor.calls[0].request.content)
    assert body["location"] == "Pune" and body["jobAge"] == "7"
    assert actor.calls[0].request.url.params["token"] == "test-token"

    jobs = (await client.get("/api/jobs", headers=h, params={"search_id": done["id"], "min_score": 0})).json()
    assert [j["title"] for j in jobs["items"]] == ["Python Developer"]
    assert jobs["items"][0]["location"] == "Pune"


@pytest.mark.asyncio
async def test_regular_search_never_runs_paid_portals(client, resume_docx, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "enabled_sources", "remotive,apify_naukri,apify_linkedin")
    h = await _user_with_resume(client, resume_docx)
    with respx.mock(assert_all_called=False) as router:
        apify = router.post(url__regex=r"https://api\.apify\.com/.*").mock(return_value=httpx.Response(200, json=[]))
        router.route().mock(return_value=httpx.Response(404))
        sid = (await client.post("/api/search/run", headers=h)).json()["search_id"]
        done = await _wait(client, h, sid)
    assert done["status"] == "completed"
    assert done["source_results"]["apify_naukri"]["status"] == "location_only"
    assert not apify.called
