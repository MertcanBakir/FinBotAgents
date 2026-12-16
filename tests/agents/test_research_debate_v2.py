from threading import Barrier, Lock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from finbotagents.agents.managers.research_manager import create_research_manager
from finbotagents.agents.researchers.common import create_researcher, render_debate
from tests.support.offline_graph import offline as offline


def state():
    return {"company_of_interest": "NVDA", "analysis_horizon": "medium_3m", "market_report": "market evidence", "macro_report": "macro evidence", "news_report": "news evidence", "fundamentals_report": "financial evidence", "investment_debate_state": {}}


def test_researcher_phases_and_report():
    prompts = []
    llm = Mock()
    llm.invoke.side_effect = lambda prompt: (prompts.append(prompt) or SimpleNamespace(content=f"answer-{len(prompts)}"))
    data = state()
    for phase in ("initial", "response", "update"):
        for side in ("bull", "bear"):
            data["investment_debate_state"].update(create_researcher(llm, side, phase)(data))
    debate = render_debate(data["investment_debate_state"])
    assert "answer-1" not in prompts[1]
    assert "answer-2" in prompts[2] and "answer-1" in prompts[3]
    assert "answer-4" in prompts[4] and "answer-3" in prompts[5]
    assert "market evidence" in prompts[2] and "market evidence" not in prompts[4]
    assert debate["bull_history"].index("answer-1") < debate["bull_history"].index("answer-4") < debate["bull_history"].index("answer-5")
    assert debate["bear_history"].index("answer-2") < debate["bear_history"].index("answer-3") < debate["bear_history"].index("answer-6")


@pytest.mark.parametrize("side", ["bull", "bear"])
@pytest.mark.parametrize("phase", ["initial", "response", "update"])
def test_empty_or_failed_call_fails(side, phase):
    data = state()
    data["investment_debate_state"] = {f"{s}_{p}": f"{s} {p}" for s in ("bull", "bear") for p in ("initial", "response")}
    llm = Mock()
    llm.invoke.return_value = SimpleNamespace(content=" ")
    with pytest.raises(ValueError, match="empty response"):
        create_researcher(llm, side, phase)(data)
    llm.invoke.side_effect = RuntimeError("provider failure")
    with pytest.raises(RuntimeError, match="provider failure"):
        create_researcher(llm, side, phase)(data)


def test_manager_accepts_incomplete_debate_without_inventing_messages():
    from tests.support.offline_graph import ScriptedModel
    result = create_research_manager(ScriptedModel())({"company_of_interest": "NVDA", "analysis_horizon": "medium_3m", "investment_debate_state": {"bull_initial": "thesis"}})
    assert result["research_plan"]["recommendation"] == "Buy"
    assert "thesis" in result["research_manager_context"]["debate_context"]
    assert "Bear initial" not in result["research_manager_context"]["debate_context"]


def test_parallel_stages_wait_for_both(tmp_path, monkeypatch, offline):
    from finbotagents.graph import setup
    from tests.support.offline_graph import TRADE_DATE, ScriptedModel, _graph

    barriers = {phase: Barrier(2, timeout=10) for phase in ("initial", "response", "update")}
    lock = Lock()
    completed = set()
    original = setup.create_researcher

    def factory(llm, side, phase):
        node = original(llm, side, phase)
        def wrapped(data):
            with lock:
                if phase == "response":
                    assert {("bull", "initial"), ("bear", "initial")} <= completed
                if phase == "update":
                    assert {("bull", "response"), ("bear", "response")} <= completed
            barriers[phase].wait()
            result = node(data)
            with lock:
                completed.add((side, phase))
            return result
        return wrapped

    monkeypatch.setattr(setup, "create_researcher", factory)
    result, _ = _graph(tmp_path, monkeypatch, ScriptedModel()).propagate("NVDA", TRADE_DATE)
    assert len(completed) == 6
    assert all(result["investment_debate_state"][f"{side}_{phase}"] for side in ("bull", "bear") for phase in barriers)


@pytest.mark.parametrize("failed_phase", ["initial", "response", "update"])
@pytest.mark.parametrize("failed_side", ["bull", "bear"])
def test_graph_stops_when_researcher_fails(tmp_path, monkeypatch, offline, failed_phase, failed_side):
    from finbotagents.graph import setup
    from tests.support.offline_graph import TRADE_DATE, ScriptedModel, _graph

    original = setup.create_researcher
    started = []
    def factory(llm, side, phase):
        node = original(llm, side, phase)
        def wrapped(data):
            started.append((side, phase))
            if side == failed_side and phase == failed_phase:
                raise RuntimeError("research failed")
            return node(data)
        return wrapped
    monkeypatch.setattr(setup, "create_researcher", factory)
    with pytest.raises(RuntimeError, match="research failed"):
        _graph(tmp_path, monkeypatch, ScriptedModel()).propagate("NVDA", TRADE_DATE)
    phases = ["initial", "response", "update"]
    assert all(phase not in phases[phases.index(failed_phase) + 1:] for _, phase in started)


