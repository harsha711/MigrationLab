# Test tiers

[CI](../../.github/workflows/cpu.yml) runs the full CPU tier on Ubuntu and macOS, and a [portable subset](running.md#native-windows) on Windows.

## CPU commands

```bash
uv sync --locked                       # the only step that needs the network
uv run --no-sync pytest -q --tier cpu
```

After changing the tier rules below, also run their checker:

```bash
uv run --no-sync python scripts/release/check_tiers.py
```

No service, secret, Docker or Saleor checkout is needed. Leave `UV_PROJECT_ENVIRONMENT` unset. Exit code 0 is the only success.

## Tiers

| `--tier` | Contains | Needs | Tests |
|---|---|---|---|
| `unit` | Every test without a marker below | Python environment | 1,468 |
| `replay` | `test_adapter.py` and `test_replay_examples.py` in `tests/memory/`, `test_ui.py` and `test_portable_replay.py` in `tests/ui/` | Same | 69 |
| `cpu` | `unit` and `replay` | Same | 1,537 |
| `integration` | Tests marked `postgres`, `seed`, `saleor` or `tickets` | All four, on a trusted local machine | 217 |
| `local` | Tests marked `local_artifacts` | Saved Phase 5 runs that are not in git. One test also needs Saleor | 5 |
| `all` (default) | Everything | Everything above | 1,759 |

Counts are from 2026-12-30. Every run prints its own.

## Rules

[tests/conftest.py](../../tests/conftest.py) holds the markers and the checks.

- **A missing prerequisite stops the run before any test**, with exit code 4 and the missing item named. This also applies without `--tier`, to whatever is selected.
- **`--tier integration` always needs Postgres, the seed, Saleor and the tickets environment**, even if `-k` or `-m` selects less.
- **Any skip or xfail fails the run.** So does a run in which no test passed.
- **An unknown marker stops the run**, so a misspelled marker cannot move a test into the CPU tier.
- **A test without `postgres` or `seed` fails if it calls `psycopg.connect`**, even where a server is running.

Install the tickets environment once (this may download packages). The first line keeps an existing one:

```bash
test -x examples/apps/tickets/.venv/bin/python || uv venv --python 3.12 examples/apps/tickets/.venv
uv pip install --python examples/apps/tickets/.venv/bin/python -r examples/apps/tickets/requirements.lock
```

`seed` implies `postgres`. The Saleor check looks for its Python and every worktree's `manage.py`; it does not start them. The seed check looks for the database, not its contents. Valkey has no marker and is not checked.

## What is not covered

- [CI](https://github.com/harsha711/MigrationLab/actions/workflows/cpu.yml) runs the CPU tier only. It uses no database, so run the integration tier yourself before changing the runner.
- Real database runs have been checked only on Linux.
- The UI's pages are not opened in a browser. Where Node.js is installed, one test also runs part of its JavaScript.
