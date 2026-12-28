"""An ontology's individuals, spread over its modules, load as records (I64).

PLAN_MIDTERM_2026-12-24 P47. Loading all of FIBO's individuals into the package it had just
installed failed in four ways, each fixed here and checked on a small model of the same shape:

- Individuals are spread over many files. The records route takes `files` (several data files
  read as one, as a model's are), and the CLI's `rdf-records` and `add-data` take several files
  or folders.
- Two classes can share a local name in different namespaces. The model names the second
  `<Name>_2`; records named classes by their own order, so a record could land on the wrong
  type. Records now take the type ids the model gave each class IRI.
- An individual typed with a class and its superclass, or with two unrelated classes, gave a
  record in each type, and the same object id twice fails a load. It now gives one record: the
  most specific class, and of several unrelated ones the first by name, reported (SEVERAL_TYPES).
- A property that holds one value, given several, failed the whole file; the first in order is
  kept and reported (SEVERAL_VALUES), as for reference data (I58).

`add-data` also sets aside, and names, what would fail a whole file: individuals of classes the
package did not install, and records without a value their type requires. All of FIBO's
individuals now load: 11,237 objects into the full FIBO package, none failed. A link whose end
is an object of a subclass of the link's end type loads too since F2 of PLAN_EVALS_ROUND_2026-12-28
(a link end takes its type or a type below it); before, it was skipped and counted.

  python oms/test_records_from_modules.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'records_modules.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

import ontology_cli  # noqa: E402
from app import ontology_interchange as oi  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


# Two model modules, each with a Currency. The model names them in IRI order, so the second
# module's is plain and the first's `Currency_2`. Records named classes as they met them, and the
# first individual they meet (by IRI) is of the first module's Currency, which so took the plain
# name, the other type's.
MODEL_A = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix a: <https://z.example/> .
<https://z.example/> a owl:Ontology .
a:Party a owl:Class .
a:Bank a owl:Class ; rdfs:subClassOf a:Party .
a:Registry a owl:Class .
a:Currency a owl:Class ; rdfs:subClassOf [ a owl:Restriction ; owl:onProperty a:code ;
    owl:qualifiedCardinality "1"^^xsd:nonNegativeInteger ; owl:onDataRange xsd:string ] .
a:code a owl:DatatypeProperty , owl:FunctionalProperty ; rdfs:domain a:Currency ; rdfs:range xsd:string .
a:label a owl:DatatypeProperty ; rdfs:domain a:Party ; rdfs:range xsd:string .
a:usesCurrency a owl:ObjectProperty ; rdfs:domain a:Party ; rdfs:range a:Currency .
"""
MODEL_B = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix b: <https://b.example/> .
<https://b.example/> a owl:Ontology .
b:Currency a owl:Class .
b:name a owl:DatatypeProperty ; rdfs:domain b:Currency .
"""
DATA_1 = """@prefix a: <https://z.example/> .
@prefix b: <https://b.example/> .
@prefix o: <https://other.example/> .
a:CAD a a:Currency ; a:code "CAD", "124" .
a:XXX a a:Currency .
<https://zz.example/Loonie> a b:Currency ; b:name "loonie" .
a:RBC a a:Bank, a:Party ; a:label "RBC" ; a:usesCurrency a:CAD .
a:Both a a:Bank, a:Registry ; a:label "both" .
a:Elsewhere a o:Unknown .
"""
DATA_2 = """@prefix a: <https://z.example/> .
a:TD a a:Bank ; a:label "TD" ; a:usesCurrency a:CAD .
a:Mint a a:Party ; a:label "Mint" ; a:usesCurrency a:CAD .
"""

model = oi.import_texts([(MODEL_A, "turtle"), (MODEL_B, "turtle")], package_id="fx")
ids = model.class_ids
check(ids["https://b.example/Currency"] == "Currency" and ids["https://z.example/Currency"] == "Currency_2",
      "the model names the classes in IRI order", ids)

data = oi.parse_files([(DATA_1, "turtle"), (DATA_2, "turtle")])
model_triples = oi.parse_files([(MODEL_A, "turtle"), (MODEL_B, "turtle")])
result = oi.triples_to_records(data, model=model_triples, id_prefix="t:")
records = result["records"]
check([row["id"] for row in records["Currency"]] == ["t:Loonie"], "a record lands on the type the model gave its class", records)
check(sorted(row["id"] for row in records["Currency_2"]) == ["t:CAD", "t:XXX"], "the other module's Currency keeps its own", records)
check(sorted(row["id"] for row in records["Bank"]) == ["t:Both", "t:RBC", "t:TD"] and [row["id"] for row in records["Party"]] == ["t:Mint"]
      and "Registry" not in records, "an individual of a class and its superclass, or of two classes, is one record", records)
codes = {note["code"]: note["message"] for note in result["notes"]}
check("t:Both (Bank, Registry)" in codes.get("SEVERAL_TYPES", ""), "the individual of two unrelated classes is named", codes)
cad = next(row for row in records["Currency_2"] if row["id"] == "t:CAD")
check(cad["code"] == "124" and "t:CAD" in codes.get("SEVERAL_VALUES", ""), "a one-value property keeps the first value and says so", cad)
check(result["links"]["usesCurrency"] == [{"source_id": "t:Mint", "target_id": "t:CAD"}, {"source_id": "t:RBC", "target_id": "t:CAD"},
                                          {"source_id": "t:TD", "target_id": "t:CAD"}],
      "references across the two data files become links", result["links"])

# Reference data is not objects: a code list's entry in two classes keeps a row in each (as QUDT's
# units are, 3,673 rows), and one-value properties are left to reference data's own rule (I58).
with_rows = oi.import_texts([(MODEL_A + 'a:Both a a:Bank, a:Registry ; a:label "both" .\n', "turtle")],
                            package_id="fx", individuals=True).manifest
blocks = {block["object_type_id"]: sorted(row["id"] for row in block["rows"]) for block in with_rows.get("reference_data") or []}
check("Both" in blocks.get("Bank", []) and "Both" in blocks.get("Registry", []), "a reference row stays in each of its classes", blocks)

# Review of P47.
# One value that is itself a list (an rdf:JSON array) is not "several values".
json_model = MODEL_A + 'a:payload a owl:DatatypeProperty ; rdfs:domain a:Party ; rdfs:range <http://www.w3.org/1999/02/22-rdf-syntax-ns#JSON> .\n'
json_data = '@prefix a: <https://z.example/> .\na:P1 a a:Party ; a:payload "[3, 1, 2]"^^<http://www.w3.org/1999/02/22-rdf-syntax-ns#JSON> .\n'
held = oi.triples_to_records(oi.parse_turtle(json_data), model=oi.parse_turtle(json_model))
check(held["records"]["Party"][0]["payload"] == [3, 1, 2] and not any(n["code"] == "SEVERAL_VALUES" for n in held["notes"]),
      "a JSON array keeps all its items", held)
# Of two unrelated classes, the one the model has a type for is chosen, whatever the names.
other = '@prefix a: <https://z.example/> .\na:Acme a a:Party, <https://other.example/Agent> ; a:label "Acme" .\n'
chosen = oi.triples_to_records(oi.parse_turtle(other), model=oi.parse_turtle(MODEL_A))["records"]
check([row["id"] for row in chosen.get("Party", [])] == ["Acme"] and "Agent" not in chosen, "the model's class is chosen", chosen)
# A link's target is matched on the type its record has: of Bank and Currency, Q's record is a
# Bank (first by name), so no link row names it as a Currency, which would be skipped at load.
linked = oi.triples_to_records(oi.parse_turtle(
    '@prefix a: <https://z.example/> .\na:M a a:Party ; a:usesCurrency a:Q .\na:Q a a:Bank, a:Currency .\n'), model=oi.parse_turtle(MODEL_A))
check(not linked["links"] and [row["id"] for row in linked["records"]["Bank"]] == ["Q"]
      and any(n["code"] == "LINK_NOT_IN_MODEL" for n in linked["notes"]), "no link row for a type the record does not have", linked)

# I68: a boolean or a number where the model's property is text (SOSA's hasSimpleResult has no
# range, and its apartment example gives `true`) is written as text, not left to fail the file.
texty = oi.triples_to_records(oi.parse_turtle('@prefix a: <https://z.example/> .\na:P2 a a:Party ; a:label true .\n'
                                             'a:P3 a a:Party ; a:label 12.5 .\n'), model=oi.parse_turtle(MODEL_A))
labels = {row["id"]: row["label"] for row in texty["records"]["Party"]}
check(labels == {"P2": "true", "P3": "12.5"} and any(n["code"] == "VALUE_AS_TEXT" for n in texty["notes"]),
      "a boolean or number for a text property is its text, and reported", (labels, texty["notes"]))

exact = oi.triples_to_records(oi.parse_turtle('@prefix a: <https://z.example/> .\n@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .\n'
                                             'a:P4 a a:Party ; a:label "12345678901234567890.123456789"^^xsd:decimal .\n'
                                             'a:P5 a a:Party ; a:label "007"^^xsd:integer .\n'), model=oi.parse_turtle(MODEL_A))
check({row["id"]: row["label"] for row in exact["records"]["Party"]} == {"P4": "12345678901234567890.123456789", "P5": "007"},
      "the text is the value as written, not as a float would print it", exact["records"])

# I69: the route read its model files one by one and ran them together, so the first blank
# node of each file had one name and two files' anonymous restrictions merged into one: C's
# restriction on q became a link from C to B through p. The model is now one graph with each
# file's blank nodes apart, and is read once for the same files.
R_A = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix e: <https://e.example/> .
e:A a owl:Class ; rdfs:subClassOf [ a owl:Restriction ; owl:onProperty e:p ; owl:someValuesFrom e:B ] .
e:B a owl:Class . e:p a owl:ObjectProperty .
"""
R_B = R_A.replace("e:A ", "e:C ").replace("e:p ;", "e:q ;").replace("e:B ]", "e:D ]").replace("e:B a", "e:D a").replace("e:p a", "e:q a")
two = [{"format": "turtle", "content": R_A}, {"format": "turtle", "content": R_B}]
restricted = {"format": "turtle", "id_prefix": "", "model": two,
              "content": "@prefix e: <https://e.example/> .\ne:c1 a e:C ; e:q e:d1 .\ne:d1 a e:D .\n"}
