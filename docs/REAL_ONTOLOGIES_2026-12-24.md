# Published ontologies, imported as they are (24 December 2026)

PLAN_MIDTERM_2026-12-24 tested the importer on five published ontologies, read from their
publishers' own repositories, not on files written for the tests. Each defect found this way is a
row of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22 (I48 to I62) with a test of its own; the files
themselves are not kept in this repository.

## What each one gives

Measured on 24 December with `import_texts(..., individuals=True)`, then exported as Turtle and
read back. "Round trip" means the manifest read back equals the manifest imported, reference
data included.

| Ontology | Source (repository, path) | Files | Size | Read in | Types | Links | Properties | Reference rows | Turtle export | Round trip |
|---|---|---|---|---|---|---|---|---|---|---|
| W3C/OGC SOSA | w3c/sdw, `ssn/rdf/sosa.ttl` | 1 | 0.03 MB | 0.01 s | 15 | 28 | 20 | 1 | 0.04 MB | exact |
| W3C/OGC SSN with SOSA | w3c/sdw, `ssn/integrated/s*.ttl` | 5 | 0.14 MB | 0.06 s | 86 | 97 | 92 | 8 | 0.17 MB | exact |
| EDM Council FIBO, FND and BE | edmcouncil/fibo, `FND/` and `BE/` (RDF/XML) | 107 | 2.46 MB | 0.72 s | 658 | 533 | 1,006 | 1,149 | 1.24 MB | exact |
| EDM Council FIBO, all domains | edmcouncil/fibo, every module (191 RDF/XML files, `Metadata*`, `All*` and `About*` left out) | 191 | 12.12 MB | 6.0 s | 3,061 | 2,179 | 12,242 | none (12,706 individuals, over the 10,000 a package carries) | 4.36 MB | exact |
| schema.org 29.2 | schemaorg/schemaorg, `data/releases/29.2/schemaorg-current-https.ttl` | 1 | 1.07 MB | 0.59 s | 907 | 1,952 | 22,057 | 518 | 3.05 MB | exact |
| QUDT schema and units | qudt/qudt-public-repo, `src/main/rdf/schema/SCHEMA_QUDT.ttl`, `SCHEMA_QUDT-DATATYPE.ttl`, `vocab/unit/VOCAB_QUDT-UNITS-ALL.ttl` | 3 | 3.42 MB | 1.77 s | 228 | 100 | 3,214 | 3,673 | 2.24 MB | exact |

Before this round, SOSA arrived with no link (I48), no FIBO file could be read (I49) and FIBO's
modules lost their links one file at a time (I50, I55), schema.org's data types became object types
(I51) and its export was 20 MB that could not be read back (I52), FIBO's reference rows failed at
install (I58) and 52 of QUDT's classes had no key (I62).

## Through the whole platform

Through the routes, in a SQLite test database, with `ontology_cli.py`:

- schema.org: `add-model` (import, validate, publish, install of 907 types) takes 3.7 s. Then 5,000
  product pages, as web pages write them (`"@context": "https://schema.org"`, nested offers and
  sellers), go in with `rdf-records --model` and `load-records` (I53, I54, I57): 15,000 objects and
  10,000 links in about 15 s, and the health run over them takes 0.9 s. With 300 pages loaded the
  run scores 76 of 100, its warnings being the three types in use with no object view or policy (I61).
- FIBO FND and BE: `add-model --individuals` with the two folders installs 658 types and 1,149
  reference rows in 3.7 s.
- FIBO in full has 12,706 individuals, more than the 10,000 rows a package version carries, so
  the import reports TOO_MANY_INDIVIDUALS and carries none; `add-data` loads them as records into
  the installed types instead.
- QUDT schema and units: `add-model --individuals` installs 228 types and 3,673 units in 8 s.

## What the reports still say, and why

These notes remain, each for a reason in the file rather than a gap in the reader:

- `IMPORT_NOT_FOLLOWED` and `CLASS_NOT_IMPORTED`: FIBO imports OMG's Commons ontologies, which
  live in another repository; adding their files to the set removes both.
- `NO_ENDPOINTS` and `NO_DOMAIN`: properties declared with no domain or range and used in no
  restriction, or with `owl:Thing` as their domain; no class can be chosen for them.
- `DEPRECATED_CLASS`: SSN's older terms are marked `owl:deprecated`; a type here has no such status.
- `SEVERAL_VALUES`: a currency with two ISO numeric codes, a unit with two UDUNITS codes; the first
  in order is kept.
- `DATA_RANGE_DROPPED`: schema.org lets many properties hold text or an object; the link is kept.

## QUDT's SHACL schema

QUDT also publishes its schema as SHACL shapes with no OWL (`src/main/rdf/schema/shacl`, four
files, 0.36 MB). It imports in 0.2 s as 256 types, 134 links and 6,167 properties, and its Turtle
export reads back to the same manifest. Of its 53 `sh:or` unions, 23 are carried (I67): unions of
classes as a link to each, and unions of kinds of text as text. The other 30 are reported; 25 of
them are `qudt:NumericTypeUnion`, which allows text as well as numbers, so no one type here holds
its values. Of its 16 fixed values (`sh:hasValue`), the 14 that are text are carried.

## FIBO's individuals as objects

With all of FIBO installed (no `--individuals`), `add-data` with every module as input loads its
individuals as objects (I64): 11,599 records give 11,237 objects and 1,298 links in about 30
seconds, none failed. 13 records lack a value their type requires (a corporation without a legal
name) and 349 are of classes FIBO uses but does not define; both are set aside and named. Of
1,308 links, 10 are skipped and counted, each because one of its ends was set aside.

