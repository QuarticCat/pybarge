"""A deployment target with its resolved variables and SSH connection."""

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from textwrap import dedent

from . import _remote, transport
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
    """Changes and warnings shared by all attempts for one target and task."""

    changed: bool = False
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True, eq=False)
class Target:
    """One deployment target with its resolved settings and SSH connection.

    Several targets may use the same SSH account and run concurrently. Give
    each target its own paths or coordinate writes to shared resources.

    Attributes:
        name: Unique logical identifier used to select the target and label
            its results. This can differ from the SSH destination.
        host: Hostname or OpenSSH alias. Configure the login user, port,
            identity and jump hosts in the controller's SSH configuration.
        group: Name of the single inventory group that owns this target.
        vars: Read-only view of the settings resolved by the inventory.
            Target values override group defaults, which override global
            defaults. All reserved keys are excluded.
            Nested objects may be shared across targets. Avoid modifying them.
        timeout: Seconds the controller waits for each SSH or rsync operation,
            including connection time. Each call gets its own limit. The
            default `None` imposes no time limit. A timeout stops the local
            process group, but the remote command may still be running.
        retries: Extra attempts for the entire task after an exception.
            Defaults to zero. Task overrides apply to the target passed to
            `Run.each` and leave the inventory values in `Run.targets` intact.
        retry_delay: Seconds between attempts. Defaults to five.
        changed: Whether any task has recorded a change during this run.
        failed: Whether the target has failed and will skip later tasks.
    """

    name: str
    host: str
    group: str
    vars: Vars = field(repr=False)
    timeout: float | None = None
    retries: int = 0
    retry_delay: float = 5

    # dataclasses.replace shares the run state and initializes fresh task state.
    _state: _TargetState = field(default_factory=_TargetState, kw_only=True, repr=False)
    _task: _TaskState = field(default_factory=_TaskState, init=False, repr=False)

    @property
    def changed(self) -> bool:
        """True once a change is recorded, even if this target later fails."""
        return self._state.changed

    @property
    def failed(self) -> bool:
        """True after a task fails on this target with no retries left."""
        return self._state.failed

    def mark_changed(self, changed: bool = True) -> None:
        """Record a change for this target in the current `Run.each` task.

        Call this after a command changes the target. `rsync` and `cron`
        record their changes automatically. The task keeps its own change
        flag across retries. `target.changed` reflects the entire run.

        Args:
            changed: Mark the task as changed when true. Passing `False`
                leaves any earlier change intact.

        Example:
            result = await target.command(["./configure"])
            target.mark_changed(result.stdout.strip() == "changed")
        """
        self._task.changed |= changed
        self._state.changed |= changed

    def warn(self, message: str) -> None:
        """Record a warning alongside this target's current task result.

        Call this inside a task passed to `Run.each`. The runner prints the
        messages in call order, including when the task subsequently fails.
        Each message counts toward the warning total in the recap.

        Args:
            message: Diagnostic text for the operator. Output is condensed to
                a single line of up to 400 characters. Omit secrets.

        Returns:
            None. Warnings leave the change flag and target eligibility intact.

        Example:
            if "owner" not in target.vars:
                target.warn("No owner configured for this deployment")
        """
        self._task.warnings.append(message)

    async def command(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        check: bool = True,
        input: str | None = None,
    ) -> CommandResult:
        """Run a program over SSH with each argument quoted for the remote shell.

        Args:
            argv: Nonempty sequence of strings, starting with the program name.
                Pass each argument separately. Spaces, globs, `~` and `$HOME`
                in arguments stay literal. Use `shell` for shell expressions.
            cwd: Remote working directory for this invocation only. Use an
                absolute path, `~` or `~/...`. With `None`, the command starts
                in the SSH session's initial directory. A failed directory
                change prevents the program from running.
            check: Raise on a nonzero exit by default. Set to `False` to inspect
                expected failures through `CommandResult.returncode`.
            input: Text to send to stdin as UTF-8, with no newline added.
                The default `None` gives the command an empty input stream.

        Returns:
            A `CommandResult` with the exit status and both captured streams.
            Output retains trailing newlines.

        Raises:
            TypeError: `argv` is not a nonempty sequence of strings. A bare
                string or a one-shot iterator is invalid.
            ValueError: The working directory uses an unsupported path form.
            TimeoutError: The operation exceeded `target.timeout`, even with
                `check=False`. The remote outcome is unknown.
            OSError: The controller cannot start the SSH client.
            RuntimeError: A checked command failed. Local signal termination
                and SSH exit 255 raise even with `check=False`
                because the remote outcome may be unknown.
            UnicodeDecodeError: Standard output contains invalid UTF-8.

        Example:
            result = await target.command(["cat", "app settings.txt"], cwd="~/app")
            settings = result.stdout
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
        """Run a script with the remote POSIX shell using `sh -c`.

        Args:
            script: Shell source. Common leading indentation is removed so
                multiline scripts can follow the indentation of the playbook.
                The shell interprets variables, pipes and redirections. Pass
                untrusted values as literal arguments to `command` or via stdin.
            cwd: Remote working directory for the entire script. Use an absolute
                path, `~` or `~/...`. With `None`, keep the initial SSH directory.
            check: Raise on a nonzero script exit by default. Set to `False` to
                inspect it. By default the shell can continue past a failing
                command, so make failure handling explicit inside the script.
            input: UTF-8 text available to the script on stdin, exactly as
                supplied. The default `None` provides an empty input stream.

        Returns:
            A `CommandResult` containing the script's exit status, stdout and
            stderr. The script itself is passed separately from stdin.

        Raises:
            ValueError: The working directory uses an unsupported path form.
            TimeoutError: The entire script exceeded `target.timeout`, even
                with `check=False`. The remote outcome is unknown.
            OSError: The controller cannot start the SSH client.
            RuntimeError: The script failed with checking enabled, or SSH
                exited with 255 or was terminated by a signal.
            UnicodeDecodeError: Standard output contains invalid UTF-8.

        Example:
            result = await target.shell('printf "%s" "$HOME"')
            home = result.stdout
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

        Uses `python3 -I -c` in isolated mode. Imports ignore the working
        directory, user site-packages and Python environment variables.

        Args:
            script: Python source with common leading indentation removed.
                The source appears in process arguments. Pass secrets and
                untrusted data through stdin.
            cwd: Remote working directory, as for `command`.
            check: Raise on a nonzero exit by default. Set to `False` to
                inspect the script's exit status.
            input: UTF-8 text sent to stdin without adding a newline.

        Returns:
            A `CommandResult` with the same output and error handling as
            `command`. The target timeout applies to the entire script.

        Example:
            result = await target.python("print(input().upper())", input="hello")
        """
        return await self.command(["python3", "-I", "-c", dedent(script)], cwd=cwd, check=check, input=input)

    async def rsync(self, src: str | os.PathLike[str], dest: str, *, extra_args: Sequence[str] = ()) -> None:
        """Upload a local file or directory over SSH.

        Transfers use archive mode and content checksums. Missing destination
        directories are created and extra files at the destination are kept.
        Both ends need rsync with `--mkpath` and `-s` support.
        Creating the destination or updating files or metadata automatically
        marks the task and target as changed.

        Args:
            src: Local path as a string or a path-like object such as
                `pathlib.Path`. Relative paths start in the controller's working
                directory. Use a string with a trailing slash to copy only a
                directory's contents. Without it, rsync copies the directory
                itself into an existing destination directory.
            dest: Remote path on this target. Use an absolute path, `~` or
                `~/...`. A leading tilde refers to the SSH user's home.
            extra_args: Optional sequence of complete rsync options. Supported
                flags are `-z` and `--compress`. Supply values in the same string
                for `--compress-level=`, `--timeout=`, `--bwlimit=`, `--include=`
                and `--exclude=`. Filters are applied in the order given.

        Raises:
            TypeError: The source is not a text path, or options were
                supplied as a single string or contain a non-string value.
            ValueError: The source is empty or looks remote, the destination
                uses an unsupported path form, or an option is unsupported.
            TimeoutError: The transfer exceeded `target.timeout`. This limits
                total duration independently of rsync's `--timeout` I/O limit.
            OSError: The controller cannot start rsync.
            RuntimeError: The transfer failed. Files already
                written to the destination may remain there.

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
        """Create, update or remove one named job in the SSH user's crontab.

        Installing a different crontab automatically marks the task and
        target as changed. Removing a missing job has no effect.

        Pybarge manages the exact `# pybarge-name=<name>` marker and the job
        immediately below it. Other entries are left in place. Calls sharing
        the same home directory serialize edits using `~/.pybarge-cron.lock`.
        Other crontab writers must cooperate with that lock to avoid lost edits.
        The remote account needs a writable home directory, Python 3.10+
        as `python3` and a Cronie-compatible `crontab`.

        Args:
            name: Nonempty, printable, single-line job identifier. Choose a
                unique name per account, for example `f"refresh-{target.name}"`.
                Changing the name creates a separate entry.
            schedule: Five space-separated cron fields or a supported alias
                such as `@daily`. Required when `present=True`. The remote
                crontab validates the schedule during installation.
            command: Nonempty, printable, single-line command in crontab syntax.
                Required when `present=True`. Use absolute paths or expand `$HOME`
                in the job's shell. Escape literal percent signs as required by cron.
            present: With the default `True`, ensure the named job has the given
                schedule and command. Set to `False` to remove it. Removal
                ignores both `schedule` and `command`.

        Raises:
            TypeError: The presence flag is not a boolean.
            ValueError: The name, schedule or command fails local validation.
            TimeoutError: The crontab edit, including the wait for the lock,
                exceeded `target.timeout`. This limit does not apply to the
                scheduled job itself.
            RuntimeError: The matching marker is duplicated or malformed, a
                remote operation fails, or the update result is unexpected.
            OSError: The controller cannot start the SSH client.

        Examples:
            # Install or update the job.
            job = f"refresh-{target.name}"
            await target.cron(name=job, schedule="0 8 * * *", command='cd "$HOME/app" && ./refresh')

            # Remove it in a later deployment.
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
