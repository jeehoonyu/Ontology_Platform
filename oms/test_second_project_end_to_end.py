"""A second project joins from a model file and its data, end to end (I10-I13).

GOAL_ONTOLOGY_INTERCHANGE_2026-12-22, round 7. A model someone else wrote, in OWL 2 +
SHACL Turtle, goes all the way to linked objects that pass the health run, in two
projects at once:

  import the model -> publish -> install under a namespace -> convert the file's
  individuals to records and link rows -> import job -> promote to a dataset ->
  pipeline `map_to_ontology` and `link_objects` -> objects and links -> health run
  with no error, `/ontology/validate` with no issue.

What each condition guards:

  I10  A class with no declared key gets `id`, the individual's local name, as its key,
       and the health run finds the key an install writes into `__manager`.
  I11  References between individuals come back as link rows keyed by the installed
       link type, inverse properties with their ends swapped, subclasses included.
  I12  A second project loading the same individuals prefixes their ids; without the
       prefix the run fails with an error that says what to do.
  I13  `/ontology/validate` accepts every operation the pipeline executor runs.
  I14  An upgrade that would make stored objects fail their type's new rules is refused
       unless allowed, and a preview shows which objects, which dropped properties still
       hold values, and which resources the new version leaves in place.
  I15  A JSON Schema project brings its JSON data the same way: nested objects become
       records and link rows, a type with no key gets a stable id per object.
  I16  An installed type's live schema is the installed version's, whether or not the
       version carries a profile, and a rollback restores the earlier one.
  I18  An upgrade that would make stored links break a link type's new cardinality or end
       types is refused the same way, and the preview counts them.
  I19  `ontology_cli.py load-records` does steps 8 and 9 for every file the converters
       wrote, and loading twice creates nothing twice.
  I20  An imported type gets a title key (a name-like property, else its key), install
       writes it, and a title key naming no property fails validation.
  I21  Objects `load-records` writes hold only the properties their type declares.

  python oms/test_second_project_end_to_end.py
"""
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'second_project.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import models, ontology_interchange as oi, production_auth, runtime, tenancy  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:1500]}")
    return response.json() if response.content else {}


MODEL = r'''
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix lg: <https://example.org/logistics#> .

lg:Warehouse a owl:Class ; rdfs:label "Warehouse" ; rdfs:comment "A site that stores goods" .
lg:Shipment a owl:Class ; rdfs:label "Shipment" .
lg:code a owl:DatatypeProperty ; rdfs:domain lg:Warehouse ; rdfs:range xsd:string .
lg:city a owl:DatatypeProperty ; rdfs:domain lg:Warehouse ; rdfs:range xsd:string .
lg:weightKg a owl:DatatypeProperty ; rdfs:domain lg:Shipment ; rdfs:range xsd:decimal .
lg:shippedOn a owl:DatatypeProperty ; rdfs:domain lg:Shipment ; rdfs:range xsd:date .
lg:storedAt a owl:ObjectProperty ; rdfs:domain lg:Shipment ; rdfs:range lg:Warehouse .
lg:WarehouseShape a sh:NodeShape ; sh:targetClass lg:Warehouse ;
  sh:property [ sh:path lg:code ; sh:minCount 1 ; sh:pattern "^[A-Z]{3}$" ] .
lg:ShipmentShape a sh:NodeShape ; sh:targetClass lg:Shipment ;
  sh:property [ sh:path lg:weightKg ; sh:minInclusive 0 ] .
'''
DATA = MODEL + r'''
lg:yvr a lg:Warehouse ; lg:code "YVR" ; lg:city "Vancouver" .
lg:icn a lg:Warehouse ; lg:code "ICN" ; lg:city "Incheon" .
lg:s1 a lg:Shipment ; lg:weightKg 12.5 ; lg:shippedOn "2026-12-01"^^xsd:date ; lg:storedAt lg:yvr .
lg:s2 a lg:Shipment ; lg:weightKg 3 ; lg:shippedOn "2026-12-02"^^xsd:date ; lg:storedAt lg:icn .
'''

# --- 1. The converter, without HTTP -----------------------------------------------------------

model_import = oi.triples_to_manifest(oi.parse(MODEL, "turtle"), package_id="logistics")
types = {row["id"]: row for row in model_import.manifest["object_types"]}
check(types["Warehouse"]["primary_key"] == "id" and types["Shipment"]["primary_key"] == "id",
      "I10: a class with no declared key gets `id` as its key", {name: row["primary_key"] for name, row in types.items()})
check(types["Warehouse"]["properties"]["id"] == {"type": "string", "base_type": "string", "required": True},
      "the added key is a required string", types["Warehouse"]["properties"]["id"])
check(sum(1 for note in model_import.report["notes"] if note["code"] == "KEY_ADDED") == 2, "and the report says so", model_import.report["notes"])
own_id = oi.triples_to_manifest(oi.parse(MODEL.replace("lg:code a owl", "lg:id a owl:DatatypeProperty ; rdfs:domain lg:Warehouse ; rdfs:range xsd:string .\nlg:code a owl"), "turtle"),
                                package_id="logistics")
own_types = {row["id"]: row for row in own_id.manifest["object_types"]}
# Since I62 the class's own `id`, which is not its key, is `id_2` (the records reader's name for
# its values), and `id` is the key the local name fills, as for any class with no key.
check(own_types["Warehouse"]["primary_key"] == "id" and "id_2" in own_types["Warehouse"]["properties"]
      and any(note["code"] == "PROPERTY_RENAMED" for note in own_id.report["notes"]),
      "a class that already has a property `id` gets the key all the same, its own `id` renamed and reported", own_id.report["notes"])

