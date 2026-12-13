"""Run one parallel task at a time and report results from the control thread."""

import os
from collections import Counter
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, replace
from heapq import heappop, heappush
from inspect import isasyncgen, isawaitable
from itertools import count
from queue import Empty, SimpleQueue
from threading import TIMEOUT_MAX
from time import monotonic
from types import CoroutineType
from typing import Concatenate

from . import output
from .inventory import Inventory, Settings, resolve, validate_retries, validate_retry_delay, validate_timeout
from .target import Target
from .transport import Transport

_TASK = "__pybarge_task__"
_INHERIT = sentinel("_INHERIT")


class PlaybookError(Exception):
    """The playbook cannot continue safely."""


@dataclass(frozen=True, slots=True)
class _Task:
    """Explicit task overrides shared by all inputs."""

    title: str
    timeout: float | None | _INHERIT = _INHERIT
    retries: int | _INHERIT = _INHERIT
    retry_delay: float | _INHERIT = _INHERIT

    def apply[T: (Target, Settings)](self, base: T) -> T:
        """Apply only explicit overrides, keeping the inventory unchanged."""
        if self.timeout is _INHERIT and self.retries is _INHERIT and self.retry_delay is _INHERIT:
            return base
        return replace(
            base,
            timeout=base.timeout if self.timeout is _INHERIT else self.timeout,
            retries=base.retries if self.retries is _INHERIT else self.retries,
            retry_delay=base.retry_delay if self.retry_delay is _INHERIT else self.retry_delay,
        )


