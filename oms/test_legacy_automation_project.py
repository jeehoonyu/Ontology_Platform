"""Legacy automations record their project, and project-scoped reads keep to it (T10).

`automation_definitions` recorded no project, so every reader worked one out from the
resources a row names, row by row, or left the table out of a scoped answer entirely: the
platform summary counted legacy automations only for a caller who holds every project.
Rows now carry `project_id` (migration 0070). The maintenance bootstrap writes its demo
automation into the demo's project and refuses an id another project holds, as its other
upserts already did; validation reads only the project's rows; a scoped summary counts them.

Run from the repository root:  python oms/test_legacy_automation_project.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'legacy_automation_project.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi import HTTPException  # noqa: E402

from app import domain_maintenance, models, runtime  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402,F401  (creates the tables)

passed = 0


def check(condition, label, detail=None):
    global passed
    assert condition, f"{label}: {detail}"
    passed += 1


def automation(automation_id, project_id, object_type_id):
    return models.AutomationDefinition(
        id=automation_id, project_id=project_id, display_name=automation_id, description="",
        trigger={}, condition={"type": "object_count", "object_type_id": object_type_id,
                               "operator": ">=", "threshold": 1},
        effect={}, enabled=True, created_at=1, updated_at=1)


with SessionLocal() as db:
    for type_id, project in (("pump", "plant"), ("ledger", "finance")):
        db.add(models.ObjectType(id=type_id, project_id=project, display_name=type_id,
                                 properties={}, created_at=1, updated_at=1))
    db.add(automation("watch-pumps", "plant", "pump"))
    db.add(automation("watch-ledger", "finance", "ledger"))
    # Recorded in plant, though it names a finance type: the column is what is read.
    db.add(automation("recorded-plant", "plant", "ledger"))
    # Names a type that does not exist, so validation reports it -- in plant, where it is recorded.
    db.add(automation("ghost-watch", "plant", "ghost"))
    db.commit()

    plant = runtime.summarize_platform(db, {"plant"})
    check(plant.get("automations") == 3, "a scoped summary counts the project's legacy automations", plant)
    check(runtime.summarize_platform(db, {"finance"}).get("automations") == 1, "and only its own")
    check(runtime.summarize_platform(db, set()).get("automations") == 0, "none for no project")
    check(runtime.summarize_platform(db, None).get("automations") == 4, "all for every project")

    check(runtime._legacy_automation_project_id(db, db.get(models.AutomationDefinition, "recorded-plant"))
          == "plant", "the recorded project wins over the one its references name")

    def flagged(project):
        report = runtime.validate_ontology_integrity(db, project)
        return {issue.get("resource_id") for issue in report.get("issues", [])
                if issue.get("resource_type") == "automation"}

    check("ghost-watch" in flagged("plant"), "plant's validation reports plant's broken automation",
          flagged("plant"))
    check("ghost-watch" not in flagged("finance"), "finance's does not", flagged("finance"))

    # The bootstrap: its demo automation lives in the default project.
    db.add(automation("maintenance_critical_work_order_monitor", "plant", "pump"))
    db.commit()
    try:
        domain_maintenance._upsert_automation(
            db, id="maintenance_critical_work_order_monitor", display_name="x", description="",
            condition={}, effect={})
        raise AssertionError("the bootstrap rewrote another project's automation")
    except HTTPException as refused:
        check(refused.status_code == 409, "an id plant holds is plant's, not the demo's", refused.status_code)
    db.rollback()
    domain_maintenance._upsert_automation(db, id="demo-monitor", display_name="Demo", description="",
                                          condition={}, effect={})
    db.commit()
    check(db.get(models.AutomationDefinition, "demo-monitor").project_id == "default",
          "the bootstrap records the demo's project")

print(f"Legacy automation project verified: {passed} checks.")