converted = oi.triples_to_records(oi.parse(DATA, "turtle"))
check(converted["links"] == {"storedAt": [{"source_id": "s1", "target_id": "yvr"}, {"source_id": "s2", "target_id": "icn"}]},
      "I11: references between individuals become link rows keyed by the link type", converted["links"])
check(converted["link_counts"] == {"storedAt": 2} and converted["notes"] == [], "counted, with nothing to report", converted)
check(converted["records"]["Shipment"][0]["storedAt"] == "yvr", "the record keeps the reference as a value too")

INVERSE = r'''
@prefix owl: <http://www.w3.org/2002/07/owl#> . @prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix ex: <https://example.org/fund#> .
ex:Fund a owl:Class . ex:Asset a owl:Class . ex:Bond a owl:Class ; rdfs:subClassOf ex:Asset .
ex:holds a owl:ObjectProperty ; rdfs:domain ex:Fund ; rdfs:range ex:Asset .
ex:heldBy a owl:ObjectProperty ; owl:inverseOf ex:holds ; rdfs:domain ex:Asset ; rdfs:range ex:Fund .
ex:f1 a ex:Fund ; ex:holds ex:a1 .
ex:a1 a ex:Asset .
ex:b1 a ex:Bond ; ex:heldBy ex:f1 .
'''
inverse = oi.triples_to_records(oi.parse(INVERSE, "turtle"))
# The schema import makes one link type of the inverse pair, `heldBy` (Asset -> Fund); `f1 holds
# a1` is the same fact read the other way.
check(inverse["links"] == {"heldBy": [{"source_id": "a1", "target_id": "f1"}, {"source_id": "b1", "target_id": "f1"}]},
      "an inverse property lands on the link type with its ends swapped, and a subclass individual takes its superclass's link",
      inverse["links"])

prefixed = oi.triples_to_records(oi.parse(DATA, "turtle"), id_prefix="depot2:")
check([row["id"] for row in prefixed["records"]["Warehouse"]] == ["depot2:icn", "depot2:yvr"]
      and prefixed["records"]["Shipment"][0]["storedAt"] == "depot2:yvr"
      and prefixed["links"]["storedAt"][0] == {"source_id": "depot2:s1", "target_id": "depot2:yvr"},
      "I12: id_prefix applies to ids, references and link rows alike", prefixed)
check(prefixed["records"]["Warehouse"][0]["_iri"] == "https://example.org/logistics#icn", "the IRI stays as it was")
try:
    oi.triples_to_records(oi.parse(DATA, "turtle"), id_prefix="bad prefix/")
    check(False, "a prefix with a space or slash is refused")
except oi.InterchangeError:
    check(True, "a prefix with a space or slash is refused")

COLLIDE = r'''
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix a: <https://a.example/> . @prefix b: <https://b.example/> . @prefix t: <https://t.example/> .
t:Item a owl:Class .
a:one a t:Item . b:one a t:Item .
'''
collide = oi.triples_to_records(oi.parse(COLLIDE, "turtle"))
check(sorted(row["id"] for row in collide["records"]["Item"]) == ["one", "one_2"]
      and [note["code"] for note in collide["notes"]] == ["ID_COLLISION"],
      "two IRIs with the same local name get distinct ids, and the report says so", collide)

NO_MODEL = r'''
@prefix ex: <https://example.org/x#> .
ex:p1 a ex:Person ; ex:knows ex:p2 .
ex:p2 a ex:Person .
'''
no_model = oi.triples_to_records(oi.parse(NO_MODEL, "turtle"))
check(no_model["links"] == {} and [note["code"] for note in no_model["notes"]] == ["LINK_NOT_IN_MODEL"]
      and no_model["records"]["Person"][0]["knows"] == "p2",
      "a reference the file's model has no link type for stays a value, and the report says so", no_model)

# --- 2. Over HTTP, into two projects ----------------------------------------------------------

client = TestClient(app)
ok(client.post("/tenancy/organizations", json={"id": "acme", "display_name": "Acme"}), "create organization", 201)
for project in ("models", "depot", "depot2"):
    ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "acme", "display_name": project.title()}),
       "create project", 201)
with SessionLocal() as db:
    for project in ("models", "depot", "depot2"):
        db.add(tenancy.ProjectMembership(id=f"m_{project}", project_id=project, principal_id="dana", role="administrator",
                                         permissions=[], created_at=1, updated_at=1))
    db.commit()
dana = production_auth.Principal("dana", "Dana", "dana@example.test", ["administrator"],
                                 ["view", "edit", "execute", "publish", "deploy", "export", "restore", "administer"],
                                 organization_id="acme", project_ids=[])
app.dependency_overrides[production_auth.current_principal] = lambda: dana

ok(client.post("/ontology-packages", json={"id": "logistics", "organization_id": "acme", "owning_project_id": "models",
                                           "display_name": "Logistics"}), "create package", 201)
version = ok(client.post("/ontology-packages/logistics/versions/import-rdf",
                         json={"version": "1.0.0", "format": "turtle", "content": MODEL}), "import the model", 201)
check(version["validation"]["status"] == "PASS", "the imported model validates", version["validation"])
ok(client.post("/ontology-packages/logistics/versions/1.0.0/publish", json={"expected_checksum": version["checksum"]}), "publish it")


