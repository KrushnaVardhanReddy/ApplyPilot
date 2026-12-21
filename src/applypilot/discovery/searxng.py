"""SearXNG job discovery: queries a SearXNG instance for ATS career pages."""

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from applypilot.config import SEARXNG_ATS_SITES
from applypilot.database import get_connection, init_db, store_jobs

log = logging.getLogger(__name__)

DEFAULT_SEARXNG_URL = "http://localhost:8080"
ATS_SITES = SEARXNG_ATS_SITES

_ATS_SOURCE_MAP: tuple[tuple[str, str], ...] = (
    ("greenhouse.io", "greenhouse"),
    ("lever.co", "lever"),
    ("ashbyhq.com", "ashby"),
    ("myworkdayjobs.com", "workday"),
    ("smartrecruiters.com", "smartrecruiters"),
    ("workable.com", "workable"),
    ("icims.com", "icims"),
    ("bamboohr.com", "bamboohr"),
    ("jobvite.com", "jobvite"),
    ("taleo.net", "taleo"),
    ("breezy.hr", "breezy"),
    ("recruitee.com", "recruitee"),
)


def _extract_source(url: str) -> str:
    """Extract a normalized ATS/source name from a job URL."""
    host = urllib.parse.urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    for domain, source in _ATS_SOURCE_MAP:
        if host == domain or host.endswith(f".{domain}"):
            return source
    return host or "unknown"


def build_ats_query(
    keywords: str,
    location: str | None = None,
    sites: tuple[str, ...] = ATS_SITES,
) -> str:
    """Build a SearXNG search query targeting ATS career pages."""
    site_clause = " OR ".join(sites)
    parts = [f"({site_clause})", keywords.strip()]
    if location and location.strip():
        parts.append(location.strip())
    return " ".join(p for p in parts if p)


def query_searxng(
    query: str,
    searxng_url: str | None = None,
    timeout: int = 15,
    categories: str = "general",
    pageno: int = 1,
) -> list[dict]:
    """Query SearXNG's JSON API (`/search?format=json`) and return raw results."""
    base_url = (searxng_url or os.environ.get("SEARXNG_URL") or DEFAULT_SEARXNG_URL).rstrip("/")
    params = urllib.parse.urlencode({
        "q": query,
        "format": "json",
        "categories": categories,
        "pageno": pageno,
    })
    url = f"{base_url}/search?{params}"

    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "ApplyPilot/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        log.warning("SearXNG query failed (%s): %s", url, exc)
        return []

    return payload.get("results", [])


def _deduplicate_urls(conn, jobs: list[dict]) -> list[dict]:
    """Filter out jobs whose URLs already exist in the SQLite database."""
    if not jobs:
        return []

    seen: set[str] = set()
    unique_jobs: list[dict] = []
    for job in jobs:
        url = (job.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        row = conn.execute("SELECT 1 FROM jobs WHERE url = ?", (url,)).fetchone()
        if row is None:
            unique_jobs.append(job)
    return unique_jobs


def discover_searxng_jobs(
    keywords: str,
    location: str | None = None,
    searxng_url: str | None = None,
    pages: int = 1,
    db_path: Path | str | None = None,
    store: bool = True,
) -> list[dict]:
    """Discover ATS job postings via SearXNG, deduplicating against SQLite.

    Args:
        keywords: Job search keywords (e.g. "python backend engineer").
        location: Optional location filter (e.g. "remote" or "San Francisco").
        searxng_url: Override `SEARXNG_URL` environment variable.
        pages: Number of SearXNG result pages to fetch.
        db_path: Optional SQLite DB path override.
        store: Whether to insert deduplicated jobs into the database.

    Returns:
        List of newly discovered, deduplicated job dicts.
    """
    init_db(db_path)
    conn = get_connection(db_path)

    query = build_ats_query(keywords=keywords, location=location)
    raw_results: list[dict] = []
    for page in range(1, max(1, pages) + 1):
        raw_results.extend(
            query_searxng(query=query, searxng_url=searxng_url, pageno=page)
        )

    parsed_jobs = [
        {
            "url": (item.get("url") or "").strip(),
            "title": (item.get("title") or "").strip() or None,
            "description": (item.get("content") or "").strip() or None,
            "location": location,
            "salary": None,
        }
        for item in raw_results
        if item.get("url")
    ]

    new_jobs = _deduplicate_urls(conn, parsed_jobs)
    if store and new_jobs:
        grouped: dict[str, list[dict]] = {}
        for job in new_jobs:
            src = _extract_source(job["url"])
            grouped.setdefault(src, []).append(job)
        inserted = 0
        skipped = 0
        for src, group_jobs in grouped.items():
            ins, skp = store_jobs(
                conn, group_jobs, site=src, strategy="searxng_api"
            )
            inserted += ins
            skipped += skp
        log.info("SearXNG discovery: %d new, %d duplicates", inserted, skipped)

    return new_jobs
