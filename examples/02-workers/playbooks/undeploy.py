"""Stop selected workers without deleting their configuration or output."""

import re

from pybarge import Run, Target, task


@task("Stop clocks")
async def stop(t: Target) -> None:
    """Request a graceful stop and keep the last output for inspection."""
    if not re.fullmatch(r"[a-z][a-z0-9-]*", t.name):
        raise ValueError("Use a simple lowercase clock name")

    # Wait for the worker to finish its current tick.
    result = await t.shell(
        f"""
        set -eu
        if [ -d ~/pybarge-demo/clocks/{t.name} ]; then
            cd ~/pybarge-demo/clocks/{t.name}
            if [ -f enabled ] || [ -f running ]; then
                rm -f enabled
                echo changed
            fi
            flock -w 10 worker.lock true
            rm -f running
        fi
        """
    )
    t.mark_changed(result.stdout == "changed\n")


async def playbook(run: Run) -> None:
    """Stop the selected clocks independently."""
    await run.each(stop)
