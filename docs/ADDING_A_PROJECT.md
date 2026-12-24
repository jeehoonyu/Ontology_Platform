# Adding another project's ontology

A project built somewhere else -- another repository of ours, or a published vocabulary --
can join this platform as an ontology package without anyone retyping its model. It
arrives as a file in the W3C's own vocabularies, becomes a package version, and is
installed into whichever project needs it. I6 of
[GOAL_ONTOLOGY_INTERCHANGE_2026-12-22](GOAL_ONTOLOGY_INTERCHANGE_2026-12-22.md).

## What the file can say

| In the file | Becomes |
| --- | --- |
| `owl:Class` or `rdfs:Class` | an object type; `rdfs:label` (English or untagged first, else `skos:prefLabel`) is its display name, `rdfs:comment` its description (else `skos:definition` or Dublin Core's description) |
| `owl:DatatypeProperty`, or any property whose `rdfs:range` is a datatype | a property of each class in its `rdfs:domain` (an `owl:unionOf` domain gives it to each member); the XML Schema range picks the base type |
| a range such as `xsd:integer[> 0]` (`owl:onDatatype` with `owl:withRestrictions`), `owl:oneOf` over literals, or a named `rdfs:Datatype` defined by either | the property's bounds, lengths, pattern or allowed values (I35) |
| `rdfs:subClassOf` | the subclass also receives its superclasses' properties, and its key |
| `rdfs:subPropertyOf` | a sub-property with no domain or range of its own takes its super-property's |
| `schema:domainIncludes`, `schema:rangeIncludes` | read where `rdfs:domain` or `rdfs:range` is absent; each class named receives the property or the link |
| `owl:Restriction` on a class (`owl:minCardinality`, `owl:cardinality`, `owl:someValuesFrom`, `owl:maxCardinality 1`), also inside an `owl:equivalentClass` intersection | required and single-valued properties, read as the SHACL shapes below would be (I29) |
| `owl:hasKey` with one property | the type's primary key (I36) |
| `owl:InverseFunctionalProperty` on a data property | the property is unique across the type's objects (I38) |
| `owl:ObjectProperty` with a domain and range among the classes | a link type; `owl:FunctionalProperty` makes it many-to-one, `owl:InverseFunctionalProperty` one-to-many, both one-to-one; an `owl:inverseOf` pair becomes one link |
| `sh:NodeShape` with `sh:targetClass` | value rules on that class's properties: `sh:minCount` / `sh:maxCount`, `sh:minInclusive` / `sh:maxInclusive`, `sh:minExclusive` / `sh:maxExclusive`, `sh:minLength` / `sh:maxLength`, `sh:pattern` with `sh:flags`, `sh:in`, and `sh:lessThan`, `sh:lessThanOrEquals`, `sh:equals`, `sh:disjoint` against another property; on a list, the counts are its length. A shape may declare a property OWL never mentioned; `sh:class` declares a link |
| `sh:NodeShape` with `sh:targetObjectsOf` and `sh:maxCount 1` on the inverse path | the property is unique (I38) |
| `skos:ConceptScheme` and its `skos:Concept`s | an object type per scheme, keyed by the concept's local name, with `prefLabel`, `notation`, `altLabels`, `definition` and `broader` (I34) |
| typed individuals, including SKOS concepts | with `--individuals` (or the package panel's checkbox), the type's reference data, installed with it (I27) |

Whatever has no place in a package is listed in the import report instead of dropped
silently: a property with no domain, an unknown datatype, a sequence or complex path, a
compound `owl:hasKey`, two classes declared equivalent (both arrive as types), a property's
transitivity or symmetry, an XML Schema facet such as `totalDigits`, `owl:imports` of a file
outside this platform (import that file as its own package), and individuals not brought as
reference data, which are data for a pipeline after the package is installed (step 6 below).

A class with no key (no `owl:hasKey`, no `op:primaryKey`) is given a required `id` property as
its key, which the records in step 6 fill with each individual's local name; the report says
`KEY_ADDED`. Each class also gets a title key, the property lists show for an object: one named
like a name (`name`, `title`, `label`, `prefLabel` and so on) if it has one, else the key.

Turtle, RDF/XML (`.owl`, `.rdf`, as Protégé saves) and JSON-LD are read. A JSON-LD file must
carry its context inline, except schema.org's, which is known (I53); a remote context is never fetched, and an RDF/XML file's document type
is read only when it holds plain namespace abbreviations (`<!ENTITY owl "...">`, as Protégé and
FIBO write); any other declaration is refused. The export writes Turtle, JSON-LD or RDF/XML and states each rule in both SHACL and OWL
terms, so either kind of tool reads it.

## A project that has JSON Schema instead

A Python project with Pydantic models has its schema already:
`json.dumps(Signal.model_json_schema())` writes it, and FastAPI and most API tools emit the
same format; so does a service's OpenAPI description (`app.openapi()` in FastAPI). Import it
with `--format jsonschema`, or name the file `*.schema.json`; a `.yaml` or `.yml` file, as most
OpenAPI documents are, is read as the JSON it holds:

| In the schema | Becomes |
| --- | --- |
| the root object, and each object in `$defs` (or `definitions`, or an OpenAPI document's `components.schemas`) | an object type; `title` is its display name |
| an object composed with `allOf` of other definitions and its own properties | one object type with all their properties; the definitions it extends are its parents |
| a property whose `$ref` is another object definition | a many-to-one link; an `array` whose `items` refer to one is many-to-many |
| a property whose `$ref` is an enum or scalar definition | that definition, read into the property |
| `type` with `format: date` / `date-time` | the `date` / `timestamp` base type; `number` is `double` |
| `required`; `anyOf` with `{"type": "null"}` (Pydantic's `Optional`), or OpenAPI 3.0's `nullable: true` | required, unless nullable |
| `enum`, `const`, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`, `minLength`, `maxLength`, `pattern`, `minItems`, `maxItems` | the property's value rules |

JSON Schema has no notion of a key, so a required `id`, `<type>Id`, `<type>_id`, `key`,
`code` or `symbol` is taken as the primary key and the report says so; change it before
publishing if it is wrong. A type with none of these is given a required `id` as its key.
`exclusiveMinimum` and `exclusiveMaximum` (draft 4's boolean form too) are carried, and an
array's `minItems` and `maxItems` are its length. `multipleOf`, `uniqueItems` and a `format`
other than a date or a date-time have no form here and are reported.

The data comes the same way. `python oms/ontology_cli.py json-records --schema signal.schema.json --input signals.json --output-dir records/`
(or `POST /ontology-packages/json/records {"schema": ..., "instances": [...]}`) reads JSON as
`[signal.model_dump() for signal in signals]` writes it, or one document of the schema, as a
configuration file is. When the schema's root has no `title`, give `--package` (`package_id`)
the package it was imported as, which names the root type. A nested object becomes a record of its
own type plus a link row; a bare key in its place becomes a link row alone, whose target must
already exist. Every record carries its object id as `_object_id`: its key's value, or, for an
object with no key value, a stable id made from its content. Instances may also be given per
type, `{"Ticker": [...], "Signal": [...]}`. From there, steps 7 to 10 below are the same, with
`"object_id_field": "_object_id"` in the `map_to_ontology` step.

## The short way

One command does steps 1 to 5 below: it creates the package if it is new, imports the file,
stops if the version does not validate, publishes it, previews the install and installs it,
and prints what each step did.

```
python oms/ontology_cli.py add-model --input logistics.ttl --package logistics --version 1.0.0 --project depot --namespace lg
```

Without a terminal, the ontology manager's Governed Packages panel does the same: pick or
create the package, choose the file and **Import file as** the version, read what the import
reported, then **Publish** and **Install package** (I40).

A model split over several files, such as FIBO, whose modules import one another, comes in as
one version: give `--input` every file, or the folder that holds them (each `.ttl`, `.rdf`,
`.owl`, `.xml` and `.jsonld` under it is read), or choose all the files at once in the panel.
An `owl:imports` of a file in the set is followed; one outside it is reported (I50).

```
python oms/ontology_cli.py add-model --input fibo/FND --package fibo-fnd --version 1.0.0 --project markets --namespace fnd
```

Run it again with a new version to upgrade. A breaking change under the same major version is
refused at publish (`--allow-breaking` to publish it anyway), and an install that would break
stored objects is refused at the preview (`--allow-invalid-objects`). `--individuals` brings a
code list's individuals as reference data, and a SKOS concept scheme's concepts likewise.

Once the package is installed, one command brings a file's data in (I60):

```
python oms/ontology_cli.py add-data --input logistics.ttl --project depot --namespace lg
```

It writes the records (ids prefixed with the namespace, or `--id-prefix`) and loads them; give
`--model` when the data file holds no model. `--input` takes several files or folders, read as
one (an ontology's individuals spread over its modules, as FIBO's are), and records that would
fail their whole file are set aside and named rather than loaded: individuals of a class the
package did not install (`skipped`) and records without a value their type requires
(`incomplete`) (I64); with `--keep-records` they are kept in its `set_aside/` folder. The same
two steps, one at a time:

```
python oms/ontology_cli.py rdf-records --input logistics.ttl --output-dir records/ --id-prefix depot:
python oms/ontology_cli.py load-records --records-dir records/ --project depot --namespace lg
```

The objects a project holds under an installed package go back out as RDF with
`GET /ontology-package-installations/{id}/export/rdf?format=turtle` (I59), a page at a time.

When the data file holds no model, as a web page's schema.org data does not, give the model's
files with `--model` so that references between objects become links (I57).
(`json-records --schema ... --input ...` in place of `rdf-records` for JSON data.) `load-records`
does steps 8 and 9 for every file in the folder, types before links, through the same routes,
and prints what each pipeline created. Each object gets only the properties its type declares;
the records' bookkeeping fields (`_object_id`, `_iri`) and references kept as values stay in the
dataset, where the links are made from. Loading again replaces the datasets and re-runs the same
pipelines, so objects are updated and links already made are skipped, never duplicated. It
exits with 1 if any pipeline failed.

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

6. If the file also carries data (individuals such as `lg:yvr a lg:Warehouse`), turn it into
   records: `python oms/ontology_cli.py rdf-records --input logistics.ttl --output-dir records/`
   writes one JSON file per class and one `<link>.links.json` per link type (or
   `POST /ontology-packages/rdf/records`). Each record is keyed the way the import named the
   properties, with the individual's local name as `id`, its IRI as `_iri`, and a reference to
   another individual as that individual's `id`. Each link row is `{"source_id", "target_id"}`.
7. Object ids are unique across the whole platform. If another project already holds these
   individuals, give this project's a prefix: `--id-prefix depot2:` (or `"id_prefix"`), which
   applies to ids, references and link rows alike. Without it, the pipeline in step 9 fails
   with "belongs to another project".
8. For each class, then each link type, start an import job in the project that installed the
   types and promote it to a dataset:
   `POST /imports/json {"project_id": "depot", "records": [...]}`, then
   `POST /imports/jobs/{job_id}/promote-to-dataset {"dataset_id": "depot_Warehouse"}`.
9. Map each dataset onto the installed type with a pipeline, classes before links:
   `POST /pipelines {"project_id": "depot", "input_asset_id": "depot_Warehouse", "steps": [{"operation": "map_to_ontology", "object_type_id": "lg__Warehouse", "object_id_field": "id"}]}`
   and, for a link dataset,
   `{"operation": "link_objects", "link_type_id": "lg__storedAt", "source_object_id_field": "source_id", "target_object_id_field": "target_id"}`.
   Run each with `POST /pipelines/{id}/run`. The objects arrive with the same checks and
   lineage as any other import: an imported `sh:pattern` refuses a bad value here too.
10. Check the result: `POST /ontology/health/run {"project_id": "depot"}` and
    `GET /ontology/validate?project_id=depot`. A class with no declared key was given `id` as
    its key at import (step 3's report says `KEY_ADDED`), so the health run finds no error;
    what it still warns about (no description, no title key, no object view) is yours to fill in.

## Building on another project's model

A project often shares types with one already here: signals about the tickers of a shared
equities model. Publish the shared model as its own package, declare it as a dependency, and
name its types as `<package_id>:<type_id>` in link ends and action mutations:
`{"source_object_type_id": "Signal", "target_object_type_id": "equities:Ticker"}`. Install the
shared package first; the link then joins `sig__Signal` to `eq__Ticker` in the same project.
(OWL files may be Turtle, JSON-LD or RDF/XML, the format Protégé saves by default: `import-rdf --input model.owl`.)
A model written in OWL does the same by naming the other package's type by its IRI,
`urn:ontology-platform:package:equities:1.0.0:Ticker`, which this platform's own export writes.

A shared model can also bring the few rows every project needs, such as the exchanges a
market model knows. Put them in the version as
`"reference_data": [{"object_type_id": "Exchange", "rows": [{"code": "XNYS", "name": "NYSE"}]}]`;
the type must declare a primary key. They install with the types, as `<namespace>__Exchange.XNYS`,
and follow the version on upgrade and rollback. A code list published in OWL can bring its
individuals as these rows: `import-rdf --individuals`. Larger data still goes through a pipeline or
`load-records`.

## Upgrading

Publish the new model as a new version and install it under the same namespace. Give it a
version number that says what changed: `GET /ontology-packages/{id}/versions/{old}/diff/{new}`
lists the changes and marks those that break, and publish refuses a breaking change that keeps
the major version (1.x to 1.y) unless you add `"allow_breaking": true`. Then
`POST /ontology-packages/{id}/versions/{v}/install/preview` with the same body: it shows which
stored objects the new version would make invalid (a new required property, a tighter rule),
which stored links a tighter cardinality or new end types would break,
which values sit in properties it no longer declares, and which resources it leaves in place.
An install that would break objects or links that were valid is refused until they are fixed, or until
you install with `"allow_invalid_objects": true`. `POST /ontology-package-installations/{id}/rollback`
returns to the previous version.

Going the other way, `python oms/ontology_cli.py export-rdf --package portfolio --version 0.1.0 --output portfolio.ttl`
writes any version as OWL 2 + SHACL (`.jsonld` for JSON-LD), so another tool, or another
installation of this platform, can read it. Read back here, an export is the same manifest
it was, with the same checksum: what has no standard term (an icon, an action type's rules)
travels as an annotation in this platform's own `op:` vocabulary, which other readers ignore.

`python oms/test_ontology_interchange.py` runs steps 1 to 6 on a hand-written portfolio
model, and `python oms/test_second_project_end_to_end.py` runs all ten, on a hand-written
logistics model, into two projects side by side, then an upgrade, then a Pydantic-shaped
signal model with its JSON data.
