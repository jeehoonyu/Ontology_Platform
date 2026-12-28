"""Model recordings travel with their project's export, backup snapshot and restore (G4 of
PLAN_EVALS_ROUND_2026-12-28).

`model_recordings` (migration 0078) is project-scoped like the gateway's providers and runs, and
was in none of the snapshot lists: an export left a replay provider with nothing to replay. It
is exported as gateway runs are, as stored, behind the export's own sensitive-value check, and
restores into a clean database.

Run from oms/:  python test_model_recordings_snapshot.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'recordings_source.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app import model_recordings, production_auth, system_hardening  # noqa: E402
from app.database import Base, SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(response, label, expected=200):
    global passed
    assert response.status_code == expected, f"{label}: {response.status_code} {response.text[:1200]}"
    passed += 1
    return response.json() if response.content else {}


def truth(condition, label, detail=None):
    global passed
    assert condition, f"{label}: {detail}"
    passed += 1


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


ORG = "recordings-org"
check(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Recordings Org"}), "organization", 201)
for project_id in ("alpha", "beta"):
    check(client.post("/tenancy/projects", json={"id": project_id, "organization_id": ORG, "display_name": project_id}),
          project_id, 201)
alpha = production_auth.Principal("alpha-admin", "Alpha", None, ["administrator"], ["*"],
                                  organization_id=ORG, project_ids=["alpha"])

REQUEST = {"model": "m", "messages": [{"role": "user", "content": "What is pump P-1's status?"}]}
RESPONSE = {"choices": [{"message": {"role": "assistant", "content": "DEGRADED"}}]}
with SessionLocal() as db:
    for project_id in ("alpha", "beta"):
        db.add(model_recordings.ModelRecording(
            id=f"{project_id}-recording", project_id=project_id, provider_id=f"{project_id}-provider",
            recording_set="smoke", kind="chat", model_name="m",
            request_hash=model_recordings.request_hash("chat", REQUEST),
            request=REQUEST, response=RESPONSE, created_at=1_800_000_000,
        ))
    db.commit()

# Collections and coverage name it, so readiness and validation count it.
with SessionLocal() as db:
    truth("model_recordings" in system_hardening._snapshot_collections(db, "alpha"), "a snapshot collection")
truth("model_recordings" in system_hardening.CORE_TABLES, "a table the schema check expects")
coverage = system_hardening._snapshot_coverage({"model_recordings": []}, count_rows=False)
truth("model_recordings" in str(coverage), "named by the snapshot coverage", coverage)

use(alpha)
snapshot = check(client.get("/project/export"), "alpha export")
rows = snapshot.get("model_recordings")
truth(rows and [row["id"] for row in rows] == ["alpha-recording"], "the export carries alpha's recording only", rows)
truth(rows[0]["request"] == REQUEST and rows[0]["response"] == RESPONSE and rows[0]["recording_set"] == "smoke"
      and rows[0]["request_hash"] == model_recordings.request_hash("chat", REQUEST),
      "as stored, as gateway runs are", rows[0])
truth("beta-recording" not in str(snapshot), "nothing of beta's", None)
truth(snapshot["integrity"]["counts"]["model_recordings"] == 1, "counted in the integrity block", snapshot["integrity"])
valid = check(client.post("/project/import/validate", json={"snapshot": snapshot}), "validate alpha restore")
truth(valid["status"] != "INVALID", "the snapshot validates", valid)

# The whole-platform backup carries both projects' recordings.
with SessionLocal() as db:
    backup = system_hardening._snapshot(db)
truth({row["id"] for row in backup["model_recordings"]} == {"alpha-recording", "beta-recording"},
      "the platform snapshot carries every project's recordings", backup.get("model_recordings"))

# Restore into a clean database.
restore_engine = create_engine(f"sqlite:///{os.path.join(tmpdir.name, 'recordings_restore.db')}")
Base.metadata.create_all(bind=restore_engine)
restore_admin = production_auth.Principal("restore-admin", "Restore", None, ["administrator"], ["*"],
                                          organization_id=ORG, project_ids=["*"])
with Session(restore_engine) as db:
    result = system_hardening.import_project(system_hardening.ProjectImportRequest(snapshot=snapshot),
                                             db=db, principal=restore_admin)
    truth(result["status"] == "IMPORTED", "imported", result)
    restored = db.get(model_recordings.ModelRecording, "alpha-recording")
    truth(restored is not None and restored.project_id == "alpha" and restored.request == REQUEST
          and restored.response == RESPONSE and restored.recording_set == "smoke",
          "the recording is restored as exported", restored and restored.__dict__)
    truth(db.get(model_recordings.ModelRecording, "beta-recording") is None, "beta's is not there")
    # A replay in the restored project finds it by its hash.
    found = db.query(model_recordings.ModelRecording).filter(
        model_recordings.ModelRecording.project_id == "alpha",
        model_recordings.ModelRecording.recording_set == "smoke",
        model_recordings.ModelRecording.request_hash == model_recordings.request_hash("chat", REQUEST),
    ).count()
    truth(found == 1, "replayable after the restore", found)
    # Importing it again merges rather than duplicating.
    again = system_hardening.import_project(system_hardening.ProjectImportRequest(snapshot=snapshot),
                                            db=db, principal=restore_admin)
    truth(again["status"] == "IMPORTED" and db.query(model_recordings.ModelRecording).count() == 1,
          "a second import keeps one row", again)
restore_engine.dispose()

# A snapshot whose recording claims another project is refused.
tampered = {key: value for key, value in snapshot.items() if key != "integrity"}
tampered["model_recordings"] = [{**rows[0], "id": "smuggled", "project_id": "beta"}]
tampered = system_hardening._finalize_snapshot(tampered)
invalid = check(client.post("/project/import/validate", json={"snapshot": tampered}), "validate a tampered snapshot")
truth(invalid["status"] == "INVALID" and any("smuggled" in error for error in invalid["errors"]),
      "a recording of another project is refused", invalid)

app.dependency_overrides.clear()
print(f"test_model_recordings_snapshot: {passed} assertions passed")
