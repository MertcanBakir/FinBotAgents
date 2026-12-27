"""Private, per-invocation working files for the live CLI."""

from pathlib import Path
from tempfile import mkdtemp

from finbotagents.service.errors import redact_text

_TOOL_FIELDS = {"ticker", "symbol", "date", "start_date", "end_date", "interval", "period"}


class RunWriter:
    def __init__(self, parent: Path):
        parent.mkdir(parents=True, exist_ok=True)
        self.directory = Path(mkdtemp(prefix="run-", dir=parent))

    def message(self, timestamp, kind, content):
        line = redact_text(f"{timestamp} [{kind}] {content}")
        with (self.directory / "message_tool.log").open("a", encoding="utf-8") as log:
            log.write(" ".join(line.splitlines()) + "\n")

    def tool(self, timestamp, name, args):
        fields = ", ".join(
            f"{key}={value}"
            for key, value in args.items()
            if key in _TOOL_FIELDS and isinstance(value, (str, int, float))
        )
        self.message(timestamp, "Tool Call", f"{name}({fields})")

    def section(self, name, content):
        # MessageBuffer accepts only sections registered for the selected analysts.
        if not name.isidentifier():
            raise ValueError("Invalid report section")
        path = self.directory / "reports" / f"{name}.md"
        path.parent.mkdir(exist_ok=True)
        text = "\n".join(map(str, content)) if isinstance(content, list) else str(content)
        path.write_text(redact_text(text), encoding="utf-8")
