"""Inspect the messages received by the model after evidence assembly."""
import importlib
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, SystemMessage

from tests.support.offline_graph import TRADE_DATE, offline as offline


@pytest.mark.parametrize("name", ["market", "news", "macro", "fundamentals"])
def test_analyst_brief_is_text_without_trade_request(name, offline):
    module = importlib.import_module(f"finbotagents.agents.analysts.{name}_analyst")
    model = Mock()
    model.invoke.return_value = AIMessage(content="Report")
    node = getattr(module, f"create_{name}_analyst")(model)
    node({"company_of_interest": "NVDA", "trade_date": TRADE_DATE, "analysis_horizon": "medium_3m"})
    assert model.invoke.called
    for call in model.invoke.call_args_list:
        brief = call.args[0][0]
        assert isinstance(brief, SystemMessage)
        assert isinstance(brief.content, str) and brief.content.strip()
        assert not brief.content.lstrip().startswith(("('", '("'))
        assert "FINAL TRANSACTION PROPOSAL" not in brief.content.upper()
