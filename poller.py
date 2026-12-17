#!/usr/bin/env python3
"""Poll company ATS job boards, filter by title, alert new matches to Discord."""

import html
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlparse

import requests

ROOT = Path(__file__).parent

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
}

STALE_DAYS = 14

US_LOCATION_RE = re.compile(r"\bunited states\b|\bu\.s\.a?\.?\b|\busa\b", re.IGNORECASE)
# A bare "US" ("US", "US - Remote"). Case-sensitive so the word "us" in prose doesn't count.
US_CODE_RE = re.compile(r"(?<![A-Za-z])US(?![A-Za-z])")

US_STATE_ABBREVS = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN",
    "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV",
    "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN",
    "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC",
}
US_STATE_NAMES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut",
    "delaware", "florida", "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa",
    "kansas", "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan",
    "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada",
    "new hampshire", "new jersey", "new mexico", "new york", "north carolina",
    "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island",
    "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont",
    "virginia", "washington", "west virginia", "wisconsin", "wyoming",
}
US_CITY_HINTS = {
    "san francisco", "new york", "seattle", "boston", "austin", "chicago",
    "los angeles", "san jose", "cupertino", "redmond", "mountain view", "sunnyvale",
    "menlo park", "palo alto", "bellevue", "denver", "atlanta", "dallas", "houston",
    "phoenix", "san diego", "portland", "pittsburgh", "raleigh", "durham",
    "nashville", "miami", "minneapolis", "detroit", "philadelphia",
    "salt lake city", "charlotte", "santa barbara", "santa clara",
}

# Some companies use US city names as internal campus/building codenames at
# non-US sites (e.g. Micron's "Hyderabad - Phoenix Aquila, India"). If the
# location text names a non-US country outright, trust that over any city hint.
NON_US_COUNTRY_RE = re.compile(
    r"\b(india|china|japan|germany|france|spain|italy|poland|ireland|israel|"
    r"canada|mexico|brazil|argentina|australia|singapore|malaysia|philippines|"
    r"vietnam|thailand|indonesia|taiwan|korea|hong kong|united kingdom|"
    r"netherlands|belgium|switzerland|austria|sweden|norway|denmark|finland|"
    r"portugal|greece|turkey|russia|ukraine|romania|hungary|czech republic|"
    r"slovakia|south africa|egypt|saudi arabia|united arab emirates|qatar|"
    r"costa rica|colombia|chile|peru|panama|new zealand|scotland|england|"
    r"dominican republic|morocco|kenya|nigeria|pakistan|bangladesh)\b",
    re.IGNORECASE,
)


def is_us_job(job):
    country_code = job.get("country_code")
    if country_code:
        return country_code.upper() in ("US", "USA")

    text = (job.get("location") or "").strip()
    if not text:
        return False

    # Some ATS platforms (e.g. iCIMS) format locations as "CC-ST-City" with a
    # leading ISO-style country-code prefix. That prefix is authoritative for
    # this specific structure, even for an ambiguous code like "IN" (India's
    # country code, but also Indiana's postal abbreviation) -- in this format
    # it's always the country slot, so trust the prefix over the generic
    # state-abbreviation guessing below, which would otherwise misread e.g.
    # "IN-Hyderabad" as Indiana.
    prefix_m = re.match(r"^([A-Z]{2})-", text)
    if prefix_m:
        return prefix_m.group(1) == "US"

    lower = text.lower()
    if NON_US_COUNTRY_RE.search(lower):
        return False
    if US_LOCATION_RE.search(lower) or US_CODE_RE.search(text):
        return True
    if any(re.search(rf"\b{re.escape(name)}\b", lower) for name in US_STATE_NAMES):
        return True
    if any(city in lower for city in US_CITY_HINTS):
        return True
    last_segment = re.split(r"[,/]", text)[-1].strip()
    segment_tokens = re.split(r"[\s\-]+", last_segment)
    return any(tok.upper() in US_STATE_ABBREVS for tok in segment_tokens if tok)


def _metro_re(cities, extra_phrases=()):
    pattern = r"\b(" + "|".join(re.escape(c) for c in cities) + r")\b"
    for phrase in extra_phrases:
        pattern += r"|\b" + phrase + r"\b"
    return re.compile(pattern, re.IGNORECASE)


METRO_REGEX = {
    "seattle": _metro_re(
        {
            "seattle", "bellevue", "redmond", "kirkland", "renton", "tacoma",
            "everett", "bothell", "issaquah", "sammamish", "kent", "auburn",
            "federal way", "mercer island", "woodinville", "lynnwood",
            "kenmore", "shoreline", "burien", "seatac", "tukwila", "newcastle",
            "snoqualmie", "duvall", "marysville", "edmonds",
            "mountlake terrace", "mukilteo", "puyallup", "bremerton",
            "snohomish", "monroe",
        },
        ["greater seattle", "seattle metro", "puget sound", "sea"],
    ),
    "san francisco": _metro_re(
        {
            "san francisco", "oakland", "berkeley", "san jose", "palo alto",
            "mountain view", "menlo park", "sunnyvale", "santa clara",
            "redwood city", "cupertino", "fremont", "south san francisco",
            "san mateo", "burlingame", "daly city", "emeryville", "alameda",
            "walnut creek", "san rafael", "foster city", "milpitas",
            "campbell", "los gatos", "saratoga", "pleasanton", "dublin",
            "san ramon", "concord", "richmond", "hayward", "union city",
            "morgan hill", "los altos", "belmont", "millbrae",
        },
        ["bay area", "sf bay area", "silicon valley", "sf"],
    ),
    "chicago": _metro_re(
        {
            "chicago", "evanston", "oak park", "schaumburg", "naperville",
            "skokie", "niles", "cicero", "elgin", "aurora", "joliet",
            "waukegan", "arlington heights", "downers grove", "oak brook",
            "rosemont", "deerfield", "northbrook", "glenview", "wheaton",
            "hoffman estates", "elk grove village", "bolingbrook",
            "orland park", "tinley park", "palatine",
        },
        ["chicagoland"],
    ),
    "new york": _metro_re(
        {
            "new york", "brooklyn", "manhattan", "queens", "bronx",
            "staten island", "jersey city", "hoboken", "long island city",
            "newark", "weehawken", "white plains", "yonkers", "secaucus",
            "stamford", "greenwich",
        },
        ["nyc", "new york city"],
    ),
}


