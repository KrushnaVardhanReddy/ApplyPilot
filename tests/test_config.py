from __future__ import annotations

from pathlib import Path

import pytest

from applypilot.config import (
    DB_PATH,
    PROFILE_PATH,
    RESUME_PATH,
    SEARXNG_ATS_SITES,
    LocalProfileStore,
    get_user_paths,
)


def test_searxng_ats_sites_defaults():
    assert isinstance(SEARXNG_ATS_SITES, tuple)
    assert len(SEARXNG_ATS_SITES) > 0
    assert "site:greenhouse.io" in SEARXNG_ATS_SITES
    assert "site:lever.co" in SEARXNG_ATS_SITES


def test_get_user_paths_default(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("APPLYPILOT_USER", raising=False)
    paths = get_user_paths(None)
    assert paths["profile_path"] == PROFILE_PATH
    assert paths["resume_path"] == RESUME_PATH
    assert paths["db_path"] == DB_PATH


def test_get_user_paths_with_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    paths = get_user_paths("alice")
    expected_dir = Path("profiles") / "alice"
    assert paths["profile_path"] == expected_dir / "profile.json"
    assert paths["resume_path"] == expected_dir / "resume.json"
    assert paths["db_path"] == expected_dir / "jobs.db"
    assert expected_dir.is_dir()


def test_local_profile_store_save_and_get(tmp_path: Path):
    profile_path = tmp_path / "nested" / "profile.json"
    store = LocalProfileStore(profile_path=profile_path, env_path=tmp_path / ".env")

    with pytest.raises(FileNotFoundError):
        store.get_profile()

    data = {"name": "Alice", "email": "alice@example.com"}
    store.save_profile(data)
    assert store.get_profile() == data


def test_local_profile_store_get_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        '# comment\nAPI_KEY="secret-from-env"\nOTHER=\'val\'\n',
        encoding="utf-8",
    )
    store = LocalProfileStore(profile_path=tmp_path / "profile.json", env_path=env_file)

    monkeypatch.delenv("API_KEY", raising=False)
    assert store.get_secret("API_KEY") == "secret-from-env"
    assert store.get_secret("OTHER") == "val"
    assert store.get_secret("MISSING", default="fallback") == "fallback"

    monkeypatch.setenv("API_KEY", "override-val")
    assert store.get_secret("API_KEY") == "override-val"
