"""`GET /approvals` is bounded and totals (GOAL_HOME A10a).

The list read every approval a caller could see and returned them as one array, oldest ties in
whatever order the database chose: no screen could say "500 of 612", and Command Center's "newest"
could differ from the list's first row. Now it takes `limit`, orders newest first with the id
breaking a tie, and counts every match before the cut in the page's own statement. Each row says
whether this caller may decide it (`can_decide`), by both of the decision route's gates: approve
everywhere, and approve in the row's project. Edit is not approve. /ops/summary counts the pending
ones in SQL, and Command Center breaks ties as the list does, so all three agree.

Each claim below was run once failing with the part it defends taken away.
"""
import os
import re
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'approvals_window.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import models, models_action, production_auth, tenancy  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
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
    return [row["id"] for row in page["approvals"]]


def decide(approval_id, decision="APPROVED", reason=None):
    return client.post(f"/approvals/{approval_id}/decision", json={"actor": "x", "decision": decision, "reason": reason})


P = production_auth.Principal
admin = P("a10-admin", "Admin", None, ["administrator"], ["*"], project_ids=["*"])
approver = P("a10-approver", "Approver", None, ["approver"], ["view", "approve"], project_ids=["alpha"])
gamma_approver = P("a10-gamma", "Gamma", None, ["approver"], ["view", "approve"], project_ids=["gamma"])
viewer = P("a10-viewer", "Viewer", None, ["viewer"], ["view"], project_ids=["alpha"])
# Edit is not approve: H8a's acknowledge gate, copied here, would offer this one Approve.
editor = P("a10-editor", "Editor", None, ["editor"], ["view", "edit"], project_ids=["alpha"])
# Approve in alpha by membership, and no approve of its own: the global gate apart from the project's.
member = P("a10-member", "Member", None, ["viewer"], ["view"], project_ids=[])
# Approve everywhere it approves, but alpha only viewed: the project gate apart from the global one.
split = P("a10-split", "Split", None, ["approver"], ["view", "approve"], project_ids=["beta"])


def approval(approval_id, project, created_at, status="PENDING", **extra):
    return models_action.ApprovalRequest(id=approval_id, project_id=project, action_type_id=f"a10-{project}",
                                         requester="a10-requester", parameters={"n": approval_id}, status=status,
                                         created_at=created_at, **extra)


# The fixture. Alpha holds 57: the three oldest pending, so none falls in a window of 20; the fourth
# approved and consumed; the rest decided. Gamma holds one pending and a tie of three at one second,
# sent in an order that is neither the ids' nor their reverse; beta's newest are a tie of three too,
# so Command Center's "newest" without the id is b01 or b02, never b03.
with SessionLocal() as db:
    for project in ("alpha", "beta", "gamma"):
        db.add(models.ActionType(id=f"a10-{project}", project_id=project, display_name=f"A10 {project}",
                                 description=None, parameters={}, rules={"requires_approval": True}))
    db.flush()
    for i in range(1, 58):
        status = "PENDING" if i <= 3 else ("APPROVED" if i <= 30 else "REJECTED")
        extra = {"decided_at": 1000 + i} if i > 3 else {}
        if i == 4:
            extra.update(consumed_at=1100, consumed_by_outbox_event_id="outbox_a10")
        db.add(approval(f"a{i:02d}", "alpha", 1000 + i, status, **extra))
    db.add(approval("g_a", "gamma", 2000))
    for tied in ("g_b", "g_d", "g_c"):
        db.add(approval(tied, "gamma", 2001))
    for tied in ("b01", "b03", "b02"):
        db.add(approval(tied, "beta", 3000))
    db.add(tenancy.ProjectMembership(id="membership_a10_member", project_id="alpha", principal_id="a10-member",
                                     role="approver", permissions=[], created_at=1, updated_at=1))
    db.add(tenancy.ProjectMembership(id="membership_a10_split", project_id="alpha", principal_id="a10-split",
                                     role="viewer", permissions=[], created_at=1, updated_at=1))
    db.commit()
ALPHA, EVERY, PENDING = 57, 57 + 4 + 3, 3 + 4 + 3

