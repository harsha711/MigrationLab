"""MigrationLab: staged compatibility review for database migrations."""

import argparse
import sys
import traceback

from .core import lock
from .core.runlog import RunLog


def _run(command: str, fn) -> int:
    try:
        lock.acquire(command)
    except lock.ExecutionBusy as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    try:
        log = RunLog(command)
        lock.update_owner(run_id=log.run_id)
        try:
            result = fn(log)
        except Exception as exc:
            log.write("error.txt", traceback.format_exc())
            log.summary("ERROR", error=str(exc))
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        verdict = result.pop("verdict", None) or ("PASS" if result.get("ok") else "FAIL")
        log.summary(verdict, **result)
        if verdict in ("PASS", "REPRODUCED"):
            return 0
        return 2 if verdict == "ERROR" else 1
    finally:
        lock.release()


def cmd_setup(args) -> int:
    from .apps.saleor import setup_env
    return _run("setup", lambda log: {"ok": True, **setup_env.run(log)})


def cmd_baseline(args) -> int:
    from .apps.saleor import baseline
    from .core.config import OLIST_DIR
    return _run("baseline", lambda log: baseline.run(
        log, args.rebuild_seed, args.skip_pytest,
        seed_source=getattr(args, "seed_source", "synthetic"),
        olist_dir=getattr(args, "olist_dir", None) or OLIST_DIR,
        seed_limit=getattr(args, "seed_limit", None)))


def cmd_unsafe(args) -> int:
    from .apps.saleor import unsafe
    return _run("unsafe", unsafe.run)


def cmd_staged(args) -> int:
    from . import runner_api
    from .core.config import PROPOSALS
    from .definitions import plans, scenarios

    def go(log):
        migration = getattr(args, "migration", None)
        if migration is None:
            scenario = getattr(args, "scenario", None)
            sc = scenarios.get_staged(scenario)
        else:
            sc, declaration = scenarios.load_migration(migration)
            scenario = sc.id
            log.write_json("migration.json", declaration)
        if sc.app_id != "saleor" and not all((args.plan, args.tests, args.provenance)):
            raise ValueError(f"staged scenario {sc.id} requires --plan, --tests and --provenance")
        rows = getattr(args, "rows", 0)
        if rows is None:   # not given: only Saleor has strict checks that use it
            rows = 100_000 if sc.app_id == "saleor" else 0
        plan_path = str(PROPOSALS / "scripted" / "plan_v2.json") if args.plan is None else args.plan
        tests_path = str(PROPOSALS / "scripted" / "tester.json") if args.tests is None else args.tests
        provenance = "scripted" if args.provenance is None else args.provenance
        plan = plans.load(plan_path)
        tests = plans.load(tests_path) if tests_path else None
        if sc.app_id != "saleor" and (
                not isinstance(tests, dict) or not isinstance(tests.get("checks"), list)):
            raise ValueError(f"staged scenario {sc.id} requires --tests with a checks list")
        report = runner_api.execute_plan(
            plan, run_context=runner_api.RunContext(log, provenance=provenance,
                                                    keep_db=getattr(args, "keep_db", False)),
            extra_tests=tests, scenario=scenario,
            strict=getattr(args, "strict", False),
            rows=rows, seed=getattr(args, "seed", 0))
        result = report.as_dict()
        result["runner_verdict"] = result.pop("verdict")
        return result
    return _run("staged", go)


def cmd_agent_loop(args) -> int:
    from .agents import loop
    return _run(f"agent-loop-{args.proposals}", lambda log: loop.run(
        log, args.proposals, request=getattr(args, "request", None),
        topology=getattr(args, "topology", None), scenario=getattr(args, "scenario", None)
    ))


def cmd_all(args) -> int:
    codes = {}
    try:
        with lock.execution_lock("all"):
            codes["setup"] = cmd_setup(args)
            codes["baseline"] = cmd_baseline(args)
            codes["unsafe"] = cmd_unsafe(args)
            args.proposals = "scripted"
            codes["agent-loop-scripted"] = cmd_agent_loop(args)
    except lock.ExecutionBusy as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print("exit codes:", codes)
    return 0 if all(c == 0 for c in codes.values()) else 1


def cmd_ui(args) -> int:
    from .ui import server
    server.serve(host=args.host, port=args.port, db=args.db, runs_root=args.runs)
    return 0


