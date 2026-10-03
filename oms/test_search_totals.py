"""`GET /search` tells the truth about its cut (GOAL_HOME H2a).

Search read every row of eleven tables into Python, scored them there, sorted and sliced,
and called the length of what was left `count`: no caller could say "25 of 30", because
nothing knew there were 30. Now each kind is read through the caller's project scope and
matched, scored, ordered and cut in SQL, and counted before the cut. `total` and `counts`
are the matches there are. `kind` repeats, a kind search does not answer is refused, and
every row carries `app_url`, the screen that opens it, where one does.

Each claim below was run once failing with the part it defends taken away.
"""
import inspect
import os
import re
import tempfile
import time

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'search_totals.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402

from app import investigations, modeling, models, ops_control, platform_core, production_auth  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.workspace_routes import KINDS, app_url, workspace_href  # noqa: E402
from request_cost import counting, summarize  # noqa: E402

client = TestClient(app)
passed = 0
SEARCH_KINDS = list(platform_core._search_kinds())
TABLES = ["object_types", "object_instances", "data_assets", "pipeline_definitions", "action_types",
          "logic_functions", "agent_definitions", "ops_events", "ops_incidents", "investigation_workspaces",
          "modeling_objectives", "pipeline_builder_graphs", "platform_artifacts"]


def check(condition, message):
    global passed
    assert condition, message
    passed += 1


def answer(response, label, expected=200):
    check(response.status_code == expected, f"{label}: {response.status_code} {response.text[:600]}")
    return response.json() if response.content else {}


def use(principal):
    app.dependency_overrides[production_auth.current_principal] = lambda: principal


def run(path, method="get", **kwargs):
    """The answer, and every statement the request ran: the listener is attached before it
    starts and removed after it ends, so it witnesses the whole request."""
    with counting(engine) as statements:
        response = getattr(client, method)(path, **kwargs)
    return answer(response, path), list(statements)


def on(table, statements):
    return [statement for statement in statements if re.search(rf"\bFROM {table}\b", statement)]


def rows(body):
    return [(row["kind"], row["id"]) for row in body["results"]]


admin = production_auth.Principal("platform-admin", "Admin", None, ["administrator"], ["*"],
                                  organization_id="totals-org", project_ids=["*"])
alpha = production_auth.Principal("alpha-admin", "Alpha", None, ["administrator"], ["*"],
                                  organization_id="totals-org", project_ids=["alpha"])
beta = production_auth.Principal("beta-admin", "Beta", None, ["administrator"], ["*"],
                                 organization_id="totals-org", project_ids=["beta"])

use(admin)
answer(client.post("/tenancy/organizations", json={"id": "totals-org", "display_name": "Totals Org"}), "organization", 201)
for project in ("alpha", "beta"):
    answer(client.post("/tenancy/projects", json={"id": project, "organization_id": "totals-org", "display_name": project}),
           f"{project} project", 201)

