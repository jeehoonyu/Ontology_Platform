"""An object type's second record of its project is settled (migration 0072, decision D3).

Where the column says "default" and `properties["__manager"]["project_id"]` names a project,
the column takes it and the record goes; where they agree, the record goes; where they name
different projects, both stay, and `report_object_type_project_labels.py` lists the row. The
rest of `__manager` stays.
"""

import json
import os
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine, text

PRIOR = "0071_interface_project"
ROWS = {
    # id: (column, properties)
    "Legacy": ("default", {"tag": {"type": "string"}, "__manager": {"project_id": "plant_b", "primary_key": "tag"}}),
    "Agrees": ("plant_a", {"tag": {"type": "string"}, "__manager": {"project_id": "plant_a"}}),
    "Disagrees": ("plant_a", {"tag": {"type": "string"}, "__manager": {"project_id": "plant_c"}}),
    "Plain": ("plant_a", {"tag": {"type": "string"}}),
    "Blank": ("default", {"tag": {"type": "string"}, "__manager": {"project_id": ""}}),
}

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
    database_url = f"sqlite:///{os.path.join(temporary, 'object-type-label-migration.db')}"
    env = {**os.environ, "DATABASE_URL": database_url, "APP_ENV": "test", "AUTH_MODE": "local"}

    def run(*args):
        completed = subprocess.run([sys.executable, *args], cwd=os.path.dirname(os.path.abspath(__file__)),
                                   env=env, capture_output=True, text=True)
        assert completed.returncode == 0, f"{completed.stdout}\n{completed.stderr}"
        return completed

    run("-m", "alembic", "-c", "alembic.ini", "upgrade", PRIOR)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        for type_id, (column, properties) in ROWS.items():
            connection.execute(text("INSERT INTO object_types (id, project_id, display_name, description, properties, "
                                    "created_at, updated_at) VALUES (:id, :project, :id, '', :properties, 1, 1)"),
                               {"id": type_id, "project": column, "properties": json.dumps(properties)})
        for object_id, type_id, project in (("legacy-1", "Legacy", "default"), ("legacy-2", "Legacy", "plant_x"),
                                            ("plain-1", "Plain", "default")):
            connection.execute(text("INSERT INTO object_instances (id, project_id, object_type_id, properties, lineage, "
                                    "is_active, created_at, updated_at) VALUES (:id, :project, :type, '{}', '{}', 1, 1, 1)"),
                               {"id": object_id, "project": project, "type": type_id})
        connection.execute(text("INSERT INTO object_change_events (id, project_id, object_type_id, object_id, object_version, "
                                "event_type, actor, source_type, source_id, before_state, after_state, changed_fields, evidence, "
                                "valid_from, transaction_time) VALUES ('e1', 'default', 'Legacy', 'legacy-1', 1, 'created', 't', "
                                "'test', 't', '{}', '{}', '[]', '{}', 1, 1)"))
        for link_id, source, target in (("legacy-self", "Legacy", "Legacy"), ("legacy-plain", "Legacy", "Plain")):
            connection.execute(text("INSERT INTO link_types (id, project_id, display_name, source_object_type_id, "
                                    "target_object_type_id, cardinality) VALUES (:id, 'default', :id, :source, :target, 'MANY_TO_MANY')"),
                               {"id": link_id, "source": source, "target": target})
        connection.execute(text("INSERT INTO link_instances (id, project_id, link_type_id, source_object_id, target_object_id, "
                                "properties, created_at) VALUES ('l1', 'default', 'legacy-self', 'legacy-1', 'legacy-1', '{}', 1)"))

    run("-m", "alembic", "-c", "alembic.ini", "upgrade", "0072_object_type_project_label")
    with engine.connect() as connection:
        stored = {row[0]: (row[1], json.loads(row[2])) for row in
                  connection.execute(text("SELECT id, project_id, properties FROM object_types"))}
    assert stored["Legacy"] == ("plant_b", {"tag": {"type": "string"}, "__manager": {"primary_key": "tag"}}), stored["Legacy"]
    assert stored["Agrees"] == ("plant_a", {"tag": {"type": "string"}}), stored["Agrees"]
    assert stored["Disagrees"] == ROWS["Disagrees"], f"a disagreement lost a value: {stored['Disagrees']}"
    assert stored["Plain"] == ROWS["Plain"], stored["Plain"]
    assert stored["Blank"] == ("default", {"tag": {"type": "string"}}), stored["Blank"]
    with engine.connect() as connection:
        objects = dict(connection.execute(text("SELECT id, project_id FROM object_instances")).all())
    assert objects == {"legacy-1": "plant_b", "legacy-2": "plant_x", "plain-1": "default"}, \
        f"a moved type's objects at 'default' move with it, others stay: {objects}"
    with engine.connect() as connection:
        assert connection.execute(text("SELECT project_id FROM object_change_events WHERE id = 'e1'")).scalar() == "plant_b", \
            "the object's history moves with it"
        links = dict(connection.execute(text("SELECT id, project_id FROM link_types")).all())
        assert links == {"legacy-self": "plant_b", "legacy-plain": "default"}, f"only a link type with both ends moved moves: {links}"
        assert connection.execute(text("SELECT project_id FROM link_instances WHERE id = 'l1'")).scalar() == "plant_b", \
            "and its links"

    report = json.loads(run("report_object_type_project_labels.py").stdout)
    assert report == {"disagreeing_object_types": 1,
                      "rows": [{"id": "Disagrees", "column": "plant_a", "second_record": "plant_c"}]}, report

    run("-m", "alembic", "-c", "alembic.ini", "upgrade", "head")  # applied twice, as CI does
    run("-m", "alembic", "-c", "alembic.ini", "downgrade", PRIOR)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT project_id FROM object_types WHERE id = 'Legacy'")).scalar() == "plant_b"
    engine.dispose()

print("Object type project label migration verified: legacy rows moved, agreeing records dropped, a disagreement kept and reported.")