def is_seattle_job(job):
    return is_in_metro(job, ["seattle"])


def is_in_metro(job, metro_names):
    text = (job.get("location") or "").strip()
    if not text:
        return False
    prefix_m = re.match(r"^([A-Z]{2})-", text)
    if prefix_m and prefix_m.group(1) != "US":
        return False
    if NON_US_COUNTRY_RE.search(text.lower()):
        return False
    for name in metro_names:
        regex = METRO_REGEX.get(name)
        if regex and regex.search(text):
            return True
    return False


def parse_date(text, fmt):
    if not text:
        return None
    try:
        return datetime.strptime(text, fmt).timestamp()
    except ValueError:
        return None


def parse_iso_date(text):
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def parse_workday_relative_date(text):
    if not text:
        return None
    lower = text.strip().lower()
    now = time.time()
    if "today" in lower:
        return now
    if "yesterday" in lower:
        return now - 86400
    m = re.search(r"(\d+)\+?\s*days?\s*ago", lower)
    if m:
        return now - int(m.group(1)) * 86400
    return None


def request_with_retry(method, url, max_retries=5, timeout=20, **kwargs):
    for attempt in range(max_retries):
        try:
            resp = requests.request(method, url, timeout=timeout, headers=HEADERS, **kwargs)
        except requests.exceptions.RequestException:
            if attempt < max_retries - 1:
                time.sleep(min(2**attempt, 30))
                continue
            raise
        if resp.status_code in (429, 503) and attempt < max_retries - 1:
            retry_after = resp.headers.get("Retry-After")
            wait = float(retry_after) if retry_after else min(2**attempt, 30)
            time.sleep(wait)
            continue
        resp.raise_for_status()
        return resp




def fetch_greenhouse(company):
    slug = company["slug"]
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    resp = request_with_retry("GET", url, params={"content": "true"})
    jobs = resp.json().get("jobs", [])
    result = []
    for j in jobs:
        offices = j.get("offices") or []
        # Some boards (e.g. NYT) leave the office's location null, so fall back
        # to the job's own location name.
        office_location = offices[0].get("location") if offices else None
        location = office_location or (j.get("location") or {}).get("name", "")
        result.append(
            {
                "id": str(j["id"]),
                "title": j["title"],
                "url": j.get("absolute_url", ""),
                "location": location,
                # Tried when the location text can't be placed (Stripe writes "N/A",
                # "NYC-Privy"), since the office name usually can ("US").
                "other_locations": [x for o in offices for x in (o.get("name"), o.get("location")) if x],
                "posted_ts": parse_iso_date(j.get("first_published")),
                "description": strip_html(j.get("content", "")),
            }
        )
    return result


def fetch_lever(company):
    slug = company["slug"]
    api_host = company.get("api_host", "api.lever.co")
    url = f"https://{api_host}/v0/postings/{slug}?mode=json"
    resp = request_with_retry("GET", url)
    jobs = resp.json()
    return [
        {
            "id": j.get("id", j.get("text", "")),
            "title": j.get("text", ""),
            "url": j.get("hostedUrl", ""),
            "country_code": j.get("country"),
            # City filters (e.g. Seattle) need place names, not just the country code.
            "location": (j.get("categories") or {}).get("location", ""),
            "other_locations": (j.get("categories") or {}).get("allLocations") or [],
            "description": strip_html(j.get("descriptionPlain") or j.get("description", "")),
        }
        for j in jobs
    ]


def fetch_ashby(company):
    slug = company["slug"]
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    resp = request_with_retry("GET", url)
    jobs = resp.json().get("jobs", [])
    result = []
    for j in jobs:
        country = (
            (j.get("address") or {}).get("postalAddress", {}).get("addressCountry")
        )
        result.append(
            {
                "id": j.get("id", ""),
                "title": j.get("title", ""),
                "url": j.get("jobUrl", ""),
                "location": j.get("location", "") or country or "",
                "posted_ts": parse_iso_date(j.get("publishedAt")),
                "description": strip_html(j.get("descriptionPlain", "")),
            }
        )
    return result


def fetch_phenom(company):
    host = company["host"]
    domain = company["domain"]
    careers_path = company.get("careers_path", "/careers/job")
    query = company.get("query", "")
    api_url = f"https://{host}/api/pcsx/search"

    jobs = []
    start = 0
    page_size = 10
    total = None
    while True:
        resp = request_with_retry(
            "GET",
            api_url,
            params={"domain": domain, "query": query, "location": "", "start": start},
        )
        data = resp.json().get("data", {})
        if total is None:
            total = data.get("count", 0)
        positions = data.get("positions", [])
        if not positions:
            break
        for p in positions:
            jobs.append(
                {
                    "id": str(p.get("id", "")),
                    "title": p.get("name", ""),
                    "url": f"https://{host}{careers_path}/{p.get('id', '')}",
                    "posted_ts": p.get("postedTs"),
                    "location": ", ".join(p.get("locations") or []),
                }
            )
        start += page_size
        if start >= total:
            break
    return jobs


def fetch_phenom_v2(company):
    host = company["host"]
    query = company.get("query", "")
    api_url = f"https://{host}/api/apply/v2/jobs"

    jobs = []
    start = 0
    page_size = 20
    total = None
    while True:
        resp = request_with_retry(
            "GET",
            api_url,
            params={"query": query, "start": start, "num": page_size},
        )
        data = resp.json()
        if total is None:
            total = data.get("count", 0)
        positions = data.get("positions", [])
        if not positions:
            break
        for p in positions:
            jobs.append(
                {
                    "id": str(p.get("id", "")),
                    "title": p.get("name", ""),
                    "url": p.get("canonicalPositionUrl", ""),
                    "posted_ts": p.get("t_create"),
                    "location": p.get("location", ""),
                }
            )
        start += page_size
        if start >= total:
            break
    return jobs


