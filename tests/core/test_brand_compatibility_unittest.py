import os
import unittest
from unittest.mock import patch

from finbotagents.default_config import build_default_config


class FinBotAgentsNamingTests(unittest.TestCase):
    def test_finbotagents_is_the_python_package(self):
        import finbotagents
        from finbotagents.graph import FinBotAgentsGraph

        self.assertTrue(finbotagents.__version__)
        self.assertEqual(FinBotAgentsGraph.__name__, "FinBotAgentsGraph")

    def test_old_environment_variable_is_ignored(self):
        with patch.dict(os.environ, {"TRADINGAGENTS_LLM_PROVIDER": "legacy"}, clear=True):
            self.assertEqual(build_default_config()["llm_provider"], "openai")

    def test_finbotagents_environment_variable_is_used(self):
        with patch.dict(os.environ, {"FINBOTAGENTS_LLM_PROVIDER": "google"}, clear=True):
            self.assertEqual(build_default_config()["llm_provider"], "google")

    def test_old_graph_alias_is_not_exported(self):
        import finbotagents.graph as graph
        import finbotagents.graph.trading_graph as module

        self.assertFalse(hasattr(graph, "TradingAgentsGraph"))
        self.assertFalse(hasattr(module, "TradingAgentsGraph"))
