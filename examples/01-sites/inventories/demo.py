"""Two independent sites sharing an OpenSSH alias."""

from pybarge import Inventory

# Use the default web root for the public site.
inventory: Inventory = {
    "$vars": {
        "$timeout": 60,
        "root": "~/www",
    },
    "external": {
        "public": {
            "$host": "web",
            "site": "public",
        },
    },

    # The staff site uses a separate directory on the same machine.
    "internal": {
        "$vars": {
            "$timeout": 120,
            "root": "~/intranet",
        },
        "staff": {
            "$host": "web",
            "site": "internal",
        },
    },
}  # fmt: skip