def parse_apple_page_data(page):
    """jobs.apple.com pages embed their data as an escaped JSON string."""
    marker = 'window.__staticRouterHydrationData = JSON.parse("'
    start = page.find(marker)
    if start == -1:
        return None
    start += len(marker)
    end = page.find('");</script', start)
    return json.loads(page[start:end].encode().decode("unicode_escape"))


def fetch_apple(company):
    query = company.get("query", "")
    max_pages = company.get("max_pages")
    jobs = []
    page = 1
    total = None
    while True:
        if max_pages is not None and page > max_pages:
            break
        resp = request_with_retry(
            "GET",
            "https://jobs.apple.com/en-us/search",
            params={"search": query, "page": page, "location": "united-states-USA"},
            timeout=30,
        )
        data = parse_apple_page_data(resp.text)
        if data is None:
            break
        search = data.get("loaderData", {}).get("search", {})
        if total is None:
            total = search.get("totalRecords", 0)
        results = search.get("searchResults", [])
        if not results:
            break
        for r in results:
            position_id = r.get("positionId", "")
            locations = r.get("locations") or []
            location = ", ".join(loc.get("countryName", "") for loc in locations)
            jobs.append(
                {
                    "id": r.get("id", position_id),
                    "title": r.get("postingTitle", ""),
                    "url": f"https://jobs.apple.com/en-us/details/{position_id}",
                    "posted_ts": parse_date(r.get("postingDate"), "%b %d, %Y"),
                    "location": location,
                }
            )
        page += 1
        if len(jobs) >= total:
            break
    return jobs


def fetch_amazon(company):
    query = company.get("query", "")
    jobs = []
    offset = 0
    limit = 20
    total = None
    while True:
        resp = request_with_retry(
            "GET",
            "https://www.amazon.jobs/en/search.json",
            params={"base_query": query, "result_limit": limit, "offset": offset},
        )
        data = resp.json()
        if total is None:
            total = data.get("hits", 0)
        results = data.get("jobs", [])
        if not results:
            break
        for j in results:
            jobs.append(
                {
                    "id": str(j.get("id_icims", "")),
                    "title": j.get("title", ""),
                    "url": "https://www.amazon.jobs" + j.get("job_path", ""),
                    "posted_ts": parse_date(j.get("posted_date"), "%B %d, %Y"),
                    "country_code": j.get("country_code"),
                }
            )
        offset += limit
        if offset >= total:
            break
    return jobs


def fetch_workable(company):
    slug = company["slug"]
    url = f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true"
    resp = request_with_retry("GET", url)
    jobs = resp.json().get("jobs", [])
    result = []
    for j in jobs:
        locations = j.get("locations") or []
        # A posting can list several countries; use a US one if there is one, not just the first.
        primary = next((loc for loc in locations if loc.get("countryCode") == "US"), locations[0] if locations else {})
        result.append(
            {
                "id": j.get("shortcode", ""),
                "title": j.get("title", ""),
                "url": j.get("url", ""),
                "country_code": primary.get("countryCode"),
                "location": ", ".join(x for x in (primary.get("city"), primary.get("region"), primary.get("country")) if x),
            }
        )
    return result


def fetch_bamboohr(company):
    slug = company["slug"]
    url = f"https://{slug}.bamboohr.com/careers/list"
    resp = request_with_retry("GET", url)
    jobs = resp.json().get("result", [])
    return [
        {
            "id": str(j.get("id", "")),
            "title": j.get("jobOpeningName", ""),
            "url": f"https://{slug}.bamboohr.com/careers/{j.get('id', '')}",
            "location": f"{(j.get('location') or {}).get('city', '')}, {(j.get('location') or {}).get('state', '')}",
        }
        for j in jobs
    ]


def fetch_teamtailor(company):
    host = company["host"]
    url = f"https://{host}/jobs.json"
    resp = request_with_retry("GET", url)
    items = resp.json().get("items", [])
    result = []
    for j in items:
        job_locations = j.get("_jobposting", {}).get("jobLocation") or []
        country_code = None
        if job_locations:
            country_code = job_locations[0].get("address", {}).get("addressCountry")
        result.append(
            {
                "id": j.get("id", ""),
                "title": j.get("title", ""),
                "url": j.get("url", ""),
                "country_code": country_code,
                "posted_ts": parse_iso_date(j.get("date_published")),
            }
        )
    return result