first = client.post("/ontology-packages/rdf/records", json=restricted)
check(first.status_code == 200 and first.json()["links"] == {"q": [{"source_id": "c1", "target_id": "d1"}]},
      "two model files' anonymous restrictions stay apart", first.text[:400])
from unittest.mock import patch as mock_patch  # noqa: E402
with mock_patch.object(oi, "read_records_model", wraps=oi.read_records_model) as reads:
    second = client.post("/ontology-packages/rdf/records", json=restricted)
check(second.json() == first.json() and reads.call_count == 0,
      "the same model files are read once and give the same records", reads.call_count)
# Review of P52: a manifest read ahead from the model is the model's only; data that declares
# a link of its own, or a model whose extension names schema.org by http, still gets its links.
declared = dict(restricted, content="@prefix e: <https://e.example/> .\n@prefix owl: <http://www.w3.org/2002/07/owl#> .\n"
                "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .\n"
                "e:likes a owl:ObjectProperty ; rdfs:domain e:A ; rdfs:range e:B .\ne:a1 a e:A ; e:likes e:b1 .\ne:b1 a e:B .\n")
check(client.post("/ontology-packages/rdf/records", json=declared).json()["links"].get("likes") == [{"source_id": "a1", "target_id": "b1"}],
      "a link the data declares is read with the model", None)
