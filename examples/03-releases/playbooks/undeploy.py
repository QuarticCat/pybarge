"""Retire selected displays while keeping release files and logs."""

import re

from pybarge import Run, Target, task


@task("Retire displays")
async def retire(t: Target) -> None:
    """Remove the expected public link and request a graceful shutdown."""
    if not re.fullmatch(r"[a-z][a-z0-9-]*", t.name):
        raise ValueError("Use a simple lowercase display name")

    # An absent release needs no cleanup. Preserve unrelated links.
    result = await t.shell(
        f"""
        set -eu
        root="$HOME/pybarge-demo/releases/{t.name}"
        link="$HOME/pybarge-demo/displays/{t.name}"
        if [ -L "$link" ]; then
            test "$(readlink "$link")" = "$root/time.txt"
            rm "$link"
            echo changed
        fi

        # The application reports whether a worker was actually stopped.
        if [ -f "$root/app/clock.sh" ]; then
            cd "$root"
            sh app/clock.sh stop
        fi
        """
    )
    t.mark_changed("changed" in result.stdout.splitlines())


async def playbook(run: Run) -> None:
    """Retire only the selected displays."""
    await run.each(retire)
