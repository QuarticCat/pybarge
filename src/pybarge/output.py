"""Ordered task output for live terminals and plain logs."""

import os
import subprocess
from collections.abc import Callable, Generator, Hashable, Iterable, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from typing import Literal

from rich.cells import cell_len
from rich.console import Console, Group
from rich.live import Live
from rich.text import Text

type Message = tuple[Literal["INFO", "WARN"], str]

# Let Rich detect stderr. NO_COLOR also disables bold and dim styling.
console = Console(
    stderr=True,
    color_system=None if "NO_COLOR" in os.environ else "auto",
    soft_wrap=True,
    markup=False,
    highlight=False,
)
_STYLES = {
    "PENDING": "dim",
    "RETRY": "yellow",
    "CHANGED": "yellow",
    "OK": "green",
    "FAILED": "bold red",
    "INFO": "cyan",
    "WARN": "bold yellow",
}


def label(value: object, limit: int = 100) -> str:
    """Format a value as a bounded, printable single line."""
    text = " ".join(str(value).split())[:limit]
    return "".join(char for char in text if char.isprintable())


def error_summary(exc: BaseException) -> str:
    """Keep command arguments and captured stdout out of the log."""
    if isinstance(exc, subprocess.CalledProcessError):
        return f"Command exited with status {exc.returncode}"
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"Command timed out after {exc.timeout}s"
    return label(exc, 400) or type(exc).__name__


def error(message: str) -> None:
    """Print a playbook error to stderr."""
    console.print(Text.assemble(("Error  ", "bold red"), message))


class TaskOutput[K: Hashable]:
    """Keep one row per input, even when two display labels are identical."""

    def __init__(self, title: str, count: str, keys: Iterable[K], *, format_key: Callable[[K], str] = label) -> None:
        """Reserve rows in input order and print the heading once."""
        self._labels = {key: format_key(key) for key in keys}
        self._width = max(cell_len(name) for name in self._labels.values())
        self._results: dict[K, Text] = {}
        self._retries: dict[K, str] = {}
        console.print(Text.assemble((f"--> {title}", "bold cyan"), (f"  ({count})", "dim")))

        # Reserve room for the widest status. Final logs keep the full labels.
        self._live: Live | None = None
        self._live_width = min(self._width, console.width - len("    []  CHANGED  WARN"))
        if console.is_interactive and len(self._labels) < console.height and self._live_width > 0:
            self._rows = {key: self._line(key, "PENDING", self._live_width) for key in self._labels}
            self._live = Live(
                Group(*self._rows.values()),
                console=console,
                auto_refresh=False,
                transient=True,
                redirect_stdout=False,
                redirect_stderr=False,
            )

    @contextmanager
    def display(self) -> Generator[None]:
        """Replace the live block with complete results, including on interruption."""
        try:
            with self._live or nullcontext():
                yield
        finally:
            # Cancelled inputs can leave gaps before completed results.
            for key in self._labels:
                if key in self._results:
                    console.print(self._results[key])
            console.print()

    def _line(self, key: K, status: str, width: int, warn: bool = False) -> Text:
        """Align literal labels without interpreting brackets as Rich markup."""
        name = Text(self._labels[key])
        name.truncate(width, overflow="ellipsis")
        padding = " " * (width - name.cell_len + 2)
        line = Text.assemble((f"    [{name.plain}]", "bold"), padding)

        # A warning can accompany either a change or a failure.
        if warn and status == "OK":
            status = "WARN"
        line.append(status, _STYLES[status])
        if warn and status != "WARN":
            line.append("  WARN", _STYLES["WARN"])
        return line

    def _refresh(self, key: K, status: str, warn: bool = False) -> None:
        """Keep each live row one line high until the final report includes details."""
        if self._live:
            self._rows[key] = self._line(key, status, self._live_width, warn)
            self._live.update(Group(*self._rows.values()), refresh=True)

    def retry(self, key: K, number: int, limit: int) -> None:
        """Show the pending retry without recording an intermediate failure."""
        self._retries[key] = f"  (retry {number}/{limit})"
        self._refresh(key, "RETRY")

    def result(self, key: K, status: str, detail: str = "", messages: Sequence[Message] = ()) -> int:
        """Save the final result and return its warning count for the recap."""
        warnings = sum(level == "WARN" for level, _ in messages)
        self._refresh(key, status, bool(warnings))

        # Keep messages in call order and distinguish levels even in plain logs.
        line = self._line(key, status, self._width, bool(warnings))
        if key in self._retries:
            line.append(self._retries[key], "dim")
        for level, message in messages:
            line.append(f"\n      {level}  ", _STYLES[level])
            line.append(label(message, 400))
        if detail:
            line.append(f"\n      {detail}", "red")
        self._results[key] = line
        return warnings


def recap(total: int, counts: Mapping[str, int], warnings: int = 0) -> None:
    """Summarize all selected targets, including those that never started."""
    unit = "target" if total == 1 else "targets"
    line = Text.assemble(("--> Recap", "bold cyan"), (f"  ({total} {unit})", "dim"))
    for status, label in (
        ("CHANGED", "changed"),
        ("OK", "unchanged"),
        ("FAILED", "failed"),
    ):
        count = counts.get(status, 0)
        line.append(f"  {count} {label}", _STYLES[status] if count else "dim")

    # Targets skipped by an aborted task may have no result yet.
    if missing := total - sum(counts.values()):
        line.append(f"  {missing} not started", "dim")
    if warnings:
        unit = "warning" if warnings == 1 else "warnings"
        line.append(f"  {warnings} {unit}", "bold yellow")
    console.print(line)
