"""Map groups to targets in a Python file exporting `inventory`.

Each target has a unique name and belongs to one group. Use `{}` for a
target with no overrides. Groups and inventories may be empty.

Reserved keys:
    $vars: Inventory or group defaults. Target values override group
        defaults, which override inventory defaults. Each override
        replaces the entire value, including nested mappings and lists.
    $host: OpenSSH alias, defaulting to the target name. May be shared.
    $timeout: Positive seconds per remote call. `None` clears
        the limit and is the default.
    $retries: Extra attempts after an exception (default 0).
    $retry_delay: Nonnegative seconds between attempts (default 5).

Set execution options in `$vars` or directly on a target.

Unknown `$` keys are rejected. Ordinary settings such as `host` appear in `Target.vars`.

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
"""

import fnmatch
import re
from collections.abc import Container, Iterator, Mapping, Sequence
from types import MappingProxyType
from typing import Annotated

from msgspec import Meta, Struct, ValidationError, convert
from msgspec.structs import asdict

from .target import Target, Vars

type Group = Mapping[str, Vars]
type Inventory = Mapping[str, Group | Vars]
"""Type of the inventory mapping. See `pybarge.inventory` for an example."""


class Settings(Struct, frozen=True):
    """Execution defaults and constraints shared by inventory and tasks."""

    timeout: Annotated[float, Meta(gt=0)] | None = None
    retries: Annotated[int, Meta(ge=0)] = 0
    retry_delay: Annotated[float, Meta(ge=0)] = 5


# Reserved inventory keys stay separate from application variables.
_VARS = "$vars"
_HOST = "$host"
_SETTINGS = tuple(f"${key}" for key in Settings.__struct_fields__)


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


def validate_options(options: Vars, path: str) -> Settings:
    """Validate execution options with the task or inventory location."""
    try:
        return convert(options, type=Settings)
    except ValidationError as exc:
        raise ValidationError(f"{path}: {exc}") from None


def _settings(values: dict[str, object], path: str, parent: Settings) -> Settings:
    """Extract execution settings and validate overrides before filtering."""
    options = {key[1:]: values.pop(key) for key in _SETTINGS if key in values}
    return validate_options(asdict(parent) | options, path) if options else parent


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


def _expand(group: str, value: object, defaults: Vars, parent: Settings) -> Iterator[Target]:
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
        yield Target(name, host, group, MappingProxyType(target_vars), **asdict(settings))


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


def resolve(inventory: object, groups: Sequence[str], targets: Sequence[str]) -> tuple[tuple[Target, ...], Settings]:
    """Validate all targets and return the selection and inventory defaults."""
    defaults, settings, specs = _layer(inventory, "inventory", Settings())
    by_name: dict[str, Target] = {}

    # A target has a single owner even when its SSH alias is shared.
    for group, value in specs.items():
        for target in _expand(group, value, defaults, settings):
            if target.name in by_name:
                owner = by_name[target.name].group
                raise ValueError(f"Duplicate target {target.name!r} in groups {owner!r} and {group!r}")
            by_name[target.name] = target

    # Intersect both filters in declaration order.
    group_names = _match(groups, specs)
    target_names = _match(targets, by_name)
    selected = tuple(t for t in by_name.values() if t.group in group_names and t.name in target_names)
    return selected, settings
