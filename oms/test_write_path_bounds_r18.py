"""Write paths read the rows their request names (R18 of GOAL_REPAIR_2026-08-23).

`audit_query_bounds.py` counted 23 unbounded reads on write paths. This holds each change that
brought the count down to the answer the old read gave, worked out here from every row:

- `POST /osdk/generate-client` and `POST /osdk/generate` read only the caller's projects (and
  the default-project types whose `__manager` record may place them there), never another
  project's definitions, and return the same client;
- `compile_ontology` narrows to the named object types where some are named, and compiles the
  same definitions, creating no duplicate rows when it runs again;
- the job sweeps in `claim_job` read at most `JOB_SWEEP_BATCH` jobs of a status a call, and
  successive calls still reap and release every one;
- policy evaluation reads only the rules whose scope columns can match the request, and decides
  as before.

One scenario covering all of these (and ontology health, the type manager, the revision manifest
and the explorer's actions, which now stream the same reads) was run against the tree before and
after the change on 2026-12-28 and printed byte-identical output; this file keeps the checks that
do not need the old tree.

Run from the repository root:  python oms/test_write_path_bounds_r18.py
"""
import itertools
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'write_path_bounds_r18.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from app import (aip_extras, models, ontology_functions, ontology_runtime_v1 as runtime, osdk_ops,  # noqa: E402
                 platform_core, platform_runtime, production_auth, semantic_scope)
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
PRINCIPAL = production_auth._local_principal()
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class Loaded:
    """The (model, id, project column) of every row the ORM loads while open."""

    def __init__(self, *models_watched):
        self.models = models_watched
        self.rows = []

    def __enter__(self):
        self._listener = lambda target, context: self.rows.append(
            (type(target).__name__, target.id, getattr(target, "project_id", None)))
        for model in self.models:
            event.listen(model, "load", self._listener)
        return self

    def __exit__(self, *exc):
        for model in self.models:
            event.remove(model, "load", self._listener)
        return False


# --- an ontology in three projects, with default-project types placed by their record -----------
with SessionLocal() as db:
    def object_type(type_id, project, properties, manager=None):
        properties = dict(properties)
        if manager:
            properties["__manager"] = {"project_id": manager, "status": "ACTIVE"}
        # Inserted under the mapper, so a legacy row keeps its record as migration 0072 found it.
        db.execute(models.ObjectType.__table__.insert(), [{
            "id": type_id, "project_id": project, "display_name": type_id.title(), "description": "",
            "properties": properties, "created_at": 1, "updated_at": 1}])

    object_type("customer", "alpha", {"name": {"type": "string", "indexed": True}, "age": {"type": "integer", "minimum": 0}})
    object_type("order", "alpha", {"total": "number"})
    object_type("legacy_alpha", "default", {"x": "string"}, manager="alpha")
    object_type("legacy_beta", "default", {"y": "string"}, manager="beta")
    object_type("plain_default", "default", {"z": "string"})
    object_type("beta_secret", "beta", {"s": "string"})
    for index in range(40):
        object_type(f"bulk_{index:02d}", ("alpha", "beta", "gamma")[index % 3],
                    {"v": {"type": "integer", "indexed": index % 4 == 0, "maximum": 10}})
    for link_id, project, source, target in (
            ("places", "alpha", "customer", "order"), ("legacy_link", "alpha", "legacy_alpha", "customer"),
            ("bulk_link", "alpha", "bulk_03", "bulk_06"), ("beta_link", "beta", "beta_secret", "beta_secret"),
            ("default_link", "default", "plain_default", "plain_default")):
        db.add(models.LinkType(id=link_id, project_id=project, display_name=link_id, description="",
                               source_object_type_id=source, target_object_type_id=target, cardinality="ONE_TO_MANY"))
    for action_id, project, target in (("refund", "alpha", "order"), ("touch", "alpha", "customer"), ("free", "alpha", None),
                                       ("beta_action", "beta", "beta_secret"), ("default_action", "default", None)):
        db.add(models.ActionType(id=action_id, project_id=project, display_name=action_id, description="",
                                 parameters={"object_id": "string"},
                                 rules={"object_mutations": [{"object_type_id": target}]} if target else {}))
    for function_id, bound in (("f_alpha", "customer"), ("f_beta", "beta_secret"), ("f_free", None), ("f_ghost", "nope"),
                               ("f_legacy_alpha", "legacy_alpha"), ("f_legacy_beta", "legacy_beta")):
        db.add(ontology_functions.OntologyFunction(id=function_id, display_name=function_id, kind="query", input_schema={},
                                                   object_type_id=bound, expression={}, created_at=1, updated_at=1))
    db.commit()