def extract_js_object(html, marker):
    start = html.find(marker)
    if start == -1:
        return None
    start += len(marker)
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(html)):
        c = html[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return html[start : i + 1]
    return None


def fetch_jobs2web(company):
    host = company["host"]
    path = company.get("path", "")
    query = company.get("query", "")
    card_re = re.compile(
        r'<a[^>]*class="jobTitle-link[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.DOTALL
    )
    loc_re = re.compile(r'<span class="jobLocation">(.*?)</span>', re.DOTALL)
    # Tile-layout sites (e.g. Paramount) put the location in a per-job div further
    # down the card instead, formatted "City, ST, CC, ZIP".
    tile_loc_tmpl = r'id="job-{}-desktop-section-location-value">(.*?)</div>'

    jobs_by_id = {}
    startrow = 0
    page_size = 25
    while True:
        resp = request_with_retry(
            "GET",
            f"https://{host}{path}/search/",
            params={"q": query, "startrow": startrow},
            timeout=30,
        )
        html_text = resp.text
        new_count = 0
        for m in card_re.finditer(html_text):
            href, inner = m.group(1), m.group(2)
            id_m = re.search(r"/(\d+)/?$", href)
            job_id = id_m.group(1) if id_m else href
            if job_id in jobs_by_id:
                continue
            new_count += 1
            title = re.sub(r"\s+", " ", strip_html(inner)).strip()
            window = html_text[m.end() : m.end() + 500]
            loc_m = loc_re.search(window)
            country_code = None
            if loc_m:
                location = re.sub(r"\s+", " ", strip_html(loc_m.group(1))).strip()
            else:
                tile_m = re.search(tile_loc_tmpl.format(re.escape(job_id)), html_text, re.DOTALL)
                location = re.sub(r"\s+", " ", strip_html(tile_m.group(1))).strip() if tile_m else ""
                parts = [p.strip() for p in location.split(",")]
                if len(parts) >= 3 and re.fullmatch(r"[A-Z]{2}", parts[2]):
                    country_code = parts[2]
            jobs_by_id[job_id] = {
                "id": job_id,
                "title": title,
                "url": f"https://{host}{html.unescape(href)}",
                "location": location,
                "country_code": country_code,
            }
        if new_count == 0:
            break
        startrow += page_size
    return list(jobs_by_id.values())


def fetch_radancy(company):
    host = company["host"]
    title_class = company["title_class"]
    location_class = company["location_class"]
    query = company.get("query", "")
    card_re = re.compile(
        r'<a class="' + re.escape(title_class) + r'[^"]*"\s+href="([^"]+)"\s+data-job-id="(\d+)">(.*?)</a>',
        re.DOTALL,
    )
    loc_re = re.compile(r'<span class="' + re.escape(location_class) + r'"[^>]*>(.*?)</span>', re.DOTALL)

    jobs_by_id = {}
    page = 1
    max_pages = 15
    while page <= max_pages:
        resp = request_with_retry(
            "GET", f"https://{host}/search-jobs/{quote(query)}", params={"CurrentPage": page}, timeout=30
        )
        html_text = resp.text
        cards = list(card_re.finditer(html_text))
        if not cards:
            break
        new_count = 0
        for m in cards:
            href, job_id, inner = m.group(1), m.group(2), m.group(3)
            if job_id in jobs_by_id:
                continue
            new_count += 1
            h2_m = re.search(r"<h2[^>]*>(.*?)</h2>", inner, re.DOTALL)
            title = strip_html(h2_m.group(1)) if h2_m else strip_html(inner)
            title = re.sub(r"\s+", " ", title).strip()
            loc_m = loc_re.search(inner)
            if not loc_m:
                window = html_text[m.end() : m.end() + 800]
                loc_m = loc_re.search(window)
            location = re.sub(r"\s+", " ", strip_html(loc_m.group(1))).strip() if loc_m else ""
            jobs_by_id[job_id] = {
                "id": job_id,
                "title": title,
                "url": f"https://{host}{href}",
                "location": location,
            }
        if new_count == 0:
            break
        page += 1
    return list(jobs_by_id.values())


def fetch_oracle_recruiting(company):
    host = company["host"]
    site_number = company["site_number"]
    query = company.get("query", "")
    api_url = f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"

    jobs = []
    offset = 0
    limit = 25
    total = None
    while True:
        resp = request_with_retry(
            "GET",
            api_url,
            params={
                "onlyData": "true",
                "expand": "requisitionList",
                "finder": f"findReqs;siteNumber={site_number},limit={limit},offset={offset},keyword={query}",
            },
        )
        item = resp.json().get("items", [{}])[0]
        if total is None:
            total = item.get("TotalJobsCount", 0)
        reqs = item.get("requisitionList", [])
        if not reqs:
            break
        for r in reqs:
            req_id = r.get("Id", "")
            jobs.append(
                {
                    "id": req_id,
                    "title": r.get("Title", ""),
                    "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site_number}/job/{req_id}",
                    "location": r.get("PrimaryLocation", ""),
                    "country_code": r.get("PrimaryLocationCountry"),
                    "posted_ts": parse_iso_date(r.get("PostedDate")),
                }
            )
        offset += limit
        if offset >= total:
            break
    return jobs


def fetch_snap(company):
    resp = request_with_retry("GET", "https://careers.snap.com/jobs")
    # Spacing around the "=" changes between site builds, so match it rather than assume it.
    marker = re.search(r"window\.ASYNC_DATA_CONTROLLER_CACHE\s*=\s*", resp.text)
    raw = extract_js_object(resp.text, marker.group(0)) if marker else None
    if not raw:
        return []
    data = json.loads(raw)
    jobs = []
    for entry in data.values():
        for hit in entry.get("data", {}).get("body", []):
            src = hit.get("_source", {})
            offices = src.get("offices") or []
            location = offices[0].get("location", "") if offices else src.get("primary_location", "")
            jobs.append(
                {
                    "id": src.get("id", ""),
                    "title": src.get("title", ""),
                    "url": src.get("absolute_url", ""),
                    "location": location,
                }
            )
    return jobs


def fetch_atlassian(company):
    resp = request_with_retry("GET", "https://www.atlassian.com/endpoint/careers/listings")
    postings = resp.json()
    jobs = []
    for j in postings:
        locations = j.get("locations") or []
        updated = j.get("portalJobPost", {}).get("updatedDate")
        posted_ts = None
        if updated:
            try:
                posted_ts = datetime.strptime(updated, "%Y-%m-%d %I:%M %p").timestamp()
            except ValueError:
                posted_ts = None
        description = strip_html(
            " ".join(j.get(k, "") for k in ("overview", "responsibilities", "qualifications"))
        )
        jobs.append(
            {
                "id": str(j.get("id", "")),
                "title": j.get("title", ""),
                "url": j.get("applyUrl", ""),
                "location": ", ".join(locations),
                "posted_ts": posted_ts,
                "description": description,
            }
        )
    return jobs


def fetch_salesforce(company):
    resp = request_with_retry(
        "GET", "https://a.sfdcstatic.com/digital/xsf/careers/prod/jobs_1.json", timeout=30
    )
    data = resp.json()
    jobs = []
    for e in data.get("Report_Entry", []):
        if "United States of America" not in (e.get("Countries") or []):
            continue
        location = ", ".join(e.get("Locations") or []) or e.get("Job_Requisition_Primary_Location", "")
        jobs.append(
            {
                "id": e.get("Job_Requisition_Ref_ID", ""),
                "title": e.get("Job_Posting_Title", ""),
                "url": e.get("External_Job_Posting_Site", ""),
                "location": location,
                "country_code": "US",
                "posted_ts": parse_iso_date(e.get("External_Job_Posting_Start_Date")),
                "description": strip_html(e.get("Job_Description", "")),
            }
        )
    return jobs


def fetch_ea(company):
    jobs = []
    offset = 0
    limit = 20
    while True:
        resp = request_with_retry(
            "GET",
            "https://jobs.ea.com/en_US/careers/Home/",
            params={"jobRecordsPerPage": limit, "jobOffset": offset},
            timeout=30,
        )
        html = resp.text
        cards = re.findall(
            r'<article class="article article--result article--non-toggle".*?</article>',
            html,
            re.DOTALL,
        )
        if not cards:
            break
        for card in cards:
            title_m = re.search(
                r'<a class="link link_result" href="([^"]+)"[^>]*>\s*([^<]+?)\s*</a>', card, re.DOTALL
            )
            if not title_m:
                continue
            loc_m = re.search(r'list-item-location">([^<]+)</span>', card)
            id_m = re.search(r"list-item-id\">Role ID (\d+)</span>", card)
            url = title_m.group(1)
            jobs.append(
                {
                    "id": id_m.group(1) if id_m else url,
                    "title": title_m.group(2).strip(),
                    "url": url,
                    "location": loc_m.group(1).strip() if loc_m else "",
                }
            )
        offset += limit
    return jobs


def fetch_shure(company):
    jobs = []
    page = 0
    while True:
        resp = request_with_retry(
            "GET",
            "https://careershub-shure.icims.com/jobs/search",
            params={"pr": page, "in_iframe": 1},
            timeout=30,
        )
        html_text = resp.text
        cards = re.findall(r'<li class="iCIMS_JobCardItem">(.*?)</li>', html_text, re.DOTALL)
        if not cards:
            break
        for card in cards:
            id_m = re.search(r"Job ID</span>\s*<span[^>]*>\s*([^<]+)</span>", card)
            link_m = re.search(
                r'<a href="([^"]+)" class="iCIMS_Anchor"[^>]*>.*?<h3[^>]*>\s*([^<]+)</h3>', card, re.DOTALL
            )
            loc_m = re.search(
                r"Job Locations</span>\s*</dt>\s*<dd[^>]*><span[^>]*>\s*([^<]+)</span>", card, re.DOTALL
            )
            desc_m = re.search(r'class="col-xs-12 description">(.*?)</div>', card, re.DOTALL)
            if not link_m:
                continue
            job_id = id_m.group(1).strip() if id_m else link_m.group(1)
            jobs.append(
                {
                    "id": job_id,
                    "title": link_m.group(2).strip(),
                    "url": html.unescape(link_m.group(1)),
                    "location": loc_m.group(1).strip() if loc_m else "",
                    "description": strip_html(desc_m.group(1)) if desc_m else "",
                }
            )
        page += 1
    return jobs


def fetch_harman(company):
    jobs = []
    offset = 0
    limit = 20
    while True:
        resp = request_with_retry(
            "GET",
            "https://jobsearch.harman.com/en_US/careers/SearchJobs/",
            params={"jobRecordsPerPage": limit, "jobOffset": offset},
            timeout=30,
        )
        html_text = resp.text
        cards = re.findall(
            r'<article class="article article--result"[^>]*>.*?</article>', html_text, re.DOTALL
        )
        if not cards:
            break
        for card in cards:
            title_m = re.search(r'<a class="link" href="([^"]+)">\s*([^<]+?)\s*</a>', card, re.DOTALL)
            if not title_m:
                continue
            loc_m = re.search(r'list-item-location"><strong>\s*Location:\s*</strong>\s*([^<]+)</span>', card)
            ref_m = re.search(r'list-item-ref"><strong>\s*Ref #</strong>\s*([^<]+)</span>', card)
            url = title_m.group(1)
            jobs.append(
                {
                    "id": ref_m.group(1).strip() if ref_m else url,
                    "title": title_m.group(2).strip(),
                    "url": url,
                    "location": loc_m.group(1).strip() if loc_m else "",
                }
            )
        offset += limit
    return jobs


def fetch_whatnot_description(job, company):
    resp = request_with_retry("GET", f"https://jobs.ashbyhq.com/whatnot/{job['id']}", timeout=30)
    raw = extract_js_object(resp.text, "window.__appData = ")
    data = json.loads(raw) if raw else {}
    posting = data.get("posting") or {}
    return strip_html(posting.get("descriptionHtml", ""))


def fetch_whatnot(company):
    resp = request_with_retry("GET", "https://jobs.ashbyhq.com/whatnot", timeout=30)
    raw = extract_js_object(resp.text, "window.__appData = ")
    data = json.loads(raw) if raw else {}
    postings = data.get("jobBoard", {}).get("jobPostings", [])
    jobs = []
    for p in postings:
        job_id = p.get("id", "")
        location = p.get("locationName", "")
        secondary = p.get("secondaryLocations") or []
        if secondary:
            location = ", ".join([location] + [s.get("locationName", "") for s in secondary])
        jobs.append(
            {
                "id": job_id,
                "title": p.get("title", ""),
                "url": f"https://jobs.ashbyhq.com/whatnot/{job_id}",
                "location": location,
            }
        )
    return jobs


def fetch_amd(company):
    host = company.get("host", "careers.amd.com")
    query = company.get("query", "")
    jobs = []
    page = 1
    total = None
    while True:
        resp = request_with_retry(
            "GET",
            f"https://{host}/api/jobs",
            params={
                "page": page,
                "sortBy": "relevance",
                "descending": "false",
                "internal": "false",
                "keywords": query,
            },
        )
        data = resp.json()
        if total is None:
            total = data.get("totalCount", 0)
        entries = data.get("jobs", [])
        if not entries:
            break
        for entry in entries:
            j = entry.get("data", {})
            req_id = j.get("req_id", "")
            location = f"{j.get('city', '')}, {j.get('state', '')}".strip(", ")
            description = strip_html(
                " ".join(j.get(k) or "" for k in ("qualifications", "responsibilities", "description"))
            )
            jobs.append(
                {
                    "id": req_id,
                    "title": j.get("title", ""),
                    "url": f"https://{host}/careers-home/jobs/{req_id}?lang=en-us",
                    "location": location,
                    "country_code": j.get("country_code"),
                    "posted_ts": parse_iso_date(j.get("posted_date")),
                    "description": description,
                }
            )
        page += 1
        if len(jobs) >= total:
            break
    return jobs


def fetch_smartrecruiters(company):
    identifier = company["identifier"]
    query = company.get("query", "")
    url = f"https://api.smartrecruiters.com/v1/companies/{identifier}/postings"

    jobs = []
    offset = 0
    limit = 100
    total = None
    while True:
        resp = request_with_retry(
            "GET",
            url,
            params={"limit": limit, "offset": offset, "q": query},
        )
        data = resp.json()
        if total is None:
            total = data.get("totalFound", 0)
        postings = data.get("content", [])
        if not postings:
            break
        for p in postings:
            loc = p.get("location") or {}
            jobs.append(
                {
                    "id": p.get("id", ""),
                    "title": p.get("name", ""),
                    "url": f"https://jobs.smartrecruiters.com/{identifier}/{p.get('id', '')}",
                    "location": loc.get("fullLocation", ""),
                    "country_code": loc.get("country"),
                    "posted_ts": parse_iso_date(p.get("releasedDate")),
                }
            )
        offset += limit
        if offset >= total:
            break
    return jobs


def fetch_workday(company):
    host = company["host"]
    tenant = company["tenant"]
    site = company["site"]
    query = company.get("query", "")
    api_url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    careers_url = f"https://{host}/{site}"

    jobs = []
    offset = 0
    limit = 20
    total = None
    while True:
        resp = request_with_retry(
            "POST",
            api_url,
            json={"appliedFacets": {}, "limit": limit, "offset": offset, "searchText": query},
        )
        data = resp.json()
        if total is None:
            total = data.get("total", 0)
        postings = data.get("jobPostings", [])
        if not postings:
            break
        for j in postings:
            path = j.get("externalPath", "")
            jobs.append(
                {
                    "id": path or j.get("title", ""),
                    "title": j.get("title", ""),
                    "url": careers_url + path,
                    "location": j.get("locationsText", ""),
                    "posted_ts": parse_workday_relative_date(j.get("postedOn")),
                }
            )
        offset += limit
        if offset >= total:
            break
    return jobs


def fetch_workday_posting(job, company):
    host = company["host"]
    tenant = company["tenant"]
    site = company["site"]
    path = job["id"]
    resp = request_with_retry("GET", f"https://{host}/wday/cxs/{tenant}/{site}{path}", timeout=20)
    return resp.json().get("jobPostingInfo", {})


def fetch_workday_description(job, company):
    return strip_html(fetch_workday_posting(job, company).get("jobDescription", ""))


def fetch_workday_locations(job, company):
    info = fetch_workday_posting(job, company)
    # Saved so the years check doesn't fetch the same posting again.
    job["description"] = strip_html(info.get("jobDescription", ""))
    return [loc for loc in [info.get("location"), *(info.get("additionalLocations") or [])] if loc]


def fetch_smartrecruiters_description(job, company):
    identifier = company["identifier"]
    resp = request_with_retry(
        "GET", f"https://api.smartrecruiters.com/v1/companies/{identifier}/postings/{job['id']}", timeout=20
    )
    sections = resp.json().get("jobAd", {}).get("sections", {})
    parts = [s.get("text", "") for s in sections.values() if isinstance(s, dict)]
    return strip_html(" ".join(parts))


def fetch_phenom_description(job, company):
    host = company["host"]
    resp = request_with_retry("GET", f"https://{host}/api/apply/v2/jobs/{job['id']}", timeout=20)
    return strip_html(resp.json().get("job_description", ""))


def fetch_apple_description(job, company):
    resp = request_with_retry("GET", job["url"], timeout=30)
    data = parse_apple_page_data(resp.text) or {}
    details = data.get("loaderData", {}).get("jobDetails", {}).get("jobsData", {})
    fields = ("jobSummary", "description", "minimumQualifications", "preferredQualifications")
    return strip_html("\n".join(details.get(f) or "" for f in fields))


def fetch_snap_description(job, company):
    # Snap's listings link to its Workday site, which serves the posting as JSON
    # at the same path under /wday/cxs.
    parsed = urlparse(job["url"])
    m = re.match(r"/recruiting/([^/]+)/([^/]+)(/job/.+)", parsed.path)
    if not m:
        return ""
    tenant, site, path = m.groups()
    resp = request_with_retry("GET", f"https://{parsed.netloc}/wday/cxs/{tenant}/{site}{path}", timeout=20)
    return strip_html(resp.json().get("jobPostingInfo", {}).get("jobDescription", ""))


DESCRIPTION_FETCHERS = {
    "workday": fetch_workday_description,
    "smartrecruiters": fetch_smartrecruiters_description,
    "phenom": fetch_phenom_description,
    "phenom_v2": fetch_phenom_description,
    "whatnot": fetch_whatnot_description,
    "apple": fetch_apple_description,
    "snap": fetch_snap_description,
}

# Some job lists give a placeholder like "2 Locations" instead of the places, which
# reads as not-US. For these ATSes the posting itself lists every location.
LOCATION_PLACEHOLDER_RE = re.compile(r"^\s*\d+\s+locations?\s*$", re.IGNORECASE)
LOCATION_FETCHERS = {
    "workday": fetch_workday_locations,
}


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "workday": fetch_workday,
    "phenom": fetch_phenom,
    "phenom_v2": fetch_phenom_v2,
    "apple": fetch_apple,
    "amazon": fetch_amazon,
    "salesforce": fetch_salesforce,
    "oracle_recruiting": fetch_oracle_recruiting,
    "radancy": fetch_radancy,
    "jobs2web": fetch_jobs2web,
    "ea": fetch_ea,
    "workable": fetch_workable,
    "bamboohr": fetch_bamboohr,
    "teamtailor": fetch_teamtailor,
    "snap": fetch_snap,
    "amd": fetch_amd,
    "shure": fetch_shure,
    "harman": fetch_harman,
    "whatnot": fetch_whatnot,
    "atlassian": fetch_atlassian,
    "smartrecruiters": fetch_smartrecruiters,
}


