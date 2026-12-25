"""Run a small reproducible mutation panel in isolated Python interpreters."""

import subprocess
import sys
from pathlib import Path

MUTATIONS = [
    ("day > date.fromisoformat", "day >= date.fromisoformat"),
    ("stop < entry if buy else stop > entry", "stop <= entry if buy else stop >= entry"),
    ("entry - atr if buy else entry + atr", "entry + atr if buy else entry - atr"),
    ('"resistance" if buy else "support"', '"support" if buy else "resistance"'),
]


def pytest_sessionstart(session):
    # Loaded after conftest has isolated credentials. Never edit production files.
    from finbotagents.agents.trader import pricing

    old, new = MUTATIONS[int(sys.argv[2])]
    source = Path(pricing.__file__).read_text()
    if old not in source:
        raise ValueError(f"Mutation target changed: {old}")
    exec(compile(source.replace(old, new), pricing.__file__, "exec"), vars(pricing))


def main():
    import pytest

    args = ["-q", "-x", "--tb=no", "tests/agents/test_trader_pricing.py"]
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        return pytest.main(args, plugins=[sys.modules[__name__]])
    if pytest.main(args) != 0:
        return 2
    survivors = []
    for i, (old, new) in enumerate(MUTATIONS):
        result = subprocess.run(
            [sys.executable, "-m", "tests.support.mutation", "--child", str(i)],
            timeout=90,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            survivors.append(new)
        elif (
            result.returncode != 1
            or "FAILED tests/agents/test_trader_pricing.py" not in result.stdout
        ):
            raise RuntimeError(result.stdout + result.stderr)
        print(old, "->", new, "survived" if result.returncode == 0 else "killed")
    return int(bool(survivors))


if __name__ == "__main__":
    sys.exit(main())
