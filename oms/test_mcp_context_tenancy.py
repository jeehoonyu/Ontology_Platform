"""The MCP context and the assist summary cover the caller's projects, not every project.

`GET /mcp/context` took no principal and listed every project's object, link and action types,
pipelines, agents, saved sets and map layers, with a summary counting every project's rows.
`POST /aip/assist/query` and a logic function's `assist` block handed back the same summary.
`/object-types` already keeps those rows to the caller's projects; these three skipped the rule.
T2 of GOAL_TENANCY_2026-08-27, D3 of the tenancy designs.
"""
import json
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'mcp_context_tenancy.db')}"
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
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


ok(client.post("/tenancy/organizations", json={"id": "mcp-org", "display_name": "MCP Org"}), "create organization", 201)
for project_id in ("alpha-mcp", "beta-mcp"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "mcp-org",
                                              "display_name": project_id}), f"create {project_id}", 201)

with SessionLocal() as db:
    for p in ("alpha", "beta"):
        project_id = f"{p}-mcp"
        db.add(models.ObjectType(id=f"{p}_ot", project_id=project_id, display_name=f"{p} type", description="",
                                 properties={"name": {"type": "string"}}, created_at=1, updated_at=1))
        for n in (1, 2):
            db.add(models.ObjectInstance(id=f"{p}_obj_{n}", project_id=project_id, object_type_id=f"{p}_ot",
                                         properties={"name": f"{p} {n}"}, created_at=1, updated_at=1))
        db.add(models.LinkType(id=f"{p}_link", project_id=project_id, display_name=f"{p} link",
                               source_object_type_id=f"{p}_ot", target_object_type_id=f"{p}_ot", cardinality="many"))
        db.add(models.ActionType(id=f"{p}_action", project_id=project_id, display_name=f"{p} action",
                                 parameters={}, rules={}))
        db.add(models.DataAsset(id=f"{p}_data", project_id=project_id, display_name=f"{p} data", created_at=1, updated_at=1))
        db.add(models.PipelineDefinition(id=f"{p}_pipeline", project_id=project_id, display_name=f"{p} pipeline",
                                         input_asset_id=f"{p}_data", created_at=1, updated_at=1))
        db.add(models.AgentDefinition(id=f"{p}_agent", project_id=project_id, display_name=f"{p} agent",
                                      created_at=1, updated_at=1))
        db.add(models.SavedObjectSet(id=f"{p}_set", project_id=project_id, display_name=f"{p} set",
                                     object_type_id=f"{p}_ot", created_at=1, updated_at=1))
        db.add(models.MapLayerDefinition(id=f"{p}_layer", project_id=project_id, display_name=f"{p} layer",
                                         object_type_id=f"{p}_ot", created_at=1, updated_at=1))
        db.add(models.LogicFunction(id=f"{p}_assist", project_id=project_id, display_name=f"{p} assist",
                                    blocks=[{"type": "assist", "prompt": "ontology", "output": "assist"}],
                                    approval_required=False, created_at=1, updated_at=1))
        db.add(models.EvalSuite(id=f"{p}_suite", project_id=project_id, display_name=f"{p} suite",
                                target_agent_id=f"{p}_agent", created_at=1, updated_at=1))
        db.add(models.AutomationDefinition(id=f"{p}_watch", project_id=project_id, display_name=f"{p} watch",
                                           description="", trigger={}, condition={}, effect={}, enabled=True,
                                           created_at=1, updated_at=1))
    db.commit()

ALPHA = production_auth.Principal("alpha-mcp-user", "Alpha", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="mcp-org", project_ids=["alpha-mcp"])
LISTS = (("ontology", "object_types"), ("ontology", "link_types"), ("ontology", "action_types"),
         (None, "pipelines"), (None, "agents"), (None, "saved_object_sets"), (None, "map_layers"))


def listed(context):
    return {key: sorted(item["id"] for item in (context[group] if group else context)[key]) for group, key in LISTS}


def only_alpha(context, label):
    ids = listed(context)
    for key, values in ids.items():
        check(values and all(value.startswith("alpha") for value in values), f"{label}: {key} reaches beyond alpha", values)
    check("beta" not in json.dumps(context), f"{label}: the body names a beta row")
    summary = context["summary"]
    check(summary["object_types"] == 1 and summary["object_instances"] == 2, f"{label}: alpha's counts", summary)
    check(all(summary[key] == 1 for key in ("link_types", "action_types", "data_assets", "pipelines", "agents",
                                            "saved_object_sets", "map_layers", "logic_functions", "eval_suites")),
          f"{label}: one of each in alpha", summary)
    # Legacy automations record their project since migration 0070, so a scoped summary counts its own.
    check(summary["automations"] == 1, f"{label}: alpha's one legacy automation", summary)


app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    only_alpha(ok(client.get("/mcp/context"), "an alpha operator's MCP context"), "the MCP context")
    only_alpha(ok(client.get("/mcp/context?project_id=alpha-mcp"), "alpha's MCP context, named"), "alpha, named")
    ok(client.get("/mcp/context?project_id=beta-mcp"), "beta's MCP context, named by an alpha operator", 403)
    assist = ok(client.post("/aip/assist/query", json={"prompt": "ontology"}), "an alpha operator's assist")
    check(assist["context_summary"]["object_types"] == 1 and assist["context_summary"]["object_instances"] == 2,
          "the assist summary counts alpha alone", assist["context_summary"])
    ok(client.post("/aip/assist/query", json={"prompt": "ontology", "project_id": "beta-mcp"}),
       "an assist naming beta", 403)
    logic = ok(client.post("/logic-functions/alpha_assist/run", json={"inputs": {}}), "alpha's assist block")
    check(logic["outputs"]["assist"]["context_summary"]["object_types"] == 1,
          "a logic assist block counts its function's project", logic["outputs"])
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

NOBODY = production_auth.Principal("no-project-user", "Nobody", None, ["viewer"], ["view"],
                                   organization_id="mcp-org", project_ids=[])
app.dependency_overrides[production_auth.current_principal] = lambda: NOBODY
try:
    empty = ok(client.get("/mcp/context"), "the MCP context of a caller in no project")
    check(all(not values for values in listed(empty).values()), "a caller in no project lists nothing", listed(empty))
    check(empty["summary"]["object_instances"] == 0 and empty["summary"]["object_types"] == 0,
          "a caller in no project counts nothing", empty["summary"])
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

audit = ok(client.get("/audit-logs"), "audit logs")
assists = [row for row in audit if row.get("event_type") == "aip.assist.query"]
check(assists and assists[0]["actor"] == "alpha-mcp-user", "the assist audit names its caller, not `assist`", assists[:1])

# The local administrator reaches every project, and sees what it saw before.
everything = ok(client.get("/mcp/context"), "the administrator's MCP context")
ids = listed(everything)
check(all(any(v.startswith("alpha") for v in values) and any(v.startswith("beta") for v in values)
          for values in ids.values()), "the administrator lists both projects", ids)
check(everything["summary"]["object_types"] >= 2 and "automations" in everything["summary"],
      "the administrator's summary counts every project", everything["summary"])

print(f"MCP context tenancy verified: {passed} assertions passed")