# --- 1. the OSDK client: the old whole-table read, worked out here -------------------------------
def old_client_rows(db, projects, object_type_ids=None):
    def visible(project_id):
        return projects is None or project_id in projects
    query = db.query(models.ObjectType)
    if object_type_ids:
        query = query.filter(models.ObjectType.id.in_(object_type_ids))
    types = [row.id for row in query.all() if visible(semantic_scope.object_type_project(row))]
    visible_ids = {row.id for row in db.query(models.ObjectType).all() if visible(semantic_scope.object_type_project(row))}
    links = [row.id for row in db.query(models.LinkType).all() if visible(row.project_id)]
    actions = [row.id for row in db.query(models.ActionType).all() if visible(row.project_id)]
    functions = [row.id for row in db.query(ontology_functions.OntologyFunction).all()
                 if not row.object_type_id or row.object_type_id in visible_ids]
    return types, links, actions, functions


def generated(db, body):
    result = osdk_ops.generate_client(osdk_ops.GenerateClientRequest(**body), db, PRINCIPAL)
    return result


scopes = [({"project_id": "alpha"}, {"alpha"}), ({"project_id": "beta"}, {"beta"}),
          ({"project_id": "default"}, {"default"}), ({}, None),
          ({"project_id": "alpha", "object_type_ids": ["order", "legacy_alpha", "beta_secret"]}, {"alpha"})]
real_visible = semantic_scope.visible_projects
for body, projects in scopes + [("two", {"alpha", "gamma"})]:
    if body == "two":  # a principal who reaches two projects and names neither
        semantic_scope.visible_projects = lambda db, principal, project_id=None, permission="view": {"alpha", "gamma"}
        body = {}
    try:
        with SessionLocal() as db, Loaded(models.ObjectType, models.LinkType, models.ActionType) as loaded:
            result = generated(db, body)
        with SessionLocal() as db:
            types, links, actions, functions = old_client_rows(db, projects, body.get("object_type_ids"))
            osdk_projects = semantic_scope.visible_projects(db, PRINCIPAL)
            osdk_types = old_client_rows(db, osdk_projects)[0]
            with Loaded(models.ObjectType) as osdk_loaded:
                osdk = aip_extras.generate_osdk(aip_extras.OsdkGenerateRequest(), db, PRINCIPAL)
    finally:
        semantic_scope.visible_projects = real_visible
    label = f"generate-client {body} for {projects}"
    check([row["object_type_id"] for row in result["sdk"]] == types, f"{label}: the same types, in the same order",
          [row["object_type_id"] for row in result["sdk"]])
    with SessionLocal() as db:
        ends = {row.id: (row.source_object_type_id, row.target_object_type_id) for row in db.query(models.LinkType)}
        expected_osdk = [aip_extras._build_sdk_descriptor(db.get(models.ObjectType, type_id)).name for type_id in osdk_types]
    check(sorted(link["name"] for row in result["sdk"] for link in row["links"])
          == sorted(link for link in links if ends[link][0] in types and ends[link][1] in types),
          f"{label}: the same links", result["sdk"])
    check([row["action_type_id"] for row in result["actions"]] == actions, f"{label}: the same actions", result["actions"])
    check([row["function_id"] for row in result["functions"]] == functions, f"{label}: the same functions",
          [row["function_id"] for row in result["functions"]])
    check([row.name for row in osdk.sdk] == expected_osdk, f"POST /osdk/generate for {osdk_projects}: the same types")
    if projects is not None:
        foreign = [row for row in loaded.rows
                   if row[2] not in projects and row[2] not in ("default", "", None)]
        check(not foreign, f"{label}: no other project's definition is read", foreign)
        check(all(row[2] in projects for row in loaded.rows if row[0] != "ObjectType"),
              f"{label}: links and actions only of the projects", loaded.rows)
    if osdk_projects is not None:
        check(all(row[2] in osdk_projects or row[2] in ("default", "", None) for row in osdk_loaded.rows),
              f"POST /osdk/generate for {osdk_projects}: no other project's type is read", osdk_loaded.rows)

