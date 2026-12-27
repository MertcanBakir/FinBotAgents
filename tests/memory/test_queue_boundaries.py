import json
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import typer

from cli.main import _memory_status
from finbotagents.memory import device
from tests.support.live_report import example


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FINBOTAGENTS_MEMORY_API_URL", "https://memory.invalid")
    monkeypatch.setenv("FINBOTAGENTS_MEMORY_API_KEY", "fbm_test")
    return device.DeviceMemory(tmp_path)


@pytest.mark.parametrize("mode", ["disabled", "error", "pending", "ok", "status"])
def test_sync_command(mode, monkeypatch, capsys):
    client = MagicMock()
    client.enabled = mode != "disabled"
    client.fetch.return_value = ("owner", None)
    if mode == "error":
        client.fetch.side_effect = ValueError("private")
    client.sync.return_value = 2
    client.invalid_pending = int(mode == "pending")
    client.pending.return_value = ["file"] if mode == "pending" else []
    monkeypatch.setattr(device, "DeviceMemory", lambda: client)
    if mode in ("disabled", "error", "pending"):
        with pytest.raises(typer.Exit):
            _memory_status(True)
    else:
        _memory_status(mode != "status")
    out = capsys.readouterr().out
    assert "private" not in out
    assert ("Synced 2" in out) == (mode in ("pending", "ok"))
    assert ("invalid queued" in out) == (mode == "pending")


def test_disabled_memory_never_writes(tmp_path, monkeypatch):
    monkeypatch.delenv("FINBOTAGENTS_MEMORY_API_URL", raising=False)
    client = device.DeviceMemory(tmp_path)
    with pytest.raises(ValueError, match="configured"):
        client.fetch()
    assert not client.context({})["past_context"]
    client.publish({}, {})
    assert "not configured" in client.note and not list(tmp_path.iterdir())


def test_wrong_owner_or_ack_preserves_outbox(client, monkeypatch):
    owner = str(uuid4())
    client.pin.write_text(json.dumps(owner))
    reply = MagicMock(return_value={"owner_id": str(uuid4()), "context": {"text": "", "count": 0}})
    monkeypatch.setattr(client, "_request", reply)
    with pytest.raises(ValueError, match="Owner changed"):
        client.fetch()
    report = example()
    state = client.initial() | {"live_analysis_id": str(report.analysis_id)}
    monkeypatch.setattr(device, "build_report", lambda *_: report)
    client.publish(state, {})
    path = client.root / f"{report.analysis_id}.json"
    assert json.loads(path.read_text())["owner"] == owner
    assert not client._send(path, str(uuid4()))
    reply.return_value = {"analysis_id": "other"}
    with pytest.raises(ValueError, match="acknowledgement"):
        client._send(path, owner)
    assert path.exists()
    reply.return_value = {"analysis_id": str(report.analysis_id)}
    client.publish(state | {"live_owner": owner}, {})
    assert not path.exists() and "synced" in client.note
