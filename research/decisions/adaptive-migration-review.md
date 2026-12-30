# Adaptive migration review under constrained inference budgets

Status: accepted research direction. Experiments are proposed.

## Implementation tracker

Last reviewed 2026-12-30. See the [verification record](#verification-record) and the [portability verification](#portability-verification-2026-12-28).

"Mocked" means scripted model replies. "Local DB" means a real disposable PostgreSQL. "Live" means recorded reviews with a served model. The experiment flags named in the table are off by default. Other `MIGPROTO_` settings have their own defaults.

**Prior local verification (earlier session, not part of this documentation review).** Reported from the lead's execution records; no full log was kept. The full suite passed 829 tests before the final shared retry allowance refinements and was not recorded again after them. The final targeted run passed 345 tests with real PostgreSQL, including `tests/agents`, evals, `tests/dry_run/test_failure_context.py` and `tests/dry_run/test_dry_run_diagnose.py`. Scripted smoke run `20261227-141757-agent-loop-scripted` failed 9 checks on attempt 1 and passed on attempt 2, by project checks only.

| Part | State | Evidence so far | Next unresolved step |
|---|---|---|---|
| Runner-gated `solo` baseline | Built, default choice. Plans run through [`execute_plan`](../../migproto/runner_api.py). Since 2026-12-27 a failed `sqlmigrate` [stops the deploy as an error](../../docs/guides/adapters.md#limits), tested offline only | Live, both judges passed 5 of 5 on [rename](swarm.md#trial-on-the-rename-case-with-the-strict-checks-2026-12-25) and [move-columns](swarm.md#trial-on-the-move-columns-case-with-the-strict-checks-2026-12-25). Runner passed 0 of 10 on [merge-duplicates](swarm.md#results-of-both-merge-duplicates-trials-2026-12-26). The later [Phase 5 pilot](phase5-solo-pilot.md#pilot-results-2026-12-27) had 3 of 4 joint passes on move and 0 of 4 on merge across both arms | Solve merge-duplicates |
| Original `swarm` and `roles` | Built. These use fixed roles or planner counts and predate selective specialists | Live, `swarm` version 2 matched `solo` on rename and move at 7 to 8 times the tokens. Versions 2 and 3 passed 0 of 15 on merge. On Nemotron, [`roles` and `single` tied](../results/results.md#configuration-k-results-done-0800) at 11 of 18 matched outcomes. No multi-agent advantage established | Compare with `solo` at matched budgets on a case that separates them |
| Budget recovery for `solo`, [Phase 3](solo-repair-budget.md) | Built, `MIGPROTO_SOLO_REPAIR_FALLBACK=1`. If the call or token limit refuses an optional repair, the latest eligible draft runs once | [Mocked replay](solo-repair-budget.md#results-2026-12-26) handed 2 of 3 drafts to the runner. Both then failed the strict runner. Live in [Phase 5](phase5-solo-pilot.md#dry-run-results-and-diagnostic-opportunities), used in 2 merge reviews and both plans failed. That pilot bundled it with the three probes below, so its own effect is unknown | Compare reviews with and without it |
| Bounded dry-run probes: [stale trigger](solo-repair-budget.md#results-2026-12-26) (Phase 3), [customer events](customer-event-probe.md) (4A), [lock ordering](move-lock-probe.md) (4B) | Built, advisory. `MIGPROTO_DRY_RUN_CONTRACT_WRITES=1`, `MIGPROTO_DRY_RUN_CUSTOMER_EVENTS=1` and `MIGPROTO_DRY_RUN_MOVE_LOCKS=1`, each with `MIGPROTO_DRY_RUN_FACTS=1` | Local DB, each flagged its one saved bad control. The stale-trigger and event good controls had no such flag. The lock good control was inconclusive because its copy never waited. Live in the bundled [Phase 5](phase5-solo-pilot.md#dry-run-results-and-diagnostic-opportunities) pilot, none reported its target failure, and failed backfills left later merge stages unprobed. No evidence that they caused the difference in passes | Measure each separately if new evidence warrants it |
| Scoped dry-run diagnosis, [Phase 8 and 8.1](phase8-dry-run-diagnosis.md#phase-81-follow-up) | Built, `MIGPROTO_DRY_RUN_DIAGNOSE=1`. For a missing relation, reports matching CREATE text, with execution and dependency unverified. For a duplicate customer email in merge-duplicates, reports the number of groups sharing `lower(email)` at each stage. Neither identifies a cause. Count queries are read-only with a one-second limit | [Local DB tests](../../tests/dry_run/test_dry_run_diagnose.py). No live reviews, so its effect on repairs is unknown | Measure separately from the SQL retry |
| Fixed one-statement SQL retry, [Phase 6](phase6-solo-sql-retry.md) | Built, `MIGPROTO_SOLO_SQL_RETRY=1`. The [controller](../../migproto/agents/repair/sql_retry.py) picks the one failing statement, so the scope is fixed. Syntax errors only | [Mocked tests](../../tests/agents/repair/test_solo_sql_retry.py) and offline replay with two hand-written repairs. Both plans then [failed their local dry runs](phase6-solo-sql-retry.md#local-advisory-dry-runs) on other SQL errors. No live reviews | Phase 9 |
| On-demand failure metadata for `solo` | Experimental, `MIGPROTO_SOLO_FAILURE_CONTEXT=1`. One optional [lookup](../../migproto/agents/repair/context_tool.py) per eligible dry-run repair | [Mocked controller tests](../../tests/agents/repair/test_solo_failure_context.py) and [local DB snapshot tests](../../tests/dry_run/test_failure_context.py). No live reviews, so its effect is unknown | A separate matched comparison after Phase 9 |
| Broader context tools | Proposed. Application references, foreign keys from other tables and stage-level profiles cannot be requested | None | Choose the next tool from recorded unanswered questions |
| Adaptive repair scope (statement, stage, architecture) | Proposed. No planner-declared scope or controller check of it exists | None for adaptive scope. An earlier test of [changed-stage repairs](swarm.md#partial-fixes-tested-and-not-used-2026-12-26), run outside the review loop on 8 saved broken plans with a served model and dry runs, showed no gain. The review loop does not use it | Define the scope declaration and frozen-content check |
| Selective specialists | Proposed. The earlier [specialist proposal](swarm-specialists.md) is also unbuilt | None | Wait for the context and repair results |
| Phase 9 paired comparison | **Paused 2026-12-28** to prepare for outside contributors. [Preregistered 2026-12-27](phase9-fixed-draft-pairs.md). Full-plan retry against `MIGPROTO_SOLO_SQL_RETRY=1` on four fixed Phase 5 drafts, eight reviews, with diagnosis and failure context off in both arms. The [driver](../../scripts/arc/phase9.py) checks deployment, services and OS lock contention before using a cell. The [scorer](../../scripts/evaluation/score_phase9.py) requires the live record for every review and blocks advancement after an in-flight cutoff | [Portability recheck](#portability-verification-2026-12-28) reached the expected first retry for all eight cells offline. The [earlier offline check](phase9-fixed-draft-pairs.md#offline-verification-2026-12-27) verified that the scorer rejects frozen-only folders. 132 earlier driver, SQL retry and scorer tests passed, including a synthetic pair through the live command and scorer with fake services. The [local input check](#phase-9-local-input-check-2026-12-27) rebuilt all eight openings from the measured schema profile and code search. The Phase 5 response schema remains unknown, and a live precheck with real services remains unverified | Recheck the approved revision and obtain GPU approval before the first live comparison |
| Support for other databases and client applications | **Next standing goal.** Proposed. Only PostgreSQL works, with two Django apps. [`MigrationEngine`](../../migproto/runner/migration_engine.py) covers three migration operations, implemented for Django only. `DatabaseAdapter` covers three operations, [running guarded SQL, listing columns](../../docs/guides/adapters.md) and, for Tickets only, [describing the schema](#tickets-schema-comparison-2026-12-28) | None on any other database or framework | Follow the [to-do list](../../docs/roadmap.md) |
| Declarative migrations | [Version 1](../../docs/guides/running.md#tickets) is opt-in via `staged --migration FILE`. Two registered Tickets layouts share nullable text rename checks. The default remains Saleor `rename-note` | [Seven plans on local PostgreSQL](#shared-rename-checks-2026-12-30) matched scenario selection. No model review | [Generalize schema evidence](../../docs/roadmap.md#declarative-migrations) and try another real client |
| Final column verification | [Column type and nullability](../../docs/guides/adapters.md#final-column-requirements) are required after completion in `add-required-column` and `backfill-then-required`. Existing row checks still apply during the rollout | [CPU and PostgreSQL evidence](#final-column-checks-2026-12-30). No model review | Verify other constraints and declare which requirements apply at each stage |
| Runner and guard fixes from the test audit | An app that should be running but has crashed is now an `error` in Saleor runs. Before, its smoke test was left out and the run could pass. The SQL guard also refuses commented, quoted-language and `dblink_*` forms, and run database names that could change the connection URL | [CPU, integration and scripted-loop evidence](#test-audit-fixes-2026-12-30). No model review | Close the [remaining test gaps](#test-gaps-closed-2026-12-30) |
| Held-out generalization | Deferred to [Phase 10](phase7-10-handoff.md#phase-10--decide-whether-to-generalize) | No held-out results recorded | Meet the Phase 9 criteria first |
| Strong reference model | Unrun. An October comparison was [planned and not run](../results/results.md#configuration-kb-not-run-0820) | None | Fix the model, cases and budget, then get approval |
| Fine-tuning | Deferred | None | Revisit if held-out results justify it |

**Cluster label scope.** The omission of institution and site-specific connection labels covers current research prose, the recorded move-columns replay hardware label and future serving metadata. It changes labels only. Run IDs, job IDs, GPU model and experiment outcomes stay. No new experiment or cluster run is part of this change, and Phase 9 remains paused.

### Phase 9 local input check, 2026-12-27

No model, cluster or live mode was used. The script and its hash-only result are in `runs/phase9-local-20261227/` (local, not in git).

- **Inputs.** For each of the 8 cells, the real `solo` controller measured the schema profile on a disposable local clone and searched the local old-version code. Profile, search hits and opening messages all equal the saved Phase 5 ones. The driver's replay accepted each opening request and stopped at the expected first retry. The code digest at that time was `bc46f5ae…`, matching the earlier offline report. The code has changed since, so that report no longer applies: see the [later recheck](#verification-record).
- **Environment.** `uv.lock` has SHA-256 `50f4506d5553d329b3b5402fd4f5a0033f5c927f64a3fa7fc4b1f5e181842133`, as in Phase 5. The full serial suite passed 953 tests, none skipped.
- **Compared with `c318001`, by file hash.** The SQL guard (`db.py`), plan validation (`plans.py`), scenarios, strict rules, `solo.py` and `request.py` have the Phase 5 bytes. `profile.py` has the bytes Phase 5 ran, which already included one uncommitted removal of an unused constant. In `roles.py` only `solo_plan` changed: undoing that edit gives the recorded Phase 5 hash, so `plan_schema` is unchanged.
- **By review of the current source only.** `facts.py`, `llm.py`, `loop.py` and `budget.py` have changed, and their old text was not compared. The recorded sampling settings and the messages match Phase 5. The old response schema and request bytes were not saved, so their equality is inferred.
- **Not covered.** The server's token count, the live precheck and any later change to the seed database or search code. This says nothing about either arm.

### Verification record

Between 2026-12-27 and 2026-12-28 the code was reorganized, and the Tickets app, provider settings and portable replay were added. No live model run was part of that work, so no research result changed. All 1,634 tests passed on 2026-12-28, and scripted Saleor runs passed on their second attempt, by project checks only. Saleor's own tests were not run.

A later review found that the CPU tests, and so CI, did not notice when the runner ignored failed checks. [Offline tests](../../tests/runner/test_check_failures.py) now cover the verdict and the data checks. They do not replace the integration tier, which uses a real database.

On 2026-12-29 the UI became a read-only viewer of recorded runs. Its review form, chat, batch and approach pages were removed with their tests. The runner, agents and scoring scripts did not change, and all 1,300 CPU tests at that point passed. The integration tier was not rerun for that change. Later that day every locked dependency was updated, including `pglast` 8.9 and `psycopg` 3.3.11. All 1,309 CPU, 207 integration and 5 local tests then passed on Linux. Scripted Saleor run `20261229-131232-agent-loop-scripted` passed on its second attempt, by project checks only.

The Phase 9 offline check reached the expected first retry in all eight cells several times, each time for older code. Repeat it before Phase 9 resumes. The [full record at `c90c245`](https://github.com/harsha711/MigrationLab/blob/c90c245/research/decisions/adaptive-migration-review.md#release-preparation-note-2026-12-27) has each run and code digest.

### Portability verification, 2026-12-28

- The [Phase 9 lock probe](../../migproto/core/lock.py) tries the existing OS lock through a separate handle and releases it immediately on success. It creates no file and leaves owner metadata untouched. A missing lock file or an unlocked stale record counts as idle. Contention counts as busy, including transient contention with another probe. Unexpected lock or I/O errors fail the precheck closed.
- Offline run `runs/phase9-offline-portability-01` reached the expected first retry for all eight cells with zero model or service calls. All four A/B pairs had matching fingerprints at code SHA-256 `3e9e47d4d4975ff2bc5f1625fabd2990ac8a118a703f144b12c4d9fef97a23b4`. Two historical reply pins matched across four cells. The other two drafts have no historical pin, and the Phase 5 response schema remains unknown. The live comparison remains unrun and requires new approval.
- A clean Linux snapshot of `9905e40` with the tracked changes and three new code and test files, without local data, used offline locked sync, CPython 3.12.9, uv 0.9.26 and `PYTHONUTF8=1`. All 1,350 CPU tests passed in 36.23 s with zero skips (1,280 unit and 70 replay). The 189 deselected tests comprised 184 integration and 5 local tests. The portable selection passed 116 of 116 on Linux, and CLI replay showed five fixtures and shut down cleanly on SIGINT. The tier checker passed 18 of 18 cases and Ruff passed. macOS, Windows and WSL2 remain unverified.
- The full local Linux suite passed all 1,539 tests with zero skips. Scripted `rename-note` run `20261228-102512-agent-loop-scripted` had eight failed checks and one refused contract check on attempt 1. Attempt 2 passed all 34 project-runner checks. The separate Saleor regression judge was not run.

### Test gaps closed, 2026-12-30

The audit also found rules that held in the code but that no CPU test protected. Tests now cover them. Each of 35 deliberate breaks, applied one at a time, is caught by one of these tests.

- **Mandatory checks.** A tester's cases are added to the scenario's own, never swapped for them. The Saleor data checks requested at each stage are listed exactly for `rename-note`, `backfill-then-required`, `unique-last-name` and `move-columns`.
- **Verdicts and evidence.** All topologies, including `swarm` version 2, are checked for a failed review staying `FAIL`, for failed, refused and errored checks all being kept, and for agent text never being recorded as a runner result.
- **Hidden answers.** Every topology is now searched for the scripted, strict and negative plans and the verdict labels, and the test fails if a review opens a hidden file. Only the investigator scoring label may be read. No leak was found.
- **Langfuse upload.** One private word stops the whole upload before anything is sent.

One refactor came with them. The shared stage loop checked Saleor's `note` column and smoke tests itself after a rollback. Those checks moved behind the per-application hooks that deploy and retire already used, with the same checks in the same order. All 1,537 CPU tests, all 217 integration tests and scripted run `20261230-132602-agent-loop-scripted` passed afterwards.

The agent tests use fake models, a fake dry run and a fake runner. The prompts of the optional SQL retry and failure context settings are not searched for answers. Medium-priority gaps remain, including the Phase 9 scoring rules, which should be covered before Phase 9 resumes.

### Test audit fixes, 2026-12-30

An audit of the test suite found four bugs. Each fix has a regression test that failed first.

- **Crashed app.** The Saleor runner smoke-tested an app only if it was up, so a crash after retirement left no failed check. It now tracks what the plan deployed and retired, as Tickets already did, for both the old and the new app.
- **SQL guard.** It is still a denylist, not a sandbox. None of the 555 SQL statements found in the repository's JSON files is newly refused.
- **Review budget.** A `max_wall_seconds` of NaN disabled the wall limit. It must now be positive and finite.
- **v0 records in the UI.** A failure with no recorded outcome was shown as "failed". It is now "not passed", with the outcome left unknown.

All 1,436 CPU tests passed on Linux. All 217 integration tests passed on local PostgreSQL 15 with a fresh synthetic seed, run as four parallel groups. Two lock-probe tests failed in their group, one with "clone lock is busy". That file then passed 11 of 11 alone, three times on this branch and once on `f11a828`. The 5 local tests were not run.

Scripted `rename-note` run `20261230-115713-agent-loop-scripted` failed attempt 1 as intended and passed attempt 2. In a separate check, a real Saleor process was killed when the old app retired. The run passed on `f11a828`. With the fix, `case.retire_old.new_smoke` is an `error` and the contract stage is refused. The separate Saleor regression judge was not run, and earlier recorded runs were not rechecked for a crashed app.

### Final column checks, 2026-12-30

The [runner check](../../migproto/runner/checks.py) compares declared types and nullability with the database catalog. The two required-column scenarios both need a Boolean `marketing_opt_in` with an explicit `NOT NULL` declaration by the end. The earlier null-count checks still measure row contents at their original phases. A missing column or mismatched property fails. An unavailable inspection records an error with a “not checked” reason.

All 1,392 CPU tests, 41 Tickets integration tests and the catalog integration test passed on Linux. With local PostgreSQL 14.25, a column whose rows all held values was still reported as nullable. After adding `NOT NULL`, the catalog reported the change and PostgreSQL rejected a new null insert. The runner tests also covered unavailable metadata, missing columns and incorrect types.

Three staged Saleor executions used the existing Django worktrees, a fresh synthetic seed and a temporary PostgreSQL 14.25 and Redis 6.0.16 setup. They used the project runner with no separate Saleor regression judge.

| Plan | Run | Project runner result |
|---|---|---|
| Add required column | `20261230-112846-staged` | All 31 checks passed |
| Backfill, then require the column | `20261230-112918-staged` | All 33 checks passed |
| Same backfill plan with `SET NOT NULL` removed from contract | `20261230-112954-staged` | All three null-count checks passed. Only `post_contract.final_schema` failed |

The new check reads column metadata on PostgreSQL. Other vendors, defaults, uniqueness, foreign keys and the timing of constraint enforcement are separate work. Phase 9 stays paused.

### Shared rename checks, 2026-12-30

The runner now [checks renames](../../migproto/runner/record_checks.py) using a reader for the selected table and the old and new clients. The [second declaration](../../examples/apps/tickets/case.toml) selects `support_case.case_id` and renames `description` to `details`. Django still exposes the original Tickets HTTP fields. This isolates the database mapping change.

- **Local PostgreSQL 14.25 on Linux.** Each of the seven plans ran through both `--migration` and `--scenario`. The ordered check names and outcomes matched for each pair. The [original five](#tickets-migration-declaration-2026-12-30) retained their outcomes. Both staged plans passed 43 checks each (Runner PASS, no second judge). This project wrote both layouts, plans and checks. Coverage is limited to the exercised data and sequential requests.
- **Negative control.** The [second copy-only plan](../scenarios/proposals/scripted/tickets-rename-description/copy-without-sync.json) passed validation and deployment schema checks. All four cross-version operations and three preservation checks failed. The runner refused contract SQL.
- **Verification.** The first test expected six schema observations and missed `retire_old.columns`. After correcting the assertion, all 41 [Tickets integration tests](../../tests/apps/test_ticket_runs.py) and 1,376 CPU tests passed. The [in-memory client](../../tests/runner/test_record_checks.py) caught a lost row, wrong table and wrong key. Docker was unavailable. The full Saleor suite and scripted review were not repeated for this change.
- **Limits.** No second framework, database vendor, concurrent workload or model was tested. Phase 9 remains paused and requires another offline check.

### Tickets migration declaration, 2026-12-30

All 1,343 CPU tests and all 37 [Tickets integration tests](../../tests/apps/test_ticket_runs.py) passed on Linux. The integration tests used a temporary PostgreSQL 14.25 server and both Django app versions. Docker was unavailable, so this run did not exercise the Compose image. The [declaration tests](../../tests/definitions/test_migration.py) and [CLI tests](../../tests/apps/test_application_boundary.py) cover invalid inputs and selection.

For each plan, the ordered check names and outcomes matched between `--scenario tickets-rename-memo` and [`--migration`](../../examples/apps/tickets/migration.toml). This project wrote the app, plans and checks. These results cover the exercised data and sequential requests only.

| Plan | Checks per run | Result through both paths |
|---|---:|---|
| Staged | 43 | Runner PASS, no second judge |
| Immediate rename | 24 | All four cross-version cases failed |
| Copy without synchronization | 34 | All four cross-version cases failed |
| Early contract | 29 | The retirement gate refused the contract |
| Missing column | 28 | Column and preservation checks failed during expansion |

No agent input or research baseline changed. Whether a declaration improves model repairs remains untested. Phase 9 stays paused and needs a new offline check before resuming.

### Tickets schema comparison, 2026-12-28

Issue #17. **Focused Linux verification passed** on uncommitted `dev` changes on top of `752886a`: 138 tests (106 unit, 32 integration on real services) across `tests/apps/test_ticket_runs.py` and `tests/release/test_release_adapters.py`.

- **Result.** The Tickets runner caught both real modified migrations. The other five controls behaved as expected: one correct plan passed (Runner PASS, no second judge) and four deliberately bad plans were rejected for their intended reasons.

- **Problem.** A `state_only` deploy passed `django_migration_is_state_only` whenever the `sqlmigrate` text lacked the word `ALTER`, so a migration with `CREATE INDEX` or `DROP TABLE` passed that check.
- **Change, Tickets only.** The runner reads the run database's [schema definitions](../../migproto/databases/postgresql/schema.py) immediately before and after `migrate`. Any difference fails the check, which blocks the contract stage. If either read fails, the check is an error and the plan halts at the deploy. Records name the changed objects and hold no rows, definitions or server messages.
- **Scope.** Schemas, tables, columns, indexes, constraints, triggers, functions, views, sequences and types. The `django_migrations` table is ignored entirely. Permissions, owners, policies, rules, comments and extensions are not checked. An object dropped and recreated with the same definition can look unchanged.
- **Unchanged.** Saleor still uses the `sqlmigrate` text, with the same gap. `apply` deploys are not compared.
- **Phase 9 stays paused.** This changes `migproto` source, so earlier offline reports do not cover the current code digest.

### Limits of the failure metadata lookup

- **Scope.** It needs a failed SQL stage where PostgreSQL names one `public` table. The model cannot choose the table or the SQL. The [snapshot](../../migproto/dry_run/failure_context.py) holds that table's primary, unique and foreign keys and its indexes, up to 12 of each and 4 KB. Rows, expressions, predicates, trigger bodies and incoming keys are left out.
- **Timing.** It is captured at the first SQL error, before the `MIGPROTO_DRY_RUN_ALL_ERRORS` probes. Earlier committed statements may show in it.
- **Budget.** A lookup adds one model call from the same review budget. The follow-up keeps only the repair's remaining retries. The check before the offer is an estimate and reserves nothing, so the follow-up can still be refused.
- **Provenance.** The log records the attempt, plan, stage and snapshot path, and the snapshot carries a plan hash. The snapshot names no application version or database. It is advisory and never a runner check or verdict.

## Research question

Can execution-guided agents with adaptive context acquisition and repair strategies perform reliable database migrations under constrained inference budgets?

Keep `solo` as the default and the small-model baseline. The original hypothesis that several small-model agents could outperform one small-model agent and a single strong reference model remains open. Count every model, including inactive experts and auxiliary models, against the 33B total parameter limit for small-model systems. Report the strong reference separately. See [model inventory](../results/model-inventory.md).

## Broad reasoning freedom, narrow execution authority

An agent can submit a plan directly or request context as questions arise. In this design, the runner owns typed, read-only tools for schema and constraint metadata, relevant application references, and bounded aggregate profiles. Use allowlisted inputs and capped fields and results. Each response identifies the run, attempt, stage or step, application version and database or schema state where available. Mark missing scope and unresolved facts as unknown. Record tool requests, responses and provenance, and keep evidence distinct from agent inferences. Claims cite observation IDs when based on runner checks. Meter model calls, tokens, time and tool use within the review budget.

For example, after a unique violation during a backfill, the agent could ask which columns or expressions belong to the actual constraint, whether its index has a predicate, and which foreign keys or application operations depend on those fields. If it needs more evidence, it could request an aggregate collision profile for the relevant stage and schema. The agent uses those facts to decide whether the backfill, its ordering or the design needs repair. The tool supplies facts without a hardcoded interpretation of the error.

Tool responses exclude user rows, reference plans, held-out cases, expected answers and second-judge results. Agents propose SQL in candidate plans. Tool calls confer no authority to execute arbitrary SQL or override validation, mandatory checks, the retirement gate or either judge. All plans go through `runner_api.execute_plan`. Preflight remains advisory. Only the runner creates executed check observations and its verdict.

## Adaptive repair and selective specialists

Let the planner justify the smallest adequate repair scope, from one statement to a stage to the plan architecture, and widen it when evidence shows a local fix is inadequate. The controller applies the edit deterministically, verifies that all portions outside the declared scope are unchanged and revalidates the complete assembled plan. Its execution uses the existing checks and judging path.

Give a lead planner the allowed plan and evidence state. Invoke a database, application compatibility or reliability specialist only when a specific unresolved question warrants it. Specialists share scoped evidence and claims with the lead, and their calls count against the same review budget.

## Experiment sequence

Address the [Phase 8 diagnostic limitations](phase8-dry-run-diagnosis.md#limitations) first. Local prototyping can proceed in parallel while preserving the fixed Phase 9 settings. Use opt-in settings and record them per run.

1. Measure the current full-history `solo` baseline.
2. Preregister the paired [Phase 9](phase7-10-handoff.md#phase-9--measure-one-live-change) comparison of full-plan retry and fixed one-statement SQL retry. Hold diagnosis and all other settings constant. Prespecify validity and token outcomes for the saved syntax failures and record both judge outcomes where available.
3. Isolate on-demand context and adaptive repair in separate comparisons against matched controls before testing them together.
4. Compare selective specialists with the matched solo configuration. Include the original swarm comparison where it tests the multi-agent hypothesis.
5. Evaluate a strong reference on the same cases under explicit budgets and report it separately.

Control budgets and settings within comparisons. Test generalization on held-out cases after the development gates. Measure joint correctness from the project-authored runner and Saleor's separate judge, reporting both outcomes and all attempts. Track tokens, costs, model and tool calls, latency, invalid replies, regressions and recovery. Report results within the tested conditions. Defer fine-tuning until the evidence justifies it. This direction establishes no performance result.
