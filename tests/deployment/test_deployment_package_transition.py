import json
import os
import shutil
import subprocess
import sys
import types
from contextlib import contextmanager

import pytest

from deploy.personal import deploy_host as host
from tests.support.paths import PROJECT_ROOT

OLD = "tradingagents.service.backend.runtime"
NEW = "finbotagents.service.backend.runtime"


def test_compose_accepts_only_finbotagents_runtime():
    original = (f"api: {NEW}:application\nworker: {NEW}\n"
                "other: unchanged\n")
    assert host.transition_compose(original) == original
    with pytest.raises(host.DeploymentError):
        host.transition_compose(original.replace(NEW, OLD))


@pytest.mark.parametrize("text", ["nothing", OLD, OLD * 4, NEW + OLD * 3])
def test_compose_transition_rejects_unexpected_layout(text):
    with pytest.raises(host.DeploymentError):
        host.transition_compose(text)


def test_compose_validation_checks_only_the_two_expected_entrypoints():
    config = {"services": {
        "api": {"entrypoint": ["uvicorn", NEW + ":application", "--factory"], "environment": {"TEST": "v"}},
        "worker": {"entrypoint": ["python", "-m", NEW], "command": ["serve-worker"]},
        "edge": {"image": "caddy:2"},
    }}
    expected = host.expected_compose_transition(config)
    assert expected["services"]["api"]["entrypoint"][1] == NEW + ":application"
    assert expected["services"]["worker"]["entrypoint"][-1] == NEW
    assert expected["services"]["edge"] == config["services"]["edge"]
    assert config["services"]["api"]["entrypoint"][1] == NEW + ":application"


@pytest.mark.parametrize("entrypoint", [None, ["python", "-m", "unexpected"], [OLD, OLD]])
def test_compose_validation_rejects_unexpected_service_entrypoint(entrypoint):
    config = {"services": {"api": {"entrypoint": entrypoint}, "worker": {}}}
    with pytest.raises(host.DeploymentError, match="Compose"):
        host.expected_compose_transition(config)


@pytest.mark.parametrize("legacy", [False, True])
def test_real_compose_transition_preserves_other_settings(tmp_path, legacy):
    docker = shutil.which("docker")
    if not docker or subprocess.run([docker, "compose", "version"], capture_output=True).returncode:
        pytest.skip("Docker Compose is not available")
    source = PROJECT_ROOT / "compose.personal.yml"
    original = source.read_text()
    if legacy:
        original = original.replace("      LUCRARI_HOST_PROC_DIR:", "      LUCRARI_DISPATCHER: database\n      LUCRARI_HOST_PROC_DIR:")
        original = original.replace("  edge:", """  maintenance:
    <<: *backend
    entrypoint: [python, -m, finbotagents.service.backend.runtime]
    command: [maintain]
    volumes:
      - ${LUCRARI_PRIVATE_DIR}/settings.json:/run/private/settings.json:ro
  edge:""")
    assert host.transition_compose(original) == source.read_text()
    compose = tmp_path / "compose.yml"
    env_file = tmp_path / "env"
    env_file.write_text("LUCRARI_IMAGE=example.invalid/finbot:test\n"
                        "LUCRARI_PRIVATE_DIR=/tmp/finbot-test-private\nLUCRARI_DOMAIN=example.invalid\n")
    command = [docker, "compose", "--project-name", "finbot-compose-test", "--env-file", str(env_file),
               "-f", str(compose), "config", "--format", "json"]
    env = {key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ}
    compose.write_text(original)
    before = json.loads(subprocess.check_output(command, env=env, text=True))
    expected = host.expected_compose_transition(before)
    compose.write_text(host.transition_compose(original))
    after = json.loads(subprocess.check_output(command, env=env, text=True))
    assert after == expected


@pytest.mark.parametrize("package", ["finbotagents"])
def test_probe_works_for_the_current_image_package(monkeypatch, capsys, package):
    for name in ("finbotagents", "tradingagents"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    root = types.ModuleType(package)
    root.__path__ = []
    service = types.ModuleType(f"{package}.service")
    service.__path__ = []
    backend = types.ModuleType(f"{package}.service.backend")
    backend.__path__ = []
    runtime = types.ModuleType(f"{package}.service.backend.runtime")
    repository = types.ModuleType(f"{package}.service.backend.repository")
    runtime.settings_from_env = lambda: object()

    class Connection:
        def execute(self, sql):
            if "clock_timestamp" in sql:
                return types.SimpleNamespace(fetchone=lambda: {"value": 100})
            if "refreshed_at" in sql:
                return types.SimpleNamespace(fetchone=lambda: {"value": 90})
            if "count(*)" in sql:
                return types.SimpleNamespace(fetchone=lambda: {"value": 0})
            return types.SimpleNamespace(fetchone=lambda: {"value": None})

    class Repository:
        def __init__(self, settings):
            pass

        def provider_models(self, provider):
            return ["model"]

        @contextmanager
        def transaction(self):
            yield Connection()

    repository.Repository = Repository
    for module in (root, service, backend, runtime, repository):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(host.importlib.util if hasattr(host, "importlib") else __import__("importlib").util,
                        "find_spec", lambda name: object() if name == package else None)
    exec(host.PROBE, {})
    assert json.loads(capsys.readouterr().out)["ok"] is True


@pytest.mark.parametrize("service,field,value", [
    ("api", "environment", {"LUCRARI_DISPATCHER": "unexpected"}),
    ("maintenance", "command", ["cleanup"]),
    ("maintenance", "entrypoint", ["python", "-m", OLD]),
])
def test_transition_refuses_unknown_retired_service_or_mode(service, field, value):
    services = {
        "api": {"entrypoint": ["uvicorn", NEW + ":application"]},
        "worker": {"entrypoint": ["python", "-m", NEW]},
        "maintenance": {"entrypoint": ["python", "-m", NEW], "command": ["maintain"]},
    }
    services[service][field] = value
    with pytest.raises(host.DeploymentError, match="Compose"):
        host.expected_compose_transition({"services": services})
