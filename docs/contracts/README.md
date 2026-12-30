# Shared Contracts

What run records hold today, and how to read older ones. Where this page and the code disagree, the code is right: fix the page in the same change.

| Topic | Source |
|---|---|
| Events, checks, summary | [`core/runlog.py`](../../migproto/core/runlog.py) |
| Running a plan | [`runner_api.py`](../../migproto/runner_api.py), [`runner/staged.py`](../../migproto/runner/staged.py) |
| Reviews, attempts, claims | [`agents/loop.py`](../../migproto/agents/loop.py), entered through [`agents/controller.py`](../../migproto/agents/controller.py) |
| Reading records, v0 derivation | [`memory/adapter.py`](../../migproto/memory/adapter.py) |
| One run as one file | [replay guide](../guides/replay.md), [schema](replay-v1.schema.json), [`memory/interchange.py`](../../migproto/memory/interchange.py) |

The checks and scenarios behind every verdict were written in this project. They are not an application's own regression tests, and a pass covers only the conditions tested.

## Versions

| Version | Status | Meaning |
|---|---|---|
| `migproto.events/v0` | historical, still readable | Older `events.jsonl` and `summary.json`. A record with no `contract_version` is v0 |
| `migproto.contracts/v1` | written today | v0 keys plus `contract_version`, scope fields, outcomes and IDs. v1 adds keys and does not remove or rename v0 keys |
| `migproto.replay/v1` | written on export | One finished run, v0 or v1, as one JSON document |

Not every file in a run directory is versioned: plans and most agent files carry no `contract_version`. In any version, an absent or null scope field means **unknown**.

## Stable IDs