def load(project, namespace, id_prefix):
    """Install the model, then bring the file's data in the way any dataset comes in."""
    ok(client.post("/ontology-packages/logistics/versions/1.0.0/install",
                   json={"target_project_id": project, "namespace": namespace, "expected_checksum": version["checksum"]}),
       f"install into {project}", 201)
    rows = ok(client.post("/ontology-packages/rdf/records", json={"format": "turtle", "content": DATA, "id_prefix": id_prefix}),
              "convert the data")
    loads = [(f"{project}_{name}", records, {"operation": "map_to_ontology", "object_type_id": f"{namespace}__{name}",
                                             "object_id_field": "id"})
             for name, records in sorted(rows["records"].items())]
    loads += [(f"{project}_{name}_links", records, {"operation": "link_objects", "link_type_id": f"{namespace}__{name}",
                                                    "source_object_id_field": "source_id", "target_object_id_field": "target_id"})
              for name, records in sorted(rows["links"].items())]
    runs = {}
    for dataset_id, records, step in loads:
        job = ok(client.post("/imports/json", json={"project_id": project, "display_name": dataset_id, "records": records}),
                 f"import job {dataset_id}", 201)
        ok(client.post(f"/imports/jobs/{job['id']}/promote-to-dataset", json={"dataset_id": dataset_id}), f"promote {dataset_id}")
        ok(client.post("/pipelines", json={"id": f"pl_{dataset_id}", "project_id": project, "display_name": dataset_id,
                                           "input_asset_id": dataset_id, "steps": [step]}), f"pipeline {dataset_id}")
        runs[dataset_id] = ok(client.post(f"/pipelines/pl_{dataset_id}/run"), f"run {dataset_id}")
    return runs


runs = load("depot", "lg", "")
check(all(run["status"] == "SUCCESS" for run in runs.values()), "every load into the first project succeeds",
      {name: run.get("error") for name, run in runs.items()})
check(runs["depot_storedAt_links"]["metrics"]["materialized_links"] == 2, "and makes both links", runs["depot_storedAt_links"]["metrics"])
with SessionLocal() as db:
    yvr = db.get(models.ObjectInstance, "yvr")
    check(yvr is not None and yvr.object_type_id == "lg__Warehouse" and yvr.project_id == "depot"
          and yvr.properties["code"] == "YVR" and yvr.properties["id"] == "yvr",
          "objects land in the installed type, with their key", yvr and yvr.properties)
    check(yvr.source_asset_id == "depot_Warehouse", "with the dataset they came from as lineage")

health = ok(client.post("/ontology/health/run", json={"project_id": "depot"}), "health run")
errors = [(finding["code"], finding["resource_id"]) for finding in health["findings"] if finding["severity"] == "ERROR"]
check(errors == [], "I10: the health run finds no error: the key an install wrote is found", errors)
check(not [finding for finding in health["findings"] if finding["code"] == "MISSING_TITLE_KEY"],
      "I20: and every installed type has a title key", [finding["resource_id"] for finding in health["findings"]])
check(health["metrics"]["objects"] == 4 and health["metrics"]["links"] == 2 and health["metrics"]["type_conformance"] == 1.0,
      "every value conforms", health["metrics"])
validation = ok(client.get("/ontology/validate?project_id=depot"), "validate the project")
check(validation["status"] == "PASS" and validation["issues"] == [], "the integrity check passes", validation["issues"])

# The same individuals, unprefixed, cannot become a second project's objects: ids are global.
ok(client.post("/ontology-packages/logistics/versions/1.0.0/install",
               json={"target_project_id": "depot2", "namespace": "lg2", "expected_checksum": version["checksum"]}),
   "install into a second project", 201)
plain = ok(client.post("/ontology-packages/rdf/records", json={"format": "turtle", "content": DATA}), "convert without a prefix")
job = ok(client.post("/imports/json", json={"project_id": "depot2", "display_name": "plain", "records": plain["records"]["Warehouse"]}),
         "import job without a prefix", 201)
ok(client.post(f"/imports/jobs/{job['id']}/promote-to-dataset", json={"dataset_id": "depot2_plain"}), "promote")
ok(client.post("/pipelines", json={"id": "pl_depot2_plain", "project_id": "depot2", "display_name": "plain", "input_asset_id": "depot2_plain",
                                   "steps": [{"operation": "map_to_ontology", "object_type_id": "lg2__Warehouse", "object_id_field": "id"}]}),
   "pipeline without a prefix")
clash = ok(client.post("/pipelines/pl_depot2_plain/run"), "run without a prefix")
check(clash["status"] == "FAILED" and "belongs to another project" in clash["error"] and "id_prefix" in clash["error"],
      "I12: fails, and the error says to prefix the ids", clash.get("error"))

runs = load("depot2", "lg2", "depot2:")
check(all(run["status"] == "SUCCESS" for run in runs.values()), "with a prefix, every load into the second project succeeds",
      {name: run.get("error") for name, run in runs.items()})
with SessionLocal() as db:
    second = db.get(models.ObjectInstance, "depot2:yvr")
    check(second is not None and second.project_id == "depot2" and second.object_type_id == "lg2__Warehouse",
          "the second project has its own objects", second and second.project_id)
    check(db.get(models.ObjectInstance, "yvr").project_id == "depot", "and the first project's are untouched")
    check(db.query(models.LinkInstance).filter(models.LinkInstance.project_id == "depot2").count() == 2, "and its own links")
