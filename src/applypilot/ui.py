"""Lightweight HTMX tracking UI for ApplyPilot."""

from __future__ import annotations

import html
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote

from applypilot.config import PROFILES_DIR, LocalProfileStore, get_user_paths
from applypilot.database import get_connection, init_db
from applypilot.discovery.searxng import _extract_source, discover_searxng_jobs
from applypilot.graph import RESUME_TEMPLATES


def _list_users() -> list[str]:
    profiles_dir = Path("profiles") if Path("profiles").exists() else PROFILES_DIR
    if not profiles_dir.exists():
        return []
    return sorted(p.name for p in profiles_dir.iterdir() if p.is_dir())


def _ensure_ui_columns(conn: sqlite3.Connection) -> None:
    for col_def in ("score REAL", "base_score REAL", "status TEXT"):
        try:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col_def}")
        except sqlite3.OperationalError:
            pass
    conn.commit()


def _load_jobs(
    user: str | None,
    status_filter: str | None = None,
    search_query: str | None = None,
    source_filter: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    db_path = get_user_paths(user)["db_path"]
    init_db(db_path)
    conn = get_connection(db_path)
    _ensure_ui_columns(conn)
    rows = conn.execute(
        """
        SELECT rowid AS id, url, title, site, tailored_resume_path,
               discovered_at, tailored_at,
               base_score,
               COALESCE(score, fit_score) AS score,
               COALESCE(NULLIF(status, ''), NULLIF(apply_status, ''), 'pending') AS status
        FROM jobs
        ORDER BY (COALESCE(score, fit_score) IS NULL) ASC,
                 COALESCE(score, fit_score) DESC,
                 rowid DESC
        """
    ).fetchall()
    conn.close()

    all_jobs = []
    for r in rows:
        job = dict(r)
        raw_site = (job.get("site") or "").strip()
        if not raw_site or raw_site.lower() == "searxng":
            job["site"] = _extract_source(job.get("url") or "")
        else:
            job["site"] = raw_site
        all_jobs.append(job)

    counts = {"pending": 0, "drafted": 0, "applied": 0}
    for j in all_jobs:
        st = (j.get("status") or "pending").lower()
        if st in counts:
            counts[st] += 1

    filtered = all_jobs
    if status_filter and status_filter.lower() != "all":
        target = status_filter.lower()
        filtered = [j for j in filtered if (j.get("status") or "pending").lower() == target]
    if source_filter and source_filter.lower() != "all":
        target_src = source_filter.lower()
        filtered = [j for j in filtered if (j.get("site") or "").lower() == target_src]
    if search_query:
        q_lower = search_query.strip().lower()
        if q_lower:
            filtered = [j for j in filtered if q_lower in str(j.get("title") or "").lower()]

    return filtered, counts


def _get_job_pdf_path(job_id: int, user: str | None) -> Path | None:
    db_path = get_user_paths(user)["db_path"]
    if not Path(db_path).exists():
        return None
    conn = get_connection(db_path)
    row = conn.execute(
        "SELECT tailored_resume_path FROM jobs WHERE rowid = ?",
        (job_id,),
    ).fetchone()
    conn.close()
    if not row or not row["tailored_resume_path"]:
        return None
    pdf_path = Path(row["tailored_resume_path"])
    return pdf_path if pdf_path.is_file() else None


def _update_job_status(job_id: int, status: str, user: str | None) -> dict[str, Any] | None:
    db_path = get_user_paths(user)["db_path"]
    conn = get_connection(db_path)
    _ensure_ui_columns(conn)
    conn.execute(
        "UPDATE jobs SET status = ?, apply_status = ? WHERE rowid = ?",
        (status, status, job_id),
    )
    conn.commit()
    row = conn.execute(
        """
        SELECT rowid AS id, url, title, site, tailored_resume_path,
               discovered_at, tailored_at,
               base_score,
               COALESCE(score, fit_score) AS score,
               COALESCE(NULLIF(status, ''), NULLIF(apply_status, ''), 'pending') AS status
        FROM jobs
        WHERE rowid = ?
        """,
        (job_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def _apply_single_job(job_id: int, user: str | None) -> dict[str, Any] | None:
    db_path = get_user_paths(user)["db_path"]
    conn = get_connection(db_path)
    _ensure_ui_columns(conn)
    row = conn.execute("SELECT url FROM jobs WHERE rowid = ?", (job_id,)).fetchone()
    conn.close()
    if not row:
        return None
    url = row["url"]
    if url:
        subprocess.Popen(
            [sys.executable, "-m", "applypilot.cli", "apply", "--url", url, "--dry-run"]
        )
    return _update_job_status(job_id, "approved", user)


def _draft_single_job(job_id: int, user: str | None) -> dict[str, Any]:
    from applypilot.graph import export_or_apply, extract_jd, score_ats, tailor_resume

    db_path = get_user_paths(user)["db_path"]
    conn = get_connection(db_path)
    _ensure_ui_columns(conn)
    row = conn.execute(
        "SELECT url, title FROM jobs WHERE rowid = ?",
        (job_id,),
    ).fetchone()
    if not row:
        conn.close()
        return {}

    state: dict[str, Any] = {
        "user": user,
        "current_job": {"url": row["url"], "title": row["title"]},
        "approved": True,
        "auto_apply": False,
    }
    state.update(extract_jd(state))
    state.update(tailor_resume(state))
    state.update(score_ats(state))
    state.update(export_or_apply(state))

    export_result = state.get("export_result") or {}
    tailored_resume_path = export_result.get("resume_pdf") or ""
    base_score = state.get("base_ats_score")
    score = state.get("ats_score")

    conn.execute(
        """
        UPDATE jobs
        SET tailored_resume_path = ?,
            tailored_at = CURRENT_TIMESTAMP,
            base_score = ?,
            score = ?,
            fit_score = ?,
            status = 'drafted',
            apply_status = 'drafted'
        WHERE rowid = ?
        """,
        (tailored_resume_path, base_score, score, score, job_id),
    )
    conn.commit()
    updated = conn.execute(
        """
        SELECT rowid AS id, url, title, tailored_resume_path,
               discovered_at, tailored_at,
               base_score,
               COALESCE(score, fit_score) AS score,
               COALESCE(NULLIF(status, ''), NULLIF(apply_status, ''), 'pending') AS status
        FROM jobs
        WHERE rowid = ?
        """,
        (job_id,),
    ).fetchone()
    conn.close()
    return dict(updated) if updated else {}


def _short_date(val: Any) -> str:
    if not val:
        return "—"
    s = str(val).strip()
    return html.escape(s[:10] if len(s) >= 10 else s)


def _render_row(job: dict[str, Any], user: str | None) -> str:
    jid = job["id"]
    title = html.escape(str(job.get("title") or "Untitled"))
    url = html.escape(str(job.get("url") or "#"))
    raw_site = (job.get("site") or "").strip()
    if not raw_site or raw_site.lower() == "searxng":
        source_val = _extract_source(job.get("url") or "")
    else:
        source_val = raw_site
    source = html.escape(source_val)
    resume_path = job.get("tailored_resume_path") or ""
    user_q = f"?user={quote(user)}" if user else ""
    if resume_path:
        pdf_link = f'<a href="/jobs/{jid}/pdf{user_q}" target="_blank" rel="noopener" class="pdf-link">View PDF</a>'
        resume_cell = f'Yes {pdf_link}<br><small>{html.escape(str(resume_path))}</small>'
    else:
        resume_cell = "No"
    score = job.get("score")
    base_score = job.get("base_score")
    if score is not None and base_score is not None:
        diff = float(score) - float(base_score)
        sign = "+" if diff >= 0 else ""
        score_str = f"{float(score):.1f}%<br><small>Before: {float(base_score):.1f}% ({sign}{diff:.1f}%)</small>"
    elif score is not None:
        score_str = f"{float(score):.1f}%"
    else:
        score_str = "—"
    status = html.escape(str(job.get("status") or "pending"))
    discovered = _short_date(job.get("discovered_at"))
    tailored = _short_date(job.get("tailored_at"))
    if status == "pending" or not resume_path:
        primary_btn = f'<button hx-post="/jobs/{jid}/draft{user_q}" hx-target="closest tr" hx-swap="outerHTML" hx-disabled-elt="this">Draft</button>'
    else:
        primary_btn = f'<button hx-post="/jobs/{jid}/apply{user_q}" hx-target="closest tr" hx-swap="outerHTML" hx-disabled-elt="this" style="background:#2563eb;color:#fff;border-color:#2563eb;">Apply Now</button>'
    status_options = "".join(
        f'<option value="{opt}"{" selected" if status == opt else ""}>{opt.capitalize()}</option>'
        for opt in ("approved", "applied", "skipped", "pending")
    )
    return f"""
<tr id="job-row-{jid}">
  <td>#{jid}</td>
  <td><a href="{url}" target="_blank" rel="noopener">{title}</a></td>
  <td>{source}</td>
  <td>{resume_cell}</td>
  <td>{score_str}</td>
  <td><span class="badge">{status}</span></td>
  <td><small>Disc: {discovered}<br>Tail: {tailored}</small></td>
  <td class="actions">
    {primary_btn}
    <select name="status" hx-post="/jobs/{jid}/status{user_q}" hx-trigger="change" hx-target="#job-row-{jid}" hx-swap="outerHTML">
      {status_options}
    </select>
  </td>
</tr>"""


def _render_dashboard(
    user: str | None,
    status_filter: str | None = None,
    search_query: str | None = None,
    source_filter: str | None = None,
) -> str:
    users = _list_users()
    active_status = (status_filter or "all").lower()
    active_source = (source_filter or "all").lower()
    q_val = search_query or ""
    all_user_jobs, _ = _load_jobs(user)
    available_sources = sorted({j["site"] for j in all_user_jobs if j.get("site")})
    jobs, counts = _load_jobs(
        user,
        status_filter=active_status,
        search_query=q_val,
        source_filter=active_source,
    )
    user_q = f"?user={quote(user)}" if user else ""
    try:
        current_template = LocalProfileStore(user=user).get_profile().get("resume_template", "two-column")
    except FileNotFoundError:
        current_template = "two-column"
    template_options = "".join(
        f'<option value="{html.escape(t)}" {"selected" if t == current_template else ""}>{html.escape(t)}</option>'
        for t in RESUME_TEMPLATES
    )
    user_options = "".join(
        f'<option value="{html.escape(u)}" {"selected" if u == user else ""}>{html.escape(u)}</option>'
        for u in ([""] + users)
    )
    source_options = "".join(
        f'<option value="{html.escape(s)}" {"selected" if s.lower() == active_source else ""}>{html.escape(s)}</option>'
        for s in (["all"] + available_sources)
    )
    statuses = ["all", "pending", "drafted", "approved", "applied", "skipped"]
    pills_html = "".join(
        f'<button type="button" class="pill {"active" if s == active_status else ""}" '
        f'hx-get="/" hx-vals=\'{{"status":"{s}"}}\' '
        f'hx-include="[name=\'user\'], [name=\'q\'], [name=\'source\']" '
        f'hx-target="#tracker-content" hx-select="#tracker-content" hx-swap="outerHTML">'
        f'{s.capitalize()}</button>'
        for s in statuses
    )
    rows_html = "".join(_render_row(j, user) for j in jobs) or (
        '<tr><td colspan="8">No jobs found for this profile.</td></tr>'
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>ApplyPilot Tracker</title>
  <script src="https://unpkg.com/htmx.org@1.9.12"></script>
  <style>
    body {{ font-family: system-ui, sans-serif; margin: 2rem; background: #f8fafc; color: #0f172a; }}
    header {{ display: flex; justify-content: space-between; align-items: center; gap: 1rem; flex-wrap: wrap; margin-bottom: 1.5rem; }}
    .header-actions {{ display: flex; align-items: center; gap: 0.75rem; flex-wrap: wrap; }}
    .fetch-form {{ display: flex; align-items: center; gap: 0.4rem; }}
    .fetch-form input {{ padding: 0.35rem 0.6rem; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 0.85rem; }}
    .fetch-form button {{ padding: 0.35rem 0.75rem; border: 1px solid #0f172a; border-radius: 6px; background: #0f172a; color: #fff; cursor: pointer; font-size: 0.85rem; }}
    .cards {{ display: flex; gap: 1rem; margin-bottom: 1.5rem; }}
    .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 0.75rem 1.25rem; }}
    .controls {{ display: flex; justify-content: space-between; align-items: center; gap: 1rem; margin-bottom: 1rem; flex-wrap: wrap; }}
    .pills {{ display: flex; gap: 0.4rem; flex-wrap: wrap; }}
    .pill {{ padding: 0.35rem 0.75rem; border: 1px solid #cbd5e1; border-radius: 999px; background: #fff; cursor: pointer; font-size: 0.85rem; }}
    .pill.active {{ background: #0f172a; color: #fff; border-color: #0f172a; }}
    .search-input {{ padding: 0.4rem 0.75rem; border: 1px solid #cbd5e1; border-radius: 6px; min-width: 240px; font-size: 0.9rem; }}
    table {{ width: 100%; border-collapse: collapse; background: #fff; border: 1px solid #e2e8f0; }}
    th, td {{ padding: 0.65rem 0.75rem; border-bottom: 1px solid #e2e8f0; text-align: left; font-size: 0.9rem; }}
    th {{ background: #f1f5f9; }}
    th.sortable {{ cursor: pointer; user-select: none; white-space: nowrap; }}
    th.sortable:hover {{ background: #e2e8f0; }}
    .sort-ind {{ font-size: 0.75rem; color: #64748b; margin-left: 0.25rem; }}
    tr.filter-row th {{ padding: 0.35rem 0.5rem; background: #f8fafc; }}
    .col-filter {{ width: 100%; box-sizing: border-box; padding: 0.25rem 0.4rem; border: 1px solid #cbd5e1; border-radius: 4px; font-size: 0.8rem; background: #fff; }}
    .badge {{ padding: 0.15rem 0.5rem; border-radius: 999px; background: #e2e8f0; font-size: 0.8rem; }}
    .pdf-link {{ margin-left: 0.4rem; font-size: 0.8rem; color: #2563eb; text-decoration: none; font-weight: 500; }}
    .pdf-link:hover {{ text-decoration: underline; }}
    .actions button {{ margin-right: 0.25rem; padding: 0.25rem 0.5rem; cursor: pointer; }}
  </style>
</head>
<body>
  <header>
    <h1>ApplyPilot Job Tracker</h1>
    <div class="header-actions">
      <form class="fetch-form" method="post" action="/fetch{user_q}">
        <input type="text" name="keywords" placeholder="Keywords (e.g. python)" required>
        <input type="text" name="location" placeholder="Location (optional)">
        <button type="submit">Fetch Jobs</button>
      </form>
      <form method="get" action="/">
        <label for="user-select">Profile:</label>
        <select id="user-select" name="user" onchange="this.form.submit()">
          {user_options}
        </select>
      </form>
      <form method="post" action="/profile/template{user_q}">
        <label for="template-select">Template:</label>
        <select id="template-select" name="resume_template" onchange="this.form.submit()">
          {template_options}
        </select>
      </form>
    </div>
  </header>
  <div class="cards">
    <div class="card"><strong>Pending:</strong> {counts['pending']}</div>
    <div class="card"><strong>Drafted:</strong> {counts['drafted']}</div>
    <div class="card"><strong>Applied:</strong> {counts['applied']}</div>
  </div>
  <div id="tracker-content">
    <div class="controls">
      <div class="pills">
        {pills_html}
      </div>
      <input type="hidden" name="status" value="{html.escape(active_status)}">
      <select name="source"
              hx-get="/"
              hx-include="[name='user'], [name='status'], [name='q']"
              hx-target="#tracker-content" hx-select="#tracker-content" hx-swap="outerHTML">
        {source_options}
      </select>
      <input class="search-input" type="search" name="q" value="{html.escape(q_val)}"
             placeholder="Search job title..."
             hx-get="/" hx-trigger="keyup changed delay:300ms, search"
             hx-include="[name='user'], [name='status'], [name='source']"
             hx-target="#jobs-tbody" hx-select="#jobs-tbody" hx-swap="outerHTML">
    </div>
    <table id="jobs-table">
      <thead>
        <tr>
          <th class="sortable" data-col="0" data-type="num">Job ID<span class="sort-ind">↕</span></th>
          <th class="sortable" data-col="1" data-type="text">Job Title &amp; Link<span class="sort-ind">↕</span></th>
          <th class="sortable" data-col="2" data-type="text">Source<span class="sort-ind">↕</span></th>
          <th class="sortable" data-col="3" data-type="text">Resume Prepared<span class="sort-ind">↕</span></th>
          <th class="sortable" data-col="4" data-type="num">ATS Score<span class="sort-ind">↕</span></th>
          <th class="sortable" data-col="5" data-type="text">Applied / Status<span class="sort-ind">↕</span></th>
          <th class="sortable" data-col="6" data-type="text">Dates<span class="sort-ind">↕</span></th>
          <th>Actions</th>
        </tr>
        <tr class="filter-row">
          <th></th>
          <th><input type="text" class="col-filter" data-col="1" placeholder="Filter title..."></th>
          <th><select class="col-filter" data-col="2"><option value="">All</option></select></th>
          <th><select class="col-filter" data-col="3"><option value="">All</option></select></th>
          <th></th>
          <th><select class="col-filter" data-col="5"><option value="">All</option></select></th>
          <th></th>
          <th></th>
        </tr>
      </thead>
      <tbody id="jobs-tbody">
        {rows_html}
      </tbody>
    </table>
  </div>
  <script>
    (function() {{
      const sortState = {{ col: null, dir: 'asc' }};

      function cellText(row, col) {{
        const cell = row.children[col];
        return cell ? cell.textContent.trim() : '';
      }}

      function parseNum(val) {{
        const cleaned = val.replace(/[^0-9.-]/g, '');
        const n = parseFloat(cleaned);
        return Number.isNaN(n) ? -Infinity : n;
      }}

      function populateSelectFilters() {{
        const tbody = document.getElementById('jobs-tbody');
        if (!tbody) return;
        const rows = Array.from(tbody.querySelectorAll('tr'));
        document.querySelectorAll('select.col-filter').forEach(sel => {{
          const col = parseInt(sel.dataset.col, 10);
          const prev = sel.value;
          const values = new Set();
          rows.forEach(r => {{
            if (r.children.length <= col) return;
            const v = cellText(r, col);
            if (v) values.add(v);
          }});
          sel.innerHTML = '<option value="">All</option>';
          Array.from(values).sort((a, b) => a.localeCompare(b)).forEach(v => {{
            const opt = document.createElement('option');
            opt.value = v;
            opt.textContent = v;
            sel.appendChild(opt);
          }});
          if (prev && values.has(prev)) sel.value = prev;
        }});
      }}

      function applyFilters() {{
        const tbody = document.getElementById('jobs-tbody');
        if (!tbody) return;
        const filters = Array.from(document.querySelectorAll('.col-filter')).map(el => ({{
          col: parseInt(el.dataset.col, 10),
          val: el.value.trim().toLowerCase(),
          exact: el.tagName === 'SELECT'
        }}));
        tbody.querySelectorAll('tr').forEach(row => {{
          if (row.children.length <= 1) return;
          const visible = filters.every(f => {{
            if (!f.val) return true;
            const txt = cellText(row, f.col).toLowerCase();
            return f.exact ? txt === f.val : txt.includes(f.val);
          }});
          row.style.display = visible ? '' : 'none';
        }});
      }}

      function applySort() {{
        if (sortState.col === null) return;
        const tbody = document.getElementById('jobs-tbody');
        if (!tbody) return;
        const th = document.querySelector(`th.sortable[data-col="${{sortState.col}}"]`);
        const isNum = th && th.dataset.type === 'num';
        const rows = Array.from(tbody.querySelectorAll('tr'));
        rows.sort((a, b) => {{
          const av = cellText(a, sortState.col);
          const bv = cellText(b, sortState.col);
          let cmp = 0;
          if (isNum) {{
            cmp = parseNum(av) - parseNum(bv);
          }} else {{
            cmp = av.localeCompare(bv, undefined, {{ sensitivity: 'base' }});
          }}
          return sortState.dir === 'asc' ? cmp : -cmp;
        }});
        rows.forEach(r => tbody.appendChild(r));
        document.querySelectorAll('th.sortable .sort-ind').forEach(ind => {{
          ind.textContent = '↕';
        }});
        if (th) {{
          const ind = th.querySelector('.sort-ind');
          if (ind) ind.textContent = sortState.dir === 'asc' ? '▲' : '▼';
        }}
      }}

      document.addEventListener('click', e => {{
        const th = e.target.closest('th.sortable');
        if (!th) return;
        const col = parseInt(th.dataset.col, 10);
        if (sortState.col === col) {{
          sortState.dir = sortState.dir === 'asc' ? 'desc' : 'asc';
        }} else {{
          sortState.col = col;
          sortState.dir = 'asc';
        }}
        applySort();
      }});

      document.addEventListener('input', e => {{
        if (e.target.matches('.col-filter')) applyFilters();
      }});
      document.addEventListener('change', e => {{
        if (e.target.matches('.col-filter')) applyFilters();
      }});

      document.addEventListener('htmx:afterSwap', () => {{
        populateSelectFilters();
        applyFilters();
        applySort();
      }});

      populateSelectFilters();
    }})();
  </script>
</body>
</html>"""


def run_ui(user: str | None = None, host: str = "127.0.0.1", port: int = 8090) -> None:
    """Start the HTMX tracking UI using FastAPI+Uvicorn, or stdlib http.server fallback."""
    try:
        import uvicorn
        from fastapi import FastAPI, Form, HTTPException, Query
        from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

        app = FastAPI(title="ApplyPilot Tracker")

        @app.get("/", response_class=HTMLResponse)
        def index(
            selected_user: str | None = Query(default=user, alias="user"),
            status: str | None = Query(default=None),
            q: str | None = Query(default=None),
            source: str | None = Query(default=None),
        ) -> str:
            return _render_dashboard(
                selected_user or None,
                status_filter=status,
                search_query=q,
                source_filter=source,
            )

        @app.get("/jobs/{job_id}/pdf")
        def get_pdf(
            job_id: int,
            selected_user: str | None = Query(default=user, alias="user"),
        ) -> FileResponse:
            pdf_path = _get_job_pdf_path(job_id, selected_user or None)
            if not pdf_path:
                raise HTTPException(status_code=404, detail="PDF not found")
            return FileResponse(pdf_path, media_type="application/pdf", filename=pdf_path.name)

        @app.post("/jobs/{job_id}/status", response_class=HTMLResponse)
        def update_status(
            job_id: int,
            status: str = Form(...),
            selected_user: str | None = Query(default=user, alias="user"),
        ) -> str:
            job = _update_job_status(job_id, status, selected_user or None)
            if not job:
                return f'<tr id="job-row-{job_id}"><td colspan="7">Job not found</td></tr>'
            return _render_row(job, selected_user or None)

        @app.post("/jobs/{job_id}/draft", response_class=HTMLResponse)
        def draft_job(
            job_id: int,
            selected_user: str | None = Query(default=user, alias="user"),
        ) -> str:
            job = _draft_single_job(job_id, selected_user or None)
            if not job:
                return f'<tr id="job-row-{job_id}"><td colspan="7">Job not found</td></tr>'
            return _render_row(job, selected_user or None)

        @app.post("/jobs/{job_id}/apply", response_class=HTMLResponse)
        def apply_job(
            job_id: int,
            selected_user: str | None = Query(default=user, alias="user"),
        ) -> str:
            job = _apply_single_job(job_id, selected_user or None)
            if not job:
                return f'<tr id="job-row-{job_id}"><td colspan="7">Job not found</td></tr>'
            return _render_row(job, selected_user or None)

        @app.post("/profile/template")
        def update_template(
            resume_template: str = Form(...),
            selected_user: str | None = Query(default=user, alias="user"),
        ) -> RedirectResponse:
            active_user = selected_user or None
            if resume_template in RESUME_TEMPLATES:
                store = LocalProfileStore(user=active_user)
                profile = store.get_profile()
                profile["resume_template"] = resume_template
                store.save_profile(profile)
            target = f"/?user={quote(active_user)}" if active_user else "/"
            return RedirectResponse(url=target, status_code=303)

        @app.post("/fetch")
        def fetch_jobs(
            keywords: str = Form(...),
            location: str = Form(default=""),
            selected_user: str | None = Query(default=user, alias="user"),
        ) -> RedirectResponse:
            active_user = selected_user or None
            discover_searxng_jobs(
                keywords=keywords,
                location=location.strip() or None,
                db_path=get_user_paths(active_user)["db_path"],
            )
            target = f"/?user={quote(active_user)}" if active_user else "/"
            return RedirectResponse(url=target, status_code=303)

        uvicorn.run(
            "applypilot.ui:create_app",
            factory=True,
            host=host,
            port=port,
            reload=True,
            reload_dirs=["src"],
        )
    except ImportError:
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from urllib.parse import urlparse

        default_user = user

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                selected = (qs.get("user") or [default_user or ""])[0] or None
                parts = [p for p in parsed.path.split("/") if p]
                if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "pdf":
                    pdf_path = _get_job_pdf_path(int(parts[1]), selected)
                    if not pdf_path:
                        self.send_response(404)
                        self.end_headers()
                        return
                    data = pdf_path.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/pdf")
                    self.send_header("Content-Disposition", f'inline; filename="{pdf_path.name}"')
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

                status_filter = (qs.get("status") or [""])[0] or None
                search_query = (qs.get("q") or [""])[0] or None
                source_filter = (qs.get("source") or [""])[0] or None
                body = _render_dashboard(
                    selected,
                    status_filter=status_filter,
                    search_query=search_query,
                    source_filter=source_filter,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                parts = [p for p in parsed.path.split("/") if p]
                if len(parts) == 2 and parts[0] == "profile" and parts[1] == "template":
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length).decode("utf-8")
                    form = parse_qs(raw)
                    resume_template = (form.get("resume_template") or [""])[0].strip()
                    qs = parse_qs(parsed.query)
                    selected = (qs.get("user") or [default_user or ""])[0] or None
                    if resume_template in RESUME_TEMPLATES:
                        store = LocalProfileStore(user=selected)
                        profile = store.get_profile()
                        profile["resume_template"] = resume_template
                        store.save_profile(profile)
                    target = f"/?user={quote(selected)}" if selected else "/"
                    self.send_response(303)
                    self.send_header("Location", target)
                    self.end_headers()
                    return
                if len(parts) == 1 and parts[0] == "fetch":
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length).decode("utf-8")
                    form = parse_qs(raw)
                    keywords = (form.get("keywords") or [""])[0].strip()
                    location = (form.get("location") or [""])[0].strip() or None
                    qs = parse_qs(parsed.query)
                    selected = (qs.get("user") or [default_user or ""])[0] or None
                    if keywords:
                        discover_searxng_jobs(
                            keywords=keywords,
                            location=location,
                            db_path=get_user_paths(selected)["db_path"],
                        )
                    target = f"/?user={quote(selected)}" if selected else "/"
                    self.send_response(303)
                    self.send_header("Location", target)
                    self.end_headers()
                    return
                if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "status":
                    job_id = int(parts[1])
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length).decode("utf-8")
                    form = parse_qs(raw)
                    status = (form.get("status") or ["pending"])[0]
                    qs = parse_qs(parsed.query)
                    selected = (qs.get("user") or [default_user or ""])[0] or None
                    job = _update_job_status(job_id, status, selected)
                    html_out = (
                        _render_row(job, selected)
                        if job
                        else f'<tr id="job-row-{job_id}"><td colspan="7">Job not found</td></tr>'
                    )
                    body = html_out.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "draft":
                    job_id = int(parts[1])
                    qs = parse_qs(parsed.query)
                    selected = (qs.get("user") or [default_user or ""])[0] or None
                    job = _draft_single_job(job_id, selected)
                    html_out = (
                        _render_row(job, selected)
                        if job
                        else f'<tr id="job-row-{job_id}"><td colspan="7">Job not found</td></tr>'
                    )
                    body = html_out.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "apply":
                    job_id = int(parts[1])
                    qs = parse_qs(parsed.query)
                    selected = (qs.get("user") or [default_user or ""])[0] or None
                    job = _apply_single_job(job_id, selected)
                    html_out = (
                        _render_row(job, selected)
                        if job
                        else f'<tr id="job-row-{job_id}"><td colspan="7">Job not found</td></tr>'
                    )
                    body = html_out.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        HTTPServer((host, port), Handler).serve_forever()
