# Midterm improvement plan · 24 December 2026 to 7 January 2027

24 December 2026 · Starting point `e51c117` (dev and master hold the same tree) · Branch `claude/ontology-interop`

Asked by Jeehoon on 24 December 2026: make a midterm improvement plan, then carry it out.
"Midterm" is taken here as the next two weeks. The plan serves the goal he set on
22 December: other projects can be added onto this platform, and the ontology works
correctly. The first working day (24 December) carries out as many items as it can, in
the order below; the rest stays in this document with its state.

## Where things stand

At the end of 24 December (UTC 12:37), P1 to P62 are on master through release PRs 70, 73,
77 and 81; P7 and P8 wait for decisions D5 and D6, and D2 to D9 wait for Jeehoon. The list
below is how things stood when the plan was written, kept as its starting point.


- Interchange (GOAL_ONTOLOGY_INTERCHANGE I1 to I21) is met. A model in OWL 2 + SHACL or
  JSON Schema becomes a package. A package installs into a project under a namespace. The
  model's data becomes objects and links, and an upgrade is checked against stored data.
- A package can declare dependencies, and install checks that they are installed. But a
  package cannot use a dependency's types. Validation refuses a link whose end is not one of
  the package's own types, and an action can change only the package's own types. So a second
  project's model cannot point at the first project's types, which is the usual reason to
  depend on a package at all.
- A new version can be published with any version number and any change. Nothing says
  whether 1.1.0 breaks what 1.0.0 promised. I14 refuses an install that breaks stored data,
  but a change that breaks callers, such as a removed property or a renamed type, is not
  named anywhere.
- Two K10 routes still repeat one statement per record. The fix is designed in
  [DESIGN_BATCHED_JOIN_AND_INTERVAL_CLOSE_2026-12-23.md](DESIGN_BATCHED_JOIN_AND_INTERVAL_CLOSE_2026-12-23.md)
  and waits for approval.
- Older goals list conditions as Open whose state has moved since they were written.
  (Correction after P5: this plan first gave R9 in GOAL_REPAIR as an example of a condition
  already met. It is not. `modeling_evaluation_ops` hashes nothing itself, but the metrics it
  thresholds are still made from a hash in `modeling._pseudo_metric`. R9 became item P7.)

## Items, in order

