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
    client.failures = {}
    client.status.return_value = device.QueueStatus(invalid=int(mode == "pending"))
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


def _queue(client, owner):
    report = example()
    path = client.root / f"{report.analysis_id}.json"
    path.write_text(
        json.dumps(
            {"endpoint": client.url, "owner": owner, "report": report.model_dump(mode="json")}
        )
    )
    return path


@pytest.mark.parametrize(
    "code,attempts,message",
    [
        (400, 2, "Invalid report"),
        (422, 2, "Invalid report"),
        (409, 2, "conflicts"),
        (401, 1, "API key"),
        (403, 1, "permissions"),
        (429, 1, "rate limit"),
        (503, 1, "unavailable"),
    ],
)
def test_http_failures_preserve_every_payload(client, monkeypatch, code, attempts, message):
    owner = str(uuid4())
    files = [_queue(client, owner) for _ in range(2)]
    before = [path.read_bytes() for path in files]
    request = MagicMock(return_value=MagicMock(status_code=code, text="private"))
    monkeypatch.setattr("requests.Session.request", request)
    assert client.sync(owner) == 0
    assert request.call_count == attempts
    assert message in str(client.failures) and "private" not in str(client.failures)
    assert [path.read_bytes() for path in files] == before


def test_status_and_sync_ignore_other_owners(client, monkeypatch, capsys):
    owner = str(uuid4())
    foreign = _queue(client, str(uuid4()))
    local = _queue(client, owner)
    monkeypatch.setattr(device, "DeviceMemory", lambda: client)
    monkeypatch.setattr(client, "fetch", lambda: (owner, None))
    send = MagicMock(return_value={"analysis_id": local.stem})
    monkeypatch.setattr(client, "_request", send)
    _memory_status()
    assert "Pending local reports: 1" in capsys.readouterr().out
    send.assert_not_called()
    _memory_status(True)
    assert "Other endpoints, accounts or credentials: 1" in capsys.readouterr().out
    assert foreign.exists() and not local.exists()


def test_timeout_then_ack_replays_exact_payload_once(client, monkeypatch):
    owner = str(uuid4())
    path = _queue(client, owner)
    send = MagicMock(side_effect=[device.requests.Timeout("private"), {"analysis_id": path.stem}])
    monkeypatch.setattr(client, "_request", send)
    assert not client.sync(owner) and path.exists()
    assert "connection failed" in str(client.failures)
    assert client.sync(owner) == 1 and not client.failures
    assert not client.sync(owner)
    assert send.call_args_list[0] == send.call_args_list[1]
    assert send.call_count == 2 and not path.exists()


def test_rejected_live_report_is_retained_and_manual_sync_explains_failure(
    client, monkeypatch, capsys
):
    owner = str(uuid4())
    report = example()
    state = {
        "live_analysis_id": str(report.analysis_id),
        "live_owner": owner,
        "live_started_at": report.created_at.isoformat(),
        "company_of_interest": "NVDA",
        "analysis_horizon": "short_1m",
    }
    monkeypatch.setattr(device, "build_report", lambda *_: report)
    monkeypatch.setattr(client, "_request", MagicMock(side_effect=device.MemoryAPIError(401)))
    assert "API key" in client.context(state)["memory_note"]
    client.publish(state, {})
    assert "API key" in client.note and len(client.pending()) == 1
    monkeypatch.setattr(device, "DeviceMemory", lambda: client)
    with pytest.raises(typer.Exit):
        _memory_status(True)
    assert "API key" in capsys.readouterr().err
    monkeypatch.setattr(client, "fetch", lambda: (owner, None))
    with pytest.raises(typer.Exit):
        _memory_status(True)
    assert "API key" in capsys.readouterr().out
    assert client.status(owner).pending == 1


def test_publish_retries_older_after_ack_without_losing_current_status(client, monkeypatch):
    owner = str(uuid4())
    old = _queue(client, owner)
    report = example()
    state = client.initial() | {"live_owner": owner, "live_analysis_id": str(report.analysis_id)}
    monkeypatch.setattr(device, "build_report", lambda *_: report)
    reply = MagicMock(
        side_effect=[{"analysis_id": str(report.analysis_id)}, device.MemoryAPIError(503)]
    )
    monkeypatch.setattr(client, "_request", reply)
    client.publish(state, {})
    assert "synced" in client.note and "remain queued" in client.note
    assert client.pending() == [old]
