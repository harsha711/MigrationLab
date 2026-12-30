# Backend adapters in the staged runner

Status: implemented 2026-12-27. The [schema comparison](#state-only-migrations) for Tickets was added on 2026-12-28 and passed [focused Linux verification](#schema-comparison-check). The runner supports two applications: Saleor and the bundled [tickets](#tickets-the-second-application) application. Both use PostgreSQL and Django.

[`databases/base.py`](../../migproto/databases/base.py) and [`runner/migration_engine.py`](../../migproto/runner/migration_engine.py) name database and migration operations that [`staged.py`](../../migproto/runner/staged.py) calls. Some checks, including those for Tickets, still query PostgreSQL directly.

| Interface | Operations | Reference implementation |
|---|---|---|
| `DatabaseAdapter` | `run_guarded`, `columns`, `schema_objects` | `PostgresAdapter`, a thin layer over [`db.py`](../../migproto/databases/postgresql/db.py) and [`schema.py`](../../migproto/databases/postgresql/schema.py) |
| `ColumnSchemaReader` | `column_schema` | `PostgresAdapter` reads declared types and nullability for ordinary and partitioned tables in `public` |
| `MigrationEngine` | `sqlmigrate`, `apply_migration`, `reverse_to_previous` | `DjangoMigrationEngine`, built from a `manage.py` function, an app label and one previous migration |

**Default.** `staged.run` uses PostgreSQL and the Django migrations of the scenario's application unless Python code passes `database=` or `migrations=`. The CLI, `runner_api.execute_plan` and agents cannot select a backend.

## What stays in the runner

- Stage order, mandatory checks, the retirement gate and verdicts.
- Creating and dropping run databases. The name guard applies whichever adapter is passed.
- Deciding whether a connection was lost and when a repeated backfill has finished.

## Final column requirements

The `add-required-column` and `backfill-then-required` Saleor scenarios both require `account_user.marketing_opt_in` to end as a Boolean column declared `NOT NULL`. The runner compares the final catalog metadata with this requirement after all stages complete. The checks for null values in existing rows still run at the phases listed by each scenario.

A backend that can read column metadata implements [`ColumnSchemaReader`](../../migproto/databases/base.py). The reader returns a column's type and whether the column is declared nullable. An empty mapping means the requested table has no columns to report. A missing required column, a different type or different nullability fails the check. When the backend cannot provide the evidence, the required check records an error with a “not checked” reason.

This covers column type and explicit nullability. Defaults, uniqueness, foreign keys and other constraints still need dedicated checks. PostgreSQL reports types using its catalog names. Agreement on type names across vendors will need tests with a second backend.

## State-only migrations

A `state_only` deploy expects the plan's SQL to have changed the schema already, so the app's own migration must not change it.

- **Tickets** compares `schema_objects` just before and after `migrate`, leaving out Django's `public.django_migrations` table. Any added, removed or changed object fails the check. A schema that cannot be read is an error and stops the run.
- **Saleor** is unchanged: the check passes if the `sqlmigrate` text does not contain `ALTER`. It would miss a `DROP TABLE`, for example.

The comparison returns object names and definition hashes, never rows. It does not cover:

- row changes, or a schema change undone before the second read
- permissions, owners, row security policies, rewrite rules, comments, extensions, extended statistics, column storage settings and event triggers

## Limits

- **An injected adapter is trusted code.** `PostgresAdapter` keeps both guards in `db.run_guarded`. Another implementation must provide its own. Plan validation still applies the statement denylist first, but scenario `prepare_sql` relies on the adapter alone.
- **Rollback has one target.** `reverse_to_previous` goes to the migration fixed when the engine was built. It undoes Django migrations only, not plan SQL.
- **No lock operations.** The interfaces make no promise about locks.
- **Plan IDs and artifact paths.** The runner validates the plan ID before writing plan artifacts. An invalid ID is reported as null on refusal. The database label is bounded to 30 ASCII characters, with a hash-derived label for valid IDs that fall outside the label alphabet. See [plan-ID tests](../../tests/definitions/test_plan_identifier.py).
- **A failed `sqlmigrate` stops the deploy.** In both deploy modes, a nonzero exit records `<stage>.sqlmigrate` with `outcome: error`, the exit code and the end of stderr. The run halts before `migrate` or the new app starts, then cleans up as usual. Previously the exit code was ignored, so a failure with no output passed the "state only" check. Exit 0 with empty output is still accepted.

## Tickets, the second application

Both [Tickets declarations](running.md#tickets) use `execute_plan`. [`ticket_app.py`](../../migproto/apps/tickets/ticket_app.py) runs the servers and seeds the old schema. [`ticket_checks.py`](../../migproto/apps/tickets/ticket_checks.py) validates the deployment, reads the Django migration ledger and binds the approved table and key to the [PostgreSQL reader](../../migproto/databases/postgresql/records.py).

The [shared runner checks](../../migproto/runner/record_checks.py) compare columns and preserved values, exercise both versions and require every mandatory check to run. They take a `RecordReader` and two clients. The [in-memory example](../../tests/runner/test_record_checks.py) shows the methods each must provide. The reader currently handles a single integer or bigint key and nullable text. It reads all rows, so large tables will need a bounded approach.

The second table, `support_case`, uses `case_id` and renames `description` to `details`. The same Django client exposes `memo` and `internal_memo` over HTTP. Both tables still use PostgreSQL. Other applications cannot yet register themselves from a file.

Results on real PostgreSQL and Django servers, 2026-12-27, before the schema comparison was added. This project wrote the application, plans and checks. Report a success as "Runner PASS, no second judge", and never add it to Saleor results.

| Plan | Result |
|---|---|
| `staged` | PASS, and every mandatory check ran |
| `immediate` | FAIL, all four cross-version cases |
| `copy-without-sync` | FAIL, all four cross-version cases |
| `early-contract` | FAIL, contract refused by the retirement gate |
| `missing-column` | FAIL, column and preservation checks during expand |

- **First real run.** Every plan was rejected at validation, because the command passed its default `--rows 100000` and tickets refuses rows. Two of the bad plans also lacked the required contract stage. Offline tests had missed both. A plan rejected that way also reports `FAIL`, so the tests require each bad plan to pass validation and fail its own check.
- **Refused:** strict checks, `--rows`, `--seed`, `--keep-db`, rollback checks and extra tests. Agents, Gym and Saleor's judge do not accept tickets.
- **What it shows.** The runner's staged path is not tied to Saleor's schema or API. Another framework, database or a larger application is untested.

### Isolated staged CLI check

Run `20261227-234558-staged/a1` used the temporary checkout, a fresh isolated Tickets environment installed from the offline lock and the existing local PostgreSQL server. The staged plan passed all 43 runner checks. Every mandatory check type had a positive count. No new run databases or open app ports remained after the command. All nine focused Tickets tests passed in 27.20 s with zero skips or errors, including database and port cleanup.

**Runner PASS, no second judge.** This project wrote the app and checks. The result applies to the versions, data and request sequence exercised by this run.

| App version | Source SHA-256 |
|---|---|
| `tickets-old` | `35217aaa2f1cdaee94d46ae73891ca5014bfaccc744a8c741576dfadfa130eec` |
| `tickets-new` | `fd80c0b2ce425ded941d9711238cf863b32c950a626f61ece9ff4d87b62bf585` |

### Schema comparison check

On 2026-12-28, on Linux, with uncommitted `dev` changes on top of `752886a`, 138 focused tests passed (106 unit, 32 integration on real services) across `tests/apps/test_ticket_runs.py` and `tests/release/test_release_adapters.py`.

- The runner caught both app migrations that were modified to change the schema.
- The other five control plans behaved as expected: the correct plan passed (Runner PASS, no second judge), and the four bad plans were rejected for their intended reasons.

The [full local suite](../../research/decisions/adaptive-migration-review.md#verification-record) later passed on Linux with this change included.

## Remaining Saleor dependencies

The agents, dry run (`preflight.py`), strict checks, synthetic traffic, seed and second judge work only with Saleor. The empty-pass gate (`mandatory_checks_ran`) applies only to tickets. Enabling it for Saleor needs the maintainer's approval, because it could change recorded verdicts.

## Tests

[`tests/runner/test_staged_adapters.py`](../../tests/runner/test_staged_adapters.py) replaces connections, subprocesses, servers and checks, so it needs no services. It covers the order and arguments of every backend call in a full plan, failed and irreversible migrations, a failed `sqlmigrate` in both deploy modes, the retirement gate, a lost connection, cleanup, injection and both SQL guards. Real runs are covered by [`tests/apps/test_ticket_runs.py`](../../tests/apps/test_ticket_runs.py) for tickets and by the integration tier and scripted loop for Saleor.

```bash
uv run --offline --no-sync pytest -q -p no:cacheprovider \
  tests/runner/test_staged_adapters.py tests/runner/test_infrastructure_errors.py \
  tests/databases/postgresql/test_guards.py tests/definitions/test_plan_validation.py tests/definitions/test_scenarios.py tests/runner/test_runner_api.py
```

Before merging, also run the full suite and `uv run migproto agent-loop --proposals scripted`, which need local services.

**Phase 9.** The source digest covers `migproto/**/*.py`. The [offline recheck](../../research/decisions/adaptive-migration-review.md#verification-record) reached the expected first retry for all eight cells on the reviewed working tree. Repeat it on the approved revision before any live run.
