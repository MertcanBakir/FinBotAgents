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
