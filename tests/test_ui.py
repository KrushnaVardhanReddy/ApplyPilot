from __future__ import annotations

from pathlib import Path

from applypilot.database import get_connection, init_db, store_jobs
from applypilot.ui import _list_users, _load_jobs, _render_dashboard, _render_row


def test_list_users(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert _list_users() == []

    (tmp_path / "profiles" / "bob").mkdir(parents=True)
    (tmp_path / "profiles" / "alice").mkdir(parents=True)
    (tmp_path / "profiles" / "not_a_dir.txt").write_text("x", encoding="utf-8")

    assert _list_users() == ["alice", "bob"]


def test_load_jobs_filtering_and_counts(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "profiles" / "alice" / "jobs.db"
    init_db(db_path)
    conn = get_connection(db_path)
    store_jobs(
        conn,
        [
            {"url": "https://example.com/1", "title": "Python Engineer"},
            {"url": "https://example.com/2", "title": "Go Engineer"},
        ],
        site="test",
        strategy="test",
    )
    conn.execute("UPDATE jobs SET apply_status = 'drafted' WHERE url = 'https://example.com/2'")
    conn.commit()
    conn.close()

    all_jobs, counts = _load_jobs("alice")
    assert len(all_jobs) == 2
    assert counts["pending"] == 1
    assert counts["drafted"] == 1

    filtered, _ = _load_jobs("alice", status_filter="drafted", search_query="go")
    assert len(filtered) == 1
    assert filtered[0]["title"] == "Go Engineer"


def test_render_row_and_dashboard(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    job = {
        "id": 1,
        "title": "Backend <Engineer>",
        "url": "https://example.com/1",
        "tailored_resume_path": "",
        "score": 92.5,
        "status": "pending",
        "discovered_at": "2026-01-01 10:00:00",
        "tailored_at": None,
    }
    row_html = _render_row(job, user="alice")
    assert "Backend &lt;Engineer&gt;" in row_html
    assert "92.5%" in row_html
    assert "?user=alice" in row_html

    dash_html = _render_dashboard(user="alice", status_filter="all", search_query="")
    assert "ApplyPilot Tracker" in dash_html
    assert "No jobs found for this profile." in dash_html
