# 4. Shared work

Generate two configurations for three targets without opening SSH connections.

**`environments.py`**

```python
inventory = {
    "prod": {
        "web01": {},
        "web02": {},
    },

    "dev": {
        "web03": {},
    },
}
```

**`config.py`**

```python
async def render(env):
    return f"ENV={env}"


async def show(t, configs):
    t.info(configs[t.group])


async def playbook(run):
    groups = [t.group for t in run.targets]
    configs = await run.map(render, groups)
    await run.each(show, configs)
```

```sh
pybarge environments.py config.py
```

`run.map` runs `render` concurrently on the controller, once per distinct
input. Each `show` receives `{"prod": "ENV=prod", "dev": "ENV=dev"}`.
Add `-g prod` and both targets share one result.

- Use `[t.group for t in run.targets if not t.failed]` to build configs
  only for groups with active targets.
- Map inputs must be hashable and appear in logs. Keep secrets out of them.
- Map tasks inherit only inventory retry settings. If any input fails,
  `run.map` waits for the rest, discards partial results and raises.

For local commands, import `local` from `pybarge` and use `local.command`
or `local.shell`. Local work has no pybarge timeout.

[Contents](README.md) · [Uploads and cron jobs →](05-operations.md)
