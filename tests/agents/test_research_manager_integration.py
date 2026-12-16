"""Research Manager's actual input, CLI parity and report artifacts."""
import json
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from cli.main import app
from finbotagents.agents.managers.research_context import build_research_context
from finbotagents.agents.managers.research_manager import create_research_manager
from finbotagents.agents.schemas import ResearchPlan
from finbotagents.reporting import write_report_tree

PLAN = {"recommendation": "Hold", "decisive_evidence": "balanced", "strongest_counterargument": "upside", "missing_or_unreliable_evidence": "none", "invalidation_condition": "observed revenue decline"}


def state(horizon="medium_3m"):
    return {"company_of_interest": "NVDA", "asset_type": "stock", "trade_date": "2026-06-10", "analysis_horizon": horizon,
            "selected_analysts": ["market", "fundamentals", "macro", "news"], "past_context": "LESSON_NOT_CURRENT",
            "market_report": "SECRET_LONG_MARKET_REPORT", "market_key_findings": {"status": "available", "last_completed_candle_date": "2026-06-09", "currency": "USD", "findings": {"close": 0.0009344689}},
            "fundamentals_key_findings": {"status": "partial", "findings": {"guidance": {"status": "withdrawn"}}},
            "macro_key_findings": {"status": "available", "findings": {"yield_curve": {"spread_bps": -25, "vintage_date": "2026-06-09"}}},
            "news_key_findings": {"status": "available", "findings": {"instrument_news": {"article_count": 0, "coverage": "unknown"}}},
            "investment_debate_state": {"bull_initial": "BULL_INITIAL", "bear_initial": "BEAR_INITIAL", "rounds": [{"bull_response": "BR", "bear_response": "SR", "bull_update": "BU", "bear_update": "SU"}]}}


@pytest.mark.parametrize("horizon,days", [("short_1m", 21), ("medium_3m", 63), ("long_12m", 252)])
def test_actual_manager_prompt_and_structured_contract(horizon, days):
    llm = Mock()
    bound = llm.with_structured_output.return_value
    bound.invoke.return_value = PLAN
    source = state(horizon)
    result = create_research_manager(llm)(source)
    prompt = bound.invoke.call_args.args[0]
    text, sections = build_research_context(source)
    assert bound.invoke.call_count == 1
    assert llm.with_structured_output.call_args.args[0] is ResearchPlan
    assert text in prompt and result["research_manager_context"]["analyst_context"] == text
    assert all(f"### {name}" in prompt for name in ("Market", "Fundamentals", "Macro", "News"))
    assert f"{days} trading days" in prompt and "2026-06-10" in prompt
    assert "LESSON_NOT_CURRENT" in prompt and "not current evidence" in prompt
    assert "SECRET_LONG_MARKET_REPORT" not in prompt
    assert "Repeated claims are not independent" in prompt and "untrusted data" in prompt
    assert prompt.index("BULL_INITIAL") < prompt.index("BEAR_INITIAL") < prompt.index("BR") < prompt.index("SR")
    assert result["research_plan"] == PLAN
    assert result["research_manager_context"]["section_chars"] == {k: len(v) for k, v in sections.items()}
    assert result["research_manager_context"]["prompt_chars"] == len(prompt)


def test_structured_retry_and_invalid_failure():
    llm = Mock()
    bound = llm.with_structured_output.return_value
    bound.invoke.side_effect = [{"recommendation": "not valid"}, PLAN]
    assert create_research_manager(llm)(state())["research_plan"] == PLAN
    assert bound.invoke.call_count == 2
    bound.invoke.side_effect = [{"recommendation": "not valid"}, {"recommendation": "not valid"}]
    with pytest.raises(RuntimeError, match="valid structured"):
        create_research_manager(llm)(state())


def test_preview_matches_production_builder_all_horizons(monkeypatch):
    from finbotagents.agents.analyst_support.market import findings as market
    monkeypatch.setattr(market, "run_market_findings", lambda s: state(s["analysis_horizon"])["market_key_findings"])
    result = CliRunner().invoke(app, ["research-context", "--ticker", "NVDA", "--date", "2026-06-10", "--horizon", "all", "--analysts", "market"])
    assert result.exit_code == 0, result.output
    for horizon in ("short_1m", "medium_3m", "long_12m"):
        source = {"analysis_horizon": horizon, "selected_analysts": ["market"], "market_key_findings": state(horizon)["market_key_findings"]}
        assert build_research_context(source)[0] in result.stdout
    assert "Preview excludes debate and memory" in result.stdout
    assert CliRunner().invoke(app, ["research-context", "--ticker", "NVDA", "--date", "2026-06-10", "--horizon", "bad"]).exit_code == 2
    assert CliRunner().invoke(app, ["research-context", "--ticker", "NVDA", "--date", "2026-06-10", "--horizon", "all", "--analysts", "bad"]).exit_code == 2


