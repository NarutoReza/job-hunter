#!/usr/bin/env python3
"""
Job Hunter: fetches remote/India jobs from free job APIs and RSS feeds,
scores them against your profile (config.json), skips ones already sent,
and delivers a digest via Telegram and/or email. Designed to run every
12 hours from GitHub Actions.
"""
import csv
import hashlib
import html
import json
import os
import re
import smtplib
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote_plus

import requests

ROOT = Path(__file__).parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SEEN_FILE = ROOT / "seen.json"
UA = {"User-Agent": "Mozilla/5.0 (job-hunter personal script)"}
NOW = datetime.now(timezone.utc)


# ---------- helpers ----------
def clean(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def parse_date(v):
    if not v:
        return None
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v, tz=timezone.utc)
        v = str(v).strip()
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            d = parsedate_to_datetime(v)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def get(url, **params):
    r = requests.get(url, params=params or None, headers=UA, timeout=30)
    r.raise_for_status()
    return r


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


def find_emails(raw):
    """Contact emails the employer itself published in the posting (hr@, careers@...)."""
    t = html.unescape(raw or "")
    t = re.sub(r"\s*[\[(]\s*at\s*[\])]\s*", "@", t, flags=re.I)
    t = re.sub(r"\s*[\[(]\s*dot\s*[\])]\s*", ".", t, flags=re.I)
    out = []
    for m in EMAIL_RE.findall(t):
        e = m.lower().strip(".")
        if any(b in e for b in CFG.get("junk_email_parts", [])) or e.endswith((".png", ".jpg", ".gif", ".svg", ".webp")):
            continue
        if e not in out:
            out.append(e)
    return out[:3]


def detect_mode(loc, title, text, default):
    lt = f"{loc} {title}".lower()
    if re.search(r"\bhybrid\b", lt):
        return "hybrid"
    if re.search(r"\b(remote|work from home|wfh|work-from-home|anywhere|worldwide)\b", lt):
        return "remote"
    head = (text or "")[:1500].lower()
    if re.search(r"\bhybrid\b", head):
        return "hybrid"
    if re.search(r"\b(on-?site|in.office|work from office|wfo|office.based)\b", head):
        return "onsite"
    if re.search(r"\b(fully remote|100% remote|remote.first|remote position|remote role|work from home)\b", head):
        return "remote"
    return default


def contact_links(company):
    if not company or company.lower().startswith("company not"):
        return {}
    g = '"' + company + '" recruiter OR "talent acquisition" email India'
    return {
        "linkedin": "https://www.linkedin.com/search/results/people/?keywords=" + quote_plus(company + " recruiter"),
        "google": "https://www.google.com/search?q=" + quote_plus(g),
    }


def job(title, company, location, url, source, posted, text, default_mode="remote"):
    loc = clean(location if isinstance(location, str) else ", ".join(location or []))
    ttl = clean(title)
    return {
        "title": ttl,
        "company": clean(company),
        "location": loc,
        "url": url,
        "source": source,
        "posted": parse_date(posted),
        "text": clean(text)[:6000],
        "emails": find_emails(text),
        "mode": detect_mode(loc, ttl, clean(text), default_mode),
    }


# ---------- sources ----------
def fetch_remotive():
    data = get("https://remotive.com/api/remote-jobs", category="software-dev").json()
    return [
        job(j.get("title"), j.get("company_name"), j.get("candidate_required_location"),
            j.get("url"), "Remotive", j.get("publication_date"),
            " ".join(j.get("tags") or []) + " " + (j.get("description") or ""))
        for j in data.get("jobs", [])
    ]


def fetch_remoteok():
    out, seen_urls = [], set()
    for tag in CFG.get("remoteok_tags", [None]):
        try:
            data = get("https://remoteok.com/api", **({"tag": tag} if tag else {})).json()
        except Exception as e:
            print(f"  remoteok[{tag}] failed: {e}", file=sys.stderr)
            continue
        for j in data:
            if not isinstance(j, dict) or not j.get("position") or j.get("url") in seen_urls:
                continue
            seen_urls.add(j.get("url"))
            out.append(job(j.get("position"), j.get("company"), j.get("location") or "Remote",
                           j.get("url"), "RemoteOK", j.get("date"),
                           " ".join(j.get("tags") or []) + " " + (j.get("description") or "")))
        time.sleep(1)
    return out


