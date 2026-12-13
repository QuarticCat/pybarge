"""Disable scheduled snapshots without disturbing running clocks."""

from pybarge import Run, Target, task


@task("Remove daily snapshots from cron")
def unschedule(t: Target) -> bool:
    """Remove only the selected display's scheduled job."""
    return t.cron(name=f"pybarge-clock-{t.name}", present=False)


def playbook(run: Run) -> None:
    """Remove the selected schedules and keep existing snapshots."""
    run.each(unschedule)
