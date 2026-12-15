# pybarge

Write deployment tasks in Python and run them across servers over OpenSSH.

## Why pybarge?

- **Plain Python.** Inventories are dictionaries. Playbooks and tasks are
  async functions. Import your own modules and use the libraries you know.
- **Native OpenSSH.** Use the same `ssh` client you use from the terminal,
  with your existing configuration, keys and jump hosts.
- **Explicit control flow.** Use `await` to run a command, `if` to branch on
  its result and `try`/`except` to handle failures.
- **Parallelism beyond targets.** `run.each` runs a task in parallel across
  targets. `run.map` parallelizes local work across distinct inputs, so you
  can build each version once and deploy it to every target that needs it.

## Quick start

Install the CLI on Linux or macOS with Python 3.15+ and OpenSSH.

```sh
uv tool install pybarge
```

In **`inventory.py`**, replace `web01` with a host you can SSH into without prompts.

```python
inventory = {
    "servers": {
        "web01": {},
    },
}
```

In **`playbook.py`**, ask each target for its hostname.

```python
async def hello(t):
    result = await t.command(["hostname"])
    t.info(result.stdout)


async def playbook(run):
    await run.each(hello)
```

```sh
pybarge inventory.py playbook.py
```

[Read the documentation →](https://github.com/QuarticCat/pybarge/tree/main/docs)

## Acknowledgments

Thanks to the teams behind [Ansible](https://github.com/ansible/ansible)
and [pyinfra](https://github.com/pyinfra-dev/pyinfra), the two main
inspirations for pybarge.
