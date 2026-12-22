"""LangGraph + Human-in-the-Loop (HITL) job application pipeline."""

import copy
import json
import logging
import os
from typing import Any, TypedDict

import httpx

from applypilot.config import LocalProfileStore, ProfileStore, get_user_paths
from applypilot.discovery.searxng import discover_searxng_jobs
from applypilot.enrichment.detail import extract_with_crawl4ai
from applypilot.scoring.validator import validate_reactive_resume

log = logging.getLogger(__name__)


class PipelineState(TypedDict, total=False):
    """State passed through the ApplyPilot LangGraph pipeline."""

    keywords: str
    location: str | None
    user: str | None
    jobs: list[dict[str, Any]]
    current_job: dict[str, Any]
    job_description: str
    tailored_resume: dict[str, Any]
    base_ats_score: float
    ats_score: float
    approved: bool
    auto_apply: bool
    export_result: dict[str, Any]
    error: str | None


def search_jobs(state: PipelineState) -> PipelineState:
    """Discover jobs via SearXNG and deduplicate against SQLite."""
    current = state.get("current_job") or {}
    if state.get("job_description") or current.get("url"):
        return {
            "jobs": state.get("jobs", []),
            "current_job": current,
        }
    keywords = state.get("keywords", "")
    location = state.get("location")
    db_path = get_user_paths(state.get("user"))["db_path"]
    jobs = discover_searxng_jobs(keywords=keywords, location=location, db_path=db_path)
    current_job = jobs[0] if jobs else state.get("current_job", {})
    return {
        "jobs": jobs,
        "current_job": current_job,
    }


def extract_jd(state: PipelineState) -> PipelineState:
    """Extract clean Markdown job description for the current job."""
    existing_jd = state.get("job_description")
    if existing_jd:
        return {"job_description": existing_jd}

    job = state.get("current_job") or {}
    url = job.get("url", "")
    jd = job.get("description") or ""

    if url:
        crawled = extract_with_crawl4ai(url)
        if crawled:
            jd = crawled

    return {"job_description": jd}


def _tailor_with_cloudflare(resume: dict[str, Any], jd: str) -> dict[str, Any]:
    """Tailor resume headline and summary using Cloudflare Workers AI."""
    base_url = os.getenv("LLM_BASE_URL", "").rstrip("/")
    openai_key = os.getenv("OPENAI_API_KEY")
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID")
    api_token = os.getenv("CLOUDFLARE_API_TOKEN")
    if not jd.strip() or (not (base_url and openai_key) and not (account_id and api_token)):
        log.debug("Cloudflare Workers AI tailoring skipped (missing credentials or empty JD)")
        return resume

    current_headline = (resume.get("basics") or {}).get("headline", "")
    current_summary = (resume.get("summary") or {}).get("content", "")
    prompt = (
        "Tailor headline and summary_html for this JD without fabricating experience. "
        'Return ONLY valid JSON with keys "headline" and "summary_html".\n'
        f"Current headline: {current_headline}\n"
        f"JD:\n{jd[:1500]}"
    )

    try:
        messages = [{"role": "user", "content": prompt}]
        if base_url and openai_key:
            model = os.getenv("LLM_MODEL", "")
            if "cloudflare.com" in base_url and not model.startswith(("@cf/", "@hf/")):
                model = os.getenv("CLOUDFLARE_MODEL", "@cf/meta/llama-3.1-8b-instruct-fast")
            elif not model:
                model = "@cf/meta/llama-3.1-8b-instruct-fast"
            resp = httpx.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {openai_key}"},
                json={"model": model, "messages": messages},
                timeout=30.0,
            )
            resp.raise_for_status()
            raw_text = resp.json()["choices"][0]["message"]["content"].strip()
        else:
            model = os.getenv("CLOUDFLARE_MODEL", "@cf/meta/llama-3.1-8b-instruct")
            url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
            resp = httpx.post(
                url,
                headers={"Authorization": f"Bearer {api_token}"},
                json={"messages": messages},
                timeout=30.0,
            )
            resp.raise_for_status()
            payload = resp.json()
            raw_text = (payload.get("result") or {}).get("response", "").strip()
        if raw_text.startswith("```"):
            raw_text = raw_text.strip("`")
            if raw_text.startswith("json"):
                raw_text = raw_text[4:].strip()
        parsed = json.loads(raw_text)

        tailored = copy.deepcopy(resume)
        if isinstance(parsed.get("headline"), str) and parsed["headline"].strip():
            tailored.setdefault("basics", {})["headline"] = parsed["headline"].strip()
        if isinstance(parsed.get("summary_html"), str) and parsed["summary_html"].strip():
            tailored.setdefault("summary", {})["content"] = (
                parsed["summary_html"].strip() + current_summary
            )

        is_valid, errors, _ = validate_reactive_resume(tailored)
        if not is_valid:
            log.warning("Cloudflare-tailored resume failed validation, falling back: %s", errors)
            return resume
        return tailored
    except Exception as exc:
        log.warning("Cloudflare Workers AI tailoring failed, falling back to base resume: %s", exc)
        return resume


