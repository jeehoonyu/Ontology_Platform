"""Editing a model provider and choosing a project's agent default (N6 of PLAN_EVALS_ROUND_2026-12-28).

The model providers screen calls two routes that did not exist before:

- `PATCH /models/gateway/providers/{id}` edits a provider (name, URL, secret variable, models, policy,
  configuration, status ACTIVE or DISABLED). The type and project stay; a non-deterministic provider
  keeps needing a URL and a secret variable; configuration keys the list hides are kept, and so is
  `agent_default`, which this route never sets or clears. A disabled provider is refused inference.
- `POST /models/gateway/providers/{id}/agent-default` marks one provider as the project's agent
  default and clears the mark on the project's other providers; `enabled: false` clears it.

Both need `administer` in the provider's project, and both are audited with the caller.

Run:
  python oms/test_model_provider_admin.py
"""
import json
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'provider_admin.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"
os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app import model_gateway, models_action  # noqa: E402

client = TestClient(app)
passed = 0


def ok(response, label, expect=200):
    global passed
    success = response.status_code == expect or (expect == 200 and 200 <= response.status_code < 300)
    assert success, f"{label}: expected {expect}, got {response.status_code} -> {response.text[:800]}"
    passed += 1
    return response.json() if response.content else {}


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {json.dumps(payload, default=str)[:1500] if payload is not None else ''}"
    passed += 1


def stored(provider_id):
    with SessionLocal() as db:
        row = db.get(model_gateway.ModelGatewayProvider, provider_id)
        return dict(row.configuration or {}), row.status


ok(client.post("/tenancy/organizations", json={"id": "pa-org", "display_name": "Provider admin org"}), "organization", 201)
for project in ("alpha", "beta"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "pa-org", "display_name": project}),
       f"project {project}", 201)

ok(client.post("/models/gateway/providers", json={
    "id": "llama", "project_id": "alpha", "display_name": "Local Llama", "provider_type": "openai_compatible",
    "base_url": "http://127.0.0.1:11434/v1", "secret_ref": "OLLAMA_KEY", "allowed_models": ["llama3.1"],
    "configuration": {"external_calls_enabled": True, "default_model": "llama3.1", "max_tokens": 512,
                      "agent_default": True}}), "llama", 201)
ok(client.post("/models/gateway/providers", json={
    "id": "det", "project_id": "alpha", "display_name": "Deterministic", "provider_type": "deterministic"}), "det", 201)
ok(client.post("/models/gateway/providers", json={
    "id": "beta_llm", "project_id": "beta", "display_name": "Beta model", "provider_type": "openai_compatible",
    "base_url": "http://127.0.0.1:11434/v1", "secret_ref": "OLLAMA_KEY",
    "configuration": {"agent_default": True}}), "beta provider", 201)

# --- 1. an edit: name, models and configuration, with hidden keys and agent_default kept -----------
listed = {row["id"]: row for row in ok(client.get("/models/gateway/providers", params={"project_id": "alpha"}), "list")["providers"]}
check("max_tokens" not in listed["llama"]["configuration"], "the list hides a key named like a token", listed["llama"])
edited = ok(client.patch("/models/gateway/providers/llama", json={
    "display_name": "Llama on the laptop", "allowed_models": ["llama3.1", "qwen2.5", " "],
    "configuration": {"external_calls_enabled": False, "default_model": "qwen2.5", "agent_default": False}}), "edit")
check(edited["display_name"] == "Llama on the laptop" and edited["allowed_models"] == ["llama3.1", "qwen2.5"],
      "the name and the models changed, blank model names dropped", edited)
configuration, status = stored("llama")
check(configuration == {"external_calls_enabled": False, "default_model": "qwen2.5", "max_tokens": 512, "agent_default": True},
      "the hidden key and agent_default were kept; the rest replaced", configuration)
check(edited["provider_type"] == "openai_compatible" and edited["project_id"] == "alpha", "type and project unchanged", edited)

# --- 2. an edit that would leave an external provider without its URL or secret is refused ----------
response = client.patch("/models/gateway/providers/llama", json={"secret_ref": ""})
check(response.status_code == 422 and "secret reference" in response.text, "no secret variable: 422", response.text)
response = client.patch("/models/gateway/providers/llama", json={"base_url": None})
check(response.status_code == 422 and "base_url" in response.text, "no URL: 422", response.text)
response = client.patch("/models/gateway/providers/llama", json={"base_url": "ftp://models.example.com"})
check(response.status_code == 422, "a URL the gateway would never call: 422", response.text)
response = client.patch("/models/gateway/providers/llama", json={"status": "PAUSED"})
check(response.status_code == 422, "an unknown status: 422", response.text)
response = client.patch("/models/gateway/providers/nope", json={"display_name": "x"})
check(response.status_code == 404, "an unknown provider: 404", response.text)

# --- 3. disabling: inference is refused, and a disabled provider cannot become the agent default ------
ok(client.patch("/models/gateway/providers/det", json={"status": "DISABLED"}), "disable det")
response = client.post("/models/gateway/infer", json={"project_id": "alpha", "provider_id": "det", "model_name": "any",
                                                      "messages": [{"role": "user", "content": "ping"}]})
