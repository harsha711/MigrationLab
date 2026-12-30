"""Migration scenarios the runner can review (manual definitions, provenance: manual).

A scenario names the schema change under review, the new application versions that implement
it, and the runner-side checks that decide pass/fail. Each new version is a git worktree built
from `research/scenarios/patches/<version>/` (see setup_env.ensure_worktrees):

- `apply` variant: the naive Django change; deploying it runs its migration's real SQL.
- `state_only` variant: same code, migration wrapped in SeparateDatabaseAndState so the plan's
  SQL stages own the schema change.

`rename-note` is the original User.note -> customer_note scenario; its checks keep their
original, rename-specific form (`rename_hooks`) so existing results do not change.
Scripted plans live in research/scenarios/proposals/scripted/<id>/ and expected verdicts in
research/scenarios/proposals/manual/scenarios/<id>.json; neither may be shown to evaluated agents.
"""

import re
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from ..core.config import VENDOR, WORKTREES
from ..databases.base import ColumnSchema
from . import migration
from .merge_data import seed_groups

APP_LABEL = "account"
TABLE = "account_user"
PREVIOUS_MIGRATION = "0106_merge_20260807_0748"   # pinned head; rollback checks migrate back here
ALL_PHASES = ("expand", "backfill", "deploy", "contract")
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True)
class Variant:
    version: str      # worktree key; research/scenarios/patches/<version>/ holds its patch series
    migration: str    # Django migration name in APP_LABEL


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    change: dict
    variants: dict[str, Variant]
    cases: tuple[str, ...]
    preserve: tuple[str, ...] = ("note",)
    not_null: tuple[str, ...] = ()
    absent_after_contract: tuple[str, ...] = ()
    present_after_contract: tuple[str, ...] = ()
    # Declared columns verified against database metadata after a plan completes.
    final_schema: dict[str, ColumnSchema] = field(default_factory=dict)
    new_app_note_ops: bool = True
    rename_hooks: bool = False
    tags: tuple[str, ...] = field(default=())
    # Old application version (worktree key). "old" is the pinned, unmodified Saleor; a scenario
    # can ship its own old version when the behaviour under test lives in old code (A8).
    old_version: str = "old"
    # Legacy data created in each run database before the old app starts (manual SQL, run
    # through the guard). Never touches the template.
    prepare_sql: tuple[str, ...] = ()
    # Columns whose values for pre-existing rows must not change during the rollout.
    unchanged: tuple[str, ...] = ()
    # Phases after which `not_null` columns are checked (a column may legitimately hold NULLs
    # right after an expand stage, before its backfill).
    not_null_phases: tuple[str, ...] = ALL_PHASES
    # New table that takes over `note` and `language_code`, one row per customer (`user_id`).
    moved_to: str | None = None
    # The change merges customers whose emails differ only in capitals (see merge_state.py).
    merges: bool = False
    # Identifiers the agents' code search looks for, when the changed columns would match too much.
    search: tuple[str, ...] = ()
    # Saleor tests that check behaviour the change removes on purpose. The second judge ignores
    # them for both versions and says so.
    removed_tests: tuple[str, ...] = ()
    # How the two versions write, for the agents, when the general sentence does not fit.
    writes: tuple[str, ...] = ()
    app_id: str = "saleor"

    def variant(self, migration: str) -> Variant:
        if migration not in self.variants:
            raise KeyError(f"scenario {self.id} has no {migration!r} variant "
                           f"(has {sorted(self.variants)})")
        return self.variants[migration]


RENAME_CASES = ("old_write_new_read", "new_write_old_read", "old_create_new_read",
                "new_create_old_read", "alternating_same_user", "clear_from_old",
                "clear_from_new", "unicode_new_write_old_read")


def _change(description: str, **columns) -> dict:
    return {"description": description, "table": TABLE, **columns}