| # | Item | What it gives Jeehoon | Verified by | Needs his decision |
| --- | --- | --- | --- | --- |
| P1 | **Packages that use a dependency's types.** A link or an action mutation may name a type of a declared dependency. Validation checks that the dependency holds the type. Install resolves it to that dependency's installation in the same project. Export and import carry the reference as the dependency's IRI. | A second project's model can link to the first project's types: signals to the shared equities model, shipments to a shared warehouses model. Before, it had to copy them. | A new test: two packages, one depending on the other, installed into one project. Links across them are loaded and pass the health run. Also an export and import round trip with the same checksum, plus the refusals. | No |
| P2 | **What changed between two versions, and whether it breaks.** `GET /ontology-packages/{id}/versions/{a}/diff/{b}` lists added, removed and changed types, properties, rules, links and actions. Each change is classified as breaking or not. Publish refuses a breaking change that keeps the same major version, unless the caller says so. | He can see what an upgrade changes before installing it, and a version number means something to whoever installs it. | Tests for each kind of change and its classification, publish refusals, and the diff of two imported files. | No |
| P3 | **The two K10 speed fixes**, built as the design says, with tests that compare old and new results. | Stream joins and pipeline delivery stop running one statement per record. | Comparison tests and statement-count bound tests. | Answered 24 December: merge if tests pass. A comparison that differs from today's results beyond the design leaves the PR open |
| P4 | **One place for an object type's project (T11), on the read side.** Every module reads a type's project through one helper. The second spelling (`__manager.project_id`) is no longer read as a source of truth anywhere. | A type cannot belong to two projects depending on which screen reaches it, which matters once several projects share a platform. | The tenancy audits, plus a test that makes the two spellings disagree and checks every reader. | No for the read side. Removing the stored second spelling is a data migration: decision D3 |
| P5 | **Goal documents say what is true.** Re-check each Open condition in the goal documents against the code, mark the ones already met with their evidence, and name the next step of the rest. | The repo's own list of open work can be trusted when choosing the next round. | `audit_iteration_state.py` and `validate_docs_conformance.py`; each change names the code or test that shows it. | No |
| P6 | **Package data along with the model (if time remains).** A package version may carry reference data, such as a list of exchanges or currencies, which installs with the types. | A shared model can arrive with the rows every project needs, without a separate load. | A test that installs reference data and upgrades it. | No |
| P7 | **A model release is gated on measured metrics (R9).** Added 24 December after P5. Training stores placeholder metrics made from a hash; evaluating a submission on data computes real metrics and does not store them; release checks the placeholders. | A model cannot be released on numbers that were never measured. | A test that trains, is refused release, evaluates, and is released or refused by the measured value. | **Yes, decision D5.** The ModelOps screen has no step that evaluates a submission on data, so gating on measured metrics alone would stop every release that has an automatic check until that step exists |
| P8 | **A schedule trigger runs what it says it ran (R8, part d).** Added 24 December after P5. `POST /schedules/{id}/trigger` records a build with status `success` and runs nothing; `POST /schedules/{id}/run` evaluates the trigger condition and also runs nothing. | The schedule history stops showing builds that never happened. | A test that triggers a schedule and checks the run it records. | **Yes, decision D6.** What a build of a schedule's target should execute is a product choice the code does not make anywhere yet |
| P9 | **No stored copy of an object hands its values back (R16).** Added 24 December from P5. Of the 18 handlers the masking audit flags, two returned property values that another path had stored: an incident's linked objects and a decision checkpoint in a job. | A sensitive property stays hidden from a caller without `view_sensitive`, also through incidents and job reads. | `test_stored_object_values.py`. | No |
| P10 | **Read RDF/XML (I25).** Added 24 December. OWL 2 requires a conformant tool to read RDF/XML, and Protégé saves it by default; the reader took only Turtle and JSON-LD. | An ontology published as `.owl` or `.rdf` imports without converting it first. | `test_rdfxml_reader.py`: the same model in Turtle and RDF/XML gives the same graph and manifest. | No |
| P11 | **Strict bounds (I26).** Added 24 December. An import dropped SHACL's and JSON Schema's exclusive bounds, so "a price above zero" admitted zero. | A shared model's rules survive the import exactly. | `test_exclusive_bounds.py` across writes, health, exports, imports and diff. | No |
| P12 | **A code list in OWL arrives with its rows (I27).** Added 24 December. An import skipped every individual, so a currency list needed a second load. | Opting in turns the file's individuals into the package's reference data. | `test_package_reference_data.py`. | No |
| P13 | **Pattern flags (I28).** Added 24 December. An import dropped `sh:flags`, so a case-insensitive rule became case-sensitive. | A shared model's text rules survive the import exactly. | `test_pattern_flags.py`. | No |
| P14 | **OWL restrictions (I29).** Added 24 December. Protégé states cardinality with `owl:Restriction`; the importer read only SHACL, so such a model arrived with nothing required. | Ontologies written in Protégé keep their required properties and one-to-one links. | `test_owl_restrictions.py`, in Turtle and RDF/XML. | No |
| P15 | **Add a model with one command (I31).** Added 24 December. Bringing another project's model in took five calls. | The second and third projects come in with `add-model`. | `test_add_model.py`, through the app. | No |
| P16 | **Large models (I32).** Added 24 December. A 1,500-class model took 14 seconds to read. | Industry ontologies of thousands of classes can be imported. | `test_interchange_scaling.py` counts comparisons. | No |
| P17 | **Rules between two properties (I33).** Added 24 December. SHACL's sh:lessThan and its three siblings were dropped, and nothing here could say that an end follows a start. | Date ranges, valid-from and valid-to, and similar rules hold on every write and are counted on stored data. | `test_property_pairs.py`. | No |
| P18 | **SKOS code lists (I34).** Added 24 December. A code list in SKOS imported as nothing. | Currency, country and sector lists published in SKOS arrive as types with their rows. | `test_skos_schemes.py`, through `add-model`. | No |
| P19 | **OWL datatype restrictions (I35).** Added 24 December. Protégé's `xsd:integer[> 0]` and enumerated ranges arrived as plain text, silently. | A model's value rules arrive with it whichever of OWL or SHACL states them. | `test_owl_datatype_ranges.py`. | No |
| P20 | **OWL keys (I36).** Added 24 December. owl:hasKey was ignored both ways. | A model's identifying property arrives as the type's key. | `test_owl_keys.py`. | No |
| P21 | **Honest import reports (I37).** Added 24 December. Equivalent classes and property characteristics were dropped silently, and two property kinds were miscounted as data. | An import report lists everything the file said that did not arrive. | `test_import_reports.py`. | No |
| P22 | **Unique properties (I38).** Added 24 December. An LEI or ISIN could be held by two objects. | Identifiers stay identifiers on every write path. | `test_unique_properties.py`, including a batch in one transaction. | No |
| P23 | **Value rules in OWL terms (I39).** Added 24 December. The export stated rules in SHACL only. | Protégé and OWL reasoners see the same rules as SHACL tools. | `test_owl_datatype_ranges.py`, on the OWL triples alone. | No |
| P24 | **Import a model file from the screen (I40).** Added 24 December. Only the CLI could bring a file in. | Someone without a terminal adds another project's model. | Typecheck, build and the UI audits; no browser run here. | No |
| P25 | **List lengths and the registry's JSON Schema (I41).** Added 24 December. A list's length was exported with the wrong SHACL meaning and dropped by two imports. | Item counts on lists survive every format. | `test_list_lengths.py`. | No |
| P26 | **Write RDF/XML (I42).** Added 24 December. The export wrote Turtle and JSON-LD only. | Tools that read only RDF/XML take the platform's models. | `test_rdfxml_writer.py`, statement for statement against Turtle. | No |
| P27 | **Compact JSON-LD (I43).** Added 24 December. The JSON-LD export of a few hundred classes could not be imported back. | Exports in either text format round-trip at the same model sizes. | `test_jsonld_export.py`. | No |
| P28 | **One place for a dataset's project (T11, DataAsset side).** Added 24 December. Four modules read only the legacy marker, so a column-only dataset was "default" to them. | A project's models and monitors take its own datasets, and no other project's. | `test_asset_project_reads.py` scans every module. | No |
| P29 | **Licences (I44).** Added 24 December. A licensed model was flagged as unlicensed after import. | Reuse terms travel with a shared model. | `test_ontology_licence.py`. | No |
| P30 | **Deprecated terms (I45).** Added 24 December. A deprecated OWL property arrived active. | Old terms stay readable without being enforced. | `test_owl_deprecated.py`. | No |
| P31 | **Sub-properties (I46).** Added 24 December. A sub-property with no domain of its own was dropped. | FIBO-style models keep their specialised properties. | `test_sub_properties.py`. | No |
| P32 | **schema.org's loose domains (I48).** Added 24 December after importing SOSA. Its links arrived as nothing. | Sensor and IoT models (SOSA/SSN) arrive with their links. | `test_schema_includes.py`. | No |
| P33 | **FIBO's RDF/XML (I49).** Added 24 December after importing FIBO. Its entity abbreviations were refused. | FIBO modules can be read at all. | `test_rdfxml_entities.py`, with the refused shapes. | No |
| P34 | **Modular ontologies (I50).** Added 24 December after importing FIBO. Each module arrived without the classes of the others. | FIBO, and any model split over files, arrives whole in one version. | `test_model_file_sets.py`, through the route and the CLI. | No |
| P35 | **schema.org (I51).** Added 24 December after importing schema.org. Its data types became object types. | schema.org's vocabulary arrives with plain properties typed. | `test_schema_datatypes.py`. | No |
| P36 | **Class hierarchy in the export (I52).** Added 24 December after exporting schema.org. Every inherited property was written again on every subclass. | Large models round-trip at a seventh of the size. | `test_export_hierarchy.py`, three formats and a standard-only reader. | No |
| P37 | **schema.org's context (I53).** Added 24 December. Structured data from web pages was refused for naming schema.org's context. | Product, organisation and event data from pages comes in. | `test_jsonld_known_context.py`, with the network closed. | No |
| P38 | **Nested objects as records (I54).** Added 24 December. Only the top object of a page's data arrived. | Offers, sellers and addresses arrive with what holds them. | `test_nested_records.py`. | No |
| P39 | **A link per restricted subclass (I55).** Added 24 December after importing FIBO. Subclass restrictions were folded into the first class's link. | FIBO's roles and relations can be held between the right types. | `test_restriction_links.py`. | No |
| P40 | **Inverse restrictions (I56).** Added 24 December after importing SSN. Restrictions on an inverse property were dropped, and links that were made were reported as missing. | Import reports list only what was really left out. | `test_inverse_restrictions.py`. | No |
| P41 | **Data against a separate model (I57).** Added 24 December. Web data carries no model, so its references never became links. | Product, offer and seller data from pages arrives linked. | `test_records_with_model.py`, through the CLI. | No |
| P42 | **Reference rows checked before install (I58).** Added 24 December after installing FIBO with its individuals. A version passed validation and then failed at install. | FIBO's currencies and other code lists install with the model. | `test_reference_several_values.py`, `test_package_reference_data.py`. | No |
| P43 | **Objects out as RDF (I59).** Added 24 December. Data could come in from RDF but not go out. | A project's data under a shared model can be handed to another tool or platform. | `test_object_export.py`, a round trip through the records reader and masking. | No |
| P44 | **Health score with a large vocabulary (I61).** Added 24 December after loading schema.org data. A sound project scored 0. | The health score reflects the types a project uses. | `test_health_package_types.py`. | No |
| P45 | **A class's own `id` (I62).** Added 24 December after importing QUDT. 52 classes arrived with no key. | QUDT's units and quantity kinds can be installed and loaded. | `test_ontology_own_id.py`. | No |
| P46 | **All of FIBO (I63).** Added 24 December. One FIBO module grew past the size check once expanded, which refused the whole set. | The whole of FIBO can be one package. | `test_rdfxml_entities.py`, and the measurements in REAL_ONTOLOGIES_2026-12-24. | No |
| P47 | **FIBO's individuals as objects (I64).** Added 24 December. With all of FIBO installed, loading its individuals failed on files, names, several types and several values. | An ontology that ships its own data (FIBO's markets, currencies and countries) can be loaded into the project that installed it, in one command. | `test_records_from_modules.py`; FIBO: 11,237 objects and 799 links, none failed. | No |
| P48 | **Exported objects read back unchanged (I65).** Added 24 December, from exporting the FIBO objects loaded in P47 and reading them back. | A project's data can leave as RDF and come back as the same objects. | `test_object_export.py`; FIBO: 11,237 objects, all equal. | No |
| P49 | **Relative IRIs (I66).** Added 24 December; the last limit the interchange goal still named for its readers. | A file that names its terms relative to a base, as Protégé's and many published models do, reads as its authors meant. | `test_iri_resolution.py`, with every example of RFC 3986 section 5.4. | No |
| P50 | **SHACL unions (I67).** Added 24 December, from importing QUDT's SHACL-only schema. | A model published as SHACL shapes, as QUDT's is, keeps the links and value types its unions state. | `test_shacl_unions.py`; QUDT's SHACL schema: 23 of 53 unions carried, export reads back unchanged. | No |
| P51 | **SOSA's examples as data (I68).** Added 24 December, from loading the W3C SOSA/SSN examples against SOSA and SSN. | The examples a standard ships load as objects of the standard's types. | `test_records_from_modules.py`, and the table in REAL_ONTOLOGIES_2026-12-24. | No |
| P52 | **The records route's model (I69).** Added 24 December, from timing schema.org's examples against its model. | Data checked against a model of several files gets that model's links, and a page of data does not pay for reading the model again. | `test_records_from_modules.py`. | No |
| P53 | **SchemaStore's JSON Schemas (I70).** Added 24 December, from importing all of SchemaStore's schemas and reading each one's export back. | A project that starts from JSON Schema, the usual case for a Python or TypeScript codebase, gets a package that exports and reads back unchanged. | `test_link_iri_collision.py`; 1,072 of 1,072 schemas round-trip. | No |
| P54 | **One JSON document as records (I71).** Added 24 December, from converting SchemaStore's test files. | A project's configuration or API payloads load as objects without first being regrouped by type. | `test_jsonschema_documents.py`; SchemaStore: 1,463 of 1,693 test files convert (12 before). | No |
| P55 | **JSON Schema allOf (I72).** Added 24 December, from SchemaStore's schemas that write their root or their types with `allOf`. | A JSON Schema that models inheritance, as OpenAPI and most generators write it, becomes the types it describes. | `test_jsonschema_all_of.py`; SchemaStore figures in REAL_ONTOLOGIES. | No |
| P56 | **OpenAPI documents (I73).** Added 24 December. | A project that is a web service brings its model by its API description, which it usually already publishes. | `test_openapi_schemas.py`; the platform's own OpenAPI. | No |
| P57 | **YAML files (I74).** Added 24 December. | An OpenAPI description kept as YAML, the usual way, installs in one command. | `test_openapi_schemas.py` (8 checks). | No |
| P58 | **Inline API bodies (I75).** Added 24 December, from the public OpenAPI descriptions that gave no types. | A service whose API description defines its payloads in place still gives a model. | `test_openapi_schemas.py` (12 checks); APIs.guru figures in REAL_ONTOLOGIES. | No |
| P59 | **JSON data into its package (I76).** Added 24 December, from installing SchemaStore's schemas and loading their test files. | A project that brings JSON Schema and JSON data has both in one go, without renaming files by hand. | `test_jsonschema_documents.py` (15 checks); 801 SchemaStore test files load. | No |
| P60 | **List roots (I77).** Added 24 December, from the SchemaStore schemas that declared no type. | A list file, like a hooks or rules file, gets a model and its data loads. | `test_jsonschema_documents.py` (19 checks); six more SchemaStore schemas install. | No |
| P61 | **References beside properties (I78).** Added 24 December, from the SchemaStore test files that did not convert. | A configuration file whose schema extends a definition keeps every value. | `test_jsonschema_all_of.py` (17 checks); SchemaStore and Pydantic round trips unchanged. | No |
| P62 | **The share of a model that is sound (D9).** Added 24 December. Each health run reports `metrics.sound_share`, the share of types and link types with no error or warning; the score is unchanged until D9 is decided. | He can read how much of a large model is sound now, and compare the two numbers before choosing D9. | `test_ontology_health.py`; all of FIBO with its data reads 0.8996 beside a score of 0. | No |

