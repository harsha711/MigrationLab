import json
import tomllib
from pathlib import Path

import pytest

from migproto.definitions import migration, scenarios

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/apps/tickets/migration.toml"


@pytest.mark.parametrize(("path", "scenario_id", "expected"), [
    (EXAMPLE, "tickets-rename-memo",
     migration.NullableTextRename("tickets", "tickets_ticket", "id", "memo", "internal_memo")),
    (EXAMPLE.with_name("case.toml"), "tickets-rename-description",
     migration.NullableTextRename("tickets", "support_case", "case_id", "description", "details")),
])
def test_example_compiles_to_built_in_tickets_scenario(path, scenario_id, expected):
    scenario, declaration = scenarios.load_migration(path)

    assert scenario == scenarios.get_staged(scenario_id)
    assert scenarios.ticket_rename(scenario_id) == expected
    assert declaration == tomllib.loads(path.read_text(encoding="utf-8"))
    assert json.loads(json.dumps(declaration)) == declaration


def test_parser_can_describe_other_tables_and_columns(tmp_path):
    path = tmp_path / "migration.toml"
    text = EXAMPLE.read_text(encoding="utf-8")
    path.write_text(text.replace("tickets_ticket", "jobs_job").replace("memo", "description"),
                    encoding="utf-8")

    rename, _ = migration.load(path)

    assert rename == migration.NullableTextRename(
        "tickets", "jobs_job", "id", "description", "internal_description",
    )


@pytest.mark.parametrize(("original", "replacement", "error"), [
    ("version = 1", "", "missing fields"),
    ("version = 1", "version = true", "integer 1"),
    ("version = 1", "version = 2", "integer 1"),
    ("version = 1", "version = 1\nextra = true", "unknown fields"),
    ('app = "tickets"', 'app = "other"', "no registered migration binding"),
    ('app = "tickets"', "app = 3", "migration.app"),
    ('kind = "rename-column"', 'kind = "drop-column"', "change.kind"),
    ('table = "tickets_ticket"', 'table = "tickets.other"', "change.table"),
    ('table = "tickets_ticket"', 'table = "other_table"', "Tickets only supports"),
    ('key = "id"', 'key = "other_key"', "Tickets only supports"),
    ('key = "id"', 'key = "memo"', "must be distinct"),
    ('column = "memo"', 'column = "internal_memo"', "must be distinct"),
    ('column = "memo"', 'column = "new_memo"', "Tickets only supports"),
    ('column = "internal_memo"', 'column = "other_memo"', "Tickets only supports"),
    ('column = "internal_memo"', 'column = "NewMemo"', "target.column"),
    ('column = "memo"', 'column = "memo"\nsql = "SELECT 1"', "unknown fields"),
    ('type = "text"', 'type = "varchar"', "nullable text"),
    ("nullable = true", "nullable = 1", "nullable text"),
    ("nullable = true", "nullable = false", "nullable text"),
    ("old_version_writable = true", "", "missing fields"),
    ("new_version_writable = true", "new_version_writable = false", "must be true"),
    ("preserve_existing_rows = true", "preserve_existing_rows = 1", "must be true"),
    ("[requirements]", "[[requirements]]", "must be a TOML table"),
    ("[requirements]", "[requirements", "Expected"),
])
def test_invalid_declaration_is_rejected(tmp_path, original, replacement, error):
    path = tmp_path / "migration.toml"
    text = EXAMPLE.read_text(encoding="utf-8")
    path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

    with pytest.raises(ValueError, match=error):
        scenarios.load_migration(path)


@pytest.mark.parametrize(("original", "replacement"), [
    ('table = "support_case"', 'table = "tickets_ticket"'),
    ('key = "case_id"', 'key = "id"'),
    ('column = "description"', 'column = "memo"'),
    ('column = "details"', 'column = "internal_memo"'),
])
def test_mixed_tickets_binding_is_rejected(tmp_path, original, replacement):
    path = tmp_path / "migration.toml"
    text = EXAMPLE.with_name("case.toml").read_text(encoding="utf-8")
    path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

    with pytest.raises(ValueError, match="Tickets only supports"):
        scenarios.load_migration(path)


@pytest.mark.parametrize("scenario_id", ["rename-note", "missing"])
def test_ticket_rename_refuses_unregistered_scenario(scenario_id):
    with pytest.raises(KeyError):
        scenarios.ticket_rename(scenario_id)
