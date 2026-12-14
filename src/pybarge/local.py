"""Run commands on the controller from a playbook or task."""

import os
from collections.abc import Sequence
from textwrap import dedent

from .transport import CommandResult, _execute, _validate_argv

__all__ = ["command", "shell"]


async def command(
    argv: Sequence[str],
    *,
    cwd: str | os.PathLike[str] | None = None,
    check: bool = True,
    input: str | None = None,
) -> CommandResult:
    """Run a local program with literal arguments and UTF-8 text input.

    The working directory applies only to this child process. Relative paths
    start in the controller's current directory. Nonzero exits raise unless
    `check=False`. Use the returned `CommandResult` to inspect both streams.
    """
    _validate_argv(argv)
    return await _execute(argv, remote=False, cwd=cwd, check=check, input=input)


async def shell(
    script: str,
    *,
    cwd: str | os.PathLike[str] | None = None,
    check: bool = True,
    input: str | None = None,
) -> CommandResult:
    """Run a dedented script with the controller's POSIX shell.

    Use `command` for literal arguments. Pass data through `input` to
    keep it separate from the shell source.
    """
    return await command(["sh", "-c", dedent(script)], cwd=cwd, check=check, input=input)
