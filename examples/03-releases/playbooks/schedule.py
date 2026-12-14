"""Opt in to daily snapshots after deploying the selected clocks."""

import re

from pybarge import Run, Target, task


@task("Schedule daily snapshots")
async def schedule(t: Target) -> bool:
    """Save a morning snapshot for each display under a distinct job name."""
    if not re.fullmatch(r"[a-z][a-z0-9-]*", t.name):
        raise ValueError("Use a simple lowercase display name")
    path = f"pybarge-demo/releases/{t.name}"
    await t.command(["sh", "app/clock.sh", "status"], cwd=f"~/{path}")
    return await t.cron(
        name=f"pybarge-clock-{t.name}",
        schedule="15 6 * * *",
        command=f'cd "$HOME/{path}" && cp time.txt snapshot.txt',
    )


@task("Check snapshots")
async def check_snapshot(t: Target) -> bool:
    """Treat a missing first snapshot as an advisory condition."""
    result = await t.command(
        ["test", "-s", "snapshot.txt"],
        cwd=f"~/pybarge-demo/releases/{t.name}",
        check=False,
    )
    if result.returncode == 1:
        t.warn("No snapshot yet. The first one is due at 06:15.")
    elif result.returncode:
        raise RuntimeError("Cannot check the snapshot")
    return False


async def playbook(run: Run) -> None:
    """Schedule snapshots only for healthy displays."""
    await run.each(schedule)
    await run.each(check_snapshot)
