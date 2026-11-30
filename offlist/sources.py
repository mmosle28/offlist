"""Fetchers for the applicant tracking systems (ATS) behind company careers pages.

Each fetcher returns a list of jobs in one shape:
    {title, location, remote, url, posted, description, pay, ats}
`description` is plain text (used only for filtering, never published).
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from .filters import html_to_text

UA = "offlist/1.0 (+https://github.com/mmosle28/offlist)"
TIMEOUT = 25


class FetchError(Exception):
    pass


def _get(url, data=None, headers=None):
    h = {"User-Agent": UA, "Accept": "application/json"}
    if data is not None:
        h["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise FetchError(f"HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise FetchError(type(e).__name__ + ": " + str(e)[:80]) from None


def _iso(value):
    """Accept ms epoch, ISO strings, or None; return YYYY-MM-DD or None."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc).date().isoformat()
        return str(value)[:10]
    except (ValueError, OSError):
        return None


# ---------------------------------------------------------------- Greenhouse
def parse_greenhouse(payload):
    out = []
    for j in payload.get("jobs", []):
        desc = html_to_text(j.get("content", ""))
        loc = (j.get("location") or {}).get("name", "")
        out.append({
            "title": j.get("title", "").strip(),
            "location": loc,
            "remote": "remote" in loc.lower(),
            "url": j.get("absolute_url"),
            "posted": _iso(j.get("first_published") or j.get("updated_at")),
            "description": desc,
            "pay": None,
            "ats": "greenhouse",
        })
    return out


