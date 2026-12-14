"""Local commands, non-interactive OpenSSH commands and one-way rsync transfers."""

import asyncio
import os
import re
import shlex
import signal
import subprocess
from collections.abc import Generator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from threading import Lock

_SSH = ("ssh", "-T", "-o", "BatchMode=yes")

# Match rsync's eleven-character %i records. A leading dot can still
# indicate a metadata update, but nine unchanged attributes are a no-op.
_CHANGE = re.compile(
    r"^DEPLOY:(?!\..[. ?]{9}$)[<>ch.][fdLDS]"
    r"(?:\+{9}|[.c?][.s?][.tT?][.p?][.o?][.g?][.unb?][.a?][.x?])$",
    re.MULTILINE,
)

# Creating the destination with --mkpath can be the only change, with no %i record.
_CREATED = re.compile(r"^created (?:directory |[1-9][0-9]* director(?:y|ies) for ).+$", re.MULTILINE)

# Accept complete options that leave the transport and change records intact.
_EXTRA = re.compile(r"-z|--compress|--(?:timeout|bwlimit|compress-level|include|exclude)=.+")


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Captured result of one command, including both output streams.

    Attributes:
        returncode: Exit status of the program or SSH. Zero normally means success.
            Nonzero statuses are available when `check=False`. For remote operations,
            SSH status 255 or signal termination always raises an error.
        stdout: Standard output decoded as UTF-8, including trailing newlines.
            Invalid UTF-8 raises `UnicodeDecodeError` during capture.
        stderr: Standard error, including SSH diagnostics for remote commands.
            Invalid UTF-8 is replaced. Successful commands can write here.

    The exit status alone cannot tell whether the target changed. Use the
    command's output or a separate check to determine what changed.
    """

    returncode: int
    stdout: str
    stderr: str


def _from_home(path: str) -> bool:
    """Distinguish home-relative paths from absolute paths."""
    if path.startswith("/"):
        return False
    if path == "~" or path.startswith("~/"):
        return True
    raise ValueError("Remote paths must be absolute or start with ~ or ~/")


def _signal(child: asyncio.subprocess.Process | subprocess.Popen[bytes], sig: signal.Signals) -> None:
    """Signal the local process group if it is still running."""
    with suppress(ProcessLookupError):
        os.killpg(child.pid, sig)


def _validate_argv(argv: Sequence[str]) -> None:
    """Require separate arguments for both local and remote commands."""
    if not isinstance(argv, Sequence) or isinstance(argv, str) or not argv:
        raise TypeError("Expected a non-empty sequence of string arguments")
    if not all(isinstance(arg, str) for arg in argv):
        raise TypeError("Command arguments must be strings")


def _check_exit(program: str, code: int, stderr: bytes, *, remote: bool, check: bool) -> None:
    """Report uncertain remote outcomes even when exit checking is disabled."""
    unknown = remote and (code == 255 or code < 0)
    if not unknown and (code == 0 or not check):
        return

    # Keep command arguments, stdin and stdout out of diagnostics.
    message = f"{program} exited {code}"
    if unknown:
        message += " (outcome unknown)"
    summary = " ".join(stderr[:512].decode("utf-8", "replace").split())
    detail = "".join(char for char in summary if char.isprintable())
    raise RuntimeError(f"{message}: {detail}" if detail else message)


async def _execute(
    args: Sequence[str],
    *,
    remote: bool,
    cwd: str | os.PathLike[str] | None = None,
    timeout: float | None = None,
    check: bool = True,
    input: str | None = None,
) -> CommandResult:
    """Own one local process group, including the SSH child of rsync."""
    data = input.encode() if input is not None else None

    # Create a separate process group without invoking a local shell.
    spawn = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *args,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL if data is None else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            process_group=0,
        )
    )

    # Keep the child handle even if cancellation arrives during process creation.
    try:
        child = await asyncio.shield(spawn)
    except asyncio.CancelledError:
        child = await spawn
        _signal(child, signal.SIGKILL)
        await child.communicate()
        raise

    # Keep draining both pipes while stopping the group, even with large output.
    streams = asyncio.create_task(child.communicate(data))
    try:
        async with asyncio.timeout(timeout):
            stdout, stderr = await asyncio.shield(streams)
    except TimeoutError:
        _signal(child, signal.SIGKILL)
        await streams
        raise TimeoutError(f"{args[0]} timed out after {timeout}s (outcome unknown)") from None

    # Give interrupted commands a second to stop before forcing the group down.
    except asyncio.CancelledError:
        _signal(child, signal.SIGTERM)
        try:
            async with asyncio.timeout(1):
                await asyncio.shield(streams)
        except TimeoutError, asyncio.CancelledError:
            _signal(child, signal.SIGKILL)
            await streams
        raise

    # A pipe error can end communication while the process is still running.
    except BaseException:
        _signal(child, signal.SIGKILL)
        await child.wait()
        raise

    # Check the exit status before decoding potentially invalid output.
    code = await child.wait()
    _check_exit(args[0], code, stderr, remote=remote, check=check)
    return CommandResult(code, stdout.decode(), stderr.decode(errors="replace"))


class Transport:
    """Track local subprocesses for one deployment."""

    def __init__(self) -> None:
        """Track active subprocesses and cancellation for this deployment."""
        self._lock = Lock()
        self._cancelled = False
        self._children: set[subprocess.Popen[bytes]] = set()

    def cancel(self) -> None:
        """Stop local process groups, including the SSH child of rsync."""
        with self._lock:
            self._cancelled = True
            children = tuple(self._children)

        # Send signals to all active groups before waiting for any child.
        for child in children:
            _signal(child, signal.SIGTERM)
        for child in children:
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                _signal(child, signal.SIGKILL)
                child.wait()

    @contextmanager
    def _process(self, args: list[str], *, stdin: int) -> Generator[subprocess.Popen[bytes]]:
        """Track a child during communication and reap it on exit."""
        # Hold the lock until the new child is visible to cancel().
        with self._lock:
            if self._cancelled:
                raise RuntimeError("Deployment cancelled")

            # A separate group lets us signal rsync and its SSH child together.
            child = subprocess.Popen(
                args,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                process_group=0,
            )
            self._children.add(child)

        # Stop the entire group before Popen waits if communication is interrupted.
        with child:
            try:
                yield child
            except BaseException:
                _signal(child, signal.SIGKILL)
                raise
            finally:
                with self._lock:
                    self._children.remove(child)
                    cancelled = self._cancelled

        if cancelled:
            raise RuntimeError("Deployment cancelled")

    def _execute(
        self, args: list[str], *, timeout: float | None, check: bool = True, input: str | None = None
    ) -> CommandResult:
        """Run a cancellable command and keep transport failures fatal."""
        data = input.encode() if input is not None else None

        stdin = subprocess.DEVNULL if data is None else subprocess.PIPE
        with self._process(args, stdin=stdin) as child:
            try:
                stdout, stderr = child.communicate(data, timeout=timeout)
            except subprocess.TimeoutExpired:
                raise TimeoutError(f"{args[0]} timed out after {timeout}s (outcome unknown)") from None

        code = child.returncode
        _check_exit(args[0], code, stderr, remote=True, check=check)
        return CommandResult(code, stdout.decode(), stderr.decode(errors="replace"))

    def command(
        self,
        host: str,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        check: bool = True,
        input: str | None = None,
        timeout: float | None = None,
    ) -> CommandResult:
        """Quote argv for the remote login shell and capture both streams."""
        _validate_argv(argv)

        # Only the working directory supports home expansion.
        command = shlex.join(argv)
        if cwd is not None:
            directory = '"${HOME:?}"' + shlex.quote(cwd[1:]) if _from_home(cwd) else shlex.quote(cwd)
            command = f"cd {directory} && {command}"
        return self._execute([*_SSH, host, command], check=check, input=input, timeout=timeout)

    def rsync(
        self, host: str, src: str, dest: str, *, extra_args: Sequence[str] = (), timeout: float | None = None
    ) -> bool:
        """Push a local path and report file or metadata changes on success."""
        if not src or ":" in src.partition("/")[0]:
            raise ValueError("Expected a local rsync source path")
        if isinstance(extra_args, str):
            raise TypeError("Pass rsync options as a sequence of strings")
        extra_args = tuple(extra_args)
        for option in extra_args:
            if not _EXTRA.fullmatch(option):
                raise ValueError(f"Unsupported rsync option: {option!r}")

        # Joining retains the trailing slash and avoids collapsing symlink/..
        # components. Secluded arguments protect the remote path from its shell.
        source = os.path.join(os.getcwd(), src)
        options = ["--archive", "--checksum", "--mkpath", "-s", "--out-format=DEPLOY:%i"]

        # Resolve ~ in the same SSH session, even if the login shell changed directories.
        if _from_home(dest):
            options.append('--rsync-path=cd "${HOME:?}" && exec rsync')
            dest = "." + dest[1:]

        # Use the same OpenSSH options as a remote command.
        rsh = f"--rsh={shlex.join(_SSH)}"
        args = ["rsync", *options, *extra_args, rsh, "--", source, f"{host}:{dest}"]
        stdout = self._execute(args, timeout=timeout).stdout
        return bool(_CHANGE.search(stdout) or _CREATED.search(stdout))