with SessionLocal() as db:
    alpha = generated(db, {"project_id": "alpha", "language": "python"})
check("legacy_alpha" in {row["object_type_id"] for row in alpha["sdk"]}
      and not {"legacy_beta", "beta_secret", "plain_default"} & {row["object_type_id"] for row in alpha["sdk"]},
      "a default-project type goes where its record places it, and nowhere else", alpha["sdk"])
check("beta_secret" not in alpha["python_client"] and "f_beta" not in alpha["python_client"],
      "nothing of beta reaches alpha's client")


# --- 2. compiling a project ---------------------------------------------------------------------
def compiled_state(db, project):
    return (
        sorted((row.id, row.status, row.indexed, row.position) for row in
               db.query(runtime.OntologyPropertyDefinition).filter_by(project_id=project)),
        sorted((row.resource_kind, row.resource_id, row.version, row.status) for row in
               db.query(runtime.OntologyResourceDefinition).filter_by(project_id=project)),
        sorted((row.id, row.status) for row in db.query(runtime.OntologyIndexDefinition).filter_by(project_id=project)),
    )


def compile_(project, object_type_ids=None):
    response = client.post("/api/v1/ontology/compile", json={"project_id": project, "object_type_ids": object_type_ids or []})
    return response


first = compile_("alpha")
check(first.status_code == 200, "alpha compiles", first.text[:300])
with SessionLocal() as db:
    state = compiled_state(db, "alpha")
# Compiling reads the project column, as it always has, so legacy_alpha is not among them.
alpha_types = {"customer", "order"} | {f"bulk_{index:02d}" for index in range(0, 40, 3)}
check(first.json()["counts"]["object_types"] == len(alpha_types), "every alpha type is compiled", first.json()["counts"])
check(first.json()["counts"]["links"] == 3 and first.json()["counts"]["actions"] == 3, "alpha's links and actions",
      first.json()["counts"])
again = compile_("alpha")
with SessionLocal() as db:
    check(compiled_state(db, "alpha") == state, "compiling again changes no definition and duplicates none")
check(again.json()["checksum"] == first.json()["checksum"] and again.json()["counts"] == first.json()["counts"],
      "the same checksum and counts", again.json())

for selected, links, actions in ((["order"], 1, 2), (["customer", "bulk_03"], 3, 2), (["bulk_06"], 1, 1)):
    response = compile_("alpha", selected)
    check(response.status_code == 200, f"compiling {selected}", response.text[:300])
    counts = response.json()["counts"]
    check(counts["object_types"] == len(selected) and counts["links"] == links and counts["actions"] == actions,
          f"{selected}: only the named types and what touches them", counts)
    check(response.json()["checksum"] == first.json()["checksum"],
          f"{selected}: the project's checksum is unchanged, so no row was made twice", response.json())
    with SessionLocal() as db:
        check(compiled_state(db, "alpha") == state, f"{selected}: no definition added, archived or duplicated")

for missing in (["beta_secret"], ["nope", "order"]):
    response = compile_("alpha", missing)
    check(response.status_code == 404 and response.json()["detail"]["object_type_ids"]
          == sorted(set(missing) - {"order"}), f"{missing}: another project's type or none at all is not found",
          response.text[:300])

