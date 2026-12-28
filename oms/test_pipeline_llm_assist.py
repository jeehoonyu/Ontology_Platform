"""Pipeline Builder's `llm_assist` node asks a model gateway provider, row by row (H3).

- Without `provider_id` the node is today's deterministic stand-in, row for row, and says so.
- With a scripted provider in the pipeline's project each row (up to `max_rows`) is one model call,
  recorded as a gateway run whose origin names the pipeline and node; its answer fills the output
  field. Rows past `max_rows` pass through with a note and no call.
- A property marked `sensitive` goes to the model as `***` (checked on the request the model
  received), even for a cleared caller, unless the provider's policy sets
  `allow_sensitive_context` and the caller is cleared.
- One row whose call fails gets an error in `<output>_error`; the other rows are answered.
- A provider in another project is refused, and a caller without `execute` is refused before any
  call. The view-only canvas runs no model.
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'pipeline_llm_assist.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import model_gateway, model_recordings, models, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from scripted_model import say, scripted_provider  # noqa: E402

client = TestClient(app)
passed = 0


def ok(response, label, expect=200):
    global passed
    assert response.status_code == expect, f"{label}: {response.status_code} {response.text[:1500]}"
    passed += 1
    return response.json() if response.content else {}


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


# Every request a scripted model answers, as the gateway sent it.
sent = []
_scripted_response = model_recordings.scripted_response


def recording_response(configuration, messages, round_index, prompted=False):
    sent.append([dict(message) for message in messages])
    return _scripted_response(configuration, messages, round_index, prompted)


model_recordings.scripted_response = recording_response


def runs_for(origin):
    with SessionLocal() as db:
        return [row for row in db.query(model_gateway.ModelGatewayRun).all()
                if (row.input_summary or {}).get("origin") == origin]


ok(client.post("/tenancy/organizations", json={"id": "llm-org", "display_name": "LLM org"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "llm-org", "display_name": project}),
       f"project {project}", 201)
ok(client.post("/object-types", json={"id": "employee", "display_name": "Employee", "project_id": "alpha", "properties": {
    "name": {"type": "string"}, "salary": {"type": "number", "sensitive": True}}}), "employee type with a sensitive salary")
with SessionLocal() as db:
    db.add(models.DataAsset(
        id="staff", project_id="alpha", display_name="Staff", description=None, kind="dataset",
        asset_schema={"project_id": "alpha"}, created_at=1, updated_at=1,
        records=[{"id": "e1", "name": "Ann", "salary": 700001, "team": "ops"},
                 {"id": "e2", "name": "Bob", "salary": 700002, "team": "ops"},
                 {"id": "e3", "name": "Cy", "salary": None, "team": "lab"},  # no rule matches: this call fails
                 {"id": "e4", "name": "Dee", "salary": 700004, "team": "lab"}]))
    db.commit()

PERMISSIONS = ["view", "edit", "execute", "deploy", "administer"]
admin = production_auth.Principal("llm-admin", "Admin", None, ["administrator"], PERMISSIONS,
                                  organization_id="llm-org", project_ids=["alpha", "beta"])
cleared = production_auth.Principal("llm-cleared", "Cleared", None, ["editor"], PERMISSIONS + ["view_sensitive"],
                                    organization_id="llm-org", project_ids=["alpha"])
uncleared = production_auth.Principal("llm-member", "Member", None, ["editor"], PERMISSIONS,
                                      organization_id="llm-org", project_ids=["alpha"])
deployer = production_auth.Principal("llm-deployer", "Deployer", None, ["editor"], ["view", "edit", "deploy"],
                                     organization_id="llm-org", project_ids=["alpha"])
viewer = production_auth.Principal("llm-viewer", "Viewer", None, ["viewer"], ["view"],
                                   organization_id="llm-org", project_ids=["alpha"])


def act_as(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


act_as(admin)
RULES = [
    say("LEAKED", last_user_contains="70000"),  # any raw salary reached the model
    say("Ann summary", last_user_contains="Describe Ann earning ***"),
    say("Bob summary", last_user_contains="Describe Bob earning ***"),
    say("Dee summary", last_user_contains="Describe Dee earning ***"),
]
scripted_provider(client, "alpha", RULES, provider_id="script")
scripted_provider(client, "alpha", [say("raw Ann", last_user_contains="Describe Ann earning 700001"),
                                    say("raw other")], provider_id="script_raw",
                  display_name="Scripted, sensitive allowed")
ok(client.patch("/models/gateway/providers/script_raw", json={"policy": {"allow_sensitive_context": True}}),
   "the second provider's policy allows sensitive context")
scripted_provider(client, "beta", [say("beta")], provider_id="beta_script")


def graph(graph_id, llm_config):
    return ok(client.post("/pipeline-builder/graphs", json={
        "id": graph_id, "project_id": "alpha", "display_name": graph_id,
        "nodes": [
            {"id": "input", "type": "input_dataset", "config": {"asset_id": "staff"}},
            {"id": "llm", "type": "llm_assist", "config": llm_config},
            {"id": "output", "type": "dataset_output", "config": {"asset_id": f"{graph_id}_out"}},
        ],
        "edges": [{"source": "input", "target": "llm"}, {"source": "llm", "target": "output"}],
    }), f"graph {graph_id}", 201)


try:
    # --- 1. no provider: the deterministic stand-in, unchanged -------------------------------------
    graph("plain", {"prompt": "summarize", "source_fields": ["name", "team"], "output_field": "summary"})
    before = len(sent)
    preview = ok(client.post("/pipeline-builder/graphs/plain/preview", json={}), "preview the stand-in")
    check([row["summary"] for row in preview["rows"]] ==
          ["summarize: Ann | ops", "summarize: Bob | ops", "summarize: Cy | lab", "summarize: Dee | lab"],
          "each row is the prompt and its fields, as before", preview["rows"])
    check(all(set(row) == {"id", "name", "salary", "team", "summary"} for row in preview["rows"]),
          "and gains no other column", preview["rows"])
    step = next(item for item in preview["lineage"]["steps"] if item["node_id"] == "llm")
    check(step["llm"]["mode"] == "deterministic" and "stand-in" in step["llm"]["note"],
          "the step says it is the deterministic stand-in", step)
    check(len(sent) == before and not runs_for("pipeline plain node llm"), "and no model is asked")

    # --- 2. a scripted provider fills the output field row by row, masking the salary ---------------
    graph("asked", {"provider_id": "script", "prompt": "Describe {name} earning {salary}", "source_fields": ["team"],
                    "output_field": "summary"})
    act_as(uncleared)
    before = len(sent)
    preview = ok(client.post("/pipeline-builder/graphs/asked/preview", json={}), "preview with a model")
    rows = {row["id"]: row for row in preview["rows"]}
    check([rows[key]["summary"] for key in ("e1", "e2", "e4")] == ["Ann summary", "Bob summary", "Dee summary"],
          "each row has its own answer", preview["rows"])
    check(all(row["summary_error"] is None and row["summary_note"] is None for key, row in rows.items() if key != "e3"),
          "with no error or note", preview["rows"])
    prompts = [messages[-1]["content"] for messages in sent[before:]]
    check(len(prompts) == 4 and prompts[0] == "Describe Ann earning ***\n\nteam: ops",
          "the model got the template filled, the salary as ***, and the other source field after it", prompts)
    check(not any("70000" in prompt for prompt in prompts), "no raw salary was sent", prompts)

    # --- 3. one failing row does not fail the others ------------------------------------------------
    check(rows["e3"]["summary"] is None and "No scripted rule matches" in (rows["e3"]["summary_error"] or ""),
          "the row no rule answers has its error in summary_error", rows["e3"])
    step = next(item for item in preview["lineage"]["steps"] if item["node_id"] == "llm")["llm"]
    check(step["mode"] == "provider" and step["calls"] == 4 and step["succeeded"] == 3 and step["failed"] == 1
          and step["model_name"] == "scripted-model", "the step counts the calls", step)
    runs = runs_for("pipeline asked node llm")
    check(len(runs) == 4 and sorted(run.status for run in runs) == ["FAILED", "SUCCEEDED", "SUCCEEDED", "SUCCEEDED"]
          and {run.id for run in runs} == set(step["gateway_run_ids"]),
          "each call is a gateway run, kept after the preview", [(run.id, run.status) for run in runs])
    check(all(run.policy_decision["sensitive_context"] == "masked" and run.created_by == "llm-member"
              and run.provider_id == "script" for run in runs if run.status == "SUCCEEDED"),
          "recorded as the caller's, with the salary masked", [run.policy_decision for run in runs])

    # A cleared caller does not change that on a provider whose policy keeps sensitive values in.
    act_as(cleared)
    before = len(sent)
    again = ok(client.post("/pipeline-builder/graphs/asked/nodes/llm/preview", json={}), "node preview, cleared caller")
    check(not any("70000" in messages[-1]["content"] for messages in sent[before:]) and
          again["rows"][0]["summary"] == "Ann summary", "a cleared caller's prompts are masked too", sent[before:])
    check(len(runs_for("pipeline asked node llm")) == 8, "the node preview's runs are kept as well")

    # A provider whose policy allows sensitive context gets the raw value from a cleared caller...
    graph("raw", {"provider_id": "script_raw", "prompt": "Describe {name} earning {salary}", "output_field": "summary",
                  "max_rows": 1})
    before = len(sent)
    raw = ok(client.post("/pipeline-builder/graphs/raw/preview", json={}), "preview on the permissive provider")
    check(sent[before][-1]["content"] == "Describe Ann earning 700001" and raw["rows"][0]["summary"] == "raw Ann",
          "the raw salary goes to it", sent[before:])
    check(runs_for("pipeline raw node llm")[0].policy_decision["sensitive_context"] == "raw", "and the run says raw")
    # ...and still `***` from an uncleared one.
    act_as(uncleared)
    before = len(sent)
    ok(client.post("/pipeline-builder/graphs/raw/preview", json={}), "permissive provider, uncleared caller")
    check(sent[before][-1]["content"] == "Describe Ann earning ***", "an uncleared caller's prompt is masked", sent[before:])

    # --- 4. max_rows bounds the calls ----------------------------------------------------------------
    graph("bounded", {"provider_id": "script", "prompt": "Describe {name} earning {salary}", "output_field": "summary",
                      "max_rows": 2})
    before = len(sent)
    bounded = ok(client.post("/pipeline-builder/graphs/bounded/preview", json={}), "preview with max_rows 2")
    check(len(sent) - before == 2 and len(runs_for("pipeline bounded node llm")) == 2, "two rows, two calls")
    tail = bounded["rows"][2:]
    check(len(bounded["rows"]) == 4 and all(row["summary"] is None and row["summary_error"] is None
                                            and "max_rows (2)" in row["summary_note"] for row in tail),
          "the other rows pass through with a note", tail)
    graph("huge", {"provider_id": "script", "prompt": "{name}", "max_rows": 100000})
    huge = ok(client.post("/pipeline-builder/graphs/huge/preview", json={}), "preview with an oversized max_rows")
    check(next(item for item in huge["lineage"]["steps"] if item["node_id"] == "llm")["llm"]["max_rows"] == 500,
          "max_rows is held to 500")
    node = ok(client.get("/ui-state/pipeline/huge/nodes/llm/details"), "node details")
    errors = node["metadata"]["configuration_validation"]["errors"]
    check(any(error.get("field") == "max_rows" and error.get("code") == "MAXIMUM" for error in errors),
          "and the node's form says the maximum", errors)
    check({"provider_id", "model", "max_rows"} <= {field["name"] for field in node["metadata"]["configuration_schema"]["fields"]},
          "the node's form lists the new fields", node["metadata"]["configuration_schema"])
    by_name = {field["name"]: field for field in node["metadata"]["configuration_schema"]["fields"]}
    check(by_name["provider_id"].get("widget") == "model_provider" and by_name["provider_id"]["type"] == "string",
          "the provider field declares the provider picker and stays a string", by_name["provider_id"])
    check(by_name["model"].get("widget") == "model_name" and by_name["model"].get("provider_field") == "provider_id",
          "the model field declares the model picker and names the provider field it follows", by_name["model"])
    catalog = ok(client.get("/pipeline-builder/node-types"), "node types")["node_types"]
    check(next(item for item in catalog if item["type"] == "llm_assist")["configuration_schema"]
          == node["metadata"]["configuration_schema"], "the palette's schema is the node's")

    # --- 5. refusals before any call -----------------------------------------------------------------
    graph("foreign", {"provider_id": "beta_script", "prompt": "{name}"})
    before = len(sent)
    refused = ok(client.post("/pipeline-builder/graphs/foreign/preview", json={}), "another project's provider", 404)
    check("not found" in str(refused) and len(sent) == before and not runs_for("pipeline foreign node llm"),
          "is refused, and nothing is asked", refused)

    act_as(deployer)
    before = len(sent)
    ok(client.post("/pipeline-builder/graphs/asked/preview", json={}), "a caller without execute cannot preview", 403)
    denied = ok(client.post("/pipeline-builder/graphs/asked/deliver", json={}), "nor deliver a model node", 403)
    check("execute" in str(denied) and len(sent) == before and len(runs_for("pipeline asked node llm")) == 8,
          "refused before any call", denied)

    # --- 6. the view-only canvas asks nothing; a delivery keeps its runs with the delivery -----------
    act_as(viewer)
    before = len(sent)
    ok(client.get("/ui-state/pipeline/asked/canvas"), "canvas as a viewer")
    ok(client.get("/ui-state/pipeline/asked/nodes/llm/details"), "node details as a viewer")
    check(len(sent) == before and len(runs_for("pipeline asked node llm")) == 8, "no model was asked for the views")

    act_as(uncleared)
    before = len(sent)
    upstream = ok(client.post("/pipeline-builder/graphs/asked/nodes/input/preview", json={}), "preview of the input node")
    check(len(sent) == before and len(runs_for("pipeline asked node llm")) == 8 and len(upstream["rows"]) == 4,
          "a preview of a node the model node does not feed asks nothing", upstream)
    delivered = ok(client.post("/pipeline-builder/graphs/asked/deliver", json={}), "deliver with a model")
    check(delivered["records_out"] == 4 and len(runs_for("pipeline asked node llm")) == 12,
          "the delivery's four runs are committed with it", delivered)
    with SessionLocal() as db:
        output = {row["id"]: row for row in db.get(models.DataAsset, "asked_out").records}
    check(output["e1"]["summary"] == "Ann summary" and output["e3"]["summary_error"],
          "the delivered dataset holds the answers and the error column", output)
finally:
    app.dependency_overrides.clear()
    model_recordings.scripted_response = _scripted_response

print(f"Pipeline llm_assist with a model verified: {passed} checks passed.")
