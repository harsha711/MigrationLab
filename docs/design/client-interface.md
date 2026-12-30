# Client interface

Status: **proposed 2026-12-28, awaiting Harsha's review.** Tickets uses the [schema comparison](#migrations) for `state_only` and [shared rename checks](../guides/adapters.md#tickets-the-second-application) on two tables. The general client interface and `client.toml` loader are still proposals.

A *client* is an application that uses the database being migrated. This design lets MigrationLab test a migration against any client, in any language, without editing the runner. It is the first half of the [roadmap](../roadmap.md) goal. The database half is separate, and everything below stays on PostgreSQL.

**Update, 2026-12-30.** The [declarative migration roadmap](../roadmap.md#declarative-migrations) moves the change into a separate `migration.toml`. The [Tickets command](../guides/running.md#tickets) accepts that file today. The proposed client file below describes how to run the app.

## What a contributor would do

Write `client.toml` next to two versions of an app. No Python is needed.

```toml
interface = 1
id = "notes-node"

[versions.old]
dir = "old"
start = ["node", "server.js"]
field = "memo"                 # what this version calls the changing field in its JSON

[versions.new]
dir = "new"
start = ["node", "server.js"]
field = "internal_memo"

[http]
health = "GET /health"
create = "POST /notes"
read   = "GET /notes/{id}"
update = "PUT /notes/{id}"

[migrations]
engine = "sql-files"           # or "commands", see below
dir = "migrations"
```

Then check the client on its own, and run a plan against it:

```bash
uv run migproto client check path/to/client.toml
uv run migproto staged --client path/to/client.toml --migration migration.toml --plan plan.json
```

An app without a small JSON API like this needs a thin endpoint that calls its normal data code. The endpoint must use the app's own models or queries. If it uses separate SQL, the test says nothing about the app.

## Main decision: a client acts, the runner judges

The runner already has a private interface. `_SaleorRun` and `_TicketsRun` in [`staged.py`](../../migproto/runner/staged.py) have the same methods, and the runner picks one by name. Both mix two jobs:

| Job | Examples | Who should own it |
|---|---|---|
| Operate the app | start, stop, create, read, update, migrate | The client |
| Judge the result | cross-version reads, preserved values, final columns, "every mandatory check ran" | The runner |

The new interface covers only the first job. A client cannot add, skip or weaken a check, or report a result. This keeps the [evidence rule](../../AGENTS.md#evidence-rules) that only the runner decides pass or fail.

## What a client provides

### Processes

- **Start.** The runner runs `start` in the version's folder, without a shell, and passes the values below. The process must listen on `127.0.0.1` at `PORT` and stay in the foreground.
- **Health.** `health` returns `{"instance": "<MIGPROTO_INSTANCE>"}`. This proves that the runner is talking to the process it started, not to something left over on that port. Tickets already works this way.
- **Stop.** The runner sends a terminate signal, waits, then kills the whole process group. The port must close. The retirement gate depends on this.

| Variable | Value |
|---|---|
| `PORT` | Port to listen on |
| `DATABASE_URL` | The disposable run database |
| `MIGPROTO_INSTANCE` | Random token to return from `health` |

The environment is built from a short allowlist, so model keys and personal settings do not leak into the app.

### Requests

| Operation | Request body | Response |
|---|---|---|
| `create` | `{"<field>": value}` | `{"id": ..., "<field>": value}` |
| `read` | none | same |
| `update` | `{"<field>": value}` | same |

- `value` is text or `null`. Empty text and `null` must stay different.
- IDs are integers or strings. Today's Tickets code accepts only integers.
- Any other status or shape is a failed request, recorded with the response.
- `delete` is left out of version 1. No current shared check uses it.

### Migrations

| Operation | Required | Used for |
|---|---|---|
| `prepare` | Yes | Bring an empty database to the old version's schema |
| `show` | Yes | Print the new migration's SQL, saved as evidence |
| `apply` | Yes | Apply the new version's migration |
| `revert` | No | `rollback_check` stages |

Two built-in engines cover most tools:

- **`sql-files`** runs plain `.sql` files in order and records which ones ran.
- **`commands`** runs a command per operation, for example `["alembic", "upgrade", "head"]`. This suits Alembic, Flyway, Prisma, Rails and others.

Django keeps its existing engine. A plan's `deploy_new` stage has two modes: `apply` runs the new version's own migration, and `state_only` expects the plan's SQL to have made the change already. Each mode can name its own migration, as Tickets does today.

**`state_only` compares the schema.** For Tickets, the runner now reads the schema before and after the migration, and any difference fails the check. New clients would use the same comparison, each naming its migration tool's own bookkeeping table to leave out. It does not check rows, permissions or some other objects; see its [limits](../guides/adapters.md#state-only-migrations). Saleor keeps the older check, which only looks for the word `ALTER` in the SQL and would miss a `DROP TABLE`. Changing it could alter recorded verdicts.

## What the runner does with it

The [shared checks](../../migproto/runner/record_checks.py) use the table, key and column names from the registered mapping selected by the declaration. A new client would supply operations and a reader for the same checks.

- Each version reads what the other created or updated, using text, empty text and `null`.
- Every expected value is still in the database, read directly by the runner and not through the client.
- Columns are correct after each stage, and the old column is gone at the end.
- The old app has stopped before contract SQL runs.
- Every mandatory check ran. One that did not run is an error, never a pass.

**Seed data.** The runner creates rows through the old version's `create`, then confirms them in the database. This works for any client and avoids database-specific seed files.

**Version 1 supports one kind of change:** renaming a nullable text column. That is what the existing shared checks can judge. Other kinds need their own checks, with a good and a bad plan for each.

## When something is not supported

- **The plan needs it:** the runner refuses the plan before creating a database. For example, a plan with `rollback_check` is refused if the client has no `revert`.
- **The plan does not need it:** the result lists it under a new `not_checked` field. The field never affects the verdict and never counts as a pass. The [record contract](../contracts/README.md) must document it first.

There is still no second judge for these clients. Report a success as "Runner PASS, no second judge".

## Testing a client

`migproto client check` runs one shared suite against a real disposable database:

1. Prepare an empty database and start the old version.
2. Create, read and update text, empty text and `null`, comparing each with the database.
3. Stop the version. Confirm that the port closes and no child process remains.
4. Repeat the start, request and stop steps for the new version after `apply`.

The suite must also reject broken clients: one that returns the wrong instance token, answers from memory without writing, turns `null` into empty text, or leaves a child process running.

A bundled client also needs the five controls from the original Tickets memo rename. One should pass and four should each fail for a known reason.

## Safety

- **A client is trusted code.** Its commands run on your machine with your permissions. Read a `client.toml` before running it, as you would any script. The runner is not a sandbox.
- The runner connects only to `127.0.0.1`, ignores proxies and redirects, and puts a time limit on every command and request.
- Clients receive only a `migproto_run_*` database, but its login currently has administrator rights. A restricted login should come before the project suggests running clients from strangers.
- Database URLs and environment values are removed from saved logs.

## Where the code goes

```text
migproto/apps/base.py          the Client interface
migproto/apps/manifest.py      reads client.toml; runs commands and HTTP requests
migproto/apps/saleor/          Python implementation, because it uses GraphQL and login tokens
migproto/runner/record_checks.py   shared checks, already used by both Tickets mappings
examples/apps/                 bundled clients, each with a client.toml
```

After this, `staged.py` contains no application names. Saleor's own checks stay in the runner and do not change.

## Build order

Each step is one pull request, and every existing test must pass after it.

| Step | Change | Done when |
|---|---|---|
| 1 | Define `Client`. Split operating from judging for Saleor and Tickets | Recorded checks are identical for the same plans |
| 2 | Share the Tickets rename checks (implemented) | The [five original controls and two second-table plans](../../research/decisions/adaptive-migration-review.md#shared-rename-checks-2026-12-30) give the expected outcomes |
| 3 | Add `client.toml` and move Tickets to it | The Tickets-specific server code is deleted |
| 4 | Add `migproto client check` | It accepts Tickets and rejects each broken client |
| 5 | Add the `sql-files` engine and a small Node.js client | Its good plan passes, and its four bad plans fail as intended |
| 6 | Write the contributor guide and open framework issues | Someone else can add a client without editing `migproto/` |

Steps 1 to 3 change structure and should not change behavior, apart from new snapshot IDs for Tickets when its seed method changes. Step 5 is the real proof.

## Left out for now

- Agents, dry run, strict checks and concurrent traffic. They still work only with Saleor.
- Changes other than renaming a nullable text column.
- Databases other than PostgreSQL.
- Clients on another machine or in a container.

## Decisions for Harsha

Phase 9 is paused (2026-12-28), so this work does not wait for it.

| Question | Recommendation |
|---|---|
| Which app proves it? | **Node.js with plain SQL files.** It shares no language, framework or migration tool with Django. A Python app would be easier to install, but would prove less |
| Must an app offer a small JSON API? | **Yes, for version 1.** Supporting GraphQL or custom logins in `client.toml` would turn it into a programming language. Those apps can use a Python implementation, as Saleor does |
