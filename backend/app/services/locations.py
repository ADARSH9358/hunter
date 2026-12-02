"""Countries, cities and location matching for the "search by location" feature."""
from __future__ import annotations

import re

from app.services.text_utils import strip_accents

# country name -> ISO 3166-1 alpha-2 code (lower-case). India first: it has the most sources.
COUNTRIES: dict[str, str] = {
    "India": "in", "United States": "us", "United Kingdom": "gb", "Canada": "ca", "Australia": "au",
    "Germany": "de", "Netherlands": "nl", "France": "fr", "Ireland": "ie", "Singapore": "sg",
    "United Arab Emirates": "ae", "Saudi Arabia": "sa", "Qatar": "qa", "Malaysia": "my", "Japan": "jp",
    "New Zealand": "nz", "Poland": "pl", "Spain": "es", "Italy": "it", "Switzerland": "ch",
    "Sweden": "se", "South Africa": "za", "Brazil": "br", "Mexico": "mx", "Philippines": "ph",
    "Indonesia": "id", "Austria": "at", "Belgium": "be",
}

# popular cities per country (the UI also accepts any city typed by the user)
CITIES: dict[str, list[str]] = {
    "India": ["Bengaluru", "Hyderabad", "Pune", "Chennai", "Mumbai", "Navi Mumbai", "Thane", "Delhi", "New Delhi",
              "Gurugram", "Noida", "Greater Noida", "Faridabad", "Kolkata", "Ahmedabad", "Gandhinagar", "Vadodara",
              "Surat", "Jaipur", "Kochi", "Thiruvananthapuram", "Coimbatore", "Madurai", "Mysuru", "Mangaluru",
              "Hubli", "Indore", "Bhopal", "Nagpur", "Nashik", "Aurangabad", "Chandigarh", "Mohali", "Panchkula",
              "Lucknow", "Kanpur", "Dehradun", "Bhubaneswar", "Visakhapatnam", "Vijayawada", "Guwahati", "Patna",
              "Ranchi", "Raipur", "Goa", "Siliguri", "Durgapur"],
    "United States": ["New York", "San Francisco", "Seattle", "Austin", "Boston", "Chicago", "Los Angeles",
                      "Atlanta", "Dallas", "Denver"],
    "United Kingdom": ["London", "Manchester", "Edinburgh", "Cambridge", "Bristol", "Birmingham"],
    "Canada": ["Toronto", "Vancouver", "Montreal", "Ottawa", "Calgary"],
    "Australia": ["Sydney", "Melbourne", "Brisbane", "Perth"],
    "Germany": ["Berlin", "Munich", "Hamburg", "Frankfurt"],
    "Netherlands": ["Amsterdam", "Rotterdam", "Eindhoven"],
    "Singapore": ["Singapore"],
    "United Arab Emirates": ["Dubai", "Abu Dhabi", "Sharjah"],
    "Ireland": ["Dublin", "Cork"],
}

# every spelling a posting may use for the same place (all lower-case, accent-free)
_ALIASES: list[set[str]] = [
    {"bengaluru", "bangalore", "blr"},
    {"gurugram", "gurgaon"},
    {"mumbai", "bombay"},
    {"chennai", "madras"},
    {"kolkata", "calcutta"},
    {"thiruvananthapuram", "trivandrum"},
    {"kochi", "cochin", "ernakulam"},
    {"mysuru", "mysore"},
    {"mangaluru", "mangalore"},
    {"vadodara", "baroda"},
    {"pune", "poona"},
    {"visakhapatnam", "vizag"},
    {"puducherry", "pondicherry"},
    {"hubli", "hubballi"},
    {"delhi", "new delhi"},
    {"mohali", "sas nagar"},
    {"united states", "usa", "u s", "us"},
    {"united kingdom", "uk", "england", "great britain"},
    {"united arab emirates", "uae"},
]
# a search for one of these also accepts the neighbouring cities of the same metro area
_METRO: dict[str, set[str]] = {
    "delhi": {"delhi", "new delhi", "ncr", "delhi ncr", "gurgaon", "gurugram", "noida", "greater noida", "faridabad", "ghaziabad"},
    "new delhi": {"delhi", "new delhi", "ncr", "delhi ncr"},
    "mumbai": {"mumbai", "bombay", "navi mumbai", "thane"},
    "chandigarh": {"chandigarh", "mohali", "panchkula", "tricity"},
}
REMOTE = re.compile(r"\b(remote|work from home|wfh|anywhere)\b", re.I)


def _norm(s: str | None) -> str:
    s = strip_accents(s or "").lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def names_for(place: str | None) -> set[str]:
    """All spellings of a city/country, e.g. 'Bengaluru' -> {'bengaluru', 'bangalore', 'blr'}."""
    p = _norm(place)
    if not p:
        return set()
    out = {p}
    for group in _ALIASES:
        if p in group:
            out |= group
    for name in list(out):
        out |= _METRO.get(name, set())
    return out


def _mentions(text: str, names: set[str]) -> bool:
    t = f" {_norm(text)} "
    # 'us' / 'uk' are only trusted as whole words in a short location string, never in descriptions
    return any(f" {n} " in t for n in names if len(n) > 2 or len(t) < 60)


def mentions_place(text: str | None, place: str | None) -> bool:
    """Does free text (e.g. a LinkedIn post) name this city/country or one of its spellings?"""
    names = {n for n in names_for(place) if len(n) > 2}
    return bool(text and names and _mentions(text, names))


def country_code(country: str | None) -> str | None:
    if not country:
        return None
    if country in COUNTRIES:
        return COUNTRIES[country]
    lc = _norm(country)
    for name, code in COUNTRIES.items():
        if _norm(name) == lc or lc in names_for(name):
            return code
    return None


def search_label(city: str | None, country: str | None) -> str:
    return ", ".join(x for x in (city, country) if x)


def location_matches(location: str | None, work_mode: str | None, *, city: str | None, country: str | None,
                     include_remote: bool) -> bool:
    """Does a posting's location fit the chosen city (or the country when no city was chosen)?

    Remote jobs count only when ``include_remote`` is on; a remote job that names another
    country ("Remote - US") is still excluded.
    """
    loc = location or ""
    remote = work_mode == "remote" or bool(REMOTE.search(loc))
    other_cities = names_for(city) if city else set()
    if other_cities and _mentions(loc, other_cities):
        return True
    if not city and country and _mentions(loc, names_for(country) | {_norm(c) for c in CITIES.get(country, [])}):
        return True
    if remote and include_remote:
        # "Remote", "Remote - India", "Anywhere" are fine; "Remote - USA only" is not
        countries = [n for n in COUNTRIES if n != country]
        named_other = any(_mentions(loc, names_for(n)) for n in countries) and not (country and _mentions(loc, names_for(country)))
        return not named_other
    return False


def canonical_city(text: str | None, country: str = "India") -> str | None:
    """First known city of ``country`` named in free text, in its canonical spelling
    ('Bangalore, KA' -> 'Bengaluru'). Longer names win ('Navi Mumbai' before 'Mumbai')."""
    if not text:
        return None
    t = f" {_norm(text)} "
    best: tuple[int, int, str] | None = None
    for city in CITIES.get(country, []):
        spellings = {_norm(city)}
        for group in _ALIASES:
            if _norm(city) in group:
                spellings |= group
        for s in spellings:
            if len(s) > 2 and f" {s} " in t:
                pos = t.index(f" {s} ")
                cand = (pos, -len(s), city)
                if best is None or cand < best:
                    best = cand
    return best[2] if best else None
