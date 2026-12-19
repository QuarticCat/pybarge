# 5. Uploads and cron jobs

Use [`inventory.py`](../README.md#quick-start) with a test account and
unused paths and job names. Both operations update [`t.changed`](03-outcomes.md#skip-work-on-unchanged-targets)
automatically and return `None`.

## Upload a script

Both ends need rsync with `--mkpath` and `-s` support.

**`upload.py`**

```python
async def greet(t):
    await t.rsync("hello.sh", "~/pybarge-demo/")
    if not t.changed:
        return

    result = await t.command(["sh", "hello.sh"], cwd="~/pybarge-demo")
    t.info(result.stdout)


async def playbook(run):
    await run.each(greet)
```

```sh
printf 'echo "Hello, world!"\n' > hello.sh
pybarge inventory.py upload.py
```

Run the playbook again to skip the greeting if nothing changed.
rsync creates missing directories and keeps extra files at the destination.
Directory creation, file updates and metadata changes all count as changes.

Relative sources start where you run the CLI. Remote destinations accept
`~`, `~/...` or absolute paths.

| Source | Where `scripts/hello.sh` lands under `~/app/` |
| --- | --- |
| `"scripts/"` | `~/app/hello.sh` |
| `"scripts"` or `Path("scripts/")` | `~/app/scripts/hello.sh` |

Pass one option per string, e.g. `extra_args=["-z", "--exclude=*.log"]`.
Supported options are `-z`, `--compress` and the `--option=value` forms of
`--compress-level`, `--timeout`, `--bwlimit`, `--include` and `--exclude`.

## Schedule a job

**`schedule.py`** writes a daily timestamp at 06:15 server time.
The SSH user needs a writable home, Python 3.10+ as `python3` and access
to a Cronie-compatible `crontab`.

```python
async def schedule(t):
    await t.cron(
        name="pybarge-demo",
        schedule="15 6 * * *",
        command='date > "$HOME/pybarge-demo-date.txt"',
    )


async def playbook(run):
    await run.each(schedule)
```

```sh
pybarge inventory.py schedule.py
ssh web01 crontab -l
```

Keep the same name to update a job. To remove it, replace the call with
`await t.cron(name="pybarge-demo", present=False)` and rerun. The task
timeout applies only to the crontab edit.

[Contents](README.md)
