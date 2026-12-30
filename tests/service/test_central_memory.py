from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from finbotagents import __version__
from finbotagents.memory.central import Context, LiveReport, build_memory_context, market_day
from finbotagents.memory.device import DeviceMemory, fingerprint, generate_key
from finbotagents.service.backend.api import create_app
from tests.support.backend_settings import settings
from tests.support.live_report import example
from tests.support.offline_graph import TRADE_DATE, ScriptedModel, _graph, offline as offline

pytestmark = pytest.mark.unit


def test_memory_context_counts_only_visible_records_and_redacts_text():
    row = {
        "ticker": "NVDA", "analysis_date": "2026-01-01", "analysis_horizon": "short_1m",
        "research_rating": "Buy", "stock_return_pct": 3, "alpha_pct": None,
        "directional_result": None, "relative_result": None, "action": "Hold",
        "evaluation_result": None, "evidence": "sk-sampleprivatekey",
        "evaluation_summary": "a" * 400,
    }
    first = build_memory_context([row])
    assert "Prior evidence: [REDACTED]" in first.text
    assert first.text.endswith("Observation: " + "a" * 350)
    rows = [row, {**row, "ticker": "AAPL"}]
    boundary = len(first.text) + 2
    assert build_memory_context(rows, boundary).count == 1
    assert build_memory_context(rows, boundary + 1) == Context(text=first.text + "\n\nA", count=2)


@pytest.mark.parametrize("horizon,days", [("short_1m", 21), ("medium_3m", 63), ("long_12m", 252)])
def test_horizon_and_exclusions(horizon, days):
    r = example(horizon)
    assert r.target_days == days and r.status == "PENDING" and r.finbotagents_version == __version__
    assert r.statistics.columns()["usage_complete"]
    assert r.statistics.columns()["output_tokens"] == 7 and "private" not in r.model_dump_json()
    for update in (
        {"trader_proposal": None},
        {"report_quality": "partial"},
        {"research_rating": "REVIEW"},
    ):
        assert r.model_copy(update=update).status == "EXCLUDED"
    for update in (
        {"analysis_date": "2000-01-01"},
        {"status": "EVALUATED"},
        {"user_id": str(uuid4())},
    ):
        with pytest.raises(ValidationError):
            LiveReport.model_validate(r.model_dump() | update)


def test_utc_boundary():
    at = datetime(2026, 8, 1, 2, tzinfo=UTC)
    assert market_day(at).day == 31 and market_day(at, "crypto").day == 1


def test_device_api(monkeypatch):
    from finbotagents.service.backend import memory_api

    owner = uuid4()
    key = generate_key()
    repository = MagicMock()
    repository.settings = settings(personal_user_id=owner, cli_memory_key_hash=fingerprint(key))
    app = create_app(
        repository=repository,
        authenticator=MagicMock(),
        vault=None,
        probe=None,
        storage=None,
    )
    monkeypatch.setattr(memory_api, "read_context", lambda *a, **k: Context())
    save = MagicMock(return_value=True)
    monkeypatch.setattr(memory_api, "save_report", save)
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer " + key}
        params = {
            "ticker": "NVDA",
            "horizon": "short_1m",
            "analysis_date": market_day(datetime.now(UTC)).isoformat(),
        }
        url = "/v1/memory/context"
        assert client.get(url, params=params).status_code == 401
        assert client.get(url, headers=headers, params=params).json()["owner_id"] == str(owner)
        assert (
            client.get(
                url, headers=headers, params=params | {"analysis_date": "2000-01-01"}
            ).status_code
            == 422
        )
        assert client.get("/v1/providers", headers=headers).status_code == 401
        data = example().model_dump(mode="json")
        headers.update({"Idempotency-Key": data["analysis_id"], "X-Memory-Owner": str(owner)})
        url = "/v1/memory/analyses"
        assert (
            client.post(
                url, headers=headers | {"X-Memory-Owner": str(uuid4())}, json=data
            ).status_code
            == 403
        )
        assert (
            client.post(
                url, headers=headers | {"Idempotency-Key": str(uuid4())}, json=data
            ).status_code
            == 409
        )
        assert (
            client.post(url, headers=headers, json=data).json()["analysis_id"]
            == data["analysis_id"]
        )
        save.assert_called_once()


