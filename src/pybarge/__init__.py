"""Deploy with Python, OpenSSH, and rsync.

Use `Inventory` to annotate the mapping in an inventory file. See
`pybarge.inventory` for the group structure, reserved keys and an example.

Create a `Run(inventory)` or use the run supplied by the CLI. Each
function passed to `run.each` receives a `Target` first and returns a boolean
change flag. Use `@task("Title")` to label the task in the output.

Use `Target.command`, `Target.shell` or `Target.python` to obtain a
`CommandResult` with captured output. `Target.rsync` and `Target.cron`
return a change flag directly.

Use `local.command` and `local.shell` to run programs and scripts on the controller.
"""

from . import local
from .inventory import Inventory
from .runner import Run, task
from .target import Target
from .transport import CommandResult

__all__ = ["CommandResult", "Inventory", "Run", "Target", "local", "task"]
