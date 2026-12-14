"""Check SSH access without modifying the target."""

from pybarge import Run, Target


async def probe(t: Target) -> bool:
    """Confirm that the remote login shell can execute a command."""
    await t.command(["true"])
    return False


async def playbook(run: Run) -> None:
    """Probe all selected targets in one task."""
    await run.each(probe)
