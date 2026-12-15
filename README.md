# pybarge

Write deployment tasks in Python and run them over OpenSSH from the CLI.
No agent is required on the remote host.

## Quick start

Install pybarge on a Linux or macOS controller with Python 3.15+ and OpenSSH.
The remote host needs a POSIX login shell and the tools your tasks use.

```sh
uv add /path/to/pybarge
```

For a standalone CLI, use `uv tool install /path/to/pybarge` and run `pybarge` directly.

### Check SSH access

Create two files. Both run locally as Python code, so use only trusted files.

In **`inventory.py`**, replace `web` with an SSH alias that works without prompts.

```python
inventory = {
    "servers": {
        "web": {},
    },
}
```

**`probe.py`** runs a read-only command on each selected target.

```python
from pybarge import Run, Target, task


@task("Check SSH access", timeout=10)
async def probe(t: Target) -> None:
    await t.command(["true"])


async def playbook(run: Run) -> None:
    await run.each(probe)
```

```sh
uv run pybarge inventory.py probe.py
```

```text
--> Check SSH access  (1/1)
    [web]  OK

--> Recap  (1 target)  0 changed  1 unchanged  0 failed
```

OpenSSH reuses connections for up to 60 seconds of idle time. If the control
socket path under `~/.pybarge/cp/` is too long or the directory cannot be kept
private, pybarge leaves connection reuse to your SSH configuration.

### Select targets

```sh
uv run pybarge inventory.py probe.py -g servers -t 'web*'
```

Repeat `-g` for more groups or `-t` for more targets. Combine them to match
targets within the selected groups. Quote globs. With no matches, the
playbook still runs and `run.each()` skips its task.

## Inventory and vars

Each target belongs to one group and has a unique name. Set defaults in
inventory or group `$vars` and override them on the target. Use `$host` to
connect through a different SSH alias.

```python
inventory = {
    "$vars": {
        "$timeout": 60,
        "root": "~/www",
    },

    "servers": {
        "public": {
            "$host": "web",
        },
    },
}
```

Read application settings through `t.vars`. Keys starting with `$` are reserved.

```python
async def upload(t: Target) -> None:
    await t.rsync("dist/", f"{t.vars['root']}/{t.name}/")
```

## Tasks

`await run.each(fn)` runs `fn(t)` concurrently across targets and waits for
the step to finish. Tasks must return `None` on success or raise on failure.
Failed targets skip later steps once retries run out.
If all targets fail, the playbook stops.

| Call | Use it for |
| --- | --- |
| `await t.command(argv)` | Literal arguments. Read output with `.stdout`. |
| `await t.shell(script)` | Shell expansion, pipes and redirects. |
| `await t.python(script)` | Isolated Python scripts. Requires remote `python3` 3.10+. |
| `await t.rsync(src, dest)` | Uploads. Both ends need rsync with `--mkpath` and `-s`. On macOS, use `brew install rsync` if needed. |
| `await t.cron(...)` | Named jobs. Requires remote Python 3.10+, a writable home and a Cronie-compatible `crontab`. |
| `t.warn(message)` | Report a warning without failing the target. |

Commands raise on nonzero exits by default. Use `check=False` to inspect
`.returncode`. For commands on the controller, import `local` from `pybarge`
and use `local.command()` or `local.shell()`.

`await run.map(fn, items)` runs `fn` on the controller for each distinct input
and returns a dictionary of results.

### Track changes

`t.rsync()` and `t.cron()` record changes automatically. For other commands,
call `t.mark_changed()` after a change or pass a condition.

Task output covers one step. The flags on `run.targets` cover the whole run.

```python
updated = [t.name for t in run.targets if t.changed and not t.failed]
```

### Set timeouts and retries

| Inventory key | `@task` option | Default | Scope |
| --- | --- | --- | --- |
| `$timeout` | `timeout` | `None` | Seconds per SSH or rsync call |
| `$retries` | `retries` | `0` | Extra attempts per target or distinct input |
| `$retry_delay` | `retry_delay` | `5` | Seconds between attempts |

Each option uses the first explicit value, including `retries=0` and `timeout=None`.

**`@task` → target → group `$vars` → inventory `$vars` → default**

`run.map()` inherits only inventory retry settings. Retries repeat the whole
function after an exception. Only retry work that is safe to repeat, since
a timed-out command may still be running remotely.

## Run from Python

Reuse the [SSH check](#check-ssh-access) from Python.

```python
import asyncio

from pybarge import Run

from inventory import inventory
from probe import playbook

run = Run(inventory, groups=["servers"], targets=["web*"])
asyncio.run(playbook(run))
raise SystemExit(run.recap())
```

## Examples

- [Check SSH access](examples/00-probe/)
- [Publish two sites on one host](examples/01-sites/)
- [Start, verify and stop workers](examples/02-workers/)
- [Build selected Git branches and schedule daily snapshots](examples/03-releases/)