def fetch_greenhouse(slug):
    return parse_greenhouse(_get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"))


# ---------------------------------------------------------------- Lever
def parse_lever(payload):
    out = []
    for j in payload if isinstance(payload, list) else []:
        cats = j.get("categories") or {}
        loc = cats.get("location") or ", ".join(cats.get("allLocations") or [])
        parts = [j.get("descriptionPlain", "")]
        for lst in j.get("lists") or []:
            parts.append(lst.get("text", "") + " " + html_to_text(lst.get("content", "")))
        parts.append(j.get("additionalPlain", ""))
        sal = j.get("salaryRange") or {}
        pay = None
        if sal.get("min") and sal.get("max"):
            pay = f"${int(sal['min']):,} - ${int(sal['max']):,}"
        out.append({
            "title": j.get("text", "").strip(),
            "location": loc,
            "remote": (j.get("workplaceType") == "remote") or "remote" in loc.lower(),
            "url": j.get("hostedUrl"),
            "posted": _iso(j.get("createdAt")),
            "description": " ".join(p for p in parts if p),
            "pay": pay,
            "ats": "lever",
        })
    return out


def fetch_lever(slug):
    return parse_lever(_get(f"https://api.lever.co/v0/postings/{slug}?mode=json"))


# ---------------------------------------------------------------- Ashby
def parse_ashby(payload):
    out = []
    for j in payload.get("jobs", []):
        locs = [j.get("location") or ""] + [
            (s.get("location") or "") for s in (j.get("secondaryLocations") or [])
        ]
        loc = "; ".join(l for l in locs if l)
        comp = (j.get("compensation") or {}).get("compensationTierSummary")
        out.append({
            "title": j.get("title", "").strip(),
            "location": loc,
            "remote": bool(j.get("isRemote")) or "remote" in loc.lower(),
            "url": j.get("jobUrl"),
            "posted": _iso(j.get("publishedAt")),
            "description": j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", "")),
            "pay": comp,
            "ats": "ashby",
        })
    return out


def fetch_ashby(slug):
    return parse_ashby(_get(
        f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"))


# ---------------------------------------------------------------- SmartRecruiters
def parse_smartrecruiters(payload, slug):
    out = []
    for j in payload.get("content", []):
        l = j.get("location") or {}
        loc = ", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x)
        out.append({
            "title": j.get("name", "").strip(),
            "location": loc + (" (Remote)" if l.get("remote") else ""),
            "remote": bool(l.get("remote")),
            "url": f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}",
            "posted": _iso(j.get("releasedDate")),
            "description": "",  # filled in later only for matching titles
            "pay": None,
            "ats": "smartrecruiters",
            "_detail": f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{j.get('id')}",
        })
    return out


def fetch_smartrecruiters(slug):
    jobs, offset = [], 0
    while offset < 1000:
        page = _get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&offset={offset}")
        jobs += parse_smartrecruiters(page, slug)
        if offset + 100 >= page.get("totalFound", 0):
            break
        offset += 100
    return jobs


def smartrecruiters_detail(job):
    d = _get(job["_detail"])
    secs = ((d.get("jobAd") or {}).get("sections") or {})
    text = " ".join(html_to_text((secs.get(k) or {}).get("text", ""))
                    for k in ("jobDescription", "qualifications", "additionalInformation"))
    return text


# ---------------------------------------------------------------- Workday
_WD = re.compile(r"https?://(?P<tenant>[\w-]+)\.(?P<wd>wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?(?P<site>[\w-]+)")


def parse_workday_url(url):
    m = _WD.match(url or "")
    if not m:
        return None
    return m.group("tenant"), m.group("wd"), m.group("site")


def fetch_workday(url, search_terms, max_pages=2):
    parsed = parse_workday_url(url)
    if not parsed:
        raise FetchError("not a Workday link")
    tenant, wd, site = parsed
    host = f"https://{tenant}.{wd}.myworkdayjobs.com"
    api = f"{host}/wday/cxs/{tenant}/{site}"
    seen, out = set(), []
    for term in search_terms:
        for page in range(max_pages):
            data = _get(api + "/jobs", data={"appliedFacets": {}, "limit": 20,
                                              "offset": page * 20, "searchText": term})
            posts = data.get("jobPostings") or []
            for p in posts:
                path = p.get("externalPath")
                if not path or path in seen:
                    continue
                seen.add(path)
                out.append({
                    "title": (p.get("title") or "").strip(),
                    "location": p.get("locationsText") or "",
                    "remote": "remote" in (p.get("locationsText") or "").lower(),
                    "url": f"{host}/{site}{path}",
                    "posted": None,
                    "posted_text": p.get("postedOn"),
                    "description": "",
                    "pay": None,
                    "ats": "workday",
                    "_detail": api + path,
                })
            if len(posts) < 20:
                break
    return out


def workday_detail(job):
    d = _get(job["_detail"])
    info = d.get("jobPostingInfo") or {}
    return html_to_text(info.get("jobDescription", "")), _iso(info.get("startDate"))


def _get_text(url, headers=None):
    """GET a web page and return its HTML as text."""
    h = {"User-Agent": "Mozilla/5.0 (compatible; offlist/1.0; +https://github.com/mmosle28/offlist)",
         "Accept": "text/html,application/xhtml+xml"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise FetchError(f"HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise FetchError(type(e).__name__ + ": " + str(e)[:80]) from None


_LDJSON = re.compile(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', re.S | re.I)


def job_posting_ld(page):
    """Pull the JobPosting structured data most career pages embed for Google."""
    for block in _LDJSON.findall(page or ""):
        try:
            data = json.loads(block.strip())
        except json.JSONDecodeError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data])
        for d in items:
            if isinstance(d, dict) and d.get("@type") == "JobPosting":
                return d
    return {}


def _ld_location(ld):
    locs = ld.get("jobLocation") or []
    locs = locs if isinstance(locs, list) else [locs]
    parts = []
    for loc in locs:
        a = (loc or {}).get("address") or {}
        if isinstance(a, dict):
            bits = [a.get("addressLocality"), a.get("addressRegion")]
            parts.append(", ".join(b for b in bits if b))
    return "; ".join(p for p in parts if p)


def page_detail(job):
    """Description and posted date from a job's own page (iCIMS and SuccessFactors)."""
    page = _get_text(job["_detail"], job.get("_headers"))
    ld = job_posting_ld(page)
    text = html_to_text(ld.get("description", ""))
    if not text:
        m = re.search(r'class="[^"]*(?:jobdescription|iCIMS_JobContent|job-description)[^"]*"', page, re.I)
        text = html_to_text(page[m.start():m.start() + 40000]) if m else ""
    return text, _iso(ld.get("datePosted"))


def _host(url):
    p = urllib.parse.urlparse(url if "://" in url else "https://" + url)
    return f"{p.scheme or 'https'}://{p.netloc}"


# ---------------------------------------------------------------- iCIMS
# careers-COMPANY.icims.com. The page only lists jobs when asked for the "iframe" version.
ICIMS_HEADERS = {"Sec-Fetch-Dest": "iframe", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "same-origin"}
_ICIMS_LINK = re.compile(r'href="(?P<url>(?:https?://[^"/]+)?/jobs/(?P<id>\d+)/[^"?]*/job)[^"]*"')


def parse_icims(page, host):
    page = page or ""
    links = list(_ICIMS_LINK.finditer(page))
    out, order, chunks, urls = [], [], {}, {}
    for i, m in enumerate(links):
        jid = m.group("id")
        nxt = next((n.start() for n in links[i + 1:] if n.group("id") != jid), len(page))
        if jid not in chunks:
            order.append(jid)
            chunks[jid] = ""
            urls[jid] = m.group("url")
        chunks[jid] += page[m.start():nxt]
    for jid in order:
        chunk = chunks[jid]
        t = re.search(r"<h\d[^>]*>(.*?)</h\d>", chunk, re.S) or re.search(r'title="\d+ - ([^"]+)"', chunk)
        title = html_to_text(t.group(1)) if t else ""
        if not title:
            continue
        loc = re.search(r"Locations?</span>\s*<span[^>]*>(.*?)</span>", chunk, re.S | re.I)
        location = html_to_text(loc.group(1)) if loc else ""
        url = urls[jid] if urls[jid].startswith("http") else host + urls[jid]
        out.append({
            "title": title, "location": location, "remote": "remote" in (location + title).lower(),
            "url": url, "posted": None, "description": "", "pay": None, "ats": "icims",
            "_detail": url + "?in_iframe=1", "_headers": ICIMS_HEADERS,
        })
    return out


def fetch_icims(url, search_terms, max_pages=2):
    host = _host(url)
    if not host.endswith(".icims.com"):
        raise FetchError("not an iCIMS link")
    jobs, ids = [], set()
    for term in search_terms or [""]:
        for page in range(max_pages):
            q = urllib.parse.urlencode({"ss": 1, "searchKeyword": term, "pr": page, "in_iframe": 1})
            found = parse_icims(_get_text(f"{host}/jobs/search?{q}", ICIMS_HEADERS), host)
            new = [j for j in found if j["url"] not in ids]
            ids.update(j["url"] for j in new)
            jobs += new
            if not new or len(found) < 20:
                break
    return jobs


# ---------------------------------------------------------------- SAP SuccessFactors
# Career Site Builder sites (often the company's own domain, like jobs.newellbrands.com)
_SF_ROW = re.compile(r'<a[^>]+href="(?P<path>/job/[^"]+/\d+/?)"[^>]*>(?P<title>.*?)</a>', re.S)


def parse_successfactors(page, host):
    out, seen = [], set()
    rows = re.split(r'<tr[^>]+class="[^"]*data-row', page or "")
    chunks = rows[1:] if len(rows) > 1 else [page or ""]
    for chunk in chunks:
        for m in _SF_ROW.finditer(chunk):
            title = html_to_text(m.group("title"))
            if not title or m.group("path") in seen:
                continue
            seen.add(m.group("path"))
            after = chunk[m.end():m.end() + 3000]
            loc = re.search(r'class="jobLocation[^"]*"[^>]*>(.*?)</span>', after, re.S)
            date = re.search(r'class="jobDate[^"]*"[^>]*>(.*?)</span>', after, re.S)
            location = html_to_text(loc.group(1)) if loc else ""
            url = host + m.group("path")
            out.append({
                "title": title, "location": location, "remote": "remote" in (location + title).lower(),
                "url": url, "posted": None,
                "posted_text": html_to_text(date.group(1)) if date else None,
                "description": "", "pay": None, "ats": "successfactors", "_detail": url,
            })
            if len(chunks) > 1:
                break  # one job per table row
    return out


def fetch_successfactors(url, search_terms, max_pages=2):
    host = _host(url)
    jobs, urls = [], set()
    for term in search_terms or [""]:
        for page in range(max_pages):
            q = urllib.parse.urlencode({"q": term, "startrow": page * 25})
            found = parse_successfactors(_get_text(f"{host}/search/?{q}"), host)
            new = [j for j in found if j["url"] not in urls]
            urls.update(j["url"] for j in new)
            jobs += new
            if not new or len(found) < 25:
                break
    return jobs


# ---------------------------------------------------------------- Oracle Recruiting Cloud
_ORACLE = re.compile(r"(?P<host>https?://[^/]+)/hcmUI/CandidateExperience/(?:[\w-]+/)?sites/(?P<site>[\w-]+)")


def parse_oracle_url(url):
    m = _ORACLE.match(url or "")
    return (m.group("host"), m.group("site")) if m else None


def parse_oracle(payload, host, site):
    out = []
    for block in payload.get("items") or []:
        for r in block.get("requisitionList") or []:
            loc = r.get("PrimaryLocation") or ""
            where = (r.get("WorkplaceType") or "") + " " + loc
            out.append({
                "title": (r.get("Title") or "").strip(), "location": loc,
                "remote": "remote" in where.lower(),
                "url": f"{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r.get('Id')}",
                "posted": _iso(r.get("PostedDate")),
                "description": html_to_text(r.get("ShortDescriptionStr") or ""),
                "pay": None, "ats": "oracle",
                "_detail": (f"{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?"
                            f"expand=all&onlyData=true&finder=ById;Id=%22{r.get('Id')}%22,siteNumber={site}"),
            })
    return out


def fetch_oracle(url, search_terms, max_pages=2):
    parsed = parse_oracle_url(url)
    if not parsed:
        raise FetchError("not an Oracle careers link")
    host, site = parsed
    jobs, urls = [], set()
    for term in search_terms or [""]:
        for page in range(max_pages):
            finder = (f"findReqs;siteNumber={site},facetsList=NONE,limit=25,offset={page * 25},"
                      f"sortBy=POSTING_DATES_DESC" + (f',keyword="{term}"' if term else ""))
            api = (f"{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                   f"&expand=requisitionList&finder=" + urllib.parse.quote(finder, safe=";,="))
            found = parse_oracle(_get(api), host, site)
            new = [j for j in found if j["url"] not in urls]
            urls.update(j["url"] for j in new)
            jobs += new
            if len(found) < 25:
                break
    return jobs


def oracle_detail(job):
    d = (_get(job["_detail"]).get("items") or [{}])[0]
    text = " ".join(html_to_text(d.get(k) or "") for k in
                    ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr"))
    return text.strip() or job.get("description", "")


# ---------------------------------------------------------------- iCIMS Jibe
# Branded career sites (careers.company.com) that load jobs from /api/jobs
def parse_jibe(payload, host):
    out = []
    for item in payload.get("jobs") or []:
        d = item.get("data") or item
        loc = d.get("full_location") or d.get("location_name") or ", ".join(
            x for x in (d.get("city"), d.get("state")) if x)
        url = ((d.get("meta_data") or {}).get("canonical_url")
               or f"{host}/jobs/{d.get('slug') or d.get('req_id')}")
        out.append({
            "title": (d.get("title") or "").strip(), "location": loc or "",
            "remote": "remote" in ((loc or "") + " " + str(d.get("location_type", ""))).lower(),
            "url": url, "posted": _iso(d.get("posted_date") or d.get("create_date")),
            "description": html_to_text(d.get("description") or ""),
            "pay": None, "ats": "jibe",
        })
    return out


def fetch_jibe(url, search_terms, max_pages=2):
    host = _host(url)
    jobs, urls = [], set()
    for term in search_terms or [""]:
        for page in range(1, max_pages + 1):
            q = urllib.parse.urlencode({"keywords": term, "page": page, "limit": 100})
            payload = _get(f"{host}/api/jobs?{q}")
            found = parse_jibe(payload, host)
            new = [j for j in found if j["url"] not in urls]
            urls.update(j["url"] for j in new)
            jobs += new
            if page * 100 >= (payload.get("totalCount") or payload.get("count") or 0):
                break
    return jobs


# Systems read with a careers link plus the search words from roles.yaml
LINK_FETCHERS = {
    "workday": fetch_workday,
    "icims": fetch_icims,
    "successfactors": fetch_successfactors,
    "oracle": fetch_oracle,
    "jibe": fetch_jibe,
}


# ---------------------------------------------------------------- detection
def detect_from_url(url):
    """Figure out the ATS and board name from a pasted careers link."""
    u = (url or "").strip()
    if parse_workday_url(u):
        return "workday", u
    if parse_oracle_url(u):
        return "oracle", u
    if re.match(r"https?://[\w-]+\.icims\.com", u):
        return "icims", u
    if re.search(r"jobs2web\.com|successfactors\.(?:com|eu)|/job/[^/]+/\d{6,}/?$", u):
        return "successfactors", u
    pats = [
        ("greenhouse", r"greenhouse\.io/(?:embed/job_board\?for=)?([\w-]+)"),
        ("lever", r"jobs\.(?:eu\.)?lever\.co/([\w-]+)"),
        ("ashby", r"jobs\.ashbyhq\.com/([\w.-]+)"),
        ("smartrecruiters", r"(?:jobs|careers)\.smartrecruiters\.com/([\w-]+)"),
    ]
    for ats, p in pats:
        m = re.search(p, u)
        if m and m.group(1) not in ("v1", "boards"):
            return ats, m.group(1)
    return None, None


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "smartrecruiters": fetch_smartrecruiters,
}
GUESS_ORDER = ["greenhouse", "lever", "ashby", "smartrecruiters"]


# ---------------------------------------------------------------- discovery feeds
# These search across thousands of employers at once. Jobs found here are shown
# like any other, and their companies are added to the daily watch list.

MUSE_LOCATIONS = ["Atlanta, GA", "Flexible / Remote"]


def parse_muse(payload):
    out = []
    for j in payload.get("results", []):
        locs = "; ".join(l.get("name", "") for l in j.get("locations") or [])
        levels = [l.get("name", "") for l in j.get("levels") or []]
        out.append({
            "title": (j.get("name") or "").strip(),
            "company": ((j.get("company") or {}).get("name") or "").strip(),
            "location": locs,
            "remote": "remote" in locs.lower() or "flexible" in locs.lower(),
            "url": (j.get("refs") or {}).get("landing_page"),
            "posted": _iso(j.get("publication_date")),
            "description": html_to_text(j.get("contents", "")),
            "pay": None,
            "ats": "themuse",
            "entry_hint": any("entry" in l.lower() for l in levels),
        })
    return out


MUSE_ENDPOINTS = ["https://www.themuse.com/api/public/jobs",
                  "https://www.themuse.com/api/public/v2/jobs"]


def fetch_muse(max_pages=15, api_key=None):
    """Entry level jobs in Atlanta or remote. Tries the known endpoint and page styles in turn."""
    headers = {"X-Muse-Api-Key": api_key} if api_key else None
    attempts = [(url, start, locs) for url in MUSE_ENDPOINTS for start in (1, 0)
                for locs in (MUSE_LOCATIONS, MUSE_LOCATIONS[:1])]
    last = None
    for url, start, locs in attempts:
        out = []
        try:
            for page in range(start, start + max_pages):
                params = [("page", page), ("level", "Entry Level")] + [("location", l) for l in locs]
                if api_key:
                    params.append(("api_key", api_key))
                data = _get(f"{url}?{urllib.parse.urlencode(params)}", headers=headers)
                out += parse_muse(data)
                if page + 1 - start >= data.get("page_count", 0):
                    break
            return out
        except FetchError as e:
            if out:
                return out
            last = e
    raise last


ADZUNA_QUERIES = [
    {"what": "entry level", "where": "Atlanta, GA"},
    {"what": "new grad", "where": "Atlanta, GA"},
    {"title_only": "junior", "where": "Atlanta, GA"},
    {"title_only": "jr", "where": "Atlanta, GA"},
    {"title_only": "junior", "where": "Augusta, GA"},
    {"what": "implementation specialist", "where": "Atlanta, GA"},
]


def parse_adzuna(payload):
    out = []
    for j in payload.get("results", []):
        lo, hi = j.get("salary_min"), j.get("salary_max")
        pay = None
        if lo and hi and not j.get("salary_is_predicted") in ("1", 1, True):
            pay = f"${int(lo):,} - ${int(hi):,}" if lo != hi else f"${int(lo):,}"
        loc = (j.get("location") or {}).get("display_name", "")
        out.append({
            "title": html_to_text(j.get("title", "")),
            "company": ((j.get("company") or {}).get("display_name") or "").strip(),
            "location": loc,
            "remote": "remote" in (j.get("title", "") + loc).lower(),
            "url": j.get("redirect_url"),
            "posted": _iso(j.get("created")),
            "description": html_to_text(j.get("description", "")),
            "pay": pay,
            "ats": "adzuna",
            "entry_hint": False,
        })
    return out


def fetch_adzuna(app_id, app_key, max_calls=6):
    out = []
    for q in ADZUNA_QUERIES[:max_calls]:
        params = {"app_id": app_id, "app_key": app_key, "results_per_page": 50,
                  "max_days_old": 21, "distance": 40, "content-type": "application/json"}
        params.update(q)
        out += parse_adzuna(_get("https://api.adzuna.com/v1/api/jobs/us/search/1?" +
                                 urllib.parse.urlencode(params)))
    return out


GENERIC_WORDS = {
    "home", "atlanta", "georgia", "american", "america", "national", "united", "first", "global",
    "general", "southern", "north", "south", "east", "west", "new", "city", "state", "metro",
    "evidence", "smart", "digital", "data", "tech", "health", "care", "advanced", "premier",
}


def slug_guesses(company):
    """Likely board names for a company, e.g. 'Flock Safety' -> ['flocksafety', 'flock-safety', 'flock']."""
    base = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|company|group|holdings|the)\b\.?", "",
                  company.lower())
    words = re.findall(r"[a-z0-9]+", base)
    if not words:
        return []
    cands = ["".join(words), "-".join(words)]
    if words[0] not in GENERIC_WORDS:  # "home" or "atlanta" alone would hit some other company's board
        cands.append(words[0])
    seen, out = set(), []
    for c in cands:
        if len(c) >= 3 and c not in seen:
            seen.add(c)
            out.append(c)
    return out
