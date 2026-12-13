# 02 · Run three clocks on one host

A station, a museum and a harbor share one [clock script](clock.sh).
Each has its own settings, process and output in `~/pybarge-demo/clocks/<target>/`.

Point `web` at a test Linux account where background jobs survive SSH logout.
It needs zoneinfo, rsync, `flock`, GNU coreutils and `find`. Let each
deployment finish before starting another for the same clock.

## Start the clocks

```sh
uv run pybarge inventories/demo.py playbooks/deploy.py
ssh web 'cat ~/pybarge-demo/clocks/station/time.txt'
```

[The playbook](playbooks/deploy.py) uploads the script, configures time zones,
starts the workers and checks that each clock is ticking.

## Change one clock

In [the inventory](inventories/demo.py), change the museum's `interval`
from 1 to 3 seconds. Redeploy the two clocks in the `east` group.

```sh
uv run pybarge inventories/demo.py playbooks/deploy.py -g east
```

Only the museum should restart. The station keeps running and the harbor
is outside the selection.

## Stop the clocks

```sh
uv run pybarge inventories/demo.py playbooks/undeploy.py
```

The workers finish their current tick and exit. Logs and settings remain
on the host.