now = int(time.time())
with SessionLocal() as db:
    ops_control._ensure_tables(db)
    for n in range(30, 0, -1):  # in reverse, so a page the database did not order is the wrong 25
        db.add(models.DataAsset(id=f"tot_{n:02d}", project_id="alpha", display_name=f"Totals dataset {n:02d}", kind="dataset",
                                asset_schema={}, records=[{"i": 1}], created_at=now, updated_at=now))
    for n in (1, 2):
        db.add(models.DataAsset(id=f"tot_beta_{n}", project_id="beta", display_name=f"Totals beta {n}", kind="dataset",
                                asset_schema={}, records=[], created_at=now, updated_at=now))
    # One row of each kind in alpha whose name holds "Quorvex", so a kind that counts 0 is a
    # table whose query found nothing, not one nobody seeded.
    db.add(models.ObjectType(id="quorvex_type", project_id="alpha", display_name="Quorvex type", properties={},
                             created_at=now, updated_at=now))
    for object_id, properties in (("quorvex_object", {"name": "Quorvex object", "serial": "QX-77"}),
                                  ("quorvex_numbered", {"name": 7, "label": "quorvex numbered"}),
                                  ("quorvex_bare", {"label": "quorvex bare"})):
        db.add(models.ObjectInstance(id=object_id, project_id="alpha", object_type_id="quorvex_type", properties=properties,
                                     created_at=now, updated_at=now))
    db.add(models.DataAsset(id="quorvex_dataset", project_id="alpha", display_name="Quorvex dataset", kind="dataset",
                            asset_schema={}, records=[], created_at=now, updated_at=now))
    db.add(models.PipelineDefinition(id="quorvex_pipeline", project_id="alpha", display_name="Quorvex pipeline",
                                     input_asset_id="quorvex_dataset", output_asset_id="quorvex_dataset", mode="batch",
                                     steps=[], created_at=now, updated_at=now))
    db.add(models.ActionType(id="quorvex_action", project_id="alpha", display_name="Quorvex action", parameters={}, rules={}))
    db.add(models.LogicFunction(id="quorvex_logic", project_id="alpha", display_name="Quorvex logic", blocks=[],
                                input_schema={}, output_schema={}, created_at=now, updated_at=now))
    db.add(models.AgentDefinition(id="quorvex_agent", project_id="alpha", display_name="Quorvex agent", system_prompt="",
                                  allowed_object_types=[], allowed_actions=[], created_at=now, updated_at=now))
    ops_control.record_ops_event(db, source="alpha-sensor", event_type="reliability.threshold", severity="high",
                                 title="Quorvex event", project_id="alpha")
    db.add(ops_control.Incident(id="quorvex_incident", project_id="alpha", display_name="Quorvex incident", description="",
                                severity="high", status="OPEN", owner="alpha-admin", linked_objects=[], alert_ids=[],
                                approval_ids=[], runbook_execution_ids=[], timeline=[], created_at=now, updated_at=now))
    db.add(investigations.InvestigationWorkspace(id="quorvex_investigation", project_id="alpha",
                                                 display_name="Quorvex investigation", status="OPEN", owner="alpha-admin",
                                                 object_refs=[], alert_ids=[], incident_ids=[], created_at=now, updated_at=now))
    db.add(modeling.ModelingObjective(id="quorvex_model", project_id="alpha", display_name="Quorvex model",
                                      problem_type="classification", target_field="label", feature_fields=[],
                                      input_asset_id="quorvex_dataset", created_at=now, updated_at=now))
    # For the ranking: the twins go in in the wrong order, so the database's own order is wrong.
    for asset_id, name in (("rk_both", "Ranko zeta"), ("rk_a", "Ranko a"), ("rk_twin_2", "Ranko twin"), ("rk_twin_1", "Ranko twin")):
        db.add(models.DataAsset(id=asset_id, project_id="alpha", display_name=name, kind="dataset", asset_schema={},
                                records=[], created_at=now, updated_at=now))
    db.add(models.ObjectType(id="rk_type", project_id="alpha", display_name="Ranko", properties={}, created_at=now, updated_at=now))
    # Names the stored JSON escapes: non-ASCII, a cased non-ASCII letter, a double quote.
    db.add(models.ObjectType(id="intl_type", project_id="alpha", display_name="International", properties={},
                             created_at=now, updated_at=now))
    for object_id, name in (("kr_pump", "펌프 A"), ("ecole_obj", "École roster"), ("muller_obj", "MÜLLER plant"),
                            ("valve_quote", 'Valve "A"')):
        db.add(models.ObjectInstance(id=object_id, project_id="alpha", object_type_id="intl_type", properties={"name": name},
                                     created_at=now, updated_at=now))
    db.add(models.ActionType(id="rk_mover", project_id="alpha", display_name="Mover", description="Moves", parameters={}, rules={}))
    db.commit()

# The builders' artifacts and a Pipeline Builder graph, through the API so their URLs answer.
# Creating an artifact also files an ops event under project "default", which neither alpha
# nor beta can see: that is why the claims run as alpha and beta, not as admin.
use(alpha)
for artifact_type in ("workshop", "aip_logic", "investigation_graph", "entity_resolution", "platform_graph"):
    answer(client.post("/artifacts", json={"id": f"quorvex_{artifact_type}", "project_id": "alpha", "artifact_type": artifact_type,
                                           "display_name": f"Quorvex {artifact_type}"}), f"artifact {artifact_type}", 201)
