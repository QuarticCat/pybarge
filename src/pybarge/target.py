"""A deployment target with its resolved variables and SSH connection."""

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from textwrap import dedent

from . import _remote, output, transport
from .transport import CommandResult

_CRON_SCRIPT = files(_remote).joinpath("cron.py").read_text(encoding="utf-8")

type Vars = Mapping[str, object]


@dataclass(slots=True)
class _TargetState:
    """Cumulative outcome shared by the target and its task copies."""

    started: bool = False
    changed: bool = False
    failed: bool = False


@dataclass(slots=True)
class _TaskState:
    """Changes and messages shared by all attempts for one target and task."""

    changed: bool = False
    messages: list[output.Message] = field(default_factory=list)


@dataclass(frozen=True, slots=True, eq=False)
class Target:
    """One deployment target with resolved settings and an SSH destination.

    Targets sharing an SSH account can run concurrently. Give them separate
    paths or coordinate writes to shared resources.

    Attributes:
        name: Unique target name used for selection and reporting.
        host: Hostname or OpenSSH alias. Configure login details in SSH config.
        group: Inventory group containing this target.
        vars: Read-only application settings, excluding reserved keys.
            Nested objects may be shared across targets.
        timeout: Seconds per SSH or rsync call, including connection time.
            Defaults to `None` (unlimited). A timeout stops the local process
            group. The remote command may still be running.
        retries: Extra attempts for the whole task after an exception (default 0).
        retry_delay: Seconds between attempts (default 5).
    """

    name: str
    host: str
    group: str
    vars: Vars = field(repr=False)
    timeout: float | None = None
    retries: int = 0
    retry_delay: float = 5

    # copy.replace shares the run state and initializes fresh task state.
    _state: _TargetState = field(default_factory=_TargetState, kw_only=True, repr=False)
    _task: _TaskState = field(default_factory=_TaskState, init=False, repr=False)

    @property
    def changed(self) -> bool:
        """True if any task recorded a change this run, even if the target later fails."""
        return self._state.changed

    @property
    def failed(self) -> bool:
        """True if a task failed on this target with no retries left."""
        return self._state.failed

    def mark_changed(self, changed: bool = True) -> None:
        """Record a change for the current task and the whole run.

        Retries and calls with `changed=False` preserve earlier changes.

        Example:
            result = await target.command(["./configure"])
            target.mark_changed(result.stdout.strip() == "changed")
        """
        self._task.changed |= changed
        self._state.changed |= changed

    def info(self, message: str) -> None:
        """Show a message under the target's result without affecting the recap.

        Messages from all attempts appear in call order when the task finishes,
        even on failure.

        Args:
            message: Diagnostic text condensed to one line of up to 400 characters.
                Omit secrets.
        """
        self._task.messages.append(("INFO", message))

    def warn(self, message: str) -> None:
        """Report a warning without failing the target.

        Each warning counts in the recap. Message formatting and ordering
        follow `info`.
        """
        self._task.messages.append(("WARN", message))

    async def command(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        check: bool = True,
        input: str | None = None,
    ) -> CommandResult:
        """Run a program over SSH with literal arguments.

        Args:
            argv: Program and literal arguments. Use `shell` for expansion.
            cwd: Absolute remote path, `~` or `~/...`. Defaults to the SSH
                session's initial directory.
            check: Raise on nonzero exit. Set to `False` to inspect `.returncode`.
            input: UTF-8 stdin without an added newline. Defaults to empty.

        Raises:
            TypeError: Invalid arguments, including a bare string or iterator.
            ValueError: Unsupported working directory.
            TimeoutError: The call exceeded `target.timeout`.
            OSError: The controller could not start SSH.
            RuntimeError: A checked command failed. SSH exit 255 and signal
                termination always raise because the remote outcome is unknown.
            UnicodeDecodeError: Standard output contains invalid UTF-8.

        Example:
            result = await target.command(["cat", "app settings.txt"], cwd="~/app")
        """
        return await transport.command(self.host, argv, cwd=cwd, check=check, input=input, timeout=self.timeout)

    async def shell(
        self,
        script: str,
        *,
        cwd: str | None = None,
        check: bool = True,
        input: str | None = None,
    ) -> CommandResult:
        """Run a remote POSIX shell script with `sh -c`.

        Common indentation is removed from `script`. Pass untrusted data via
        `input`. The shell may continue after an error, so `check` only sees
        the final script status.

        Other parameters, results and exceptions follow `command`.

        Example:
            result = await target.shell('printf "%s" "$HOME"')
        """
        return await self.command(["sh", "-c", dedent(script)], cwd=cwd, check=check, input=input)

    async def python(
        self,
        script: str,
        *,
        cwd: str | None = None,
        check: bool = True,
        input: str | None = None,
    ) -> CommandResult:
        """Run a script with the remote Python 3.10+ interpreter.

        Isolated mode (`python3 -I -c`) ignores Python environment variables
        and excludes the working directory and user site-packages from imports.
        The dedented `script` appears in process arguments. Pass secrets
        and untrusted data via `input`.

        Other parameters, results and exceptions follow `command`.

        Example:
            result = await target.python("print(input().upper())", input="hello")
        """
        return await self.command(["python3", "-I", "-c", dedent(script)], cwd=cwd, check=check, input=input)

    async def rsync(self, src: str | os.PathLike[str], dest: str, *, extra_args: Sequence[str] = ()) -> None:
        """Upload a local file or directory over SSH with rsync.

        Uses archive mode and checksums. Creates missing directories and keeps
        extra destination files. Directory creation, file updates and metadata
        changes mark the task and target as changed. Both ends need `--mkpath`
        and `-s` support.

        Args:
            src: Local path relative to the controller's working directory or
                absolute. Use a string ending in `/` to copy directory contents.
                `pathlib.Path` drops the trailing slash.
            dest: Absolute remote path, `~` or `~/...`.
            extra_args: Ordered options. Use `-z`, `--compress` or a single
                `--option=value` string for each of `--compress-level`, `--timeout`,
                `--bwlimit`, `--include` and `--exclude`.

        Raises:
            TypeError: Invalid source type or option sequence.
            ValueError: Empty or remote source, unsupported destination or option.
            TimeoutError: Total transfer time exceeded `target.timeout`, independent
                of rsync's `--timeout` I/O limit.
            OSError: The controller could not start rsync.
            RuntimeError: Transfer failed. Files already written may remain.

        Example:
            await target.rsync("dist/", "~/app/", extra_args=["--exclude=*.map"])
        """
        changed = await transport.rsync(self.host, os.fspath(src), dest, extra_args=extra_args, timeout=self.timeout)
        self.mark_changed(changed)

    async def cron(
        self,
        *,
        name: str,
        schedule: str = "",
        command: str = "",
        present: bool = True,
    ) -> None:
        """Manage one named job in the SSH user's crontab.

        Requires a writable home, Python 3.10+ as `python3` and a Cronie-compatible
        `crontab`. Only the `# pybarge-name=<name>` marker and the following job
        are managed. A changed crontab marks the task and target as changed.
        Concurrent writers must share the `~/.pybarge-cron.lock` lock.

        Args:
            name: Job identifier unique per account.
            schedule: Five cron fields or an alias such as `@daily`.
            command: Shell command. Escape literal percent signs for cron.
            present: Set to `False` to remove the job, ignoring `schedule` and `command`.

        Raises:
            TypeError: The presence flag is not a boolean.
            ValueError: Invalid name, schedule or command.
            TimeoutError: The edit, including lock acquisition, exceeded
                `target.timeout`. The scheduled job has no such limit.
            RuntimeError: Duplicate or malformed marker, remote failure or
                unexpected response.
            OSError: The controller could not start SSH.

        Examples:
            job = f"refresh-{target.name}"
            await target.cron(name=job, schedule="0 8 * * *", command='cd "$HOME/app" && ./refresh')

            await target.cron(name=job, present=False)
        """
        if not name.strip() or not name.isprintable():
            raise ValueError("Expected a nonempty single-line cron name")
        if not isinstance(present, bool):
            raise TypeError("Expected a boolean for present")

        # Reject comments, assignments and extra lines before touching the table.
        job = ""
        if present:
            if not schedule.isprintable() or not re.fullmatch(r"@[a-zA-Z]+|[0-9*~]\S*(?: +\S+){4}", schedule):
                raise ValueError("Expected five cron fields or an @schedule")
            if not command.strip() or not command.isprintable():
                raise ValueError("Expected a nonempty single-line cron command")
            job = f"{schedule} {command}"

        # Keep the command out of the SSH argument list and the Python source.
        result = await self.python(_CRON_SCRIPT, input=json.dumps({"name": name, "job": job}))
        if result.stdout not in ("changed\n", "unchanged\n"):
            raise RuntimeError("Unexpected response while updating crontab")
        self.mark_changed(result.stdout == "changed\n")
