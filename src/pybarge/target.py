"""A deployment target with its resolved variables and SSH connection."""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from textwrap import dedent

from .transport import CommandResult, Transport

type Vars = Mapping[str, object]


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

    Playbooks receive ready-to-use targets. The private `_transport` argument
    connects each target to the controller's shared SSH and rsync operations.
    """

    name: str
    host: str
    group: str
    vars: Vars = field(repr=False)
    _transport: Transport = field(repr=False)
    timeout: float | None = None

    def command(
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
            RuntimeError: A checked command failed. Cancellation, local signal
                termination and SSH exit 255 raise even with `check=False`
                because the remote outcome may be unknown.
            UnicodeDecodeError: Standard output contains invalid UTF-8.

        Example:
            result = target.command(["cat", "app settings.txt"], cwd="~/app")
            settings = result.stdout
        """
        return self._transport.command(self.host, argv, cwd=cwd, check=check, input=input, timeout=self.timeout)

    def shell(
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
                exited with 255, was cancelled or was terminated by a signal.
            UnicodeDecodeError: Standard output contains invalid UTF-8.

        Example:
            result = target.shell('printf "%s" "$HOME"')
            home = result.stdout
        """
        return self.command(["sh", "-c", dedent(script)], cwd=cwd, check=check, input=input)

    def python(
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
            result = target.python("print(input().upper())", input="hello")
        """
        return self.command(["python3", "-I", "-c", dedent(script)], cwd=cwd, check=check, input=input)

    def rsync(self, src: str | os.PathLike[str], dest: str, *, extra_args: Sequence[str] = ()) -> bool:
        """Upload a local file or directory over SSH and report whether it changed.

        Transfers use archive mode and content checksums. Missing destination
        directories are created and extra files at the destination are kept.
        Both ends need rsync with `--mkpath` and `-s` support.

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

        Returns:
            True if rsync created the destination or updated files or
            metadata, otherwise False. An upload task can return this flag
            directly.

        Raises:
            TypeError: The source is not a text path, or options were
                supplied as a single string or contain a non-string value.
            ValueError: The source is empty or looks remote, the destination
                uses an unsupported path form, or an option is unsupported.
            TimeoutError: The transfer exceeded `target.timeout`. This limits
                total duration independently of rsync's `--timeout` I/O limit.
            OSError: The controller cannot start rsync.
            RuntimeError: The transfer failed or was cancelled. Files already
                written to the destination may remain there.

        Example:
            changed = target.rsync("dist/", "~/app/", extra_args=["--exclude=*.map"])
        """
        return self._transport.rsync(self.host, os.fspath(src), dest, extra_args=extra_args, timeout=self.timeout)
