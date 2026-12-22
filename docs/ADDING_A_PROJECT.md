# Adding another project's ontology

A project built somewhere else -- another repository of ours, or a published vocabulary --
can join this platform as an ontology package without anyone retyping its model. It
arrives as a file in the W3C's own vocabularies, becomes a package version, and is
installed into whichever project needs it. I6 of
[GOAL_ONTOLOGY_INTERCHANGE_2026-12-22](GOAL_ONTOLOGY_INTERCHANGE_2026-12-22.md).

## What the file can say

| In the file | Becomes |
| --- | --- |
| `owl:Class` or `rdfs:Class` | an object type; `rdfs:label` (English or untagged first) is its display name, `rdfs:comment` its description |
| `owl:DatatypeProperty`, or any property whose `rdfs:range` is a datatype | a property of each class in its `rdfs:domain` (an `owl:unionOf` domain gives it to each member); the XML Schema range picks the base type |
| `rdfs:subClassOf` | the subclass also receives its superclasses' properties |
| `owl:ObjectProperty` with a domain and range among the classes | a link type; `owl:FunctionalProperty` makes it many-to-one, `owl:InverseFunctionalProperty` one-to-many, both one-to-one; an `owl:inverseOf` pair becomes one link |
| `sh:NodeShape` with `sh:targetClass` | value rules on that class's properties: `sh:minCount 1` (required), `sh:minInclusive` / `sh:maxInclusive`, `sh:minLength` / `sh:maxLength`, `sh:pattern`, `sh:in`; a shape may declare a property OWL never mentioned; `sh:class` declares a link |

Whatever has no place in a package is listed in the import report instead of dropped
silently: a property with no domain, an unknown datatype, an exclusive bound (rules here
are inclusive), `sh:flags`, a sequence or inverse path, `owl:imports` of a file outside
this platform (import that file as its own package), and individuals, which are data and
belong in a pipeline after the package is installed (step 6 below).

Turtle and JSON-LD are both read. A JSON-LD file must carry its context inline; a remote
context is never fetched.

## A project that has JSON Schema instead

A Python project with Pydantic models has its schema already:
`json.dumps(Signal.model_json_schema())` writes it, and FastAPI and most API tools emit the
same format. Import it with `--format jsonschema`, or name the file `*.schema.json`:

| In the schema | Becomes |
| --- | --- |
| the root object, and each object in `$defs` (or `definitions`) | an object type; `title` is its display name |
| a property whose `$ref` is another object definition | a many-to-one link; an `array` whose `items` refer to one is many-to-many |
| a property whose `$ref` is an enum or scalar definition | that definition, read into the property |
| `type` with `format: date` / `date-time` | the `date` / `timestamp` base type; `number` is `double` |
| `required`; `anyOf` with `{"type": "null"}` (Pydantic's `Optional`) | required, unless nullable |
| `enum`, `const`, `minimum`, `maximum`, `minLength`, `maxLength`, `pattern` | the property's value rules |

JSON Schema has no notion of a key, so a required `id`, `<type>Id`, `<type>_id`, `key`,
`code` or `symbol` is taken as the primary key and the report says so; change it before
publishing if it is wrong. `exclusiveMinimum`, `exclusiveMaximum`, `multipleOf` and array
sizes have no manifest form and are reported.

## Steps

The platform's own CLI talks to a running server (`--base-url`, default
`http://127.0.0.1:8000`; `--token` or `ONTOLOGY_TOKEN` when authentication is on).

1. Create a package in the project that will own it:
   `POST /ontology-packages {"id": "portfolio", "organization_id": "...", "owning_project_id": "...", "display_name": "Portfolio"}`.
2. Import the file as a version:
   `python oms/ontology_cli.py import-rdf --package portfolio --version 0.1.0 --input portfolio.ttl`
   (or `--input signal.schema.json` for a JSON Schema).
   The answer gives the version's checksum, its validation status and the import report.
   A file with no usable class, or one that is not valid Turtle or JSON-LD, is refused
   with a 422 that says why.
3. Read the report. Each note names the term and what happened to it.
4. Publish it: `POST /ontology-packages/portfolio/versions/0.1.0/publish {"expected_checksum": "..."}`.
5. Install it into the project that needs it:
   `POST /ontology-packages/portfolio/versions/0.1.0/install {"target_project_id": "...", "namespace": "pf"}`.
   The types arrive as `pf__Equity` and so on, and the imported value rules are enforced
   on every write from then on.

6. If the file also carries data (individuals such as `pf:apple a pf:Equity`), turn it into
   import-job records: `python oms/ontology_cli.py rdf-records --input portfolio.ttl --output-dir records/`
   writes one JSON file per class (or `POST /ontology-packages/rdf/records`). Each record is
   keyed the way the import named the properties, with the individual's local name as `id`,
   its IRI as `_iri`, and a reference to another individual as that individual's `id`. Send a
   class's records to `POST /imports/json {"project_id": "...", "records": [...]}` in the
   project that installed the types, and map the job onto the type there; the data then
   arrives with the same checks and lineage as any other import.

Going the other way, `python oms/ontology_cli.py export-rdf --package portfolio --version 0.1.0 --output portfolio.ttl`
writes any version as OWL 2 + SHACL (`.jsonld` for JSON-LD), so another tool, or another
installation of this platform, can read it. Read back here, an export is the same manifest
it was, with the same checksum: what has no standard term (an icon, an action type's rules)
travels as an annotation in this platform's own `op:` vocabulary, which other readers ignore.

`python oms/test_ontology_interchange.py` runs this whole path, steps 1 to 5, on a
hand-written portfolio model.
