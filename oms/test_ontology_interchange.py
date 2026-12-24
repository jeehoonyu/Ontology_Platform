"""A package travels as OWL 2 + SHACL, in Turtle or JSON-LD, and comes back the same.

I1 and I2 of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22. What is checked:

  * An exported package version read back by this platform is the manifest that was
    exported: the same sha256 checksum, in both syntaxes.
  * The standard triples alone carry the model. With every `op:` annotation removed,
    an import still recovers each class, property, base type, required flag, value
    rule (minimum, maximum, lengths, pattern, enum) and link cardinality.
  * A file this platform never wrote -- OWL classes with a subclass, a union domain,
    an inverse pair, SHACL shapes with an exclusive bound -- becomes a manifest, and
    what it cannot carry is listed in the report instead of vanishing.
  * The whole path over HTTP: capture, export, import into a second package,
    validate, publish, install into another project, with the installed object type
    enforcing an imported rule on write.
  * Refusals: malformed text, a file with no class, a caller without `edit`.

  python oms/test_ontology_interchange.py
"""
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'interchange.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import models, ontology_core, ontology_interchange as oi, production_auth, tenancy  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.runtime import validate_object_properties  # noqa: E402

passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:1500]}")
    return response.json() if response.content else {}


def checksum(manifest):
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --- 1. Round trip of a manifest with every kind of item --------------------------------

MANIFEST = {
    "schema_version": 1, "package_id": "markets",
    "object_types": [
        {"id": "Ticker", "display_name": "Ticker", "description": 'A listed "stock"\non an exchange',
         "properties": {
             "symbol": {"type": "string", "base_type": "string", "required": True, "pattern": "^[A-Z.]{1,6}$", "max_length": 6},
             "price": {"type": "number", "base_type": "double", "minimum": 0, "maximum": 1000000},
             "sector": {"type": "string", "base_type": "string", "enum": ["Energy", "Technology", "Financials"]},
             "listed": {"type": "string", "base_type": "date"},
             "tags": {"type": "array", "base_type": "array"},
             "legacy_code": {"type": "string", "base_type": "string", "status": "archived", "required": True},
             "nickname": {"type": "string", "base_type": "string", "min_length": 2, "display_name": "Nick name", "description": "Informal name"},
         },
         "primary_key": "symbol", "profile": {"icon": "chart", "groups": ["Markets"], "plural_name": "Tickers"}},
        {"id": "Exchange", "display_name": "Exchange", "description": None,
         "properties": {"mic": {"type": "string", "base_type": "string", "required": True}},
         "primary_key": "mic", "profile": None},
    ],
    "link_types": [
        {"id": "listedOn", "display_name": "Listed on", "description": None, "source_object_type_id": "Ticker",
         "target_object_type_id": "Exchange", "cardinality": "MANY_TO_ONE"},
        {"id": "peers", "display_name": "Peers", "description": "Same industry", "source_object_type_id": "Ticker",
         "target_object_type_id": "Ticker", "cardinality": "MANY_TO_MANY"},
    ],
    "action_types": [
        {"id": "flagTicker", "display_name": "Flag ticker", "description": "Mark for review",
         "parameters": {"symbol": {"type": "string"}}, "rules": {"requires_approval": True}},
    ],
    "dependencies": [],
}

for fmt in ("turtle", "jsonld"):
    text = oi.export_manifest(MANIFEST, package_id="markets", version="1.0.0", fmt=fmt)
    again = oi.export_manifest(MANIFEST, package_id="markets", version="1.0.0", fmt=fmt)
    check(text == again, f"{fmt}: the export is deterministic")
    result = oi.import_text(text, fmt, package_id="markets")
    check(checksum(result.manifest) == checksum(MANIFEST), f"{fmt}: read back, the manifest has the checksum it was exported with",
          json.dumps(result.manifest, sort_keys=True)[:600])
    check(result.report["notes"] == [], f"{fmt}: an export of our own raises no notes", result.report["notes"])

