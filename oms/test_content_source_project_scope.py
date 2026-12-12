"""AIP Assist content sources belong to projects, and only a project's principals reach them.

A content source had no project and no route named a caller. Anyone with `edit` listed every
tenant's registered documentation, read its raw content and chunks, rewrote, re-ingested and
deleted it, changed who it was shown to, and had AIP Assist quote it back through suggest,
retrieve and query-with-sources. A source now carries `project_id`; its visibility, chunks
and ingest logs reach it through the source. A source made before that has none and is
reachable only by a principal who holds every project until it is assigned (migration 0056).

Run from the repository root:  python oms/test_content_source_project_scope.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'content_source_project_scope.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import aip_content_sources, models_action, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(response, label, expected=200):
    global passed
    assert response.status_code == expected, f"{label}: {response.status_code} {response.text[:600]}"
    passed += 1
    return response.json() if response.content else {}


def truth(condition, label, detail=None):
    global passed
    assert condition, f"{label}: {detail}"
    passed += 1


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ORG = "acs-org"
admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["*"])
alpha = production_auth.Principal("alpha-editor", "Alpha", None, ["editor"], ["view", "edit"],
                                  organization_id=ORG, project_ids=["alpha"])
alpha_viewer = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["viewer"], ["view"],
                                         organization_id=ORG, project_ids=["alpha"])
beta = production_auth.Principal("beta-editor", "Beta", None, ["editor"], ["view", "edit"],
                                 organization_id=ORG, project_ids=["beta"])

use(admin)
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Docs Org"}), "organization", 201)
for project in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
          f"project {project}", 201)

ALPHA_DOC = "# Alpha runbook\n\nRestart the alpha pump when pressure drops.\n"
BETA_DOC = "# Beta merger plan\n\nThe pump company acquisition closes in March; pressure on price.\n"

# --- Creating ---------------------------------------------------------------------------------
use(alpha)
made = check(client.post("/aip/assist/sources", json={"id": "alpha-docs", "project_id": "alpha",
                                                      "display_name": "Alpha docs", "content": ALPHA_DOC}),
             "alpha registers documentation in alpha")
truth(made["project_id"] == "alpha" and made["ingestion_status"] == "INGESTED", "the source records its project", made)
check(client.post("/aip/assist/sources", json={"id": "sneak", "project_id": "beta", "display_name": "S"}),
      "alpha cannot register documentation in beta", 403)
use(beta)
check(client.post("/aip/assist/sources", json={"id": "beta-docs", "project_id": "beta",
                                               "display_name": "Beta docs", "content": BETA_DOC}),
      "beta registers its documentation")

with SessionLocal() as db:
    db.add(aip_content_sources.AcsSource(id="legacy-docs", display_name="Legacy docs", source_type="markdown_docs",
                                         ingestion_status="INGESTED", raw_content="# Legacy\n\npump notes\n",
                                         created_at=1, updated_at=1))
    db.commit()

# --- Beta's documentation stays out of alpha's reach --------------------------------------------
use(alpha)
listed = {row["id"] for row in check(client.get("/aip/assist/sources"), "alpha lists sources")}
truth(listed == {"alpha-docs"}, "alpha lists only alpha's source, not beta's or the unassigned one", listed)
suggested = check(client.get("/aip/assist/sources/suggest", params={"prompt": "pump pressure"}), "alpha asks for suggestions")
truth({row["source_id"] for row in suggested["suggestions"]} == {"alpha-docs"},
      "suggestions come only from alpha's sources", suggested)
answer = check(client.post("/aip/assist/query-with-sources", json={"prompt": "pump pressure acquisition"}),
               "alpha asks AIP Assist")
truth("merger" not in str(answer).lower() and "acquisition closes" not in str(answer),
      "AIP Assist does not quote beta's documentation to alpha", answer)
truth({c["source_id"] for c in answer["citations"]} <= {"alpha-docs"}, "every citation is alpha's", answer)
logs = check(client.get("/aip/assist/sources/ingest-logs"), "alpha lists ingest logs")
truth({row["source_id"] for row in logs["logs"]} == {"alpha-docs"}, "alpha sees only alpha's ingest logs", logs)
logs = check(client.get("/aip/assist/sources/ingest-logs", params={"source_id": "beta-docs"}),
             "alpha asks for beta's ingest logs")
truth(logs["count"] == 0, "beta's ingest logs read as empty to alpha", logs)

for method, path, body in (
    ("get", "/aip/assist/sources/beta-docs", None),
    ("get", "/aip/assist/sources/beta-docs/content", None),
    ("get", "/aip/assist/sources/beta-docs/visibility", None),
    ("put", "/aip/assist/sources/beta-docs/visibility", {"scope_type": "always", "resource_ids": []}),
    ("patch", "/aip/assist/sources/beta-docs", {"content": "# Replaced\n\nby alpha\n"}),
    ("post", "/aip/assist/sources/beta-docs/reingest", {}),
    ("post", "/aip/assist/sources/beta-docs/retrieve", {"query": "merger"}),
    ("post", "/aip/assist/sources/beta-docs/project", {"project_id": "alpha"}),
    ("post", "/aip/assist/query-with-sources", {"prompt": "merger", "source_ids": ["beta-docs"]}),
    ("delete", "/aip/assist/sources/beta-docs", None),
):
    call = getattr(client, method)
    response = call(path, json=body) if body is not None else call(path)
    truth(response.status_code == 403 and "Beta merger plan" not in response.text,
          f"alpha is refused {method.upper()} {path}", response.text[:300])
response = client.get("/aip/assist/sources/legacy-docs/content")
truth(response.status_code == 403 and "not assigned to a project" in response.text,
      "an unassigned source is refused to a one-project caller", response.text[:300])

use(beta)
content = check(client.get("/aip/assist/sources/beta-docs/content"), "beta reads its own content")
truth(content["raw_content"] == BETA_DOC, "beta's documentation is untouched by alpha's attempts", content)

# --- Within the project, writing needs edit -----------------------------------------------------
use(alpha_viewer)
for method, path, body in (
    ("patch", "/aip/assist/sources/alpha-docs", {"display_name": "Renamed"}),
    ("put", "/aip/assist/sources/alpha-docs/visibility", {"scope_type": "by_resource", "resource_ids": ["x"]}),
    ("post", "/aip/assist/sources/alpha-docs/reingest", {}),
    ("delete", "/aip/assist/sources/alpha-docs", None),
):
    call = getattr(client, method)
    response = call(path, json=body) if body is not None else call(path)
    truth(response.status_code == 403, f"a viewer cannot {method.upper()} {path}", response.text[:300])
use(alpha)
check(client.patch("/aip/assist/sources/alpha-docs", json={"display_name": "Renamed"}), "alpha's editor renames")

# --- Assigning ----------------------------------------------------------------------------------
check(client.post("/aip/assist/sources/legacy-docs/project", json={"project_id": "alpha"}),
      "a one-project caller cannot claim an unassigned source", 403)
use(admin)
moved = check(client.post("/aip/assist/sources/legacy-docs/project", json={"project_id": "alpha"}),
              "the administrator assigns the unassigned source to alpha")
truth(moved["project_id"] == "alpha", "the source now belongs to alpha", moved)
use(alpha)
check(client.get("/aip/assist/sources/legacy-docs/content"), "alpha now reaches the assigned source")
check(client.delete("/aip/assist/sources/alpha-docs"), "alpha deletes its own source")
logs = check(client.get("/aip/assist/sources/ingest-logs", params={"source_id": "alpha-docs"}),
             "alpha reads its deleted source's log")
truth(logs["logs"][-1]["event_type"] == "deleted", "the deleted source's log stays readable to its project", logs)

with SessionLocal() as db:
    rows = db.query(models_action.AuditLog).filter(models_action.AuditLog.subject_type == "acs_source").all()
    actors = {(row.event_type, row.subject_id): row.actor for row in rows}
    assigned = [row.payload for row in rows if row.event_type == "aip_assist.content_source.project_assigned"]
truth(actors.get(("aip_assist.content_source.created", "alpha-docs")) == "alpha-editor",
      "the registration is audited to the caller", actors)
truth(assigned == [{"from": None, "to": "alpha", "project_id": "alpha"}],
      "the assignment is audited from nothing to alpha", assigned)

app.dependency_overrides.pop(production_auth.current_principal, None)
print(f"Content source project scope verified: {passed} checks passed.")
