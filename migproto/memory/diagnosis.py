"""Say in plain words what a failed runner check means, next to the error it recorded.

Display only: it reads recorded observations, never decides a verdict, and is not given to agents.
"""

import re

_NAMES = (   # first match wins
    (r"^case\.old_delete_new_gone$", "The old app could not delete a customer cleanly"),
    (r"^case\.new_delete_old_gone$", "The new app could not delete a customer cleanly"),
    (r"^case\.old_write_new_read$", "The new app did not see what the old app saved"),
    (r"^case\.new_write_old_read$", "The old app did not see what the new app saved"),
    (r"^case\.old_create", "A customer created by the old app did not work in the new app"),
    (r"^case\.new_create", "A customer created by the new app did not work in the old app"),
    (r"old_smoke$", "The old app stopped working at this stage"),
    (r"new_smoke$", "The new app did not work at this stage"),
    (r"^case\.|^tester\.", "The two app versions did not agree after a change"),
    (r"\.preconditions$", "The runner refused to remove the old structure"),
    (r"^retirement_gate$", "The plan tried to clean up while the old app was running"),
    (r"^stage\..*\.executes$", "The SQL of this stage failed"),
    (r"^strict\.app_errors$", "Background requests failed while the plan ran"),
    (r"^strict\.lost_writes$", "Changes that an app had saved were lost"),
    (r"^strict\.longest_wait$", "A request waited too long for a lock"),
    (r"^strict\.row\.", "One of the prepared customers ended in the wrong state"),
    (r"^plan\.schema_valid$", "The plan was rejected before it ran"),
    (r"preservation", "Existing customer data changed or went missing"),
    (r"columns_agree|tables_agree|\.moved$", "The old and new places hold different data"),
)


def explain(check: dict, app_id: str | None = None) -> dict:
    """Title and recorded reason for one failed, refused or errored observation."""
    name = check["check_name"]
    title = next((text for pattern, text in _NAMES if re.search(pattern, name)), None)
    if title and app_id == "tickets":
        title = title.replace("customer", "ticket")
    seen = check.get("observed") if isinstance(check.get("observed"), dict) else {}
    why = check.get("error") or seen.get("error")
    if not why:
        why = next((s["error"] for s in check.get("steps") or [] if s.get("error")), None)
    if seen.get("failed_requests"):
        why = f"{seen['failed_requests']} requests failed. First: {(seen.get('examples') or ['?'])[0]}"
    elif "earlier_failures" in seen:
        why = f"Checks that had already failed: {seen['earlier_failures']}"
    return {"observation_id": check["observation_id"], "check_name": name,
            "stage_id": check.get("stage_id"), "outcome": check.get("outcome"),   # None in v0: unknown
            "title": title, "why": why}