def fetch_jobicy():
    out = []
    for tag in CFG.get("jobicy_tags", []):
        try:
            data = get("https://jobicy.com/api/v2/remote-jobs", count=50, tag=tag).json()
        except Exception as e:
            print(f"  jobicy[{tag}] failed: {e}", file=sys.stderr)
            continue
        for j in data.get("jobs", []):
            out.append(job(j.get("jobTitle"), j.get("companyName"), j.get("jobGeo"),
                           j.get("url"), "Jobicy", j.get("pubDate"),
                           (j.get("jobExcerpt") or "") + " " + (j.get("jobDescription") or "")))
    return out


def fetch_himalayas():
    out = []
    for q in CFG.get("himalayas_queries", []):
        try:
            data = get("https://himalayas.app/jobs/api/search", q=q).json()
        except Exception as e:
            print(f"  himalayas[{q}] failed: {e}", file=sys.stderr)
            continue
        for j in data.get("jobs", []):
            loc = j.get("locationRestrictions") or ["Worldwide"]
            out.append(job(j.get("title"), j.get("companyName"), loc,
                           j.get("applicationLink") or j.get("guid"), "Himalayas",
                           j.get("pubDate"), (j.get("excerpt") or "") + " " + (j.get("description") or "")))
    return out


def fetch_arbeitnow():
    data = get("https://www.arbeitnow.com/api/job-board-api").json()
    return [
        job(j.get("title"), j.get("company_name"), j.get("location") or "Remote",
            j.get("url"), "Arbeitnow", j.get("created_at"),
            " ".join(j.get("tags") or []) + " " + (j.get("description") or ""))
        for j in data.get("data", []) if j.get("remote")
    ]


def fetch_wwr():
    out = []
    for feed in CFG.get("wwr_feeds", []):
        try:
            root = ET.fromstring(get(f"https://weworkremotely.com/categories/{feed}.rss").content)
        except Exception as e:
            print(f"  wwr[{feed}] failed: {e}", file=sys.stderr)
            continue
        for it in root.iter("item"):
            raw = it.findtext("title") or ""
            company, _, title = raw.partition(":")
            if not title:
                company, title = "", raw
            region = it.findtext("region") or it.findtext("{*}region") or "Remote"
            out.append(job(title, company, region, it.findtext("link"), "WeWorkRemotely",
                           it.findtext("pubDate"), it.findtext("description")))
    return out


def fetch_adzuna():
    """Adzuna India: covers on-site and hybrid jobs. Needs free ADZUNA_APP_ID / ADZUNA_APP_KEY."""
    aid, key = os.getenv("ADZUNA_APP_ID"), os.getenv("ADZUNA_APP_KEY")
    if not (aid and key):
        print("  adzuna: skipped (ADZUNA_APP_ID / ADZUNA_APP_KEY not set)")
        return []
    out = []
    for q in CFG.get("adzuna_queries", []):
        for where in CFG.get("adzuna_where", [""]):
            params = {"app_id": aid, "app_key": key, "what": q, "results_per_page": 50,
                      "max_days_old": CFG["max_age_days"], "sort_by": "date", "content-type": "application/json"}
            if where:
                params["where"] = where
            try:
                data = get("https://api.adzuna.com/v1/api/jobs/in/search/1", **params).json()
            except Exception as e:
                print(f"  adzuna[{q}/{where}] failed: {e}", file=sys.stderr)
                continue
            for j in data.get("results", []):
                out.append(job(j.get("title"), (j.get("company") or {}).get("display_name"),
                               (j.get("location") or {}).get("display_name") or "India",
                               j.get("redirect_url"), "Adzuna", j.get("created"), j.get("description"),
                               default_mode="onsite"))
            time.sleep(0.5)
    return out


SOURCES = {
    "remotive": fetch_remotive,
    "remoteok": fetch_remoteok,
    "jobicy": fetch_jobicy,
    "himalayas": fetch_himalayas,
    "arbeitnow": fetch_arbeitnow,
    "wwr": fetch_wwr,
    "adzuna": fetch_adzuna,
}


