"""
Lead sources. Only feeds that can be read without logging in are polled.

Upwork, Fiverr, Malt, freelancermap and LinkedIn are deliberately NOT polled: they either
have no public feed or restrict automated access, and a ban would cost the account. Paste
those postings through POST /leads instead.

Checked 2026-12-28 and left out: Reddit RSS (404), Hacker News "Seeking freelancer"
(no buyers in the thread), Remotive / Jobicy (almost only full-time jobs).
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

import httpx

from .scoring import detect_language, is_relevant

log = logging.getLogger("gigs")

UA = {"User-Agent": "client-pipeline/2.0"}
FREELANCER_API = "https://www.freelancer.com/api/projects/0.1/projects/active/"
FREELANCER_QUERIES = ["power bi", "power query", "excel dashboard", "excel automation"]
ARBEITNOW_API = "https://www.arbeitnow.com/api/job-board-api"
EUR_USD_FALLBACK = 1.07
_CONTRACT = re.compile(r"freelanc|contract|selbstständig|freiberuf", re.I)


def _iso(ts: Any) -> str:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat() if ts else ""


def _plain(raw: str) -> str:
    text = re.sub(r"<(?:br|/p|/li|/h\d)[^>]*>", "\n", raw or "", flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


def parse_freelancer(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    projects = (payload.get("result") or {}).get("projects") or []
    eur_usd = next(
        (p["currency"]["exchange_rate"] for p in projects
         if (p.get("currency") or {}).get("code") == "EUR" and p["currency"].get("exchange_rate")),
        EUR_USD_FALLBACK,
    )
    leads = []
    for p in projects:
        title = (p.get("title") or "").strip()
        desc = _plain(p.get("description") or p.get("preview_description") or "")
        if not is_relevant(title, desc):   # the site's own search is very loose
            continue
        cur, budget = p.get("currency") or {}, p.get("budget") or {}
        lo, hi = budget.get("minimum"), budget.get("maximum")
        rate = cur.get("exchange_rate")
        kind = p.get("type") or "fixed"
        text = ""
        if lo or hi:
            nums = "-".join(f"{n:,.0f}" for n in (lo, hi) if n)
            text = f"{nums} {cur.get('code', '')}{'/h' if kind == 'hourly' else ''}".strip()
        leads.append({
            "source": "freelancer",
            "url": f"https://www.freelancer.com/projects/{p.get('seo_url')}",
            "title": title,
            "description": desc,
            "language": detect_language(f"{title}\n{desc}"),
            "budget_text": text,
            # Midpoint: bids tend to land there, and the maximum flatters the job.
            "budget_eur": round(((lo or hi) + (hi or lo)) / 2 * rate / eur_usd, 2) if rate and (lo or hi) else None,
            "budget_type": kind,
            "bids": (p.get("bid_stats") or {}).get("bid_count"),
            "posted_at": _iso(p.get("time_submitted")),
        })
    return leads


def parse_arbeitnow(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """German-focused job board; keep only contract/freelance BI roles."""
    leads = []
    for j in payload.get("data") or []:
        title, desc = j.get("title") or "", _plain(j.get("description") or "")
        if not _CONTRACT.search(" ".join(j.get("job_types") or []) + " " + title):
            continue
        if not is_relevant(title, desc):
            continue
        leads.append({
            "source": "arbeitnow",
            "url": j.get("url") or "",
            "title": title,
            "description": desc,
            "contact": j.get("company_name") or "",
            "language": detect_language(f"{title}\n{desc}"),
            "posted_at": _iso(j.get("created_at")),
        })
    return leads


async def fetch_all(http: httpx.AsyncClient) -> Tuple[List[Dict[str, Any]], List[str]]:
    async def one(name, parse, url, params=None):
        try:
            r = await http.get(url, params=params, headers=UA, timeout=25.0, follow_redirects=True)
            r.raise_for_status()
            return parse(r.json()), None
        except Exception as exc:
            log.warning("gigs: %s failed: %s", name, exc)
            return [], f"{name}: {type(exc).__name__}"

    jobs = [
        one(f"freelancer '{q}'", parse_freelancer, FREELANCER_API,
            {"query": q, "limit": 50, "full_description": "true", "sort_field": "time_updated"})
        for q in FREELANCER_QUERIES
    ] + [one("arbeitnow", parse_arbeitnow, ARBEITNOW_API)]

    leads: Dict[str, Dict[str, Any]] = {}
    errors: List[str] = []
    for found, err in await asyncio.gather(*jobs):
        if err:
            errors.append(err)
        for lead in found:
            if lead["url"].startswith("https://"):
                leads.setdefault(lead["url"], lead)
    return list(leads.values()), errors
