"""Define an inventory as a Python mapping from group names to target mappings.

The optional `Inventory` type annotation describes the shape of the mapping.
Each group maps unique target names to their settings. Use an empty mapping
for a target with no overrides. Groups and inventories may be empty.

Reserved keys:
    $vars: Defaults at the inventory or group level. Group values override
        inventory values and target settings override both. Each override
        replaces the entire value, including any nested mapping or list.
    $timeout: Positive, finite seconds per remote operation. Set it inside
        `$vars` for shared defaults or directly on a target. Omit to inherit
        or set to `None` to remove a limit. The default is unlimited.
    $retries: Extra attempts after a task raises an exception. Set to zero
        to disable retries. The default is zero.
    $retry_delay: Nonnegative, finite seconds between attempts. The default
        is five seconds. Zero allows an immediate retry.
    $host: OpenSSH alias for one target. It defaults to the target name.
        Multiple targets may share an alias. An alias must start with an
        ASCII letter or digit and contain only those characters, dots,
        underscores and hyphens.

Set `$timeout`, `$retries` and `$retry_delay` in `$vars` or on a target.
Each explicit `@task` option overrides its corresponding target setting.
Local map inputs inherit only the inventory's retry settings.

Keys must be strings. Each target belongs to one group and its name must
be unique across the inventory. Other keys starting with `$` are rejected
at these levels. Ordinary settings such as `host` remain in `Target.vars`.
The loader validates the whole inventory before applying any filters.

Example:
    inventory: Inventory = {
        "$vars": {
            "$timeout": 60,
            "workers": 2,
        },
        "web": {
            "$vars": {
                "workers": 4,
            },
            "blue": {
                "$host": "web01",
            },
            "green": {
                "$host": "web01",
                "$timeout": 120,
                "workers": 8,
            },
        },
    }

Here `blue` inherits four workers and `green` overrides the count with eight.
Both connect to `web01` and appear in declaration order.
"""

import fnmatch
import math
import re
from collections.abc import Container, Iterator, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from .target import Target, Vars
from .transport import Transport

# Reserved inventory keys stay separate from application variables.
_VARS = "$vars"
_HOST = "$host"
_TIMEOUT = "$timeout"
_RETRIES = "$retries"
_RETRY_DELAY = "$retry_delay"
_SETTINGS = (_TIMEOUT, _RETRIES, _RETRY_DELAY)

type Group = Mapping[str, Vars]
type Inventory = Mapping[str, Group | Vars]
"""Type annotation for the mapping exported as `inventory` in a Python file.

Map groups to named targets. Set defaults under `$vars` at the top level
or within a group and override them directly on each target. Use `$timeout`
for operation limits and `$host` on a target to choose an SSH alias.
See `pybarge.inventory` for an example.
"""


@dataclass(frozen=True, slots=True)
class Settings:
    """Resolved execution defaults for one inventory layer."""

    timeout: float | None = None
    retries: int = 0
    retry_delay: float = 5


def _mapping(value: object, path: str, *reserved: str) -> Vars:
    """Check string keys and the reserved settings allowed at this level."""
    if not isinstance(value, Mapping):
        raise TypeError(f"{path} must be a mapping")
    for key in value:
        if not isinstance(key, str):
            raise TypeError(f"{path} must have string keys")
        if key.startswith("$") and key not in reserved:
            raise ValueError(f"Unexpected reserved key {key!r} in {path}")
    return value


def validate_timeout(value: object, path: str) -> float | None:
    """Validate an inventory or task timeout in seconds, allowing None to clear it."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{path} must be a number or None")
    if value <= 0 or not math.isfinite(value):
        raise ValueError(f"{path} must be positive and finite")
    return value


def validate_retries(value: object, path: str) -> int:
    """Validate the number of additional attempts."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{path} must be an integer")
    if value < 0:
        raise ValueError(f"{path} must be nonnegative")
    return value