# ---------- filtering and scoring ----------
def location_ok(loc, mode="remote"):
    if mode not in CFG.get("work_modes", ["remote", "hybrid", "onsite"]):
        return False
    loc = (loc or "").lower()
    if mode in ("hybrid", "onsite"):
        # an office job only counts when the office is in India
        return any(re.search(rf"\b{re.escape(t)}\b", loc) for t in CFG["india_terms"])
    if any(re.search(rf"\b{re.escape(t)}\b", loc) for t in CFG["india_terms"]):
        return True
    if any(re.search(rf"\b{re.escape(t)}\b", loc) for t in CFG["worldwide_terms"]):
        return True
    if any(re.search(rf"\b{re.escape(t)}\b", loc) for t in CFG["blocked_regions"]):
        return False
    return loc.strip() in ("", "remote")


EXP_RE = re.compile(r"(\d{1,2})\s*\+?\s*(?:-|–|to)?\s*\d{0,2}\s*\+?\s*(?:years|yrs)", re.I)


def required_years(text):
    """Smallest 'N years' figure that sits next to the word experience."""
    vals = []
    for m in EXP_RE.finditer(text):
        ctx = text[max(0, m.start() - 60): m.end() + 60]
        n = int(m.group(1))
        if "experience" in ctx and 0 < n <= 20:
            vals.append(n)
    return min(vals) if vals else None


def has_term(text, terms):
    return any(re.search(rf"\b{re.escape(t)}\b", text) for t in terms)


def score(j):
    """Return (match_percent, info). match_percent is -1 if the job is filtered out.

    Match % = skills overlap (50) + role fit (20) + location fit (15) + experience fit (15).
    Chance is a rough heuristic for getting shortlisted, not a real probability.
    """
    title = j["title"].lower()
    if not any(re.search(p, title) for p in CFG["title_include"]):
        return -1, None
    if any(re.search(p, title) for p in CFG["title_exclude"]):
        return -1, None
    blob = f"{title} {j['text'].lower()}"

    matched, got = [], 0
    for kw, w in CFG["skills"].items():
        if re.search(rf"(?<![a-z]){re.escape(kw)}(?![a-z])", blob):
            matched.append(kw)
            got += w
    skills_pts = 50 * min(1.0, got / CFG["skill_target"])

    primary = any(re.search(p, title) for p in CFG["title_primary"])
    role_pts = 20 if primary else 11

    loc = j["location"].lower()
    india = has_term(loc, CFG["india_terms"])
    worldwide = has_term(loc, CFG["worldwide_terms"])
    loc_pts = 15 if (india or worldwide) else 10

    req = required_years(blob)
    mine = CFG["my_years_experience"]
    gap = None
    if req is None:
        exp_pts = 10
    else:
        d = req - mine
        exp_pts = 15 if d <= 1 else 9 if d <= 2 else 4 if d <= 3 else 0
        if d > 2:
            gap = f"asks {req}+ years of experience"

    if j.get("mode") in ("hybrid", "onsite") and not has_term(loc, CFG.get("home_cities", [])):
        note = f"{j['mode']} in {j['location'] or 'India'}, relocation needed"
        gap = f"{gap}; {note}" if gap else note

    pct = round(skills_pts + role_pts + loc_pts + exp_pts)

    chance = pct / 100 * 0.5
    if worldwide and not india:
        chance *= 0.7  # open-to-the-world remote roles get many applicants
    if re.search(CFG["startup_pattern"], blob):
        chance *= 1.15  # early-stage teams weigh skills over years
    if req is not None and req - mine > 3:
        chance *= 0.5
    chance = min(round(chance * 100), 60)

    return pct, {"chance": chance, "matched": matched[:7], "gap": gap}


def jid(j):
    return hashlib.sha1((j["url"] or j["title"] + j["company"]).encode()).hexdigest()[:16]


# ---------- digest ----------
def search_links():
    links = []
    for q in CFG["link_queries"]:
        e = quote_plus(q)
        links.append((q, [
            ("LinkedIn", f"https://www.linkedin.com/jobs/search/?keywords={e}&location=India&f_TPR=r86400"),
            ("LinkedIn Remote", f"https://www.linkedin.com/jobs/search/?keywords={e}&f_WT=2&f_TPR=r86400"),
            ("Indeed", f"https://in.indeed.com/jobs?q={e}&l=Remote&fromage=1"),
            ("Naukri", f"https://www.naukri.com/{q.lower().replace(' ', '-')}-jobs?k={e}&jobAge=1"),
            ("Wellfound", f"https://wellfound.com/jobs?q={e}"),
            ("Google Jobs", f"https://www.google.com/search?q={e}+remote+jobs&ibp=htl;jobs"),
        ]))
    return links


