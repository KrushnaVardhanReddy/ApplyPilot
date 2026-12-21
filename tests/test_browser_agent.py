"""Tests for _get_browser_use_llm in applypilot.apply.browser_agent."""

import sys
from types import ModuleType
from unittest.mock import MagicMock

from applypilot.apply.browser_agent import _get_browser_use_llm


def _install_fake_browser_use(monkeypatch):
    """Install a fake browser_use module in sys.modules and return its mocks."""
    fake_mod = ModuleType("browser_use")
    fake_mod.ChatGoogle = MagicMock()
    fake_mod.ChatOllama = MagicMock()
    fake_mod.ChatOpenAI = MagicMock()
    monkeypatch.setitem(sys.modules, "browser_use", fake_mod)
    return fake_mod


def test_openai_with_llm_base_url(monkeypatch):
    fake_bu = _install_fake_browser_use(monkeypatch)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_BASE_URL", "https://custom.example.com/v1/")

    _get_browser_use_llm()

    fake_bu.ChatOpenAI.assert_called_once_with(
        model="gpt-4o-mini",
        api_key="sk-test",
        base_url="https://custom.example.com/v1",
    )


def test_openai_with_cloudflare_fallback_default(monkeypatch):
    fake_bu = _install_fake_browser_use(monkeypatch)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_URL", raising=False)
    monkeypatch.delenv("CLOUDFLARE_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "cf-token")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.cloudflare.com/client/v4/accounts/abc/ai/v1/")
    monkeypatch.setenv("LLM_MODEL", "gpt-4o-mini")

    _get_browser_use_llm()

    fake_bu.ChatOpenAI.assert_called_once_with(
        model="@cf/meta/llama-3.1-8b-instruct-fast",
        api_key="cf-token",
        base_url="https://api.cloudflare.com/client/v4/accounts/abc/ai/v1",
    )


def test_openai_with_cloudflare_custom_env_and_cf_prefix(monkeypatch):
    fake_bu = _install_fake_browser_use(monkeypatch)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_URL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "cf-token")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.cloudflare.com/client/v4/accounts/abc/ai/v1")
    monkeypatch.setenv("LLM_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast")

    _get_browser_use_llm()

    fake_bu.ChatOpenAI.assert_called_once_with(
        model="@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        api_key="cf-token",
        base_url="https://api.cloudflare.com/client/v4/accounts/abc/ai/v1",
    )


def test_openai_without_llm_base_url(monkeypatch):
    fake_bu = _install_fake_browser_use(monkeypatch)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_URL", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    _get_browser_use_llm()

    fake_bu.ChatOpenAI.assert_called_once_with(
        model="gpt-4o-mini",
        api_key="sk-test",
    )
