# 2. Inventory and vars

`run.each` passes each task a `Target` with a unique name (`t.name`), a group
(`t.group`) and an SSH host (`t.host`, defaulting to `t.name`).
This example runs locally.

**`hosts.py`**

```python
inventory = {
    "$vars": {
        "greeting": "Hello",
    },

    # Use the inventory default.
    "live": {
        "web01": {},
    },

    # Override the greeting for a group or a single target.
    "staging": {
        "$vars": {
            "greeting": "Bonjour",
        },
        "web02": {},
        "db01": {
            "greeting": "Hola",
        },
    },
}
```

**`greet.py`**

```python
async def greet(t):
    t.info(f"{t.vars['greeting']}, {t.name}!")


async def playbook(run):
    await run.each(greet)
```

```sh
pybarge hosts.py greet.py
```

For each key, `t.vars` uses the first value from **target → group `$vars`
→ inventory `$vars`**. Overrides replace whole values, including lists and
dictionaries. Keys starting with `$` are reserved and excluded from `t.vars`.
The mapping is read-only, but nested objects may be shared across targets.

## Filters

| Append to the command | Greetings |
| --- | --- |
| `-g staging` | `Bonjour, web02!` and `Hola, db01!` |
| `-t 'web*'` | `Hello, web01!` and `Bonjour, web02!` |
| `-g live -t 'web*'` | `Hello, web01!` |

Repeat `-g` or `-t` to include more names. Quote globs. With no matches,
the playbook still runs and `run.each` skips its task.

## When the SSH host differs

Set `$host` to connect through another name or share one host between targets.

```python
inventory = {
    "apps": {
        "api": {
            "$host": "web01",
        },
        "worker": {
            "$host": "web01",
        },
    },
}
```

Select by target name (`-t api`). Both targets can run concurrently,
so give them separate paths when writing files.

[Contents](README.md) · [Changes and retries →](03-outcomes.md)
