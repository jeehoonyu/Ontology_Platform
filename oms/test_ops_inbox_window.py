"""`GET /ops/inbox` is bounded and counts (GOAL_HOME H8a).

The inbox read every notification a caller could see and returned them as one array: the
Notifications row (H8) could not say "3 unacknowledged" without reading them all, and no screen
could say "20 of 57". Now it takes `limit`, orders newest first with the id breaking a tie, and
counts every match before the cut in the page's own statement: `total`, and `unacknowledged`, the
one definition /ops/summary reads too. Each row says the screen its subject opens on (`app_url`)
and whether this caller may acknowledge it (`can_acknowledge`), so the popover disables what the
server would refuse rather than guess from the session.

Each claim below was run once failing with the part it defends taken away.
"""
import os
import re
import tempfile
import time

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ops_inbox_window.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import ops_control, production_auth, tenancy  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.workspace_routes import app_url  # noqa: E402
from request_cost import counting, summarize  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, message):
    global passed
    assert condition, message
    passed += 1


def answer(response, label, expected=200):
    check(response.status_code == expected, f"{label}: {response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


def run(path, method="get", expected=200, **kwargs):
    """The answer, and every statement the request ran, witnessed from before it starts to after it ends."""
    with counting(engine) as statements:
        response = getattr(client, method)(path, **kwargs)
    return answer(response, path, expected), list(statements)


def on(table, statements):
    return [statement for statement in statements if re.search(rf"\bFROM {table}\b", statement)]


def ids(page):
    return [row["id"] for row in page["notifications"]]


P = production_auth.Principal
admin = P("h8-admin", "Admin", None, ["administrator"], ["*"], project_ids=["*"])
editor = P("h8-editor", "Editor", None, ["editor"], ["view", "edit"], project_ids=["alpha"])
gamma_editor = P("h8-gamma", "Gamma", None, ["editor"], ["view", "edit"], project_ids=["gamma"])
viewer = P("h8-viewer", "Viewer", None, ["viewer"], ["view"], project_ids=["alpha"])
member = P("h8-member", "Member", None, ["viewer"], ["view"], project_ids=[])
outsider = P("h8-outsider", "Outsider", None, ["editor"], ["view", "edit"], project_ids=["beta"])
# Edit everywhere it edits, but alpha only viewed: the project gate apart from the global one.
split = P("h8-split", "Split", None, ["editor"], ["view", "edit"], project_ids=["beta"])


def note(note_id, project, created_at, status="UNREAD", recipient="workspace", subject=(None, None)):
    return ops_control.OpsNotification(id=note_id, project_id=project, recipient=recipient, severity="info",
                                       title=f"Notice {note_id}", source="ops", subject_type=subject[0],
                                       subject_id=subject[1], status=status, payload={}, created_at=created_at)


# The fixture. Alpha holds 57: the three oldest unread, the fourth READ (a status a restored row can
# carry, unacknowledged all the same), the rest acknowledged, so none of the four falls in a window
# of 20. Gamma holds the seed of 3 and a tie of three at one second, sent in an order that is neither
# the ids' nor their reverse. Beta and an ops-lead notification are outside the editor's inbox.
with SessionLocal() as db:
    ops_control._ensure_tables(db)
    for i in range(1, 58):
        status = "UNREAD" if i <= 3 else ("READ" if i == 4 else "ACKED")
        db.add(note(f"a{i:02d}", "alpha", 1000 + i, status))
    db.add(note("a_lead", "alpha", 5000, recipient="ops-lead"))
    db.add(note("g_a", "gamma", 2000))
    for tied in ("g_b", "g_d", "g_c"):
        db.add(note(tied, "gamma", 2001))
    db.add(note("b01", "beta", 3000))
    db.add(note("b02", "beta", 3000))
    db.add(tenancy.ProjectMembership(id="membership_h8_member", project_id="alpha", principal_id="h8-member",
                                     role="editor", permissions=[], created_at=1, updated_at=1))
    db.add(tenancy.ProjectMembership(id="membership_h8_split", project_id="alpha", principal_id="h8-split",
                                     role="viewer", permissions=[], created_at=1, updated_at=1))
    db.commit()
ALPHA, OTHERS = 57, 2 + 4  # beta's and gamma's workspace notifications

# W1. Bounded.
use(editor)
page, statements = run("/ops/inbox?limit=20")
check(len(page["notifications"]) == 20 and page["count"] == 20 and page["limit"] == 20,
      f"limit=20 returned {len(page['notifications'])} rows: the inbox read is not bounded")
default = answer(client.get("/ops/inbox"), "the inbox with no limit")
check(default["limit"] == 50 and default["count"] == 50, f"with no limit the inbox sent {default['count']} rows, not 50")
answer(client.get("/ops/inbox?limit=0"), "limit=0", 422)
check(client.get("/ops/inbox?limit=501").status_code == 422, "limit=501 answered 200, not 422")
read = on("ops_notifications", statements)
check(len(read) == 1 and "LIMIT" in read[0].upper(), f"the inbox read ops_notifications {len(read)} times, or without a LIMIT: {read}")

# W2. Total, counted before the cut.
check(page["total"] == ALPHA, f"total {page['total']} beside alpha's {ALPHA} notifications: counted after the cut, or past the caller's projects or recipient")

# W3. Unacknowledged across the cut, whatever else the status says.
check(page["unacknowledged"] == 4, f"unacknowledged {page['unacknowledged']} at limit=20: counted from the 20 rows, not the 57, or a READ row not counted")
check(not {"a01", "a02", "a03", "a04"} & set(ids(page)), "an unacknowledged notification fell inside the newest 20, so the count proves nothing")
use(gamma_editor)
gamma = answer(client.get("/ops/inbox"), "gamma's inbox")
check((gamma["total"], gamma["unacknowledged"], gamma["count"]) == (4, 4, 4), f"gamma's inbox counts {gamma['total']}, {gamma['unacknowledged']}, {gamma['count']}, not 4 of each")

# W4. Newest first, the id breaking a tie.
check(ids(gamma) == ["g_d", "g_c", "g_b", "g_a"], f"equal times not ordered by id, newest first: {ids(gamma)}")
use(editor)
whole = answer(client.get("/ops/inbox?limit=57"), "alpha's whole inbox")
times = [row["created_at"] for row in whole["notifications"]]
check(times == sorted(times, reverse=True) and ids(whole)[0] == "a57", f"alpha's page is not newest first: {ids(whole)[0]} at the top")

# W5. The caller's projects, and the workspace recipient alone.
check(all(row["project_id"] == "alpha" for row in whole["notifications"]) and page["total"] == ALPHA,
      f"editor counted {page['total']} notifications, {page['total'] - ALPHA} of them other projects': the inbox is not scoped")
check("a_lead" not in ids(whole), f"the ops-lead notification was counted in the workspace inbox: total {whole['total']}")
use(admin)
everything = answer(client.get("/ops/inbox?limit=500"), "every inbox")
check(everything["total"] == ALPHA + OTHERS, f"admin counted {everything['total']}, not every workspace notification, {ALPHA + OTHERS}")

# W6. Who may acknowledge: the server says per row, by both of the acknowledge route's gates.
use(viewer)
seen = answer(client.get("/ops/inbox?limit=57"), "the viewer's inbox")
check(not any(row["can_acknowledge"] for row in seen["notifications"]), "the viewer, who holds view only, is offered Acknowledge on a57")
refused = client.post("/ops/inbox/a01/ack")
check(refused.status_code == 403 and "Permission 'edit' is required" in refused.text, f"the viewer's acknowledge answered {refused.status_code} {refused.text[:200]}")
check(answer(client.get("/ops/inbox?limit=1"), "the viewer's count")["unacknowledged"] == 4, "a refused acknowledge lowered the count")
use(member)
held = answer(client.get("/ops/inbox?limit=57"), "the member's inbox")
check(held["total"] == ALPHA and not any(row["can_acknowledge"] for row in held["notifications"]),
      "a member with project edit and no global edit is offered Acknowledge, which the server refuses")
check(client.post("/ops/inbox/a01/ack").status_code == 403, "the member's acknowledge was not refused")
use(outsider)
check(client.post("/ops/inbox/a01/ack").status_code in (403, 404), "beta's editor acknowledged alpha's notification")
use(split)
both = answer(client.get("/ops/inbox?limit=500"), "the split editor's inbox")
viewed = [row for row in both["notifications"] if row["project_id"] == "alpha"]
edited = [row for row in both["notifications"] if row["project_id"] == "beta"]
check(viewed and not any(row["can_acknowledge"] for row in viewed),
      "an editor who only views alpha is offered Acknowledge on alpha's notifications, which the server refuses")
check(edited and all(row["can_acknowledge"] for row in edited), "an editor of beta is refused Acknowledge on beta's notifications")
split_ack = client.post("/ops/inbox/a01/ack")
check(split_ack.status_code == 403 and "Project permission 'edit' is required" in split_ack.text,
      f"the editor who only views alpha acknowledged alpha's notification: {split_ack.status_code} {split_ack.text[:200]}")
use(editor)
check(all(row["can_acknowledge"] for row in whole["notifications"]), "the editor is refused Acknowledge on a57")

# W7. Acknowledge lowers the count, and leaves the total.
acked = answer(client.post("/ops/inbox/a01/ack"), "the editor's acknowledge")
check(acked["status"] == "ACKED" and acked["acknowledged_at"], f"the acknowledge did not mark a01: {acked}")
after = answer(client.get("/ops/inbox?limit=20"), "the inbox after an acknowledge")
check(after["unacknowledged"] == 3 and after["total"] == ALPHA, f"unacknowledged still {after['unacknowledged']} after an acknowledge, or total {after['total']}")

# W8. The summary counts what the inbox counts: the same recipient, and the same definition.
summary = answer(client.get("/ops/summary"), "the summary")
check(summary["unread_notifications"] == after["unacknowledged"] == 3,
      f"summary counts {summary['unread_notifications']} unacknowledged, the inbox {after['unacknowledged']}")

# The unacknowledged list: only those, so its total is the count the row shows.
only = answer(client.get("/ops/inbox?unacknowledged=true&limit=20"), "the unacknowledged list")
check(ids(only) == ["a04", "a03", "a02"] and only["total"] == only["unacknowledged"] == 3,
      f"unacknowledged=true listed {ids(only)}, total {only['total']}: not only the unacknowledged")

# W9. One statement reads the page and both counts; memberships are read once for view and edit.
page, statements = run("/ops/inbox?limit=20")
read = on("ops_notifications", statements)
check(len(read) == 1 and "OVER" in read[0].upper(), f"{len(read)} statements read ops_notifications: the counts are separate snapshots")
check(not on("ops_alert_events", statements), "alpha's page, with no alert in it, read ops_alert_events")
check(summarize(statements)["worst_repeat"] == 0,
      f"the inbox repeats a statement shape {summarize(statements)['worst_repeat']} times: memberships read again for edit")
use(gamma_editor)
_, few = run("/ops/inbox")
check(len(few) == len(statements), f"4 rows cost {len(few)} statements and 20 rows {len(statements)}: a statement per row")

# W10. Each notification's screen: an alert's object, else its routed subject; none where no screen opens it.
use(admin)
answer(client.post("/ops/alert-rules", json={"project_id": "delta", "display_name": "H8 links", "min_severity": "high"}), "an alert rule")
for title, severity, subject_type, subject_id, type_id, object_id in (
        ("Pump 4 risk", "critical", "object", "pump_4", "asset", "pump_4"),
        ("Asset type drift", "high", "object_type", "asset", None, None),
        ("Import stalled", "high", "import_job", "job_h8", None, None)):
    answer(client.post("/ops/events/ingest", json={"project_id": "delta", "source": "h8", "event_type": "check", "severity": severity,
                                                   "title": title, "subject_type": subject_type, "subject_id": subject_id,
                                                   "object_type_id": type_id, "object_id": object_id}), f"the event {title}")
with SessionLocal() as db:
    db.add(note("d_run", "delta", int(time.time()), subject=("runbook_execution", "exec_h8")))
    db.commit()
page, statements = run("/ops/inbox?limit=50")
link = {row["title"]: row["app_url"] for row in page["notifications"]}
check(link.get("H8 links: Pump 4 risk") == app_url("object", "pump_4", type="asset"), f"the alert about object pump_4 links to {link.get('H8 links: Pump 4 risk')}")
check(link.get("H8 links: Asset type drift") == app_url("object_type", "asset"), f"the alert about object type asset links to {link.get('H8 links: Asset type drift')}")
check(link.get("H8 links: Import stalled", "missing") is None, f"an import_job subject, which no screen opens, links to {link.get('H8 links: Import stalled', 'missing')}")
check(link.get("Notice d_run", "missing") is None, f"a runbook notification links to {link.get('Notice d_run', 'missing')}")
check(len(on("ops_alert_events", statements)) == 1, f"ops_alert_events read {len(on('ops_alert_events', statements))} times, not once for the page")

app.dependency_overrides.clear()
print(f"Ops inbox window verified: {passed} assertions passed (bounded, counted before the cut, scoped, acknowledgeable per row, linked).")
engine.dispose()
tmpdir.cleanup()
