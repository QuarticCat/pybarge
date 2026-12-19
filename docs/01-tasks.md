# 1. Tasks and commands

Save **`who.py`** beside [`inventory.py`](../README.md#quick-start).

```python
async def user(t):
    result = await t.command(["id", "-un"])
    t.info(result.stdout)


async def home(t):
    result = await t.shell('echo "$HOME"')
    t.info(result.stdout)


async def playbook(run):
    await run.each(user)
    await run.each(home)
```

```sh
pybarge inventory.py who.py
```

The CLI calls `playbook(run)` once. Each `run.each` runs one task across
targets in parallel. All `user` calls finish before `home` starts.

## Commands

| Call | Example stdout |
| --- | --- |
| `await t.command(["echo", "$HOME"])` | `$HOME` |
| `await t.shell('echo "$HOME"')` | `/home/alice` |
| `await t.python("print(input().upper())", input="hello")` | `HELLO` |

All three return a `CommandResult` with `stdout`, `stderr` and `returncode`.
Pass data via `input` (UTF-8, no added newline). For `cwd` use `~`, `~/...`
or an absolute path.
Only `t.python` needs remote Python 3.10+ (`python3 -I -c`).

On the controller, use `from pybarge import local`, then
`await local.command(["pwd"])` or `await local.shell('echo "$HOME"')`.
Both accept relative paths for `cwd` and return a `CommandResult`.

## Messages

`t.info("Connected")` and `t.warn("Using defaults")` both let the task
continue. The latter adds a warning to the recap.

Messages appear on stderr in inventory order after each step (one line,
up to 400 characters each). Save `print` for after `run.each` returns to
avoid interrupting the live display.

[Contents](README.md) · [Inventory and vars →](02-inventory.md)