def validate_retry_delay(value: object, path: str) -> float:
    """Allow immediate retries and finite delays in seconds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{path} must be a number")
    if value < 0 or not math.isfinite(value):
        raise ValueError(f"{path} must be nonnegative and finite")
    return value


def _settings(values: dict[str, object], path: str, parent: Settings) -> Settings:
    """Extract execution settings and validate overrides before filtering."""
    if not any(key in values for key in _SETTINGS):
        return parent

    # Inherited values were validated at the layer that supplied them.
    timeout, retries, retry_delay = parent.timeout, parent.retries, parent.retry_delay
    if _TIMEOUT in values:
        timeout = validate_timeout(values.pop(_TIMEOUT), f"{path}.{_TIMEOUT}")
    if _RETRIES in values:
        retries = validate_retries(values.pop(_RETRIES), f"{path}.{_RETRIES}")
    if _RETRY_DELAY in values:
        retry_delay = validate_retry_delay(values.pop(_RETRY_DELAY), f"{path}.{_RETRY_DELAY}")
    return Settings(timeout, retries, retry_delay)


def _layer(value: object, path: str, parent: Settings) -> tuple[Vars, Settings, dict[str, object]]:
    """Separate defaults from named groups or targets without mutating the input."""
    members = dict(_mapping(value, path, _VARS))
    vars_path = f"{path}.{_VARS}"
    defaults = dict(_mapping(members.pop(_VARS, {}), vars_path, *_SETTINGS))
    settings = _settings(defaults, vars_path, parent)
    return defaults, settings, members


def _validate_name(name: str, kind: str) -> None:
    """Reject blank names and names containing nonprintable characters."""
    if not name.strip() or not name.isprintable():
        raise ValueError(f"Invalid {kind} name: {name!r}")


def _expand(group: str, value: object, defaults: Vars, parent: Settings, transport: Transport) -> Iterator[Target]:
    """Merge global, group and target variables for each target in a group."""
    _validate_name(group, "group")
    path = f"inventory.{group}"
    group_vars, group_settings, targets = _layer(value, path, parent)
    shared = {**defaults, **group_vars}

    # Extract framework settings after merging so ordinary variables stay separate.
    for name, config in targets.items():
        _validate_name(name, "target")
        target_path = f"{path}.{name}"
        target_vars = {**shared, **_mapping(config, target_path, _HOST, *_SETTINGS)}
        host = target_vars.pop(_HOST, name)
        settings = _settings(target_vars, target_path, group_settings)
        if not isinstance(host, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", host):
            raise ValueError(f"Invalid SSH alias for target {name!r}: {host!r}")

        # Keep the resolved settings available separately from application data.
        yield Target(
            name,
            host,
            group,
            MappingProxyType(target_vars),
            transport,
            timeout=settings.timeout,
            retries=settings.retries,
            retry_delay=settings.retry_delay,
        )


def _match(patterns: Sequence[str], names: Mapping[str, object]) -> Container[str]:
    """Reuse the original names when the filter is omitted."""
    if isinstance(patterns, str):
        patterns = (patterns,)
    elif not patterns:
        return names

    # Keep names such as worker[1] literal even when worker1 also exists.
    selected: set[str] = set()
    for pattern in patterns:
        if pattern in names:
            selected.add(pattern)
        else:
            selected.update(fnmatch.filter(names, pattern))
    return selected


def resolve(
    inventory: object, groups: Sequence[str], targets: Sequence[str], transport: Transport
) -> tuple[tuple[Target, ...], Settings]:
    """Validate all targets and return the selection and inventory defaults."""
    defaults, settings, specs = _layer(inventory, "inventory", Settings())
    by_name: dict[str, Target] = {}

    # A target has a single owner even when its SSH alias is shared.
    for group, value in specs.items():
        for target in _expand(group, value, defaults, settings, transport):
            if target.name in by_name:
                owner = by_name[target.name].group
                raise ValueError(f"Duplicate target {target.name!r} in groups {owner!r} and {group!r}")
            by_name[target.name] = target

    # Intersect both filters in declaration order.
    group_names = _match(groups, specs)
    target_names = _match(targets, by_name)
    selected = tuple(t for t in by_name.values() if t.group in group_names and t.name in target_names)
    return selected, settings


def select(
    inventory: object, groups: Sequence[str], targets: Sequence[str], transport: Transport
) -> tuple[Target, ...]:
    """Return the selected targets in inventory order."""
    targets_in_order, _ = resolve(inventory, groups, targets, transport)
    return targets_in_order
