from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from applypilot.graph import (
    _render_reactive_resume_html,
    export_or_apply,
    score_ats,
    tailor_resume,
)


def test_score_ats():
    assert score_ats({}) == {"ats_score": 0.0}
    assert score_ats({"job_description": "python", "tailored_resume": {}}) == {"ats_score": 0.0}

    state = {
        "job_description": "Seeking Python engineer with Docker and Kubernetes experience",
        "tailored_resume": {
            "basics": {"name": "Alice"},
            "summary": {"content": "Python engineer skilled in Docker."},
        },
    }
    res = score_ats(state)
    assert 0.0 < res["ats_score"] <= 100.0


def test_tailor_resume_skill_reordering_and_fallback(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base_resume = {
        "basics": {
            "name": "Alice",
            "email": "alice@example.com",
            "phone": "555-0100",
            "location": "Remote",
        },
        "summary": {"content": "Engineer"},
        "sections": {
            "skills": {
                "items": [
                    {"name": "Frontend", "keywords": ["React", "CSS"]},
                    {"name": "Backend", "keywords": ["Python", "FastAPI"]},
                ]
            }
        },
    }

    with patch("applypilot.graph._tailor_with_cloudflare", side_effect=lambda r, jd: r):
        result = tailor_resume({
            "tailored_resume": base_resume,
            "job_description": "Looking for Python and FastAPI backend developer",
        })

    items = result["tailored_resume"]["sections"]["skills"]["items"]
    assert items[0]["name"] == "Backend"
    assert items[1]["name"] == "Frontend"

    # Fallback when no tailored_resume and no resume files exist
    with patch("applypilot.graph._tailor_with_cloudflare", side_effect=lambda r, jd: r):
        fallback_res = tailor_resume({"job_description": "Python"})
    assert "basics" in fallback_res["tailored_resume"]
    assert "summary" in fallback_res["tailored_resume"]


def test_render_reactive_resume_html_templates():
    resume = {
        "basics": {"name": "Alice <Test>", "headline": "Backend Dev", "email": "a@b.com"},
        "summary": {"content": "Builds APIs."},
        "sections": {
            "skills": {"items": [{"name": "Langs", "keywords": ["Python"]}]},
            "experience": {
                "items": [{"position": "SWE", "company": "Acme", "period": "2023", "description": "Did work"}]
            },
        },
    }
    two_col = _render_reactive_resume_html(resume, template="two-column")
    assert 'class="grid"' in two_col
    assert "Alice &lt;Test&gt;" in two_col

    single_col = _render_reactive_resume_html(resume, template="single-column")
    assert 'class="single-col"' in single_col
    assert "Alice &lt;Test&gt;" in single_col


def test_export_or_apply_skipped_and_exported(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    skipped = export_or_apply({"approved": False})
    assert skipped == {"export_result": {"status": "skipped", "reason": "not approved"}}

    state = {
        "approved": True,
        "user": "alice",
        "current_job": {"title": "Senior Python Dev", "url": "https://example.com/job/1"},
        "ats_score": 85.0,
        "tailored_resume": {"basics": {"name": "Alice"}, "summary": {"content": "Hi"}, "sections": {}},
    }
    with patch("applypilot.scoring.pdf.render_pdf") as mock_pdf:
        res = export_or_apply(state)

    export_info = res["export_result"]
    assert export_info["status"] == "exported"
    assert export_info["ats_score"] == 85.0
    assert Path(export_info["resume_json"]).is_file()
    mock_pdf.assert_called_once()
