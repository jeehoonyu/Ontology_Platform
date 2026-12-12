"""Autopilot kanban boards respect sensitive-property masking.

`GET /autopilot/boards/{id}/kanban` returned every card's properties, sensitive ones
included, and placed objects in columns by state rules or a state property that could
read a sensitive value, so the column an object landed in revealed it. A caller without
`view_sensitive` now reads `***` on each card, and a board whose rules or state property
read a masked property is refused with 403. Each case below failed before the change.

Run from the repository root:  python oms/test_autopilot_masking.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'autopilot_masking.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import models, production_auth  # noqa: E402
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


ok(client.post("/tenancy/organizations", json={"id": "ap-org", "display_name": "Boards Org"}), "create organization", 201)
ok(client.post("/tenancy/projects", json={"id": "alpha", "organization_id": "ap-org", "display_name": "alpha"}),
   "create project alpha", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="claim", project_id="alpha", display_name="Claim", description="",
                             properties={"name": {"type": "string"}, "status": {"type": "string"},
                                         "tier": {"type": "string", "sensitive": True},
                                         "amount": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    for i, (status, tier, amount) in enumerate([("open", "gold", 123456), ("closed", "basic", 98765)], start=1):
        db.add(models.ObjectInstance(id=f"c{i}", project_id="alpha", object_type_id="claim",
                                     properties={"name": f"Claim {i}", "status": status, "tier": tier, "amount": amount},
                                     created_at=1, updated_at=1))
    db.commit()

ok(client.post("/autopilot/boards", json={"id": "by_status", "display_name": "By status", "object_type_id": "claim",
                                          "state_property": "status"}), "a board on an unmasked property", 201)
ok(client.post("/autopilot/boards", json={"id": "by_tier", "display_name": "By tier", "object_type_id": "claim",
                                          "state_property": "tier"}), "a board on a masked state property", 201)
ok(client.post("/autopilot/boards", json={"id": "by_amount", "display_name": "By amount", "object_type_id": "claim",
                                          "columns": ["big", "small"]}), "a board with rules", 201)
ok(client.post("/autopilot/boards/by_amount/state-rules", json={"state": "big", "prop": "amount", "op": ">", "value": 100000,
                                                                "rule_order": 0}), "a rule on a masked property", 201)
ok(client.post("/autopilot/boards/by_amount/state-rules", json={"state": "small", "prop": "status", "op": "==",
                                                                "value": "closed", "rule_order": 1}), "a rule on status", 201)


def cards(kanban):
    placed = [card for column in kanban["columns"] for card in column["objects"]]
    return {card["id"]: card for card in placed + kanban["unassigned"]["objects"]}


admin = ok(client.get("/autopilot/boards/by_status/kanban"), "the administrator reads the status board")
check(cards(admin)["c1"]["properties"]["amount"] == 123456, "the administrator reads amount on a card", admin)
admin_rules = ok(client.get("/autopilot/boards/by_amount/kanban"), "the administrator reads the rule board")
check(cards(admin_rules)["c1"]["state"] == "big", "the administrator's rules place by amount", admin_rules)
check(ok(client.get("/autopilot/boards/by_tier/kanban"), "admin tier board")["total"] == 2,
      "the administrator reads the tier board")

ANALYST = production_auth.Principal("alpha-analyst", "Alpha analyst", None, ["operator"], ["view", "edit", "execute"],
                                    organization_id="ap-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ANALYST
try:
    seen = ok(client.get("/autopilot/boards/by_status/kanban"), "the analyst reads the status board")
    shown = cards(seen)
    check(shown["c1"]["properties"] == {"name": "Claim 1", "status": "open", "tier": "***", "amount": "***"},
          "sensitive values are masked on each card", shown)
    check({card["id"]: card["state"] for card in shown.values()} == {"c1": "open", "c2": "closed"},
          "a board on an unmasked property still reads each card's state", seen)
    check("123456" not in str(seen) and "98765" not in str(seen) and "gold" not in str(seen),
          "no sensitive value appears on the board", seen)
    tier = client.get("/autopilot/boards/by_tier/kanban")
    check(tier.status_code == 403 and tier.json()["detail"]["fields"] == ["tier"],
          "a board whose state property is masked is refused", tier.text)
    rules = client.get("/autopilot/boards/by_amount/kanban")
    check(rules.status_code == 403 and rules.json()["detail"]["fields"] == ["amount"],
          "a board whose rules read a masked property is refused", rules.text)
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"autopilot masking: {passed} checks passed")
