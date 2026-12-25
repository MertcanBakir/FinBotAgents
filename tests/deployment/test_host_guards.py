"""No Docker, root operations or host settings reads."""

import json
import sys
from unittest.mock import Mock

import pytest

from deploy.personal import deploy_host as host


@pytest.mark.parametrize(
    "text", ["", "LUCRARI_IMAGE=a\nLUCRARI_IMAGE=b", "LUCRARI_IMAGE=image:latest"]
)
def test_mutable_or_ambiguous_image_rejected(text):
    with pytest.raises(host.DeploymentError):
        host.image_setting(text)


@pytest.mark.parametrize(
    "outcome", [OSError(), Mock(returncode=1, stdout="sensitive-command-output"), Mock(returncode=0, stdout=" ok ")]
)
def test_command_environment_and_errors(tmp_path, monkeypatch, outcome):
    monkeypatch.setenv("FRED_API_KEY", "sensitive-command-output")
    run = Mock(side_effect=[outcome])
    monkeypatch.setattr(host.subprocess, "run", run)
    command = host.Commands(tmp_path, "docker", provider_names=["FRED_API_KEY"])
    if isinstance(outcome, OSError) or outcome.returncode:
        with pytest.raises(host.DeploymentError) as error:
            command(["docker"])
        assert "sensitive-command-output" not in str(error.value)
    else:
        assert command(["docker"]) == "ok"
    assert "FRED_API_KEY" not in run.call_args.kwargs["env"]


@pytest.mark.parametrize(
    "case", ["missing", "multiple", "mount", "malformed", "status", "baseline"]
)
def test_refuse_unverified_migration_runner(tmp_path, case):
    mount = "LUCRARI_BACKEND_SETTINGS_FILE=/run/private/settings.json"
    api = {"Id": "one", "Config": {"Env": [] if case == "mount" else [mount]}}
    status = {
        "status": "checked" if case == "status" else "migrated",
        "baseline_verified": 2 if case == "baseline" else 3,
    }
    cid = {"multiple": "a\nb", "missing": ""}.get(case, "one")
    run = Mock(
        side_effect=[cid, json.dumps([api]), "bad" if case == "malformed" else json.dumps(status)]
    )
    deploy = host.Deployment({"directory": tmp_path}, run)
    with pytest.raises(host.DeploymentError):
        deploy.migrate("image", apply=True)
    if case in ("missing", "multiple", "mount"):
        assert not any("run" in c.args[0] for c in run.call_args_list)


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--retention-preview", "--commit", "abc"],
        ["--retention-preview"],
        ["--commit", "abc", "--digest", "digest"],
    ],
)
def test_host_entrypoint_requires_valid_mode_and_privilege(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["deploy", *args])
    monkeypatch.setattr(host.os, "geteuid", lambda: 123, raising=False)
    if len(args) in (0, 3):
        with pytest.raises(SystemExit) as exc:
            host.main()
        assert exc.value.code == 2
    else:
        with pytest.raises(host.DeploymentError, match="root-owned"):
            host.main()


@pytest.mark.parametrize("case", ["edge", "image", "stopped"])
def test_readiness_requires_same_edge_and_running_candidate(tmp_path, case):
    clock = Mock(side_effect=[0, 1, 999])
    deploy = host.Deployment({"directory": tmp_path}, Mock(), clock=clock, sleep=Mock())
    deploy.container = Mock(
        side_effect=[
            {"Id": "changed" if case == "edge" else "edge"},
            {
                "Config": {"Image": "other" if case == "image" else "candidate"},
                "State": {"Status": "stopped"},
            },
        ]
    )
    with pytest.raises(host.DeploymentError, match="Readiness"):
        deploy.verify("candidate", "edge", 0)
    deploy.sleep.assert_called_once()