answer(client.post("/pipeline-builder/graphs", json={"id": "quorvex_graph", "project_id": "alpha", "display_name": "Quorvex graph"}),
       "pipeline graph", 201)
# Titles that sort against their kinds, and an artifact only its kind's name matches.
for artifact_id, artifact_type, name in (("zorbit_aaa", "workshop", "Zorbit aaa"), ("zorbit_zzz", "aip_logic", "Zorbit zzz"),
                                         ("flow_one", "aip_logic", "Flow")):
    answer(client.post("/artifacts", json={"id": artifact_id, "project_id": "alpha", "artifact_type": artifact_type,
                                           "display_name": name}), f"artifact {artifact_id}", 201)
use(beta)
answer(client.post("/artifacts", json={"id": "quorvex_beta_workshop", "project_id": "beta", "artifact_type": "workshop",
                                       "display_name": "Quorvex beta workshop"}), "beta artifact", 201)

# S1. The condition: 30 datasets, limit 25, total 30.
use(alpha)
body = answer(client.get("/search?q=Totals&kind=dataset&limit=25"), "alpha searches Totals")
check(body["total"] == 30, f"alpha: total {body['total']} for the 30 matching datasets alpha can see")
check(body["count"] == 25, f"count {body['count']} is not the 25 rows returned")
check(body["counts"] == {"dataset": 30}, f"counts {body['counts']}")
check([row["title"] for row in body["results"]] == [f"Totals dataset {n:02d}" for n in range(1, 26)],
      f"the 25 rows are not the first 25 datasets by title: {[row['title'] for row in body['results']]}")
check({row["score"] for row in body["results"]} == {10}, f"scores {sorted({row['score'] for row in body['results']})}")
body = answer(client.get("/search?q=Totals&limit=25"), "alpha searches Totals in every kind")
check(list(body["counts"]) == SEARCH_KINDS, f"counts lists {len(body['counts'])} kinds, not every kind searched ({len(SEARCH_KINDS)})")
check(body["counts"]["dataset"] == 30 and sum(body["counts"].values()) == 30 == body["total"], f"counts {body['counts']}")
body = answer(client.get("/search?q=Totals&kind=dataset&limit=250"), "alpha searches Totals, limit 250")
check(body["count"] == body["total"] == 30, f"limit 250: count {body['count']}, total {body['total']}")
# An empty q: every row of the kind, each scored 1, in title order, counted.
body, statements = run("/search?kind=dataset&limit=25")
alpha_datasets = 35
check(body["total"] == alpha_datasets and body["count"] == 25, f"empty q: count {body['count']}, total {body['total']}")
check({row["score"] for row in body["results"]} == {1}, f"empty q scored {sorted({row['score'] for row in body['results']})}")
titles = [row["title"] for row in body["results"]]
check(titles == sorted(titles), f"empty q: rows not in title order: {titles}")
check(len(on("data_assets", statements)) == 1 and "OVER (" in on("data_assets", statements)[0],
      f"empty q ran {len(on('data_assets', statements))} statements on data_assets, not one that pages and counts")
# A cut page whose rows score differently: the cut keeps the best, in SQL and across tables.
body = answer(client.get("/search?q=ranko zeta&kind=dataset&limit=1"), "q=ranko zeta, one dataset")
check(rows(body) == [("dataset", "rk_both")] and body["total"] == 4,
      f"q=ranko zeta limit 1 kept {rows(body)}, total {body['total']}: the page was cut before it was ordered by score")
body = answer(client.get("/search?q=ranko zeta&limit=1"), "q=ranko zeta, one row of any kind")
check(rows(body) == [("dataset", "rk_both")] and body["total"] == 5, f"q=ranko zeta limit 1 over every kind kept {rows(body)}")

# S2. app_url on every row; the routed kinds are routes.json's.
body = answer(client.get("/search?q=Quorvex&limit=250"), "alpha searches Quorvex")
expected_counts = {kind: 1 for kind in SEARCH_KINDS}
expected_counts["object"] = 3
check(body["counts"] == expected_counts, f"alpha's Quorvex counts {body['counts']}, not one per kind (three objects)")
check(all("app_url" in row and row.get("project_id") == "alpha" for row in body["results"]),
      "a row has no app_url, or not alpha's project_id")