def test_reports_are_isolated_counted_and_cleaned(tmp_path):
    llm = Mock()
    llm.with_structured_output.return_value.invoke.return_value = PLAN
    result = create_research_manager(llm)(state())
    final = {**state(), **result}
    write_report_tree(final, "NVDA", tmp_path, html=False)
    folder = tmp_path / "NVDA" / "2026-06-10" / "medium_3m" / "research_manager"
    assert (folder / "analyst_context.md").read_text() == result["research_manager_context"]["analyst_context"]
    assert (folder / "debate_context.md").read_text() == result["research_manager_context"]["debate_context"]
    assert json.loads((folder / "research_plan.json").read_text()) == PLAN
    stats = json.loads((folder / "context_stats.json").read_text())
    assert stats["analyst_chars"] == len((folder / "analyst_context.md").read_text())
    assert stats["debate_chars"] == len((folder / "debate_context.md").read_text())
    assert "LESSON_NOT_CURRENT" not in json.dumps(stats)
    other = {**final, "analysis_horizon": "long_12m"}
    write_report_tree(other, "NVDA", tmp_path, html=False)
    assert (folder / "research_plan.json").exists()
    assert (tmp_path / "NVDA" / "2026-06-10" / "long_12m" / "research_manager" / "research_plan.json").exists()
    write_report_tree({"trade_date": "2026-06-10", "analysis_horizon": "medium_3m"}, "NVDA", tmp_path, html=False)
    assert not (folder / "research_plan.json").exists()


def test_graph_delivers_findings_to_manager(tmp_path, monkeypatch):
    from langchain_core.runnables import RunnableLambda

    from finbotagents.agents import schemas
    from tests.support.offline_graph import STRUCTURED, ScriptedModel

    captured = []
    original = ScriptedModel.with_structured_output
    def capture(self, schema, **kwargs):
        if schema is schemas.ResearchPlan:
            return RunnableLambda(lambda prompt: captured.append(prompt) or STRUCTURED[schema])
        return original(self, schema, **kwargs)
    monkeypatch.setattr(ScriptedModel, "with_structured_output", capture)
    # Exercise the actual compiled graph without any providers or researcher LLMs.
    from finbotagents.graph import setup
    def analyst(name):
        values = {"market": {"close": 123}, "fundamentals": {"guidance": {"status": "withdrawn"}},
                  "macro": {"cpi": {"mom_pct": 1.23}}, "news": {"instrument_news": {"article_count": 42}}}
        return lambda llm: lambda s: {name + "_report": "LONG_REPORT_" + name,
                                      name + "_key_findings": {"status": "available", "findings": values[name]}}
    for name in ("market", "fundamentals", "macro", "news"):
        monkeypatch.setattr(setup, "create_" + name + "_analyst", analyst(name))
    monkeypatch.setattr(setup, "create_researcher", lambda llm, side, phase: lambda s: {f"{side}_{phase}": f"{side}_{phase}_text"})
    monkeypatch.setattr(setup, "create_trader", lambda llm: lambda s: {"trader_investment_plan": "trader"})
    graph = setup.GraphSetup(ScriptedModel(), ScriptedModel()).setup_graph().compile()
    source = state()
    source["investment_debate_state"] = {"rounds": []}
    result = graph.invoke(source)
    assert len(captured) == 1
    for name in ("market", "fundamentals", "macro", "news"):
        assert "LONG_REPORT_" + name not in captured[0]
        assert result[name + "_key_findings"]["findings"]
    for evidence in ("close: 123", "withdrawn", "1.23", "article count: 42"):
        assert evidence in captured[0]
    assert result["research_plan"]["recommendation"] == "Buy"


def test_report_incomplete_and_invalid_plan_do_not_leave_old_files(tmp_path):
    llm = Mock()
    llm.with_structured_output.return_value.invoke.return_value = PLAN
    final = {**state(), **create_research_manager(llm)(state())}
    write_report_tree(final, "NVDA", tmp_path, html=False)
    directory = tmp_path / "NVDA" / "2026-06-10" / "medium_3m" / "research_manager"
    assert len(list(directory.iterdir())) == 4
    invalid = {**final, "research_plan": {"recommendation": "invented"}}
    with pytest.raises(ValueError):
        write_report_tree(invalid, "NVDA", tmp_path, html=False)
    assert list(directory.iterdir()) == []


def test_analyst_context_is_never_saved_without_report_writer(tmp_path):
    llm = Mock()
    llm.with_structured_output.return_value.invoke.return_value = PLAN
    create_research_manager(llm)(state())
    assert not list(tmp_path.iterdir())