def tailor_resume(
    state: PipelineState,
    profile_store: ProfileStore | None = None,
) -> PipelineState:
    """Tailor resume JSON for the extracted job description and validate schema."""
    user = state.get("user")
    store = profile_store or LocalProfileStore(user=user)
    try:
        profile = store.get_profile()
    except FileNotFoundError:
        profile = {}

    tailored = state.get("tailored_resume")
    if not tailored:
        import json
        from pathlib import Path

        user_resume = get_user_paths(user)["resume_path"]
        candidates = (
            (
                user_resume,
                Path("Krushna-Vardhan-Reddy-Pakkiragari-Resume.json"),
                Path("Krushna-Vardhan-Reddy-Pakkiragari-Resume-companywise.json"),
            )
            if user
            else (
                Path("Krushna-Vardhan-Reddy-Pakkiragari-Resume.json"),
                Path("Krushna-Vardhan-Reddy-Pakkiragari-Resume-companywise.json"),
            )
        )
        for candidate in candidates:
            if candidate.exists():
                tailored = json.loads(candidate.read_text(encoding="utf-8"))
                break
        if not tailored:
            tailored = {
                "basics": {
                    "name": profile.get("name", ""),
                    "email": profile.get("email", ""),
                    "phone": profile.get("phone", ""),
                    "location": profile.get("location", ""),
                },
                "summary": {"content": profile.get("summary", "")},
                "sections": {},
            }

    jd = state.get("job_description") or ""
    base_ats_score = _compute_ats_score(tailored, jd)
    tailored = _tailor_with_cloudflare(tailored, jd)

    # Reorder existing skill groups so those matching the JD appear first (0 extra tokens)
    skills_items = (tailored.get("sections") or {}).get("skills", {}).get("items")
    if isinstance(skills_items, list) and jd.strip():
        jd_lower = jd.lower()
        skills_items.sort(
            key=lambda item: sum(
                1 for kw in ([item.get("name", "")] + (item.get("keywords") or []))
                if kw and kw.lower() in jd_lower
            ),
            reverse=True,
        )

    is_valid, errors, _ = validate_reactive_resume(tailored)
    if not is_valid:
        log.warning("Tailored resume failed schema validation: %s", errors)
        return {"tailored_resume": tailored, "base_ats_score": base_ats_score, "error": "; ".join(errors)}

    return {"tailored_resume": tailored, "base_ats_score": base_ats_score}


def _compute_ats_score(resume: dict[str, Any], jd: str) -> float:
    """Compute an ATS keyword overlap score between a resume dict and a job description."""
    jd_lower = (jd or "").lower()
    if not jd_lower or not resume:
        return 0.0

    resume_text = str(resume).lower()
    jd_words = {w for w in jd_lower.split() if len(w) > 3}
    if not jd_words:
        return 0.0

    matched = sum(1 for w in jd_words if w in resume_text)
    return round((matched / len(jd_words)) * 100, 2)


def score_ats(state: PipelineState) -> PipelineState:
    """Compute an ATS keyword overlap score between JD and tailored resume."""
    jd = state.get("job_description") or ""
    resume = state.get("tailored_resume") or {}
    return {"ats_score": _compute_ats_score(resume, jd)}


def hitl_approval(state: PipelineState) -> PipelineState:
    """Human-in-the-Loop (HITL) approval gate before exporting or applying."""
    from langgraph.types import interrupt

    decision = interrupt({
        "job": state.get("current_job"),
        "ats_score": state.get("ats_score", 0.0),
        "tailored_resume": state.get("tailored_resume"),
        "message": "Approve tailored resume for export/application?",
    })
    approved = bool(
        decision.get("approved", False) if isinstance(decision, dict) else decision
    )
    return {"approved": approved}


RESUME_TEMPLATES = ("two-column", "single-column", "executive", "minimal")