# W1. Bounded.
use(approver)
page, statements = run("/approvals?limit=20")
check(len(page["approvals"]) == 20 and page["count"] == 20 and page["limit"] == 20,
      f"limit=20 returned {len(page['approvals'])} approvals: the list is not bounded")
default = answer(client.get("/approvals"), "the list with no limit")
check(default["limit"] == 50 and default["count"] == 50, f"with no limit the list sent {default['count']} rows, not 50")
answer(client.get("/approvals?limit=0"), "limit=0", 422)
check(client.get("/approvals?limit=501").status_code == 422, "limit=501 answered 200, not 422")
read = on("approval_requests", statements)
check(len(read) == 1 and "LIMIT" in read[0].upper(), f"the list read approval_requests {len(read)} times, or without a LIMIT: {read}")

# W2. Total, counted before the cut.
check(page["total"] == ALPHA, f"total {page['total']} beside alpha's {ALPHA} approvals: counted after the cut, or past the caller's projects")

# W3. Status in SQL, before the cut: the three open ones are the oldest.
pending = answer(client.get("/approvals?status=PENDING&limit=20"), "alpha's open approvals")
check(not {"a01", "a02", "a03"} & set(ids(page)), "an open approval fell inside the newest 20, or the list is not newest first, so the status filter proves nothing")
check(pending["total"] == 3 and ids(pending) == ["a03", "a02", "a01"],
      f"status=PENDING found {pending['total']} of alpha's 3 open approvals, listing {ids(pending)}: filtered after the cut")

# W4. Newest first, the id breaking a tie.
use(admin)
everyone = answer(client.get("/approvals?status=PENDING"), "every open approval")
check(ids(everyone) == ["b03", "b02", "b01", "g_d", "g_c", "g_b", "g_a", "a03", "a02", "a01"],
      f"equal times not ordered by id, newest first: {ids(everyone)}")
use(approver)
whole = answer(client.get("/approvals?limit=57"), "alpha's whole list")
times = [row["created_at"] for row in whole["approvals"]]
check(times == sorted(times, reverse=True) and ids(whole)[0] == "a57", f"the list is not newest first: {ids(whole)[0]} at the top")

# W5. The caller's projects.
check(all(row["project_id"] == "alpha" for row in whole["approvals"]) and page["total"] == ALPHA,
      f"the approver counted {page['total']} approvals, {page['total'] - ALPHA} of them beta's or gamma's: the list is not scoped")
outside = client.get("/approvals?project_id=beta")
check(outside.status_code == 403 and "Project permission 'view' is required" in outside.text,
      f"?project_id=beta answered {outside.status_code} with {len(outside.json().get('approvals', [])) if outside.status_code == 200 else 0} rows, not 403: a project the caller cannot view is not refused")
use(admin)
check(answer(client.get("/approvals?limit=500"), "every approval")["total"] == EVERY, f"admin did not count every approval, {EVERY}")

# W6. Who may decide: the server says per row, by both of the decision route's gates. Each reads
# a page that holds the open rows, so a gate taken away cannot hide behind decided rows.
for who, principal in (("viewer", viewer), ("editor", editor), ("member", member)):
    use(principal)
    seen = answer(client.get("/approvals?status=PENDING&limit=500"), f"the {who}'s open approvals")
    check(ids(seen) == ["a03", "a02", "a01"], f"the {who} does not see alpha's three open approvals: {ids(seen)}")
    message = {"viewer": "the viewer, who holds view only, is offered Approve on a01",
               "editor": "the editor is offered Approve, which the server refuses",
               "member": "a member with project approve and no global approve is offered Approve, which the server refuses"}[who]
    check(not any(row["can_decide"] for row in seen["approvals"]), message)
    refused = decide("a01")
    check(refused.status_code == 403 and "Permission 'approve' is required" in refused.text,
          f"the {who}'s decision answered {refused.status_code} {refused.text[:200]}")
    check(answer(client.get("/approvals?status=PENDING&limit=1"), f"the {who}'s count")["total"] == 3, "a refused decision lowered the count")