turtle = oi.export_manifest(MANIFEST, package_id="markets", version="1.0.0", fmt="turtle")
for fragment in ("owl:Class", "owl:DatatypeProperty", "owl:ObjectProperty", "owl:FunctionalProperty",
                 "sh:NodeShape", "sh:minCount 1", "sh:pattern", "sh:in (", "sh:maxInclusive", "xsd:date", "sh:deactivated true"):
    check(fragment in turtle, f"the Turtle uses the standard term {fragment}")
jsonld = json.loads(oi.export_manifest(MANIFEST, package_id="markets", version="1.0.0", fmt="jsonld"))
check(isinstance(jsonld.get("@graph"), list) and all("@id" in node for node in jsonld["@graph"]),
      "the JSON-LD is expanded, every node named, so no context needs fetching")

# --- 2. The standard triples alone carry the model ---------------------------------------

standard_only = [triple for triple in oi.parse_turtle(turtle) if not triple[1].value.startswith(oi.OP)]
check(len(standard_only) < len(oi.parse_turtle(turtle)), "the stripped graph really lost the annotations")
plain = oi.triples_to_manifest(standard_only, package_id="markets").manifest
types = {item["id"]: item for item in plain["object_types"]}
check(set(types) == {"Ticker", "Exchange"}, "every class comes back as an object type", sorted(types))
ticker = types["Ticker"]["properties"]
check(ticker["symbol"]["required"] is True and ticker["symbol"]["pattern"] == "^[A-Z.]{1,6}$" and ticker["symbol"]["max_length"] == 6,
      "required, pattern and max_length survive in SHACL terms", ticker["symbol"])
check(ticker["price"]["base_type"] == "double" and ticker["price"]["minimum"] == 0 and ticker["price"]["maximum"] == 1000000,
      "the numeric range survives", ticker["price"])
check(ticker["sector"]["enum"] == ["Energy", "Technology", "Financials"], "the enum survives, in order", ticker["sector"])
check(ticker["listed"]["base_type"] == "date", "xsd:date maps back to date", ticker["listed"])
check(ticker["tags"]["base_type"] == "array", "a property with no sh:maxCount 1 stays an array", ticker["tags"])
check(ticker["legacy_code"].get("status") == "archived" and not ticker["legacy_code"]["required"],
      "an archived property is a deactivated shape, so it is not required", ticker["legacy_code"])
check(ticker["nickname"]["display_name"] == "Nick name" and ticker["nickname"]["min_length"] == 2
      and ticker["nickname"]["description"] == "Informal name", "labels and comments become display names and descriptions", ticker["nickname"])
check(types["Ticker"]["description"] == 'A listed "stock"\non an exchange', "an escaped multi-line comment is read exactly")
links = {item["id"]: item for item in plain["link_types"]}
check(links["listedOn"]["cardinality"] == "MANY_TO_ONE" and links["peers"]["cardinality"] == "MANY_TO_MANY",
      "functional-ness maps back to cardinality", links)
check(plain["action_types"] == [], "action types have no standard form, so a standard-only reader sees none")

# --- 3. A file this platform never wrote ---------------------------------------------------