def load_json(path, default):
    if path.exists():
        with open(path) as f:
            return json.load(f)
    return default


PHD_RE = re.compile(r"\bph\.?d\.?\b", re.IGNORECASE)
DUAL_DEGREE_RE = re.compile(r"\bmaster'?s?\b|\bm\.?s\.?\b", re.IGNORECASE)


def is_phd_only(title):
    """True if the title names a PhD requirement with no Master's-tier alternative
    mentioned alongside it (e.g. "Research Scientist, PhD" vs "Research Scientist, MS/PhD")."""
    if not PHD_RE.search(title):
        return False
    return not DUAL_DEGREE_RE.search(title)


def title_passes_filter(title, exclude_re, include_keywords, require_keywords=None):
    if exclude_re.search(title):
        return False
    if is_phd_only(title):
        return False
    if include_keywords:
        if not any(kw.lower() in title.lower() for kw in include_keywords):
            return False
    if require_keywords:
        if not any(kw.lower() in title.lower() for kw in require_keywords):
            return False
    return True


def strip_html(text):
    if not text:
        return ""
    return html.unescape(re.sub(r"<[^>]+>", " ", text))


WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20,
}
_NUMBER_WORD = "|".join(WORD_NUMBERS)
# "two (2) years" and "2 (two) years" both become "2 years".
WORD_NUMBER_RE = re.compile(rf"\b({_NUMBER_WORD})\b(?:\s*\(\s*\d+\s*\))?", re.IGNORECASE)
PAREN_NUMBER_RE = re.compile(rf"\b(\d+)\s*\(\s*(?:\d+|{_NUMBER_WORD})\s*\)", re.IGNORECASE)