Until F2 (PLAN_EVALS_ROUND_2026-12-28) a link end took objects of its own type only, and 509 of
the 1,308 were skipped, 499 of them because an end was an object of a subclass of the link's end
type (a bank at a `Party` end), so 799 loaded. Since F2 an end takes its type or any type below it
in the project, as OWL reads a property's domain and range; re-measured on 28 December with the
same modules (`add-data`, every link row checked against the loaded objects afterwards): 1,298
load and the 10 left out all name an object that was set aside. The health run finds no link
joining the wrong types, before or after.

Those objects go back out with the installation's export (2.5 MB of Turtle, 1.2 s). Read back
against the package's own Turtle export, they give the same 11,237 records, each with the same
type and values, and the same 1,298 links (I65).

## SOSA's examples as data

The SOSA/SSN repository's examples (`ssn/integrated/examples/*-sosa.ttl` and
`sample-relations.ttl`), loaded one after another with `add-data --model sosa.ttl ssn.ttl` into a
project with SOSA and SSN installed (76 types):

| Example | Objects | Links | Set aside | Note |
| --- | --- | --- | --- | --- |
| apartment-134 | 8 | 5 | OWL-Time instants and intervals, QUDT values; one observation without a result time | `true` for a text result, loaded as text (I68) |
| dht22-deployment | 11 | 8 | none | |
| dht22 | 3 | 1 | one observation without a result time | |
| ice-core | 2 | 1 | one observation without a result time | the well drilling `…/WellDrilling/4578` fails: the sensor platform `…/DHT22/4578` already has the id `ssn:4578` (D8) |
| iphone_barometer | 5 | 5 | an OWL-Time instant, a QUDT value | |
| spinning-cups | 3 | 2 | none | |
| sample-relations | 3 | 0 | two classes the model does not define | |
| seismograph, tree-height | not read | | | the files use the prefix `ssn:` without declaring it |

## schema.org's own examples

schema.org's examples (`data/examples.txt` and the extension example files) hold 274 examples, of
which 138 have JSON-LD (the others say "This example is in microdata only"). Each was read and
turned into records against schema.org 29.2: 137 give 622 records and 411 links between them,
and one is refused because it names a remote context, which is never fetched. None fails
otherwise. The notes they raise: references through a property with no link in the model (52),
a boolean or number for a text property (24), several values of a one-value property (20) and
an individual of several types (5). Each example takes about 0.3 s, most of it reading the
model.

## SchemaStore's JSON Schemas

SchemaStore (`src/schemas/json`, 1,077 schemas for configuration files of every kind) is the
largest public set of JSON Schemas. Each was imported with the JSON Schema reader and its Turtle
export read back: 1,072 import (five are over the 5 MB input limit), as 13,371 types, 111,077
properties and 14,814 links, and none fails otherwise. 107 did not read back the same, because a
type and a link shared an id; since I70 all 1,072 do.

Its test files (`src/test`, 1,702 documents, each one configuration file of one schema) were
turned into records with their schema: 12 converted, because one document was taken for a map of
types; since I71, 1,463 of the 1,693 that are JSON do, as 13,598 records and 18,278 links. The
others have a root of `allOf`, `anyOf` or `oneOf`, or use only keys the root does not declare.

Since I72 an `allOf` composition is one type: the schemas give 14,269 types and 168,274
properties, 1,069 of the 1,072 read back from their export unchanged (Renovate's three export as
15 MB of Turtle each, over the 5 MB a file may be), and 1,544 of the test files convert.

SchemaStore end to end: every schema that has test files was installed into one project as a
package, and up to three of its test files were turned into records and loaded. 15 schemas
are refused at import (their root is a choice, `anyOf`, or a map of names, and declares no
type), and 35 test files do not convert (see above). Of the rest, 816 files load and two fail, both SpecIF
documents that give objects of two types one id (decision D8). Before I76, a schema with no
`title` gave records for a root type named `records`, which nothing had installed.

## The platform's own Pydantic models

Every Pydantic model in the platform's own `oms/app` package (751 of them), as Pydantic 2 writes
its JSON Schema (`model_json_schema()`), imports with the JSON Schema reader, and each one's
Turtle export reads back to the same manifest. The platform's whole OpenAPI description
(`app.openapi()`, OpenAPI 3.1, 744 schemas, 1.9 MB) imports in 0.1 s as 744 types and 61 links
(I73) and reads back from its 2.5 MB export unchanged.

## Public OpenAPI descriptions

The APIs.guru directory (`APIs/**/openapi.yaml`), one OpenAPI 3 description per provider, 487
files, each read as the CLI reads YAML (I74) and imported as a JSON Schema (I73): 8 are not YAML
the safe loader reads (four use a tag it has no constructor for, four have characters YAML
does not allow), four are over the 5 MB input limit, and the other 475 import, as 28,186
types, 166,916 properties and 21,123 links, none failing otherwise, and all reading back from
their Turtle export unchanged. Before I75, 114 gave no types, mostly because they declare their
request and response bodies inline in each operation and have no `components.schemas`; now 55
do.

The older Swagger 2.0 form keeps its schemas under `definitions`, which the reader already
read: 150 of the directory's `swagger.yaml` files (one per provider) give 149 that import, as
4,592 types and 4,380 links, all reading back unchanged; one uses a tag the safe loader refuses.

## How to repeat it

Each repository is public. Clone only the paths named above, for example

```
git clone --depth 1 --filter=blob:none --sparse https://github.com/edmcouncil/fibo
git -C fibo sparse-checkout set FND BE
python oms/ontology_cli.py add-model --input fibo/FND fibo/BE --package fibo --version 1.0.0 --project markets --namespace fibo --individuals
```