FOREIGN = r'''
# A small portfolio model, as another project might publish it.
@prefix rdf:  <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix owl:  <http://www.w3.org/2002/07/owl#> .
@prefix xsd:  <http://www.w3.org/2001/XMLSchema#> .
@prefix sh:   <http://www.w3.org/ns/shacl#> .
PREFIX pf: <https://example.org/portfolio#>

<https://example.org/portfolio> a owl:Ontology ;
    owl:imports <https://example.org/common> .

pf:Asset a owl:Class ; rdfs:label "Asset"@en, "Actif"@fr ; rdfs:comment """Anything held,
for a reason.""" .
pf:Equity a owl:Class ; rdfs:subClassOf pf:Asset ; rdfs:label "Equity" .
pf:Bond a owl:Class ; rdfs:subClassOf pf:Asset .
pf:Portfolio a owl:Class .
pf:Issuer a rdfs:Class .

pf:name a owl:DatatypeProperty ; rdfs:domain pf:Asset ; rdfs:range xsd:string .
pf:couponRate a owl:DatatypeProperty ; rdfs:domain pf:Bond ; rdfs:range xsd:decimal .
pf:weight rdfs:domain pf:Portfolio ; rdfs:range xsd:double .
pf:note a owl:DatatypeProperty ; rdfs:domain [ owl:unionOf ( pf:Equity pf:Bond ) ] ; rdfs:range xsd:string .
pf:orphan a owl:DatatypeProperty ; rdfs:range xsd:string .
pf:rating a owl:DatatypeProperty ; rdfs:domain pf:Bond ; rdfs:range <https://example.org/types#Rating> .

pf:holds a owl:ObjectProperty ; rdfs:domain pf:Portfolio ; rdfs:range pf:Asset .
pf:heldBy a owl:ObjectProperty ; owl:inverseOf pf:holds ; rdfs:domain pf:Asset ; rdfs:range pf:Portfolio .
pf:issuedBy a owl:ObjectProperty, owl:FunctionalProperty ; rdfs:domain pf:Bond ; rdfs:range pf:Issuer .

pf:EquityShape a sh:NodeShape ; sh:targetClass pf:Equity ;
    sh:property [ sh:path pf:ticker ; sh:datatype xsd:string ; sh:minCount 1 ; sh:maxCount 1 ;
                  sh:pattern "^[A-Z]+$" ; sh:flags "i" ; sh:name "Ticker symbol" ] ,
                [ sh:path pf:shares ; sh:datatype xsd:integer ; sh:minInclusive 0 ] ,
                [ sh:path pf:price ; sh:datatype xsd:decimal ; sh:minExclusive 0 ] ,
                [ sh:path pf:board ; sh:in ( "NYSE" "NASDAQ" ) ] ,
                [ sh:path ( pf:issuedBy pf:name ) ] ,
                [ sh:path pf:primaryIssuer ; sh:class pf:Issuer ; sh:maxCount 1 ] .

pf:apple a pf:Equity ; pf:ticker "AAPL" .
'''

foreign = oi.import_text(FOREIGN, "turtle", package_id="portfolio")
manifest = foreign.manifest
types = {item["id"]: item for item in manifest["object_types"]}
check(set(types) == {"Asset", "Bond", "Equity", "Issuer", "Portfolio"}, "owl:Class and rdfs:Class both become object types", sorted(types))
check(types["Asset"]["display_name"] == "Asset" and types["Asset"]["description"] == "Anything held,\nfor a reason.",
      "the English label wins, and a long string keeps its line break", types["Asset"])
check("name" in types["Equity"]["properties"] and "name" in types["Bond"]["properties"],
      "a subclass inherits its superclass's properties (RDFS: a domain applies to every subclass)", types["Equity"]["properties"])
check(types["Bond"]["properties"]["couponRate"]["base_type"] == "decimal", "xsd:decimal maps to decimal")
check("weight" in types["Portfolio"]["properties"], "a property with a datatype range is a datatype property even when untyped")
check("note" in types["Equity"]["properties"] and "note" in types["Bond"]["properties"] and "note" not in types["Asset"]["properties"],
      "a union domain gives the property to each member and no one else")
equity = types["Equity"]["properties"]
check(equity["ticker"]["required"] is True and equity["ticker"]["pattern"] == "^[A-Z]+$" and equity["ticker"]["display_name"] == "Ticker symbol",
      "a SHACL property shape declares a property OWL never mentioned", equity["ticker"])