for row in body["results"]:
    if row["kind"] == "object_type":
        expected = workspace_href("object-explorer", type=row["id"])
        check(row["app_url"] == expected == row["url"],
              f"object_type {row['id']}: app_url {row['app_url']}, not search's Object Explorer link (BP)")
    elif row["kind"] in KINDS:
        expected = app_url(row["kind"], row["id"], **({"type": "quorvex_type"} if row["kind"] == "object" else {}))
        check(row["app_url"] == expected, f"{row['kind']} {row['id']}: app_url {row['app_url']}, not {expected}")
    else:
        check(row["app_url"] is None, f"{row['kind']} {row['id']}: app_url {row['app_url']} for a kind no screen opens")
routed = {row["kind"] for row in body["results"] if row["app_url"]}
check(routed == set(KINDS), f"routes.json kinds with no search row: {sorted(set(KINDS) - routed)}")
check("quorvex_platform_graph" not in {row["id"] for row in body["results"]} and "platform_graph" not in body["counts"],
      "quorvex_platform_graph found: an artifact type with no screen was searched")
titles = {row["id"]: row["title"] for row in body["results"] if row["kind"] == "object"}
check(titles == {"quorvex_object": "Quorvex object", "quorvex_numbered": "7", "quorvex_bare": "quorvex_bare"},
      f"objects titled {titles}")
for row in body["results"]:
    if row["kind"] in ("pipeline_graph", "workshop", "aip_logic", "investigation_graph", "entity_resolution"):
        check(client.get(row["url"]).status_code == 200, f"{row['kind']} {row['id']}: its url {row['url']} does not answer")

# S3. kind repeats; case and repeats fold.
body = answer(client.get("/search?q=Quorvex&kind=dataset&kind=object_type"), "two kinds")
check(body["counts"] == {"object_type": 1, "dataset": 1} and body["total"] == 2,
      f"kind=dataset&kind=object_type counted {body['counts']}: kind is not repeatable")
check({row["kind"] for row in body["results"]} <= {"object_type", "dataset"}, f"rows of other kinds: {rows(body)}")
body = answer(client.get("/search?q=Quorvex&kind=DATASET&kind=dataset"), "a kind twice")
check(body["counts"] == {"dataset": 1} and body["total"] == 1,
      f"kind=DATASET&kind=dataset counted {body['counts']}, total {body['total']}")

# S4. A kind search does not answer is refused, and so is a q too long to put in SQL.
for kind in ("media_set", "automation", "workbook", "vertex_graph", "nonsense"):
    refused = answer(client.get(f"/search?kind={kind}"), f"kind={kind}", 422)
    check(refused["detail"]["unknown"] == [kind], f"kind={kind} answered {refused}: a kind search does not answer must be refused")
refused = answer(client.get("/search?kind=automation"), "kind=automation", 422)
check("no project" in refused["detail"]["message"], f"kind=automation: the 422 does not say why it is held out: {refused}")
answer(client.get("/search?kind=dataset&kind=nonsense"), "one known kind and one unknown", 422)
answer(client.post("/search/query", json={"kinds": ["automation"]}), "POST kinds automation", 422)
words = [f"zz{n:02d}" for n in range(platform_core.SEARCH_TERMS_MAX - 1)]
body = answer(client.get("/search", params={"q": " ".join(words + ["quorvex"]), "limit": 250}),
              f"{platform_core.SEARCH_TERMS_MAX} words")
check(body["counts"]["event"] == 1, f"{platform_core.SEARCH_TERMS_MAX} words, one matching, found {body['counts']['event']} events")
refused = answer(client.get("/search", params={"q": " ".join(words + ["quorvex", "zz99"])}),
                 f"{platform_core.SEARCH_TERMS_MAX + 1} words", 422)
answer(client.post("/search/query", json={"q": "a" * platform_core.SEARCH_TERM_LENGTH_MAX}), "a word at the length cap")
refused = answer(client.post("/search/query", json={"q": "a" * 50_001}), "a 50,001-character word", 422)
check(str(platform_core.SEARCH_TERM_LENGTH_MAX) in refused["detail"]["message"], f"the long word's 422 names no cap: {refused}")

