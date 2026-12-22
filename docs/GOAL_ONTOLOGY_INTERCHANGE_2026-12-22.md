# Goal · Other projects join through standard ontologies, and the ontology is checked against proven methods

22 December 2026 · Starting point 3e733a3 · Branch claude/ontology-interop

Stated by Jeehoon on 22 December 2026: improve the project so that other projects can be
added onto it, make the ontology work correctly, and research established ontology methods
where that helps.

## Where things stood

A package (`ontology_packages`) moved an ontology between projects on this platform and
nowhere else: its manifest is a format of ours. Bringing in a model from anywhere else meant
retyping it. The checks on an ontology were the platform's own -- the health run
(`ontology_health`, 16 finding codes), write-time property constraints
(`runtime.validate_object_properties`) and manifest validation (`_validate_manifest`) -- and
none was measured against a published method.

## Methods used

- **OWL 2** ([W3C Recommendation, second edition, 11 December 2012](https://www.w3.org/TR/owl2-overview/))
  for the model: classes, datatype properties with a domain and an XML Schema range, object
  properties, and functional / inverse-functional properties for cardinality. The overview
  lists Turtle among OWL 2's syntaxes.
- **SHACL Core** ([W3C Recommendation, 20 July 2017](https://w3.org/TR/shacl/)) for the rules a
  valid instance must meet. Its core constraints `sh:minCount`, `sh:maxCount`, `sh:datatype`,
  `sh:class`, `sh:minInclusive`, `sh:maxInclusive`, `sh:minLength`, `sh:maxLength`,
  `sh:pattern` and `sh:in` match the constraints a property here can declare. Its
  validation report (one `sh:ValidationResult` per failure, naming the focus node, path,
  value, source constraint component and severity) is the shape I3 adopts.
- **JSON Schema 2020-12** ([validation vocabulary, draft-bhutton-json-schema-validation-00](https://json-schema.org/draft/2020-12/draft-bhutton-json-schema-validation-00))
  for projects that never wrote OWL. Pydantic, FastAPI and most API tools emit it, and its
  `enum`, `const`, `minimum`, `maximum`, `minLength`, `maxLength`, `pattern` and `required`
  are again the platform's own value rules; `format` `date` and `date-time` name its two
  temporal base types.
- **Turtle** ([W3C Recommendation, 25 February 2014](https://www.w3.org/TR/2014/REC-turtle-20140225/))
  and JSON-LD as the two syntaxes, read and written without adding a dependency.
- **The OOPS! pitfall catalogue** ([oops.linkeddata.es/catalogue.jsp](http://oops.linkeddata.es/catalogue.jsp),
  María Poveda-Villalón et al.): 41 recurring modelling mistakes, P01 to P41, each graded
  critical, important or minor. Most concern OWL constructs this platform does not have
  (`owl:allValuesFrom`, property chains, symmetric or transitive properties, namespaces);
  I5 implements the ten that apply to object types, properties and link types.

## Conditions

| id | condition | state | evidence |
| --- | --- | --- | --- |
| **I1** | A package version exports as OWL 2 + SHACL in Turtle and in JSON-LD; the export is deterministic, and read back it is the same manifest with the same sha256 checksum | **Met** | `GET /ontology-packages/{id}/versions/{v}/export/rdf`, `oms/app/ontology_interchange.py`; `python oms/test_ontology_interchange.py` (round trip in both syntaxes) |
| **I2** | A file this platform never wrote (OWL, RDFS and SHACL, in Turtle or JSON-LD) becomes a valid package version; the standard triples alone carry every class, property, base type, required flag, value rule and link cardinality; whatever has no manifest form is reported, not dropped | **Met** | `POST /ontology-packages/{id}/versions/import-rdf`; the same test: standard-only import, a hand-written foreign model with subclasses, a union domain, an inverse pair and eight kinds of report note, then publish and install into another project with the imported pattern enforced on write |
| **I3** | Data already stored is checked against every declared value rule (enum, pattern, minimum, maximum, lengths), not only data written after the rule; the result is reported in SHACL's validation-report shape | **Met** | The health run adds `VALUE_RULE_VIOLATION`, counted per property and rule with the write path's meanings (archived properties not enforced), keeps up to 20 failing examples per kind, and `GET /ontology/health/runs/{id}/validation-report` renders the data findings as an `sh:ValidationReport`. The run also type-checks the local `number` type, which it had let through; `python oms/test_ontology_quality.py` |
| **I4** | Manifest validation rejects what install would get wrong: an unknown property base type, an invalid pattern, a primary key on a type that cannot be a key, duplicate link or action ids, an action mutation aimed at a type the package lacks, and a package naming itself as a dependency; an installed action's mutations point at the installed type | **Met** | `_validate_manifest`; install now rewrites `object_mutations[].object_type_id` to `<namespace>__<id>`, where it used to copy the source project's id so the installed action failed with "belongs to another project". A dependency cycle cannot form, because a version may name only published versions and those are immutable. Same test, which runs the installed action |
| **I5** | The OOPS! catalogue pitfalls that apply to this model are detected, each under its catalogue code and name: P03, P04, P07, P08, P21, P22, P23, P32, P35 and, for packages, P41 | **Met** | `oms/app/ontology_pitfalls.py`; package validation carries `pitfalls` beside its verdict without changing it; `GET /ontology/pitfalls?project_id=` scans a project. P13 (undeclared inverses) does not apply: a link type here is already traversable both ways. Same test |
| **I6** | Adding another project's model has a written path, from file to installed package, that a test runs end to end | **Met** | [ADDING_A_PROJECT.md](ADDING_A_PROJECT.md); `oms/ontology_cli.py import-rdf` / `export-rdf`; the HTTP half of `test_ontology_interchange.py` |
| **I7** | A JSON Schema, as Pydantic and most API tools emit it, becomes a valid package version: object definitions become object types, references to them links (an array of references many-to-many), value rules and formats carry over, Optional fields are not required, and what was guessed (the key) or left out (exclusive bounds, multipleOf, array sizes) is reported | **Met** | `POST /ontology-packages/{id}/versions/import-rdf` with `format: jsonschema`; `ontology_cli.py import-rdf --input model.schema.json`; `python oms/test_ontology_interchange.py` (a Pydantic-shaped trading signal model) |
| **I8** | The write path and the health run give the same verdict on a value, for every base type and every value rule | **Met** | They disagreed three ways: the run flagged a list or string in a `json` property that every write accepts, passed a string in a `geopoint` property that every write refuses, and `vector`, documented as a float array, was mapped to the runtime type `string`, so every vector write was refused. The run now asks the write path's own check, and `vector` maps to `array`. `python oms/test_ontology_type_agreement.py` compares both verdicts over every allowed base type and 18 kinds of value, and the six value rules. Where they still differ by design: the run counts an empty string as a missing required value, and a write does not |
| **I9** | The data in an RDF file, not only its model, can reach an installed type: each individual becomes an import-job record for its class, keyed like the imported properties, with references as the referenced record's id, without the conversion writing anything itself | **Met** | `POST /ontology-packages/rdf/records`, `ontology_cli.py rdf-records`; step 6 of [ADDING_A_PROJECT.md](ADDING_A_PROJECT.md). `python oms/test_ontology_interchange.py` converts a portfolio file's individuals and starts an import job with them |
| **I10** | A model with no declared key installs as types that have one, and the health run finds a key wherever an install or the versioning import wrote it | **Met** | Round 7, 23 December. An OWL class names its individuals by IRI, which no property holds, so every imported class had no key and the health run failed each installed type with `MISSING_PRIMARY_KEY`. The schema import now adds `id` (the individual's local name, which is what a record's `id` holds) as the key of a class that declares none and has no `id` property, and reports `KEY_ADDED`; a class that already has `id` is left alone and reported `NO_PRIMARY_KEY`. The run also read the key only from a type's profile, while an install with no profile writes it into `__manager`, where capture and the pipeline builder already read it. `python oms/test_second_project_end_to_end.py` |
| **I11** | References between individuals reach the installed link types, not only the record values | **Met** | The record conversion now also returns `links`: one list of `source_id`/`target_id` rows per link type of the file's model, ready for a pipeline's `link_objects` step. An inverse property lands on the one link type the import made of the pair, ends swapped; an individual of a subclass takes its superclass's links; a reference the model has no link type for is reported `LINK_NOT_IN_MODEL`. Two IRIs with the same local name used to overwrite each other's record; the second is now numbered and reported `ID_COLLISION`. Same test |
| **I12** | A second project can install the same package and load the same individuals beside the first | **Met** | Object ids are unique across the platform, so the second load failed with "belongs to another project". The conversion takes `id_prefix`, applied to ids, references and link rows alike, and that failure now says to use it or a `namespace_id` step. Same test: two projects, each with its own four objects and two links, each passing the health run with no error |
| **I13** | The integrity check (`GET /ontology/validate`) accepts every pipeline operation the executor runs, and still reports one it does not | **Met** | The check kept its own list of eleven operations and reported `join`, `union`, `dedupe`, `cast`, `aggregate`, `rename`, `sort`, `limit`, `namespace_id` and their aliases as errors, though the executor runs them. Both now read `runtime.PIPELINE_OPERATIONS`. Same test |
| **I14** | Upgrading an installed package never silently leaves stored objects failing their type's new rules; what an upgrade does to stored data can be seen before it is applied | **Met** | Round 8. An install over a populated type now checks every stored object, 500 a query, against the new schema and the old one, and refuses with 409 when it would break objects that were valid, unless `allow_invalid_objects` is set; objects already failing are counted apart and never block. `POST /ontology-packages/{id}/versions/{v}/install/preview` applies the install and rolls it back, returning the same impact: objects broken, with up to five examples per type, values left in properties the new version drops, and resources the previous version had that this one leaves in place. Every install now returns its impact. `python oms/test_second_project_end_to_end.py` |
| **I15** | A project whose model is JSON Schema brings its JSON data in the same way, nested objects and all | **Met** | Round 9. `POST /ontology-packages/json/records` and `ontology_cli.py json-records` read data as `model_dump()` writes it against the schema: a nested object becomes a record of its own type and a link row, a key in place of one becomes a link row alone, records are named exactly as the schema import named them, and `id_prefix` applies as in I12. Each record carries its object id as `_object_id`. A JSON Schema type with no key the import can guess now gets `id`, as OWL classes do (I10), and an object with no key value gets a stable id from its content, so converting the same data twice gives the same ids. Same test: a Pydantic-shaped signal model with nested tickers and sources, loaded into a project that passes the health run with no error |
| **I16** | An installed type enforces the installed version's schema, whatever the version's manifest says about profiles | **Met** | Round 10. Once a type has a profile, writes read its schema from the profile. Installing a version with no profile over one that had a profile updated only the type's column, so writes went on enforcing the earlier version's rules: a new required property or enum was silently ignored. And a manifest whose profile named no properties installed a type with an empty schema, which accepts anything. Install now gives the profile the version's properties in both cases; rollback already restores the earlier profile. Same test |
| **I17** | The health run checks stored links by the same rules the write path enforces | **Met** | Round 11. The write path refuses a second target for one source on a `MANY_TO_ONE` link type, and a link whose ends are not the link type's end types; the health run checked neither, so data stored before a change, or by a writer that skipped the check, passed. It now counts `MANY_TO_ONE` violations under `CARDINALITY_VIOLATION`, reads the cardinality case-blind as the write path does, and adds `LINK_END_TYPE_MISMATCH`, counted per link type in one grouped read. `python oms/test_ontology_health_link_bounds.py`, whose corpus and reference algorithm now include both |

## Limits

The Turtle reader covers the grammar's statements, prefixes (both spellings), base IRIs,
prefixed names, blank-node property lists, collections and every literal form. It does not
resolve relative IRIs with the full RFC 3986 algorithm, and it does not read RDF/XML, the
one syntax OWL 2 requires of conformant tools; a file in RDF/XML has to be converted first.
Input is limited to 5 MB and 64 levels of nesting because the caller chooses the file.
