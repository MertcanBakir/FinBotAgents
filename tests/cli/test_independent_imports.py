"""Fresh-process imports detect dependency cycles and import-time side effects."""

import os
import subprocess
import sys

import pytest

from tests.support.paths import PROJECT_ROOT

MODULES = [
    'finbotagents.graph.runner', 'finbotagents.graph.state_log',
    'cli.main', 'cli.prompts', 'cli.model_selection', 'cli.provider_selection',
    'cli.validation', 'cli.display', 'cli.display_buffer', 'cli.styles',
    'cli.selection_helpers', 'cli.run_writer', 'cli.reports', 'finbotagents.memory.limits', 'finbotagents.returns',
    'finbotagents.agents.managers.research_debate_context',
    'finbotagents.agents.managers.research_context',
    'finbotagents.agents.analyst_support.research_formatting',
    'finbotagents.agents.analyst_support.fundamentals.presentation',
    'finbotagents.agents.analyst_support.market.presentation',
    'finbotagents.agents.analyst_support.macro.presentation',
    'finbotagents.agents.analyst_support.news.presentation',
    'finbotagents.dataflows.vendors.sec_parsing',
    'finbotagents.dataflows.vendors.sec_tables',
    'finbotagents.service.backend.repositories',
    'finbotagents.service.backend.repositories.catalog',
    'finbotagents.service.backend.repositories.connections',
    'finbotagents.service.backend.repositories.live',
    *('finbotagents.agents.analyst_support.' + name for name in (
        'fundamentals', 'fundamentals.evidence', 'fundamentals.findings',
        'fundamentals.data', 'fundamentals.cash_flow', 'fundamentals.growth',
        'fundamentals.guidance', 'fundamentals.liquidity', 'fundamentals.quarterly',
        'fundamentals.reasons', 'fundamentals.valuation', 'market', 'market.evidence',
        'market.calculations', 'market.findings', 'macro', 'macro.evidence',
        'macro.findings', 'news', 'news.deduplication', 'news.findings',
        'news.insider_sales', 'news.rendering',
    )),
]

GUARD = '''
import builtins, importlib, os, sys
sys.dont_write_bytecode = True
def audit(event, args):
    if event in ('socket.connect', 'socket.bind', 'subprocess.Popen', 'os.system'):
        raise AssertionError('import attempted ' + event)
    if event == 'open' and len(args) > 1:
        mode = args[1]
        if isinstance(mode, str) and any(x in mode for x in 'wax+'):
            raise AssertionError('import attempted file write')
sys.addaudithook(audit)
builtins.input = lambda *a: (_ for _ in ()).throw(AssertionError('import prompted'))
for name in sys.argv[1:]:
    importlib.import_module(name)
'''


@pytest.mark.slow
@pytest.mark.import_check
@pytest.mark.parametrize('modules', [(name,) for name in MODULES] + [
    ('cli.model_selection', 'cli.prompts'), ('cli.prompts', 'cli.model_selection'),
    ('finbotagents.agents.analyst_support.market.findings', 'finbotagents.agents.analyst_support.market.evidence'),
], ids=lambda modules: "-".join(modules))
def test_independent_imports(modules, tmp_path):
    env = os.environ.copy()
    env.update(HOME=str(tmp_path), PYTHONDONTWRITEBYTECODE='1', FINBOTAGENTS_RESULTS_DIR=str(tmp_path / 'results'),
               FINBOTAGENTS_CACHE_DIR=str(tmp_path / 'cache'))
    result = subprocess.run([sys.executable, '-c', GUARD, *modules], cwd=PROJECT_ROOT,
                            env=env, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, f'{modules}: exit {result.returncode}: {result.stderr}'