health = ok(client.post("/ontology/health/run", json={"project_id": "depot2"}), "health run, second project")
check([finding for finding in health["findings"] if finding["severity"] == "ERROR"] == [], "with no error", health["findings"])
check(health["metrics"]["objects"] == 4, "counting only its own objects", health["metrics"])

ok(client.post("/ontology-packages/rdf/records", json={"format": "turtle", "content": DATA, "id_prefix": "no spaces"}),
   "a bad prefix is refused over HTTP", 422)

# --- 3. The integrity check and the executor agree on operations (I13) -------------------------

ok(client.post("/pipelines", json={"id": "pl_shape", "project_id": "depot", "display_name": "shape", "input_asset_id": "depot_Warehouse",
                                   "steps": [{"operation": "namespace_id", "prefix": "wh"}, {"operation": "rename", "mapping": {"city": "town"}},
                                             {"operation": "sort", "field": "code"}, {"operation": "limit", "count": 1},
                                             {"operation": "dedupe", "keys": ["code"]}]}), "a pipeline of shaping steps")
check(ok(client.post("/pipelines/pl_shape/run"), "it runs")["status"] == "SUCCESS", "it runs")
validation = ok(client.get("/ontology/validate?project_id=depot"), "validate again")
check(not [issue for issue in validation["issues"] if issue["code"] == "pipeline_unknown_operation"],
      "I13: no step the executor runs is reported as unsupported", validation["issues"])
check(runtime.PIPELINE_OPERATIONS >= {"join", "union", "cast", "aggregate", "group_by", "namespace_id", "rename", "sort", "limit"},
      "the shared list holds the shaping operations")
ok(client.post("/pipelines", json={"id": "pl_bad", "project_id": "depot", "display_name": "bad", "input_asset_id": "depot_Warehouse",
                                   "steps": [{"operation": "teleport"}]}), "a pipeline with a step no one runs")
validation = ok(client.get("/ontology/validate?project_id=depot"), "validate once more")
check([issue["code"] for issue in validation["issues"]] == ["pipeline_unknown_operation"], "is still reported", validation["issues"])

# --- 4. Upgrading a package over stored objects (I14) ------------------------------------------

def publish(version_id, content, allow_breaking=False):
    imported = ok(client.post("/ontology-packages/logistics/versions/import-rdf",
                              json={"version": version_id, "format": "turtle", "content": content}), f"import {version_id}", 201)
    if allow_breaking:
        # 1.x to 1.y with a breaking change is refused unless the publisher says so (I23).
        refused = ok(client.post(f"/ontology-packages/logistics/versions/{version_id}/publish",
                                 json={"expected_checksum": imported["checksum"]}), f"publish {version_id} as it is", 409)
        check(refused["detail"]["breaking_changes"], "is refused, naming the breaking changes", refused["detail"])
    ok(client.post(f"/ontology-packages/logistics/versions/{version_id}/publish",
                   json={"expected_checksum": imported["checksum"], "allow_breaking": allow_breaking}), f"publish {version_id}")
    return imported


ADDITIVE = MODEL + "lg:openedOn a owl:DatatypeProperty ; rdfs:domain lg:Warehouse ; rdfs:range xsd:date .\n"
publish("1.1.0", ADDITIVE)
upgrade = ok(client.post("/ontology-packages/logistics/versions/1.1.0/install", json={"target_project_id": "depot", "namespace": "lg"}),
             "an additive upgrade installs", 201)
check(upgrade["impact"]["objects_checked"] == 4 and upgrade["impact"]["newly_invalid_objects"] == 0,
      "I14: it checks every stored object and breaks none", upgrade["impact"])

BREAKING = (MODEL.replace("lg:city a owl:DatatypeProperty ; rdfs:domain lg:Warehouse ; rdfs:range xsd:string .\n", "")
            .replace("lg:storedAt a owl:ObjectProperty ; rdfs:domain lg:Shipment ; rdfs:range lg:Warehouse .\n", "")
            .replace('sh:property [ sh:path lg:code ; sh:minCount 1 ; sh:pattern "^[A-Z]{3}$" ] .',
                     'sh:property [ sh:path lg:code ; sh:minCount 1 ; sh:pattern "^[A-Z]{3}$" ] ;\n'
                     '  sh:property [ sh:path lg:capacity ; sh:minCount 1 ; sh:datatype xsd:integer ] .'))
check("lg:city" not in BREAKING and "lg:storedAt" not in BREAKING and "lg:capacity" in BREAKING, "the breaking model is what it says")
publish("2.0.0", BREAKING)
preview = ok(client.post("/ontology-packages/logistics/versions/2.0.0/install/preview",
                         json={"target_project_id": "depot", "namespace": "lg"}), "preview the breaking upgrade")
impact = preview["impact"]
check(preview["dry_run"] is True and preview["would_be_refused"] is True and preview["previous_version"] == "1.1.0",
      "the preview says the install would be refused", preview)
check(impact["newly_invalid_objects"] == 2 and impact["by_type"]["lg__Warehouse"]["newly_invalid"] == 2
      and "Missing required property 'capacity'" in impact["by_type"]["lg__Warehouse"]["examples"][0]["errors"],
      "both warehouses would miss the new required property", impact)
check(impact["by_type"]["lg__Warehouse"]["dropped_properties_with_values"] == {"city": 2},
      "and their city values would no longer be declared", impact["by_type"]["lg__Warehouse"])
