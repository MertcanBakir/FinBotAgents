"""Importing the example entry point must never start an analysis."""

import runpy
from unittest.mock import patch

from tests.support.paths import PROJECT_ROOT


def test_importing_main_does_not_run_analysis():
    with patch("examples.basic_analysis.main") as main:
        runpy.run_path(str(PROJECT_ROOT / "main.py"), run_name="imported_main")
    main.assert_not_called()


def test_running_main_invokes_example():
    with patch("examples.basic_analysis.main") as main:
        runpy.run_path(str(PROJECT_ROOT / "main.py"), run_name="__main__")
    main.assert_called_once_with()