with SessionLocal() as db:
    customer = db.get(models.ObjectType, "customer")
    customer.properties = {"name": {"type": "string"}, "email": {"type": "string", "indexed": True}}
    db.commit()
response = compile_("alpha", ["customer"])
with SessionLocal() as db:
    after = compiled_state(db, "alpha")
statuses = {row[0]: row[1] for row in after[0]}
age = runtime._stable_id("alpha", "customer", "age")
email = runtime._stable_id("alpha", "customer", "email")
check(statuses.get(age) == "ARCHIVED" and statuses.get(email) == "ACTIVE", "a narrowed compile archives and adds",
      statuses)
check(len(after[2]) == len(state[2]) + 1, "the new indexed property gets its one index definition", after[2])
check(compile_("alpha").json()["counts"]["properties"] == first.json()["counts"]["properties"],
      "a full compile afterwards counts the same live properties")
with SessionLocal() as db:
    check(compiled_state(db, "alpha")[1:] == after[1:], "and finds every row the narrowed one made")

with SessionLocal() as db, Loaded(models.ObjectType, models.LinkType, models.ActionType) as loaded:
    runtime.materialize_semantic_definitions(db, project_id="alpha", actor="t")
    db.rollback()
check(all(row[2] == "alpha" for row in loaded.rows), "compiling alpha reads alpha's definitions alone", loaded.rows)


# --- 3. the job sweeps --------------------------------------------------------------------------
def job(db, job_id, status, now, **execution):
    db.add(platform_runtime.PlatformJob(
        id=job_id, project_id="alpha", job_type="x", status=status, actor="a",
        payload={"__execution": execution} if execution else {}, result={}, attempt=1, progress=5,
        created_at=now, updated_at=now, started_at=now if status == "RUNNING" else None))


def lease(db, job_id, now, expires):
    db.add(platform_runtime.PlatformJobLease(id=f"lease_{job_id}", job_id=job_id, worker_id="w", token=f"t_{job_id}",
                                             claimed_at=now, heartbeat_at=now, expires_at=expires))


with SessionLocal() as db:
    now = platform_runtime._now()
    healthy = {f"run_{index:03d}" for index in range(0, 23, 4)}
    for index in range(23):
        job_id = f"run_{index:03d}"
        job(db, job_id, "RUNNING", now, timeout_seconds=900, max_attempts=3)
        if job_id in healthy:
            lease(db, job_id, now, now + 600)
        elif index % 3 == 0:
            lease(db, job_id, now, now - 1)  # expired; the rest have none
    job(db, "dep_ok", "SUCCEEDED", now)
    for index in range(17):
        job(db, f"blk_{index:03d}", "BLOCKED", now, depends_on=["dep_ok"] if index % 2 else ["gone"])
    db.commit()

platform_runtime.JOB_SWEEP_BATCH = 5
platform_runtime._sweep_after.clear()
reaped = 0
released = {"released": 0, "failed": 0}
calls = 0
with SessionLocal() as db:
    reads = []
    original_window = platform_runtime._sweep_window

    def watched(db_, status):
        rows = original_window(db_, status)
        reads.append((status, len(rows)))
        return rows

    platform_runtime._sweep_window = watched
    try:
        while calls < 20:
            calls += 1
            reaped += platform_runtime._reap_stale_jobs(db)
            changes = platform_runtime._release_blocked_jobs(db)
            released = {key: released[key] + changes[key] for key in released}
            db.commit()
            left_stale = db.query(platform_runtime.PlatformJob).filter(
                platform_runtime.PlatformJob.status == "RUNNING",
                platform_runtime.PlatformJob.id.notin_(sorted(healthy))).count()
            left_blocked = db.query(platform_runtime.PlatformJob).filter(
                platform_runtime.PlatformJob.status == "BLOCKED").count()
            if not left_stale and not left_blocked:
                break
    finally:
        platform_runtime._sweep_window = original_window
