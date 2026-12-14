# pybarge

pybarge is a Python library and CLI for agentless deployments over OpenSSH.
Write async tasks in Python and choose targets from the command line.

## Requirements

| Operation | Local controller | Remote host |
| --- | --- | --- |
| Base | Linux, Python 3.15+, OpenSSH client | SSH server, POSIX-compatible login shell and the tools your tasks use |
| `t.python()` | No extra tools | Python 3.10+ available as `python3` |
| `t.cron()` | No extra tools | Python 3.10+ as `python3`, a writable home directory and a Cronie-compatible `crontab` |
| `t.rsync()` | rsync with `--mkpath` and `-s` | rsync with `--mkpath` and `-s` |

Configure SSH to connect without interactive prompts. Install pybarge only
on the controller. Remote Python is optional unless you use `t.python()`
or `t.cron()`.

## Install

The examples use `uv`. Add pybarge to your local playbook project using
the path to the package directory or wheel.

```sh
uv add /path/to/pybarge
```

This installs both the library and the CLI. For a standalone CLI, use
`uv tool install /path/to/pybarge` and run `pybarge` directly.

## Check SSH access

Create two files in your project. Replace `web` with a host you can reach
using `ssh web true` without a password prompt.

**`inventory.py`** puts one target in the `servers` group.

```python
inventory = {
    "servers": {
        "web": {},
    },
}
```

**`probe.py`** defines a read-only check. The CLI awaits `playbook(run)` once.

```python
from pybarge import Run, Target, task


@task("Check SSH access", timeout=10)
async def probe(t: Target) -> None:
    """Check connectivity without changing the target."""
    await t.command(["true"])


async def playbook(run: Run) -> None:
    """Check all selected targets."""
    await run.each(probe)
```

Pass the inventory first, then the playbook. Both files run locally, so
only use files you trust.

```sh
uv run pybarge inventory.py probe.py
```

```text
--> Check SSH access  (1/1)
    [web]  OK

--> Recap  (1 target)  0 changed  1 unchanged  0 failed
```

## Choose targets

```sh
uv run pybarge inventory.py probe.py -g servers
uv run pybarge inventory.py probe.py -t 'web*'
```

Repeat `-g` or `-t` to include more groups or targets. Combine them to
select matching targets within the selected groups. Quote shell globs.

Unmatched selectors contribute no targets. If the inventory is empty or
no targets match, the playbook still runs with an empty `run.targets`.
`await run.each(fn)` skips the task. Local work, including
`run.map()` with its own inputs, still runs.

Each target has a unique name and belongs to one group. Read your application
variables through `t.vars`. Inventory keys starting with `$` are reserved for
pybarge and stay out of `t.vars`.

| Key | Purpose |
| --- | --- |
| `$vars` | Set defaults. Target settings override group defaults, which override global defaults. |
| `$host` | Set the SSH alias on a target. It defaults to the target name. Several targets can share an alias. |
| `$timeout` | Limit each remote operation in seconds. The default is unlimited. `None` clears an inherited limit. |
| `$retries` | Extra attempts after an exception. The default is `0`. Set `0` to disable inherited retries. |
| `$retry_delay` | Seconds between attempts. The default is `5`. Set `0` to retry immediately. |

## Configuration precedence

**For each setting, the most specific explicit value wins.** Think of a CLI
that checks command-line flags, then environment variables, then local and
global configuration files. Pybarge applies the same rule to its own layers.

For `run.each()`, pybarge looks up `timeout`, `retries` and `retry_delay`
independently, from highest to lowest priority.

**`@task` → target → group `$vars` → inventory `$vars` → built-in default**

Omit a setting to inherit it. Explicit values such as `retries=0` and
`timeout=None` stop the lookup. Set shared defaults in the inventory and
override only what differs for a group, target or task.

```python
inventory = {
    "$vars": {
        "$timeout": 60,
        "$retries": 2,
    },

    "web": {
        "$vars": {
            "$retry_delay": 1,
        },

        "blue": {},
        "green": {
            "$retries": 0,
        },
    },
}
```

With `@task("Probe", timeout=10)`, only the timeout changes for this task.
The table shows the effective values and where each came from.

| Target | `t.timeout` | `t.retries` | `t.retry_delay` |
| --- | --- | --- | --- |
| `blue` | 10 (task) | 2 (inventory) | 1 (group) |
| `green` | 10 (task) | 0 (target) | 1 (group) |

Inside the task, read these values directly from `t`. The original targets
in `run.targets` keep their inventory settings.

For `run.map()`, inputs have no target or group. Retry settings follow
**`@task` → inventory `$vars` → built-in default**. Remote timeouts do not
limit local work.

## Write tasks

Define the playbook and its tasks with `async def`. Await each `run.each()`
or `run.map()` call before starting the next step on the same run. Within a
step, up to `os.process_cpu_count() or 1` inputs run concurrently.

`await run.each(fn)` runs `fn(t)` on each selected target and waits for them
to finish. Both `run.each()` and the task return `None`. Raise an exception
to fail a target. Later tasks continue on the remaining targets.