def _replay_port(value: str) -> int:
    if (not value.isascii() or not value.isdecimal() or value.startswith("0")
            or len(value) > 5 or int(value) > 65535):
        raise argparse.ArgumentTypeError("port must be a decimal integer from 1 to 65535")
    return int(value)


def cmd_replay(args) -> int:
    from .ui.replay import serve_replay
    try:
        serve_replay(args.port[0] if args.port else 8765)
    except OSError as exc:
        print(f"Replay could not start ({exc})", file=sys.stderr)
        return 2
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="migproto", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup", help="start services, clone pinned Saleor, worktrees, venv")
    b = sub.add_parser("baseline", help="seed template DB, smoke old app, run pytest subset")
    b.add_argument("--rebuild-seed", action="store_true")
    b.add_argument("--skip-pytest", action="store_true")
    b.add_argument("--seed-source", choices=["synthetic", "olist"], default="synthetic",
                   help="customer seed: 200 synthetic notes (default) or Olist review comments")
    b.add_argument("--olist-dir", help="unzipped Kaggle Olist dataset (or MIGPROTO_OLIST_DIR)")
    b.add_argument("--seed-limit", type=int, help="olist: first N customers (default: all)")
    sub.add_parser("unsafe", help="reproduce old-app breakage from an immediate column rename")
    s = sub.add_parser("staged", help="execute one staged migration plan with compatibility checks")
    s.add_argument("--plan", help="migration plan JSON (required for Tickets)")
    s.add_argument("--tests", help="additional checks JSON (required for Tickets)")
    s.add_argument("--provenance", help="plan provenance (required for Tickets)")
    target = s.add_mutually_exclusive_group()
    target.add_argument("--scenario", default="rename-note",
                        help="bundled scenario id (default: rename-note)")
    target.add_argument("--migration", metavar="FILE",
                        help="TOML migration declaration (registered Tickets renames)")
    s.add_argument("--strict", action="store_true",
                   help="run the selected scenario's strict checks when supported")
    s.add_argument("--seed", type=int, default=0,
                   help="with --strict: varies the synthetic notes and requests")
    s.add_argument("--rows", type=int,
                   help="with --strict: synthetic customers added for the traffic checks "
                        "(default 100000; 0: no traffic)")
    s.add_argument("--keep-db", action="store_true",
                   help="keep the migproto_run_* database after the run, for inspection "
                        "(drop it by hand afterwards)")
    a = sub.add_parser("agent-loop", help="review a migration plan with revisions within the review budget")
    a.add_argument("--proposals", choices=["scripted", "llm"], default="scripted")
    a.add_argument("--request", help="path to a migproto.contracts/v1 review request JSON")
    a.add_argument("--topology", choices=["roles", "single", "parallel", "swarm", "solo"],
                   help="override the request's agent topology")
    a.add_argument("--scenario", help="scenario id from migproto/definitions/scenarios.py (default: the "
                                      "request's scenario, else rename-note)")
    al = sub.add_parser("all", help="setup, baseline, unsafe, scripted agent loop")
    al.add_argument("--rebuild-seed", action="store_true")
    al.add_argument("--skip-pytest", action="store_true")
    u = sub.add_parser("ui", help="show recorded runs from examples/ and runs/ (read-only)")
    u.add_argument("--host", default="127.0.0.1",
                   help="bind address (default 127.0.0.1, for local use)")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--db", default=None, help="evidence store path (default data/memory.sqlite)")
    u.add_argument("--runs", default=None, help="run directories to ingest (default runs/)")
    r = sub.add_parser("replay", allow_abbrev=False,
                       help="show only the committed examples, on loopback, from a temporary store")
    r.add_argument("--port", type=_replay_port, action="append",
                   help="loopback port from 1 to 65535 (default 8765)")
    args = p.parse_args(argv)
    if args.cmd == "replay" and args.port and len(args.port) > 1:
        r.error("--port can only be specified once")
    handlers = {"setup": cmd_setup, "baseline": cmd_baseline, "unsafe": cmd_unsafe,
                "staged": cmd_staged, "agent-loop": cmd_agent_loop, "all": cmd_all,
                "ui": cmd_ui, "replay": cmd_replay}
    return handlers[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
