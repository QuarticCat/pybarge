# 03 · Release multiple branches

Four displays use two Git branches. [The playbook](playbooks/deploy.py)
builds each selected branch once with `run.map`, then uses `run.each` to
install, start and verify the clocks before publishing their display links.

| Group | Targets | Branch | Output |
| --- | --- | --- | --- |
| lobby | desk, cafe | stable | Time |
| garden | terrace | stable | Time |
| preview | studio | preview | Date and time |

Point `web` at a test Linux account where background jobs survive SSH logout.
It needs zoneinfo, rsync, `flock`, GNU coreutils and `find`. Let each
deployment finish before starting another for the same display.

## Build and deploy

[The setup script](prepare.sh) uses Git and GNU sed to create a temporary
local repository. Keep the same shell so `CLOCK_REPO` stays set.

```sh
CLOCK_REPO=$(sh prepare.sh)
export CLOCK_REPO
uv run pybarge inventories/demo.py playbooks/deploy.py
ssh web 'cat ~/pybarge-demo/displays/desk ~/pybarge-demo/displays/studio'
```

The full run builds `stable` and `preview`. If either build fails, uploads
never start. Try selecting just `cafe` and `terrace`. They share one
`stable` build across two groups.

```sh
uv run pybarge inventories/demo.py playbooks/deploy.py -g 'lob*' -g 'gar*' -t '*e'
```

## Optional daily snapshots

[Schedule a snapshot](playbooks/schedule.py) for `studio` at 06:15 in the
server's time zone. This edits the SSH user's crontab and requires Python
3.10+ as `python3` and a Cronie-compatible `crontab` on the server. A warning
about a missing snapshot is expected before the first run.

```sh
uv run pybarge inventories/demo.py playbooks/schedule.py -g preview
```

Remove the job before stopping the clocks.

```sh
uv run pybarge inventories/demo.py playbooks/unschedule.py -g preview
```

## Stop the clocks

```sh
uv run pybarge inventories/demo.py playbooks/undeploy.py
printf '%s\n' "$CLOCK_REPO"
```

This removes the display links and leaves the worker directories under
`~/pybarge-demo/releases/`. You can delete the printed local Git directory
when you finish.
