from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from applypilot.database import get_connection
from applypilot.discovery.searxng import build_ats_query, discover_searxng_jobs


def test_build_ats_query_with_and_without_location():
    q1 = build_ats_query(
        keywords="python backend",
        location=None,
        sites=("site:greenhouse.io", "site:lever.co"),
    )
    assert q1 == "(site:greenhouse.io OR site:lever.co) python backend"

    q2 = build_ats_query(
        keywords="  ml engineer ",
        location=" remote ",
        sites=("site:jobs.ashbyhq.com",),
    )
    assert q2 == "(site:jobs.ashbyhq.com) ml engineer remote"


def test_discover_searxng_jobs_deduplication(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    fake_results = [
        {"url": "https://boards.greenhouse.io/acme/jobs/1", "title": "Role 1", "content": "Desc 1"},
        {"url": "https://boards.greenhouse.io/acme/jobs/1", "title": "Role 1 Dup", "content": "Dup"},
        {"url": "https://jobs.lever.co/acme/2", "title": "Role 2", "content": "Desc 2"},
        {"url": "", "title": "No URL", "content": "Ignored"},
    ]

    with patch("applypilot.discovery.searxng.query_searxng", return_value=fake_results):
        first_run = discover_searxng_jobs(
            keywords="python",
            location="remote",
            pages=1,
            db_path=db_path,
            store=True,
        )

    assert len(first_run) == 2
    assert {j["url"] for j in first_run} == {
        "https://boards.greenhouse.io/acme/jobs/1",
        "https://jobs.lever.co/acme/2",
    }

    conn = get_connection(db_path)
    count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    conn.close()
    assert count == 2

    # Second run with same results + 1 new result should only return the 1 new result
    second_results = fake_results + [
        {"url": "https://jobs.ashbyhq.com/acme/3", "title": "Role 3", "content": "Desc 3"},
    ]
    with patch("applypilot.discovery.searxng.query_searxng", return_value=second_results):
        second_run = discover_searxng_jobs(
            keywords="python",
            location="remote",
            pages=1,
            db_path=db_path,
            store=True,
        )

    assert len(second_run) == 1
    assert second_run[0]["url"] == "https://jobs.ashbyhq.com/acme/3"