check(equity["shares"]["base_type"] == "integer" and equity["shares"]["minimum"] == 0, "sh:minInclusive becomes minimum", equity["shares"])
check("minimum" not in equity["price"] and equity["price"]["exclusive_minimum"] == 0,
      "an exclusive bound is carried as one, not passed off as an inclusive one (I26)", equity["price"])
check(equity["board"]["enum"] == ["NYSE", "NASDAQ"], "sh:in becomes an enum", equity["board"])
check(types["Bond"]["properties"]["rating"]["base_type"] == "string", "an unknown datatype is read as string")
links = {item["id"]: item for item in manifest["link_types"]}
check(set(links) == {"heldBy", "issuedBy", "primaryIssuer"} or set(links) == {"holds", "issuedBy", "primaryIssuer"},
      "an inverse pair becomes one link type", sorted(links))
check(links["issuedBy"]["cardinality"] == "MANY_TO_ONE", "owl:FunctionalProperty becomes MANY_TO_ONE", links["issuedBy"])
check(links["primaryIssuer"]["cardinality"] == "MANY_TO_ONE" and links["primaryIssuer"]["target_object_type_id"] == "Issuer",
      "sh:class with sh:maxCount 1 becomes a many-to-one link", links["primaryIssuer"])
codes = {note["code"] for note in foreign.report["notes"]}
check(equity["ticker"].get("pattern_flags") == "i", "sh:flags \"i\" is carried with the pattern (I28)", equity["ticker"])
for code in ("NO_DOMAIN", "UNKNOWN_DATATYPE", "COMPLEX_PATH", "INVERSE_MERGED",
             "IMPORT_NOT_FOLLOWED", "INDIVIDUALS_SKIPPED"):
    check(code in codes, f"what has no manifest form is reported: {code}", sorted(codes))

FOREIGN_JSONLD = json.dumps({
    "@context": {"owl": "http://www.w3.org/2002/07/owl#", "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
                 "xsd": "http://www.w3.org/2001/XMLSchema#", "ex": "https://example.org/fx#",
                 "domain": {"@id": "rdfs:domain", "@type": "@id"}, "range": {"@id": "rdfs:range", "@type": "@id"},
                 "label": "rdfs:label"},
    "@graph": [
        {"@id": "ex:Currency", "@type": "owl:Class", "label": "Currency"},
        {"@id": "ex:Rate", "@type": "owl:Class", "label": {"@value": "Exchange rate", "@language": "en"}},
        {"@id": "ex:code", "@type": "owl:DatatypeProperty", "domain": "ex:Currency", "range": "xsd:string"},
        {"@id": "ex:value", "@type": "owl:DatatypeProperty", "domain": "ex:Rate", "range": "xsd:double"},
        {"@id": "ex:base", "@type": ["owl:ObjectProperty", "owl:FunctionalProperty"], "domain": "ex:Rate", "range": "ex:Currency"},
    ],
})
fx = oi.import_text(FOREIGN_JSONLD, "jsonld", package_id="fx").manifest
fx_types = {item["id"]: item for item in fx["object_types"]}
check(set(fx_types) == {"Currency", "Rate"} and fx_types["Rate"]["display_name"] == "Exchange rate",
      "JSON-LD with an inline context of prefixes and typed terms is read", fx_types)
check(fx_types["Rate"]["properties"]["value"]["base_type"] == "double" and fx["link_types"][0]["cardinality"] == "MANY_TO_ONE",
      "and maps the same way Turtle does", fx)

for bad, fmt, label in (
    ("ex:a ex:b ex:c .", "turtle", "an undeclared prefix"),
    ("@prefix ex: <https://e/> . ex:a ex:b", "turtle", "a statement with no object"),
    ("@prefix ex: <https://e/> . ex:a ex:b " + "[ ex:c " * 80 + "1" + " ]" * 80 + " .", "turtle", "nesting past the depth limit"),
    ('{"@context": "https://example.org/context.jsonld", "@id": "x"}', "jsonld", "a remote context, which is never fetched"),
    ("not json", "jsonld", "text that is not JSON"),
):
    try:
        oi.parse(bad, fmt)
        check(False, f"refuses {label}")
    except oi.InterchangeError:
        check(True, f"refuses {label}")

