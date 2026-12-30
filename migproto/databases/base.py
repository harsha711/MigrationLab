"""What the staged runner needs from a database. It covers only what the runner uses.

The runner keeps run database creation and cleanup. Locks are not offered.
See docs/guides/adapters.md."""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class ColumnSchema:
    """The small, typed part of a column definition used by migration review."""

    type: str
    nullable: bool


@runtime_checkable
class ColumnSchemaReader(Protocol):
    def column_schema(self, dbname: str, table: str) -> dict[str, ColumnSchema]:
        """Return column metadata, or an empty mapping when the table is missing.

        Raise NotImplementedError when the database cannot inspect this table kind;
        raise other errors when an inspection that should be complete fails.
        """
        ...


class DatabaseAdapter(Protocol):
    def run_guarded(self, dbname: str, statements: list[str]) -> list[dict]:
        """Run plan SQL on a disposable run database; one {"sql", "rowcount"} per statement.
        An implementation must refuse other databases and denied statements before running any."""
        ...

    def columns(self, dbname: str, table: str) -> list[str]:
        """Column names in table order."""
        ...

    def schema_objects(self, dbname: str, ignore_tables: tuple[str, ...] = ()) -> dict[str, str]:
        """{"kind name": hash of the definition} for every user object the database can describe,
        except `ignore_tables` and what belongs to them. Must raise rather than leave out what it
        could not read, and must not return rows or definitions."""
        ...


def schema_changes(before: dict[str, str], after: dict[str, str]) -> dict[str, list[str]]:
    """Names of the objects that differ between two `schema_objects` results."""
    return {"added": sorted(after.keys() - before.keys()),
            "removed": sorted(before.keys() - after.keys()),
            "changed": sorted(k for k in before.keys() & after.keys() if before[k] != after[k])}