def task[F: Callable[..., object]](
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
        def probe(target: Target) -> bool:
            '''Check connectivity without changing the target.'''
            target.command(["true"])
            return False
    """
    if not isinstance(title, str) or not title.strip() or not title.isprintable():
        raise ValueError("Task titles must be nonempty single-line strings")

    # Validate explicit options before resolving inherited values per input.
    if timeout is not _INHERIT:
        validate_timeout(timeout, "Task timeout")
    if retries is not _INHERIT:
        validate_retries(retries, "retries")
    if retry_delay is not _INHERIT:
        validate_retry_delay(retry_delay, "retry_delay")

    def decorate(fn: F) -> F:
        """Store task settings on the original callable."""
        setattr(fn, _TASK, _Task(title, timeout, retries, retry_delay))
        return fn

    return decorate


def _settings(fn: Callable[..., object]) -> _Task:
    """Use the callable's name and default settings for undecorated tasks."""
    return getattr(fn, _TASK, None) or _Task(getattr(fn, "__name__", type(fn).__name__))


class Run:
    """Coordinate the tasks in a single playbook and track target outcomes.

    The CLI supplies a run to your playbook. In a Python program, create
    one from an inventory and call `recap()` when the playbook finishes.
    Task calls wait for all workers. Within a task, inputs run in parallel
    with up to `os.process_cpu_count() or 1` workers.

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
            playbook(run)
            status = run.recap()
        """
        self._transport = Transport()
        self._targets, self._defaults = resolve(inventory, groups, targets, self._transport)
        self._status: dict[str, str] = {}
        self._map_failed = False
        self._warning_count = 0

    @property
    def targets(self) -> tuple[Target, ...]:
        """Return the original selection as a tuple in inventory order.

        The tuple includes failed targets and keeps separate entries for
        targets sharing an SSH alias. Use it to derive inputs for the whole
        selection. Use `each` to operate on the targets still eligible to run.
        """
        return self._targets

    def _run_task[K: Hashable, R](
        self,
        reporter: output.TaskOutput[K],
        inputs: Mapping[K, Target | Settings],
        work: Callable[[K], R],
        report: Callable[[K, Future[R]], None],
    ) -> None:
        """Schedule attempts and report each input once on the control thread."""
        pending: dict[Future[R], tuple[K, int]] = {}
        completed = SimpleQueue[Future[R]]()
        delayed: list[tuple[float, int, Future[R]]] = []
        sequence = count()

        def submit(key: K, attempt: int) -> None:
            """Queue one attempt and wake the controller on completion."""
            future = pool.submit(work, key)
            pending[future] = key, attempt
            future.add_done_callback(completed.put)

        # Each input starts with its own retry budget.
        with reporter.display(), ThreadPoolExecutor(max_workers=os.process_cpu_count() or 1) as pool:
            try:
                for key in inputs:
                    submit(key, 0)

                # Requeue due retries without occupying workers during the delay.
                while pending:
                    timeout = None
                    if delayed:
                        remaining = delayed[0][0] - monotonic()
                        if remaining <= 0:
                            _, _, previous = heappop(delayed)
                            key, attempt = pending.pop(previous)
                            submit(key, attempt + 1)
                            continue
                        timeout = min(remaining, TIMEOUT_MAX)

                    # A timeout wakes the controller to check the next deadline.
                    try:
                        future = completed.get(timeout=timeout)
                    except Empty:
                        continue

                    # Different delays can reorder retries. Break deadline ties in insertion order.
                    key, attempt = pending[future]
                    settings = inputs[key]
                    if attempt < settings.retries and isinstance(future.exception(), Exception):
                        deadline = monotonic() + settings.retry_delay
                        heappush(delayed, (deadline, next(sequence), future))
                        reporter.retry(key, attempt + 1, settings.retries)
                        continue
                    del pending[future]
                    report(key, future)

            # Stop queued work and subprocesses before waiting for active workers.
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)
                self._transport.cancel()
                for future, (key, _) in pending.items():
                    if not future.cancelled():
                        with suppress(PlaybookError):
                            report(key, future)
                raise

    def map[K: Hashable, R](self, fn: Callable[[K], R], items: Iterable[K], /) -> dict[K, R]:
        """Run a function concurrently on distinct inputs on the controller.

        Args:
            fn: Synchronous function passed by position and called as
                `fn(item)` for each distinct key. Retries apply independently
                to each key. Return a synchronous result, including `False`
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
            TypeError: An input cannot be used as a dictionary key.
            pybarge.runner.PlaybookError: One or more calls failed. The runner
                waits for the other calls and records a failed run. No partial
                dictionary is returned.

        Example:
            artifacts = run.map(build, ["main", "stable", "main"])
            # Both builds have finished and the two results are ready to use.
            run.each(upload, artifacts)
        """
        settings = _settings(fn)
        keys = dict.fromkeys(items, settings.apply(self._defaults))
        if not keys:
            return {}

        # Collect results by key so completion order never changes the return order.
        results: dict[K, R] = {}
        unit = "item" if len(keys) == 1 else "items"
        reporter = output.TaskOutput(settings.title, f"{len(keys)} {unit}", keys)

        def report(key: K, future: Future[R]) -> None:
            """Save successful results and display only the input labels."""
            try:
                result = future.result()
            except Exception as exc:  # noqa: BLE001 - Report all item failures before aborting the task.
                reporter.result(key, "FAILED", output.error_summary(exc))
                return

            # Check the result even when a decorator hides an async function.
            if isawaitable(result) or isasyncgen(result):
                if isinstance(result, CoroutineType):
                    result.close()
                reporter.result(key, "FAILED", "Expected a synchronous task function")
                return
            results[key] = result
            reporter.result(key, "OK")

        self._run_task(reporter, keys, fn, report)
        if failed := len(keys) - len(results):
            self._map_failed = True
            raise PlaybookError(f"{settings.title} failed for {failed} of {len(keys)} inputs")
        return {key: results[key] for key in keys}

    def each[**P](
        self,
        fn: Callable[Concatenate[Target, P], bool],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> dict[str, bool]:
        """Run one task concurrently on every target that has not failed.

        Args:
            fn: Synchronous function passed by position and called as
                `fn(target, *args, **kwargs)`. Return `True` for a change or
                `False` for success without a change. Raise an exception to
                report a failure for this target.
            *args: Additional positional arguments passed after each target.
                All workers receive the same objects. Avoid shared mutations.
            **kwargs: Keyword arguments forwarded to every invocation of `fn`.

        Returns:
            A dictionary mapping successful target names to their change flags
            for this task, in inventory order. A later `False` does not erase
            an earlier change from the final recap. An empty initial selection
            returns an empty dictionary and produces no task output.

            After any retries, an ordinary exception excludes that target
            from the result and future `each` calls. Other targets continue,
            including those on the same host. Coordinate concurrent writes
            to shared resources.

        Raises:
            pybarge.runner.PlaybookError: All selected targets failed in this
                or earlier tasks, or a task returned a value other than a boolean.
                A bad return value aborts the task even if other targets succeeded.

        Example:
            def check(target: Target, filename: str) -> bool:
                '''Check for a required file.'''
                target.command(["test", "-f", filename], cwd="~/app")
                return False

            results = run.each(check, "app.conf")
        """
        if not self.targets:
            return {}

        # Keep overrides local to this task and collect warnings from the same targets.
        settings = _settings(fn)
        active = {t.name: settings.apply(t) for t in self.targets if self._status.get(t.name) != "FAILED"}

        # Keep the original selection as the denominator across tasks.
        if not active:
            raise PlaybookError("No remaining targets")
        results: dict[str, bool] = {}
        title = settings.title
        reporter = output.TaskOutput(title, f"{len(active)}/{len(self.targets)}", active, format_key=str)

        def report(name: str, future: Future[bool]) -> None:
            """Record the outcome and exclude failed targets from later tasks."""
            # Drain this target's warnings before the next task can reuse it.
            warnings = active[name]._take_warnings()
            self._warning_count += len(warnings)

            try:
                changed = future.result()
            except Exception as exc:  # noqa: BLE001 - Isolate task failures to this target.
                self._status[name] = "FAILED"
                reporter.result(name, "FAILED", output.error_summary(exc), warnings)
                return

            # A bad return value is a script error, even for untyped callers.
            if not isinstance(changed, bool):
                if isinstance(changed, CoroutineType):
                    changed.close()
                self._status[name] = "FAILED"
                reporter.result(name, "FAILED", f"{title} must return bool", warnings)
                raise PlaybookError(f"Invalid return from {title} on {name}")

            # A later check must preserve an earlier change in the summary.
            results[name] = changed
            status = "CHANGED" if changed else "OK"
            if changed or name not in self._status:
                self._status[name] = status
            reporter.result(name, status, warnings=warnings)

        self._run_task(reporter, active, lambda name: fn(active[name], *args, **kwargs), report)
        if not results:
            raise PlaybookError("All targets failed")
        return {name: results[name] for name in active if name in results}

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
        counts = Counter(self._status.values())
        output.recap(len(self.targets), counts, self._warning_count)
        return int(bool(counts["FAILED"]) or self._map_failed)