check(response.status_code == 403 and "Provider is not active" in response.text, "a disabled provider is refused", response.text)
response = client.post("/models/gateway/providers/det/agent-default", json={"enabled": True})
check(response.status_code == 409 and "enable it first" in response.text, "a disabled provider cannot be the default", response.text)
ok(client.patch("/models/gateway/providers/det", json={"status": "ACTIVE"}), "enable det")
ran = ok(client.post("/models/gateway/infer", json={"project_id": "alpha", "provider_id": "det", "model_name": "any",
                                                  "messages": [{"role": "user", "content": "ping"}]}), "test request")
check(ran["status"] == "SUCCEEDED", "an enabled provider answers again", ran)
runs = ok(client.get("/models/gateway/runs", params={"provider_id": "det", "limit": 10}), "runs")["runs"]
check(sorted(run["status"] for run in runs) == ["DENIED", "SUCCEEDED"] and ran["id"] in {run["id"] for run in runs},
      "the provider's runs hold the refused request and the test request", runs)

# --- 4. the agent default: one per project, the other project's untouched ---------------------------
moved = ok(client.post("/models/gateway/providers/det/agent-default", json={}), "default det")
check(moved["cleared"] == ["llama"] and moved["provider"]["configuration"].get("agent_default") is True
      and moved["calls_out"] is False, "det is the default, llama's mark cleared, and det calls nothing", moved)
check("agent_default" not in stored("llama")[0], "llama no longer carries agent_default", stored("llama"))
check(stored("beta_llm")[0].get("agent_default") is True, "another project's default is untouched", stored("beta_llm"))
cleared = ok(client.post("/models/gateway/providers/det/agent-default", json={"enabled": False}), "clear det")
check(cleared["cleared"] == [] and "agent_default" not in cleared["provider"]["configuration"], "enabled false clears it", cleared)

# --- 5. both need administer in the provider's project, and both are audited -----------------------
ok(client.post("/admin/service-accounts", json={"id": "pa-bot", "display_name": "Bot", "organization_id": "pa-org"}), "bot", 201)
token = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "pa-bot", "scopes": [
    "project:alpha:view", "project:alpha:edit", "project:alpha:execute"]}), "token", 201)["token"]
admin_beta = ok(client.post("/admin/tokens", json={"principal_type": "service_account", "principal_id": "pa-bot", "scopes": [
    "project:beta:view", "project:beta:edit", "project:beta:execute", "project:beta:administer"]}), "beta admin", 201)["token"]
os.environ["AUTH_MODE"] = "oidc"
try:
    for headers, label in (({"Authorization": f"Bearer {token}"}, "an editor of alpha"),
                           ({"Authorization": f"Bearer {admin_beta}"}, "beta's administrator")):
        response = client.patch("/models/gateway/providers/llama", json={"display_name": "taken"}, headers=headers)
        check(response.status_code == 403, f"{label} cannot edit alpha's provider", response.text)
        response = client.post("/models/gateway/providers/llama/agent-default", json={}, headers=headers)
        check(response.status_code == 403, f"{label} cannot set alpha's agent default", response.text)
finally:
    os.environ["AUTH_MODE"] = "local"
check(stored("llama")[0].get("default_model") == "qwen2.5", "the refused edits changed nothing", stored("llama"))
with SessionLocal() as db:
    events = [row.event_type for row in db.query(models_action.AuditLog).filter(
        models_action.AuditLog.subject_type == "model_gateway_provider").all()]
check(events.count("model_gateway.provider.updated") == 3 and events.count("model_gateway.provider.agent_default") == 2,
      "every edit and default change is audited", events)

# --- 6. scripted and replay providers need no URL or secret to be edited, and answer as a model -----
from scripted_model import say, scripted_provider  # noqa: E402

made = scripted_provider(client, "alpha", [say("ok")], provider_id="scr")
check(made["calls_out"] is False and made["answers_as_model"] is True,
      "a scripted provider calls nothing and still answers as a model", made)
renamed = ok(client.patch("/models/gateway/providers/scr", json={"display_name": "Scripted, renamed"}), "rename scripted")
check(renamed["display_name"] == "Scripted, renamed", "a scripted provider is edited without a URL or secret", renamed)
off = ok(client.patch("/models/gateway/providers/scr", json={"status": "DISABLED"}), "disable scripted")
check(off["status"] == "DISABLED" and off["answers_as_model"] is False, "a disabled scripted provider no longer answers", off)
bad = client.patch("/models/gateway/providers/scr", json={"configuration": {"script": "not a list"}})
check(bad.status_code == 422, "an edit is held to the same configuration rules as creation", bad.text)
check(ok(client.get("/models/gateway/providers", params={"project_id": "alpha"}), "list")["providers"][0].get("answers_as_model") is not None,
      "the list carries answers_as_model for the screens")

print(f"model provider admin: {passed} checks passed")