check({"resource_type": "link_type", "resource_id": "lg__storedAt"} in impact["resources_left_in_place"],
      "the link type the new version drops is named as left in place", impact["resources_left_in_place"])
with SessionLocal() as db:
    warehouse = db.get(models.ObjectType, "lg__Warehouse")
    check("city" in warehouse.properties and "capacity" not in warehouse.properties, "the preview wrote nothing")
refused = ok(client.post("/ontology-packages/logistics/versions/2.0.0/install", json={"target_project_id": "depot", "namespace": "lg"}),
             "the breaking upgrade is refused", 409)
check(refused["detail"]["impact"]["newly_invalid_objects"] == 2 and "allow_invalid_objects" in refused["detail"]["message"],
      "with the impact, and the way to go ahead anyway", refused["detail"])
installations = ok(client.get("/ontology-package-installations?project_id=depot"), "list installations")
check([row["version"] for row in installations if row["status"] == "ACTIVE" and row["namespace"] == "lg"] == ["1.1.0"],
      "the refused install left 1.1.0 active", installations)
forced = ok(client.post("/ontology-packages/logistics/versions/2.0.0/install",
                        json={"target_project_id": "depot", "namespace": "lg", "allow_invalid_objects": True}),
            "with allow_invalid_objects it installs", 201)
check(forced["impact"]["newly_invalid_objects"] == 2, "and still reports what it broke", forced["impact"])
again = ok(client.post("/ontology-packages/logistics/versions/2.0.0/install/preview",
                       json={"target_project_id": "depot", "namespace": "lg"}), "preview the same version again")
check(again["impact"]["newly_invalid_objects"] == 0 and again["impact"]["already_invalid_objects"] == 2
      and again["would_be_refused"] is False,
      "objects that were already failing are not blamed on a reinstall", again["impact"])

# --- 5. A Python project: JSON Schema and JSON data (I15) --------------------------------------

