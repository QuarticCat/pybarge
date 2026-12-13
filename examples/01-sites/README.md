# 01 · Publish two sites on one host

Point the SSH alias `web` at a test account with rsync. [The playbook](playbooks/deploy.py)
uploads files to `~/www/public/` and `~/intranet/internal/`. Use empty
directories for this example.

```sh
mkdir -p dist/public dist/internal
printf 'Welcome\n' > dist/public/index.html
printf 'Staff only\n' > dist/internal/index.html
uv run pybarge inventories/demo.py playbooks/deploy.py
```

Each site gets its own row, even though both use the same SSH alias.

```text
--> Sync sites  (2/2)
    [public]  CHANGED
    [staff]   CHANGED

--> Check home pages  (2/2)
    [public]  OK
    [staff]   OK
```

Run the last command again. Both sites should report `OK`. To update only
the staff site, select it by name.

```sh
printf 'Staff news\n' > dist/internal/index.html
uv run pybarge inventories/demo.py playbooks/deploy.py -t staff
```

In [the inventory](inventories/demo.py), `public` inherits the global root
directory and 60-second timeout. The `internal` group overrides both for
`staff`. Its upload and verification each have 120 seconds to finish.