SDO = """@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<https://schema.org/Person> a rdfs:Class . <https://schema.org/Organization> a rdfs:Class .
"""
EXT = """@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
<https://x.example/worksAt> a <http://www.w3.org/1999/02/22-rdf-syntax-ns#Property> ;
  rdfs:domain <http://schema.org/Person> ; rdfs:range <http://schema.org/Organization> .
"""
mixed = client.post("/ontology-packages/rdf/records", json={
    "format": "turtle", "model": [{"format": "turtle", "content": SDO}, {"format": "turtle", "content": EXT}],
    "content": "<https://x.example/a> a <http://schema.org/Person> ; <https://x.example/worksAt> <https://x.example/o> .\n"
               "<https://x.example/o> a <http://schema.org/Organization> .\n"}).json()
check(mixed["links"] == {"worksAt": [{"source_id": "a", "target_id": "o"}]}, "schema.org's http and https are one in a model read ahead",
      mixed["links"])
own_schema = declared["content"] + "e:A a owl:Class .\ne:B a owl:Class .\n"
empty_model = client.post("/ontology-packages/rdf/records", json=dict(declared, content=own_schema,
                                                                      model=[{"format": "turtle", "content": "# nothing\n"}])).json()
check(empty_model["links"].get("likes") == [{"source_id": "a1", "target_id": "b1"}], "an empty model leaves the data's own", empty_model["links"])