check(all(count <= 5 for _status, count in reads), "no sweep reads more than its batch", reads)
check(reaped == 23 - len(healthy), "every stale job is reaped over successive calls", reaped)
check(released == {"released": 8, "failed": 9}, "every blocked job is released or failed over successive calls", released)
check(calls <= -(-23 // 5) + 1, "within ceil(jobs / batch) calls, and one more to wrap", calls)
with SessionLocal() as db:
    still = {row.id for row in db.query(platform_runtime.PlatformJob).filter(
        platform_runtime.PlatformJob.status == "RUNNING")}
check(still == healthy, "a job with a live lease is left running", still)

# At or under the batch a call sweeps everything, as before: one call reaps all.
with SessionLocal() as db:
    now = platform_runtime._now()
    for index in range(4):
        job(db, f"late_{index}", "RUNNING", now, timeout_seconds=900, max_attempts=1)
    db.commit()
    platform_runtime.JOB_SWEEP_BATCH = 500
    check(platform_runtime._reap_stale_jobs(db) == 4, "under the batch one call reaps every stale job")
    db.commit()


# --- 4. policy rules ----------------------------------------------------------------------------
with SessionLocal() as db:
    platform_core._ensure_tables(db)
    values = {"principal": [None, "", "alice", "bob"], "action": [None, "read", "write"],
              "resource_kind": [None, "object_type"], "resource_id": [None, "order"],
              "object_type_id": [None, "", "customer"], "purpose": [None, "audit"]}
    effects = ["ALLOW", "DENY", "MASK", "REQUIRE_APPROVAL", "ROW_FILTER"]

    def effect(number, combination):
        """DENY only for bob and approval only on customer, so the requests reach every decision."""
        chosen = effects[number % 5]
        if chosen == "DENY" and combination[0] != "bob":
            return "ALLOW"
        if combination[4] == "customer" and number % 2 == 0:
            return "REQUIRE_APPROVAL"
        if chosen == "REQUIRE_APPROVAL":
            return "MASK"
        return chosen

    for number, combination in enumerate(itertools.product(*values.values())):
        db.add(platform_core.PolicyRule(
            id=f"rule_{number:04d}", display_name="r", description="", effect=effect(number, combination),
            condition={"field": "context.level", "op": "gte", "value": number % 4} if number % 7 == 0 else {},
            mask_properties=["ssn"] if number % 5 == 2 else [], row_filter={"region": "n"} if number % 5 == 4 else {},
            approval={}, break_glass_allowed=number % 11 == 0, priority=number % 17, active=number % 13 != 0,
            created_at=1, updated_at=1, **dict(zip(values, combination))))
    db.commit()
    every_active = db.query(platform_core.PolicyRule).filter(platform_core.PolicyRule.active == True).all()  # noqa: E712
    decisions = set()
    for principal, action, resource_id, object_type_id, purpose, level in itertools.product(
            ["alice", "bob", ""], ["read", "write"], [None, "order"], [None, "customer"], [None, "audit"], [0, 3]):
        request = platform_core.PolicyEvaluateRequest(
            principal=principal, action=action, resource_kind="object_type", resource_id=resource_id,
            object_type_id=object_type_id, purpose=purpose, context={"level": level},
            break_glass_reason="incident" if level else None)
        candidates = platform_core._candidate_policy_rules(db, request)
        expected = platform_core._evaluate_policy_rules(every_active, request)
        got = platform_core._evaluate_policy_rules(candidates, request)
        check(got == expected, f"{request.model_dump()}: the same decision from the candidate rules", (got, expected))
        check(len(candidates) <= len(every_active), "never more rules than were active")
        decisions.add(got["decision"])
check(len(decisions) >= 3, "the cases reach several decisions", decisions)
response = client.post("/policies/evaluate", json={"principal": "bob", "action": "read", "resource_kind": "object_type",
                                                   "object_type_id": "customer", "context": {"level": 3}})
check(response.status_code == 200, "POST /policies/evaluate answers", response.text[:300])

print(f"Write path bounds (R18) verified: {passed} checks passed.")