use(split)
both = answer(client.get("/approvals?status=PENDING&limit=500"), "the split approver's open approvals")
viewed = [row for row in both["approvals"] if row["project_id"] == "alpha"]
approved = [row for row in both["approvals"] if row["project_id"] == "beta"]
check(len(viewed) == 3 and not any(row["can_decide"] for row in viewed),
      "an approver of beta who only views alpha is offered Approve on alpha's a01, which the server refuses")
check(len(approved) == 3 and all(row["can_decide"] for row in approved), "an approver of beta is refused Approve on beta's approvals")
split_decision = decide("a01")
check(split_decision.status_code == 403 and "Project permission 'approve' is required" in split_decision.text,
      f"the approver of beta who only views alpha approved alpha's a01: {split_decision.status_code} {split_decision.text[:200]}")
use(approver)
mine = {row["id"]: row["can_decide"] for row in whole["approvals"]}
check(mine["a01"] and mine["a02"] and mine["a03"], "the approver is refused Approve on alpha's open approvals")
check(not mine["a04"], "the approver is offered Approve on a04, already approved")
check(not any(value for key, value in mine.items() if key not in ("a01", "a02", "a03")), "the approver is offered Approve on a decided approval")

# W7. A decision lowers the total.
decided = answer(decide("a01", reason="W7"), "the approver's decision")
check(decided["status"] == "APPROVED" and decided["decided_at"] and decided["reason"] == "W7", f"the decision did not mark a01: {decided}")
after = answer(client.get("/approvals?status=PENDING&limit=20"), "open approvals after a decision")
check(after["total"] == 2 and "a01" not in ids(after), f"PENDING total still {after['total']} after a decision, listing {ids(after)}")
again = decide("a01")
check(again.status_code == 400 and "already decided" in again.text, f"a second decision on a01 answered {again.status_code}")
check(decide("a04").status_code == 400, "a decision on a04, approved and consumed, was not refused")


# W8. The three numbers agree: the list's total, the summary's, and Command Center's, which also
# names the list's first row as its newest.
def three():
    listed = answer(client.get("/approvals?status=PENDING&limit=1"), "the newest open approval")
    summary = answer(client.get("/ops/summary"), "the summary")
    state = answer(client.get("/ui-state/command-center"), "Command Center")
    return listed, summary["pending_approvals"], state["summary"]["kpis"]["open_approvals"], state["workflow"]["summary"]["approvals"]


use(admin)
for step in ("before", "after"):
    listed, summary_count, command_count, newest = three()
    check(listed["total"] == summary_count == command_count == (PENDING - 1 if step == "before" else PENDING - 2),
          f"{step} a decision: the list counts {listed['total']} open approvals, the summary {summary_count}, Command Center {command_count}")
    check(newest and newest[0]["id"] == ids(listed)[0] == "b03",
          f"Command Center's newest is {newest[0]['id'] if newest else None}, the list's first {ids(listed)[0]}")
    if step == "before":
        answer(decide("g_a", "REJECTED"), "the admin's rejection")

# W9. One statement reads the page and the total; permissions are read once for view and approve.
use(approver)
page, statements = run("/approvals?limit=20")
read = on("approval_requests", statements)
check(len(read) == 1 and "OVER" in read[0].upper(), f"{len(read)} statements read approval_requests: the total is a second snapshot")
check(summarize(statements)["worst_repeat"] == 0,
      f"the list repeats a statement shape {summarize(statements)['worst_repeat']} times: memberships read again for approve")
use(gamma_approver)
gamma_page, few = run("/approvals")
check(len(few) == len(statements), f"the page's statements grow with its rows: {len(few)} for gamma's {gamma_page['count']}, {len(statements)} for 20")
use(approver)
_, statements = run("/ops/summary")
summed = on("approval_requests", statements)
check(len(summed) == 1 and "COUNT(" in summed[0].upper(), f"/ops/summary loads every pending approval to count them: {summed}")

app.dependency_overrides.clear()
print(f"Approvals window verified: {passed} assertions passed (bounded, counted before the cut, scoped, decidable per row, agreeing).")
engine.dispose()
tmpdir.cleanup()