Order and why: P1 and P2 come first because they finish what the 22 December goal started:
projects that depend on each other, and upgrades that say what they change. P3 is already
designed, so building it is quick work. Jeehoon approved it on 24 December ("Merge them if tests pass"). P4 removes a real
ambiguity between projects at low risk. P5 keeps the backlog honest for the next round. P6
is a larger feature that only makes sense after P1 and P2.

## Decisions for Jeehoon

| # | Decision | My recommendation | Why |
| --- | --- | --- | --- |
| D1 | Merge the two K10 speed fixes (P3) | Yes, once the comparison tests pass. **Answered 24 December: "Merge them if tests pass".** | The design keeps every emitted pair and every interval the same. The gain is on large batches. |
| D2 | Make interfaces per project | Yes, as an optional `project_id` on interfaces, where empty means shared by all projects as today **Answered 24 December: yes. Built:** migration 0071 adds the column; listing, reading, extending, implementing and link constraints only reach shared interfaces and the caller's project (`test_interface_projects.py`, 31 checks). | Interfaces are the one ontology resource every project shares, so a package cannot carry its own. Doing it needs a database migration. |
| D3 | Remove the second spelling of an object type's project (`__manager.project_id`) from stored rows | Yes, after P4 has run for a while. First copy it into the column where the column still says "default", then drop it. **Answered 24 December: yes, including deleting the label. Built:** migration 0072 copies the label into a column that says default, moves those types' objects, change history and the link types whose two ends now share the project, then drops the label. A row whose column and label name two different projects is kept as it is and listed by `oms/report_object_type_project_labels.py`. No write moves a type by its label, and package install and MCP refuse a label that differs from the owner (`test_object_type_project_reads.py`, `test_object_type_project_label_migration.py`). | Once nothing reads it, keeping it only risks disagreement. Removing it is a data migration. P4 found that about 94 reads use the column directly; they agree with the rule except for those legacy rows, which the copy settles. |
| D4 | What a required property's empty string means | Count `""` as present in the health run, as writes do, SHACL `sh:minCount` and JSON Schema `required` do. A type that wants non-empty text declares `min_length: 1`. **Answered 24 December: yes. Built:** the health run flags only a missing value (`test_health_decisions.py`). | The two disagree today. Changing writes would refuse data that is stored now. Changing the health run removes false findings. |
| D5 | How a model release gets measured metrics (P7) | Store the metrics that `POST /modeling/objectives/{id}/evaluate` computes on the submission, mark trained metrics as placeholders, and have an automatic check on a submission with only placeholders stay pending rather than pass or fail. Add an "Evaluate on data" step to the ModelOps screen in the same change. **Answered 24 December: yes. Built:** migration 0073; `metrics_source` and the measured evaluation are stored on the submission; an automatic check on placeholders stays pending; predictions sent by the caller need approve; ModelOps has an Evaluate on Data panel (`test_model_release_measured_metrics.py`, 62 checks). | Until then a release can pass on numbers derived from the objective's name. The cost is one more step before release. |
| D6 | What a schedule's manual trigger should do (P8) | Record the build as `TRIGGERED`, not `success`, until a schedule target is actually executed, and keep `success` for builds that ran. **Answered 24 December: yes. Built:** trigger and a satisfied run record `TRIGGERED`; metrics count `triggered` apart from `success`. | Today the schedule metrics count every manual trigger as a successful build. Changing the status changes those counts and one existing test. |
| D7 | Whether a query for a type should also return its subtypes | Yes, as an opt-in `include_subtypes` on object search and the object list, reading the `parents` a package version now records (I52); install would copy them onto the installed types. **Answered 24 December: yes. Built:** `include_subtypes` on the object list, the v1 list and object-set search; install copies `parents` (`test_include_subtypes.py`, 79 checks). | Since I52 a package keeps its class hierarchy, but the runtime treats every type alone: a FIBO `Party` list shows no `Person`. Returning subtypes by default would change what every existing query returns, so it should be asked for. The same question decides link ends: a link type's end takes objects of its own type only, so a link from a bank where the link names a party is skipped and counted, and of FIBO's 1,308 links between individuals 509 are skipped, for this or because an end was set aside (I64). |
| D8 | How an object loaded from RDF keeps its identity | Keep the id as today (the IRI's last segment, after the prefix) and record the full IRI on the object, so that a later load refuses to overwrite an object that came from another IRI and names both. **Answered 24 December: yes. Built:** an `iri_field` step option records `lineage.iri`; a load from another IRI with the same id is refused naming both; the CLI sets it when records carry `_iri` (`test_rdf_object_identity.py`). | A record's id is the last segment of its IRI. Within one file, two IRIs with one last segment are numbered apart (ID_COLLISION). Across files, or two loads, they are not: SOSA's examples name a well drilling `…/WellDrilling/4578` and a sensor platform `…/DHT22/4578`, both `ssn:4578`, and the second load fails with "belongs to another object type". Had both been of one type, the second would have overwritten the first without a word. Changing the ids instead (the IRI's path) would change every id already loaded. JSON data has the same question: SpecIF documents give a property class and a resource class one id, so two of SchemaStore's test files fail to load (I76). |
| D9 | How ontology health scores a large model | Score by the share of types and links without findings, weighted by severity, so the number says how much of the model is sound; keep the counts beside it. **Answered 24 December: yes. Built:** the score is 100 times the share of types and links without findings, an error weighing 1 and a warning 0.25, and a model with any finding scores at most 99 (`test_health_decisions.py`). All of FIBO with its 11,237 objects now scores 97, where it scored 0. | The score is 100 minus 12 for each error and 4 for each warning (`ontology_health.py`), so 25 warnings make it 0 whatever the model's size. All of FIBO installed with its 11,237 objects has no errors and 721 warnings (349 types with no description, 186 with no view, 186 with no policy) and scores 0, as would a model of 3,000 sound types with 25 undocumented ones. Changing the scale changes a number people may already watch, so it is asked rather than done. Meanwhile each run reports `metrics.sound_share` beside the score (P62): all of FIBO is 0.8996, 90% of its 3,061 types and 2,179 link types sound, while its score is 0. |