# A number of years, optionally a range ("3-5", "3 to 5", "1 year to 3 years") and a "+"/"plus"/"or more".
YEARS_RE = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)(?:\s*(?:years?|yrs?))?(?:\s*(?:-|–|—|to|or)\s*(\d+(?:\.\d+)?))?\s*(?:\+|plus)?\s*"
    r"(?:or (?:more|greater)\s+)?(?:full[- ]time\s+)?(?:years?|yrs?)\b",
    re.IGNORECASE,
)
# Words right before the number that mean it isn't a minimum: "up to 2 years",
# "graduated within the last 2 years", "for over 20 years" (company history).
NOT_MINIMUM_BEFORE_RE = re.compile(
    r"(?:\bup to|\bless than|\bfewer than|\bunder|\bno more than|\bnot more than|\bmaximum(?: of)?|\bmax\.?"
    r"|\bwithin(?: the)?(?: last| past| first)?|\b(?:in|over|for|during) the (?:last|past|next|first)"
    r"|\bthe (?:last|past|next|first)|\blast|\bpast|\bnext|\bafter|\bevery|\beach"
    r"|\bfor(?: over| more than| nearly| almost| well over)?|\bsince|\bnearly|\balmost)\s*$",
    re.IGNORECASE,
)
# "Bachelor's degree, OR 3+ years of experience": the degree alone qualifies.
DEGREE_ALTERNATIVE_BEFORE_RE = re.compile(
    r"\b(?:degree|bachelor\S*|b\.?s\.?|b\.?a\.?|diploma)\b[^.;\n]{0,80}\bor\s*$", re.IGNORECASE
)
# What follows "years" when it isn't about the candidate: age, degrees, company history, tenure.
NOT_EXPERIENCE_AFTER_RE = re.compile(
    r"^\s*(?:of\s+)?(?:age\b|old\b|ago\b|in a row|running\s*(?:[.,;!)]|$)|history|heritage|tradition"
    r"|innovation|excellence|success|growth|service\b|existence|operation|partnership)"
    r"|^[\s-]*(?:degree|program|college|university|bachelor|institution|warranty|contract|anniversary)",
    re.IGNORECASE,
)
# What follows "years" when it is about the candidate.
EXPERIENCE_AFTER_RE = re.compile(
    r"^\s*(?:of\b|in\b|with\b|as\b|at\b|on\b|using\b|post|professional|industry|relevant|related|hands|work"
    r"|building|developing|designing|working|writing|shipping|programming|coding|leading|delivering"
    r"|creating|doing|deploying|operating|owning|managing|maintaining|running|full)",
    re.IGNORECASE,
)
# "2+ years of experience (internships count)": a new grad's internships can meet it.
INTERNSHIPS_COUNT_RE = re.compile(
    r"\binternships?\b[^.;\n]{0,40}?\b(?:count|counts|included|qualify|considered)\b"
    r"|\b(?:including|incl\.?)\s+(?:\w+\s+){0,2}?internships?\b",
    re.IGNORECASE,
)