Use `@task("Upload", timeout=120)` to override the inventory limit whenever
`run.each()` runs this task. Each SSH or rsync call on `t` gets its own 120 seconds.
Omit `timeout` to inherit the target's limit or pass `timeout=None` to clear
it for this task. The limit does not cover local Python code or the task as a whole.

| Inside a task | What it does |
| --- | --- |
| `await t.command(["uname", "-s"])` | Run a program with literal arguments. Read output with `.stdout`. |
| `await t.shell('echo "$HOME"')` | Run a script with shell expansion, pipes or redirects. |
| `await t.python("print(input().upper())", input="hello")` | Run an isolated Python script with data on stdin. |
| `await t.rsync("dist/", "~/site/")` | Upload the contents of `dist/` to `~/site/`. |
| `await t.cron(...)` | Create, update or remove a named cron job. |
| `t.mark_changed()` | Record a change made by a command. |
| `t.warn(message)` | Report a warning without failing the target. |

Commands raise on nonzero exits by default.

`t.rsync()` accepts a string or a `pathlib.Path` as its local source.
Relative paths start in your working directory. To upload only the contents
of a directory, use a string like `"dist/"`. `Path` drops the trailing slash.

Python scripts run with `python3 -I -c` and appear in process arguments.
Pass data through `input=` to keep it out of the source. Escape literal
percent signs in cron commands as `\%`.

For local work such as building each branch, `await run.map(fn, items)`
awaits `fn(item)` for each distinct input and returns a dictionary of results.

### Report changes

Each task starts with a fresh change flag per target. `t.rsync()` and
`t.cron()` record changes automatically and return `None`.

For other commands, call `t.mark_changed()` after making a change or pass
a condition. For example, suppose a script prints `changed` when it updates a file.

```python
@task("Apply configuration")
async def configure(t: Target) -> None:
    result = await t.command(["./configure"], cwd="~/app")
    t.mark_changed(result.stdout.strip() == "changed")
```

`t.mark_changed(False)` leaves earlier changes intact. A read-only check
can report `OK` even when a previous task changed the target.

Read `t.changed` and `t.failed` inside a task or on the targets in
`run.targets`. Both flags start out false and cover the whole run.
For example, after uploading files and checking them, you can list the
targets that changed and passed verification.

```python
await run.each(upload)
await run.each(verify)
ready = [t.name for t in run.targets if t.changed and not t.failed]
```

If verification fails after an upload changed files, both flags are true.
The recap counts that target once as failed. If all selected targets fail,
`run.each()` raises `PlaybookError`.

### Run commands on the controller

Use `local.command()` for literal arguments and `local.shell()` for POSIX
shell scripts. Both accept `cwd`, `check` and UTF-8 text `input` and return
a `CommandResult`, just like the corresponding methods on a target.

```python
from pybarge import local


async def build() -> str:
    revision = await local.command(["git", "rev-parse", "HEAD"], cwd="project")
    await local.shell("make build && make package", cwd="project")
    return revision.stdout.strip()
```

A local `cwd` can be relative to the controller's working directory. It
applies only to the child process. Inventory timeouts apply only to remote
operations. Use `asyncio.timeout()` for a local deadline. For binary output,
write the artifact to disk or use `asyncio.create_subprocess_exec()` directly.

### Retry a task

Retries are off by default. Set `retries` to the number of extra attempts
after an exception. Each target in `run.each()` or distinct input in
`run.map()` retries independently. The delay defaults to 5 seconds and
accepts fractional seconds or zero. Waiting to retry frees a concurrency slot.

```python
@task("Wait for readiness", timeout=5, retries=3, retry_delay=2)
async def verify(t: Target) -> None:
    """Check the service up to four times, two seconds apart."""
    await t.command(["curl", "-fsS", "http://localhost:8080/health"])
```

Each attempt repeats the entire function with fresh timeouts for its remote
calls. A change recorded before an exception still counts if a retry succeeds.
Returning a value other than `None` from a target task aborts the run without
retrying. Only retry work that is safe to repeat, especially when a timed-out
command could still be running remotely.

## Run from Python

Use the CLI for most deployments. To embed a playbook in a Python program,
import the inventory and playbook from [Check SSH access](#check-ssh-access).

`Run` applies the same filters as the CLI.
Call `recap()` to print the summary and get an exit code.

```python
import asyncio

from pybarge import Run

from inventory import inventory
from probe import playbook

run = Run(inventory, groups=["servers"], targets=["web*"])
asyncio.run(playbook(run))
raise SystemExit(run.recap())
```

Inside an existing event loop, use `await playbook(run)`. Creating a `Run`
and calling `run.recap()` are synchronous.

## Examples

Run each example from its own directory.

- [Check SSH access](examples/00-probe/)
- [Publish two sites on one host](examples/01-sites/)
- [Start, verify and stop workers](examples/02-workers/)
- [Build selected Git branches and schedule daily snapshots](examples/03-releases/)