def _render_reactive_resume_html(resume: dict[str, Any], template: str = "two-column") -> str:
    """Render Reactive Resume JSON into a clean colorful HTML document."""
    import html as html_lib

    esc = lambda s: html_lib.escape(str(s or ""))
    basics = resume.get("basics") or {}
    sections = resume.get("sections") or {}

    name = esc(basics.get("name", "Candidate"))
    headline = esc(basics.get("headline", ""))
    contact_parts = [
        esc(basics.get("email")),
        esc(basics.get("phone")),
        esc(basics.get("location")),
        esc((basics.get("url") or {}).get("href") if isinstance(basics.get("url"), dict) else basics.get("url")),
    ]
    contact_html = " &bull; ".join(p for p in contact_parts if p)

    # Left column: Skills & Education
    skills_items = (sections.get("skills") or {}).get("items") or []
    skills_html = ""
    for item in skills_items:
        if not item.get("visible", True):
            continue
        kw = ", ".join(esc(k) for k in (item.get("keywords") or []))
        desc = esc(item.get("description"))
        skills_html += f'<div class="skill-group"><strong>{esc(item.get("name"))}</strong><div>{kw or desc}</div></div>'

    edu_items = (sections.get("education") or {}).get("items") or []
    edu_html = ""
    for item in edu_items:
        if not item.get("visible", True):
            continue
        edu_html += (
            f'<div class="entry"><strong>{esc(item.get("school") or item.get("institution"))}</strong>'
            f'<div class="meta">{esc(item.get("degree") or item.get("studyType"))} {esc(item.get("area"))}</div>'
            f'<div class="meta">{esc(item.get("period") or item.get("date"))}</div></div>'
        )

    # Right column: Summary, Experience, Projects
    summary_content = (resume.get("summary") or sections.get("summary") or {}).get("content", "")
    exp_items = (sections.get("experience") or {}).get("items") or []
    exp_html = ""
    for item in exp_items:
        if not item.get("visible", True):
            continue
        exp_html += (
            f'<div class="entry"><div class="entry-hdr"><strong>{esc(item.get("position"))}</strong>'
            f'<span>{esc(item.get("period") or item.get("date"))}</span></div>'
            f'<div class="meta">{esc(item.get("company"))} {esc(item.get("location"))}</div>'
            f'<div class="summary-text">{item.get("description") or item.get("summary") or ""}</div></div>'
        )

    proj_items = (sections.get("projects") or {}).get("items") or []
    proj_html = ""
    for item in proj_items:
        if not item.get("visible", True):
            continue
        proj_html += (
            f'<div class="entry"><div class="entry-hdr"><strong>{esc(item.get("name"))}</strong>'
            f'<span>{esc(item.get("period") or item.get("date"))}</span></div>'
            f'<div class="summary-text">{item.get("description") or item.get("summary") or ""}</div></div>'
        )

    if template in ("single-column", "executive", "minimal"):
        body_html = f"""  <div class="single-col">
    {"<h2>Summary</h2><div class='summary-text'>" + summary_content + "</div>" if summary_content else ""}
    {"<h2>Experience</h2>" + exp_html if exp_html else ""}
    {"<h2>Skills</h2>" + skills_html if skills_html else ""}
    {"<h2>Projects</h2>" + proj_html if proj_html else ""}
    {"<h2>Education</h2>" + edu_html if edu_html else ""}
  </div>
</body></html>"""
    else:
        body_html = f"""  <div class="grid">
    <div class="col-left">
      {"<h2>Skills</h2>" + skills_html if skills_html else ""}
      {"<h2>Experience</h2>" + exp_html if (exp_html and proj_html) else ""}
      {"<h2>Education</h2>" + edu_html if edu_html else ""}
    </div>
    <div class="col-right">
      {"<h2>Summary</h2><div class='summary-text'>" + summary_content + "</div>" if summary_content else ""}
      {"<h2>Experience</h2>" + exp_html if (exp_html and not proj_html) else ""}
      {"<h2>Projects</h2>" + proj_html if proj_html else ""}
    </div>
  </div>
</body></html>"""

    if template == "executive":
        theme_css = """
  .header { background: #1e293b; color: #f8fafc; padding: 18px 22px; border-bottom: 4px solid #d97706; margin-bottom: 14px; }
  .header h1 { margin: 0; font-size: 21pt; letter-spacing: 0.6px; }
  .header .headline { font-size: 10.5pt; color: #fcd34d; margin-top: 3px; }
  .header .contact { font-size: 8.5pt; color: #cbd5e1; margin-top: 6px; }
  h2 { font-size: 10.5pt; text-transform: uppercase; letter-spacing: 1px; color: #1e293b; border-bottom: 2px solid #d97706; padding-bottom: 3px; margin: 12px 0 6px; }
"""
    elif template == "minimal":
        theme_css = """
  .header { background: #ffffff; color: #0f172a; padding: 10px 14px; border-left: 4px solid #4f46e5; margin-bottom: 14px; }
  .header h1 { margin: 0; font-size: 20pt; letter-spacing: 0.3px; }
  .header .headline { font-size: 10.5pt; color: #4f46e5; margin-top: 2px; }
  .header .contact { font-size: 8.5pt; color: #64748b; margin-top: 6px; }
  h2 { font-size: 10pt; text-transform: uppercase; letter-spacing: 0.9px; color: #312e81; border-bottom: 1px solid #e2e8f0; padding-bottom: 3px; margin: 10px 0 6px; }
"""
    else:
        theme_css = """
  .header { background: linear-gradient(135deg, #1e3a8a, #0f766e); color: #fff; padding: 16px 20px; border-radius: 6px; margin-bottom: 14px; }
  .header h1 { margin: 0; font-size: 20pt; letter-spacing: 0.5px; }
  .header .headline { font-size: 10.5pt; opacity: 0.92; margin-top: 2px; }
  .header .contact { font-size: 8.5pt; opacity: 0.85; margin-top: 6px; }
  h2 { font-size: 10.5pt; text-transform: uppercase; letter-spacing: 0.8px; color: #1e3a8a; border-bottom: 1.5px solid #cbd5e1; padding-bottom: 3px; margin: 10px 0 6px; }
"""

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
  @page {{ size: letter; margin: 0.4in; }}
  body {{ font-family: 'Segoe UI', Arial, sans-serif; color: #1f2937; margin: 0; font-size: 9.5pt; line-height: 1.35; }}
{theme_css}
  .grid {{ display: flex; gap: 16px; }}
  .col-left {{ width: 32%; background: #f8fafc; padding: 12px; border-radius: 6px; border-left: 3px solid #0f766e; }}
  .col-right {{ width: 68%; padding-right: 12px; border-right: 3px solid #0f766e; border-radius: 6px; }}
  .skill-group {{ margin-bottom: 8px; font-size: 8.8pt; }}
  .entry {{ margin-bottom: 9px; }}
  .entry-hdr {{ display: flex; justify-content: space-between; }}
  .meta {{ color: #475569; font-size: 8.5pt; margin-bottom: 2px; }}
  .summary-text p {{ margin: 2px 0; }}
  .summary-text ul {{ margin: 2px 0 4px 16px; padding: 0; }}
  .single-col {{ display: flex; flex-direction: column; gap: 4px; }}
  .single-col .skill-group {{ display: flex; gap: 6px; margin-bottom: 4px; }}
</style></head><body>
  <div class="header"><h1>{name}</h1><div class="headline">{headline}</div><div class="contact">{contact_html}</div></div>
{body_html}"""


def export_or_apply(state: PipelineState) -> PipelineState:
    """Export tailored resume JSON and PDF when approved."""
    if not state.get("approved"):
        return {"export_result": {"status": "skipped", "reason": "not approved"}}

    import json
    import re
    from pathlib import Path

    from applypilot.config import TAILORED_DIR
    from applypilot.scoring.pdf import render_pdf

    user = state.get("user")
    job = state.get("current_job") or {}
    raw_title = job.get("title") or state.get("keywords") or "tailored-job"
    job_slug = re.sub(r"[^a-z0-9]+", "-", raw_title.lower()).strip("-") or "tailored-job"

    base_dir = (Path("profiles") / user / "tailored") if user else TAILORED_DIR
    output_dir = base_dir / job_slug
    output_dir.mkdir(parents=True, exist_ok=True)

    tailored_resume = state.get("tailored_resume") or {}
    json_path = output_dir / "resume.json"
    json_path.write_text(json.dumps(tailored_resume, indent=2), encoding="utf-8")

    try:
        resume_template = LocalProfileStore(user=user).get_profile().get("resume_template", "two-column")
    except FileNotFoundError:
        resume_template = "two-column"

    pdf_path = output_dir / "resume.pdf"
    html = _render_reactive_resume_html(tailored_resume, template=resume_template)
    render_pdf(html, str(pdf_path))

    job_url = job.get("url")
    export_result: dict[str, Any] = {
        "status": "exported",
        "job_url": job_url,
        "base_ats_score": state.get("base_ats_score", 0.0),
        "ats_score": state.get("ats_score", 0.0),
        "output_dir": str(output_dir),
        "resume_json": str(json_path),
        "resume_pdf": str(pdf_path),
    }

    if state.get("auto_apply") and job_url:
        import subprocess
        import sys

        cmd = [sys.executable, "-m", "applypilot.cli", "apply", "--url", str(job_url), "--dry-run"]
        export_result["dry_run_command"] = " ".join(cmd)
        proc = subprocess.run(cmd, check=False)
        export_result["apply_returncode"] = proc.returncode

    return {"export_result": export_result}


def build_pipeline_graph(checkpointer: Any = None):
    """Build and compile the ApplyPilot LangGraph StateGraph with HITL support."""
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph

    builder = StateGraph(PipelineState)
    builder.add_node("search_jobs", search_jobs)
    builder.add_node("extract_jd", extract_jd)
    builder.add_node("tailor_resume", tailor_resume)
    builder.add_node("score_ats", score_ats)
    builder.add_node("hitl_approval", hitl_approval)
    builder.add_node("export_or_apply", export_or_apply)

    builder.add_edge(START, "search_jobs")
    builder.add_edge("search_jobs", "extract_jd")
    builder.add_edge("extract_jd", "tailor_resume")
    builder.add_edge("tailor_resume", "score_ats")
    builder.add_edge("score_ats", "hitl_approval")
    builder.add_edge("hitl_approval", "export_or_apply")
    builder.add_edge("export_or_apply", END)

    return builder.compile(checkpointer=checkpointer or MemorySaver())


def _ensure_batch_columns(conn: Any) -> None:
    """Ensure `score`, `base_score`, and `status` columns exist on the `jobs` table."""
    import sqlite3

    for col_def in ("score REAL", "base_score REAL", "status TEXT"):
        try:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col_def}")
        except sqlite3.OperationalError:
            pass
    conn.commit()


def run_batch_draft(
    keywords: str,
    location: str = "",
    user: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Discover jobs and batch-draft tailored resumes + PDFs without interactive HITL."""
    from datetime import datetime, timezone

    from applypilot.database import get_connection, init_db

    db_path = get_user_paths(user)["db_path"]
    init_db(db_path)
    discover_searxng_jobs(keywords=keywords, location=location or None, db_path=db_path)

    conn = get_connection(db_path)
    _ensure_batch_columns(conn)

    rows = conn.execute(
        """
        SELECT rowid AS id, url, title, description, full_description
        FROM jobs
        WHERE (tailored_resume_path IS NULL OR tailored_resume_path = '')
          AND (status IS NULL OR status = '' OR status = 'pending')
        LIMIT ?
        """,
        (limit,),
    ).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        job = {
            "id": row["id"],
            "url": row["url"],
            "title": row["title"] or keywords,
            "description": row["full_description"] or row["description"] or "",
        }
        state: PipelineState = {
            "keywords": keywords,
            "location": location,
            "user": user,
            "current_job": job,
            "approved": True,
            "auto_apply": False,
        }
        try:
            state.update(extract_jd(state))
            state.update(tailor_resume(state))
            state.update(score_ats(state))
            state.update(export_or_apply(state))

            export_res = state.get("export_result") or {}
            resume_pdf = export_res.get("resume_pdf") or export_res.get("resume_json") or ""
            base_ats_score = float(state.get("base_ats_score", 0.0))
            ats_score = float(state.get("ats_score", 0.0))
            now = datetime.now(timezone.utc).isoformat()

            conn.execute(
                """
                UPDATE jobs
                SET tailored_resume_path = ?,
                    tailored_at = ?,
                    base_score = ?,
                    score = ?,
                    fit_score = ?,
                    status = 'drafted'
                WHERE url = ?
                """,
                (resume_pdf, now, base_ats_score, ats_score, int(round(ats_score)), job["url"]),
            )
            conn.commit()
            results.append(
                {
                    "id": job["id"],
                    "url": job["url"],
                    "title": job["title"],
                    "base_score": base_ats_score,
                    "score": ats_score,
                    "status": "drafted",
                    "tailored_resume_path": resume_pdf,
                }
            )
        except Exception as exc:
            log.exception("Batch draft failed for %s: %s", job["url"], exc)
            results.append(
                {
                    "id": job["id"],
                    "url": job["url"],
                    "title": job["title"],
                    "status": "error",
                    "error": str(exc),
                }
            )

    conn.close()
    return results