# --- 4. Over HTTP: capture, export, import, publish, install -----------------------------

client = TestClient(app)
for organization in ({"id": "acme", "display_name": "Acme"}, {"id": "other_org", "display_name": "Other"}):
    ok(client.post("/tenancy/organizations", json=organization), "create organization", 201)
for project in ({"id": "research", "organization_id": "acme", "display_name": "Research"},
                {"id": "trading", "organization_id": "acme", "display_name": "Trading"},
                {"id": "outside", "organization_id": "other_org", "display_name": "Outside"}):
    ok(client.post("/tenancy/projects", json=project), "create project", 201)
with SessionLocal() as db:
    for project_id, principal_id, role in (("research", "alice", "publisher"), ("trading", "alice", "publisher"),
                                           ("research", "bob", "viewer"), ("outside", "carol", "editor")):
        db.add(tenancy.ProjectMembership(id=f"m_{project_id}_{principal_id}", project_id=project_id, principal_id=principal_id,
                                         role=role, permissions=[], created_at=1, updated_at=1))
    db.add_all([
        models.ObjectType(id="stock", project_id="research", display_name="Stock", description="Listed equity",
                          properties={"symbol": {"type": "string", "required": True, "pattern": "^[A-Z]+$"},
                                      "pe": {"type": "number", "minimum": 0}, "__manager": {"primary_key": "symbol"}},
                          created_at=1, updated_at=1),
        models.ObjectType(id="sector", project_id="research", display_name="Sector", description=None,
                          properties={"code": {"type": "string", "required": True}}, created_at=1, updated_at=1),
        models.LinkType(id="in_sector", project_id="research", display_name="In sector", description=None,
                        source_object_type_id="stock", target_object_type_id="sector", cardinality="MANY_TO_ONE"),
        ontology_core.ObjectTypeProfile(object_type_id="stock", api_name="Stock", primary_key="symbol", title_key="symbol",
                                        icon="chart", color="#176b8f", plural_name="Stocks", groups=["Research"],
                                        properties={"symbol": {"base_type": "string", "required": True, "pattern": "^[A-Z]+$"},
                                                    "pe": {"base_type": "double", "minimum": 0}},
                                        created_at=1, updated_at=1),
    ])
    db.commit()

alice = production_auth.Principal("alice", "Alice", "alice@example.test", ["publisher"], ["view", "edit", "publish", "restore", "export"],
                                  organization_id="acme", project_ids=[])
bob = production_auth.Principal("bob", "Bob", "bob@example.test", ["viewer"], ["view", "export"], organization_id="acme", project_ids=[])
carol = production_auth.Principal("carol", "Carol", "carol@example.test", ["editor"], ["view", "edit", "export"], organization_id="other_org", project_ids=[])
active = [alice]
app.dependency_overrides[production_auth.current_principal] = lambda: active[0]

ok(client.post("/ontology-packages", json={"id": "equities", "organization_id": "acme", "owning_project_id": "research",
                                           "display_name": "Equities"}), "create source package", 201)
captured = ok(client.post("/ontology-packages/equities/versions/capture", json={"version": "1.0.0", "object_type_ids": ["stock", "sector"]}),
              "capture the research ontology", 201)
exported = ok(client.get("/ontology-packages/equities/versions/1.0.0/export/rdf?format=turtle"), "export it as Turtle")
check(exported["checksum"] == captured["checksum"] and exported["media_type"] == "text/turtle" and "sh:NodeShape" in exported["content"],
      "the export names the version's checksum and carries shapes", {k: v for k, v in exported.items() if k != "content"})
ok(client.get("/ontology-packages/equities/versions/1.0.0/export/rdf?format=ntriples"), "an unknown format is refused", 422)

