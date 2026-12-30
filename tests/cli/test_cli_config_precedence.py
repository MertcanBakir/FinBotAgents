"""CLI config precedence for environment overrides."""

from unittest import mock

import pytest

import cli.main as m
import cli.run as cli_run

# Minimal selections dict shaped like get_user_selections()'s return value.
SELECTIONS = {
    "analysis_horizon": "medium_3m",
    "research_depth": 5,
    "quick_think_llm": "gpt-5.4-mini",
    "deep_think_llm": "gpt-5.5",
    "backend_url": None,
    "llm_provider": "openai",
    "google_thinking_level": None,
    "openai_reasoning_effort": None,
    "anthropic_effort": None,
    "output_language": "English",
}


@pytest.mark.unit
def test_cli_runs_have_independent_vendor_settings():
    first = cli_run._build_run_config(SELECTIONS)
    second = cli_run._build_run_config(SELECTIONS)
    assert first["tool_vendors"] is not second["tool_vendors"]
    assert first["data_vendors"] is not cli_run.DEFAULT_CONFIG["data_vendors"]


def test_research_depth_sets_rounds_without_env(monkeypatch):
    monkeypatch.delenv("FINBOTAGENTS_MAX_DEBATE_ROUNDS", raising=False)
    cfg = cli_run._build_run_config(SELECTIONS)
    assert cfg["max_debate_rounds"] == 5


def test_env_round_counts_win_over_selection(monkeypatch):
    monkeypatch.setenv("FINBOTAGENTS_MAX_DEBATE_ROUNDS", "2")
    # DEFAULT_CONFIG already reflects the env (applied at import); emulate that.
    patched = dict(cli_run.DEFAULT_CONFIG, max_debate_rounds=2)
    with mock.patch.object(cli_run, "DEFAULT_CONFIG", patched):
        cfg = cli_run._build_run_config(SELECTIONS)
    assert cfg["max_debate_rounds"] == 2  # env value, not research_depth=5


@pytest.mark.unit
def test_environment_round_count_is_announced(capsys, monkeypatch):
    """An environment override is shown to the user."""

    monkeypatch.setenv("FINBOTAGENTS_MAX_DEBATE_ROUNDS", "1")
    printed = []
    monkeypatch.setattr(m.console, "print", lambda *a, **k: printed.append(str(a[0]) if a else ""))

    cli_run._build_run_config({
        "ticker": "NVDA", "analysis_date": "2026-09-01", "analysis_horizon": "medium_3m", "asset_type": "stock",
        "analysts": [], "research_depth": 5, "llm_provider": "openai",
        "quick_think_llm": "gpt-5.6-luna", "deep_think_llm": "gpt-5.6",
        "backend_url": None, "output_language": "English",
    })

    assert any("FINBOTAGENTS_MAX_DEBATE_ROUNDS" in line for line in printed), printed


@pytest.mark.unit
def test_a_tier_s_thinking_setting_survives_a_main_provider_that_has_none(monkeypatch):
    """A run on Google with an OpenAI tier (#1440): the run's selections carry no
    OpenAI reasoning effort, so the configured one must reach that tier."""
    monkeypatch.setitem(cli_run.DEFAULT_CONFIG, "openai_reasoning_effort", "high")
    monkeypatch.setitem(cli_run.DEFAULT_CONFIG, "anthropic_effort", "low")
    cfg = cli_run._build_run_config({**SELECTIONS, "llm_provider": "google", "google_thinking_level": "high"})
    assert (cfg["openai_reasoning_effort"], cfg["anthropic_effort"], cfg["google_thinking_level"]) == \
        ("high", "low", "high")


@pytest.mark.parametrize("depth", [1, 2, 3, 5])
def test_each_selected_depth_applies_to_research(monkeypatch, depth):
    monkeypatch.delenv("FINBOTAGENTS_MAX_DEBATE_ROUNDS", raising=False)
    cfg = cli_run._build_run_config({**SELECTIONS, "research_depth": depth})
    assert cfg["max_debate_rounds"] == depth
