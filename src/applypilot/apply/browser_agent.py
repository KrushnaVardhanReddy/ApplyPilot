"""Browser-Use auto-apply engine for ApplyPilot.

Provides an open-source, multi-model alternative to Claude Code CLI for browser automation.
Supports:
  - Local models (Gemma, Llama, Qwen via Ollama / llama.cpp / vLLM)
  - Google Gemini (Gemini 2.0 Flash)
  - OpenAI / Anthropic / Groq
"""

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any

from applypilot import config
from applypilot.apply import prompt as prompt_mod
from applypilot.database import get_connection

log = logging.getLogger(__name__)


def _get_browser_use_llm():
    """Build the LLM client instance for browser-use based on environment."""
    from browser_use import ChatGoogle, ChatOllama, ChatOpenAI

    gemini_key = os.environ.get("GEMINI_API_KEY", "")
    openai_key = os.environ.get("OPENAI_API_KEY", "")
    local_url = os.environ.get("LLM_URL", "")
    llm_base_url = os.environ.get("LLM_BASE_URL", "")
    model_override = os.environ.get("LLM_MODEL", "")

    # Local Ollama / OpenAI-compatible endpoint
    if local_url:
        host = local_url.rstrip("/")
        # If host ends with /v1, strip it for Ollama native or pass as ChatOpenAI
        if "localhost:11434" in host or "127.0.0.1:11434" in host:
            ollama_host = host.replace("/v1", "")
            return ChatOllama(
                model=model_override or "gemma2",
                host=ollama_host,
            )
        return ChatOpenAI(
            model=model_override or "local-model",
            base_url=host,
            api_key=os.environ.get("LLM_API_KEY", "not-needed"),
        )

    # Google Gemini
    if gemini_key:
        return ChatGoogle(
            model=model_override or "gemini-2.0-flash",
        )

    # OpenAI (or OpenAI-compatible via LLM_BASE_URL)
    if openai_key:
        model = model_override or "gpt-4o-mini"
        kwargs: dict[str, Any] = {
            "api_key": openai_key,
        }
        if llm_base_url:
            kwargs["base_url"] = llm_base_url.rstrip("/")
            if "cloudflare.com" in llm_base_url and not (
                model_override.startswith("@cf/") or model_override.startswith("@hf/")
            ):
                model = os.environ.get("CLOUDFLARE_MODEL", "@cf/meta/llama-3.1-8b-instruct-fast")
        return ChatOpenAI(
            model=model,
            **kwargs,
        )

    raise RuntimeError(
        "No LLM provider configured for browser-use. "
        "Set LLM_URL (e.g. http://localhost:11434/v1), GEMINI_API_KEY, or OPENAI_API_KEY."
    )


async def _run_browser_use_apply_async(
    job: dict,
    resume_pdf_path: Path,
    tailored_text: str = "",
    headless: bool = False,
    dry_run: bool = False,
) -> tuple[str, int]:
    """Execute application flow using browser-use Agent asynchronously."""
    from browser_use import Agent, BrowserProfile

    llm = _get_browser_use_llm()
    start_time = time.time()

    # Build detailed prompt instructions
    task_prompt = prompt_mod.build_prompt(
        job=job,
        tailored_resume=tailored_text,
        dry_run=dry_run,
    )

    profile = BrowserProfile(
        headless=headless,
        auto_download_pdfs=True,
    )

    # Provide resume PDF path so browser-use knows available local files for uploading
    file_paths = [str(resume_pdf_path.resolve())]

    agent = Agent(
        task=task_prompt,
        llm=llm,
        browser_profile=profile,
        available_file_paths=file_paths,
        use_vision=True,
        max_failures=5,
    )

    try:
        history = await agent.run()
        duration_ms = int((time.time() - start_time) * 1000)

        # Parse result from final message or history
        final_text = history.final_result() or ""
        log.info("Browser-use finished for %s. Result: %s", job.get("title"), final_text[:200])

        status = "applied" if not dry_run else "dry_run_success"
        if "RESULT:EXPIRED" in final_text:
            status = "expired"
        elif "RESULT:CAPTCHA" in final_text:
            status = "captcha"
        elif "RESULT:LOGIN_ISSUE" in final_text:
            status = "login_issue"
        elif "RESULT:FAILED" in final_text:
            status = "failed"

        return status, duration_ms

    except Exception as exc:
        duration_ms = int((time.time() - start_time) * 1000)
        log.error("Browser-use error during apply: %s", exc, exc_info=True)
        return f"failed:{exc}", duration_ms


def run_browser_use_apply(
    job: dict,
    resume_pdf_path: Path,
    tailored_text: str = "",
    headless: bool = False,
    dry_run: bool = False,
) -> tuple[str, int]:
    """Synchronous entry point for browser-use apply."""
    return asyncio.run(
        _run_browser_use_apply_async(
            job=job,
            resume_pdf_path=resume_pdf_path,
            tailored_text=tailored_text,
            headless=headless,
            dry_run=dry_run,
        )
    )