ok(client.post("/ontology-packages", json={"id": "equities_copy", "organization_id": "acme", "owning_project_id": "research",
                                           "display_name": "Equities (from Turtle)"}), "create target package", 201)
imported = ok(client.post("/ontology-packages/equities_copy/versions/import-rdf",
                          json={"version": "1.0.0", "format": "turtle", "content": exported["content"]}), "import the Turtle", 201)
copied = dict(captured["manifest"], package_id="equities_copy")
check(imported["checksum"] == checksum(copied) and imported["validation"]["status"] == "PASS",
      "the imported version is the captured manifest under its new package id, and validates", imported["validation"])

ok(client.post("/ontology-packages", json={"id": "portfolio", "organization_id": "acme", "owning_project_id": "research",
                                           "display_name": "Portfolio (foreign OWL)"}), "create package for a foreign file", 201)
portfolio = ok(client.post("/ontology-packages/portfolio/versions/import-rdf",
                           json={"version": "0.1.0", "format": "turtle", "content": FOREIGN}), "import a foreign OWL + SHACL file", 201)
check(portfolio["validation"]["status"] == "PASS" and portfolio["import_report"]["object_types"] == 5,
      "a foreign model becomes a valid package version", portfolio["validation"])
ok(client.post("/ontology-packages/portfolio/versions/0.1.0/publish", json={"expected_checksum": portfolio["checksum"]}), "publish it")
install = ok(client.post("/ontology-packages/portfolio/versions/0.1.0/install",
                         json={"target_project_id": "trading", "namespace": "pf", "expected_checksum": portfolio["checksum"]}),
             "install the foreign model into another project", 201)
check({row["resource_id"] for row in install["installed_resources"]} >= {"pf__Equity", "pf__Bond", "pf__holds"} or
      {row["resource_id"] for row in install["installed_resources"]} >= {"pf__Equity", "pf__Bond", "pf__heldBy"},
      "classes and links land in the target project", install["installed_resources"])
with SessionLocal() as db:
    equity_type = db.get(models.ObjectType, "pf__Equity")
    check(equity_type is not None and equity_type.project_id == "trading", "the installed type belongs to the target project")
    errors = validate_object_properties(equity_type, {"ticker": "aapl1", "name": "Apple"})
    check(any("pattern" in error for error in errors), "an imported sh:pattern is enforced on write", errors)
    errors = validate_object_properties(equity_type, {"ticker": "aapl", "name": "Apple"})
    check(not any("pattern" in error for error in errors), "with its sh:flags \"i\" (I28)", errors)
    conforming = {"id": "aapl", "ticker": "AAPL", "name": "Apple", "board": "NYSE"}
    check(validate_object_properties(equity_type, conforming) == [], "a conforming object is accepted",
          validate_object_properties(equity_type, conforming))
    check("Missing required property 'id'" in validate_object_properties(equity_type, {"ticker": "AAPL", "name": "Apple"}),
          "a class with no declared key gets `id`, the individual's local name, as a required key")

ok(client.post("/ontology-packages/portfolio/versions/import-rdf", json={"version": "0.2.0", "format": "turtle", "content": "@prefix x: <"}),
   "malformed Turtle is refused", 422)
ok(client.post("/ontology-packages/portfolio/versions/import-rdf",
               json={"version": "0.2.0", "format": "turtle", "content": "@prefix ex: <https://e/> . ex:a ex:b ex:c ."}),
   "a file with no class is refused", 422)
active[0] = bob
ok(client.post("/ontology-packages/portfolio/versions/import-rdf", json={"version": "0.3.0", "format": "turtle", "content": FOREIGN}),
   "a viewer cannot import", 403)
ok(client.get("/ontology-packages/portfolio/versions/0.1.0/export/rdf"), "a project viewer, who lacks export there, cannot export", 403)
active[0] = carol
ok(client.get("/ontology-packages/portfolio/versions/0.1.0/export/rdf"), "another organization cannot export", 403)

