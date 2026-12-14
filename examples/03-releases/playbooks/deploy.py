"""Build each selected clock branch once, then roll it out to its displays."""

import asyncio
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from pybarge import Run, Target, local, task


def branch(t: Target) -> str:
    """Validate the branch name before looking up its Git snapshot."""
    name = t.vars["branch"]
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", name):
        raise ValueError(f"Invalid clock branch for {t.name}")
    return name


def directory(t: Target) -> str:
    """Keep each release in its own remote directory."""
    if not re.fullmatch(r"[a-z][a-z0-9-]*", t.name):
        raise ValueError("Use a simple lowercase display name")
    return f"~/pybarge-demo/releases/{t.name}"


def prepare(stage: Path, source: str, zone: str) -> None:
    """Keep file contents and timestamps stable across identical deployments."""
    for name, content in (("clock.sh", source), ("zone", zone + "\n")):
        path = stage / name
        path.write_text(content, encoding="utf-8")
        os.utime(path, (0, 0))
    os.utime(stage, (0, 0))


@task("Install selected builds and settings")
async def install(t: Target, builds: dict[str, str]) -> bool:
    """Bundle the shared artifact with a target-specific time zone."""
    dest = directory(t)
    zone = t.vars["zone"]
    if not isinstance(zone, str) or not re.fullmatch(r"[A-Za-z_]+(/[A-Za-z_]+)*", zone):
        raise ValueError("Expected a time zone such as Europe/Paris")
    await t.command(["test", "-f", f"/usr/share/zoneinfo/{zone}"])
    await t.command(["mkdir", "-p", dest.removeprefix("~/")], cwd="~")

    # Finish any pending writes before the temporary directory is removed.
    with TemporaryDirectory() as stage:
        files = asyncio.create_task(asyncio.to_thread(prepare, Path(stage), builds[branch(t)], zone))
        try:
            await asyncio.shield(files)
        except asyncio.CancelledError:
            await files
            raise
        return await t.rsync(f"{stage}/", f"{dest}/app/", extra_args=["--timeout=30"])


@task("Activate releases")
async def activate(t: Target) -> bool:
    """Let the application decide whether the live clock needs a restart."""
    interval = t.vars["interval"]
    if type(interval) is not int or not 1 <= interval <= 5:
        raise ValueError("Expected an interval of 1 to 5 seconds")
    result = await t.command(["sh", "app/clock.sh", "start", str(interval)], cwd=directory(t))
    return result.stdout == "changed\n"


@task("Verify releases")
async def verify(t: Target) -> bool:
    """Require the application's readiness check to succeed."""
    await t.command(["sh", "app/clock.sh", "status"], cwd=directory(t))
    return False


@task("Publish display links")
async def publish(t: Target) -> bool:
    """Expose the latest tick without replacing an unrelated file or link."""
    result = await t.shell(
        f"""
        set -eu
        mkdir -p ../../displays
        link=../../displays/{t.name}
        if [ -L "$link" ]; then
            test "$(readlink "$link")" = "$PWD/time.txt"
        else
            ln -sT "$PWD/time.txt" "$link"
            echo changed
        fi
        """,
        cwd=directory(t),
    )
    return result.stdout == "changed\n"


async def playbook(run: Run) -> None:
    """Finish every build before opening a connection to a target."""
    repo = os.environ.get("CLOCK_REPO")
    if not repo:
        raise ValueError('Set CLOCK_REPO with the output of "sh prepare.sh"')

    @task("Build clock branches")
    async def build(name: str) -> str:
        """Read a Git snapshot and validate its shell syntax."""
        result = await local.command(["git", "show", f"refs/heads/{name}:clock.sh"], cwd=repo)
        await local.command(["sh", "-n"], input=result.stdout)
        return result.stdout

    # Share one validated snapshot across all displays on the same branch.
    builds = await run.map(build, (branch(t) for t in run.targets))
    await run.each(install, builds)

    # Verify each live worker before exposing it to readers.
    await run.each(activate)
    await run.each(verify)
    await run.each(publish)
