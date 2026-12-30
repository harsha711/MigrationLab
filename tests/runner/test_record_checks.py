"""Exercise the shared staged checks through an independent in-memory client."""

from types import SimpleNamespace

import pytest

from migproto.core.runlog import RunLog
from migproto.definitions.migration import NullableTextRename
from migproto.runner import record_checks


class Reader:
    rename = NullableTextRename("catalog", "products", "sku", "summary", "blurb")

    def __init__(self):
        self.columns = {"summary": {1: "seeded text", 2: None}}

    def introspect(self, log, dbname):
        state = {
            "table": self.rename.table,
            "table_exists": True,
            "schema_hash": "catalog-schema",
            "primary_key": ["sku"],
            "columns": {
                "sku": {"type": "bigint", "nullable": False},
                **{name: {"type": "text", "nullable": True} for name in self.columns},
            },
        }
        log.scope["schema_state"] = state
        return state

    def values(self, dbname, column):
        return list(self.columns[column].items()), None


class Client:
    def __init__(self, storage, column):
        self.storage = storage
        self.column = column
        self.running = True

    def alive(self):
        return self.running

    def read(self, key):
        return self.storage.columns[self.column][key]

    def write(self, key, value):
        for column in self.storage.columns.values():
            column[key] = value

    def create(self, value):
        key = max(self.storage.columns[self.column]) + 1
        self.write(key, value)
        return key


@pytest.mark.parametrize("fault", [None, "lost-seed", "wrong-table", "wrong-key"])
def test_record_checks_with_an_independent_client(tmp_path, fault, monkeypatch):
    log = RunLog("staged", root=tmp_path)
    storage = Reader()
    old, new = Client(storage, "summary"), Client(storage, "blurb")
    scenario = SimpleNamespace(old_version="catalog-old", variants={})
    ctx = record_checks.start(log, "disposable", scenario, "catalog-new",
                              {"old": old, "new": new}, "template", storage,
                              {"old": None, "new": None})

    storage.columns["blurb"] = storage.columns["summary"].copy()
    record_checks.after_sql(ctx, {"id": "copy", "phase": "backfill"})
    record_checks.deployed(ctx, "deploy")
    old.running = False
    record_checks.retired(ctx, "retire")
    del storage.columns["summary"]
    if fault == "lost-seed":
        del storage.columns["blurb"][1]
    if fault in ("wrong-table", "wrong-key"):
        inspect = storage.introspect

        def wrong_schema(log, dbname):
            state = inspect(log, dbname)
            if fault == "wrong-table":
                state["table"] = "other_products"
            else:
                state["primary_key"] = ["id"]
            return state

        monkeypatch.setattr(storage, "introspect", wrong_schema)
    record_checks.after_sql(ctx, {"id": "drop", "phase": "contract"})

    assert record_checks.finish(ctx) is (fault is None)
    evidence = {check["name"]: check for check in log.checks}
    assert evidence["case.old_write_new_read"]["app_id"] == "catalog"
    assert evidence["mandatory_checks_ran"]["outcome"] == "pass"
    assert evidence["final.preservation.blurb"]["observed"]["missing"] == int(fault == "lost-seed")
    assert evidence["final.columns"]["outcome"] == (
        "fail" if fault in ("wrong-table", "wrong-key") else "pass")
