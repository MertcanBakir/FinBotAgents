import json
import subprocess
import sys

import pytest

from deploy.personal.check_coverage import main
from tests.support.paths import PROJECT_ROOT

SCRIPT = PROJECT_ROOT / "deploy/personal/check_coverage.py"


@pytest.mark.parametrize(
    ("lines", "branches", "expected"),
    [(90, 90, 0), (89, 90, 1), (90, 89, 1), (89, 89, 1)],
)
def test_separate_line_and_branch_thresholds(tmp_path, capsys, lines, branches, expected):
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps({"totals": {
        "num_statements": 100, "covered_lines": lines,
        "num_branches": 100, "covered_branches": branches,
    }}))
    assert main(str(report)) == expected
    output = capsys.readouterr().out.lower()
    assert "line" in output and "branch" in output


@pytest.mark.parametrize("totals", [{}, {"num_statements": 0, "covered_lines": 0,
                                        "num_branches": 0, "covered_branches": 0}])
def test_missing_or_empty_coverage_fails(tmp_path, totals):
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps({"totals": totals}))
    assert main(str(report)) != 0


def test_rounding_does_not_hide_a_below_threshold_result(tmp_path):
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps({"totals": {
        "num_statements": 10000, "covered_lines": 8999,
        "num_branches": 100, "covered_branches": 90,
    }}))
    assert main(str(report)) == 1


def test_cli_exit_status_blocks_below_threshold(tmp_path):
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps({"totals": {
        "num_statements": 100, "covered_lines": 90,
        "num_branches": 100, "covered_branches": 89,
    }}))
    result = subprocess.run([sys.executable, str(SCRIPT), str(report)], capture_output=True, text=True)
    assert result.returncode == 1