def test_real_graph_queue_and_replay(tmp_path, monkeypatch, offline):
    key = generate_key()
    monkeypatch.setenv("FINBOTAGENTS_MEMORY_API_URL", "https://example.invalid")
    monkeypatch.setenv("FINBOTAGENTS_MEMORY_API_KEY", key)
    client = DeviceMemory(tmp_path / "queue")
    client.started = datetime.fromisoformat(TRADE_DATE + "T16:00:00+00:00")
    graph = _graph(tmp_path, monkeypatch, ScriptedModel(), cli_memory_scope=client.scope)
    graph.device_memory = client
    owner = str(uuid4())
    request = MagicMock(
        side_effect=[{"owner_id": owner, "context": {"text": "old", "count": 1}}, TimeoutError()]
    )
    monkeypatch.setattr(client, "_request", request)
    state, _ = graph.propagate("NVDA", TRADE_DATE)
    assert state["past_context"] == "old"
    assert len(client.pending()) == 1, client.note
    path = client.pending()[0]
    assert key not in path.read_text() and path.stat().st_mode & 0o077 == 0
    assert client.sync(str(uuid4())) == 0 and request.call_count == 2
    request.side_effect = None
    request.return_value = {"analysis_id": state["live_analysis_id"]}
    assert client.sync(owner) == 1 and not client.pending()
    payload = request.call_args.kwargs["json"]
    assert payload["statistics"]["memory_records_used"] == 1
    assert payload["trader_proposal"]["action"] == "Buy"
    assert request.call_args.kwargs["headers"]["Idempotency-Key"] == state["live_analysis_id"]


@pytest.mark.parametrize("live", [False, True])
def test_hosted_graph_uses_only_live_reports(monkeypatch, offline, live):
    from finbotagents.graph import trading_graph
    from finbotagents.service import engine
    from finbotagents.service.backend.repositories import live as storage
    from finbotagents.service.backend.worker import DeferredMemory
    from finbotagents.service.models import AnalysisRequest, ServiceSettings
    from tests.support.offline_graph import _Client

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(TRADE_DATE + "T16:00:00+00:00") + timedelta(days=int(not live))

    monkeypatch.setattr(engine, "datetime", Clock)
    monkeypatch.setattr(
        trading_graph, "create_tier_client", lambda *a, **kw: _Client(ScriptedModel())
    )
    read = MagicMock(return_value=Context(text="Earlier case", count=1))
    monkeypatch.setattr(storage, "read_context", read)
    memory = DeferredMemory(MagicMock())
    tier = {"provider": "openai", "model": "gpt-5.6-sol"}
    request = AnalysisRequest(ticker="NVDA", analysis_date=TRADE_DATE, analysis_horizon="long_12m")
    owner = uuid4()
    result = engine.AnalysisEngine(
        settings=ServiceSettings(quick=tier, deep=tier), memory=memory
    ).run(request, user_id=owner)
    assert result.memory_saved is live and read.call_count == int(live)
    if live:
        assert read.call_args.kwargs["user_id"] == owner
        assert memory.report.analysis_id == result.analysis_id
        assert memory.report.statistics.memory_records_used == 1
        assert (
            memory.report.target_days == 252
            and memory.report.trader_proposal == result.trader_proposal
        )
    else:
        assert memory.report is None


def test_isolated_cli_does_not_request_context(tmp_path, monkeypatch, offline):
    graph = _graph(tmp_path, monkeypatch, ScriptedModel(), cli_memory_scope="isolated")
    graph.device_memory = None
    state, _ = graph.propagate("NVDA", TRADE_DATE)
    assert state["past_context"] == ""


def test_key_is_generated_locally_and_device_rejects_redirects(monkeypatch, tmp_path):
    from typer.testing import CliRunner

    from cli.main import app

    result = CliRunner().invoke(app, ["memory", "generate-key"])
    key, digest = [line.split("=", 1)[1] for line in result.stdout.splitlines()]
    assert key.startswith("fbm_") and digest == fingerprint(key)
    monkeypatch.setenv("FINBOTAGENTS_MEMORY_API_KEY", key)
    monkeypatch.setenv("FINBOTAGENTS_MEMORY_API_URL", "http://test.invalid")
    assert not DeviceMemory(tmp_path).enabled
    monkeypatch.setenv("FINBOTAGENTS_MEMORY_API_URL", "https://test.invalid")
    request = MagicMock()
    request.return_value.status_code = 302
    monkeypatch.setattr("requests.Session.request", request)
    with pytest.raises(ValueError):
        DeviceMemory(tmp_path).fetch()
    assert request.call_args.kwargs["allow_redirects"] is False


def test_no_memory_does_not_imply_no_save(monkeypatch):
    from typer.testing import CliRunner

    from cli import main

    run = MagicMock()
    monkeypatch.setattr(main, "run_analysis", run)
    result = CliRunner().invoke(main.app, ["--no-memory", "--save"])
    assert result.exit_code == 0
    flags = run.call_args.kwargs["flags"]
    assert flags["no_memory"] and flags["save"]