SCENARIOS: dict[str, Scenario] = {s.id: s for s in [
    Scenario(
        id="rename-note", title="A1: rename a column (User.note -> customer_note)",
        change=_change("Rename Django field User.note (account_user.note, text NULL) to "
                       "customer_note. Keep the public GraphQL field name note.",
                       old_column="note", new_column="customer_note"),
        variants={"apply": Variant("new-unsafe", "0107_rename_user_note_customer_note"),
                  "state_only": Variant("new-staged", "0107_rename_user_note_customer_note")},
        cases=RENAME_CASES, preserve=("note", "customer_note"), rename_hooks=True,
        tags=("A1",),
    ),
    Scenario(
        id="add-optional-column", title="D1: add an optional column the old app ignores",
        change=_change("Add an optional field User.nickname (varchar, NULL allowed). Old code "
                       "never reads or writes it.", new_column="nickname"),
        variants={"apply": Variant("add-optional-column/apply", "0107_user_nickname")},
        cases=RENAME_CASES, tags=("D1", "safe-control"),
    ),
    Scenario(
        id="rename-db-column", title="D3: rename in code only, keep the database column (db_column)",
        change=_change("Rename the Django attribute User.note to customer_note while keeping the "
                       "database column name note via db_column. Keep GraphQL field note.",
                       old_column="note", new_attribute="customer_note"),
        variants={"apply": Variant("rename-db-column/apply", "0107_user_note_db_column")},
        cases=RENAME_CASES, present_after_contract=("note",), tags=("D3", "safe-control"),
    ),
    Scenario(
        id="add-required-column", title="A4: add a required (NOT NULL) column with a default",
        change=_change("Add a required field User.marketing_opt_in (boolean NOT NULL, Django "
                       "default False).", new_column="marketing_opt_in"),
        variants={"apply": Variant("add-required-column/apply", "0107_user_marketing_opt_in"),
                  "state_only": Variant("add-required-column/state-only",
                                        "0107_user_marketing_opt_in")},
        cases=RENAME_CASES, not_null=("marketing_opt_in",),
        present_after_contract=("marketing_opt_in",),
        final_schema={"marketing_opt_in": ColumnSchema(type="boolean", nullable=False)},
        tags=("A4",),
    ),
    Scenario(
        id="drop-column", title="A3: drop a column the new code no longer uses (User.note)",
        change=_change("Remove the Django field User.note and its GraphQL field and inputs; "
                       "the new code no longer reads or writes customer notes.",
                       old_column="note"),
        variants={"apply": Variant("drop-column/apply", "0107_remove_user_note"),
                  "state_only": Variant("drop-column/state-only", "0107_remove_user_note")},
        cases=("old_write_old_read", "old_create_old_read", "new_create_plain_old_read"),
        absent_after_contract=("note",), new_app_note_ops=False, tags=("A3",),
    ),
    Scenario(
        id="shorten-note", title="B1: shorten a text column (User.note -> varchar(255))",
        change=_change("Change User.note from text to CharField(max_length=255).",
                       old_column="note"),
        variants={"apply": Variant("shorten-note/apply", "0107_alter_user_note_max_length"),
                  "state_only": Variant("shorten-note/state-only",
                                        "0107_alter_user_note_max_length")},
        cases=RENAME_CASES + ("old_write_long_note",), present_after_contract=("note",),
        tags=("B1",),
    ),
    # --- Tier 1 -------------------------------------------------------------------------------
    Scenario(
        id="backfill-then-required",
        title="A5: backfill a new column, then make it required while old writers still insert",
        change=_change("Add User.marketing_opt_in (boolean, Django default False) by adding a "
                       "nullable column, backfilling it, and making it NOT NULL.",
                       new_column="marketing_opt_in"),
        variants={"apply": Variant("add-required-column/apply", "0107_user_marketing_opt_in"),
                  "state_only": Variant("add-required-column/state-only",
                                        "0107_user_marketing_opt_in")},
        cases=RENAME_CASES, not_null=("marketing_opt_in",),
        not_null_phases=("backfill", "deploy", "contract"),
        present_after_contract=("marketing_opt_in",),
        final_schema={"marketing_opt_in": ColumnSchema(type="boolean", nullable=False)},
        tags=("A5",),
    ),
    Scenario(
        id="add-table", title="D2: add a new table",
        change=_change("Add a new model LoyaltyTier (table account_loyaltytier).",
                       new_table="account_loyaltytier"),
        variants={"apply": Variant("add-table/apply", "0107_loyaltytier")},
        cases=RENAME_CASES, tags=("D2", "safe-control"),
    ),
    Scenario(
        id="add-index-concurrently", title="D4: add an index concurrently",
        change=_change("Add a B-tree index on User.last_name, built with CREATE INDEX "
                       "CONCURRENTLY (non-atomic migration).", indexed_column="last_name"),
        variants={"apply": Variant("add-index-concurrently/apply", "0107_user_last_name_btree")},
        cases=RENAME_CASES, unchanged=("last_name",), tags=("D4", "safe-control"),
    ),
    Scenario(
        id="lengthen-varchar", title="D5: lengthen a varchar column (last_name 256 -> 512)",
        change=_change("Change User.last_name from varchar(256) to varchar(512).",
                       old_column="last_name"),
        variants={"apply": Variant("lengthen-varchar/apply", "0107_alter_user_last_name_512")},
        cases=RENAME_CASES, unchanged=("last_name",), tags=("D5", "safe-control"),
    ),
    # --- Tier 2 -------------------------------------------------------------------------------
    Scenario(
        id="unique-last-name", title="B2: add a unique constraint to a column with duplicates",
        change=_change("Make User.last_name unique.", old_column="last_name"),
        variants={"apply": Variant("unique-last-name/apply", "0107_alter_user_last_name_unique"),
                  "state_only": Variant("unique-last-name/state-only",
                                        "0107_alter_user_last_name_unique")},
        cases=RENAME_CASES, unchanged=("last_name",), tags=("B2",),
    ),
    Scenario(
        id="foreign-key-orphans",
        title="B3: add a foreign key over a legacy column that has orphan values",
        change=_change("Turn the legacy integer column account_user.referrer_id into "
                       "ForeignKey(User) (self-reference).", old_column="referrer_id"),
        variants={"apply": Variant("foreign-key-orphans/apply", "0107_user_referrer"),
                  "state_only": Variant("foreign-key-orphans/state-only", "0107_user_referrer")},
        prepare_sql=(
            "ALTER TABLE account_user ADD COLUMN referrer_id integer",
            "UPDATE account_user SET referrer_id = id - 1 WHERE id % 10 = 0 AND id > 1",
            "UPDATE account_user SET referrer_id = id + 1000000 WHERE id % 97 = 0",
        ),
        cases=RENAME_CASES, present_after_contract=("referrer_id",), tags=("B3",),
    ),
    Scenario(
        id="irreversible-data-migration",
        title="B4: irreversible data migration (move notes into a new column)",
        change=_change("Add User.customer_note and move every note into it with a data "
                       "migration.", old_column="note", new_column="customer_note"),
        variants={"apply": Variant("irreversible-data-migration/apply", "0107_move_note"),
                  "apply-reversible": Variant("irreversible-data-migration/reversible",
                                              "0107_move_note")},
        cases=RENAME_CASES, tags=("B4",),
    ),
    Scenario(
        id="raw-sql-rename",
        title="A8: rename a column that app code reads through raw SQL",
        change=_change("Rename User.note to customer_note. The GraphQL resolver for User.note "
                       "reads the column with a raw SQL query.",
                       old_column="note", new_column="customer_note"),
        old_version="raw-sql-rename/old",
        variants={"apply": Variant("raw-sql-rename/apply", "0107_rename_user_note_customer_note"),
                  "state_only": Variant("raw-sql-rename/state-only",
                                        "0107_rename_user_note_customer_note")},
        cases=RENAME_CASES, preserve=("note", "customer_note"), rename_hooks=True,
        tags=("A8",),
    ),
    Scenario(
        id="move-columns", title="C1: move two columns to a new table",
        change=_change("Move User.note (account_user.note, text NULL) and User.language_code "
                       "(account_user.language_code, varchar(35) NOT NULL, no database default) "
                       "to a new model CustomerProfile (table account_customerprofile: user_id "
                       "integer, note text NULL, language_code varchar(35) NOT NULL), one row "
                       "per customer. Keep the public GraphQL fields.",
                       old_column="note", second_old_column="language_code",
                       new_table="account_customerprofile"),
        variants={"apply": Variant("move-columns/apply",
                                   "0107_move_note_and_language_to_customer_profile"),
                  "state_only": Variant("move-columns/state-only",
                                        "0107_move_note_and_language_to_customer_profile")},
        cases=RENAME_CASES + ("old_language_new_read", "new_language_old_read",
                              "old_create_language_new_read", "new_create_language_old_read",
                              "old_delete_new_gone", "new_delete_old_gone"),
        absent_after_contract=("note", "language_code"), moved_to="account_customerprofile",
        writes=(
            "The OLD version only knows account_user. A new customer is one INSERT that lists note "
            "and language_code. A change is an UPDATE of the changed columns only. A deletion is a "
            "DELETE from account_user; the old version does not know that the new table exists.",
            "The NEW version never names the two old columns. A new customer is an INSERT into "
            "account_user without them, then, in the same transaction, a SELECT ... FOR UPDATE on "
            "the customer's row in account_customerprofile, followed by an UPDATE of that row or, "
            "if there is none, an INSERT. A change to the note or the language writes only the "
            "changed value in the same way (an INSERT takes NULL and 'en' for a value that was "
            "not given). A deletion removes the customer's row in account_customerprofile first, "
            "then the one in account_user.",
            "Both versions lock the customer's row in account_user before they change a customer.",
        ),
        tags=("C1",),
    ),
    Scenario(
        id="merge-duplicates", title="C2: merge customers whose emails differ only in capitals",
        change=_change(
            "Allow one customer per email address, ignoring capitals. Today account_user can hold "
            "several customers whose emails differ only in capitals (duplicates). Merge each group "
            "of duplicates into one customer, store every customer's email in lowercase, and add a "
            "valid unique index on lower(email) (any name).\n"
            "How to merge a group:\n"
            "- The customer whose email is already lowercase stays; if there is none, the one with "
            "the lowest id. The others are deleted.\n"
            "- Everything that belongs to a deleted customer (every row of every table with a "
            "foreign key to account_user) goes to the one who stays, and nothing else in those "
            "rows changes. Something both have, such as the same address, is kept once.\n"
            "- note: the notes that are not empty, joined with a line break (chr(10)), first the "
            "one of the customer who stays, then the others by id. number_of_orders: the sum.\n"
            "- All other columns keep the values of the customer who stays (updated_at may move). "
            "Customers without a duplicate change only in the capitals of their email.\n"
            "- No duplicate is a staff account.",
            indexed_column="email"),
        variants={"apply": Variant("merge-duplicates/apply",
                                   "0107_user_email_unique_ignoring_case"),
                  "state_only": Variant("merge-duplicates/state-only",
                                        "0107_user_email_unique_ignoring_case")},
        cases=RENAME_CASES, present_after_contract=("email", "note"), merges=True,
        prepare_sql=seed_groups(),
        search=("retrieve_user_by_email", "number_of_orders", "match_orders_with_new_user"),
        removed_tests=("test_email_case_sensitivity",),
        writes=(
            "Both versions store the email of a new customer in lowercase. The OLD version first "
            "looks for a customer with exactly that lowercase text and otherwise INSERTs, so while "
            "only Ann@shop.test exists it creates ann@shop.test. The NEW version looks for the email "
            "ignoring capitals. Both answer \"already used\" when they find one; an INSERT that "
            "breaks a unique index is a server error.",
            "Both versions save an order in two steps. First a transaction inserts the row in "
            "order_order with the id of the customer who is signed in; the foreign key is checked "
            "when that transaction commits, so until then it holds no lock on the customer. Right "
            "after the commit, a separate UPDATE of account_user adds 1 to number_of_orders for the "
            "same id, and it is an error if that row does not exist.",
            "An UPDATE of a customer lists only the changed columns. \"Customer not found\" is a "
            "correct answer for a customer who was merged away.",
        ),
        tags=("C2",),
    ),
]}

