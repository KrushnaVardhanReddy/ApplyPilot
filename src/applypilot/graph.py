"""LangGraph + Human-in-the-Loop (HITL) job application pipeline."""

import logging
from typing import Any, TypedDict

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
    ats_score: float
    approved: bool
    export_result: dict[str, Any]
    error: str | None


def search_jobs(state: PipelineState) -> PipelineState:
    """Discover jobs via SearXNG and deduplicate against SQLite."""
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
    job = state.get("current_job") or {}
    url = job.get("url", "")
    jd = job.get("description") or ""

    if url:
        crawled = extract_with_crawl4ai(url)
        if crawled:
            jd = crawled

    return {"job_description": jd}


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

    is_valid, errors, _ = validate_reactive_resume(tailored)
    if not is_valid:
        log.warning("Tailored resume failed schema validation: %s", errors)
        return {"tailored_resume": tailored, "error": "; ".join(errors)}

    return {"tailored_resume": tailored}


def score_ats(state: PipelineState) -> PipelineState:
    """Compute an ATS keyword overlap score between JD and tailored resume."""
    jd = (state.get("job_description") or "").lower()
    resume = state.get("tailored_resume") or {}
    if not jd or not resume:
        return {"ats_score": 0.0}

    resume_text = str(resume).lower()
    jd_words = {w for w in jd.split() if len(w) > 3}
    if not jd_words:
        return {"ats_score": 0.0}

    matched = sum(1 for w in jd_words if w in resume_text)
    score = round((matched / len(jd_words)) * 100, 2)
    return {"ats_score": score}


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


def export_or_apply(state: PipelineState) -> PipelineState:
    """Export tailored resume or trigger application if approved."""
    if not state.get("approved"):
        return {"export_result": {"status": "skipped", "reason": "not approved"}}

    return {
        "export_result": {
            "status": "ready",
            "job_url": (state.get("current_job") or {}).get("url"),
            "ats_score": state.get("ats_score", 0.0),
        }
    }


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
