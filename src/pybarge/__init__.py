"""Deploy over OpenSSH with Python playbooks.

Define an `Inventory` and an async `playbook(run)`. Use `run.each` for
per-target tasks and `run.map` for shared work on the controller.
See `pybarge.inventory` for the inventory format and `Target` for remote operations.
"""

from . import local
from .inventory import Inventory
from .runner import Run, task
from .target import Target
from .transport import CommandResult

__all__ = ["CommandResult", "Inventory", "Run", "Target", "local", "task"]