# S5. Scope: rows, counts and every COUNT.
use(beta)
body = answer(client.get("/search?q=Quorvex&limit=250"), "beta searches Quorvex")
check(rows(body) == [("workshop", "quorvex_beta_workshop")], f"beta found alpha's rows: {rows(body)}")
check(body["total"] == 1 and body["counts"]["workshop"] == 1, f"beta's Quorvex counts {body['counts']}")
body, statements = run("/search?q=Totals&kind=dataset&limit=1")
check(body["count"] == 1 and body["total"] == 2, f"beta: total {body['total']} for q=Totals: the COUNT is not scoped")
check(len(on("data_assets", statements)) == 1 and "OVER (" in on("data_assets", statements)[0],
      "beta's cut page was not counted in its own statement")
body, statements = run("/search?q=Quorvex&kind=workshop&kind=aip_logic&limit=1")
check(body["total"] == 1 and body["counts"] == {"aip_logic": 0, "workshop": 1},
      f"beta's artifact counts {body['counts']}: the GROUP BY is not scoped, or a kind it found none of is missing")
check(len(on("platform_artifacts", statements)) == 1 and "OVER (" in on("platform_artifacts", statements)[0],
      "beta's cut artifact page was not counted in its own statement")
use(alpha)
body, statements = run("/search?q=Quorvex&kind=workshop&kind=aip_logic&kind=investigation_graph&kind=entity_resolution&limit=2")
check(body["count"] == 2 and body["total"] == 4 and body["counts"] == {kind: 1 for kind in
      ("aip_logic", "entity_resolution", "investigation_graph", "workshop")},
      f"alpha's four artifact kinds, limit 2: count {body['count']}, counts {body['counts']}")
check(rows(body) == [("aip_logic", "quorvex_aip_logic"), ("entity_resolution", "quorvex_entity_resolution")],
      f"alpha's four artifact kinds, limit 2, kept {rows(body)}")
artifact_statements = on("platform_artifacts", statements)
check(len(artifact_statements) == 1 and "OVER (" in artifact_statements[0],
      f"{len(artifact_statements)} statements on platform_artifacts, not one that pages and counts")
body = answer(client.get("/search?q=zorbit&kind=workshop&kind=aip_logic&limit=1"), "q=zorbit, limit 1")
check(rows(body) == [("aip_logic", "zorbit_zzz")],
      f"q=zorbit limit 1 kept {rows(body)}: artifacts tied on score are not ordered by kind before title")
body = answer(client.get("/search?q=aip&kind=aip_logic"), "q=aip")
scores = {row["id"]: row["score"] for row in body["results"]}
check(scores.get("flow_one") == 15, f"q=aip scored the aip_logic Flow {scores.get('flow_one')}, not 15")
body = answer(client.get("/search?q=logic&kind=aip_logic"), "q=logic")
scores = {row["id"]: row["score"] for row in body["results"]}
check(scores.get("flow_one") == 10, f"q=logic scored the aip_logic Flow {scores.get('flow_one')}, not 10: its kind's name holds the word")
check("db.query(" not in inspect.getsource(platform_core._search),
      "search reads a table outside the project scope (db.query in _search)")

# S6. What a term matches: the stored columns, as stored, with LIKE's wildcards escaped.
body = answer(client.get("/search?q=qx-77"), "q=qx-77")
check(rows(body) == [("object", "quorvex_object")], f"q=qx-77 found {rows(body)}, not the object whose properties hold it")
body = answer(client.get("/search", params={"q": "%"}), "q=%")
check(body["total"] == 0, f"q=% matched {body['total']} rows: a LIKE wildcard in a term was not escaped")
body = answer(client.get("/search?q=schema&kind=dataset"), "q=schema")
check(body["total"] == 0, f"q=schema found {body['total']} datasets by the payload's wrapper key")
for q, found in (("펌프", "kr_pump"), ("école", "ecole_obj"), ("ÉCOLE", "ecole_obj"), ("müller", "muller_obj"),
                 ("MÜLLER", "muller_obj"), ('"a"', "valve_quote")):
    body = answer(client.get("/search", params={"q": q, "kind": "object"}), f"q={q}")
    check(("object", found) in rows(body), f"q={q} did not find the object named for it ({found}): found {rows(body)}")

