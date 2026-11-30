#!/usr/bin/env python3
"""JobHuntKE feed builder.

Pulls remote jobs from free public feeds (Remotive and Jobicy), keeps only
fresh jobs (max 4 days old) that are open to Kenya / worldwide, checks that
each link is still alive, and writes jobs.json for the portal page to read.
Uses only the Python standard library, so nothing needs installing.
"""
import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

MAX_AGE_DAYS = 4
UA = "Mozilla/5.0 (compatible; JobHuntKE-Feed/1.0)"
OUT_FILE = "jobs.json"

# Category keys must match the portal page: va, cs, data, content, tech
CAT_RULES = [
    ("tech", ["quality assurance", " qa ", "qa engineer", "qa tester", "tester",
              "technical support", "tech support", "it support", "help desk",
              "helpdesk", "support engineer", "software test"]),
    ("va", ["virtual assistant", "executive assistant", "administrative assistant",
            "admin assistant", "office assistant", "personal assistant"]),
    ("cs", ["customer support", "customer service", "customer success",
            "customer care", "support specialist", "support agent",
            "support representative", "chat support", "client support"]),
    ("data", ["data entry", "data operations", "operations coordinator",
              "operations specialist", "back office", "data clerk"]),
    ("content", ["content writer", "copywriter", "social media", "community manager",
                 "content creator", "content marketing", "content specialist",
                 "content coordinator"]),
]
SENIOR = ["senior", "sr.", "sr ", "lead ", "head of", "director", "principal",
          "vp ", "chief", "staff "]
MANAGER_OK = ["community manager", "social media manager"]
ENTRY = ["junior", "entry", "intern", "graduate", "trainee", "associate"]
GOOD_LOC = ["worldwide", "anywhere", "global", "international", "africa", "kenya",
            "nairobi", "any location", "all countries", "open to all", "remote - all"]
DEAD_PHRASES = ["no longer available", "no longer accepting", "position has been filled",
                "job has expired", "this job is closed", "listing has expired",
                "no longer open", "job is no longer", "posting has expired"]


def http_get(url, timeout=25, limit=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(limit) if limit else r.read()
        return raw.decode("utf-8", "ignore")


def parse_date(s):
    if not s:
        return None
    s = str(s).strip().replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def strip_html(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = re.sub(r"&nbsp;|&amp;|&#\d+;", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def detect_cat(title):
    q = " " + title.lower() + " "
    for cat, words in CAT_RULES:
        if any(w in q for w in words):
            return cat
    return None


def is_senior(title):
    q = " " + title.lower() + " "
    if any(w in q for w in SENIOR):
        return True
    if "manager" in q and not any(m in q for m in MANAGER_OK):
        return True
    return False


def location_ok(loc):
    q = (loc or "").lower()
    return any(g in q for g in GOOD_LOC)


def hours_from(job_type):
    q = str(job_type or "").lower()
    if "part" in q:
        return "pt"
    if "full" in q:
        return "ft"
    return "unknown"


def fmt_money(v):
    try:
        return "{:,}".format(int(float(v)))
    except (TypeError, ValueError):
        return str(v)


def make_job(title, company, cat, hrs, url, posted, loc, rate, pay, excerpt, source):
    note = company + ": " + (excerpt[:150].rstrip() + "..." if len(excerpt) > 150 else excerpt)
    return {
        "id": hashlib.sha1(url.encode()).hexdigest()[:12],
        "t": title,
        "cat": cat,
        "hrs": hrs,
        "exp": "entry" if any(w in title.lower() for w in ENTRY) else "any",
        "pay": pay,
        "rate": rate or "Pay not listed - confirm when you apply",
        "note": note.strip(": "),
        "url": url,
        "posted": posted.isoformat(),
        "elig": "Open to: " + (loc or "worldwide") + ". Confirm requirements when you apply.",
        "source": source,
    }


def from_remotive(data):
    out = []
    for j in data.get("jobs", []):
        title = j.get("title") or ""
        posted = parse_date(j.get("publication_date"))
        cat = detect_cat(title)
        if not (title and posted and cat) or is_senior(title):
            continue
        if not location_ok(j.get("candidate_required_location")):
            continue
        sal = str(j.get("salary") or "").strip()
        low = sal.lower()
        pay = "hourly" if ("hour" in low or "/hr" in low) else "monthly" if ("month" in low or "/mo" in low) else "unknown"
        rate = (sal + ", per the listing") if sal else ""
        out.append(make_job(title, j.get("company_name") or "Employer", cat,
                            hours_from(j.get("job_type")), j.get("url") or "", posted,
                            j.get("candidate_required_location"), rate, pay,
                            strip_html(j.get("description"))[:300], "remotive"))
    return out


def from_jobicy(data):
    out = []
    for j in data.get("jobs", []):
        title = j.get("jobTitle") or ""
        posted = parse_date(j.get("pubDate"))
        cat = detect_cat(title)
        if not (title and posted and cat) or is_senior(title):
            continue
        geo = j.get("jobGeo")
        geo = ", ".join(geo) if isinstance(geo, list) else str(geo or "")
        if not location_ok(geo):
            continue
        jt = j.get("jobType")
        jt = " ".join(jt) if isinstance(jt, list) else jt
        pay, rate = "unknown", ""
        if j.get("salaryMin"):
            period = str(j.get("salaryPeriod") or "").lower()
            pay = "hourly" if "hour" in period else "monthly" if "month" in period else "unknown"
            rate = "%s %s-%s %s, per the listing" % (
                j.get("salaryCurrency") or "", fmt_money(j.get("salaryMin")),
                fmt_money(j.get("salaryMax") or j.get("salaryMin")), period)
            rate = rate.strip()
        out.append(make_job(title, j.get("companyName") or "Employer", cat, hours_from(jt),
                            j.get("url") or "", posted, geo, rate, pay,
                            strip_html(j.get("jobExcerpt")), "jobicy"))
    return out


def link_alive(job):
    """Drop only when we are fairly sure the listing is gone (404/410 or closed text).
    Sites that block bots (403 etc.) are kept, since they usually still work for people."""
    try:
        body = http_get(job["url"], timeout=15, limit=80000).lower()
    except urllib.error.HTTPError as e:
        return e.code not in (404, 410)
    except Exception:
        return True
    return not any(p in body for p in DEAD_PHRASES)


def build(now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=MAX_AGE_DAYS)
    jobs, ok_sources = [], 0
    for name, url, fn in [
        ("remotive", "https://remotive.com/api/remote-jobs?limit=300", from_remotive),
        ("jobicy", "https://jobicy.com/api/v2/remote-jobs?count=100", from_jobicy),
    ]:
        try:
            jobs += fn(json.loads(http_get(url)))
            ok_sources += 1
        except Exception as e:
            print("Source failed:", name, e, file=sys.stderr)
    if ok_sources == 0:
        return None
    seen, fresh = set(), []
    for j in jobs:
        d = parse_date(j["posted"])
        if j["url"] and j["url"] not in seen and d and cutoff <= d <= now + timedelta(hours=1):
            seen.add(j["url"])
            fresh.append(j)
    with ThreadPoolExecutor(max_workers=8) as ex:
        alive = list(ex.map(link_alive, fresh))
    live = [j for j, ok in zip(fresh, alive) if ok]
    live.sort(key=lambda j: j["posted"], reverse=True)
    return {"updated": now.isoformat(), "jobs": live}


if __name__ == "__main__":
    result = build()
    if result is None:
        print("All sources failed; keeping the old jobs.json.", file=sys.stderr)
        sys.exit(1)
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print("Wrote", len(result["jobs"]), "jobs")