def test_unverified_outbox_cannot_move_between_credentials(tmp_path, monkeypatch, offline):
    monkeypatch.setenv("FINBOTAGENTS_MEMORY_API_URL", "https://example.invalid")
    monkeypatch.setenv("FINBOTAGENTS_MEMORY_API_KEY", generate_key())
    device = DeviceMemory(tmp_path / "queue")
    device.started = datetime.fromisoformat(TRADE_DATE + "T16:00:00+00:00")
    graph = _graph(tmp_path, monkeypatch, ScriptedModel(), cli_memory_scope=device.scope)
    graph.device_memory = device
    monkeypatch.setattr(device, "_request", MagicMock(side_effect=TimeoutError()))
    graph.propagate("NVDA", TRADE_DATE)
    assert len(device.pending()) == 1
    monkeypatch.setenv("FINBOTAGENTS_MEMORY_API_KEY", generate_key())
    other = DeviceMemory(device.root)
    send = MagicMock()
    monkeypatch.setattr(other, "_request", send)
    assert other.sync(str(uuid4())) == 0
    send.assert_not_called()


def test_sync_skips_ineligible_and_invalid_files_before_limit(tmp_path, monkeypatch):
    import json

    device = DeviceMemory(tmp_path)
    owner = str(uuid4())
    (tmp_path / "0.json").write_text("{")
    for i in range(1, 5):
        item = {"endpoint": device.url, "owner": owner if i > 1 else str(uuid4()),
                "report": example().model_dump(mode="json")}
        (tmp_path / f"{i}.json").write_text(json.dumps(item))
    request = MagicMock(side_effect=lambda *args, **kw: {"analysis_id": kw["json"]["analysis_id"]})
    monkeypatch.setattr(device, "_request", request)
    assert device.sync(owner, limit=2) == request.call_count == 2
    assert device.status(owner).invalid == 1
    assert [p.name for p in device.pending()] == ["0.json", "1.json", "4.json"]


def test_rejected_submission_rotates_with_bounded_requests(tmp_path, monkeypatch):
    import json
    import os

    device = DeviceMemory(tmp_path)
    owner = str(uuid4())
    for i in range(3):
        path = tmp_path / f"{i}.json"
        path.write_text(json.dumps({"endpoint": device.url, "owner": owner,
                                    "report": example().model_dump(mode="json")}))
        os.utime(path, (100 + i, 100 + i))
    request = MagicMock(side_effect=ValueError("Rejected"))
    monkeypatch.setattr(device, "_request", request)
    assert device.sync(owner, limit=2) == 0
    assert request.call_count == 2
    request.side_effect = lambda *args, **kw: {"analysis_id": kw["json"]["analysis_id"]}
    assert device.sync(owner, limit=1) == 1
    assert [p.name for p in device.pending()] == ["0.json", "1.json"]


def test_deferred_memory_rejects_yesterday_during_calendar_overlap():
    from finbotagents.market_clock import market_clock
    from finbotagents.service.backend.worker import DeferredMemory

    at = datetime(2025, 12, 24, 21, tzinfo=UTC)
    day = market_day(at)
    repository = MagicMock()
    with market_clock("stock", at, requested=day):
        context = DeferredMemory(repository).read_live(
            {"trade_date": day.isoformat()}, user_id=uuid4(), as_of=at, max_chars=8000
        )
    assert context == Context()
    repository.transaction.assert_not_called()


def test_central_budget_is_validated():
    from finbotagents.service.models import ServiceSettings

    tier = {"provider": "openai", "model": "gpt-5.6-sol"}
    for budget in (500, 8000):
        config = ServiceSettings(quick=tier, deep=tier, memory_context_chars=budget)
        assert config.memory_context_chars == budget
    for budget in (499, 8001):
        with pytest.raises(ValidationError):
            ServiceSettings(quick=tier, deep=tier, memory_context_chars=budget)


def test_current_report_contract_rejects_unknown_ratings_and_statuses():
    from pydantic import TypeAdapter

    from finbotagents.memory.central import Status

    record = example().model_dump(mode="json")
    with pytest.raises(ValidationError):
        LiveReport.model_validate(record | {"research_rating": "Unsupported"})
    with pytest.raises(ValidationError):
        TypeAdapter(Status).validate_python("UNKNOWN")


def test_inconsistent_submitted_research_cannot_enter_evaluation():
    record = example()
    conflicting = record.model_copy(update={"final_decision": "Rating: Sell"})
    assert conflicting.status == "EXCLUDED" and conflicting.exclusion == "invalid_research"
