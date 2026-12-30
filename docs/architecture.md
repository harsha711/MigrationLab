# MigrationLab architecture

Describes the current Saleor review flow and the staged-only Tickets example.

## What it does

Changing a database while an app is live is risky, because the old and new versions of the app
run at the same time for a while. MigrationLab executes staged plans with both versions sharing one
disposable database. For [Saleor](https://github.com/saleor/saleor), plans can come from agents or
be supplied directly. The bundled Tickets app uses the same runner with explicit plans and tests
through `staged`.

The question it is built to answer: can several small-model agents, 33B parameters in total or
less, beat a single large model at this task? That is still open.

One rule shapes the design: **agents propose, the runner decides.** No model output can mark a
plan as passed.

## Saleor review flow

```text
   Change to review (Saleor scenario)
                  |
                  v
  +-------------------------------+   prompts    +------------------------+
  | Controller                    | -----------> | Qwen3.8-27B on vLLM    |
  | migproto/agents/loop.py       | <----------- | Slurm GPU, SSH tunnel  |
  | budget, rounds, topology      |    plans     +------------------------+
  +-------------------------------+
        |  ^                 |  ^
   plan |  | problems   plan |  | verdict and
        v  | found           v  | failed checks
  +----------------+   +--------------------------------+
  | Dry run        |   | Runner                         |
  | database only, |   | old app + new app, side by side|
  | never a verdict|   | on one throwaway database      |
  +----------------+   +--------------------------------+
                                     |
                                     v
                       runs/<run_id>/  (full record)
                                     |
                                     v
                       SQLite evidence store -> web UI
```

Only the model runs on the GPU. The controller, dry run, runner, Postgres and results stay on the
local machine.

| Part | Job | Code |
|---|---|---|
| Scenarios | The change, both app versions and the checks that apply | [Scenario registry](../migproto/definitions/scenarios.py), `research/scenarios/patches/` |
| Controller | Asks for plans, enforces the budget, feeds failures back | `migproto/agents/loop.py` |
| Dry run | Tries a plan on a database copy and lists problems | `migproto/dry_run/preflight.py` |
| Runner | Executes a plan and decides the verdict | [Runner API](../migproto/runner_api.py), [staged execution](../migproto/runner/staged.py) |
| Second judge | Runs Saleor's own tests on the plan's database, after the review | `migproto/apps/saleor/saleor_tests.py`, `scripts/evaluation/saleor_judge.py` |
| Run record | Every event, check, plan and failed attempt | `migproto/core/runlog.py` |
| Evidence and UI | Read-only pages over finished runs | `migproto/memory/`, `migproto/ui/` |
| Model serving | Starts Qwen on a Slurm cluster and runs batches of reviews | `scripts/arc/` |

Imports between these packages go one way: `core` ← `definitions` ← `apps` ← `runner` ← `dry_run` ←
`runner_api.py` ← `agents`. The runner never imports the dry run or the agents, so nothing above it
can change a verdict. The [repository map](README.md#inside-migproto) lists every package.

## Application boundary

Both apps use PostgreSQL and Django. The shared staged path validates the plan, runs its stages,
enforces the retirement gate, owns cleanup and decides the verdict. The selected application
provides its seed, server processes and compatibility checks. Saleor uses the main
[scenario registry](../migproto/definitions/scenarios.py) and its own [checks](../migproto/runner/checks.py). Tickets
uses two staged-only [declarations](guides/running.md#tickets). Its [reader](../migproto/apps/tickets/ticket_checks.py)
supplies evidence to [shared rename checks](../migproto/runner/record_checks.py), which enforce the
declared table, key, columns and mandatory checks. Agent reviews, Gym verification and the independent second
judge are Saleor paths. See [adapter design and Tickets results](guides/adapters.md).

## What a plan looks like

A plan is JSON: an ordered list of stages. A typical safe rename looks like this:

| Stage | What happens |
|---|---|
| 1. Expand | Add the new column, plus a trigger that keeps both columns equal |
| 2. Backfill | Copy existing values across in small batches |
| 3. Deploy new | Start the new version next to the old one |
| 4. Retire old | Stop the old version |
| 5. Contract | Remove the trigger and the old column |

A plan also makes a recommendation: accept the change as it is, roll it out in stages, or reject it.

## How one review runs

1. The controller gives the agent the change, code search results and the plan rules. Optional
   settings add a profile of the table and a statement of the goal.
2. The agent returns a plan. Its structure is validated before anything runs.
3. The dry run executes the plan on a database copy and reports problems. The agent can fix them.
   This step is always on for `solo` and `swarm`, optional for `roles` and `single`, and not used by
   `parallel`.
4. The runner executes the plan and checks it.
5. On a failure, the failed checks go back to the agent for another attempt.
6. The review ends on a PASS, when the budget runs out, or when it stops making progress. It can
   also end when the agent recommends rejecting the change.

The budget limits revisions, model calls, tokens and time.

## How agents are organised

The topology is the thing being compared. The runner, the scenarios and the model stay the same.

| Topology | How it works | Role in the project |
|---|---|---|
| `solo` | One agent in one continuing conversation | Baseline to beat |
| `swarm` | Several planners at once, coordinated by code | The multi-agent design being tested |
| `roles` | Investigator, planner and tester in sequence | Earlier design |
| `single` | One agent going through the `roles` steps | Earlier baseline |
| `parallel` | Three independent planners per round | Earlier design |

### Swarm, version 2

```text
 6 planners write plans at once, each with a different focus
                      |
     merge identical plans, dry-run each one
                      |
     every plan has a problem? each gets one repair
                      |
     code ranks the plans by their dry-run problems
                      |
     runner executes the best one ---- PASS --> done
                      |
                     FAIL
                      |
     what was learned joins the shared trail; next round
```

- The planners are copies of one model. They never talk to each other.
- The focuses are: simplest plan, old-version writes, new-version writes, existing rows, new rows,
  and undoing the change.
- From round 2, half the planners repair the best plan so far. The others start again, using the
  trail.
- No model acts as leader or picks the winner.

Version 2 is off by default (`MIGPROTO_SWARM_V2=1`). The reasons for its design, and the comparison
rules, are in [decisions/swarm.md](../research/decisions/swarm.md).

## How the runner decides

Each execution uses a fresh copy of a seeded database, deleted afterwards. After each stage the
runner checks what applies to that scenario, including:

- **Both versions work together:** one version can read what the other wrote, for existing and new
  records.
- **Data survives:** existing values are not lost or changed, and paired columns agree.
- **The structure is right:** required columns have values, and the expected columns exist at the
  end.
- **Removal is safe:** a contract stage is refused while the old version is running, or if any
  earlier check failed.

A plan passes the runner only if every stage completes and no check fails.

## The second judge

For Saleor, the separate second judge can test the last executed plan with Saleor's own account tests: the old
version's while both versions run, and the new version's at the end. A plan counts as passed only
if both judges pass. This judge is independent of the project, but it cannot see lost data or
writes that fail to reach the other version. See [saleor-judge.md](../research/evaluation/saleor-judge/README.md).

## Safety limits

- Plan SQL runs only on local databases named `migproto_run_*`. A list of forbidden SQL adds
  protection, but it is not a security sandbox.
- Scripted solutions, expected verdicts and reference patches are never shown to agents.
- Model keys and run folders stay out of git.
- NVIDIA Brev is not used. GPU work runs on a Slurm cluster; see [serving-arc.md](guides/serving-arc.md).

## Known limits

- **The project wrote the runner's checks and the scenarios.** The second judge is independent,
  but it cannot see data loss, so that part rests on our own checks.
- **A PASS covers only what was checked.** For example, some `shorten-note` plans passed without
  enforcing the new length limit.
- **Concurrency evidence is scoped.** Basic cross-version checks use ordered operations. Saleor's
  strict cases can add background traffic. Results cover only the traffic, versions and execution
  patterns exercised.
- **Swarm planners share one model,** so they can share a blind spot.
- **No design has been shown to be better.** The Qwen pilots are too small to rank designs, and no
  large reference model has been run. See [results-qwen-pilots.md](../research/results/results-qwen-pilots.md).
