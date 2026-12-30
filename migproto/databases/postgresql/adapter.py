"""The PostgreSQL implementation of `migproto.databases.base.DatabaseAdapter`."""

from . import db, schema
from ..base import ColumnSchema


class PostgresAdapter:
    """PostgreSQL through migproto/databases/postgresql/db.py, whose target and statement guards always apply."""

    def run_guarded(self, dbname: str, statements: list[str]) -> list[dict]:
        return db.run_guarded(dbname, statements)

    def columns(self, dbname: str, table: str) -> list[str]:
        return db.columns(dbname, table)

    def column_schema(self, dbname: str, table: str) -> dict[str, ColumnSchema]:
        from . import records
        return records.column_schema(dbname, table)

    def schema_objects(self, dbname: str, ignore_tables: tuple[str, ...] = ()) -> dict[str, str]:
        return schema.schema_objects(dbname, ignore_tables)
