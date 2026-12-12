"""Automate conditions and Autopilot boards read only the caller's projects.

audit_tenancy_scope lists both modules among reads that never consulted
semantic_scope. An automation's conditions read every project's objects, so a
caller scoped to one project could run one over another project's type and get
that project's object ids back in the run. Change watches keep a shared
snapshot, so entries another project owns are carried over untouched and never
reported, or a scoped run would list them as removed. An Autopilot board could be built
over, listed, read and grouped for another project's type. Each case below
failed before the change.

It also covers a retry bug the change exposed: a run that triggered no objects
still ran its effects once, as batch 0, but retrying that failed batch did
nothing while reporting that it had.

Run from the repository root:  python oms/test_automate_autopilot_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'automate_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import automate_ops, models, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


ok(client.post("/tenancy/organizations", json={"id": "auto-org", "display_name": "Automate Org"}), "create organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "auto-org", "display_name": project_id}),
       f"create project {project_id}", 201)

with SessionLocal() as db:
    for p in ("alpha", "beta"):
        db.add(models.ObjectType(id=f"{p}_ticket", project_id=p, display_name=f"{p} ticket", description="",
                                 properties={"status": {"type": "string"}}, created_at=1, updated_at=1))
        for i, status in enumerate(("open", "done")):
            db.add(models.ObjectInstance(id=f"{p}_t{i}", project_id=p, object_type_id=f"{p}_ticket",
                                         properties={"status": status}, created_at=1, updated_at=1))
    # A row naming alpha's type but stored in beta: not alpha's to see.
    db.add(models.ObjectInstance(id="stray", project_id="beta", object_type_id="alpha_ticket",
                                 properties={"status": "open"}, created_at=1, updated_at=1))
    db.commit()

# The local administrator (every project) builds a beta board, and an automation in alpha
# whose condition names beta's type: what the condition reads answers to whoever runs it.
ok(client.post("/autopilot/boards", json={"id": "beta_board", "display_name": "Beta", "object_type_id": "beta_ticket",
                                          "state_property": "status", "columns": ["open", "done"]}),
   "admin builds a beta board", 201)
beta_auto = ok(client.post("/automations", json={"display_name": "beta watch", "project_id": "alpha"}),
               "admin creates an alpha automation that watches beta")["id"]
ok(client.post(f"/automations/{beta_auto}/conditions",
               json={"condition_type": "run_on_all", "config": {"object_type_id": "beta_ticket"}}),
   "admin watches beta's tickets")
admin_run = ok(client.post(f"/automations/{beta_auto}/run", json={"manual": True}), "admin runs it")
check(sorted(admin_run["triggered_object_ids"]) == ["beta_t0", "beta_t1"], "an unscoped caller still reads beta", admin_run)

# An object_removed watch over every type, first run by the administrator, so
# its snapshot holds both projects' tickets.
removed_auto = ok(client.post("/automations", json={"display_name": "removals", "project_id": "alpha"}),
                  "admin creates a removal watch in alpha")["id"]
ok(client.post(f"/automations/{removed_auto}/conditions", json={"condition_type": "object_removed", "config": {}}),
   "a removal condition with no type")
first = ok(client.post(f"/automations/{removed_auto}/run", json={"manual": True}), "admin takes the first snapshot")
check(first["triggered_object_ids"] == [], "nothing removed on the first snapshot", first)

ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="auto-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    # AUTOPILOT
    ok(client.post("/autopilot/boards", json={"display_name": "Spy", "object_type_id": "beta_ticket",
                                              "state_property": "status"}),
       "a board over another project's type", 404)
    ok(client.post("/autopilot/boards", json={"id": "alpha_board", "display_name": "Alpha",
                                              "object_type_id": "alpha_ticket", "state_property": "status",
                                              "columns": ["open", "done"]}), "a board over alpha's type", 201)
    check([b["id"] for b in ok(client.get("/autopilot/boards"), "list boards")] == ["alpha_board"],
          "the board list hides beta's")
    for path, method, body in (
        ("/autopilot/boards/beta_board", "get", None),
        ("/autopilot/boards/beta_board/kanban", "get", None),
        ("/autopilot/boards/beta_board/state-rules", "get", None),
        ("/autopilot/boards/beta_board/state-rules", "post", {"state": "x", "prop": "status"}),
    ):
        hidden = getattr(client, method)(path, **({"json": body} if body else {}))
        missing = getattr(client, method)(path.replace("beta_board", "no_board"), **({"json": body} if body else {}))
        check(hidden.status_code == 404 and hidden.json()["detail"] == "ApBoard 'beta_board' not found"
              and missing.json()["detail"] == "ApBoard 'no_board' not found",
              f"{method} {path} answers beta's board like a missing one", hidden.text)
    kanban = ok(client.get("/autopilot/boards/alpha_board/kanban"), "alpha's kanban")
    placed = sorted(card["id"] for cards in (kanban.get("columns") or {}).values() for card in cards) \
        if isinstance(kanban.get("columns"), dict) else sorted(
            card["id"] for column in kanban.get("columns", []) for card in column.get("objects", column.get("cards", [])))
    check(placed == ["alpha_t0", "alpha_t1"], "alpha's kanban places only alpha's own tickets, not the stray row", kanban)

    # AUTOMATE
    auto = ok(client.post("/automations", json={"display_name": "alpha watch", "project_id": "alpha"}),
              "alpha creates an automation")["id"]
    ok(client.post(f"/automations/{auto}/conditions",
                   json={"condition_type": "run_on_all", "config": {"object_type_id": "beta_ticket"}}),
       "a condition on another project's type", 404)
    ok(client.post(f"/automations/{auto}/conditions",
                   json={"condition_type": "object_count", "config": {"object_type_id": "no_such_type", "threshold": 0}}),
       "a condition on a missing type", 404)
    ok(client.post(f"/automations/{auto}/conditions",
                   json={"condition_type": "run_on_all", "config": {"object_type_id": "alpha_ticket"}}),
       "a condition on alpha's type")
    run = ok(client.post(f"/automations/{auto}/run", json={"manual": True}), "alpha runs its automation")
    check(sorted(run["triggered_object_ids"]) == ["alpha_t0", "alpha_t1"],
          "alpha's run reads only alpha's own tickets", run)

    # Admin's automation over beta's type, run by alpha: the condition reads like a type
    # with no objects.
    beta_run = ok(client.post(f"/automations/{beta_auto}/run", json={"manual": True}), "alpha runs beta's automation")
    check(beta_run["triggered_object_ids"] == [], "beta's object ids do not leak into alpha's run", beta_run)

    # A condition with no type named counts only objects in alpha's projects.
    any_auto = ok(client.post("/automations", json={"display_name": "every ticket", "project_id": "alpha"}),
                  "an automation over every type")["id"]
    ok(client.post(f"/automations/{any_auto}/conditions",
                   json={"condition_type": "run_on_all", "config": {"filters": {"status": "open"}}}),
       "a condition with no type")
    open_run = ok(client.post(f"/automations/{any_auto}/run", json={"manual": True}), "run it as alpha")
    check(sorted(open_run["triggered_object_ids"]) == ["alpha_t0"], "only alpha's open ticket is read", open_run)

    # Beta's tickets are not "removed" just because alpha cannot see them.
    with SessionLocal() as db:
        db.delete(db.get(models.ObjectInstance, "alpha_t1"))
        db.commit()
    removed = ok(client.post(f"/automations/{removed_auto}/run", json={"manual": True}), "alpha runs the removal watch")
    check(removed["triggered_object_ids"] == ["alpha_t1"],
          "alpha sees only its own removed ticket, not beta's ids", removed)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

again = ok(client.post(f"/automations/{removed_auto}/run", json={"manual": True}), "admin runs the removal watch again")
check(again["triggered_object_ids"] == [], "beta's entries were kept, so nothing reads as removed", again)

# The helper itself, as a scheduler would call it with an explicit project set.
with SessionLocal() as db:
    rows = automate_ops._matching_objects(db, {"object_type_id": "alpha_ticket"}, {"alpha"})
    check(sorted(r.id for r in rows) == ["alpha_t0"], "the helper keeps to the type's project", rows)
    check(automate_ops._matching_objects(db, {"object_type_id": "beta_ticket"}, {"alpha"}) == [],
          "the helper reads another project's type as empty")
    check(automate_ops._matching_objects(db, {}, set()) == [], "no projects reads nothing")

# Retry of a failed run with no triggered objects.
time_auto = ok(client.post("/automations", json={"display_name": "nightly"}), "a time-only automation")["id"]
ok(client.post(f"/automations/{time_auto}/conditions",
               json={"condition_type": "time", "config": {"cron": "* * * * *"}}), "a time condition")
ok(client.post(f"/automations/{time_auto}/effects",
               json={"effect_type": "action", "execution_order": 0, "config": {"action_type_id": "no_such_action"}}),
   "an effect that fails")
failed = ok(client.post(f"/automations/{time_auto}/run", json={"manual": True, "now": 1797000000}), "run it")
check(failed["triggered_object_ids"] == [] and any(r["status"] == "FAILED" for r in failed["effect_results"]),
      "the run failed in batch 0 with no objects", failed)
retry = ok(client.post(f"/automations/{time_auto}/run/retry-failed-batches"), "retry the failed batch")
check(retry["retried_batches"] == [0] and len(retry["results"]) == 1,
      "the failed batch 0 is actually re-run, not just reported", retry)

print(f"AUTOMATE AND AUTOPILOT PROJECT SCOPE verified: {passed} assertions passed.")
