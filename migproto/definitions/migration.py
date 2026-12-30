"""Parse version 1 migration declarations without application bindings."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*")
_REQUIREMENTS = (
    "preserve_values",
    "preserve_existing_rows",
    "old_version_writable",
    "new_version_writable",
    "remove_source_after_retirement",
)


@dataclass(frozen=True)
class NullableTextRename:
    app: str
    table: str
    key: str
    source: str
    target: str


def _table(value: Any, section: str, *fields: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise ValueError(f"{section} must be a TOML table")
    missing = set(fields) - value.keys()
    unknown = value.keys() - set(fields)
    if missing or unknown:
        raise ValueError(f"{section} has missing fields {sorted(missing)} "
                         f"and unknown fields {sorted(unknown)}")
    return value


def _identifier(value: Any, field: str) -> str:
    if type(value) is not str or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase identifier")
    return value


def _column(value: Any, section: str) -> str:
    column = _table(value, section, "column", "type", "nullable")
    if column["type"] != "text" or column["nullable"] is not True:
        raise ValueError(f"{section} must be nullable text")
    return _identifier(column["column"], f"{section}.column")


def load(path: str | Path) -> tuple[NullableTextRename, dict[str, Any]]:
    """Read a nullable text rename and return its validated TOML data."""
    with Path(path).open("rb") as file:
        data = tomllib.load(file)
    _table(data, "migration", "version", "app", "change", "source", "target", "requirements")
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("migration.version must be the integer 1")
    app = _identifier(data["app"], "migration.app")
    change = _table(data["change"], "change", "kind", "table", "key")
    if change["kind"] != "rename-column":
        raise ValueError('change.kind must be "rename-column"')
    table = _identifier(change["table"], "change.table")
    key = _identifier(change["key"], "change.key")
    source = _column(data["source"], "source")
    target = _column(data["target"], "target")
    if len({key, source, target}) != 3:
        raise ValueError("change.key, source.column, and target.column must be distinct")
    requirements = _table(data["requirements"], "requirements", *_REQUIREMENTS)
    for field in _REQUIREMENTS:
        if requirements[field] is not True:
            raise ValueError(f"requirements.{field} must be true")
    return NullableTextRename(app, table, key, source, target), data
