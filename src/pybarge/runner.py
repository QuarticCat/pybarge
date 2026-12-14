"""Run one playbook task at a time with independent retries per input."""

import asyncio
import os
from collections import Counter
from collections.abc import Awaitable, Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from inspect import isasyncgen, isawaitable, iscoroutinefunction
from types import CoroutineType
from typing import Concatenate

from . import output
from .inventory import Inventory, Overrides, Settings, resolve, validate_retries, validate_retry_delay, validate_timeout
from .target import Target

_TASK = "__pybarge_task__"
_INHERIT = sentinel("_INHERIT")


class PlaybookError(Exception):
    """The playbook cannot continue safely."""


@dataclass(frozen=True, slots=True)
class _Task:
    """Explicit task overrides shared by all inputs."""

    title: str
    overrides: Overrides


def task[F: Callable[..., Awaitable[object]]](
    title: str,
    *,
    timeout: float | None | _INHERIT = _INHERIT,
    retries: int | _INHERIT = _INHERIT,
    retry_delay: float | _INHERIT = _INHERIT,
) -> Callable[[F], F]:
    """Give a task a title and configure remote timeouts and per-input retries.

    Each omitted setting inherits from the target, then its group, then
    the inventory. Local map inputs inherit only inventory retry settings.

    Args:
        title: Nonempty, printable, single-line text for the task heading.
            Without a decorator the runner uses the function name, falling
            back to the callable's class name.
        timeout: Positive, finite seconds for each SSH or rsync call on the
            target passed by `Run.each`. Omit to inherit the inventory limit
            or pass `None` to clear it. Local `Run.map` work has no time limit.
        retries: Extra attempts per target or distinct map input after an
            ordinary exception. Defaults to zero. Each attempt calls the
            whole function again, so only retry work that is safe to repeat.
            Returned values, including invalid ones, never trigger a retry.
        retry_delay: Seconds to wait between attempts. Defaults to 5.
            Zero allows an immediate retry.

    Returns:
        A decorator that sets metadata on the original function and
        returns the same function, preserving its signature and behavior.
        The runner prints the title once per nonempty task invocation.

    Raises:
        TypeError: A timeout, retry count or delay has an invalid type.
        ValueError: The title or timeout is invalid, the retry count is
            negative or the delay is negative or nonfinite.

    Example:
        @task("Check SSH access", timeout=10, retries=2, retry_delay=1)
        async def probe(target: Target) -> None:
            '''Check connectivity without changing the target.'''
            await target.command(["true"])
    """
    if not isinstance(title, str) or not title.strip() or not title.isprintable():
        raise ValueError("Task titles must be nonempty single-line strings")

    # Validate explicit options once, before applying them to individual targets.
    overrides: Overrides = {}
    if timeout is not _INHERIT:
        overrides["timeout"] = validate_timeout(timeout, "Task timeout")
    if retries is not _INHERIT:
        overrides["retries"] = validate_retries(retries, "retries")
    if retry_delay is not _INHERIT:
        overrides["retry_delay"] = validate_retry_delay(retry_delay, "retry_delay")

    def decorate(fn: F) -> F:
        """Store task settings on the original callable."""
        setattr(fn, _TASK, _Task(title, overrides))
        return fn

    return decorate


def _settings(fn: Callable[..., object]) -> _Task:
    """Validate the async callable and resolve its task settings."""
    if not iscoroutinefunction(fn) and not iscoroutinefunction(type(fn).__call__):
        raise TypeError("Expected an async task function")
    return getattr(fn, _TASK, None) or _Task(getattr(fn, "__name__", type(fn).__name__), {})