## How each round is delivered

On `claude/ontology-interop`. One PR into `dev` per round or group of rounds, merged when its
13 checks pass with no conflict. Then one tested PR from `dev` into `master`. P3 is the
exception only if a comparison test shows a difference the design does not describe: then its PR stays open and the difference is reported.

## State

| # | State | Where |
| --- | --- | --- |
| P1 | Done: I22 | `test_package_dependencies.py` (37 checks) |
| P2 | Done: I23 | `test_package_version_diff.py` (83 checks) |
| P3 | Done | `test_stream_join_batched.py` (1,074 checks), `test_object_interval_batched.py` (10 checks); suite-cost-regressions doc |
| P4 | Done (ObjectType) | `test_object_type_project_reads.py` (14 checks); GOAL_TENANCY T11 |
| P5 | Done | 31 Open conditions rechecked: T7 and G4 to G6 marked Met; counts corrected in T2 and R16; R9 and R13 notes corrected. The rest stay Open, and their next steps feed P7 and P8 |
| P6 | Done: I24 | `test_package_reference_data.py` (65 checks, including the OWL export of the rows as named individuals) |
| P7 | Done with D5 | `test_model_release_measured_metrics.py`, `test_submission_measured_metrics_migration.py` |
| P8 | Done with D6 | `test_streaming_schedules_ext.py`, `test_foundry_tools.py` |
| P9 | Done | `test_stored_object_values.py` (14 checks); GOAL_REPAIR R16 note |
| P10 | Done: I25 | `test_rdfxml_reader.py` (23 checks) |
| P11 | Done: I26 | `test_exclusive_bounds.py` (21 checks) |
| P12 | Done: I27 | `test_package_reference_data.py` (76 checks) |
| P13 | Done: I28 | `test_pattern_flags.py` (27 checks) |
| P14 | Done: I29, and I30 for the export | `test_owl_restrictions.py` (14 checks) |
| P15 | Done: I31 | `test_add_model.py` (10 checks) |
| P16 | Done: I32; the export of a large model is still over the 5 MB import limit (noted under Limits) | `test_interchange_scaling.py` (7 checks) |
| P17 | Done: I33. The property editor's constraint panel now sets strict bounds, pattern flags and the four pair rules (typechecked and built; not opened in a browser here) | `test_property_pairs.py` (46 checks) |
| P18 | Done: I34 | `test_skos_schemes.py` (9 checks) |
| P19 | Done: I35 | `test_owl_datatype_ranges.py` (10 checks) |
| P20 | Done: I36 | `test_owl_keys.py` (7 checks) |
| P21 | Done: I37 | `test_import_reports.py` (7 checks) |
| P22 | Done: I38, also read and written as SHACL's inverse-path idiom | `test_unique_properties.py` (23 checks) |
| P23 | Done: I39 | `test_owl_datatype_ranges.py` (12 checks) |
| P24 | Done: I40; not opened in a browser here | typecheck, build, inert-controls and truncation audits |
| P25 | Done: I41 | `test_list_lengths.py` (9 checks) |
| P26 | Done: I42 | `test_rdfxml_writer.py` (9 checks) |
| P27 | Done: I43 | `test_jsonld_export.py` (5 checks) |
| P28 | Done: T11 note | `test_asset_project_reads.py` (12 checks) |
| P29 | Done: I44 | `test_ontology_licence.py` (7 checks) |
| P30 | Done: I45 | `test_owl_deprecated.py` (5 checks) |
| P31 | Done: I46 | `test_sub_properties.py` (5 checks) |
| P32 | Done: I48 | `test_schema_includes.py` (6 checks) |
| P33 | Done: I49 | `test_rdfxml_entities.py` (11 checks) |
| P34 | Done: I50 | `test_model_file_sets.py` (13 checks); FIBO FND, 59 files: 453 types, 182 links |
| P35 | Done: I51 | `test_schema_datatypes.py` (7 checks); schema.org 29.2: 907 types, 1,952 links |
| P36 | Done: I52 | `test_export_hierarchy.py` (13 checks); schema.org export 20 MB to 2.9 MB |
| P37 | Done: I53 | `test_jsonld_known_context.py` (8 checks) |
| P38 | Done: I54 | `test_nested_records.py` (6 checks) |
| P39 | Done: I55 | `test_restriction_links.py` (7 checks); FIBO FND+BE 240 to 533 links |
| P40 | Done: I56 | `test_inverse_restrictions.py` (4 checks); FIBO false NO_ENDPOINTS notes 161 to 96 |
| P41 | Done: I57 | `test_records_with_model.py` (5 checks); 2,000 pages against schema.org in 0.6 s |
| P42 | Done: I58 | `test_reference_several_values.py` (3 checks); FIBO 1,149 reference rows install |
| P43 | Done: I59 | `test_object_export.py` (13 checks) |
| P44 | Done: I61 | `test_health_package_types.py` (3 checks); 15,000-object schema.org project 0 to 76 |
| P45 | Done: I62 | `test_ontology_own_id.py` (5 checks); QUDT schema: 228 types, all keyed |
| P46 | Done: I63 | `test_rdfxml_entities.py` (14 checks); FIBO 191 files: 3,061 types, 2,179 links in 6 s |
| P47 | Done: I64 | `test_records_from_modules.py` (18 checks); FIBO individuals: 11,237 objects, 799 links, 0 failed |
| P48 | Done: I65 | `test_object_export.py` (18 checks); FIBO objects exported and read back: 11,237 of 11,237 equal, 799 links |
| P49 | Done: I66 | `test_iri_resolution.py` (11 checks, 42 RFC 3986 examples) |
| Review 4 (P46 to P49) | Done | Seven defects found and fixed: a long IRI under a base took quadratic time (a 4 KB file, 17 s); text before a colon that is no scheme was dropped, merging nodes; a JSON array value was cut to one item; an individual of two classes could land on a class the package lacks; a link row could name a type its target's record lacks; a set of files could each grow to the expansion ceiling; set-aside records were deleted rather than kept. Also: each record file checked against its own kind of type. Tests in `test_iri_resolution.py`, `test_records_from_modules.py`, `test_rdfxml_entities.py` |
| P50 | Done: I67 | `test_shacl_unions.py` (8 checks); QUDT SHACL schema 256 types, 134 links, round trip exact |
| P51 | Done: I68; the identity question it raised is D8 | `test_records_from_modules.py` (24 checks); 7 of 9 SOSA examples are read: 35 objects and 22 links load, what they lack set aside, one file's well drilling refused (D8) |
| Review 5 (P50 and P51) | Done | Five defects found and fixed: a fixed value of another kind than its property made an enum no value met; a fixed value was applied before a later shape made the property a list; a union's alternatives and a class union's other constraints were dropped without a note; whole-number unions became decimal; a number written as text lost its digits. Tests in `test_shacl_unions.py` (14 checks) and `test_records_from_modules.py` (25 checks); QUDT's counts are unchanged |
| P52 | Done: I69 | `test_records_from_modules.py` (27 checks); a schema.org page 1.3 s to 0.1 s |
| P53 | Done: I70 | `test_link_iri_collision.py` (7 checks); SchemaStore: 1,072 imported, 1,072 round-trip (107 did not) |
| P54 | Done: I71 | `test_jsonschema_documents.py` (7 checks); SchemaStore test files 12 to 1,463 of 1,693 |
| Review 6 (P52 to P54) | Done | Six defects found and fixed: the records route's model read ahead ignored classes and links the data declares, and schema.org's two namespaces; a link exported under its own IRI was read back into a record as `link_env`; that IRI could meet a reference row's; a JSON document of nested sections alone, a `$ref` with an escaped name, and a list under a root property that a definition also names were not read as documents. The test of the model cache now counts the reads. Tests in `test_records_from_modules.py` (30), `test_link_iri_collision.py` (9), `test_jsonschema_documents.py` (10) |
| P55 | Done: I72 | `test_jsonschema_all_of.py` (9 checks); SchemaStore 14,269 types, 1,069 of 1,072 round-trip, 1,544 test files convert |
| P56 | Done: I73 | `test_openapi_schemas.py` (5 checks); the platform's OpenAPI: 744 types, 61 links, round trip exact |
| Review 7 (P55 and P56) | Done | Four defects found and fixed: a schema whose `allOf` parts share definitions took time exponential in its depth (a 2 KB file, hours), since each definition is now flattened once; a `required` that is not a list raised an error (a 500) or was read letter by letter; a part naming an alias of a definition added nothing; a list of one-part `allOf` references was no link. Tests in `test_jsonschema_all_of.py` (13 checks); SchemaStore's figures are unchanged |
| P57 | Done: I74 | `test_openapi_schemas.py` (8 checks) |
| P58 | Done: I75 | `test_openapi_schemas.py` (12 checks); 475 public APIs: 28,186 types, 55 with none (114 before) |
| Review 8 (P57 and P58) | Done | Five defects found and fixed: `parameters` that were not a list gave a 500; a YAML date key, an impossible time or a self-referring alias stopped the CLI with a traceback; a 256-byte YAML file of nested aliases wrote out to 58 MB and could exhaust memory; YAML 1.1 read `ON`, `NO`, `yes` and `off` as booleans (65 enums in public APIs); the report could name a body that a schema of the same name had replaced. Also: an export to a `.yaml` name is Turtle again. Tests in `test_openapi_schemas.py` (18 checks) |
| P59 | Done: I76 | `test_jsonschema_documents.py` (15 checks); SchemaStore end to end: 801 files load, two fail on shared ids (D8) |
| P60 | Done: I77 | `test_jsonschema_documents.py` (19 checks); SchemaStore import and round trip unchanged (1,072 and 1,069), 10 more types |
| Review 9 (P59 and P60) | Done: 4 defects fixed. A root named like a definition merged with it (now `<name>_root`); the records route capped package ids at 100 characters where packages allow 120; an enum of several kinds took 1 and 0 for true and false; such an enum exported with `type: object`, which no value meets | `test_jsonschema_documents.py` (23 checks) |
| P61 | Done: I78 | `test_jsonschema_all_of.py` (17 checks); SchemaStore 1,072 import and 1,069 round trip, 221 more properties; 751 Pydantic models and the platform's OpenAPI round-trip exactly |
| Review 10 (P61) | Done: no defect. Two minor effects, the same as for `allOf` before it: two definitions that each name the other beside their own properties merge in the order read, and a chain deeper than 64 merges partly | `test_jsonschema_all_of.py` (17 checks) |
| P62 | Done | `test_ontology_health.py` and the four health bounds tests; FIBO with its 11,237 objects: score 0, `sound_share` 0.8996 |
| Review | A separate reviewer read P13 to P26 and found six defects; all six are fixed with tests: duplicates set by an earlier update in the same transaction (I38), control characters in RDF/XML (I42), list lengths in OWL data ranges and optional lists turned required (I41), SKOS and unique-shape lookups that grew with the square of the file (I34, I38), and the panel guessing `.json` differently from the CLI (I40) | the tests named in each item |
| Review 2 | A separate reviewer read P27 to P38 and found six defects; all are fixed with tests: a run of comments before an RDF/XML root that made the DOCTYPE pattern take exponential time (I49), a CDATA marker in a comment that stopped entity expansion (I49), nested objects of two parents with the same local name merged into one record (I54), a licence that is not a writable IRI breaking the Turtle and RDF/XML export (I44), a key inherited down more than 64 levels naming an undeclared property and a type with no properties key gaining one (I52). Also from the review: list items named by position, schema.org's `id` and `type` aliases, plain-text `owl:deprecated \"true\"`, a body ceiling on the import routes (`app/body_limits.py`), and the panel no longer keeping a stale file | the tests named in each item; `test_model_file_sets.py` for the ceiling |
| Review 3 | A separate reviewer read P40 to P43 and found five defects; all are fixed with tests: https schema.org data lost its links and class names (I57), exported object ids came back percent-encoded (I59), a value RDF/XML cannot carry gave a server error instead of 422 (I59), reference-row validation refused null values that install accepts (I58), and a list of one came back as a single value (I59). Also: values a type does not allow are exported as text, decimals without exponents, a link cut-off is reported (`links_cut`), an inverse restriction needs a declared class and an object property, and `add-data` refuses a too-long default prefix or a non-empty records folder | `test_records_with_model.py`, `test_object_export.py`, `test_package_reference_data.py` |
