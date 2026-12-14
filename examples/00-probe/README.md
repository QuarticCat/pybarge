# 00 · Check SSH access

Use a host named `web` in your OpenSSH configuration, or replace `web` in
[the inventory](inventories/demo.py) with your SSH alias.

```sh
uv run pybarge inventories/demo.py playbooks/probe.py
```

[The playbook](playbooks/probe.py) runs `true` on the remote host. The check
makes no changes, so a successful run reports one unchanged target.

```text
--> probe  (1/1)
    [web]  OK

--> Recap  (1 target)  0 changed  1 unchanged  0 failed
```

If the check fails, try `ssh -T -o BatchMode=yes web true` to see the
OpenSSH error directly.