# --- 4a. The data in a file becomes import-job records (I9) -----------------------------------

DATA = FOREIGN + r'''
pf:msft a pf:Equity ; pf:ticker "MSFT" ; pf:shares 12 ; pf:board "NASDAQ" .
pf:ust10 a pf:Bond ; pf:name "US Treasury 10y" ; pf:couponRate 4.25 ; pf:issuedBy pf:treasury .
pf:treasury a pf:Issuer .
pf:mine a pf:Portfolio ; pf:holds pf:apple, pf:msft, pf:ust10 ; pf:weight 1.0 .
'''
active[0] = alice
converted = ok(client.post("/ontology-packages/rdf/records", json={"format": "turtle", "content": DATA}), "convert individuals to records")
check(converted["counts"] == {"Bond": 1, "Equity": 2, "Issuer": 1, "Portfolio": 1}, "one list of records per class", converted["counts"])
equities = {row["id"]: row for row in converted["records"]["Equity"]}
check(equities["msft"]["ticker"] == "MSFT" and equities["msft"]["shares"] == 12 and equities["msft"]["board"] == "NASDAQ",
      "literals keep their types, keyed like the imported properties", equities["msft"])
check(converted["records"]["Bond"][0]["couponRate"] == 4.25 and converted["records"]["Bond"][0]["issuedBy"] == "treasury",
      "a decimal stays a number, and a reference becomes the referenced record's id", converted["records"]["Bond"][0])
check(sorted(converted["records"]["Portfolio"][0]["holds"]) == ["apple", "msft", "ust10"], "several values become a list")
check(set(equities["msft"]) <= {"id", "_iri", "ticker", "shares", "board"} and equities["msft"]["_iri"] == "https://example.org/portfolio#msft",
      "each record keeps its IRI", equities["msft"])
job = ok(client.post("/imports/json", json={"project_id": "trading", "display_name": "Equities from RDF",
                                             "records": converted["records"]["Equity"]}), "the records start an import job", 201)
check(job["record_count"] == 2 and job["project_id"] == "trading", "with every record, in the project that installed the types", job)
ok(client.post("/ontology-packages/rdf/records", json={"format": "turtle", "content": "@prefix x: <"}), "malformed data is refused", 422)

# --- 4b. A JSON Schema, as Pydantic and most API tools emit (I7) ----------------------------

PYDANTIC = {
    "title": "Signal", "type": "object", "description": "A buy or sell call on one ticker",
    "properties": {
        "id": {"title": "Id", "type": "string"},
        "action": {"$ref": "#/$defs/Action"},
        "confidence": {"title": "Confidence", "type": "number", "minimum": 0, "maximum": 1},
        "issued": {"title": "Issued", "type": "string", "format": "date-time"},
        "ticker": {"$ref": "#/$defs/Ticker"},
        "peers": {"title": "Peers", "type": "array", "items": {"$ref": "#/$defs/Ticker"}},
        "tags": {"title": "Tags", "type": "array", "items": {"type": "string"}},
        "note": {"anyOf": [{"type": "string", "maxLength": 280}, {"type": "null"}], "default": None, "title": "Note"},
        "edge": {"title": "Edge", "type": "number", "exclusiveMinimum": 0},
        "lot": {"type": "integer", "multipleOf": 100},
    },
    "required": ["id", "action", "confidence", "issued", "ticker", "note"],
    "$defs": {
        "Action": {"title": "Action", "enum": ["BUY", "SELL", "HOLD"], "type": "string"},
        "Ticker": {"title": "Ticker", "type": "object", "description": "A listed equity",
                   "properties": {"symbol": {"title": "Symbol", "type": "string", "pattern": "^[A-Z.]{1,6}$"},
                                  "listed": {"title": "Listed", "type": "string", "format": "date"},
                                  "lot": {"title": "Lot", "type": "integer", "minimum": 1}},
                   "required": ["symbol"]},
    },
}
schema_import = oi.import_text(json.dumps(PYDANTIC), "jsonschema", package_id="signals")
types = {item["id"]: item for item in schema_import.manifest["object_types"]}
check(set(types) == {"Signal", "Ticker"}, "the root model and each object definition become object types", sorted(types))
signal = types["Signal"]["properties"]
check(signal["action"]["enum"] == ["BUY", "SELL", "HOLD"] and signal["action"]["required"] is True,
      "a reference to an enum definition is read into the property", signal["action"])
