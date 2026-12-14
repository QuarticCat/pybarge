"""Disable scheduled snapshots without disturbing running clocks."""

from pybarge import Run, Target, task


@task("Remove daily snapshots from cron")
async def unschedule(t: Target) -> bool:
    """Remove only the selected display's scheduled job."""
    return await t.cron(name=f"pybarge-clock-{t.name}", present=False)


async def playbook(run: Run) -> None:
    """Remove the selected schedules and keep existing snapshots."""
    await run.each(unschedule)
