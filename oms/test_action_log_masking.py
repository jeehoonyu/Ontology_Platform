"""An action log shows a reader only the values they may see.

`GET /ontology/action-log` and `GET /ontology/action-log/{id}` returned each entry's
parameters and its reversal as stored. The reversal keeps what an undo restores: the
prior value of every property an action changed and the whole property set of an object
it deleted. A reader with `view` but without `view_sensitive` read there the salaries
and names that every object route masks for them, and read the new value too when a
parameter was bound to a sensitive property. Now both routes show `***` for a value of
a sensitive property and for a parameter written into one, while a cleared reader and
the undo itself still see and restore the real values.

Run from the repository root:  python oms/test_action_log_masking.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'action_log_masking.db')}"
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


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ADMIN = production_auth.Principal("al-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id="al-org", project_ids=["*"])
OPERATOR = production_auth.Principal("al-operator", "Operator", None, ["operator"], ["view", "edit", "execute"],
                                     organization_id="al-org", project_ids=["alpha"])
CLEARED = production_auth.Principal("al-cleared", "Cleared", None, ["operator"],
                                    ["view", "edit", "execute", "view_sensitive"],
                                    organization_id="al-org", project_ids=["alpha"])

use(ADMIN)
ok(client.post("/tenancy/organizations", json={"id": "al-org", "display_name": "Action Log Org"}), "organization", 201)
ok(client.post("/tenancy/projects", json={"id": "alpha", "organization_id": "al-org", "display_name": "alpha"}),
   "project alpha", 201)

with SessionLocal() as db:
    db.add(models.ObjectType(id="person", project_id="alpha", display_name="Person", description="",
                             properties={"name": {"type": "string", "sensitive": True}, "team": {"type": "string"},
                                         "salary": {"type": "number", "sensitive": True}},
                             created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="p1", project_id="alpha", object_type_id="person",
                                 properties={"name": "Ana Secret", "team": "ops", "salary": 123456},
                                 created_at=1, updated_at=1))
    db.add(models.ObjectInstance(id="p2", project_id="alpha", object_type_id="person",
                                 properties={"name": "Bo Hidden", "team": "ops", "salary": 98765},
                                 created_at=1, updated_at=1))
    db.add(models.ActionType(id="set_pay", project_id="alpha", display_name="Set pay", description="",
                             parameters={"person": {"type": "objectReference", "required": True},
                                         "amount": {"type": "double", "required": True},
                                         "team": {"type": "string", "required": True}},
                             rules={"mutations": [{"op": "modify-object", "object_id": "$person",
                                                   "set": {"salary": "$amount", "team": "$team"}}]}))
    db.add(models.ActionType(id="rename", project_id="alpha", display_name="Rename", description="",
                             parameters={"person": {"type": "objectReference", "required": True},
                                         "first": {"type": "string", "required": True},
                                         "last": {"type": "string", "required": True},
                                         "note": {"type": "string", "required": True}},
                             rules={"mutations": [{"op": "modify-object", "object_type_id": "person",
                                                   "object_id": "$person",
                                                   "set": {"name": {"template": "{first} {last}"}}}]}))
    db.add(models.ActionType(id="remove", project_id="alpha", display_name="Remove", description="",
                             parameters={"person": {"type": "objectReference", "required": True}},
                             rules={"mutations": [{"op": "delete-object", "object_id": "$person"}]}))
    db.commit()

use(OPERATOR)
pay = ok(client.post("/ontology/action-types/set_pay/execute",
                     json={"parameters": {"person": "p1", "amount": 150000, "team": "platform"}}),
         "the operator raises a salary")
renamed = ok(client.post("/ontology/action-types/rename/execute",
                         json={"parameters": {"person": "p1", "first": "Ana", "last": "Renamed", "note": "typo"}}),
             "the operator renames a person")
removed = ok(client.post("/ontology/action-types/remove/execute", json={"parameters": {"person": "p2"}}),
             "the operator deletes a person")

SECRETS = ("Ana Secret", "Bo Hidden", "Renamed", 123456, 98765, 150000)


def holds_secret(value):
    if isinstance(value, dict):
        return any(holds_secret(v) for v in value.values())
    if isinstance(value, list):
        return any(holds_secret(v) for v in value)
    return any(value == secret or (isinstance(value, str) and isinstance(secret, str) and secret in value)
               for secret in SECRETS)


logs = ok(client.get("/ontology/action-log"), "the operator lists the action log")
check(len(logs) == 3, "the log lists the three actions", logs)
check(not holds_secret(logs), "the listed log holds no sensitive value", logs)
by_id = {row["action_type_id"]: row for row in logs}

pay_row = by_id["set_pay"]
check(pay_row["parameters"]["amount"] == "***", "a parameter written into a salary reads masked", pay_row)
check(pay_row["parameters"]["team"] == "platform", "a parameter written into a plain property stays", pay_row)
check(pay_row["parameters"]["person"] == "p1", "the object reference stays", pay_row)
check(pay_row["reversal"][0]["before"] == {"salary": "***", "team": "ops"},
      "the prior salary reads masked and the prior team stays", pay_row)
check(pay_row["reversal"][0]["object_id"] == "p1", "the reversal still names the object", pay_row)

rename_row = by_id["rename"]
check(rename_row["parameters"]["first"] == "***" and rename_row["parameters"]["last"] == "***",
      "the parameters a name template reads are masked", rename_row)
check(rename_row["parameters"]["note"] == "typo", "a parameter the template does not read stays", rename_row)
check(rename_row["reversal"][0]["before"] == {"name": "***"}, "the prior name reads masked", rename_row)

remove_row = by_id["remove"]
check(remove_row["reversal"][0]["before"] == {"name": "***", "team": "ops", "salary": "***"},
      "a deleted object's properties read masked where sensitive", remove_row)

one = ok(client.get(f"/ontology/action-log/{removed['action_log_id']}"), "the operator reads one entry")
check(not holds_secret(one), "a single entry holds no sensitive value", one)
check(one["reversal"][0]["before"]["team"] == "ops", "a single entry keeps plain values", one)

use(CLEARED)
cleared = {row["action_type_id"]: row for row in ok(client.get("/ontology/action-log"), "a cleared reader lists")}
check(cleared["set_pay"]["parameters"]["amount"] == 150000, "a cleared reader sees the parameter", cleared)
check(cleared["set_pay"]["reversal"][0]["before"]["salary"] == 123456, "a cleared reader sees the prior salary", cleared)
check(cleared["remove"]["reversal"][0]["before"]["name"] == "Bo Hidden", "a cleared reader sees the deleted name", cleared)

use(OPERATOR)
ok(client.post(f"/ontology/action-log/{removed['action_log_id']}/undo"), "the operator undoes the delete")
ok(client.post(f"/ontology/action-log/{renamed['action_log_id']}/undo"), "the operator undoes the rename")
ok(client.post(f"/ontology/action-log/{pay['action_log_id']}/undo"), "the operator undoes the raise")
with SessionLocal() as db:
    restored = db.get(models.ObjectInstance, "p2")
    check(restored is not None and restored.properties == {"name": "Bo Hidden", "team": "ops", "salary": 98765},
          "the undo restores the real values, not the mask", restored and restored.properties)
    first = db.get(models.ObjectInstance, "p1").properties
    check(first == {"name": "Ana Secret", "team": "ops", "salary": 123456},
          "the undone raise and rename restore the real values", first)

app.dependency_overrides.clear()
print(f"action log masking: {passed} checks passed")
