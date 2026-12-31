"""Headless analysis boundaries without provider calls."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from finbotagents.service.cli import main
from finbotagents.service.config import build_graph_config
from finbotagents.service.engine import AnalysisEngine
from finbotagents.service.errors import AnalysisServiceError, classify_error
from finbotagents.service.models import AnalysisRequest, LLMChoice, ServiceSettings
from finbotagents.service.normalize import normalize_result
from tests.support.service_state import state as state

USER_A = UUID("11111111-1111-4111-8111-111111111111")
USER_B = UUID("22222222-2222-4222-8222-222222222222")


@pytest.fixture
def request_data():
    return {"ticker": "NVDA", "analysis_date": "2026-10-17", "analysis_horizon": "medium_3m"}


@pytest.fixture
def settings():
    return ServiceSettings(
        quick=LLMChoice(provider="chatgpt", model="gpt-5.6-sol"),
        deep=LLMChoice(provider="chatgpt", model="gpt-5.6-sol"),
    )




def normalize(state, request_data, settings):
    now = datetime.now(UTC)
    return normalize_result(
        state=state,
        request=AnalysisRequest(**request_data),
        settings=settings,
        analysis_id=uuid4(),
        started_at=now,
        finished_at=now,
        duration_seconds=1.2,
    )


@pytest.mark.parametrize(
    "change",
    [
        {"ticker": ""},
        {"ticker": "../../etc/passwd"},
        {"ticker": "A..B"},
        {"ticker": "NVDA;DROP"},
        {"analysis_date": "2026-02-30"},
        {"analysis_date": "2039-01-01"},
        {"analysis_date": "2026-01-01T00:00:00Z"},
        {"analysis_date": 0},
        {"analysts": []},
        {"analysts": ["market", "market"]},
        {"analysts": ["unknown"]},
        {"profile": "unlimited"},
        {"language": "unknown"},
        {"user_id": str(USER_B)},
        {"config": {"api_key": "secret"}},
        {"backend_url": "http://localhost"},
        {"memory": ["fake"]},
    ],
)
def test_request_fail_closed(request_data, change):
    with pytest.raises(ValidationError):
        AnalysisRequest(**(request_data | change))


@pytest.mark.parametrize("ticker", ["NVDA", "THYAO.IS", "BRK-B", "0700.HK"])
def test_ticker_contract(request_data, ticker):
    assert AnalysisRequest(**(request_data | {"ticker": ticker.lower()})).ticker == ticker


def test_server_config_is_bounded_and_deeply_isolated(
    request_data, settings, tmp_path, monkeypatch
):
    from finbotagents.default_config import DEFAULT_CONFIG

    monkeypatch.setitem(DEFAULT_CONFIG, "max_debate_rounds", 5)
    monkeypatch.setitem(DEFAULT_CONFIG, "backend_url", "https://password:secret@example.com")
    before = deepcopy(DEFAULT_CONFIG)
    a = build_graph_config(AnalysisRequest(**request_data), settings, tmp_path / "a")
    assert a["analysis_horizon"] == "medium_3m"
    b = build_graph_config(AnalysisRequest(**request_data), settings, tmp_path / "b")
    a["data_vendors"]["news_data"] = "changed"
    assert b["data_vendors"] != a["data_vendors"]
    assert before == DEFAULT_CONFIG
    assert a["max_debate_rounds"] == 1
    assert "max_risk_discuss_rounds" not in a
    assert a["backend_url"] is None
    assert a["results_dir"] != b["results_dir"]
    assert a["data_cache_dir"] != b["data_cache_dir"]
    assert a["fred_cache_dir"] == b["fred_cache_dir"] == DEFAULT_CONFIG["data_cache_dir"]


def test_server_settings_reject_secret_endpoint_and_unbounded_retries(settings):
    for values in ({"llm_max_retries": 200}, {"api_key": "secret"}):
        with pytest.raises(ValidationError):
            ServiceSettings(**(settings.model_dump() | values))
    with pytest.raises(ValidationError):
        LLMChoice(provider="chatgpt", model="https://attacker.example")


def test_server_settings_reject_removed_tool_rounds_setting(settings):
    with pytest.raises(ValidationError):
        ServiceSettings(**(settings.model_dump() | {"max_tool_rounds": 12}))


def test_twelve_cards_rating_action_and_summary_are_distinct(state, request_data, settings):
    result = normalize(state, request_data, settings)
    assert len(result.sections) == len({s.code for s in result.sections}) == 12
    assert result.final_rating == "Hold" and result.trade_action == "Buy"
    assert result.quality == "complete"
    assert result.sections[0].content_markdown == "Staged entry."
    assert result.sections[8].parts == {}
    assert result.sections[7].parts["research_manager"] == "Research-manager rationale"
    output = result.model_dump_json()
    assert "messages" not in output and "user_id" not in output and "backend_url" not in output


def test_missing_selected_analyst_is_partial_and_null(state, request_data, settings):
    state["news_report"] = ""
    result = normalize(state, request_data, settings)
    assert result.quality == "partial"
    assert "MISSING_SECTION_NEWS" in result.warning_codes
    assert next(s for s in result.sections if s.code == "news").content_markdown is None


def test_unselected_analyst_is_not_invented_or_required(state, request_data, settings):
    state["news_report"] = None
    request_data["analysts"] = ["market", "macro", "fundamentals"]
    assert normalize(state, request_data, settings).quality == "complete"


def test_missing_summary_is_not_fabricated(state, request_data, settings):
    state["final_trade_decision"] = "**Rating**: Hold\nNo structured summary."
    result = normalize(state, request_data, settings)
    assert result.sections[0].content_markdown is None and result.quality == "partial"


@pytest.mark.parametrize("rating", [None, "unexpected", "REVIEW", "Sell"])
def test_ambiguous_rating_never_silently_becomes_hold(state, request_data, settings, rating):
    state["final_rating"] = rating
    state["final_trade_decision"] = "No parseable rating or summary."
    if rating == "Sell":
        state["final_trade_decision"] = "**Rating**: Buy\n\n**Executive Summary**: Conflict."
    assert normalize(state, request_data, settings).final_rating == "REVIEW"


@pytest.mark.parametrize(
    "change,code",
    [
        ({"final_trade_decision": ""}, "MISSING_FINAL_DECISION"),
        ({"company_of_interest": "AAPL"}, "RESULT_IDENTITY_MISMATCH"),
        ({"trade_date": "2026-09-30"}, "RESULT_IDENTITY_MISMATCH"),
    ],
)
def test_invalid_graph_result_fails_closed(state, request_data, settings, change, code):
    with pytest.raises(AnalysisServiceError, match=code):
        normalize(state | change, request_data, settings)


def test_report_text_redacts_secrets(state, request_data, settings, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-private-test-credential-99999")
    state["news_report"] = (
        "sk-private-test-credential-99999 postgresql://bob:pw@example.com/db Bearer abc.123"
    )
    text = normalize(state, request_data, settings).model_dump_json()
    assert "private-test" not in text and "bob:pw" not in text and "abc.123" not in text


def test_parallel_standalone_runs_have_separate_paths(state, request_data, settings):
    barrier = Barrier(3)
    paths = []

    def factory(**kwargs):
        config, memory = kwargs["config"], kwargs["memory"]
        paths.append(Path(config["results_dir"]).parent)

        class Graph:
            def propagate(self, ticker, trade_date):
                assert memory is None
                barrier.wait(timeout=10)
                return deepcopy(state), "Hold"

        return Graph()

    engine = AnalysisEngine(settings=settings, graph_factory=factory)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [
            pool.submit(engine.run, AnalysisRequest(**request_data), user_id=user)
            for user in (USER_A, USER_B, USER_B)
        ]
        results = [f.result() for f in futures]
    assert all(not r.memory_saved and r.quality == "complete" for r in results)
    assert len(set(paths)) == 3 and all(not p.exists() for p in paths)


def test_engine_calls_business_once_cleans_up_and_hides_exception(
    request_data, settings, tmp_path, caplog
):
    calls, paths = [], []

    def factory(**kwargs):
        paths.append(Path(kwargs["config"]["results_dir"]).parent)

        class Graph:
            def propagate(self, *args):
                calls.append(args)
                raise TypeError("postgresql://bob:SecretPassword@example.com/db")

        return Graph()

    engine = AnalysisEngine(
        settings=settings,
        graph_factory=factory,
    )
    with pytest.raises(AnalysisServiceError, match="ANALYSIS_EXECUTION_FAILED") as caught:
        engine.run(AnalysisRequest(**request_data), user_id=USER_A)
    assert len(calls) == 1 and all(not p.exists() for p in paths)
    assert "SecretPassword" not in caplog.text + str(caught.value)


def test_partial_results_do_not_enter_memory(state, request_data, settings, tmp_path):
    state["news_report"] = None

    class Graph:
        def propagate(self, *args):
            return state, "Hold"

    result = AnalysisEngine(settings=settings, graph_factory=lambda **_: Graph()).run(
        AnalysisRequest(**request_data), user_id=USER_A
    )
    assert result.quality == "partial" and not result.memory_saved


def test_billing_exhaustion_is_not_classified_as_retryable():
    exc = type("RateLimitError", (Exception,), {"code": "insufficient_quota"})("private")
    assert classify_error(exc).code == "PROVIDER_QUOTA_ERROR"
    assert classify_error(exc).retryable is False


def cli_files(tmp_path, request_data, settings):
    request_path, settings_path = tmp_path / "request.json", tmp_path / "settings.json"
    request_path.write_text(json.dumps(request_data))
    settings_path.write_text(settings.model_dump_json())
    return [
        "--request",
        str(request_path),
        "--settings",
        str(settings_path),
        "--user-id",
        str(USER_A),
    ]


def test_cli_defaults_to_validation_without_graph_or_memory(
    tmp_path, request_data, settings, monkeypatch, capsys
):
    monkeypatch.setattr(AnalysisEngine, "run", lambda *a, **k: pytest.fail("Must not call models"))
    assert main(cli_files(tmp_path, request_data, settings)) == 0
    assert json.loads(capsys.readouterr().out)["execution_started"] is False


def test_cli_refuses_overwrite_before_execution(
    tmp_path, request_data, settings, monkeypatch, capsys
):
    output = tmp_path / "existing.json"
    output.write_text("original")
    monkeypatch.setattr(AnalysisEngine, "run", lambda *a, **k: pytest.fail("Must not call models"))
    args = cli_files(tmp_path, request_data, settings)
    assert main(args + ["--execute", "--output", str(output)]) == 1
    assert output.read_text() == "original"
    assert "OUTPUT_ALREADY_EXISTS" in capsys.readouterr().err


def test_cli_input_error_never_echoes_secret(tmp_path, request_data, settings, capsys):
    args = cli_files(tmp_path, request_data | {"api_key": "SECRET-MUST-NOT-LEAK"}, settings)
    assert main(args) == 1
    captured = capsys.readouterr()
    assert "SECRET-MUST-NOT-LEAK" not in captured.err + captured.out
    assert json.loads(captured.err)["error"]["code"] == "INVALID_INPUT"


def test_memory_scope_and_unavailable_context():
    from unittest.mock import MagicMock

    from finbotagents.service.graph import HeadlessTradingGraph
    from finbotagents.service.memory import BoundMemory

    reader = MagicMock()
    reader.read_live.side_effect = OSError("private")
    graph = object.__new__(HeadlessTradingGraph)
    graph.live_memory = BoundMemory(reader, USER_A, "NVDA", datetime.now(UTC), 8000)
    for ticker in ("AMD", "NVDA"):
        assert graph._memory_step({"company_of_interest":ticker}) == {
            "past_context":"", "memory_note":"MEMORY_READ_UNAVAILABLE"
        }
        assert graph.memory_read_failed
    reader.read_live.assert_called_once()


def test_trusted_identity_is_required(request_data, settings, tmp_path):
    engine = AnalysisEngine(
        settings=settings,
        graph_factory=lambda **_: pytest.fail("Must fail before construction"),
    )
    with pytest.raises(AnalysisServiceError, match="INVALID_TRUSTED_IDENTITY"):
        engine.run(AnalysisRequest(**request_data), user_id="unverified-user")


def test_cli_json_output_is_private(tmp_path, request_data, settings, capsys):
    output = tmp_path / "validated.json"
    assert main(cli_files(tmp_path, request_data, settings) + ["--output", str(output)]) == 0
    assert json.loads(output.read_text())["execution_started"] is False
    assert output.stat().st_mode & 0o777 == 0o600
    assert capsys.readouterr().out == ""


def test_cli_rejects_dangling_output_symlink_before_models(
    tmp_path, request_data, settings, monkeypatch, capsys
):
    output = tmp_path / "link.json"
    output.symlink_to(tmp_path / "absent.json")
    monkeypatch.setattr(AnalysisEngine, "run", lambda *a, **k: pytest.fail("Must not call models"))
    assert (
        main(cli_files(tmp_path, request_data, settings) + ["--execute", "--output", str(output)])
        == 1
    )
    assert "OUTPUT_ALREADY_EXISTS" in capsys.readouterr().err


def test_structured_trade_plan(state, request_data, settings):
    from finbotagents.agents.schemas import TraderProposal
    from finbotagents.agents.trader.pricing import resolve_plan

    proposal = TraderProposal(action="Buy", execution_status="act_now", timing_reasoning="test")
    plan = resolve_plan(proposal, {"close": 100, "atr": 4, "date": "2026-10-16"})
    state["trader_proposal"] = plan.model_dump(mode="json")
    assert normalize(state, request_data, settings).trader_proposal == plan


def test_unavailable_evidence_with_nonempty_report_is_partial(state, request_data, settings):
    state["market_report"] = "Teknik analiz verisi yok"
    for analyst in AnalysisRequest(**request_data).analysts:
        state[analyst + "_key_findings"] = {"status": "available"}
    state["market_key_findings"]["status"] = "unavailable"
    result = normalize(state, request_data, settings)
    assert result.quality == "partial"
    assert "UNAVAILABLE_EVIDENCE_MARKET" in result.warning_codes
    state["market_key_findings"]["status"] = "partial"
    assert normalize(state, request_data, settings).quality == "complete"


@pytest.mark.parametrize("requested,live", [("2025-12-25", True), ("2025-12-24", False)])
def test_queued_analysis_at_istanbul_midnight(monkeypatch, state, settings, request_data, requested, live):
    from unittest.mock import MagicMock

    from finbotagents.dataflows.date_window import is_historical
    from finbotagents.market_clock import application_day, today
    from finbotagents.service.graph import HeadlessTradingGraph

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2025, 12, 24, 21, tzinfo=UTC)

    monkeypatch.setattr("finbotagents.service.engine.datetime", Clock)
    memory = MagicMock()
    memory.read_live.return_value.text = ""
    memory.read_live.return_value.count = 0

    class Graph:
        def __init__(self, memory, **kwargs):
            self.live_memory = memory

        def propagate(self, ticker, trade_date):
            assert trade_date == today().isoformat() == "2025-12-24"
            assert application_day().isoformat() == "2025-12-25"
            assert is_historical(trade_date) is not live
            state.update(trade_date=trade_date, analysis_horizon="medium_3m")
            HeadlessTradingGraph._memory_step(self, state)
            return state, None

    request = AnalysisRequest(**(request_data | {"analysis_date": requested}))
    engine = AnalysisEngine(settings=settings, memory=memory, graph_factory=Graph)
    result = engine.run(request, user_id=USER_A)
    assert result.analysis_date.isoformat() == requested
    assert result.memory_saved is live
    assert memory.read_live.called is live
    if live:
        assert memory.report.analysis_date == date(2025, 12, 24)
    else:
        assert memory.report is None


def test_report_statistics_match_cli_and_survive_storage(state, request_data, settings):
    from finbotagents.statistics_report import render_html

    sources = {"fetch": {"http_requests": 3, "retries": 1, "timeouts": 0,
                         "provider_attempts": [{"provider": "private-source", "fallback": True}]}}
    rows = [
        {"agent": "Market Analyst", "llm_calls": 2, "tokens_in": 19, "tokens_out": 9,
         "runs": [{"start_seconds": 0, "end_seconds": 4,
                   "analyst_performance": {"sources": sources}},
                  {"start_seconds": 5, "end_seconds": 6}]},
        {"agent": "Macro Analyst", "llm_calls": 1, "tokens_in": 3, "tokens_out": 1,
         "runs": [{"start_seconds": 1, "end_seconds": 7}]},
        {"agent": "Trader", "runs": [{"start_seconds": 7, "end_seconds": 9}]},
    ]
    meta = {"pre_analysis_seconds": 2.0, "total_seconds": 11.0}
    state.update(agent_stats=rows, statistics_metadata=meta)
    result = normalize(state, request_data, settings)
    saved = result.model_dump_json()
    assert type(result).model_validate_json(saved) == result
    stats = json.loads(saved)["statistics"]
    assert set(stats) == {"summary", "timeline"}
    assert "private-source" not in saved
    assert stats["summary"] == {
        "total_seconds": 11, "pre_analysis_seconds": 2, "parallel_seconds": 7,
        "llm_calls": 3, "input_tokens": 22, "output_tokens": 10, "http_requests": 3,
        "retries": 1, "timeouts": 0, "fallbacks": 1, "partial_fields": [],
    }
    entries = stats["timeline"]
    assert entries[0]["id"] == "pre_analysis"
    assert len({entry["id"] for entry in entries}) == 5
    assert [(e["start_seconds"], e["end_seconds"]) for e in entries] == [
        (0, 2), (2, 6), (7, 8), (3, 9), (9, 11)
    ]
    html = render_html(rows, meta, "en")
    assert "Parallel analysis</small><strong>7" in html
    for entry in entries:
        start, end = entry["start_seconds"], entry["end_seconds"]
        assert entry["duration_seconds"] == end - start
        assert f'{entry["label"]} {start:.2f}–{end:.2f}s' in html


def test_statistics_partial_fields(state, request_data, settings):
    sources = {"one": {"http_requests": 2, "fallback": False}, "two": {}}
    state["agent_stats"] = [{"agent": "Trader", "usage_missing": 1, "tokens_in": 4,
                             "runs": [{"start_seconds": 1, "analyst_performance": {"sources": sources}}]}]
    stats = normalize(state, request_data, settings).statistics
    assert not stats.timeline
    assert stats.summary.parallel_seconds is None
    assert stats.summary.retries is None
    assert stats.summary.http_requests == 2
    assert stats.summary.fallbacks == 0
    assert stats.summary.input_tokens == 4
    assert set(stats.summary.partial_fields) == {"input_tokens", "output_tokens", "http_requests", "fallbacks"}


@pytest.mark.parametrize("explicit,expected", [
    ("Sell", "REVIEW"), ("unknown", "REVIEW"), ("REVIEW", "REVIEW"),
    ("Hold", "Hold"), (None, "Hold"),
])
def test_decision_contract_across_service_reports_and_memory(
    state, settings, request_data, tmp_path, explicit, expected
):
    from finbotagents.agents.rating import run_rating
    from finbotagents.default_config import DEFAULT_CONFIG
    from finbotagents.memory.central import build_report
    from finbotagents.reporting import write_report_tree

    state.update(final_rating=explicit, analysis_horizon="medium_3m",
                 selected_analysts=["market", "macro", "news", "fundamentals"])
    result = normalize(state, request_data, settings)
    created = datetime(2026, 10, 17, 16, tzinfo=UTC)
    for source in (None, result):
        report = build_report(state, DEFAULT_CONFIG, uuid4(), created, result=source)
        assert report.research_rating == result.final_rating == run_rating(state) == expected
        if expected == "REVIEW":
            assert report.report_quality == "needs_review" and report.status == "EXCLUDED"
    assert result.trade_action == "Buy"
    write_report_tree(state, "NVDA", tmp_path)
    assert f"- Rating: {expected}" in (tmp_path / "complete_report.md").read_text()
    assert f">{expected}</span>" in (tmp_path / "complete_report.html").read_text()


@pytest.mark.parametrize("language,title", [("tr", "Risk değerlendirmesi"), ("en", "Risk assessment")])
def test_v1_deprecated_risk_slot_preserves_wire_order(state, request_data, settings, language, title):
    result = normalize(state, request_data | {"language": language}, settings)
    assert [section.code for section in result.sections[7:10]] == [
        "trade_plan", "risk", "final_assessment"
    ]
    assert result.sections[8].model_dump() == {
        "code": "risk", "title": title, "content_markdown": None, "parts": {}
    }
    assert result.quality == "complete"


@pytest.mark.parametrize("explicit", ["Hold", None])
def test_research_plan_disagreement_requires_review_across_channels(
    state, settings, request_data, explicit
):
    from finbotagents.agents.rating import run_rating
    from finbotagents.default_config import DEFAULT_CONFIG
    from finbotagents.memory.central import build_report
    from tests.support.live_report import example

    plan = example().research_plan.model_dump(mode="json")
    state.update(
        final_rating=explicit, analysis_horizon="medium_3m",
        research_plan=plan | {"recommendation": "Sell"}, selected_analysts=["market"],
    )
    result = normalize(state, request_data, settings)
    assert result.trade_action == "Buy"
    assert "RATING_REQUIRES_REVIEW" in result.warning_codes
    for source in (None, result):
        report = build_report(
            state, DEFAULT_CONFIG, uuid4(), datetime(2026, 10, 17, 16, tzinfo=UTC), result=source
        )
        assert report.research_rating == result.final_rating == run_rating(state) == "REVIEW"
        assert report.status == "EXCLUDED"


@pytest.mark.parametrize(
    "changes,quality,warning",
    [
        ({}, "complete", None),
        ({"investment_debate_state": {"bear_history": "Bear"}}, "partial", "MISSING_SECTION_BULL"),
        (
            {"investment_debate_state": {"bull_history": "Bull", "bear_history": "  "}},
            "partial",
            "MISSING_SECTION_BEAR",
        ),
        ({"investment_plan": "  "}, "partial", "MISSING_RESEARCH_PLAN"),
        ({"trader_investment_plan": ""}, "partial", "MISSING_SECTION_TRADE_PLAN"),
        ({"final_trade_decision": "Rating: Hold"}, "complete", None),
        ({"research_plan": None, "final_trade_decision": "Rating: Hold"}, "partial", "MISSING_SECTION_EXECUTIVE_SUMMARY"),
        (
            {
                "research_plan": None,
                "final_trade_decision": "**Rating**: Hold\n**Decisive Evidence**:\n**Risk**: Volatility"
            },
            "partial",
            "MISSING_SECTION_EXECUTIVE_SUMMARY",
        ),
        ({"market_report": None}, "partial", "MISSING_SECTION_TECHNICAL"),
        ({"market_key_findings": None}, "partial", "UNAVAILABLE_EVIDENCE_MARKET"),
        ({"market_key_findings": {"status": "partial"}}, "complete", None),
        (
            {"market_key_findings": {"status": "unavailable"}},
            "partial",
            "UNAVAILABLE_EVIDENCE_MARKET",
        ),
        (
            {"trader_proposal": None, "trader_investment_plan": "Unknown"},
            "needs_review",
            "TRADE_ACTION_UNPARSEABLE",
        ),
    ],
)
def test_cli_and_api_share_quality_and_memory_eligibility(
    state, request_data, settings, changes, quality, warning
):
    from finbotagents.default_config import DEFAULT_CONFIG
    from finbotagents.memory.central import build_report
    from tests.support.live_report import example

    sample = example()
    request_data["analysts"] = ["market"]
    state.update(
        selected_analysts=["market"],
        analysis_horizon="medium_3m",
        news_report=None,
        research_plan=sample.research_plan.model_dump(mode="json"),
        trader_proposal=sample.trader_proposal.model_dump(mode="json")
        | {"reference_date": state["trade_date"]},
        trader_investment_plan="Action: Hold",
    )
    state.update(changes)
    created = datetime(2026, 10, 17, 16, tzinfo=UTC)
    result = normalize(state, request_data, settings)
    cli = build_report(state, DEFAULT_CONFIG, uuid4(), created)
    hosted = build_report(state, DEFAULT_CONFIG, uuid4(), created, result=result)
    assert cli.report_quality == hosted.report_quality == result.quality == quality
    assert cli.status == hosted.status == ("PENDING" if quality == "complete" else "EXCLUDED")
    if warning:
        assert warning in result.warning_codes