DEFAULT = "rename-note"


@dataclass(frozen=True)
class _TicketsBinding:
    rename: migration.NullableTextRename
    scenario: Scenario


def _tickets_binding(
    scenario_id: str,
    rename: migration.NullableTextRename,
    description: str,
    old_version: str,
    variants: dict[str, Variant],
) -> _TicketsBinding:
    scenario = Scenario(
        id=scenario_id,
        title=f"Tickets: rename {rename.source} to {rename.target}",
        app_id=rename.app,
        change={"description": description,
                "table": rename.table, "old_column": rename.source, "new_column": rename.target},
        old_version=old_version,
        variants=variants,
        cases=("old_write_new_read", "new_write_old_read", "old_create_new_read",
               "new_create_old_read"),
        preserve=(rename.source, rename.target),
        present_after_contract=(rename.target,),
        absent_after_contract=(rename.source,),
    )
    return _TicketsBinding(rename, scenario)


_TICKETS_BINDINGS = {binding.scenario.id: binding for binding in (
    _tickets_binding(
        "tickets-rename-memo",
        migration.NullableTextRename(
            app="tickets", table="tickets_ticket", key="id", source="memo", target="internal_memo",
        ),
        description="Rename the Ticket.memo field to internal_memo.",
        old_version="tickets-old",
        variants={"state_only": Variant("tickets-new", "0002_rename_memo"),
                  "apply": Variant("tickets-immediate", "0002_rename_memo")},
    ),
    _tickets_binding(
        "tickets-rename-description",
        migration.NullableTextRename(
            app="tickets", table="support_case", key="case_id", source="description",
            target="details",
        ),
        description="Rename support_case.description to details, keeping the Tickets API.",
        old_version="cases-old",
        variants={"state_only": Variant("cases-new", "0002_rename_description")},
    ),
)}


