import json
import sys
from pathlib import Path

import pytest


@pytest.fixture
def sync(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "deploy" / "personal"))
    monkeypatch.delitem(sys.modules, "sync_data_providers", raising=False)
    import sync_data_providers
    return sync_data_providers


def test_probe_does_not_depend_on_the_old_host_helper(sync):
    assert "from finbotagents.service.backend.runtime" in sync.PROBE
    assert "from tradingagents.service.backend" not in sync.PROBE
    assert "reserved" in sync.PROBE and "running" in sync.PROBE


def test_worker_must_expose_configured_optional_provider(sync, monkeypatch):
    config = {"services": {"worker": {"environment": dict.fromkeys(sync.NAMES)}}}
    monkeypatch.setattr(sync, "run", lambda *args, **kwargs: json.dumps(config))
    with pytest.raises(ValueError, match="missing from Compose"):
        sync.check_worker_configuration({"TIINGO_API_KEY": "test"})
    config["services"]["worker"]["environment"]["TIINGO_API_KEY"] = ""
    sync.check_worker_configuration({"TIINGO_API_KEY": "test"})
    config["services"]["api"] = {"environment": {"TIINGO_API_KEY": ""}}
    with pytest.raises(ValueError, match="outside the worker"):
        sync.check_worker_configuration({"TIINGO_API_KEY": "test"})


def test_update_environment_preserves_unrelated_values_and_quotes_keys(sync):
    previous = "OTHER=keep\nFRED_API_KEY=old\nTIINGO_API_KEY=old\n"
    result = sync.updated_env(previous, {"FRED_API_KEY": "new", "TIINGO_API_KEY": "o'hare"})
    assert result == "OTHER=keep\nFRED_API_KEY='new'\nTIINGO_API_KEY='o\\'hare'\n"


@pytest.mark.parametrize("bad", ["", "line\nbreak", "null\x00byte", 42])
def test_update_environment_rejects_invalid_values(sync, bad):
    with pytest.raises(ValueError, match="Invalid provider configuration"):
        sync.updated_env("OTHER=keep\n", {"FRED_API_KEY": bad})


def test_sync_defers_while_analysis_is_running(sync, monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("OTHER=keep\n")
    env.chmod(0o600)
    monkeypatch.setattr(sync, "ENV_PATH", env)
    monkeypatch.setattr(sync, "read_provider_settings", lambda: {"FRED_API_KEY": "new"})
    monkeypatch.setattr(sync, "check_worker_configuration", lambda values: None)
    monkeypatch.setattr(sync, "run", lambda *args, **kwargs: json.dumps({"ok": True, "active_jobs": 1}))
    assert sync.sync() == "Provider sync deferred while analyses are active"
    assert env.read_text() == "OTHER=keep\n"


def test_sync_rejects_failed_backend_preflight(sync, monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("OTHER=keep\n")
    env.chmod(0o600)
    monkeypatch.setattr(sync, "ENV_PATH", env)
    monkeypatch.setattr(sync, "read_provider_settings", lambda: {"FRED_API_KEY": "new"})
    monkeypatch.setattr(sync, "check_worker_configuration", lambda values: None)
    monkeypatch.setattr(sync, "run", lambda *args, **kwargs: json.dumps({"ok": False}))
    with pytest.raises(ValueError, match="Backend preflight failed"):
        sync.sync()
    assert env.read_text() == "OTHER=keep\n"
