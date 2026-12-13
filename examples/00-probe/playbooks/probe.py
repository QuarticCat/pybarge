"""Check SSH access without modifying the target."""

from pybarge import Run, Target


def probe(t: Target) -> bool:
    """Confirm that the remote login shell can execute a command."""
    t.command(["true"])
    return False


def playbook(run: Run) -> None:
    """Probe all selected targets in one task."""
    run.each(probe)