def exceeds_experience_cap(text, cap, context_window=60):
    """True only if the description clearly asks for more than `cap` years of experience.
    A range counts as its lower end, so "0-2 years" passes a cap of 1.
    Returns False (keep the job) whenever the signal is missing or ambiguous."""
    if not text:
        return False
    text = WORD_NUMBER_RE.sub(lambda m: str(WORD_NUMBERS[m.group(1).lower()]), text)
    text = PAREN_NUMBER_RE.sub(r"\1", text)
    for m in YEARS_RE.finditer(text):
        if float(m.group(1)) <= cap:
            continue
        before = text[max(0, m.start() - 100) : m.start()]
        after = text[m.end() : m.end() + context_window]
        if (
            NOT_MINIMUM_BEFORE_RE.search(before)
            or DEGREE_ALTERNATIVE_BEFORE_RE.search(before)
            or NOT_EXPERIENCE_AFTER_RE.match(after)
        ):
            continue
        rest_of_sentence = re.split(r"[.;\n]", text[m.end() : m.end() + 200], maxsplit=1)[0]
        if INTERNSHIPS_COUNT_RE.search(rest_of_sentence):
            continue
        window = (text[max(0, m.start() - context_window) : m.start()] + " " + after).lower()
        if "experience" in window or EXPERIENCE_AFTER_RE.match(after):
            return True
    return False