@pytest.mark.parametrize("round_count", [1, 2])
def test_configured_rounds_run_and_render_in_order(tmp_path, monkeypatch, offline, round_count):
    from tests.support.offline_graph import TRADE_DATE, ScriptedModel, _graph
    graph = _graph(tmp_path, monkeypatch, ScriptedModel(), max_debate_rounds=round_count)
    result, _ = graph.propagate("NVDA", TRADE_DATE)
    debate = result["investment_debate_state"]
    assert len(debate["rounds"]) == round_count
    assert debate["count"] == 2 + 4 * round_count
    for side in ("bull", "bear"):
        report = debate[f"{side}_history"]
        assert "1." in report
        assert ("2." in report) == (round_count == 2)
    stats = {row["agent"]: row for row in result["agent_stats"]}
    assert stats["Bull Researcher"]["llm_calls"] == 1 + 2 * round_count
    assert stats["Bear Researcher"]["llm_calls"] == 1 + 2 * round_count


@pytest.mark.parametrize("side", ["bull", "bear"])
@pytest.mark.parametrize("phase", ["initial", "response", "update"])
def test_researcher_prompt_distinguishes_evidence_and_addresses_claim(side, phase):
    data = state()
    data["investment_debate_state"] = {
        f"{speaker}_{stage}": f"{speaker} {stage}"
        for speaker in ("bull", "bear") for stage in ("initial", "response")
    }
    llm = Mock()
    llm.invoke.return_value = SimpleNamespace(content="answer")
    create_researcher(llm, side, phase)(data)
    prompt = llm.invoke.call_args.args[0]
    assert "Missing evidence is not evidence of a decline or of an increase" in prompt
    assert "hypothetical risks or opportunities" in prompt
    assert "mention it briefly in the same sentence" in prompt
    assert "never invent or infer it" in prompt
    assert "do not add a separate sources list" in prompt
    if phase == "response":
        assert "specific opposing claim accurately" in prompt
        assert "same claim with evidence" in prompt
    if phase == "update":
        assert "which reasoning remains and why" in prompt
        assert "do not invent a change" in prompt


@pytest.mark.parametrize("side,opponent", [("bull", "bear"), ("bear", "bull")])
def test_later_objection_targets_opposing_thesis_with_own_prior_objections(side, opponent):
    data = state()
    data["investment_debate_state"] = {
        "bull_initial": "BULL INITIAL", "bear_initial": "BEAR INITIAL",
        "rounds": [
            {"bull_response": "BULL OBJECTION 1", "bear_response": "BEAR OBJECTION 1",
             "bull_update": "BULL REPLY 1", "bear_update": "BEAR REPLY 1"},
            {"bull_response": "BULL OBJECTION 2", "bear_response": "BEAR OBJECTION 2",
             "bull_update": "BULL REPLY 2", "bear_update": "BEAR REPLY 2"},
        ],
    }
    llm = Mock()
    llm.invoke.return_value = SimpleNamespace(content="answer")
    create_researcher(llm, side, "response")(data)
    prompt = llm.invoke.call_args.args[0]
    assert f"Opposing initial thesis: {opponent.upper()} INITIAL" in prompt
    for number in (1, 2):
        assert f"your objection: {side.upper()} OBJECTION {number}" in prompt
        assert f"Opponent's reply: {opponent.upper()} REPLY {number}" in prompt
    assert f"{opponent.upper()} OBJECTION 2" not in prompt
    assert "prioritize a decision-relevant claim" in prompt
    assert "material unresolved point" in prompt
    assert "no additional important objection" in prompt


def test_render_debate_uses_turkish_headings():
    from finbotagents.dataflows.config import run_config

    debate = {
        "bull_initial": "bull thesis", "bear_initial": "bear thesis",
        "bull_response": "bull objection", "bear_response": "bear objection",
        "bull_update": "bull update", "bear_update": "bear update",
    }
    with run_config({"output_language": "Turkish"}):
        rendered = render_debate(debate)
    bull = rendered["bull_history"]
    assert "### İlk tez\n\nbull thesis" in bull
    assert "### 1. Bear'ın itirazı\n\nbear objection" in bull
    assert "### 1. Bull'un görüşündeki değişiklik\n\nbull update" in bull
    assert "### 1. Bull'un itirazı\n\nbull objection" in rendered["bear_history"]
    assert "### 1. Bear'ın görüşündeki değişiklik\n\nbear update" in rendered["bear_history"]
