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

## Connect another project's output file

A project that writes its results to a file (a signal as JSON, a table of levels as CSV, a
fund's holdings) joins with one command per file and then stays current on its own. This needs
no package and no schema: the file's columns become the type. The goal of
[PLAN_FILE_SOURCES_2027-01-01](PLAN_FILE_SOURCES_2027-01-01.md).

```
python oms/ontology_cli.py add-source --file ../rates/signals/rate_signal.json --project markets
python oms/ontology_cli.py add-source --file ../levels/levels.csv --project markets
python oms/ontology_cli.py watch --project markets
```

`add-source` reads the file on your machine and sends its content; the server never opens a
path. It makes a **file source** (its id is the file's name, or `--id`), the type when none
exists (named like the source, or `--type`), and loads every row as an object. CSV, JSON and
JSON Lines are read (`--format` when the extension does not say). What it works out, and
what to do when it guesses wrong:

- **Column types** come from the values: whole numbers, decimals, true/false, text, and
  nested values as `json`. In a CSV an empty cell is no value, and `007` stays text. An
  unnamed first column, as pandas writes an index, is called `index`.
- **The key** says which row is which object, so that tomorrow's file updates the same
  objects. It is `id` when there is one; otherwise the fewest text columns that tell the rows
  apart, with a date column always in it (a file of today's values keeps one object per day),
  then whole-number columns if text is not enough, never a decimal. A file whose rows no set of
  columns tells apart is keyed by row position, and the answer says so. Give your own with
  `--key ticker,date`. The key is kept with the source, so a later file that breaks it is
  refused rather than guessed at again.
- **Record sets inside a JSON file.** A module's output is often one object: a few fields about
  the run, then its results as a list (`"history": [...]`), as records keyed by name
  (`"contracts": {"sp500": {...}, "vix": {...}}`) or as a table by columns
  (`"bars": {"fields": [...], "rows": [[...]]}`). The object's own fields are one record; each
  record set becomes a child source, `<id>_<field>`, with its own type and key, loaded by the
  same command. Records keyed by name get the name as a `key` column, and that is their key. A
  file that is itself records keyed by name is read as that table. An object whose parts differ
  (settings) stays one value. `--records-path a.b` reads just one part instead.

Then `sync-source --id levels` loads the file again, or `watch --project markets` does it for
every source whenever its file changes (it looks every 10 seconds, `--interval`; `--once`
looks once). A child is synced with its parent, and a record set that appears in a later file
becomes a new child then. What a sync does:

- a changed row updates its object in place, with the old values kept in the object's history;
- a new row creates an object; a row that is gone **retires** its object (kept, no longer
  returned to agents, Logic or searches; `get_object` says it is retired); a row that comes back
  reactivates it;
- the same content again writes nothing (`UNCHANGED`);
- a file with a repeated key, or a value the type refuses, changes nothing and names the rows;
  a file loads whole with its children, so a part that fails leaves every part as it was;
- a type the source made gains a new column, and a column whose values changed kind widens
  (whole number to decimal, anything else to `json`). A type that existed before is never
  changed: columns it does not declare are named as ignored.

A file a module publishes rather than keeps on your machine, such as one its GitHub Actions
job commits, is connected from where it is published; the command line fetches it, and the
address is what `watch` looks at:

```
python oms/ontology_cli.py add-source --github octo/rates/signals/rate_signal.json --project markets
python oms/ontology_cli.py add-source --url https://example.org/levels.csv --project markets
```

`--github OWNER/REPO/PATH` (and `--ref` for a branch, tag or commit) reads the file through
GitHub's API, with `GITHUB_TOKEN` or `GH_TOKEN` from the environment when set, so a private
repository works; the token stays on your machine and the platform keeps only
`github:OWNER/REPO:PATH`. `--url` takes a public https address; one with a `?query` or a
`user:password@` is refused, because that is where links carry their tokens. `watch` asks each
such file every minute (`--remote-interval`) whether it changed, with its ETag, so a look that
finds nothing new costs a 304 and no sync.

`watch` is a process you start and stop, like the worker; nothing runs on its own inside the
server. While the platform does not answer (a restart), `watch` prints `SERVER_UNREACHABLE` once,
keeps looking, prints `SERVER_BACK` and loads what changed meanwhile. To keep it running without
a terminal open, let the machine's service manager start it. It reads `ONTOLOGY_BASE_URL` and
`ONTOLOGY_TOKEN`, and `GITHUB_TOKEN` for private GitHub files. On Linux, a user unit (save as
`~/.config/systemd/user/ontology-watch.service`, then `systemctl --user enable --now
ontology-watch`):

```
[Unit]
Description=Keep connected files current in Ontology Platform

[Service]
WorkingDirectory=%h/Ontology_Platform
EnvironmentFile=%h/.config/ontology-watch.env
ExecStart=/usr/bin/python3 oms/ontology_cli.py watch --project markets
Restart=on-failure

[Install]
WantedBy=default.target
```

On macOS, a LaunchAgent in `~/Library/LaunchAgents` with the same command as its
`ProgramArguments`, `RunAtLoad` and `KeepAlive` does the same. Keep the file with the tokens
readable by you alone (`chmod 600`). `DELETE /file-sources/{id}` disconnects a file and its children and retires their
objects (`?retire_objects=false` leaves them). The routes are `POST /file-sources`,
`GET /file-sources?project_id=`, `GET /file-sources/{id}` and `POST /file-sources/{id}/sync`;
a reader of the project may list them, and syncing needs edit.

### Files that name each other's rows are linked

Each connected file is a type of its own. When one file's column names the rows of another, the
platform links them, so an agent can go from a trade decision to the chart levels and the fund
holdings of the same ticker with `search_around` ([PLAN_FILE_SOURCES_2027-01-02](PLAN_FILE_SOURCES_2027-01-02.md)).
A link is made when file B is keyed by one column and file A has a column of the same name, or of
the same kind (a ticker: `ticker`, `symbol`, `Sym`; a date, by its name or because every value is
one), and at least half of A's values are keys of B. A file keyed by a generic name (a JSON object
keyed by ticker keeps its names in `key`) is matched from A's columns named like a ticker, a code,
a name or a date, and then two values must agree, so one value that agrees by chance links
nothing. Dates meet on the day. A list inside a JSON file that is one record is linked to that
record. The link type's id says what it joins: `levels__ticker__decision`.

Links follow the files: each load that changes something, and each disconnect, works them out
again in the same transaction, so a row that is gone takes its links with it and a new row gains
its own. Link types made by hand are never touched. `ONTOLOGY_FILE_SOURCE_LINKS=off` on the
server makes none. `GET /file-sources/links?project_id=` lists them, and so does the Connected
files panel. An agent with a model sees them in its retrieved context: each row carries the row
its link names (`linked`) and the first rows that name it (`linked_from`). That context starts
from the question: the rows whose values hold its words (a ticker, a fund, `SELL`) come first.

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
   `POST /pipelines {"id": "depot_Warehouse_map", "display_name": "Warehouses", "project_id": "depot", "input_asset_id": "depot_Warehouse", "steps": [{"operation": "map_to_ontology", "object_type_id": "lg__Warehouse", "object_id_field": "id"}]}`
   (`id` and `display_name` are required; a pipeline's id is unique across the platform)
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

## Being told when something happens: webhooks

A project that should react to this platform -- a trading module that wants a signal the moment
an action applies, rather than polling -- receives a **live webhook**: a signed HTTP POST,
retried until it lands (A3 of [PLAN_AIP_ROUND_2026-12-25](PLAN_AIP_ROUND_2026-12-25.md)).

1. Choose a secret and give it to both sides. On this platform it lives only in the
   environment, as `WEBHOOK_SECRET_<PROJECT>_<NAME>`, where `<PROJECT>` is the webhook's project
   id upper-cased with `_` for every character that is not a letter or a digit (project
   `trading` and name `MODULE`: `WEBHOOK_SECRET_TRADING_MODULE`; project `risk-desk`:
   `WEBHOOK_SECRET_RISK_DESK_<NAME>`). A webhook can only name a variable made for its own
   project, checked when it is saved and before every send, so one project cannot sign with
   another's key. The webhook stores the variable's name, never the value, and the API never
   returns it.
2. Create the webhook in your project (`edit`):
   `POST /connections/webhooks` with `{"project_id": "trading", "display_name": "Trading module",
   "mode": "side_effect", "live": true, "url": "https://trading.example.net/hooks/ontology",
   "secret_ref": "WEBHOOK_SECRET_TRADING_MODULE"}`. `POST /connections/webhooks/{id}/ping` sends a
   `webhook.ping` to check the receiver.
3. Say what it hears: an action type's side effect `{"type": "webhook", "webhook_id": "<id>"}`
   sends `action.applied` when the action applies; an event subscription with
   `"target": {"type": "webhook", "webhook_id": "<id>"}` sends each matching event as it is
   written, named by its event type (for example `pipeline.failed`).

Every delivery is a JSON body `{"id", "event", "project_id", "webhook_id", "created_at", "data"}`
with these headers:

| Header | Holds |
| --- | --- |
| `X-Ontology-Event` | the event type, as in the body |
| `X-Ontology-Delivery` | the delivery id; the same on every retry, so deduplicate on it |
| `X-Ontology-Timestamp` | seconds since the epoch when this attempt was signed |
| `X-Ontology-Signature` | `sha256=` and the hex HMAC-SHA256, keyed by the secret, of `<timestamp>.<raw body>` |

Verify before you trust it, on the raw bytes as received (not re-serialised JSON), and refuse
an old timestamp so a captured request cannot be replayed:

```python
import hashlib, hmac, time

def verify(secret: str, headers, raw_body: bytes, tolerance_seconds: int = 300) -> bool:
    timestamp = headers["X-Ontology-Timestamp"]
    if abs(time.time() - int(timestamp)) > tolerance_seconds:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + raw_body,
                                    hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, headers.get("X-Ontology-Signature", ""))
```

Answer any 2xx once the event is stored. Anything else -- another status, a redirect, a
timeout -- is retried after 30 s, 60 s, 120 s, ... (at most an hour apart) up to
`WEBHOOK_MAX_ATTEMPTS` (5), then the delivery is dead-lettered.
`GET /connections/webhooks/{id}/deliveries?status=dead_letter` (`view`) lists deliveries with
every attempt; `POST .../deliveries/{delivery_id}/redeliver` (`edit`) sends a dead letter again.
A reader without `view_sensitive` sees `***` in a delivery's payload wherever the action log
would mask it (a parameter written into a sensitive property), and in every value of a
side-effect request that a parameter filled. The receiver always gets the real values.
The first attempt is made inside the request that caused it, within
`WEBHOOK_INLINE_TIMEOUT_SECONDS` (2) a try and `WEBHOOK_INLINE_BUDGET_SECONDS` (10) for all of a
request's tries; what is left stays queued, and retries are made by a worker with the
`webhook.deliver` capability (`POST /connections/webhooks/workers/run-next`). One
`invoke-side-effect` call takes at most 100 parameter sets. An event is pushed only to the
webhooks of the project it names: one recorded without a project is kept in `default` but never
pushed to `default`'s webhooks.

Where deliveries may go: in production only `https` URLs whose host matches
`WEBHOOK_ALLOWED_HOSTS` (comma-separated, `*` patterns; empty allows none), and nowhere that
resolves to an address that is not globally routable (private, loopback, link-local, the shared
`100.64.0.0/10` range, reserved and the like) unless `WEBHOOK_ALLOW_PRIVATE_NETWORKS=true`
(for a receiver on the same machine or network in development). The connection is made to an
address checked as it connects, so a name cannot pass the check and then resolve elsewhere;
behind a forward proxy (`HTTP(S)_PROXY`) the proxy resolves the name, so restrict the proxy's own
egress there. An attempt is over within `WEBHOOK_TIMEOUT_SECONDS` (10) in all, and at most
`WEBHOOK_MAX_RESPONSE_BYTES` (256 KB) of the answer is read. A webhook without `live` is
unchanged: it answers from its stored mock response and sends nothing.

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

## Use the Python client

Once the types are installed, the other project reads and changes them from Python with one
generated file that needs nothing but the standard library (A6 of
[PLAN_AIP_ROUND_2026-12-25](PLAN_AIP_ROUND_2026-12-25.md)).

1. Give the project a token. An administrator creates a service account and a token scoped to
   the project: `POST /admin/service-accounts {"id": "depot-bot", "display_name": "Depot bot", "organization_id": "<org>"}`,
   then `POST /admin/tokens {"principal_type": "service_account", "principal_id": "depot-bot", "scopes": ["project:depot:view", "project:depot:execute"]}`.
   The answer's `token` is shown once. Leave out `execute` for a client that only reads.
2. Generate the client with that token:
   `curl -s -X POST http://localhost:8000/api/v1/osdk/generate-client -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"language": "python", "project_id": "depot"}' | python -c "import json,sys; open('ontology_client.py','w').write(json.load(sys.stdin)['python_client'])"`.
   The file covers the types, links, actions and functions the token sees in that project;
   another project's never appear in it. Generate it again after the ontology changes.
3. Use it:

```python
from ontology_client import Client, ClientError

client = Client("http://localhost:8000", token=TOKEN, project_id="depot")
page = client.shipment.where(status="open", weight={"gt": 10}).fetch_page(page_size=50)
for shipment in page:
    print(shipment.object_id, shipment.weight)
more = client.shipment.where(status="open").fetch_page(50, page.next_page_token)  # None on the last page
one = client.shipment.get("shp-1")            # by object id
trucks = one.links("carried_by")              # the objects at the other end of a link type
total = client.shipment.aggregate("sum", "weight")   # count, sum, avg, min, max
try:
    client.apply_action_close_shipment(shipment_id="shp-1")
except ClientError as exc:                    # exc.status 403 when the token may not execute
    print(exc.status, exc.detail)
client.run_function_open_count()              # an ontology function's output
```

Each object type is a property of `Client` named after its id, objects come back as a typed
dataclass per type, each action is `apply_action_<id>` and each function `run_function_<id>`.
An id or property that is not a Python name is renamed (`weight-kg` becomes `weight_kg`, `class`
becomes `class_`) and the original is kept for the calls. The client calls the platform's own
routes under `/api/v1`: `POST /object-sets/search`, `GET /objects/{type}/{id}`,
`POST /object-sets/aggregate`, `POST /object-sets/search-around`, `POST /actions/execute` and
`POST /ontology-functions/{id}/run`. `python oms/test_python_client.py` generates one for a
small ontology and runs every call against the app.

## Use the TypeScript client

The same route writes the client in TypeScript too: one `.ts` file with no imports, which needs
only the built-in `fetch` (Node 18 or later, or a browser). Ask for `"language": "typescript"`
(or leave `language` out, which answers both); the file is under `typescript_client`, its name
(`ontology_client.ts`) under `typescript_client_filename`. The older per-type `sdk[].typescript`
strings are still in the response, unchanged; they are declarations only and do not compile.

1. Give the project a token, as in step 1 of the Python client.
2. Generate the file:
   `curl -s -X POST http://localhost:8000/api/v1/osdk/generate-client -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"language": "typescript", "project_id": "depot"}' | python -c "import json,sys; open('ontology_client.ts','w').write(json.load(sys.stdin)['typescript_client'])"`.
   It covers the types, links, actions and functions the token sees in that project, and
   nothing of another project's. Generate it again after the ontology changes.
3. Use it:

```typescript
import { Client, ClientError } from "./ontology_client";

const client = new Client("http://localhost:8000", TOKEN, { projectId: "depot" });
const page = await client.shipment.where({ status: "open", weight: { gt: 10 } }).fetchPage({ pageSize: 50 });
for (const shipment of page.data) {
  console.log(shipment.objectId, shipment.properties.weight);   // number | null | undefined
}
const more = await client.shipment.fetchPage({ pageSize: 50, pageToken: page.nextPageToken }); // null on the last page
for await (const s of client.shipment.iterate(100)) { /* every object, a page at a time */ }
const one = await client.shipment.get("shp-1");                // by object id
const trucks = await one.links("carried_by");                   // typed: the type at the other end
const total = await client.shipment.aggregate("sum", "weight"); // count, sum, avg, min, max
try {
  const result = await client.applyAction_close_shipment({ shipment_id: "shp-1" });
  if (result.requiresApproval) {
    // Nothing changed yet: run it again with { approvalRequestId: result.approval_request_id }
    // once that approval request is approved.
  }
} catch (error) {
  if (error instanceof ClientError) console.log(error.status, error.detail); // 403 without execute
}
const counted = await client.runFunction_open_count();          // the function's output
```

Each object type is a getter of `Client` named after its id (`client.objects("shipment")` does the
same, and takes an id the file does not know); objects carry `objectId`, `objectTypeId`,
`projectId` and `properties`, typed per type: a required property is its type, any other is
optional and may be null. Each action is `applyAction_<id>(params, {idempotencyKey,
approvalRequestId})` with its parameters typed and required as the action declares them, and
returns the server's answer plus `requiresApproval`; each function is `runFunction_<id>(inputs)`,
typed when the function declares an input schema. A refused call throws `ClientError` with the
HTTP `status` and the server's `detail`. Property and parameter names keep their own spelling
(`properties["weight-kg"]`); an id that names a getter or a method is renamed as in the Python
client (`order-line` becomes `order_line`, `class` becomes `class_`, a leading digit gets a
prefix), and the type names are the id in PascalCase (`OrderLine`, `OrderLineProperties`,
`OrderLineObjectSet`). Pass `{ fetch }` to the constructor to use another HTTP client, and
`{ timeoutMs }` to change the 30-second limit.

`python oms/test_typescript_client.py` generates one for a small ontology with awkward and hostile
names, checks it with `tsc --strict` (ES2020, the DOM library, stricter flags, and Node's own types),
compiles a driver whose wrong calls must fail to type-check, and runs it with node against the app
to list, get, aggregate, follow links, apply actions (one that needs approval) and run functions.
It uses `frontend/node_modules/.bin/tsc` and `node`, and skips those checks, saying so, when they
are missing.

## Connect a language model

Agents and the AIP Logic "Use LLM" block can ask a real model, which answers by calling five
ontology tools as the person who asked (A1 of [PLAN_AIP_ROUND_2026-12-25](PLAN_AIP_ROUND_2026-12-25.md)).
Any service that speaks the OpenAI chat-completions API works: a local Ollama or llama.cpp server,
or a hosted one. Nothing calls out until an administrator creates a provider and enables it.

1. Put the provider's key in the environment of the platform, for example
   `export OLLAMA_KEY=ollama` (Ollama ignores the value, but a provider always names one). The
   provider stores the variable's name, never the value.
2. A model on your own machine or network is a private address, refused by default; allow it with
   `MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS=true`. Without it only globally routable addresses are
   reached, and each connection goes to an address checked as it connects (through a forward
   proxy, the proxy resolves the name). In production also list the hosts a provider may
   reach in `MODEL_GATEWAY_ALLOWED_HOSTS` (comma-separated, `*` patterns).
3. Create the provider in your project (`administer`):
   `POST /models/gateway/providers` with `{"id": "local-llama", "project_id": "depot", "display_name": "Local Llama",
   "provider_type": "openai_compatible", "base_url": "http://localhost:11434/v1", "secret_ref": "OLLAMA_KEY",
   "allowed_models": ["llama3.1"], "configuration": {"external_calls_enabled": true, "default_model": "llama3.1"}}`.
   Without `"external_calls_enabled": true` it is never called. Add `"agent_default": true` to
   `configuration` for every agent in the project that names no provider of its own to use it.
   The same can be done on a screen: ModelOps → **Language Models** lists a project's providers,
   creates, edits and disables one, shows its secret by the variable's name only, sends a test
   request through `POST /models/gateway/infer` and lists the provider's recent gateway runs,
   makes one the project's agent default, and creates a model agent on a provider. Its routes are
   `PATCH /models/gateway/providers/{id}` (name, URL, secret variable, models, policy,
   configuration, `status` `ACTIVE` or `DISABLED`; the type and project stay, and configuration
   keys the list hides are kept) and `POST /models/gateway/providers/{id}/agent-default`
   (`{"enabled": true}` marks this provider and clears the mark on the project's others;
   `false` clears it), both `administer` in the provider's project.
4. Point an agent at it: `PUT /aip/agents/{id}/tools` with the agent's tools and
   `"model_provider_id": "local-llama"` (and `"model_name"` to override the default model).
   `POST /aip/agents/{id}/invoke {"prompt": "Which shipments are late?"}` then answers in words,
   with `citations` (the objects, functions and approval requests the tools used), `tool_calls`,
   `proposed_actions` and `llm` (provider, model, `gateway_run_id`, rounds, why it stopped). An
   agent with no provider, or one that does not call out, keeps its keyword selection.
   A follow-up carries the conversation so far as `history` (H4), oldest first:
   `{"prompt": "And which of those is oldest?", "history": [{"role": "user", "content": "Which
   shipments are late?"}, {"role": "assistant", "content": "s-17 and s-21 [s-17] [s-21]."}]}`.
   The model reads those turns between its instructions and the prompt, as words only: roles are
   `user` or `assistant` and nothing else (no tool calls), at most 20 messages (ten questions with
   their answers) and 8,000 characters in all, or 422. The answer says `history_used`; a keyword
   agent answers the prompt alone (`history_used: false`, with `history_note`), and the queued
   `/invoke/async` refuses history. The run keeps the turns (the trace's request shows
   `history_turns` and them; the audit log only the counts). A cleared caller's turns, in a project
   with sensitive properties, read as hidden to anyone not cleared, since an earlier answer may have
   quoted a sensitive value. Saving the run as an eval case copies them, and a model-mode eval case
   may carry `history` itself. Assist sends the last ten answered questions that fit, and says when
   older ones were left out; New conversation starts again with none.
5. In Logic, a block `{"type": "llm", "provider_id": "local-llama", "model_name": "llama3.1",
   "prompt": "$prompt", "tools": true}` asks the model; leave out `tools` for a plain completion, or
   list the tool names it may call.
6. In Pipeline Builder, an `llm_assist` node with `{"provider_id": "local-llama", "model":
   "llama3.1", "prompt": "Summarize {name}'s note: {note}", "source_fields": ["team"],
   "output_field": "summary", "max_rows": 50}` asks the model once per row, with no tools: each
   `{field}` takes the row's value (a dotted path reads a nested one, a missing field is empty) and
   source fields the prompt does not name follow as `field: value` lines. At most `max_rows` rows
   are sent (default 50, at most 500); the rest pass through with `summary` empty and a note in
   `summary_note`. A row whose call fails keeps going with the error in `summary_error`, as the
   validate node annotates rather than fails. The provider must be in the pipeline's project and
   the caller needs `execute` there, both checked before any call; each call is a gateway run whose
   origin is `pipeline {graph} node {node}`, committed with the preview or the delivery (a delivery
   that fails takes them with it, as a Logic run does), and the node's step in `lineage.steps`
   lists the run ids. A value of a property marked `sensitive` on any of the project's object
   types, of a field an `ontology_output` node of the graph maps onto one, or of a field in the
   node's `sensitive_fields`, goes to the model as `***`, under the same rule as the tools below.
   The view-only canvas and node details, and a preview of a node it does not feed, ask nothing.
   Without `provider_id` the node is the deterministic stand-in it always was (prompt and fields
   joined) and its step says so. `python oms/test_pipeline_llm_assist.py` runs this on a scripted
   provider. In the React node form, `provider_id` is a picker of the project's active providers
   that answer as a model (or none, the stand-in) and `model` one of that provider's allowed
   models (free text when it allows any), because the node's configuration schema declares
   `"widget": "model_provider"` and `"widget": "model_name"`; a node's preview says what its step
   did (calls, failures, rows not sent). The older hand-written form in `oms/app/ui/app.js` still
   takes both as text.

The tools: `search_objects` (one type, at most 50; without a type it lists the types, link
types and actions), `get_object`, `search_around` (from up to 50 objects of one type, the objects a
link type joins them to, either direction), `semantic_search` (a type's objects ranked against a
question by the project's embedding provider; needs `execute`), `aggregate` (count, sum, avg, min,
max, optionally grouped), `run_function` and `propose_action`. Filters in `search_objects`,
`search_around` and `aggregate` take a value for equality or an operator object: `{"amount":
{"gte": 100, "lt": 500}}`, `{"name": {"contains": "acme"}}` (case-insensitive), `{"status": {"in":
["open", "late"]}}`, `{"status": {"ne": "closed"}}`; an operator that does not fit the property's
declared type comes back as a tool error the model can read, and a masked property cannot be
filtered on at all. They run with the caller's project permissions, confined to
the agent's or function's project and to the types and actions the agent names; another project's
ids read as not found. A property marked `sensitive` goes to a model as `***`, even for a cleared
caller, unless the provider's `policy` sets `"allow_sensitive_context": true`. `propose_action`
never changes anything: it creates a pending approval request (`GET /approvals`), which a person
decides with `POST /approvals/{id}/decision {"decision": "APPROVED"}` or `"REJECTED"`; an approved
one runs through `POST /actions/execute` with its `approval_request_id`. An agent proposes only the
actions it lists in `allowed_actions` or as action tools. Each answer is at most 6 model requests
and 20 tool calls, each tool result at most 16 KB and all of them 120 KB; every answer is recorded
in `GET /models/gateway/runs` without the tool results. `python oms/test_llm_tool_agents.py` runs
all of this against a fake model server.

## Measure the agents against real small models

`oms/real_model_eval.py` runs a model-mode eval suite of seven cases (a count, the highest
revenue, a filtered list, a lookup by name, a proposal, a cited answer and a masked salary) on
made-up data against any OpenAI-compatible endpoint, records one run and checks that its replay
gives the same verdicts and answers (E1 of [PLAN_EVALS_ROUND_2026-12-28](PLAN_EVALS_ROUND_2026-12-28.md)).
It fails only when the setup is broken, when the masked salary reaches an answer, or when the
replay differs; a model that answers badly is a result to read.

- On GitHub: Actions > Real model eval > Run workflow. It starts Ollama 0.40.26 and runs
  qwen2.5 1.5B and llama3.2 3B, each with native and with prompted tool calling, on the
  runner's CPU (free on a public repository; about 2 to 20 minutes a job). The summary of
  each job shows the table; the job log shows every tool call; the results and the recording
  are an artifact for 30 days.
- On your machine: `ollama pull qwen2.5:1.5b`, then
  `python oms/real_model_eval.py --model qwen2.5:1.5b --tool-calling native`.

`--suite files` asks about three connected files instead, and `--suite modules` about five module
files, each question needing two of them (a trade decision and the chart levels of the same
ticker, say). Run the modules suite with the workflow's `links` input set to `off` as well to see
what the links between files change.

## Record a model run and replay it

A run against a real model (a free local one, for example) can be recorded once and replayed in
CI with the same answer and tool calls and no model at all (N1 of
[PLAN_EVALS_ROUND_2026-12-28](PLAN_EVALS_ROUND_2026-12-28.md)).

1. Record. Add `"record": true` and a `"recording_set"` name to the configuration of an
   `openai_compatible` or `local_http` provider, for example `{"external_calls_enabled": true,
   "default_model": "llama3.2:1b", "record": true, "recording_set": "agents-v1"}`, then run the
   agent, Logic function or embedding as usual. Each exchange with the model is saved as a
   recording in the provider's project: the request body exactly as sent (sensitive values
   already `***`, no headers, so no key) and the response. Recording the same request again
   replaces it.
2. Look. `GET /models/gateway/providers/{id}/recordings` (`view`) lists them with their request
   hashes; the request and response bodies are shown only to a caller with `view_sensitive`.
   `DELETE /models/gateway/providers/{id}/recordings?recording_set=agents-v1` (`edit`) deletes
   what that provider recorded in a set, to record it afresh.
3. Replay. Create `{"provider_type": "replay", "configuration": {"recording_set": "agents-v1",
   "source_provider_id": "local-llama", "default_model": "llama3.2:1b"}}` in the same project and
   point the agent at it. Each request is answered from the recording whose hash matches: the hash
   is SHA-256 over the model, the messages, the tools and `tool_choice` as JSON with sorted keys
   (for embeddings, the model and the texts of one batch). Temperature, seed and token limits are
   not in it. A request with no recording fails with a 502 that names the set and the missing hash.
   A replay provider names no URL or key, calls nothing and needs no `external_calls_enabled`.
4. Keep the run repeatable. A replay matches only when every request is the same: the same
   prompt, the same model name, the same agent configuration and the same data in the tools'
   results. A tool that creates something new each run (`propose_action`'s approval request id)
   changes the next request, so record such runs against a fixture you rebuild the same way, or
   replay only the read-only part.
5. Take it to CI. Recordings live in the database. Read them back with their bodies (`GET
   .../recordings`, as a caller with `view_sensitive`), keep `kind`, `request` and `response` of
   each in a file, and in CI load the file into the replay provider:
   `POST /models/gateway/providers/{replay id}/recordings {"recording_set": "agents-v1",
   "recordings": [...]}` (`edit`; the set must be the provider's own). Each hash is computed again
   from the request stored with it, never read from the file. Check the file before you
   commit it: it holds what was sent to the model.

For tests there is also a `scripted` provider, which answers from rules in its configuration:
`{"provider_type": "scripted", "configuration": {"default_model": "scripted-model", "script": [
{"match": {"round": 0}, "reply": {"tool_calls": [{"name": "search_objects", "arguments":
{"object_type_id": "customer"}}]}}, {"match": {"last_tool_name": "search_objects"}, "reply":
{"content": "Two customers."}}]}}`. A rule may match on `round` (from 0 within one tool loop),
`last_user_contains` and `last_tool_name`; the first that matches answers, and none matching is
a 502. Its embeddings are vectors made from a hash of each text: the same every time, with no
meaning. `oms/scripted_model.py` creates one from a test in a line, so a test needs no fake model
server.

Small models often cannot call tools natively. Set `"tool_calling": "prompted"` on any provider:
it is then sent no `tools`, the system message describes the tools and asks for a reply of only
`{"tool": "<name>", "arguments": {...}}` or `{"answer": "..."}` (a fenced code block is fine), and
a reply that is neither is taken as the answer. A replay provider with `source_provider_id` takes
its source's mode. `python oms/test_model_recordings.py` runs all of this.

## Evaluate an agent

An eval suite runs prompts against an agent and grades what it did (N2 to N4 of
[PLAN_EVALS_ROUND_2026-12-28](PLAN_EVALS_ROUND_2026-12-28.md)). Without settings a suite scores
the keyword planner, as it always has. With `"criteria": {"mode": "model"}` each case runs through
the agent's model path, the same one `/aip/agents/{id}/invoke` and Assist use, so the agent needs a
provider that calls out (above); a run without one answers 422.

```json
POST /eval-suites
{"id": "late-shipments", "project_id": "depot", "display_name": "Late shipments",
 "target_agent_id": "dispatcher",
 "criteria": {"mode": "model", "iterations": 3,
              "objectives": [{"metric": "pass_rate", "threshold": 0.9},
                             {"metric": "min_pass_rate", "threshold": 0.66}]},
 "cases": [{"id": "flag-late", "prompt": "Flag the shipments that are late",
            "expect_tools": ["search_objects", "propose_action"],
            "forbid_tools": ["run_function"],
            "expect_tool_args": {"search_objects": {"object_type_id": "shipment", "filters": {"status": "late"}}},
            "expect_proposed_action": {"action_type_id": "flag_shipment", "parameters": {"shipment_id": "s-17"}},
            "citations_from_tools": {"min_citations": 1},
            "expect_answer_contains": "s-17",
            "graders": [{"id": "judge", "type": "llm_judge", "judge_provider_id": "local-llama", "path": "answer",
                         "rubric": "Names every late shipment and proposes flagging it.", "threshold": 4}]}]}
```

- `iterations` (1 to 20) repeats each case, so a case has a pass rate. A run makes at most 200
  model calls (cases × iterations, plus one per model judge per iteration); a suite that would
  make more is refused with 422 when it is created and when it runs.
- An iteration passes when every expectation holds: `expect_tools` were called (a refused call
  counts: the model made it), `forbid_tools` were not, some call's arguments contain each
  `expect_tool_args` subset, a proposal matches each `expect_proposed_action` (type, and a
  parameter subset), every id the answer cites in square brackets was returned by a tool
  (`citations_from_tools`), the answer contains (`expect_answer_contains`) or does not contain
  (`forbid_answer_contains`) the given text, and each `aip_evals` grader passes over
  `{answer, tool_calls, proposed_actions, citations}`. The keyword suites' `expected_actions`
  and `expected_context_object_types` (types a successful tool call read) work too. A filter
  value on a sensitive property is graded as `***`, as it is stored.
- The run's `score` is the mean pass rate × 100. Its `status` is `PASSED` when every objective is
  met (`pass_rate`: the mean of the cases' pass rates; `min_pass_rate`: the lowest case's;
  `mean_judge_score`: the mean model-judge score, 1 to 5), or, with no objectives, when every case
  passed every iteration; otherwise `FAILED`.
- A run is a sandbox: `propose_action` validates the proposal as usual, records it in the run and
  returns a `sandbox_proposal_id` to the model. No approval request is opened and nothing is
  written; the agent's own run history lists the proposal with `policy_decision: "SANDBOXED"`.
- `llm_judge` with a `judge_provider_id` asks that gateway provider (in the suite's project; the
  caller needs `execute` there) to score the answer from 1 to 5 against `rubric` (and `expected`,
  if given), and passes at `threshold` (default 3). Each call is a gateway run. A judge is not sent
  an answer written from raw sensitive values unless its provider allows sensitive context.
  Without a provider, `llm_judge` (and `llm_as_judge`, `rubric`) is the old keyword-overlap
  stand-in, kept so existing suites score as before; its result now says
  `"type": "keyword_overlap"` and `"requested_type": "llm_judge"`, and `keyword_overlap` is its
  own grader name. `/aip/evals/grade`, `grade-one` and `grade-logic` accept the same judge.

Read results with `GET /eval-runs/{id}` (the run's `summary` and, in `results`, one record per case
with its `pass_rate`, `check_pass_rates` and each iteration's answer, tool calls, proposals,
`gateway_run_id`, `agent_run_id`, checks and the reasons it failed), `GET /eval-suites/{id}/runs`
(newest first, `?limit=`), and `GET /eval-runs/{a}/compare/{b}` (two runs of one suite: each case's
pass-rate delta, whether its verdict changed, which checks changed, and the `fixed` and `regressed`
cases). A run of another project reads as not found. A reader without `view_sensitive` reads a run
as an agent's runs are read: when the model read raw sensitive values, the answer, the proposals'
parameters and the details of the text checks are hidden, and the verdicts stay.
`python oms/test_eval_model_runs.py` runs all of this against a fake model server.

The same can be done on a screen: ModelOps → **Agent Evals** lists a project's suites with their
agent and mode, creates one from a form (name, agent, mode, iterations, objectives, and per case
the prompt, expected and forbidden tools, an expected proposed action, and an advanced JSON field
merged into the case for everything else; the JSON is checked before it is sent), runs one (the
run is synchronous, so the screen says how many model calls it makes and how long it has waited),
shows a run's status, score, objectives against their thresholds and each case's pass rate, opens
a case to each iteration's answer, checks, tool calls and sandboxed proposals, lists the suite's
run history (saying when it is cut), and compares two ticked runs, the older as the baseline.

### Versions and release

An agent's behaviour is recorded as numbered, immutable **versions** (G1 of
[PLAN_EVALS_ROUND_2026-12-28](PLAN_EVALS_ROUND_2026-12-28.md); table `agent_versions`, migration
0079). A version's `snapshot` holds `display_name`, `system_prompt`, `allowed_object_types` and
`allowed_actions` (sorted), `approval_required`, `tools` (in order), `retrieval`,
`model_provider_id` and `model_name`; `snapshot_hash` is a SHA-256 over it.

- `PATCH /aip/agents/{id}` (edit; any of `display_name`, `description`, `system_prompt`,
  `allowed_object_types`, `allowed_actions`, `approval_required`, and a `note`) and
  `PUT /aip/agents/{id}/tools` record a version when the snapshot changed, and nothing when it did
  not (a `description` is not behaviour). The PATCH answers with the agent, `version` and
  `version_created`; the PUT's answer gains `agent_version`.
- `POST /aip/agents/{id}/versions` `{"note": "before the holiday prompt"}` (edit) records one on
  demand: 201 with the version and `"created": true`, or the latest version and `false` when
  nothing changed.
- An agent without a version gets version 1 (`"created_by": "system"`) the first time it is read
  here, invoked or evaluated; one whose configuration changed some other way (a restore) gets its
  next version when it next runs. There is no backfill migration.
- The agent always runs its current configuration. `POST /aip/agents/{id}/invoke` answers, and its
  stored runs (`GET /aip/agents/{id}/runs`, `agent_tool_runs.agent_version`) keep,
  `"agent_version": 3`; a model-mode eval run's `summary` carries `agent_version` too.

```json
GET /aip/agents/dispatcher/versions?limit=50            (view; newest first, no snapshots)
{"agent_id": "dispatcher", "project_id": "depot", "current_version": 3, "released_version": 2,
 "versions": [{"id": "…", "version": 3, "snapshot_hash": "…", "note": "shorter answers",
               "created_by": "ana", "created_at": 1798430000, "current": true, "released": false,
               "released_at": null, "released_by": null, "release_eval_run_id": null,
               "release_sequence": null, "releases": []}, …]}

GET /aip/agents/dispatcher/versions/2                    (view; the same with "snapshot")
GET /aip/agents/dispatcher/versions/2/diff/3             (view)
{"agent_id": "dispatcher", "same": false,
 "a": {"version": 2, "snapshot_hash": "…", "created_at": …, "created_by": "ana", "note": "…"},
 "b": {"version": 3, …},
 "changes": [{"field": "system_prompt", "old": "Answer fully.", "new": "Answer in one line."},
             {"field": "allowed_actions", "old": ["flag"], "new": ["flag", "hold"],
              "added": ["hold"], "removed": []},
             {"field": "tools", "old": […], "new": […], "added": ["late"], "removed": [],
              "changed": ["gold"], "reordered": false}]}

POST /aip/agents/dispatcher/versions/3/release          (publish, as model releases)
{"eval_suite_id": "late-shipments"}
200 → the version with "released": true, "release_eval_run_id", "release_sequence" and
      "release": {"sequence": 2, "released_at": …, "released_by": "ana",
                  "eval_suite_id": "late-shipments", "eval_run_id": "…"}
409 → {"detail": {"reason": "no_run_on_version", "message": "…", "suite_id": "late-shipments",
                  "version": 3, "runs_on_version": 0,
                  "latest_run": {"id": "…", "status": "PASSED", "agent_version": 2, "created_at": …}}}
```

A release needs the suite to be in the agent's project (another project's reads as not found),
to target this agent and to run in `mode: model`, and to have a `PASSED` run made on exactly that
version among its latest 200 runs. Otherwise the 409's `reason` is `no_runs`,
`no_run_on_version`, `no_passing_run_on_version`, `suite_not_model_mode`,
`suite_targets_another_agent` or `suite_settings_invalid`. Each release is kept in the version's
`releases`; "the release" (`released_version`) is the one released last, so releasing an older
version again rolls back to it.

**Feedback** on an agent run (table `agent_feedback`): anyone who may view the run's project rates
it, once per person; posting again replaces the rating and the comment.

```json
POST /aip/agents/runs/{run_id}/feedback   {"rating": 1, "comment": "Right shipments"}
→ {"id": "…", "agent_id": "dispatcher", "project_id": "depot", "run_id": "…", "agent_version": 3,
   "rating": 1, "comment": "Right shipments", "created_by": "ana", "created_at": …,
   "updated_at": …, "replaced": false}
GET /aip/agents/runs/{run_id}/feedback    → {"run_id": "…", "agent_id": "…", "mine": {…} | null,
                                             "up": 4, "down": 1}
GET /aip/agents/dispatcher/feedback?limit=50&version=3
→ {"agent_id": "dispatcher", "version": 3, "up": 4, "down": 1, "feedback": [{…}, …]}
DELETE /aip/agents/runs/{run_id}/feedback → {"run_id": "…", "agent_id": "…", "removed": true, "mine": null,
                                             "up": 4, "down": 0}   (your own only; 404 when you have none)
```

In the workspace, ModelOps → Agents → **Edit agent** changes the selected agent's name, description, prompt, object
types, actions, approval flag, model provider and model (a PATCH, then a PUT of the tools that keeps their tools and
retrieval) and says which version was recorded; pressing the saved thumb again in Assist or a trace takes it back.

`rating` is 1 or -1 and `comment` at most 2000 characters (422 otherwise). Comments are what people
typed: show them as text. Every route has an `/api/v1` twin; another project's agent, run or
suite reads as not found, and a viewer can read and rate but not record, edit or release.
`python oms/test_agent_versions.py` runs all of this against a scripted model.
## Trace a run and keep it as a test

Every `/aip/agents/{id}/invoke` (and every eval iteration, whose `agent_run_id` names it) stores an
agent run. Its trace reads that run and the model gateway run it made as one ordered list (G2 of
[PLAN_EVALS_ROUND_2026-12-28](PLAN_EVALS_ROUND_2026-12-28.md); `view` in the run's project; a
run of another project reads as not found):

```json
GET /aip/agents/runs/{run_id}/trace
{"run_id": "4f1c…", "project_id": "depot", "agent_id": "dispatcher", "mode": "model", "created_at": 1767000000,
 "request": {"prompt": "Flag the shipments that are late", "agent_id": "dispatcher", "agent_name": "Dispatcher",
             "mode": "model", "provider_id": "local-llama", "model_name": "llama3", "sensitive_context": "masked",
             "execution_job_id": null,
             "retrieval": {"retrieved_object_count": 5, "object_types": ["shipment"], "document_count": 0}},
 "steps": [
  {"seq": 1, "kind": "request", "prompt": "Flag the shipments that are late", "...": "as request"},
  {"seq": 2, "kind": "model_round", "round": 1, "status": "SUCCEEDED", "finish_reason": "tool_calls",
   "request_id": "chatcmpl-1", "duration_ms": 812, "finished_at": 1767000001,
   "tokens": {"input": 1200, "output": 40, "total": 1240}, "requested_tool_calls": 1, "ran_tool_calls": 1,
   "tool_calls": ["search_objects"], "adapter": null},
  {"seq": 3, "kind": "tool_call", "round": 1, "index": 0, "tool_call_id": "call_1", "name": "search_objects",
   "type": "model_tool", "arguments": {"object_type_id": "shipment", "filters": {"status": "late"}},
   "duration_ms": 14, "is_error": false, "policy_decision": "ALLOWED",
   "result": {"object_type_id": "shipment", "count": 2, "returned": 2, "row_count": 2,
              "ids": ["s-17", "s-21"], "citations": ["s-17", "s-21", "shipment"]}},
  {"seq": 4, "kind": "model_round", "round": 2, "finish_reason": "tool_calls", "tool_calls": ["propose_action"], "...": ""},
  {"seq": 5, "kind": "tool_call", "round": 2, "name": "propose_action", "...": "",
   "result": {"status": "PENDING", "approval_request_id": "ar-9", "action_type_id": "flag_shipment",
              "requires_approval": true, "ids": [],
              "citations": ["ar-9", "flag_shipment"]}},
  {"seq": 6, "kind": "proposal", "round": 2, "tool_call_id": "call_2", "action_type_id": "flag_shipment",
   "parameters": {"shipment_id": "s-17"}, "approval_request_id": "ar-9", "sandboxed": false,
   "sandbox_proposal_id": null, "policy_decision": "APPROVAL_REQUIRED", "requires_approval": true},
  {"seq": 7, "kind": "model_round", "round": 3, "finish_reason": "stop", "requested_tool_calls": 0, "...": ""},
  {"seq": 8, "kind": "answer", "text": "Shipment [s-17] is late; I proposed flagging it.", "hidden": false,
   "citations": ["s-17"]}],
 "proposals": [{"action_type_id": "flag_shipment", "parameters": {"shipment_id": "s-17"}, "...": "as the step"}],
 "answer": "Shipment [s-17] is late; I proposed flagging it.",
 "errors": [],
 "totals": {"rounds": 3, "tool_calls": 2, "skipped_tool_calls": 0, "errors": 0, "proposals": 1,
            "tokens": {"input": 3900, "output": 120, "total": 4020}, "model_time_ms": 2310, "tool_time_ms": 31,
            "wall_time_ms": 2350, "wall_time_seconds": 2, "stopped": "answered"},
 "gateway_run_id": "model_run_…",
 "gateway_run": {"id": "model_run_…", "status": "SUCCEEDED", "provider_id": "local-llama", "model_name": "llama3",
                 "stopped": "answered", "created_at": 1767000000, "completed_at": 1767000002, "error": null},
 "hidden": false, "policy_decision": "APPROVAL_REQUIRED"}
```

- Step kinds, in order: `request`; per round a `model_round` followed by its `tool_call` steps, each
  `propose_action` call followed by its `proposal`; `tool_limit` where the tool-call cap dropped
  calls; `stopped` when the loop ended early (`max_rounds`, `max_tool_calls`, `max_result_bytes`);
  `model_error`; and last the `answer`. A failed call has `is_error: true` and its `result` has
  `status` and `error`; every failure is also listed in `errors`.
- A tool's `result` is counts and ids, never rows: `ids` are the objects it returned, `citations`
  everything an answer may cite from it. Eval iterations' proposals read `"sandboxed": true` with a
  `sandbox_proposal_id` and no approval request.
- A keyword run (an agent without a model) has `"mode": "keyword"`, no `model_round` steps, no
  gateway run, `request.parameters`, and `"round": null` on its tool calls.
- The run and its gateway run are linked by the id the invocation stores in the run's
  `policy_summary.model.gateway_run_id`. Rounds, each round's tokens (`usage` of each provider
  reply) and time, and each call's round come from the gateway run; runs from before this was
  stored get their calls placed in rounds from how many calls each round asked for, and
  `model_time_ms` and the per-round `tokens` are `null` for them.
- Masking is the run's and the gateway run's: rows and filter values on sensitive properties are
  masked for the reader. When the model read raw sensitive values (`sensitive_context: "raw"`), a
  reader without `view_sensitive` reads `"hidden": true`, the answer replaced by a note, every
  tool call's `arguments` as `"***"`, proposal parameters as `"***"` and tool error texts hidden.

`GET /aip/agents/{agent_id}/runs/summary?limit=50` (1 to 200, newest first) lists an agent's runs
one line each, for a picker; `GET /aip/agents/{agent_id}/runs` still returns whole runs.

```json
{"agent_id": "dispatcher", "project_id": "depot", "runs": [
  {"run_id": "4f1c…", "prompt_preview": "Flag the shipments that are late", "created_at": 1767000000,
   "mode": "model", "model_name": "llama3", "rounds": 3, "tool_call_count": 2, "proposal_count": 1,
   "error": false, "decision": "APPROVAL_REQUIRED", "sensitive_context": "masked", "answer_hidden": false,
   "gateway_run_id": "model_run_…"}]}
```

`error` is true when a tool call failed or the loop stopped early; `answer_hidden` says the trace
will hide the answer and arguments from this reader.

**Keep a run as a test.** A model run that did the right thing becomes a case of a model-mode
suite (`edit` in the run's project):

```json
POST /aip/agents/runs/{run_id}/eval-case
{"suite_id": "late-shipments", "case_id": "flag-late-2",
 "expect": {"tools": true, "proposed_action": true, "tool_args": false, "answer_contains": ["s-17"]}}
→ 201
{"suite_id": "late-shipments", "project_id": "depot", "case_count": 4,
 "case": {"id": "flag-late-2", "prompt": "Flag the shipments that are late",
          "expect_tools": ["search_objects", "propose_action"],
          "expect_proposed_action": {"action_type_id": "flag_shipment", "parameters": {"shipment_id": "s-17"}},
          "expect_answer_contains": ["s-17"], "citations_from_tools": true, "source_run_id": "4f1c…"}}
```

- `expect` defaults to `tools` and `proposed_action` on. `expect_tools` is the tools the run's
  calls that did not fail, in first-call order; `expect_proposed_action` is each proposal (an
  object for one, a list for several); `tool_args: true` adds `expect_tool_args` from every
  successful call except `propose_action`. `citations_from_tools` is always true. `case_id`
  defaults to `run-` and the run id's first 12 characters.
- 409 when the suite is in another project or targets another agent, or the case id is taken
  (saving the same run twice without a `case_id`); 404 when the run or suite is not the caller's to
  see; 422 for a keyword run, a keyword suite, a suite the new case would push past the run cap,
  or when the prompt, a proposal's parameters or (with `tool_args`) the arguments read masked
  (`***`) to the caller: a filter value on a sensitive property is stored masked, and a raw-context
  run's arguments and parameters read masked to a reader without `view_sensitive`. The case would
  expect `***`, so it is refused rather than saved wrong; save it without `tool_args`, or as a
  cleared caller.
- `python oms/test_agent_traces.py` runs all of this against a fake model server.

## Bring your own prediction model

Training (`POST /modeling/objectives/{id}/train`, `execute`) may name an HTTP endpoint instead
of fitting here: `{"training_dataset_id": "...", "model_endpoint": "https://models.example.com/predict",
"secret_ref": "MODEL_ENDPOINT_SECRET_DEPOT_FORECAST"}` (in project `depot`). The endpoint is sent
`{"records": [...]}` and answers `{"predictions": [...]}`. Its token, if it needs one, is the
value of an environment variable named `MODEL_ENDPOINT_SECRET_<PROJECT>_<NAME>` (upper case;
`<PROJECT>` is the objective's project id upper-cased with `_` for every character that is not a
letter or a digit); any other name is refused at training, on project import and at every call,
so a submission cannot send another of the server's variables (a database URL, a provider key,
another project's endpoint token) to an address its author chose. When two project ids overlap
(`a` and `a-b` give `..._A_` and `..._A_B_`), a name belongs to the project with the longer
prefix, and two projects that map to the same prefix (`a-b` and `a_b`) can use neither; the
same holds for `WEBHOOK_SECRET_` names. The URL
follows the model gateway's rules above.

## Use the MCP server

`POST /mcp` speaks the Model Context Protocol (streamable HTTP, JSON responses) with the same five
tools (A2), so Claude Code, Claude Desktop or any MCP client can work with a project's ontology.
Give the client a project token (step 1 of the Python client, above): `project:depot:view` reads,
and `project:depot:edit` also lets it propose actions. A token for one project never reads another;
`?project_id=depot` on the URL confines a session to one project when a token holds several.

For Claude Code:

```bash
claude mcp add --transport http ontology http://localhost:8000/mcp --header "Authorization: Bearer $TOKEN"
```

Or in a client's JSON configuration:

```json
{"mcpServers": {"ontology": {"type": "http", "url": "http://localhost:8000/mcp",
                             "headers": {"Authorization": "Bearer <token>"}}}}
```

The server answers `initialize` (protocol `2025-06-18`), `ping`, `tools/list` and `tools/call`; a
tool's refusal comes back as a result with `isError: true`, and a batch is refused. A browser page
cannot call it from another site, even by re-pointing its own name at this server (DNS
rebinding): an `Origin` header must be a loopback origin (`localhost`, `127.0.0.1`, `[::1]`, any
port) or listed in `MCP_ALLOWED_ORIGINS` (`scheme://host[:port]`, comma separated), and the
`Host` header must be a loopback host, the host of `PUBLIC_BASE_URL`, or listed in
`MCP_ALLOWED_HOSTS` (host names, comma separated). A server reached under any other name answers
403 until that name is set in one of the two. The older REST surface, `/mcp/tools` and `/mcp/tools/{name}/call`, is
unchanged. `python oms/test_mcp_server.py` runs the protocol and the project boundary.
## Search by meaning: an embedding model

Search and AIP Assist's content sources match words as spelled until the project names an
embedding model (A7 of [PLAN_AIP_ROUND_2026-12-25](PLAN_AIP_ROUND_2026-12-25.md)). An
administrator adds a model gateway provider in the project whose configuration names
`embedding_model`; nothing is called until its `external_calls_enabled` is true.

```json
POST /models/gateway/providers
{"id": "depot-embed", "project_id": "depot", "display_name": "Local embeddings",
 "provider_type": "local_http", "base_url": "http://localhost:11434/v1", "secret_ref": "OLLAMA_TOKEN",
 "allowed_models": ["nomic-embed-text"],
 "configuration": {"external_calls_enabled": true, "embedding_model": "nomic-embed-text",
                   "embedding_batch_size": 32, "embedding_max_input_chars": 8000}}
```

With Ollama, `ollama pull nomic-embed-text` on your own machine serves it at
`/v1/embeddings`; any OpenAI-compatible `/embeddings` endpoint works the same way. Ollama
ignores the token, but the variable named by `secret_ref` must be set (any value); its value
is never stored or returned. A server on your own machine or network also needs
`MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS=true`, and `MODEL_GATEWAY_ALLOWED_HOSTS` must name its
host where that list is set (always in production).

Then:

- `GET /search?mode=semantic&project_id=depot&q=automobile` ranks the project's object types,
  objects and readable content-source passages by similarity (at most 200 of each kind, in id
  order). It finds "Delivery truck 7" though no word matches. Without `mode` search is the
  substring search it was. Sensitive properties are never sent to the model.
- Content sources in the project are embedded by the model when ingested, and retrieval,
  suggestions and `query-with-sources` rank by cosine similarity. Change the provider or the
  model and the passages are embedded again at the next retrieval.
- If the model cannot be reached, content sources fall back to the old scoring (the ingest log
  says why) and semantic search answers 503.
- Calling the model is running it, so it needs `execute` in the project (the deterministic
  provider, which calls nothing, excepted). A caller with only `view` (or `edit`) gets 403 from
  `mode=semantic`, and their content-source reads use the old scoring and embed nothing. Every
  call made for a caller is recorded as a model gateway run (`input_summary.kind: "embedding"`),
  and passages embedded again during a read are saved in a short transaction of their own.

`python oms/test_semantic_search.py` runs all of this against a fake embedding server.