def location_passes(job, company, location_check):
    """True if any of the job's locations passes the profile's location check. When
    the job list only gave a placeholder like "2 Locations", looks up the real ones."""
    if location_check(job):
        return True
    if any(location_check({**job, "location": loc}) for loc in job.get("other_locations", [])):
        return True
    location_fetcher = LOCATION_FETCHERS.get(company["ats"])
    if not (location_fetcher and LOCATION_PLACEHOLDER_RE.match(job.get("location") or "")):
        return False
    locations = location_fetcher(job, company)
    # Checked one at a time: a non-US country anywhere in a joined string reads as not-US.
    if not any(location_check({**job, "location": loc}) for loc in locations):
        return False
    job["location"] = " / ".join(locations)
    return True


def send_discord_alert(company, job):
    if not WEBHOOK_URL:
        print(f"[no webhook set] would alert: {company} - {job['title']}")
        return
    content = f"**New job at {company}**: {job['title']}\n{job['url']}"
    for attempt in range(5):
        resp = requests.post(WEBHOOK_URL, json={"content": content}, timeout=20, headers=HEADERS)
        if resp.status_code == 429:
            retry_after = resp.json().get("retry_after", 1)
            time.sleep(retry_after + 0.1)
            continue
        if resp.status_code >= 300:
            print(f"Discord webhook error {resp.status_code}: {resp.text}", file=sys.stderr)
        break
    time.sleep(0.5)


def main():
    if len(sys.argv) < 2:
        print("usage: poller.py <profile>", file=sys.stderr)
        sys.exit(1)
    profile = sys.argv[1]
    profile_dir = ROOT / "profiles" / profile
    if not profile_dir.is_dir():
        print(f"unknown profile: {profile}", file=sys.stderr)
        sys.exit(1)
    companies_file = profile_dir / "companies.json"
    seen_file = profile_dir / "seen.json"
    filters_file = profile_dir / "filters.json"

    companies = load_json(companies_file, [])
    seen = load_json(seen_file, {})
    filters = load_json(filters_file, {"exclude_regex": "", "include_keywords": []})

    exclude_re = re.compile(filters["exclude_regex"], re.IGNORECASE)
    include_keywords = filters.get("include_keywords", [])
    require_keywords = filters.get("require_keywords", [])
    max_years_experience = filters.get("max_years_experience")
    region = filters.get("region", "us")
    if region == "us":
        location_check = is_us_job
    else:
        metro_names = region if isinstance(region, list) else [region]
        location_check = lambda job: is_in_metro(job, metro_names)

    for company in companies:
        if company.get("disabled"):
            continue
        name = company["name"]
        ats = company["ats"]
        key = company.get("slug") or name
        fetcher = FETCHERS.get(ats)
        if not fetcher:
            print(f"[skip] {name}: unsupported ats '{ats}'", file=sys.stderr)
            continue

        queries = company.get("queries") or [company.get("query", "")]
        jobs_by_id = {}
        fetch_failed = False
        for q in queries:
            company_for_query = {**company, "query": q}
            try:
                for job in fetcher(company_for_query):
                    jobs_by_id[job["id"]] = job
            except Exception as e:
                print(f"[error] {name} (query={q!r}): {e}", file=sys.stderr)
                fetch_failed = True
        if fetch_failed and not jobs_by_id:
            continue
        jobs = list(jobs_by_id.values())

        seen_ids = set(seen.get(key, []))
        current_ids = set()

        stale_cutoff = time.time() - STALE_DAYS * 86400
        for job in jobs:
            current_ids.add(job["id"])
            if job["id"] in seen_ids:
                continue
            posted_ts = job.get("posted_ts")
            if posted_ts is not None and posted_ts < stale_cutoff:
                continue
            if not title_passes_filter(job["title"], exclude_re, include_keywords, require_keywords):
                continue
            try:
                if not location_passes(job, company, location_check):
                    continue
            except Exception as e:
                print(f"[warn] {name}: location fetch failed for {job['id']!r}: {e}", file=sys.stderr)
                # Not added to seen, so the next poll tries again.
                current_ids.discard(job["id"])
                continue
            if max_years_experience is not None:
                description = job.get("description", "")
                if not description:
                    detail_fetcher = DESCRIPTION_FETCHERS.get(ats)
                    if detail_fetcher:
                        try:
                            description = detail_fetcher(job, company)
                        except Exception as e:
                            print(f"[warn] {name}: description fetch failed for {job['id']!r}: {e}", file=sys.stderr)
                if exceeds_experience_cap(description, max_years_experience):
                    continue
            send_discord_alert(name, job)

        seen[key] = sorted(seen_ids | current_ids)

    with open(seen_file, "w") as f:
        json.dump(seen, f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
