"""Shared pytest fixtures that prevent CI hangs when API keys are absent."""

import os
import socket
import tempfile

import pytest

_API_KEY_ENV_VARS = (
    "OPENAI_API_KEY",
    "GOOGLE_API_KEY",
    "ANTHROPIC_API_KEY",
    "XAI_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENROUTER_API_KEY",
    "FRED_API_KEY",
    "FMP_API_KEY",
    "TIINGO_API_KEY",
    "ALPHA_VANTAGE_API_KEY",
)


# Mask credentials before dotenv and test modules are imported.
_deepseek_key = os.environ.get("DEEPSEEK_API_KEY")
for name in _API_KEY_ENV_VARS:
    os.environ[name] = "placeholder"

_test_home = tempfile.TemporaryDirectory(prefix="finbotagents-tests-")


def _blank_settings_overlay():
    """Blank every FINBOTAGENTS_* setting before the package is imported.

    The package loads .env on import and folds these variables into
    DEFAULT_CONFIG, so a contributor's own settings would become the defaults
    the suite asserts on. A blank value is still present, so load_dotenv leaves
    it alone, and the overlay reads it as unset. Tests of the overlay set their own.
    """
    from dotenv import dotenv_values, find_dotenv

    names = set(os.environ)
    for filename in (".env", ".env.enterprise"):
        names |= set(dotenv_values(find_dotenv(filename, usecwd=True)))
    for name in names:
        if name.startswith("FINBOTAGENTS_"):
            os.environ[name] = ""


_blank_settings_overlay()


def _own_file_locations():
    """Keep the suite's results, cache and memory log in a directory of its own.

    Set before the package is imported, whose defaults put them in the user's
    home: a test reading the user's cache would see what their runs fetched.
    """

    home = _test_home.name
    os.environ["FINBOTAGENTS_RESULTS_DIR"] = os.path.join(home, "logs")
    os.environ["FINBOTAGENTS_CACHE_DIR"] = os.path.join(home, "cache")
    os.environ["FINBOTAGENTS_MEMORY_LOG_PATH"] = os.path.join(home, "memory", "trading_memory.md")


_own_file_locations()


def pytest_addoption(parser):
    parser.addoption("--live-api", action="store_true", help="Allow paid model evaluations")


def pytest_configure(config):
    config.add_cleanup(_test_home.cleanup)
    # yfinance caches each symbol's time zone on disk, in the home directory
    # by default; the suite keeps it in a directory of its own.

    import yfinance

    yfinance.set_tz_cache_location(
        tempfile.mkdtemp(dir=_test_home.name, prefix="finbotagents-tests-yf-")
    )


@pytest.fixture(autouse=True)
def _no_network(request, monkeypatch):
    """Tests do not reach the network; one that must is marked integration."""
    if request.node.get_closest_marker("live_api"):
        if not request.config.getoption("--live-api"):
            pytest.skip("Paid calls require --live-api")
        if _deepseek_key:
            monkeypatch.setenv("DEEPSEEK_API_KEY", _deepseek_key)
        return
    if request.node.get_closest_marker("postgres"):
        return

    def refuse(*args, **kwargs):
        raise OSError(f"test tried to reach the network: {args[1:] or kwargs}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: refuse(None, *a))
    # yfinance's HTTP client is libcurl, which never touches Python's sockets.
    from curl_cffi import requests as curl_requests

    monkeypatch.setattr(curl_requests.Session, "request", refuse)
    monkeypatch.setattr(curl_requests.AsyncSession, "request", refuse)


@pytest.fixture(autouse=True)
def _isolate_config():
    """Reset the global dataflows config before and after each test.

    ``set_config`` merges (it never clears keys absent from the override), so a
    test that sets e.g. ``tool_vendors`` would otherwise leak into later tests
    and make routing behavior order-dependent. Replace the global outright so
    every test starts from a clean DEFAULT_CONFIG.
    """
    import copy

    import finbotagents.dataflows.config as config_module
    import finbotagents.default_config as default_config

    config_module._config = copy.deepcopy(default_config.DEFAULT_CONFIG)
    yield
    config_module._config = copy.deepcopy(default_config.DEFAULT_CONFIG)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    for item in items:
        if (
            not item.get_closest_marker("live_api")
            and not item.get_closest_marker("integration")
            and not item.get_closest_marker("unit")
        ):
            item.add_marker(pytest.mark.unit)


@pytest.fixture
def _at_a_terminal(monkeypatch):
    """Tests of the interactive steps run as if at a terminal; pytest's stdin is
    not one. A test of an unattended run sets isatty to False itself."""
    import sys

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)


@pytest.fixture(autouse=True)
def _own_cli_prefs(tmp_path, monkeypatch):
    """The CLI keeps the last run's selections in the user's home; tests keep theirs apart."""
    monkeypatch.setattr("cli.prefs._PREFS_PATH", tmp_path / "cli_prefs.json")