| ID | Format | Notes |
|---|---|---|
| `run_id` | run directory name, `YYYYMMDD-HHMMSS-<command>`, with `-2`, `-3`, … on a collision | on every v1 event and in the summary |
| `attempt_id` | `<run_id>/a<N>`, `N` from 1 | on every v1 event. Events written before the first `attempt` event also say `a1` |
| `plan_id` | the plan's own id. The review loop rewrites it to `a<N>-<name>` (name lowercased, sanitized, at most 24 characters) | not on every check. The reader takes it from the `attempt` event |
| `step_id` | the plan stage `id`, or a runner phase: `validate`, `S0` (before migration), `post_contract`, `strict`. May be null | the reader and store call it `stage_id` |
| `observation_id` | `<attempt_id>/<check name>#<seq>`, `seq` = 0-based line number in `events.jsonl` | v1 checks only. v0 IDs are derived by the reader |
| step number | 0-based position in a check's `steps` array | not the same thing as `step_id` |
| `claim_id` | `<run_id>/a<N>/<role>/<name or index>` | see [section 5](#5-agent-claim) |

**Application version.** A check's `app_version` says what it was about: `old`, `new`, `both`, `database`, or null. It is not a build name. The build is identified by the `scenario` and `start_state` events:

- Saleor records the worktree name, its HEAD (`commit`), the pinned commit and `patch_sha256`. `git am` recreates patched commits, so their hashes differ between machines: compare the patch hash.
- Tickets records the version name and `source_sha256`. Its `app_commit` values are null.

## v0 derivation rules (official, deterministic)

Readers may derive scope from v0 logs **only** with these rules, and must mark the result `"scope_source": "derived_v0"`. Anything not covered is unknown (`null`). Never guess.

1. `run_id` = name of the directory containing `events.jsonl`.
2. `attempt` = the most recent preceding `{"kind": "attempt"}` event in the same file. Files without attempt events (`unsafe`, `staged`, `baseline`) have exactly one attempt, `a1`. In a file that has attempt events, lines before the first one have an unknown attempt.
3. `stage_id` for a check = the most recent preceding `{"kind": "stage"}` event in the same attempt. Checks before the first stage event belong to pseudo-stage `S0`. Where the attempt is unknown, the stage is unknown too.
4. Schema state after a SQL stage = the `{"kind": "schema"}` event emitted for it. No such event exists for `S0`, `deploy_new` or `retire_old`. Schema state there is unknown, not "unchanged".
5. App version for a step = its `app` field: `old` is `old`; `new` is `new-unsafe` for the `unsafe` command and `new-staged` otherwise. Checks without steps have no app version.

v0 records have no `outcome`, check type, app scope, app commit, snapshot id, expected or observed value. They stay unknown.

**How the reader treats v1.** It passes recorded fields through (`"scope_source": "recorded_v1"`), with these adjustments ([`adapter.py`](../../migproto/memory/adapter.py)):

- Runs are keyed by directory name, so attempts are normalized to `<directory>/a<N>`. The recorded IDs stay in `raw`.
- `observation_id` is kept, except in an exported copy with a manifest, where its run prefix is changed to the directory name.
- A missing `plan_id` comes from the attempt. `definition_provenance` falls back to `provenance`.
- Steps are labelled by rule 5 even in v1 records. `new-staged` is therefore only a label, not the build name of the scenario.

## Producer and consumer map

```mermaid
flowchart LR
  ReviewRequest --> Controller
  Controller -->|"plan + tests"| Runner
  Runner -->|"checks, events"| RunDirectory
  Controller -->|"events, agent claims, agent files"| RunDirectory
  RunDirectory --> Adapter
  Adapter --> SQLiteStore
  SQLiteStore --> ReviewUI
  RunDirectory <--> ReplayDocument
```

The run directory is the evidence. The [SQLite store](../../migproto/memory/store.py) is an append-only index of it. Only runner code creates checks and verdicts; agents propose.

## 1. Review request

Parsed by [`prompts/request.py`](../../migproto/agents/prompts/request.py), from the default for a scenario or a `--request` JSON file. Saved as `agents/review-request.json`.

```json
{
  "contract_version": "migproto.contracts/v1",
  "request_id": "default-user-note-rename",
  "scenario": "rename-note",
  "target": {"app": "saleor", "commit": "<commit>"},
  "change": {"description": "<text>", "table": "account_user", "old_column": "note",
             "new_column": "customer_note", "intentionally_introduced": true},
  "app_versions": {"old": "old", "new": "new-staged"},
  "mode": "scripted",
  "agent_topology": "roles",
  "budget": {"max_revisions": 1, "max_model_calls": 10, "max_total_tokens": 40000, "max_wall_seconds": 600}
}
```

- `target.app` and the schema names in `change` must not contradict the scenario. `change.description` is required.
- `target.commit` and `app_versions` are text for the prompt. The deployed builds come from the scenario and plan.
- `agent_topology`: `roles` (default), `single`, `solo`, `swarm`, `parallel`. A command-line topology or scenario overrides the file, and `mode` is set from the command.
- A missing or null budget limit means the default above, not unlimited.
- Optional: `human_feedback[]` (`kind` of `issue`, `suggestion` or `test`, plus `text`, `author`, `at`), `source_tags`, and `continue_from` (`run_id`, `attempt`). `continue_from` is rejected for `solo` and `swarm`. Human feedback is agent input, never an observation or verdict.
- Scripted proposals exist only for `rename-note`.

### Staged migration input

When `staged --migration FILE` accepts a [version 1 declaration](../guides/running.md#tickets), it saves the parsed TOML as `migration.json` in the run directory. The file records the requested change and requirements. Its presence alone says nothing about execution. The summary identifies the registered scenario, either `tickets-rename-memo` or `tickets-rename-description`. Runs selected by `--scenario` do not need this file.

For a rename, the column checks identify the physical table and primary key in `expected` and `observed`. Older records may lack the table there. Use the recorded `schema_state.table` when available. Preservation check names use physical column names, even when the application calls them something else.

On a completed plan with final column requirements, `post_contract.final_schema` records the table and the expected and observed column types and nullability. A mismatch lists the affected columns under `missing`, `type_mismatch` or `nullability_mismatch`. If the database cannot supply the metadata, the outcome is `error` with a “not checked” reason and `observed.columns` is null.

## 2. Candidate plan

Validated by [`definitions/plans.py`](../../migproto/definitions/plans.py). Unknown keys are rejected. The shape, without real SQL:

```json
{
  "plan_id": "<id>",
  "stages": [
    {"id": "expand", "kind": "sql", "phase": "expand", "sql": ["<statement>"]},
    {"id": "deploy_new", "kind": "deploy_new"},
    {"id": "retire_old", "kind": "retire_old"},
    {"id": "contract", "kind": "sql", "phase": "contract", "sql": ["<statement>"]}
  ]
}
```

- Plan keys: `plan_id`, `summary`, `write_consistency`, `revision_notes`, `provenance`, `addressed_feedback`, `stages`.
- Stage keys: `id`, `kind` (`sql`, `deploy_new`, `retire_old`, `rollback_check`), `phase` (`expand`, `backfill`, `contract`; SQL stages only), `description`, `sql`, `repeat_until_zero_rows`, `migration` and `variant` (`deploy_new` only).
- Exactly one `deploy_new` and one `retire_old`. At most one `rollback_check`, between them.
- `migration` is `state_only` (default; needs at least one SQL stage) or `apply` (the new version's own migration changes the schema).
- Limits: 30 stages, 80 statements per SQL stage, `plan_id` of 160 UTF-8 bytes and safe as a file name. SQL guard violations and stages with no effect are rejected.
- An agent reply may also carry `recommendation`. The controller removes it before the runner sees the plan.

**Tester proposal:** `{"checks": [catalogue ids], "custom_cases": [{"id", "description", "steps": [{"app", "op", "user", "value"}]}], "rationale", "provenance"}`. `app` is `old` or `new`; `op` is `read`, `write`, `create` or `clear`; at most 12 cases of 1 to 12 steps. Proposals add to the mandatory checks and cannot remove them. Unknown catalogue ids are logged and skipped. Tickets accepts only `{"checks": []}`.

## 3. Execution request

There is no serialized request record. It is a Python call, and every plan goes through it:

```python
execute_plan(plan, run_context=RunContext(log, provenance="agent:<model>", attempt=1),
             extra_tests=tests, scenario="<id>", strict=False, rows=0, seed=0, app_id=None)
```

`RunContext` also takes `keep_db` and a `progress` callback. The call takes the execution lock (`ExecutionBusy` if held) and returns an `ExecutionReport`:

| Field | Meaning |
|---|---|
| `verdict` | `pass`, `fail`, `refused` or `error`. When not passing: `error` outranks `fail`, which outranks `refused` |
| `ok` | all stages completed with no `fail`, `refused` or `error` check |
| `halted`, `halted_step`, `completed_all_stages`, `stages` | how far the plan got |
| `failed_checks`, `observations`, `outcome_counts` | this attempt only; counts are flat, by outcome |
| `database` | `run_db`, `dropped`, `template_db`, `database_snapshot_id`, `final_schema_state` |
| `recommendation` | runner's reading: `accept_as_is`, `staged_rollout`, `reject` |
| `plan_id`, `run_id`, `attempt_id`, `scenario`, `app_id`, `artifacts`, `error` | identity and files |

Only the Saleor and Tickets applications are supported, on PostgreSQL. Tickets rejects `strict`, `rows`, `seed`, `keep_db` and `rollback_check`.

**Start state (partial).** A `start_state` event records the template and run database, a snapshot id, schema state and app identity. The `start_state.equivalent` check compares snapshots across attempts **of the same run**. A snapshot covers one application table (its schema, and for Saleor its `note` values), not the whole database, so it does not show that two databases are identical.

## 4. Test observation

A `{"kind": "check"}` line written by `RunLog.check`. Only deterministic runner code writes one.

| Field | Meaning |
|---|---|
| `name`, `status` | check name; v0 status `PASS`, `FAIL` or `SKIP` |
| `outcome` | `pass`, `fail`, `refused`, `error`, `skipped` |
| `check_type` | `assertion`, `safety_gate`, `execution` |
| `app_version`, `app_commit` | scope and commits, see [Stable IDs](#stable-ids) |
| `schema_state` | last recorded snapshot of the application table, or null |
| `database_snapshot_id` | the attempt's starting snapshot, not the state at the time of the check |
| `expected`, `observed` | what was required and seen; may be null |
| `observation_id`, `executed_by` | ID; always `runner` |
| `steps`, `error`, other keys | depend on the check |

- **Read `outcome`, not `status`.** `status` is `FAIL` for `fail`, `refused` and `error` alike. In v0, use the check name and `error`.
- `refused` is a safety gate, such as `retirement_gate` or invalid plan. `error` is something that could not run. A rule may set the outcome explicitly.
- `skipped` is not a pass. Stages never reached are recorded as `stage.<id>.not_run`.
- `schema_state` can be stale, for example after a failed SQL stage. Its keys differ between Saleor and Tickets, and it is not a whole-database schema.
- `provenance` says who **defined** the check (`manual`, `scripted`, `runner`, `agent:<model>`). `executed_by` says who ran it.
- In the `unsafe` command, `old.read_fails` and `old.write_fails` **pass** when the old app's operation fails.
- Steps of Saleor cases hold `app`, `op`, `user`, `ok`, `value`, `error`. Tickets steps hold `app`, `op`, `id`, `value`, `reads`, so the normalized `user` and `ok` are unknown for them.

## 5. Agent claim

A claim is a model's or controller-labelled statement, never a result. It cites observations and carries no pass or fail of its own.

**Structured** claims are `agent_claim` events with `claim_id`, `role`, `claim_kind`, `text`, `evidence[]`, `provenance` and `contract_version`. The loop writes two kinds, both only in the sequential `roles` and `single` path:

| Claim | `claim_id` ends | Evidence |
|---|---|---|
| tester `diagnosis` (only when checks failed) | `/a<N>/tester-report/0` | attached by the controller: every check of the attempt with status `FAIL`, not a selection by the model. Also carries `model_call` |
| planner `addressed_feedback` (reply to human feedback) | `/a<N>/planner/addressed-feedback` | empty; also carries `addressed_feedback[]` |

**Unstructured** claims are derived by the reader from agent files, with no evidence: planner `write_consistency` and `revision_notes`, tester report `summary` and `suspected_cause` (replaced by a structured tester claim for that attempt), and investigator findings marked `needs_change` (attempt unknown).

An evidence ID that matches no observation is kept and marked unresolved.

## 6. Progress event

Every line of `events.jsonl` that is not a check. v1 events, checks included, carry `t` (seconds since the command started), `timestamp` (UTC), `kind`, `provenance`, `contract_version`, `run_id`, `attempt_id` and `step_id`.

Common kinds: `scenario`, `start_state`, `stage`, `schema`, `agent_config`, `tool`, `proposal`, `attempt`, `attempt_result`, `agent_claim`, `human_feedback`, `revision_base`, `observation` (a runner note with no verdict) and `summary`. The list is not closed: keep kinds you do not know.

Provenance on events can also be `human` or `controller`.

`RunContext(progress=...)` streams records while a plan runs; `RunLog.listeners` covers a whole run. A failing listener is reported and ignored.

**Model, budget and usage.** `agent_config` records the model, endpoint, sampling values, topology, budget, review settings and any serving metadata supplied in the environment; what was not supplied is null. `agent_totals` in the summary is the budget snapshot: calls, tokens, time, limits, remaining amounts and `exhausted_reason`. When `unmetered_calls` is above zero, token totals are a lower bound. Full prompts and replies are in `agents/transcript-*.json`, which replay documents leave out. Dry-run reports are advisory, never verdicts.

## 7. Final report

`summary.json`, written by `RunLog.summary`. A run without it is unfinished, and the store does not ingest it.

| Keys | Meaning |
|---|---|
| `command`, `verdict`, `elapsed_s` | always present |
| `checks_total`, `checks_failed` | over **all** attempts; `checks_failed` lists status `FAIL` |
| `contract_version`, `run_id`, `outcome_counts` | v1. Counts are keyed by `attempt_id`, then outcome |
| `attempts[]` | for reviews: `attempt`, `plan_id`, `ok`, `halted`, `failed_checks`, `tester_summary`, `planner_recommendation`, `runner_recommendation` |
| `topology`, `model`, `provenance`, `agent_totals`, `reason`, `recommendation`, `runner_recommendation`, … | for reviews |

- Review verdicts: `PASS`, `FAIL`, `INCOMPLETE` (budget exhausted), `ERROR`. `unsafe` uses `REPRODUCED` or `NOT_REPRODUCED`.
- A `PASS` describes the final attempt. It can still list failures from earlier attempts: show them too.
- `recommendation` in a review is the planner's claim; `runner_recommendation` is the runner's reading.
- On an unhandled exception, `error.txt` holds the traceback.

## Gap register

IDs are kept because older documents cite them.

| # | Original gap | Today |
|---|---|---|
| G1 | No scope IDs on checks | Recorded in v1. v0 is derived |
| G2 | `FAIL` mixes failure, refusal and error | `outcome` separates them; `expected` / `observed` replace a separate `expectation` field. v0 cannot be separated |
| G3 | Schema state missing at some stages | Partial: one application table, and it can be stale |
| G4 | Start-state equivalence unrecorded | Partial: compared within one run, on one table. No proof across runs or machines |
| G5 | Planner feedback drops check fields | Partial: feedback is compacted to selected fields; `msg` and other extra keys are dropped |
| G6 | No review request | Implemented; choices are limited to catalogued scenarios |
| G7 | Claims lack evidence links | Partial: see [section 5](#5-agent-claim) |
| G8 | No usage record or budget enforcement | Implemented, including `INCOMPLETE`. Usage a server does not report is unknown |
| G9 | No single-agent topology | `single` and `solo` exist |
| G10 | No storage or query layer | [`migproto/memory/`](../../migproto/memory/) |
| G11 | No controller API for a UI | `agents.controller.run_review` |
| G12 | Incomplete serving configuration | Partial: fields exist, but are null unless supplied |
| G13 | No NeMo Gym record shape | Not defined here. See the [Gym notes](../../research/evaluation/gym/README.md) |
