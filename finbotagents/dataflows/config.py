from contextlib import contextmanager
from contextvars import Context, ContextVar, copy_context
from copy import deepcopy

import finbotagents.default_config as default_config

# The config of the run in progress. A graph binds its own for the length of a
# run, so the data tools it calls read that graph's vendors even when several
# graphs share a process. LangGraph carries the context into tool calls.
_run_config: ContextVar[dict | None] = ContextVar("finbotagents_run_config", default=None)


def _run_settings(config: dict) -> dict:
    """Apply overrides to fresh defaults, merging vendor maps one level deep."""
    base = deepcopy(default_config.DEFAULT_CONFIG)
    for key, value in deepcopy(config).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            base[key].update(value)
        else:
            base[key] = value
    return base


@contextmanager
def run_config(config: dict):
    """Serve ``config``, over the defaults, to every read made inside the block."""
    token = _run_config.set(_run_settings(config))
    try:
        yield
    finally:
        _run_config.reset(token)


def run_config_context(config: dict) -> Context:
    """A context serving ``config``, over the defaults, to every read run in it.

    For a run that yields between steps, where a ``run_config`` block would
    stay open in the caller's context while it holds the results.
    """
    context = copy_context()
    context.run(_run_config.set, _run_settings(config))
    return context


def get_config() -> dict:
    """Return an independent copy of the active settings or the defaults."""
    scoped = _run_config.get()
    return deepcopy(default_config.DEFAULT_CONFIG if scoped is None else scoped)
