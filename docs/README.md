# pybarge guide

Use [`inventory.py` from the quick start](../README.md#quick-start) unless
a chapter supplies its own. Inventories and playbooks run on your computer
(the controller), so use only trusted files.

1. [Tasks and commands](01-tasks.md) — run commands and log results.
2. [Inventory and vars](02-inventory.md) — select targets and share defaults.
3. [Changes and retries](03-outcomes.md) — skip work on unchanged targets and handle failures.
4. [Shared work](04-map.md) — generate one configuration per environment.
5. [Uploads and cron jobs](05-operations.md) — copy a script or schedule a job.

## SSH setup

Use a POSIX login shell on the target. Set the user, key and port in your
SSH config. Check access with `ssh -T -o BatchMode=yes web01 true`.

pybarge reuses idle connections for up to 60 seconds. It stores control
sockets in `/tmp/pybarge-<UID>/` on the controller. If that directory is
unavailable or isn't private to your user, your SSH settings control reuse.

## Run from Python

Install with `uv add pybarge` and save **`main.py`** beside the two quick
start files.

```python
import asyncio

from pybarge import Run

from inventory import inventory
from playbook import playbook

run = Run(inventory, groups=["servers"])
asyncio.run(playbook(run))
raise SystemExit(run.recap())
```

```sh
uv run python main.py
```

`groups` and `targets` follow the [CLI filters](02-inventory.md#filters).
`run.recap()` prints the summary and returns 1 if any target or map input
failed, otherwise 0.

If all targets fail, a target task returns a non-`None` value or a map
input fails, the step raises `pybarge.runner.PlaybookError` before the
example reaches `run.recap()`.

For type annotations, import `Inventory`, `Target` and `CommandResult` from `pybarge`.