# The route takes several data files, or one, not both.
files = [{"format": "turtle", "content": DATA_1}, {"format": "turtle", "content": DATA_2}]
model_files = [{"format": "turtle", "content": MODEL_A}, {"format": "turtle", "content": MODEL_B}]
response = client.post("/ontology-packages/rdf/records", json={"files": files, "model": model_files, "id_prefix": "t:"})
check(response.status_code == 200 and response.json()["counts"].get("Bank") == 3, "the records route reads several data files", response.text[:300])
response = client.post("/ontology-packages/rdf/records", json={"files": files, "format": "turtle", "content": DATA_2})
check(response.status_code == 422, "content and files together are refused", response.text[:200])
from app import body_limits  # noqa: E402
check(body_limits.limit_for("/ontology-packages/rdf/records") >= 2 * 2 * oi.MAX_SET_BYTES,
      "the records route's body ceiling has room for a model set and a data set")
response = client.post("/ontology-packages/rdf/records", json={})
check(response.status_code == 422, "neither is refused", response.text[:200])


def through_app(base_url, path, token=None, payload=None):
    response = client.post(path, json=payload) if payload is not None else client.get(path)
    if response.status_code >= 400:
        raise RuntimeError(f"Ontology API returned {response.status_code}: {response.text[:800]}")
    return response.json()


def cli(*argv):
    with patch("ontology_cli._call", side_effect=through_app):
        return ontology_cli.execute(ontology_cli.build_parser().parse_args(list(argv)))


folder = Path(tmpdir.name)
(folder / "model").mkdir()
(folder / "model" / "a.ttl").write_text(MODEL_A, encoding="utf-8")
(folder / "model" / "b.ttl").write_text(MODEL_B, encoding="utf-8")
(folder / "d1.ttl").write_text(DATA_1, encoding="utf-8")
(folder / "d2.ttl").write_text(DATA_2, encoding="utf-8")
installed = cli("add-model", "--input", str(folder / "model"), "--package", "fx", "--version", "1.0.0",
                "--project", "default", "--namespace", "fx")
check(not installed.get("failed"), "the two-module model installs", installed)
loaded = cli("add-data", "--input", str(folder / "d1.ttl"), str(folder / "d2.ttl"), "--model", str(folder / "model"),
             "--project", "default", "--namespace", "fx")
check(loaded["failed"] == 0, "nothing fails", loaded)
kept_dir = folder / "kept"
again = cli("add-data", "--input", str(folder / "d1.ttl"), str(folder / "d2.ttl"), "--model", str(folder / "model"),
            "--project", "default", "--namespace", "fx", "--keep-records", str(kept_dir))
aside = sorted(path.name for path in (kept_dir / "set_aside").glob("*.json"))
check(aside == ["Currency_2.json", "Unknown.json"] and again["set_aside"] == str((kept_dir / "set_aside").resolve())
      and [row["id"] for row in json.loads((kept_dir / "set_aside" / "Currency_2.json").read_text())] == ["fx:XXX"],
      "with --keep-records what is set aside is kept beside the records, not deleted", (aside, again.get("set_aside")))
check([item["file"] for item in loaded["skipped"]] == ["Unknown.json"], "the individual of a class not installed is set aside", loaded["skipped"])
check(loaded["incomplete"] == [{"file": "Currency_2.json", "records": 1, "required": ["code", "id"], "ids": ["fx:XXX"]}],
      "the record without its required code is set aside and named", loaded["incomplete"])
objects = {row["id"]: row for type_id in ("fx__Bank", "fx__Party", "fx__Currency", "fx__Currency_2")
           for row in client.get(f"/objects/{type_id}?project_id=default").json()}
check({"fx:CAD", "fx:Loonie", "fx:RBC", "fx:TD", "fx:Both", "fx:Mint"} <= set(objects) and "fx:XXX" not in objects,
      "the rest loads", sorted(objects))
check(objects["fx:Loonie"]["object_type_id"] == "fx__Currency" and objects["fx:CAD"]["object_type_id"] == "fx__Currency_2",
      "each currency is on its own module's type", [objects["fx:Loonie"], objects["fx:CAD"]])
# A link type's ends are the property's domain and range. A bank is a Party in the model and its
# object is of type Bank, a type below Party; a link end takes objects of its type or of a type
# below it (F2 of PLAN_EVALS_ROUND_2026-12-28), so the two banks' links load with the Party's.
# Until F2 an end took its own type only, and the banks' links were skipped and counted.
check(sum(item["links_created"] for item in loaded["loaded"]) == 3
      and sum(item["links_skipped"] for item in loaded["loaded"]) == 0, "the banks' links load with the Party's", loaded["loaded"])

print(f"test_records_from_modules: {passed} checks passed")
