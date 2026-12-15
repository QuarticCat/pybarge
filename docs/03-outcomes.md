# 3. Changes and retries

## Record a change

Run **`mkdir.py`** twice with [`inventory.py`](../README.md#quick-start).
Creating `~/pybarge-demo` reports `CHANGED`.
An existing directory gives `OK`.

```python
async def prepare(t):
    result = await t.command(["test", "-d", "pybarge-demo"], cwd="~", check=False)
    if result.returncode == 1:
        await t.command(["mkdir", "pybarge-demo"], cwd="~")
        t.mark_changed()


async def playbook(run):
    await run.each(prepare)
```

```sh
pybarge inventory.py mkdir.py
```

Nonzero exits raise by default. `check=False` lets you inspect the status.
SSH exit 255 and signal termination still raise.

Each step reports its own changes. `t.changed` stays true across steps.
The recap counts each target once, with failure taking precedence.

## Retry a failed task

**`wait.py`** checks for `~/pybarge-demo.conf` up to three times.

```python
from pybarge import task


@task(retries=2, retry_delay=1)
async def check(t):
    await t.command(["test", "-f", "pybarge-demo.conf"], cwd="~")


async def playbook(run):
    await run.each(check)
```

```sh
pybarge inventory.py wait.py
```

The `@task` decorator is optional. The title defaults to the function name
(`check`). To customize it, use `@task("Wait for config", retries=2, retry_delay=1)`.

Return `None` on success or raise on failure. Any other return value
aborts the playbook without retrying. Exceptions retry the **whole task**
on that target. Only retry work that's safe to repeat, since a timed-out
command may still be running remotely.

After retries, failed targets skip later steps and the CLI exits with 1.
If all targets fail, the playbook stops.

## Defaults

| Inventory key | `@task` option | Default | Meaning |
| --- | --- | --- | --- |
| `$timeout` | `timeout` | `None` | Seconds per SSH or rsync call |
| `$retries` | `retries` | `0` | Extra attempts per target or distinct input |
| `$retry_delay` | `retry_delay` | `5` | Seconds between attempts |

Each option takes its first explicit value from **`@task` → target →
group `$vars` → inventory `$vars` → default**. Omit it to inherit.
`retries=0` disables retries and `timeout=None` clears the time limit.

[Contents](README.md) · [Shared work →](04-map.md)
