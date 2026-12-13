"""Two groups share a stable build while a third previews a new format."""

from pybarge import Inventory

# Use the stable build and UTC unless overridden.
inventory: Inventory = {
    "$vars": {
        "branch": "stable",
        "zone": "UTC",
        "interval": 2,
    },

    # Two displays share a build but show different time zones.
    "lobby": {
        "desk": {
            "$host": "web",
        },
        "cafe": {
            "$host": "web",
            "zone": "Europe/Paris",
        },
    },

    # Only the preview group needs the second build.
    "preview": {
        "$vars": {
            "branch": "preview",
            "interval": 1,
        },
        "studio": {
            "$host": "web",
        },
    },

    # The terrace reuses the lobby build.
    "garden": {
        "terrace": {
            "$host": "web",
            "zone": "America/Lima",
        },
    },
}  # fmt: skip
