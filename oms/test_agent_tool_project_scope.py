"""An agent's tool configuration and its runs belong to the agent's project.

Both named only an agent id, so the project was whatever the agent's was when someone read
them. A configuration or run recorded for another project under the same agent id would have
been served as this agent's: its tools would run here, and its prompts and answers would be
listed here. Both now record the project they were written in, and are read only in it.

Run from the repository root:  python oms/test_agent_tool_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'agent_tool_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import aip_agents, models, production_auth  # noqa: E402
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
    if principal is None:
        app.dependency_overrides.pop(production_auth.current_principal, None)
    else:
        app.dependency_overrides[production_auth.current_principal] = lambda: principal


ok(client.post("/tenancy/organizations", json={"id": "at-org", "display_name": "Agent Org"}), "organization", 201)
for project_id in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project_id, "organization_id": "at-org", "display_name": project_id}),
       f"project {project_id}", 201)
ok(client.put("/tenancy/projects/alpha/members/alpha-viewer", json={"principal_id": "alpha-viewer", "role": "viewer"}),
   "alpha-viewer views alpha")

with SessionLocal() as db:
    db.add(models.AgentDefinition(id="helper", project_id="alpha", display_name="Helper", description="",
                                  allowed_object_types=[], allowed_actions=[], approval_required=True,
                                  created_at=1, updated_at=1))
    db.commit()

ALPHA = production_auth.Principal("alpha-editor", "Alpha", None, ["administrator"],
                                  ["view", "edit", "execute"], organization_id="at-org", project_ids=["alpha"])
BETA = production_auth.Principal("beta-editor", "Beta", None, ["administrator"],
                                 ["view", "edit", "execute"], organization_id="at-org", project_ids=["beta"])
VIEWER = production_auth.Principal("alpha-viewer", "Viewer", None, ["editor"], ["view", "edit", "execute"],
                                   organization_id="at-org", project_ids=["beta"])
TOOLS = {"tools": [{"name": "say", "type": "command", "command": "echo", "response": "hello", "always": True}]}

use(ALPHA)
try:
    cfg = ok(client.put("/aip/agents/helper/tools", json=TOOLS), "alpha's editor configures the agent")
    check(cfg["agent_id"] == "helper", "the configuration is the agent's", cfg)
    with SessionLocal() as db:
        check(db.get(aip_agents.AgentToolConfig, "helper").project_id == "alpha",
              "the configuration records the agent's project")
    run = ok(client.post("/aip/agents/helper/invoke", json={"prompt": "hi"}), "alpha's editor invokes the agent")
    check(run["project_id"] == "alpha", "the run records the agent's project", run)
    check(len(run["tool_calls"]) == 1, "the configured tool ran", run)
    runs = ok(client.get("/aip/agents/helper/runs"), "list the agent's runs")
    check([row["run_id"] for row in runs] == [run["run_id"]], "the run is listed", runs)
finally:
    use(None)

# Rows written in another project under the same agent id: they stand for an agent that was
# beta's before this one, or a row filed under the wrong project.
with SessionLocal() as db:
    db.add(aip_agents.AgentToolRun(id="beta-run", agent_id="helper", project_id="beta", prompt="beta's secret",
                                   tool_calls=[], proposed_actions=[], retrieval={}, policy_summary={},
                                   answer="beta's answer", created_at=2))
    db.add(aip_agents.AgentToolRun(id="loose-run", agent_id="helper", project_id=None, prompt="loose",
                                   tool_calls=[], proposed_actions=[], retrieval={}, policy_summary={},
                                   answer="loose", created_at=3))
    db.get(aip_agents.AgentToolConfig, "helper").project_id = "beta"
    db.commit()

use(ALPHA)
try:
    runs = ok(client.get("/aip/agents/helper/runs"), "list runs again")
    ids = {row["run_id"] for row in runs}
    check("beta-run" not in ids, "another project's run under this agent id is not listed", runs)
    check("loose-run" not in ids, "a run with no project is not listed", runs)
    check(run["run_id"] in ids, "alpha's own run still is", runs)
    ok(client.get("/aip/agents/helper/tools"), "another project's configuration is not this agent's", 404)
    bare = ok(client.post("/aip/agents/helper/invoke", json={"prompt": "hi"}), "invoke with no configuration of its own")
    check(bare["tool_calls"] == [], "another project's tools do not run here", bare)
    reconfigured = ok(client.put("/aip/agents/helper/tools", json=TOOLS), "alpha's editor writes the configuration again")
    check(reconfigured["tools"][0]["name"] == "say", "the configuration is alpha's again", reconfigured)
    with SessionLocal() as db:
        check(db.get(aip_agents.AgentToolConfig, "helper").project_id == "alpha", "and records alpha")
finally:
    use(None)

use(VIEWER)
try:
    ok(client.get("/aip/agents/helper/tools"), "alpha's viewer reads the configuration")
    ok(client.put("/aip/agents/helper/tools", json=TOOLS), "but cannot change it", 403)
    ok(client.post("/aip/agents/helper/invoke", json={"prompt": "hi"}), "nor run the agent", 403)
finally:
    use(None)

use(BETA)
try:
    ok(client.get("/aip/agents/helper/runs"), "beta's editor cannot list alpha's agent's runs", 403)
    ok(client.get("/aip/agents/helper/tools"), "nor read its configuration", 403)
finally:
    use(None)

print(f"Agent tool project scope verified: {passed} checks.")
