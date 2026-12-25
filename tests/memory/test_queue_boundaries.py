import json
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import typer

from cli.main import _memory_status
from finbotagents.memory import device
from tests.support.live_report import example
from tests.support.memory_cases import make_log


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


@pytest.mark.parametrize("raw", ["", "text", "[broken]"])
def test_malformed_memory_blocks(tmp_path, raw):
    assert make_log(tmp_path)._parse_entry(raw) is None


def test_batch_update_keeps_unmatched_and_legacy_blocks(tmp_path):
    log = make_log(tmp_path)
    log.batch_update_with_outcomes([])
    log._log_path.write_text(
        "corrupt"
        + log._SEPARATOR
        + "[2024-01-01 | ABC | Hold | +1% | +1% | 5d | legacy]\nDECISION:\nOlder"
        + log._SEPARATOR
    )
    log.store_decision("NVDA", "2025-01-01", "Rating: Buy")
    log.store_decision("AMD", "2025-01-01", "Rating: Sell")
    log.batch_update_with_outcomes(
        [
            {
                "ticker": "NVDA",
                "trade_date": "2025-01-01",
                "raw_return": 0.2,
                "alpha_return": 0.1,
                "holding_days": 5,
                "reflection": "done",
            }
        ]
    )
    assert [e["ticker"] for e in log.get_pending_entries()] == ["AMD"]
    assert log.get_past_context("ABC", n_same=0, n_cross=0) == ""
    assert "Older" in log.get_past_context("ABC")
    assert "Older" in log.get_past_context("NVDA")
    assert "corrupt" in log._log_path.read_text()