MODE_LABEL = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site"}


def city_links():
    out = []
    q = quote_plus(CFG["link_queries"][0])
    for city in CFG.get("link_cities", []):
        c = quote_plus(city)
        out.append((city, [
            ("LinkedIn", f"https://www.linkedin.com/jobs/search/?keywords={q}&location={c}&f_TPR=r86400"),
            ("Indeed", f"https://in.indeed.com/jobs?q={q}&l={c}&fromage=1"),
            ("Naukri", f"https://www.naukri.com/{CFG['link_queries'][0].replace(' ', '-')}-jobs-in-{city.lower().replace(' ', '-')}"),
        ]))
    return out


def bar(p):
    n = round(p / 10)
    return "#" * n + "-" * (10 - n)


def tier(p):
    if p >= 70:
        return "STRONG MATCH (70%+)"
    if p >= 55:
        return "GOOD MATCH (55-69%)"
    return "STRETCH (below 55%)"


def build_digest(jobs):
    lines = [f"Job digest: {len(jobs)} new matches ({NOW:%d %b %Y %H:%M} UTC)"]
    current, n = None, 0
    for s, j in jobs:  # already sorted by match, highest first
        t = tier(s)
        if t != current:
            current = t
            lines += ["", f"=== {t} ===", ""]
        n += 1
        info = j["info"]
        age = ""
        if j["posted"]:
            hrs = int((NOW - j["posted"]).total_seconds() // 3600)
            age = f" | {hrs}h ago" if hrs < 48 else f" | {hrs // 24}d ago"
        lines.append(f"{n}. {j['title']} at {j['company'] or '?'}")
        lines.append(f"   Match {s}% [{bar(s)}] | Shortlist chance ~{info['chance']}%")
        if info["matched"]:
            lines.append(f"   Skills hit: {', '.join(info['matched'])}")
        if info["gap"]:
            lines.append(f"   Watch out: {info['gap']}")
        lines.append(f"   {MODE_LABEL.get(j['mode'], 'Remote')} | {j['location'] or 'Remote'} | {j['source']}{age}")
        if j["emails"]:
            lines.append(f"   Recruiter email: {', '.join(j['emails'])}")
        else:
            cl = contact_links(j["company"])
            if cl:
                lines.append(f"   Find recruiter: {cl['linkedin']}")
        lines.append(f"   {j['url']}")
        lines.append("")
    lines.append("Match % = skills 50 + role fit 20 + location 15 + experience fit 15.")
    lines.append("Chance is a rough heuristic of getting shortlisted, not a real probability.")
    lines += ["", "Quick searches on sites that block scraping (last 24h):"]
    for q, items in search_links():
        lines.append(f"- {q}: " + " | ".join(f"{n_}: {u}" for n_, u in items))
    lines += ["", "India on-site / hybrid searches by city (last 24h):"]
    for city, items in city_links():
        lines.append(f"- {city}: " + " | ".join(f"{n_}: {u}" for n_, u in items))
    return "\n".join(lines)


def send_telegram(text):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return False
    chunk, chunks = "", []
    for line in text.split("\n"):
        if len(chunk) + len(line) + 1 > 3800:
            chunks.append(chunk)
            chunk = ""
        chunk += line + "\n"
    chunks.append(chunk)
    for c in chunks:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": c, "disable_web_page_preview": True}, timeout=30)
        r.raise_for_status()
    return True


def send_email(text):
    host, user, pwd, to = (os.getenv(k) for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASS", "EMAIL_TO"))
    if not (host and user and pwd and to):
        return False
    msg = EmailMessage()
    msg["Subject"] = "Job digest: new remote/India matches"
    msg["From"], msg["To"] = user, to
    msg.set_content(text)
    with smtplib.SMTP_SSL(host, int(os.getenv("SMTP_PORT", "465"))) as s:
        s.login(user, pwd)
        s.send_message(msg)
    return True


# ---------- tracker website (docs/index.html) ----------
STORE_FILE = ROOT / "jobs.json"
SITE_DIR = ROOT / "docs"


def update_site(matches):
    """Merge this run's matches into jobs.json and rebuild docs/index.html."""
    store = json.loads(STORE_FILE.read_text(encoding="utf-8")) if STORE_FILE.exists() else {}
    for k, (s, j) in matches.items():
        old = store.get(k, {})
        store[k] = {
            "id": k, "title": j["title"], "company": j["company"], "location": j["location"] or "Remote",
            "url": j["url"], "source": j["source"],
            "posted": j["posted"].isoformat() if j["posted"] else None,
            "match": s, "chance": j["info"]["chance"], "matched": j["info"]["matched"],
            "gap": j["info"]["gap"], "mode": j["mode"], "emails": j["emails"],
            "contact": contact_links(j["company"]), "first_seen": old.get("first_seen", NOW.isoformat()),
            "last_seen": NOW.isoformat(),
        }
    keep = NOW - timedelta(days=CFG.get("site_keep_days", 7))
    store = {k: v for k, v in store.items() if (parse_date(v["last_seen"]) or NOW) > keep}
    jobs = sorted(store.values(), key=lambda v: (-v["match"], v["title"]))[:300]
    STORE_FILE.write_text(json.dumps({v["id"]: v for v in jobs}, indent=0), encoding="utf-8")

    tpl = (ROOT / "site_template.html").read_text(encoding="utf-8")
    repo = os.getenv("GITHUB_REPOSITORY", "")
    run_url = f"https://github.com/{repo}/actions/workflows/job-search.yml" if repo else ""
    page = (tpl.replace("__DATA__", json.dumps(jobs).replace("<", "\\u003c"))
               .replace("__UPDATED__", NOW.isoformat())
               .replace("__RUNURL__", run_url))
    SITE_DIR.mkdir(exist_ok=True)
    (SITE_DIR / "index.html").write_text(page, encoding="utf-8")
    print(f"site: {len(jobs)} jobs written to docs/index.html")


# ---------- main ----------
def main():
    seen = json.loads(SEEN_FILE.read_text()) if SEEN_FILE.exists() else {}
    cutoff = NOW - timedelta(days=CFG["max_age_days"])
    pool, matches = {}, {}
    for name, fn in SOURCES.items():
        try:
            items = fn()
            print(f"{name}: {len(items)} fetched")
        except Exception as e:
            print(f"{name}: FAILED ({e})", file=sys.stderr)
            continue
        for j in items:
            if not j["url"] or (j["posted"] and j["posted"] < cutoff):
                continue
            if not location_ok(j["location"], j["mode"]):
                continue
            s, info = score(j)
            if s < CFG["min_match"]:
                continue
            j["info"] = info
            k = jid(j)
            matches[k] = (s, j)
            if k not in seen and k not in pool:
                pool[k] = (s, j)

    update_site(matches)

    ranked = sorted(pool.items(), key=lambda kv: kv[1][0], reverse=True)[: CFG["max_results"]]
    print(f"{len(pool)} new matches, sending top {len(ranked)}")

    if ranked:
        digest = build_digest([v for _, v in ranked])
        (ROOT / "latest_digest.txt").write_text(digest, encoding="utf-8")
        sent = send_telegram(digest) | send_email(digest)
        if not sent:
            print("\nNo Telegram/email configured, printing digest:\n")
            print(digest)
        log = ROOT / "jobs_log.csv"
        new_file = not log.exists()
        with log.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new_file:
                w.writerow(["date", "match_pct", "chance_pct", "title", "company", "location", "source", "url"])
            for _, (s, j) in ranked:
                w.writerow([NOW.date(), s, j["info"]["chance"], j["title"], j["company"],
                            j["location"], j["source"], j["url"]])
        for k, _ in ranked:
            seen[k] = NOW.isoformat()
    else:
        print("Nothing new this run.")

    keep = NOW - timedelta(days=60)
    seen = {k: v for k, v in seen.items() if (parse_date(v) or NOW) > keep}
    SEEN_FILE.write_text(json.dumps(seen, indent=0), encoding="utf-8")


if __name__ == "__main__":
    main()
