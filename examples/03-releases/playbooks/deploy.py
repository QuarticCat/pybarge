"""Build each selected clock branch once, then roll it out to its displays."""

import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from pybarge import Run, Target, task


def branch(t: Target) -> str:
    """Read a simple branch name suitable for a local artifact filename."""
    name = t.vars["branch"]
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", name):
        raise ValueError(f"Invalid clock branch for {t.name}")
    return name


def directory(t: Target) -> str:
    """Keep each release in its own remote directory."""
    if not re.fullmatch(r"[a-z][a-z0-9-]*", t.name):
        raise ValueError("Use a simple lowercase display name")
    return f"~/pybarge-demo/releases/{t.name}"


@task("Install selected builds and settings")
def install(t: Target, builds: dict[str, Path]) -> bool:
    """Bundle the shared artifact with a target-specific time zone."""
    dest = directory(t)
    zone = t.vars["zone"]
    if not isinstance(zone, str) or not re.fullmatch(r"[A-Za-z_]+(/[A-Za-z_]+)*", zone):
        raise ValueError("Expected a time zone such as Europe/Paris")
    t.command(["test", "-f", f"/usr/share/zoneinfo/{zone}"])
    t.command(["mkdir", "-p", dest.removeprefix("~/")], cwd="~")

    # A private staging directory keeps concurrent targets' settings separate.
    with TemporaryDirectory() as stage:
        shutil.copy2(builds[branch(t)], Path(stage) / "clock.sh")
        settings = Path(stage) / "zone"
        settings.write_text(zone + "\n")
        os.utime(settings, (0, 0))
        os.utime(stage, (0, 0))
        return t.rsync(f"{stage}/", f"{dest}/app/", extra_args=["--timeout=30"])


@task("Activate releases")
def activate(t: Target) -> bool:
    """Let the application decide whether the live clock needs a restart."""
    interval = t.vars["interval"]
    if type(interval) is not int or not 1 <= interval <= 5:
        raise ValueError("Expected an interval of 1 to 5 seconds")
    result = t.command(["sh", "app/clock.sh", "start", str(interval)], cwd=directory(t))
    return result.stdout == "changed\n"


@task("Verify releases")
def verify(t: Target) -> bool:
    """Require the application's readiness check to succeed."""
    t.command(["sh", "app/clock.sh", "status"], cwd=directory(t))
    return False


@task("Publish display links")
def publish(t: Target) -> bool:
    """Expose the latest tick without replacing an unrelated file or link."""
    result = t.shell(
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


def playbook(run: Run) -> None:
    """Finish every build before opening a connection to a target."""
    repo = os.environ.get("CLOCK_REPO")
    if not repo:
        raise ValueError('Set CLOCK_REPO with the output of "sh prepare.sh"')
    with TemporaryDirectory() as output:

        @task("Build clock branches")
        def build(name: str) -> Path:
            """Read an immutable Git snapshot and validate its shell syntax."""
            source = subprocess.run(
                ["git", "-C", repo, "show", f"refs/heads/{name}:clock.sh"],
                capture_output=True,
                check=True,
            ).stdout
            subprocess.run(["sh", "-n"], input=source, capture_output=True, check=True)

            # Stable metadata keeps identical builds unchanged across runs.
            artifact = Path(output) / f"{name}.sh"
            artifact.write_bytes(source)
            os.utime(artifact, (0, 0))
            return artifact

        builds = run.map(build, (branch(t) for t in run.targets))
        run.each(install, builds)

    # Verify each live worker before exposing it to readers.
    run.each(activate)
    run.each(verify)
    run.each(publish)
