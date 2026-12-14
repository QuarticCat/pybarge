"""Deploy independent clock workers on one host."""

import re
from pathlib import Path

from pybarge import Run, Target, task


def directory(t: Target) -> str:
    """Keep every clock in its own directory under the remote home."""
    if not re.fullmatch(r"[a-z][a-z0-9-]*", t.name):
        raise ValueError("Use a simple lowercase clock name")
    return f"~/pybarge-demo/clocks/{t.name}"


@task("Install clock scripts")
async def upload(t: Target, artifact: Path) -> bool:
    """Install the selected script under a stable remote name."""
    # Concurrent rsync --mkpath calls can race on a shared parent directory.
    dest = directory(t)
    await t.command(["mkdir", "-p", dest.removeprefix("~/")], cwd="~")
    return await t.rsync(
        artifact,
        f"{dest}/clock.sh",
        extra_args=["--compress", "--timeout=30"],
    )


@task("Configure time zones")
async def configure(t: Target) -> bool:
    """Replace the zone file only when its contents change."""
    zone = t.vars["zone"]
    if not isinstance(zone, str) or not re.fullmatch(r"[a-zA-Z_]+(/[a-zA-Z_]+)*", zone):
        raise ValueError("Expected a time zone such as Europe/Paris")
    await t.command(["test", "-f", f"/usr/share/zoneinfo/{zone}"])

    # Keep configuration data out of the shell source.
    result = await t.shell(
        """
        set -eu
        cat > zone.tmp
        if [ -f zone ] && cmp -s zone.tmp zone; then
            rm zone.tmp
        else
            mv zone.tmp zone
            echo changed
        fi
        """,
        cwd=directory(t),
        input=zone + "\n",
    )
    return result.stdout == "changed\n"


@task("Start or refresh clocks")
async def activate(t: Target) -> bool:
    """Reconcile the running clock with its script, zone and interval."""
    interval = t.vars["interval"]
    if type(interval) is not int or not 1 <= interval <= 5:
        raise ValueError("Expected an interval of 1 to 5 seconds")

    # The worker holds a lock for its lifetime. A free lock means it exited.
    result = await t.shell(
        f"""
        set -eu
        revision="$(sha256sum clock.sh zone) {interval}"
        if [ -f enabled ] && [ -f running ] && [ "$(cat running)" = "$revision" ]; then
            flock -n -E 75 worker.lock true || {{
                [ "$?" = 75 ] && exit 0
                exit 1
            }}
        fi

        # Let the previous worker finish before replacing its output.
        rm -f enabled
        flock -w 10 worker.lock true
        rm -f time.txt running
        touch enabled
        nohup flock -n worker.lock sh clock.sh {interval} >worker.log 2>&1 </dev/null &

        # Record the revision only after the new worker publishes its first tick.
        for attempt in 1 2 3 4 5; do
            if [ -s time.txt ]; then
                printf '%s\\n' "$revision" > running
                echo changed
                exit 0
            fi
            sleep 1
        done
        tail -n 5 worker.log >&2
        exit 1
        """,
        cwd=directory(t),
    )
    return result.stdout == "changed\n"


@task("Verify clocks")
async def verify(t: Target) -> bool:
    """Require a recent tick from a worker that still holds its lock."""
    result = await t.shell(
        """
        set -eu
        test -s time.txt
        test "$(find time.txt -mmin -1 -print)" = time.txt
        flock -n -E 75 worker.lock true
        """,
        cwd=directory(t),
        check=False,
    )
    if result.returncode != 75:
        raise RuntimeError("Clock is stopped or stale, inspect worker.log")
    return False


async def playbook(run: Run) -> None:
    """Share one script while configuring and checking each clock separately."""
    await run.each(upload, Path(__file__).parents[1] / "clock.sh")
    await run.each(configure)
    await run.each(activate)
    await run.each(verify)