check(signal["confidence"]["base_type"] == "double" and signal["confidence"]["minimum"] == 0 and signal["confidence"]["maximum"] == 1,
      "number with bounds", signal["confidence"])
check(signal["issued"]["base_type"] == "timestamp" and types["Ticker"]["properties"]["listed"]["base_type"] == "date",
      "format date-time and date pick the temporal base types")
check(signal["note"]["required"] is False and signal["note"]["max_length"] == 280,
      "an Optional field (anyOf with null) is not required, and keeps its rule", signal["note"])
check(signal["tags"]["base_type"] == "array", "an array of strings is an array property")
check("minimum" not in signal["edge"] and signal["edge"]["exclusive_minimum"] == 0,
      "exclusiveMinimum is carried as an exclusive bound, not passed off as inclusive (I26)", signal["edge"])
check(types["Ticker"]["primary_key"] == "symbol" and types["Signal"]["primary_key"] == "id",
      "a required id or symbol is taken as the key, and the report says so")
links = {item["id"]: item for item in schema_import.manifest["link_types"]}
check(links["ticker"]["cardinality"] == "MANY_TO_ONE" and links["peers"]["cardinality"] == "MANY_TO_MANY"
      and links["peers"]["target_object_type_id"] == "Ticker", "references to an object become links; an array of them many-to-many", links)
codes = {item["code"] for item in schema_import.report["notes"]}
check({"PRIMARY_KEY_GUESSED", "CONSTRAINT_NOT_CARRIED", "DEFINITIONS_INLINED"} <= codes, "the report says what was guessed or left out", codes)
with SessionLocal() as db:
    from app.ontology_packages import _validate_manifest  # noqa: E402
    check(_validate_manifest(db, schema_import.manifest)["status"] == "PASS", "the result is a valid manifest")
try:
    oi.import_text("[1, 2]", "jsonschema", package_id="x")
    check(False, "a JSON Schema must be an object")
except oi.InterchangeError:
    check(True, "a JSON Schema must be an object")
active[0] = alice
ok(client.post("/ontology-packages", json={"id": "signals", "organization_id": "acme", "owning_project_id": "research",
                                           "display_name": "Signals (JSON Schema)"}), "create a package for a JSON Schema", 201)
from_schema = ok(client.post("/ontology-packages/signals/versions/import-rdf",
                             json={"version": "1.0.0", "format": "jsonschema", "content": json.dumps(PYDANTIC)}), "import it over HTTP", 201)
check(from_schema["validation"]["status"] == "PASS" and from_schema["import_report"]["object_types"] == 2, "and it validates", from_schema["validation"])

# --- 5. The command line ----------------------------------------------------------------------

import ontology_cli  # noqa: E402

check(ontology_cli._rdf_format(Path("model.ttl"), None) == "turtle" and ontology_cli._rdf_format(Path("m.jsonld"), None) == "jsonld"
      and ontology_cli._rdf_format(Path("signal.schema.json"), None) == "jsonschema",
      "the CLI picks the syntax from the file extension")
args = ontology_cli.build_parser().parse_args(["import-rdf", "--package", "p", "--version", "1.0.0", "--input", "x.ttl"])
check(args.command == "import-rdf" and args.input == [Path("x.ttl")], "import-rdf is a CLI command")

print(f"ontology interchange: {passed} checks passed")
