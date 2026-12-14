"""Publish static files and verify each deployed home page."""

from pybarge import Run, Target, task


def field(t: Target, key: str) -> str:
    """Narrow arbitrary inventory values at the application boundary."""
    value = t.vars[key]
    if not isinstance(value, str):
        raise TypeError(f"{t.name} requires a string for {key}")
    return value


def site_dir(t: Target) -> str:
    """Resolve the remote directory for this site."""
    return f"{field(t, 'root')}/{field(t, 'site')}"


@task("Sync sites")
async def sync(t: Target) -> bool:
    """Upload the site's build output and report whether it changed."""
    return await t.rsync(f"dist/{field(t, 'site')}/", site_dir(t) + "/")


@task("Check home pages")
async def verify(t: Target) -> bool:
    """Check that the deployed home page exists and is nonempty."""
    # A read-only check reports no change, even after a successful upload.
    await t.command(["test", "-s", "index.html"], cwd=site_dir(t))
    return False


async def playbook(run: Run) -> None:
    """Publish each site and verify successful uploads."""
    await run.each(sync)
    await run.each(verify)
