"""Run one playbook task at a time with independent retries per input."""

import asyncio
import os
from collections import Counter
from collections.abc import Awaitable, Callable, Hashable, Iterable, Mapping, Sequence
from copy import replace
from dataclasses import dataclass
from inspect import isasyncgen, isawaitable, iscoroutinefunction
from types import CoroutineType
from typing import Any, Concatenate

from . import output
from .inventory import Inventory, Settings, resolve, validate_options
from .target import Target

_TASK = "__pybarge_task__"
_INHERIT = sentinel("_INHERIT")


class PlaybookError(Exception):
    """The playbook cannot continue safely."""


@dataclass(frozen=True, slots=True)
class _Task:
    """Explicit task overrides shared by all inputs."""

    title: str
    overrides: dict[str, Any]


def _default_title(fn: Callable[..., object]) -> str:
    """Use the function name or the class name of a callable instance."""
    return getattr(fn, "__name__", type(fn).__name__)


def task[F: Callable[..., Awaitable[object]]](
    title: str | None = None,
    *,
    timeout: float | None | _INHERIT = _INHERIT,
    retries: int | _INHERIT = _INHERIT,
    retry_delay: float | _INHERIT = _INHERIT,
) -> Callable[[F], F]:
    """Set a task's display title and execution options.

    Omitted options inherit from the target, group, then inventory.
    `Run.map` inherits only inventory retry settings.

    Args:
        title: Display heading. Defaults to the function or class name.
        timeout: Positive seconds per SSH or rsync call in `Run.each`.
            Use `None` to clear a limit. Local work has no timeout.
        retries: Extra attempts per target or distinct input (default 0).
            Exceptions retry the entire function. Invalid returns never retry.
        retry_delay: Nonnegative seconds between attempts (default 5).

    Raises:
        ValueError: The title is invalid.
        msgspec.ValidationError: An execution option is invalid.

    Example:
        @task("Check SSH access", timeout=10, retries=2, retry_delay=1)
        async def probe(target: Target) -> None:
            await target.command(["true"])
    """
    if title is not None and (not isinstance(title, str) or not title.strip() or not title.isprintable()):
        raise ValueError("Task titles must be nonempty single-line strings")

    # Keep only explicit fields so defaults never overwrite inherited settings.
    options = {"timeout": timeout, "retries": retries, "retry_delay": retry_delay}
    explicit = {key: value for key, value in options.items() if value is not _INHERIT}
    settings = validate_options(explicit, title or "@task")
    overrides = {key: getattr(settings, key) for key in explicit}

    def decorate(fn: F) -> F:
        """Store task settings on the original callable."""
        setattr(fn, _TASK, _Task(title or _default_title(fn), overrides))
        return fn

    return decorate


def _settings(fn: Callable[..., object]) -> _Task:
    """Validate the async callable and resolve its task settings."""
    if not iscoroutinefunction(fn) and not iscoroutinefunction(type(fn).__call__):
        raise TypeError("Expected an async task function")
    return getattr(fn, _TASK, None) or _Task(_default_title(fn), {})


