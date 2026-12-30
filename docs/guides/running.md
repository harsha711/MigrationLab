# Running MigrationLab

Run every command from the repository root. Command blocks use a POSIX shell unless marked PowerShell.

## Platforms

Linux is the verified reference. [CI](../../.github/workflows/cpu.yml) covers only CPU tests, without a database. Real database runs are unverified outside Linux. [Reports from your machine](contributing.md#test-your-platform) are welcome.

| Platform | Scope | Automated in CI | Checked by hand |
|---|---|---|---|
| Linux | Everything in this guide | Full CPU tier (Ubuntu) | Yes, the verified reference |
| macOS, Apple Silicon and Intel | Replay and the full CPU tier | Full CPU tier on both | Not yet |
| Windows with WSL2 | The Linux workflow | No | Not yet |
| Native Windows x64 | Replay and a portable subset of the CPU tests | Portable subset | Once, on Windows 11 at `34549c6` ([report](https://github.com/harsha711/MigrationLab/issues/14)) |

### Native Windows

Replay and these tests need [`uv`](https://docs.astral.sh/uv/). They use no Docker or model. In PowerShell, from the repository root:

```powershell
Remove-Item Env:UV_PROJECT_ENVIRONMENT -ErrorAction SilentlyContinue
$env:PYTHONUTF8 = "1"
uv sync --locked
uv run --no-sync migproto replay
```

Press Ctrl+C to stop the replay. Then run the portable tests in the same window. In a new window, repeat the first two lines before running either command.

```powershell
uv run --no-sync pytest -q --tier cpu tests/core/test_lock.py tests/apps/test_setup_env.py tests/apps/test_ticket_app.py tests/memory/test_controller_records.py tests/ui/test_portable_replay.py tests/agents/client/test_compatible_transport.py
```

Tests of the Bash launcher and POSIX signals are outside this subset. Use WSL2 for Tickets and Saleor.

### WSL2

Install and run `uv` inside WSL, and clone the repository into the Linux filesystem, such as `~/`. Avoid `/mnt/c`. For Tickets or Saleor, enable Docker's WSL integration for your distribution and start Docker yourself. Then follow the Linux steps.

Native Windows and WSL do not share an execution lock. Use one at a time, with a separate clone and `.venv` for each.

## Replay recorded runs

After `uv sync --locked`, this serves the bundled examples at http://127.0.0.1:8765/. It needs no Docker or model.

```bash
env -u UV_PROJECT_ENVIRONMENT uv run --no-sync migproto replay   # --port N picks another port
```

Replay is read-only. It loads only the committed examples into a temporary store, and it never calls a model. The older Bash launcher, `bash scripts/replay_examples.sh`, stays as a POSIX reference. To browse your own runs, use [`migproto ui`](#results-of-a-run).

## Before you start

Tickets, Saleor and model reviews need Linux, `uv` and Docker with Compose. Saleor also needs `git`, `libmagic` and a C compiler (on Debian or Ubuntu: `sudo apt install build-essential libmagic1`). Start Docker yourself and check that `docker info` succeeds. MigrationLab starts its containers and does not start Docker.

| Port | Used by |
|---|---|
| 55432 | PostgreSQL |
| 56379 | Valkey (Saleor only) |
| 8001, 8002 | Old and new app |

```bash
unset UV_PROJECT_ENVIRONMENT   # otherwise uv can install into another project's environment
uv sync --locked
```

Run one command at a time. The services, seed databases and app ports are shared between checkouts, but the lock covers only one. PostgreSQL keeps its data in memory, so stopping it discards **every** database in it, including the Saleor seed.

## Tickets

Tickets is a tiny Django app in [`examples/apps/tickets/`](../../examples/apps/tickets). Its two examples exercise the same HTTP requests and rename checks against different database layouts.

| Declaration | Table | Primary key | Rename |
|---|---|---|---|
| [migration.toml](../../examples/apps/tickets/migration.toml) | `tickets_ticket` | `id` | `memo` → `internal_memo` |
| [case.toml](../../examples/apps/tickets/case.toml) | `support_case` | `case_id` | `description` → `details` |

Set up once. Tickets has its own environment, and the first line leaves an existing one alone:

```bash
test -x examples/apps/tickets/.venv/bin/python || uv venv --python 3.12 examples/apps/tickets/.venv
uv pip install --python examples/apps/tickets/.venv/bin/python -r examples/apps/tickets/requirements.lock
docker compose up -d --wait db
```

Run the staged plan against the [Tickets migration declaration](../../examples/apps/tickets/migration.toml).

```bash
env -u UV_PROJECT_ENVIRONMENT uv run --no-sync migproto staged \
  --migration examples/apps/tickets/migration.toml \
  --plan research/scenarios/proposals/scripted/tickets-rename-memo/staged.json \
  --tests research/scenarios/proposals/scripted/tickets-rename-memo/tester.json \
  --provenance scripted
```

It should exit 0. Replace `staged.json` with `immediate.json` to see the old app break; that run should exit 1.

Keep the declaration fixed when comparing plans. You can replace `--migration examples/apps/tickets/migration.toml` with `--scenario tickets-rename-memo` to select the same checks by name. Choose one option per run.

**Try a different table**

The second example keeps the same API fields. Django maps them to different physical columns. This checks that the runner follows the declared database names even when they differ from the names in the HTTP requests.

```bash
env -u UV_PROJECT_ENVIRONMENT uv run --no-sync migproto staged \
  --migration examples/apps/tickets/case.toml \
  --plan research/scenarios/proposals/scripted/tickets-rename-description/staged.json \
  --tests research/scenarios/proposals/scripted/tickets-rename-description/tester.json \
  --provenance scripted
```

The equivalent scenario is `tickets-rename-description`. It supports only `state_only`, where the plan owns the SQL. Replace `staged.json` with `copy-without-sync.json` to see why copying existing values once is insufficient. Both versions must also read the other version's later creates and updates.

**What the file controls**

- `[change]` identifies the operation, table and row key. `[source]` and `[target]` describe the column before and after the rename.
- `[requirements]` records the guarantees each plan must satisfy. The runner checks existing rows and values by ID, exercises creates and updates in both directions, and checks that the source column is gone after retirement. New rows created by the checks are expected, so the total row count can grow.
- Version 1 accepts only the two registered Tickets mappings with all five requirements set to `true`. Unknown fields, mixed mappings and disabled checks cause a command error (exit 2) before a database is created. Valid declarations are saved as `migration.json` in the run directory. SQL belongs in the plan.

The [roadmap](../roadmap.md#declarative-migrations) describes how to extend this to other tables and operations. Checks exercise a sequence of requests and do not establish concurrent safety.

Report a success as **"Runner PASS, no second judge"**, because this project wrote the app, plans and checks. Tickets does not accept model reviews, strict checks, `--rows`, `--seed` or `--keep-db`. [More about Tickets](adapters.md#tickets-the-second-application).

## Saleor

`bash scripts/quickstart.sh` does the whole setup and runs two prepared plans: the first should fail and the revised one should pass. Read [what it changes](quickstart.md#what-it-changes) first.

To run the steps yourself:

```bash
uv run migproto setup                       # once: services, Saleor source and both versions
uv run migproto baseline --skip-pytest      # once: test data; with setup, about 10 minutes
```

Then replay the two plans an agent wrote in the [walkthrough](walkthrough.md):

```bash
PLANS=examples/agent-repair-move-columns
uv run migproto staged --scenario move-columns --strict \
    --plan $PLANS/plan-a1-saleor-customer-profile.json      # FAIL: the old app cannot delete a customer
uv run migproto staged --scenario move-columns --strict \
    --plan $PLANS/plan-a2-saleor-customer-profile.json      # PASS: the repaired plan
```

Each took 75 to 90 seconds on our machine. Two more commands need no model:

```bash
uv run migproto unsafe                           # the rename that breaks the old app
uv run migproto agent-loop --proposals scripted  # the whole loop with prepared plans: FAIL, then PASS
```

A runner pass is only the first of two judges. [Saleor's own tests](../../research/evaluation/saleor-judge/README.md) run separately, and a Saleor plan counts as passed only if both pass.

## With a model

Model reviews work only with Saleor and need the setup above. The model client uses the OpenAI-compatible chat API. Set the endpoint and model name for your server:

```bash
export MIGPROTO_LLM_BASE_URL=http://127.0.0.1:8000/v1
export MIGPROTO_LLM_MODEL=qwen3.8-27b             # the name your server uses
export MIGPROTO_LLM_THINKING_BUDGET=8192          # leave out if your server does not support it
# export MIGPROTO_LLM_API_KEY=...                 # if your server needs one; never commit it
uv run migproto agent-loop --proposals llm --topology solo --scenario rename-note
```

- **Always pass `--topology solo`.** The command's own default is still the older `roles`.
- **`.env` is not loaded for you.** [`.env.example`](../../.env.example) lists every setting. Replace or delete each `<placeholder>` before sourcing a copy. Its reasoning parser value is from the Nemotron setup.
- **Langfuse tracing is off unless its keys are set.** When on, it sends prompts and replies to that service.

See [review settings](../../migproto/agents/AGENTS.md), and [serving Qwen on a Slurm cluster](serving-arc.md) for the maintainer's GPU setup.

## Results of a run

Each command writes `runs/<timestamp>-<command>/`, which Git ignores. It holds `events.jsonl`, `summary.json` and, depending on the command, plans, SQL, server logs and agent transcripts.

| Exit code | Meaning |
|---|---|
| 0 | `PASS` or `REPRODUCED` |
| 1 | `FAIL` or `INCOMPLETE` |
| 2 | `ERROR`, or another run holds the lock |

`uv run migproto ui` shows your own runs next to the examples at http://127.0.0.1:8765/. It is read-only and keeps its evidence store in `data/`. See the [UI guide](ui.md).

## Tests

```bash
uv run --no-sync pytest -q --tier cpu   # no Docker, database or Saleor
uv run pytest                           # everything; needs all services and saved local runs
```

The full CPU tier is for Linux, macOS and WSL2. Native Windows has a [portable subset](#native-windows). A missing prerequisite stops the run and is named. See [test tiers](tiers.md).

## Browse the recorded reviews

`research/snapshots/demo/runs.tar.xz` holds 227 Nemotron reviews and 28 batch records from October 2026, without model transcripts, trace links or server logs. To browse the reviews on your own machine (the UI does not show batch records):

```bash
tar xJf research/snapshots/demo/runs.tar.xz -C research/snapshots/demo
uv run migproto ui --runs research/snapshots/demo/runs --db /tmp/migrationlab.sqlite
```

The project has no hosted copy.
