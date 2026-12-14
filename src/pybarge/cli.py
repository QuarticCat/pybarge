"""Command line entry point for pybarge."""

import asyncio
import sys
from dataclasses import dataclass, field
from inspect import iscoroutinefunction
from pathlib import Path
from runpy import run_path
from types import CoroutineType
from typing import Annotated, Any

import cappa

from .output import error, error_summary
from .runner import Run


@cappa.command(name="pybarge")
@dataclass
class Args:
    """Run a playbook on selected targets."""

    inventory: Path
    """Python file defining groups and targets in the inventory mapping."""

    playbook: Path
    """Python file defining an async playbook(run) that returns None."""

    # Each filter accepts one name or glob per occurrence.
    groups: Annotated[list[str], cappa.Arg(short="-g", long="--group", value_name="GROUP")] = field(
        default_factory=list
    )
    """Select groups by name or quoted glob. Repeat to include more groups."""

    targets: Annotated[list[str], cappa.Arg(short="-t", long="--target", value_name="TARGET")] = field(
        default_factory=list
    )
    """Select targets within the selected groups by name or quoted glob. Repeat to include more targets."""


def _load(path: Path, name: str) -> Any:
    """Load one named export from a Python file with sibling imports enabled."""
    if not path.is_file():
        raise ValueError("Expected a Python file")
    # Allow imports beside each script without changing the working directory.
    sys.path.insert(0, str(path.resolve().parent))
    return run_path(str(path)).get(name)


def _execute(args: Args) -> int:
    """Validate the selection, run the playbook and report the outcome."""
    run: Run | None = None
    source = args.inventory
    original_path = sys.path.copy()
    status = 0

    # Finish validation before loading any code from the playbook.
    try:
        run = Run(_load(source, "inventory"), groups=args.groups, targets=args.targets)

        # Load the script only after the selected targets are known.
        source = args.playbook
        playbook = _load(source, "playbook")

        # Validate the async entry point and its return value.
        if not iscoroutinefunction(playbook):
            raise TypeError("Expected async def playbook(run)")
        result = asyncio.run(playbook(run))
        if isinstance(result, CoroutineType):
            result.close()
        if result is not None:
            raise TypeError("playbook(run) must return None")

    # Distinguish interruptions from script failures at the CLI boundary.
    except KeyboardInterrupt:
        error("Interrupted. Remote commands may still be running.")
        raise
    except (Exception, SystemExit) as exc:
        error(f"{source}: {error_summary(exc)}")
        raise SystemExit(2 if run is None else 1) from exc

    # Report selected targets even if the playbook failed to load.
    finally:
        sys.path[:] = original_path
        if run is not None:
            status = run.recap()

    return status


def main() -> int:
    """Run a playbook using the process command line.

    Pass the inventory file first and the playbook file second. Both are
    executed as Python code on the controller. The inventory must export
    `inventory`. The playbook is loaded only after selection succeeds and
    must define an async `playbook(run)` that returns `None`.

    Repeat `-g` to combine groups or `-t` to combine target names. Using both
    selects the intersection in inventory order. Exact names take priority
    over case-sensitive shell globs. Quote globs in your shell. If nothing
    matches, the CLI still calls `playbook(run)` with an empty `run.targets`.

    Returns:
        0 on success, 1 for a recorded deployment failure or 130 after
        a keyboard interrupt.

    Raises:
        SystemExit: The argument parser exits for help or invalid usage.
            Inventory errors exit with 2. Errors while loading or running
            the selected playbook exit with 1.
    """
    try:
        return _execute(cappa.parse(Args, completion=False))
    except KeyboardInterrupt:
        return 130