class Run:
    """Coordinate the tasks in a single playbook and track target outcomes.

    The CLI supplies a run to your playbook. In a Python program, create
    one from an inventory and call `recap()` when the playbook finishes.
    Await each task before starting the next one. Within a task, up to
    `os.process_cpu_count() or 1` attempts can run concurrently.

    Use `map` for shared work such as building a set of branches, then
    pass the results to `each` to deploy to individual targets.

    Attributes:
        targets: Initial selection in inventory order, including targets
            that later fail. A failed target skips subsequent `each` calls.
    """

    def __init__(self, inventory: Inventory, *, groups: Sequence[str] = (), targets: Sequence[str] = ()) -> None:
        """Select targets for one playbook run without opening SSH connections.

        Args:
            inventory: Mapping of groups to named targets. See `pybarge.inventory`
                for the supported settings. The entire inventory is validated
                before selection.
            groups: Group names or case-sensitive globs. An empty sequence
                includes every group. A single string is one selector.
            targets: Target names or case-sensitive globs. An empty sequence
                includes every target in the selected groups. A single string
                is one selector. SSH aliases do not participate in matching.

        Exact names take priority over globs. Matches within each filter
        are combined, then the two filters are intersected in inventory
        order. If nothing matches, `targets` is an empty tuple.

        Raises:
            TypeError: An inventory layer, key or setting has an invalid type.
            ValueError: An inventory entry is invalid or a target name is duplicated.

        Example:
            run = Run(inventory, groups=["production"], targets=["api-*"])
            await playbook(run)
            status = run.recap()
        """
        self._targets, self._defaults = resolve(inventory, groups, targets)
        self._map_failed = False
        self._warning_count = 0

    @property
    def targets(self) -> tuple[Target, ...]:
        """Return the original selection as a tuple in inventory order.

        The tuple includes failed targets and keeps separate entries for
        targets sharing an SSH alias. Read `target.changed` and `target.failed`
        here to inspect cumulative outcomes. Task overrides leave the
        original inventory settings intact.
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
            warnings: Sequence[str] = ()
            if isinstance(target, Target):
                target._state.started = True
                if error is not None:
                    target._state.failed = True
                elif target._task.changed:
                    status = "CHANGED"

                # Display only this task's warnings and count them once per run.
                warnings = target._task.warnings
                self._warning_count += len(warnings)
            reporter.result(key, status, error or "", warnings)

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

                # Collect warnings even when cancellation interrupts a retry delay.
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
        """Run a function concurrently on distinct inputs on the controller.

        Args:
            fn: Async function passed by position and called as
                `fn(item)` for each distinct key. Retries apply independently
                to each key. Return a resolved result, including `False`
                or `None`. Awaitables and async generators fail the task.
                Raise an exception to signal failure.
            items: Iterable of hashable keys passed by position. The runner
                consumes it before starting work and combines equal keys
                using dictionary semantics. Use short, non-sensitive keys
                because their string representations appear in the log.

        Returns:
            A dictionary of keys to results in order of first appearance,
            regardless of completion order. Empty input returns an empty
            dictionary and produces no task output. These results do not
            affect the change flags of individual targets.

        Raises:
            TypeError: The function is synchronous or an input is unhashable.
            pybarge.runner.PlaybookError: One or more calls failed. The runner
                waits for the other calls and records a failed run. No partial
                dictionary is returned.

        Example:
            artifacts = await run.map(build, ["main", "stable", "main"])
            # Both builds have finished and the two results are ready to use.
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
        """Run one task concurrently on every target that has not failed.

        Args:
            fn: Async function passed by position and called as
                `fn(target, *args, **kwargs)`. Return `None` on success or
                raise an exception to fail the target. Use `target.mark_changed()`
                for changes made by commands. `target.rsync()` and `target.cron()`
                record changes automatically.
            *args: Additional positional arguments passed after each target.
                All calls receive the same objects. Avoid shared mutations.
            **kwargs: Keyword arguments forwarded to every invocation of `fn`.

        Returns:
            None. Inspect `changed` and `failed` on the targets in `run.targets`
            for cumulative results. Each task reports its own changes across
            all attempts. An empty selection produces no output.

            After retries are exhausted, a failed target skips future `each`
            calls. Other targets continue, including those on the same host.
            Coordinate concurrent writes to shared resources.

        Raises:
            TypeError: The task function is synchronous.
            pybarge.runner.PlaybookError: All selected targets failed in this
                or earlier tasks, or a task returned a value other than `None`.
                A bad return value aborts the task even if other targets succeeded.

        Example:
            async def check(target: Target, filename: str) -> None:
                '''Check for a required file.'''
                await target.command(["test", "-f", filename], cwd="~/app")

            await run.each(check, "app.conf")
            failed = [t.name for t in run.targets if t.failed]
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
        """Print the current target totals to stderr and return the run status.

        Each target counts once. Failure takes precedence over any recorded
        change, and a change takes precedence over an unchanged result. A
        target with no recorded outcome counts as not started. Warnings count
        separately and leave the exit status unchanged.

        The CLI prints this summary automatically when the playbook exits.

        Returns:
            1 if any target or `map` task failed, otherwise 0. Local map
            inputs never count as targets. Printing the recap preserves the
            accumulated state.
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