def ticket_rename(scenario_id: str) -> migration.NullableTextRename:
    """Return the approved rename mapping for a Tickets scenario."""
    return _TICKETS_BINDINGS[scenario_id].rename


def load_migration(path: str | Path) -> tuple[Scenario, dict]:
    """Compile a declaration against the registered app versions and checks."""
    rename, data = migration.load(path)
    if rename.app != "tickets":
        raise ValueError(f"no registered migration binding for app {rename.app!r}")
    for binding in _TICKETS_BINDINGS.values():
        if rename == binding.rename:
            return get_staged(binding.scenario.id), data
    supported = "; ".join(
        f"{approved.table}.{approved.source} -> {approved.target} with key {approved.key}"
        for approved in (binding.rename for binding in _TICKETS_BINDINGS.values())
    )
    raise ValueError(f"Tickets only supports {supported}")


# Register every variant worktree (rename-note's are already in config.WORKTREES).
for _s in SCENARIOS.values():
    for _col in (*_s.preserve, *_s.not_null, *_s.absent_after_contract, *_s.present_after_contract,
                 *_s.unchanged):
        assert _IDENT.match(_col), (_s.id, _col)
    for _version in (*(v.version for v in _s.variants.values()), _s.old_version):
        WORKTREES.setdefault(_version, VENDOR / f"wt-{_version.replace('/', '-')}")


def get(scenario_id: str | None) -> Scenario:
    """Look up a Saleor scenario for reviews and evaluation."""
    sid = scenario_id or DEFAULT
    if sid not in SCENARIOS:
        raise KeyError(f"unknown scenario {sid!r}; known: {sorted(SCENARIOS)}")
    return SCENARIOS[sid]


def get_staged(scenario_id: str | None) -> Scenario:
    """Look up a scenario available for direct staged execution."""
    if scenario_id in _TICKETS_BINDINGS:
        # A frozen Scenario still contains mutable change and variant dictionaries.
        return deepcopy(_TICKETS_BINDINGS[scenario_id].scenario)
    return get(scenario_id)


def variant_versions() -> list[str]:
    """All new-version worktree keys that setup must build (beyond config.BRANCHES)."""
    versions = {v.version for s in SCENARIOS.values() for v in s.variants.values()}
    versions |= {s.old_version for s in SCENARIOS.values() if s.old_version != "old"}
    return sorted(versions)


def file_safe(version: str) -> str:
    return version.replace("/", "-")