SIGNAL = {
    "title": "Signal", "type": "object", "description": "A buy or sell call",
    "properties": {"id": {"type": "string"}, "action": {"$ref": "#/$defs/Action"},
                   "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                   "ticker": {"$ref": "#/$defs/Ticker"}, "sources": {"type": "array", "items": {"$ref": "#/$defs/Source"}}},
    "required": ["id", "action", "ticker"],
    "$defs": {"Action": {"enum": ["BUY", "SELL"], "type": "string"},
              "Ticker": {"type": "object", "properties": {"symbol": {"type": "string", "pattern": "^[A-Z]+$"}, "exchange": {"type": "string"}},
                         "required": ["symbol"]},
              "Source": {"type": "object", "properties": {"url": {"type": "string"}, "weight": {"type": "number"}}}},
}
SIGNALS = [  # what `[signal.model_dump() for signal in signals]` writes
    {"id": "s1", "action": "BUY", "confidence": 0.7, "ticker": {"symbol": "AAPL", "exchange": "NASDAQ"},
     "sources": [{"url": "https://example.org/a", "weight": 1}, {"url": "https://example.org/b"}]},
    {"id": "s2", "action": "SELL", "ticker": {"symbol": "AAPL", "exchange": "NASDAQ"}, "sources": [{"url": "https://example.org/a", "weight": 1}]},
    {"id": "s3", "action": "BUY", "ticker": {"symbol": "MSFT", "exchange": "NASDAQ"}, "note": "not in the schema"},
]

schema_import = oi.jsonschema_to_manifest(SIGNAL, package_id="signals")
keys = {row["id"]: row["primary_key"] for row in schema_import.manifest["object_types"]}
check(keys == {"Signal": "id", "Ticker": "symbol", "Source": "id"}, "I15: a key is guessed where the schema has one and added where not", keys)
check(any(note["code"] == "KEY_ADDED" and note["subject"] == "Source" for note in schema_import.report["notes"]), "the added key is reported")
rows = oi.jsonschema_instances_to_records(SIGNAL, SIGNALS, id_prefix="tr:")
check(rows["counts"] == {"Ticker": 2, "Source": 2, "Signal": 3}, "a nested object becomes a record of its own type, once", rows["counts"])
check(rows["link_counts"] == {"ticker": 3, "sources": 3}, "and a link row per reference", rows["link_counts"])
apple = next(row for row in rows["records"]["Ticker"] if row["symbol"] == "AAPL")
check(apple["_object_id"] == "tr:AAPL" and apple["exchange"] == "NASDAQ", "a record's object id is its key, prefixed", apple)
source_ids = sorted(row["_object_id"] for row in rows["records"]["Source"])
check(all(row["id"] == row["_object_id"] for row in rows["records"]["Source"]) and source_ids[0].startswith("tr:Source-"),
      "an object with no key gets a stable id from its content, also in its added `id`", source_ids)
check(oi.jsonschema_instances_to_records(SIGNAL, SIGNALS, id_prefix="tr:")["records"]["Source"] == rows["records"]["Source"],
      "the same data gives the same ids")
check({note["code"] for note in rows["notes"]} == {"UNKNOWN_FIELD", "GENERATED_IDS"}, "an undeclared field is reported, not stored", rows["notes"])
by_type = oi.jsonschema_instances_to_records(SIGNAL, {"Ticker": [{"symbol": "NVDA"}]})
check(by_type["records"] == {"Ticker": [{"_object_id": "NVDA", "symbol": "NVDA"}]}, "instances can be given per type", by_type)
by_key = oi.jsonschema_instances_to_records(SIGNAL, [{"id": "s9", "action": "BUY", "ticker": "NVDA"}])
check(by_key["links"] == {"ticker": [{"source_id": "s9", "target_id": "NVDA"}]} and "Ticker" not in by_key["records"]
      and any(note["code"] == "LINK_BY_KEY" for note in by_key["notes"]),
      "a key in place of a nested object becomes a link row alone, and the report says its target must exist", by_key)
for bad, label in ((42, "a bare number"), ({"Nope": []}, "an unknown type"), ({"Ticker": {"symbol": "X"}}, "a type whose instances are not a list")):
    try:
        oi.jsonschema_instances_to_records(SIGNAL, bad)
        check(False, f"{label} is refused")
    except oi.InterchangeError:
        check(True, f"{label} is refused")

ok(client.post("/tenancy/projects", json={"id": "trading", "organization_id": "acme", "display_name": "Trading"}), "create project", 201)
# The creator is the new project's administrator.
ok(client.post("/ontology-packages", json={"id": "signals", "organization_id": "acme", "owning_project_id": "models",
                                           "display_name": "Signals"}), "create package", 201)
import json as _json  # noqa: E402
signals = ok(client.post("/ontology-packages/signals/versions/import-rdf",
                         json={"version": "1.0.0", "format": "jsonschema", "content": _json.dumps(SIGNAL)}), "import the JSON Schema", 201)
ok(client.post("/ontology-packages/signals/versions/1.0.0/publish", json={"expected_checksum": signals["checksum"]}), "publish it")
ok(client.post("/ontology-packages/signals/versions/1.0.0/install",
               json={"target_project_id": "trading", "namespace": "sig", "expected_checksum": signals["checksum"]}), "install it", 201)
converted = ok(client.post("/ontology-packages/json/records", json={"schema": SIGNAL, "instances": SIGNALS, "id_prefix": "tr:"}),
               "convert the JSON data")
check(converted == rows, "the route gives what the converter gives")
loads = [(f"trading_{name}", records, {"operation": "map_to_ontology", "object_type_id": f"sig__{name}", "object_id_field": "_object_id"})
         for name, records in sorted(converted["records"].items())]
loads += [(f"trading_{name}_links", records, {"operation": "link_objects", "link_type_id": f"sig__{name}",
                                              "source_object_id_field": "source_id", "target_object_id_field": "target_id"})
          for name, records in sorted(converted["links"].items())]
for dataset_id, records, step in loads:
    job = ok(client.post("/imports/json", json={"project_id": "trading", "display_name": dataset_id, "records": records}), f"job {dataset_id}", 201)
    ok(client.post(f"/imports/jobs/{job['id']}/promote-to-dataset", json={"dataset_id": dataset_id}), f"promote {dataset_id}")
    ok(client.post("/pipelines", json={"id": f"pl_{dataset_id}", "project_id": "trading", "display_name": dataset_id,
                                       "input_asset_id": dataset_id, "steps": [step]}), f"pipeline {dataset_id}")
    run = ok(client.post(f"/pipelines/pl_{dataset_id}/run"), f"run {dataset_id}")
    check(run["status"] == "SUCCESS", f"{dataset_id} loads", run.get("error"))
with SessionLocal() as db:
    check(db.query(models.ObjectInstance).filter(models.ObjectInstance.project_id == "trading").count() == 7, "seven objects")
    check(db.query(models.LinkInstance).filter(models.LinkInstance.project_id == "trading").count() == 6, "and six links")
    check(db.get(models.ObjectInstance, "tr:AAPL").object_type_id == "sig__Ticker", "a ticker lands in the installed type")
health = ok(client.post("/ontology/health/run", json={"project_id": "trading"}), "health run, JSON project")
check([finding for finding in health["findings"] if finding["severity"] == "ERROR"] == [], "with no error", health["findings"])
ok(client.post("/ontology-packages/json/records", json={"schema": SIGNAL, "instances": 42}), "bad instances are refused over HTTP", 422)

# --- 6. An installed type's live schema is the installed version's (I16) -----------------------

from app import object_writes, ontology_core  # noqa: E402

with SessionLocal() as db:
    db.add(models.ObjectType(id="stock", project_id="models", display_name="Stock", description="A listed share",
                             properties={"symbol": {"type": "string", "required": True}}, created_at=1, updated_at=1))
    db.add(ontology_core.ObjectTypeProfile(object_type_id="stock", api_name="Stock", primary_key="symbol", title_key="symbol",
                                           icon=None, color=None, plural_name="Stocks", groups=[],
                                           properties={"symbol": {"base_type": "string", "required": True}}, created_at=1, updated_at=1))
    db.commit()
ok(client.post("/ontology-packages", json={"id": "equity", "organization_id": "acme", "owning_project_id": "models",
                                           "display_name": "Equity"}), "create package", 201)
captured = ok(client.post("/ontology-packages/equity/versions/capture", json={"version": "1.0.0", "object_type_ids": ["stock"]}),
              "capture a type that has a profile", 201)
ok(client.post("/ontology-packages/equity/versions/1.0.0/publish", json={"expected_checksum": captured["checksum"]}), "publish it")
first = ok(client.post("/ontology-packages/equity/versions/1.0.0/install", json={"target_project_id": "trading", "namespace": "eq"}),
           "install it", 201)


def live_schema(type_id):
    with SessionLocal() as db:
        return object_writes.resolved_schema(db, db.get(models.ObjectType, type_id))


check(set(live_schema("eq__stock")) == {"symbol"}, "the installed type's schema comes from its profile")
second_manifest = {"schema_version": 1, "package_id": "equity", "object_types": [{
    "id": "stock", "display_name": "Stock", "description": "A listed share", "primary_key": "symbol",
    "properties": {"symbol": {"type": "string", "base_type": "string", "required": True},
                   "sector": {"type": "string", "base_type": "string", "required": False, "enum": ["tech", "energy"]}}}],
    "link_types": [], "action_types": []}
second = ok(client.post("/ontology-packages/equity/versions", json={"version": "2.0.0", "manifest": second_manifest}),
            "a version with no profile", 201)
ok(client.post("/ontology-packages/equity/versions/2.0.0/publish", json={"expected_checksum": second["checksum"]}), "publish it")
ok(client.post("/ontology-packages/equity/versions/2.0.0/install", json={"target_project_id": "trading", "namespace": "eq"}),
   "install it over the first", 201)
check(set(live_schema("eq__stock")) == {"symbol", "sector"},
      "I16: a version with no profile replaces the earlier profile's properties, so writes enforce it", live_schema("eq__stock"))
with SessionLocal() as db:
    from app.runtime import validate_object_properties  # noqa: E402
    stock = db.get(models.ObjectType, "eq__stock")
    errors = validate_object_properties(stock, {"symbol": "AAPL", "sector": "retail"}, schema=object_writes.resolved_schema(db, stock))
    check(any("sector" in error for error in errors), "the new version's enum is enforced", errors)
installations = ok(client.get("/ontology-package-installations?project_id=trading"), "list installations")
active = next(row for row in installations if row["namespace"] == "eq" and row["status"] == "ACTIVE")
ok(client.post(f"/ontology-package-installations/{active['id']}/rollback"), "roll the second version back")
check(set(live_schema("eq__stock")) == {"symbol"}, "and rolling back restores the first version's profile", live_schema("eq__stock"))

empty_profile = {"schema_version": 1, "package_id": "equity", "object_types": [{
    "id": "bond", "display_name": "Bond", "description": "A bond", "primary_key": "isin",
    "properties": {"isin": {"type": "string", "base_type": "string", "required": True, "pattern": "^[A-Z]{2}[A-Z0-9]{10}$"}},
    "profile": {"title_key": "isin"}}], "link_types": [], "action_types": []}
third = ok(client.post("/ontology-packages/equity/versions", json={"version": "3.0.0", "manifest": empty_profile}),
           "a version whose profile names no properties", 201)
ok(client.post("/ontology-packages/equity/versions/3.0.0/publish", json={"expected_checksum": third["checksum"]}), "publish it")
ok(client.post("/ontology-packages/equity/versions/3.0.0/install", json={"target_project_id": "trading", "namespace": "eqb"}),
   "install it", 201)
check(live_schema("eqb__bond") == empty_profile["object_types"][0]["properties"],
      "its profile takes the type's properties, not an empty schema", live_schema("eqb__bond"))

# --- 7. An upgrade that tightens a link type over stored links (I18) ------------------------------

with SessionLocal() as db:
    # A second shipment stored at Vancouver: fine while a warehouse may hold many shipments.
    db.add(models.LinkInstance(id="lg2__storedAt:depot2:s2:depot2:yvr", project_id="depot2", link_type_id="lg2__storedAt",
                               source_object_id="depot2:s2", target_object_id="depot2:yvr", properties={}, created_at=1))
    db.commit()
ONE_SHIPMENT_PER_SITE = MODEL.replace("lg:storedAt a owl:ObjectProperty ;", "lg:storedAt a owl:ObjectProperty, owl:InverseFunctionalProperty ;")
publish("1.2.0", ONE_SHIPMENT_PER_SITE, allow_breaking=True)
preview = ok(client.post("/ontology-packages/logistics/versions/1.2.0/install/preview",
                         json={"target_project_id": "depot2", "namespace": "lg2"}), "preview a tighter link type")
links_impact = preview["impact"]["by_link_type"]["lg2__storedAt"]
check(preview["impact"]["newly_invalid_links"] == 1 and preview["would_be_refused"] is True
      and links_impact["cardinality"] == {"before": "MANY_TO_MANY", "after": "ONE_TO_MANY"} and links_impact["links"] == 3,
      "I18: the preview counts the link the new cardinality breaks", preview["impact"])
check(preview["impact"]["newly_invalid_objects"] == 0, "and no object", preview["impact"])
refused = ok(client.post("/ontology-packages/logistics/versions/1.2.0/install", json={"target_project_id": "depot2", "namespace": "lg2"}),
             "the install is refused", 409)
check("links" in refused["detail"]["message"] and refused["detail"]["impact"]["newly_invalid_links"] == 1, "naming links", refused["detail"])
with SessionLocal() as db:
    db.delete(db.get(models.LinkInstance, "lg2__storedAt:depot2:s2:depot2:yvr"))
    db.commit()
done = ok(client.post("/ontology-packages/logistics/versions/1.2.0/install", json={"target_project_id": "depot2", "namespace": "lg2"}),
          "once the extra link is gone, it installs", 201)
check(done["impact"]["links_checked"] == 2 and done["impact"]["newly_invalid_links"] == 0, "with nothing broken", done["impact"])
health = ok(client.post("/ontology/health/run", json={"project_id": "depot2"}), "health run after the upgrade")
check([finding["code"] for finding in health["findings"] if finding["severity"] == "ERROR"] == [], "with no error", health["findings"])

# --- 7b. A title key, chosen at import and installed (I20) -----------------------------------------

titled = oi.triples_to_manifest(oi.parse(MODEL.replace("lg:city a owl:DatatypeProperty", "lg:name a owl:DatatypeProperty"), "turtle"),
                                package_id="logistics")
titles = {row["id"]: row.get("title_key") for row in titled.manifest["object_types"]}
check(titles == {"Warehouse": "name", "Shipment": "id"}, "I20: a name-like property is the title key, else the key", titles)
check([note["subject"] for note in titled.report["notes"] if note["code"] == "TITLE_KEY_GUESSED"] == ["https://example.org/logistics#Warehouse"],
      "a guessed title key is reported", titled.report["notes"])
check({row["id"]: row.get("title_key") for row in oi.jsonschema_to_manifest(SIGNAL, package_id="s").manifest["object_types"]}
      == {"Signal": "id", "Ticker": "symbol", "Source": "id"}, "the JSON Schema import chooses one the same way")
bad_title = {"schema_version": 1, "package_id": "equity", "object_types": [{
    "id": "fund", "display_name": "Fund", "properties": {"code": {"type": "string", "base_type": "string", "required": True}},
    "primary_key": "code", "title_key": "nickname"}], "link_types": [], "action_types": []}
refused_title = ok(client.post("/ontology-packages/equity/versions", json={"version": "4.0.0", "manifest": bad_title}),
                   "a version whose title key names no property", 201)
check(refused_title["validation"]["status"] == "FAIL"
      and any(issue["path"] == "object_types[0].title_key" for issue in refused_title["validation"]["issues"]),
      "fails validation", refused_title["validation"])

# --- 8. The same path from the command line, in three commands (I19) ------------------------------

import tempfile as _tempfile  # noqa: E402
from unittest.mock import patch  # noqa: E402

import ontology_cli  # noqa: E402


def through_app(base_url, path, token=None, payload=None):
    """The CLI's HTTP call, sent to this app instead of a server."""
    response = client.post(path, json=payload) if payload is not None else client.get(path)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:300]}")
    return response.json()