# S7. Ranking is today's: 10 a term held, 5 more for a kind's name it starts, then kind, title, id.
body = answer(client.get("/search?q=ranko zeta&kind=dataset&kind=object_type&limit=250"), "q=ranko zeta")
ranked = [(row["kind"], row["id"], row["score"]) for row in body["results"]]
check(ranked == [("dataset", "rk_both", 20), ("dataset", "rk_a", 10), ("dataset", "rk_twin_1", 10),
                 ("dataset", "rk_twin_2", 10), ("object_type", "rk_type", 10)], f"q=ranko zeta ranked {ranked}")
body = answer(client.get("/search?q=ranko&limit=2"), "q=ranko, limit 2")
check([row["id"] for row in body["results"]] == ["rk_a", "rk_twin_1"] and body["total"] == 5
      and body["counts"]["dataset"] == 4 and body["counts"]["object_type"] == 1,
      f"q=ranko limit 2: {[row['id'] for row in body['results']]}, counts {body['counts']}")
body = answer(client.get("/search?q=act&kind=action"), "q=act")
scores = {row["id"]: row["score"] for row in body["results"]}
check(scores.get("rk_mover") == 15, f"q=act scored the Mover action {scores.get('rk_mover')}, not 15")

# S8. No Python scan, and a bounded number of statements.
body, statements = run("/search?q=Totals&kind=dataset&limit=25")
assets = on("data_assets", statements)
check(len(assets) == 1 and "LIMIT" in assets[0] and "count(*) OVER ()" in assets[0],
      f"{len(assets)} statements on data_assets for a cut page, not one that pages and counts")
check(not any("data_assets.records AS" in s for s in statements), "data_assets.records loaded for the page")
body, statements = run("/search?q=Totals&kind=dataset&limit=250")
check(len(on("data_assets", statements)) == 1, f"a short page ran {len(on('data_assets', statements))} statements on data_assets, not 1")
body, statements = run("/search?q=Totals&limit=25")
for table in TABLES:
    mine = on(table, statements)
    check(len(mine) == 1, f"{len(mine)} statements on {table}, not one")
    check(all("LIMIT" in s and "OVER (" in s for s in mine), f"SELECT ... FROM {table} with no LIMIT, or not counted with its page")
check(len(on("platform_artifacts", statements)) == 1, f"platform_artifacts read {len(on('platform_artifacts', statements))} times")
repeats = summarize(statements)
check(repeats["worst_repeat"] == 0, f"GET /search repeats a statement: {repeats['repeats'][:2]}")
body, statements = run("/search/query", method="post", json={"q": "Totals"})
repeats = summarize(statements)
check(repeats["worst_repeat"] == 0, f"POST /search/query repeats a statement: {repeats['repeats'][:2]}")

# S9. POST answers as GET does.
posted = answer(client.post("/search/query", json={"q": "Totals", "kinds": ["dataset"], "limit": 25, "include_payload": True}),
                "POST Totals")
got = answer(client.get("/search?q=Totals&kind=dataset&limit=25"), "GET Totals")
check(posted["count"] == 25 and posted["total"] == 30 and posted["counts"] == {"dataset": 30}, "POST /search/query has no total")
check([row["app_url"] for row in posted["results"]] == [row["app_url"] for row in got["results"]], "POST's app_urls are not GET's")
check(all(row.get("payload") == {"schema": {}} for row in posted["results"]), "include_payload returned no payload")
posted = answer(client.post("/search/query", json={"q": "Totals", "kinds": ["dataset"], "limit": 1000}), "POST limit 1000")
check(posted["count"] == 30, f"POST limit 1000 returned {posted['count']} rows")
for low in (0, -1):
    posted = answer(client.post("/search/query", json={"q": "Totals", "kinds": ["dataset"], "limit": low}), f"POST limit {low}")
    check(posted["count"] == 1 and posted["total"] == 30, f"POST limit {low} returned {posted['count']} rows, not 1")

app.dependency_overrides.clear()
engine.dispose()
print(f"Search totals verified: {passed} assertions passed.")
