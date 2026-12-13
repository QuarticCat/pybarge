"""Run three independent clocks under one SSH account."""

from pybarge import Inventory

# Clocks update every two seconds by default.
inventory: Inventory = {
    "$vars": {
        "interval": 2,
    },

    # The eastern clocks share a time zone.
    "east": {
        "$vars": {
            "zone": "Asia/Tokyo",
        },
        "station": {
            "$host": "web",
        },

        # The museum updates twice as often.
        "museum": {
            "$host": "web",
            "interval": 1,
        },
    },

    # The harbor sets its time zone directly.
    "west": {
        "harbor": {
            "$host": "web",
            "zone": "Europe/Lisbon",
        },
    },
}  # fmt: skip