def cli(*argv):
    with patch("ontology_cli._call", side_effect=through_app):
        return ontology_cli.execute(ontology_cli.build_parser().parse_args(list(argv)))


ok(client.post("/tenancy/projects", json={"id": "depot3", "organization_id": "acme", "display_name": "Depot 3"}), "create project", 201)
ok(client.post("/ontology-packages/logistics/versions/1.0.0/install", json={"target_project_id": "depot3", "namespace": "lg3"}),
   "install the model into a third project", 201)
with _tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    data_file, records_dir = Path(folder) / "logistics.ttl", Path(folder) / "records"
    data_file.write_text(DATA, encoding="utf-8")
    written = cli("rdf-records", "--input", str(data_file), "--output-dir", str(records_dir), "--id-prefix", "depot3:")
    check(sorted(Path(path).name for path in written["files"]) == ["Shipment.json", "Warehouse.json", "storedAt.links.json"],
          "rdf-records writes a file per class and per link type", written)
    first_load = cli("load-records", "--records-dir", str(records_dir), "--project", "depot3", "--namespace", "lg3")
    check(first_load["failed"] == 0 and [item["file"] for item in first_load["loaded"]] == ["Shipment.json", "Warehouse.json", "storedAt.links.json"],
          "I19: load-records loads every file, types before links", first_load)
    check(sum(item["objects_created"] for item in first_load["loaded"]) == 4
          and sum(item["links_created"] for item in first_load["loaded"]) == 2, "four objects and two links", first_load["loaded"])
    again = cli("load-records", "--records-dir", str(records_dir), "--project", "depot3", "--namespace", "lg3")
    check(again["failed"] == 0 and sum(item["objects_created"] for item in again["loaded"]) == 0
          and sum(item["links_created"] for item in again["loaded"]) == 0,
          "loading again creates nothing twice", again["loaded"])
    with SessionLocal() as db:
        check(db.query(models.ObjectInstance).filter(models.ObjectInstance.project_id == "depot3").count() == 4, "still four objects")
        check(set(db.get(models.ObjectInstance, "depot3:yvr").properties) == {"id", "code", "city"}
              and set(db.get(models.ObjectInstance, "depot3:s1").properties) == {"id", "weightKg", "shippedOn"},
              "I21: an object holds only what its type declares, not the record's _iri or a reference kept as a value",
              db.get(models.ObjectInstance, "depot3:s1").properties)
        check(db.query(models.LinkInstance).filter(models.LinkInstance.project_id == "depot3").count() == 2, "and two links")
    try:
        cli("load-records", "--records-dir", str(records_dir), "--project", "depot3", "--namespace", "nope")
        check(False, "a namespace the project has not installed is refused")
    except RuntimeError as exc:
        check("Nothing loaded" in str(exc), "a namespace the project has not installed is refused before anything loads", exc)
    (records_dir / "bad name.json").write_text("[]", encoding="utf-8")
    try:
        cli("load-records", "--records-dir", str(records_dir), "--project", "depot3", "--namespace", "lg3")
        check(False, "a file name that is not a type name is refused")
    except RuntimeError as exc:
        check("nothing loaded" in str(exc), "a file name that is not a type name is refused before anything loads", exc)
health = ok(client.post("/ontology/health/run", json={"project_id": "depot3"}), "health run, third project")
check([finding for finding in health["findings"] if finding["severity"] == "ERROR"] == [], "with no error", health["findings"])

print(f"second project end to end: {passed} checks passed")