class Run:
    """Coordinate one playbook run.

    The CLI passes a `Run` to `playbook(run)`. Await each step before starting
    the next. Each step runs up to `os.process_cpu_count() or 1` calls at once.
    """

    def __init__(self, inventory: Inventory, *, groups: Sequence[str] = (), targets: Sequence[str] = ()) -> None:
        """Select targets in inventory order without connecting to them.

        Args:
            inventory: Group and target mapping. See `pybarge.inventory`.
                Validation covers the entire inventory before filtering.
            groups: Group names or case-sensitive globs. Defaults to all groups.
            targets: Target names or case-sensitive globs within those groups.
                Defaults to all targets. SSH aliases do not participate.

        Each filter accepts a single string or a sequence. Exact names take
        priority over globs. Matches within each filter are combined.

        Raises:
            TypeError: An inventory layer or key has an invalid type.
            ValueError: A name, SSH alias or reserved key is invalid, or a target name is duplicated.
            msgspec.ValidationError: An execution option is invalid.

        Example:
            run = Run(inventory, groups=["production"], targets=["api-*"])
        """
        self._targets, self._defaults = resolve(inventory, groups, targets)
        self._map_failed = False
        self._warning_count = 0

    @property
    def targets(self) -> tuple[Target, ...]:
        """Original selection in inventory order, including failed targets.

        Targets retain their inventory settings and cumulative `changed`
        and `failed` flags.
        """
        return self._targets

    async def _run_task[K: Hashable, R](
        self,
        reporter: output.TaskOutput[K],
        inputs: Mapping[K, Target | Settings],
        work: Callable[[K], Awaitable[R]],
        results: dict[K, R] | None = None,
    ) -> None:
        """Give each input an independent retry budget and report it once."""
        slots = asyncio.Semaphore(os.process_cpu_count() or 1)

        def report(key: K, error: str | None = None) -> None:
            """Only target outcomes and warnings contribute to the target recap."""
            status = "OK" if error is None else "FAILED"
            target = inputs[key]
            messages: Sequence[output.Message] = ()
            if isinstance(target, Target):
                target._state.started = True
                if error is not None:
                    target._state.failed = True
                elif target._task.changed:
                    status = "CHANGED"

                messages = target._task.messages

            # Count warnings once across all attempts for this input.
            self._warning_count += reporter.result(key, status, error or "", messages)

        async def execute(key: K, settings: Target | Settings) -> None:
            """Release the slot before sleeping so other inputs can make progress."""
            started = False
            for attempt in range(settings.retries + 1):
                try:
                    if attempt:
                        reporter.retry(key, attempt, settings.retries)
                        await asyncio.sleep(settings.retry_delay)
                    async with slots:
                        started = True
                        result = await work(key)

                # Keep messages even when cancellation interrupts a retry delay.
                except asyncio.CancelledError:
                    if started:
                        report(key, "Cancelled")
                    raise

                # Ordinary failures do not cancel sibling tasks.
                except Exception as exc:  # noqa: BLE001
                    if attempt == settings.retries:
                        report(key, output.error_summary(exc))
                    continue

                # Invalid returns never retry. Close accidentally returned coroutines.
                if isinstance(result, CoroutineType):
                    result.close()

                # Map tasks return resolved values. Target tasks must return None.
                if results is not None:
                    if isawaitable(result) or isasyncgen(result):
                        report(key, "Expected a resolved task result")
                        return
                    results[key] = result
                elif result is not None:
                    report(key, "Expected None from a target task")
                    raise PlaybookError(f"Invalid task return on {key}, expected None")
                report(key)
                return

        # Abort siblings on a script error and expose the original playbook error.
        with reporter.display():
            try:
                async with asyncio.TaskGroup() as group:
                    for key, settings in inputs.items():
                        group.create_task(execute(key, settings))
            except* PlaybookError as exc:
                raise exc.exceptions[0] from None

    async def map[K: Hashable, R](self, fn: Callable[[K], Awaitable[R]], items: Iterable[K], /) -> dict[K, R]:
        """Run `fn(item)` concurrently on the controller for each distinct input.

        Args:
            fn: Async function returning a resolved value, including `None`.
                Each input retries independently on exceptions. Returning an
                awaitable or async generator fails that input.
            items: Hashable keys, collected before execution. Keys appear
                in the log, so keep them short and free of secrets.

        Returns:
            Results keyed by input in first-seen order.

        Raises:
            TypeError: The function is synchronous or a key is unhashable.
            pybarge.runner.PlaybookError: At least one input failed. The runner
                waits for all inputs and discards partial results.

        Example:
            artifacts = await run.map(build, ["main", "stable", "main"])
            await run.each(upload, artifacts)
        """
        settings = _settings(fn)
        keys = dict.fromkeys(items, replace(self._defaults, **settings.overrides))
        if not keys:
            return {}

        # Wait for every distinct input before failing a partial build.
        unit = "item" if len(keys) == 1 else "items"
        reporter = output.TaskOutput(settings.title, f"{len(keys)} {unit}", keys)
        results: dict[K, R] = {}
        await self._run_task(reporter, keys, fn, results)
        if failed := len(keys) - len(results):
            self._map_failed = True
            raise PlaybookError(f"{settings.title} failed for {failed} of {len(keys)} inputs")
        return {key: results[key] for key in keys}

    async def each[**P](
        self,
        fn: Callable[Concatenate[Target, P], Awaitable[None]],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> None:
        """Run `fn(target, *args, **kwargs)` concurrently on eligible targets.

        An empty selection skips the task. Targets retry independently
        and skip later tasks on failure.

        Args:
            fn: Async task. Return `None` on success or raise on failure.

        Raises:
            TypeError: The task function is synchronous.
            pybarge.runner.PlaybookError: All selected targets failed, or a
                task returned a non-`None` value.

        Example:
            async def check(target: Target, filename: str) -> None:
                await target.command(["test", "-f", filename], cwd="~/app")

            await run.each(check, "app.conf")
        """
        if not self.targets:
            return

        # Each target gets fresh task state shared across retries.
        settings = _settings(fn)
        active = {t.name: replace(t, **settings.overrides) for t in self.targets if not t.failed}

        # Keep the original selection as the denominator across tasks.
        if not active:
            raise PlaybookError("No remaining targets")
        reporter = output.TaskOutput(settings.title, f"{len(active)}/{len(self.targets)}", active, format_key=str)
        await self._run_task(reporter, active, lambda name: fn(active[name], *args, **kwargs))
        if all(t.failed for t in active.values()):
            raise PlaybookError("All targets failed")

    def recap(self) -> int:
        """Print target totals to stderr and return the run's exit status.

        Each target counts once. Failure takes precedence over changes.
        Warnings count separately and leave the exit status unchanged.

        Returns:
            1 if any target or `map` task failed, otherwise 0.
        """
        counts: Counter[str] = Counter()
        for target in self.targets:
            if target.failed:
                counts["FAILED"] += 1
            elif target.changed:
                counts["CHANGED"] += 1
            elif target._state.started:
                counts["OK"] += 1

        output.recap(len(self.targets), counts, self._warning_count)
        return int(bool(counts["FAILED"]) or self._map_failed)
