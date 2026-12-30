"""Plain words for recorded steps. Display only: nothing here decides an outcome."""

APPS = {"old": "Old app", "new-staged": "New app", "new-unsafe": "New app (unsafe)"}
VERBS = {"write": "writes", "read": "reads", "create": "creates", "create_plain": "creates",
         "clear": "clears", "delete": "deletes", "gone": "confirms it is gone",
         "write_language": "writes the language", "read_language": "reads the language"}
STEPS = {"expand": "Add new structure", "backfill": "Copy old rows",
         "contract": "Remove old structure", "deploy_new": "Start new app",
         "rollback_check": "Test rollback", "retire_old": "Stop old app"}


def path_label(path: list, ops: list) -> str:
    """What one compatibility check did, from the steps that ran."""
    apps = [APPS.get(version, "Unknown app") for version in path]
    if len(apps) > 3:
        who = "Old and new app take turns" if len(set(apps)) > 1 else apps[0]
        return f"{who} ({len(apps)} steps)"
    return " → ".join(f"{app}: action not recorded" if not op
                      else f"{app} {VERBS[op]}" if op in VERBS
                      else f"{app}: {op.replace('_', ' ')}" for app, op in zip(apps, ops))


def rollout(attempt: dict) -> dict | None:
    """Planned stages in order, what the runner recorded at each, and when each app ran.

    `new_starts` and `old_stops` are stage positions; the number of stages means "never".
    """
    ran = {s["stage_id"] for s in attempt["stages"]}
    body = (attempt["plans"][0]["body"] if attempt["plans"] else None) or {}
    planned = [(s.get("id"), s.get("kind"), s.get("phase")) for s in body.get("stages") or []] or \
              [(s["stage_id"], s["stage_kind"], s["phase"]) for s in attempt["stages"]]
    if not planned:
        return None
    steps = []
    for stage_id, kind, phase in planned:
        here = [f["outcome"] for f in attempt["failures"] if f["stage_id"] == stage_id]
        unknown = here.count(None)   # v0 cannot tell failed, refused and error apart
        failed = len(here) - unknown - here.count("refused")
        counts = [f"{n} {word}" for n, word in ((failed, "failed"), (unknown, "not passed")) if n]
        result = (", ".join(counts) if counts else "Refused" if here
                  else "No failures" if stage_id in ran else "Not reached")
        steps.append({"id": stage_id, "label": STEPS.get(kind) or STEPS.get(phase) or stage_id,
                      "result": result,
                      "tone": "bad" if here else "ok" if stage_id in ran else "none"})

    def first_run(wanted):
        return next((i for i, (stage_id, kind, _) in enumerate(planned)
                     if kind == wanted and stage_id in ran), len(planned))

    ids = {stage_id for stage_id, _, _ in planned}
    return {"steps": steps, "new_starts": first_run("deploy_new"),
            "old_stops": first_run("retire_old"),
            "elsewhere": sum(f["stage_id"] not in ids for f in attempt["failures"])}
