"""Edit the SSH user's crontab under a lock."""

import fcntl
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path


def read_table() -> bytes:
    """Treat only Cronie's missing-table diagnostic as an empty table."""
    result = subprocess.run(["crontab", "-l"], capture_output=True, check=False)
    if result.returncode == 0:
        return result.stdout

    # Never replace an existing table after a failed read.
    missing = b"no crontab for " + os.fsencode(pwd.getpwuid(os.geteuid()).pw_name)
    if result.returncode == 1 and not result.stdout and result.stderr.rstrip(b"\n") == missing:
        return b""
    sys.exit(result.stderr.decode(errors="replace").strip() or "Cannot read crontab")


def is_job(line: bytes) -> bool:
    """Leave full schedule validation to crontab."""
    fields = line.split(maxsplit=5)
    if fields and fields[0].startswith(b"@"):
        return len(fields) >= 2
    return len(fields) == 6 and fields[0][0] in b"0123456789*~"


def edit(old: bytes, name: str, job: str) -> bytes:
    """Replace one marker and its job, preserving unrelated bytes."""
    marker = f"# pybarge-name={name}".encode()
    entry = [marker, job.encode()] if job else []
    lines = old.split(b"\n")
    count = lines.count(marker)
    if count > 1:
        sys.exit("Duplicate cron entry")
    if not count and not job:
        return old

    # Keep a final newline so a trailing marker always has a line to check.
    if lines[-1]:
        lines.append(b"")
    if count:
        index = lines.index(marker)
        if not is_job(lines[index + 1]):
            sys.exit("Expected a cron job after the marker")
        lines[index : index + 2] = entry
    else:
        lines[-1:-1] = entry
    return b"\n".join(lines)


if __name__ == "__main__":
    # Read the request before taking the per-account lock.
    params = json.load(sys.stdin.buffer)
    os.environ["LC_ALL"] = "C"
    os.umask(0o077)
    with (Path.home() / ".pybarge-cron.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = read_table()
        new = edit(old, **params)

        # Report a change only after crontab accepts the whole table.
        changed = old != new
        if changed:
            subprocess.run(["crontab", "-"], input=new, check=True)
        print("changed" if changed else "unchanged")
