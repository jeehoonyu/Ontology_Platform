"""Workshop, Slate, Carbon and Fusion read an object type once per request, not once per use.

`Session.get` answers from the identity map only while something holds the object, and the
helpers these runtimes use looked a type up, read one attribute and let it go. So each
variable, query, widget, formula and -- in Workshop's object_property path -- each object read
the same `object_types` row again: 26 times in one `POST /apps/workshop/{id}/resolve` in the
24 December census (K10). `session_pins.get` keeps the row for the rest of the request.

Each route runs twice over the same data: once with `session_pins.get` swapped for the plain
`db.get` it replaced, once as shipped. The responses must be identical, the old path must
repeat the read once per use (so this test would see a regression), the new one may read the
row at most twice (once, and once more after a commit expires it), and every other statement
must run as it did. Reads that are one per variable or query by design stay one per variable.

Run from the repository root:  python oms/test_app_object_type_reads_bounds.py
"""
import os
import sys
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'app_object_type_reads.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi.testclient import TestClient  # noqa: E402
from app import session_pins  # noqa: E402
from app.database import engine  # noqa: E402
from app.main import app  # noqa: E402
from request_cost import counting, normalize  # noqa: E402

client = TestClient(app)
USES = 24
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


def ok(response, label, expect=200):
    check(response.status_code == expect, label, f"{response.status_code} {response.text[:300]}")
    return response.json()


def type_reads(statements):
    return sum(1 for statement in statements if "FROM object_types" in normalize(statement))


_shipped_get = session_pins.get


def _plain_get(db, model, ident, *, remember_missing=False):
    return None if ident is None else db.get(model, ident)


def measured(method, path, body=None, *, old):
    session_pins.get = _plain_get if old else _shipped_get
    try:
        with counting(engine) as statements:
            response = client.request(method, path, json=body)
    finally:
        session_pins.get = _shipped_get
    return ok(response, f"{method} {path} ({'old' if old else 'new'})"), list(statements)


def compare(method, path, body=None, *, new_bound=2):
    old_body, old_statements = measured(method, path, body, old=True)
    new_body, new_statements = measured(method, path, body, old=False)
    check(new_body == old_body, f"{path}: same response with the type pinned", (old_body, new_body))
    check(type_reads(old_statements) >= USES // 2, f"{path}: the old path reads the type once per use",
          type_reads(old_statements))
    check(type_reads(new_statements) <= new_bound, f"{path}: the type is read at most {new_bound} times",
          type_reads(new_statements))
    others_old = [normalize(s) for s in old_statements if "FROM object_types" not in normalize(s)]
    others_new = [normalize(s) for s in new_statements if "FROM object_types" not in normalize(s)]
    check(sorted(others_new) == sorted(others_old), f"{path}: every other statement runs as before",
          (len(others_old), len(others_new)))
    return type_reads(old_statements), type_reads(new_statements)


# ---------------- ontology ----------------
ok(client.post("/object-types", json={"id": "deal", "display_name": "Deal", "description": "",
                                       "properties": {"stage": {"type": "string"}, "value": {"type": "number"},
                                                      "owner": {"type": "string"}}}), "deal type")
for index in range(40):
    ok(client.post("/objects", json={"id": f"d{index:02d}", "object_type_id": "deal",
                                     "properties": {"stage": "won" if index % 3 else "open", "value": index * 10,
                                                    "owner": f"u{index % 4}"}}), f"deal {index}")

# ---------------- Workshop: many variables over one type ----------------
variables = {"selected": {"definition_type": "state", "key": "selected", "default": "d01"}}
widgets = []
for index in range(USES):
    kind = index % 3
    name = f"v{index:02d}"
    if kind == 0:
        variables[name] = {"definition_type": "object_set", "object_type_id": "deal", "filters": {"owner": f"u{index % 4}"}}
        widgets.append({"type": "object_table", "title": name, "variable": name})
    elif kind == 1:
        variables[name] = {"definition_type": "object_set_aggregation", "object_type_id": "deal", "op": "sum",
                           "field": "value", "filters": {"stage": "won"}}
        widgets.append({"type": "metric", "title": name, "variable": name})
    else:
        variables[name] = {"definition_type": "object_property", "object_id_var": "selected", "property": "owner"}
variables["headline"] = {"definition_type": "variable_transformation", "op": "concat", "inputs": ["v01", "v02"],
                         "separator": " / "}
ok(client.post("/apps/workshop", json={"id": "board", "display_name": "Board", "variables": variables,
                                       "widgets": widgets}), "workshop module")

results = {}
results["POST /apps/workshop/{module_id}/resolve"] = compare(
    "POST", "/apps/workshop/board/resolve", {"state": {"selected": "d05"}})
results["POST /apps/workshop/{module_id}/render-live"] = compare(
    "POST", "/apps/workshop/board/render-live", {"state": {}})
results["POST /apps/workshop/{module_id}/event"] = compare(
    "POST", "/apps/workshop/board/event",
    {"state": {}, "events": [{"type": "set_variable", "target": "selected", "value": "d07"},
                             {"type": "navigate", "page": "detail"}]})

# ---------------- Slate: many queries over one type ----------------
queries = {}
slate_widgets = {}
for index in range(USES):
    name = f"q{index:02d}"
    if index % 2:
        queries[name] = {"type": "object_set", "object_type_id": "deal", "filters": {"owner": f"u{index % 4}"}}
        slate_widgets[f"w{index:02d}"] = {"type": "object_table", "title": name, "query": name}
    else:
        queries[name] = {"type": "object_aggregation", "object_type_id": "deal", "op": "sum", "field": "value",
                         "filters": {"stage": "won"}}
        slate_widgets[f"w{index:02d}"] = {"type": "metric", "title": name, "query": name}
ok(client.post("/apps/slate", json={"id": "deals_app", "display_name": "Deals", "queries": queries,
                                    "functions": {"n": {"op": "aggregate", "source": "q01", "agg": "count"}},
                                    "widgets": slate_widgets}), "slate app")
results["POST /apps/slate/{app_id}/resolve"] = compare("POST", "/apps/slate/deals_app/resolve", {"state": {}})
results["POST /apps/slate/{app_id}/render"] = compare("POST", "/apps/slate/deals_app/render", {"state": {}})
results["POST /apps/slate/{app_id}/event"] = compare(
    "POST", "/apps/slate/deals_app/event",
    {"state": {}, "events": [{"type": "set_variable", "target": "focus", "value": "d03"}]})

# ---------------- Carbon: opens both, and navigates between them ----------------
ok(client.post("/apps/carbon", json={"id": "hub", "display_name": "Hub", "module_ids": ["board", "deals_app"],
                                     "navigation": {"home": "board", "sections": [{"title": "Apps",
                                                                                   "items": ["board", "deals_app"]}]}}),
   "carbon workspace")
results["POST /apps/carbon/{workspace_id}/open/{module_id}"] = compare(
    "POST", "/apps/carbon/hub/open/board", {"state": {}})
compare("POST", "/apps/carbon/hub/open/deals_app", {"state": {}})
results["POST /apps/carbon/{workspace_id}/navigate"] = compare(
    "POST", "/apps/carbon/hub/navigate",
    {"from_module_id": "board", "to_module_id": "deals_app", "state": {"selected": "d09"},
     "output_bindings": [{"source_output": "v00", "target_input": "rows"},
                         {"source_output": "headline", "target_input": "title"}]})

# ---------------- Fusion: many formulas over one type ----------------
cells = {}
for index in range(USES):
    cells[f"A{index + 1}"] = "=COUNT(deal)" if index % 2 else "=SUM(deal.value)"
ok(client.post("/analytics/fusion", json={"id": "deals_sheet", "display_name": "Deals sheet", "object_type_id": "deal",
                                          "cells": cells}), "fusion workbook")
results["POST /analytics/fusion/{workbook_id}/evaluate"] = compare("POST", "/analytics/fusion/deals_sheet/evaluate")
fusion = ok(client.post("/analytics/fusion/deals_sheet/evaluate"), "fusion evaluate")["results"]
check(fusion["A2"] == 40 and fusion["A1"] == sum(index * 10 for index in range(40)), "fusion values", fusion)

# ---------------- a pinned row is still the session's row ----------------
from app import models  # noqa: E402
from app.database import SessionLocal  # noqa: E402

with SessionLocal() as db:
    first = session_pins.get(db, models.ObjectType, "deal")
    with counting(engine) as again:
        second = session_pins.get(db, models.ObjectType, "deal")
    check(first is second and not again, "a second lookup is answered from the session", len(again))
    check(session_pins.get(db, models.ObjectType, "missing") is None, "a missing row reads as None")
    check(session_pins.get(db, models.ObjectType, "later", remember_missing=True) is None, "absent before it is added")
    with counting(engine) as remembered:
        check(session_pins.get(db, models.ObjectType, "later", remember_missing=True) is None, "absence is remembered")
    check(not remembered, "a remembered absence is not read again", len(remembered))
    db.add(models.ObjectType(id="later", project_id="default", display_name="later", description="",
                             properties={}, created_at=0, updated_at=0))
    db.flush()
    check(session_pins.get(db, models.ObjectType, "later", remember_missing=True) is not None,
          "a row added later in the session is found despite a remembered absence")
    check(session_pins.get(db, models.ObjectType, "later") is not None, "and by a plain pinned lookup")
    db.rollback()

for route, (old, new) in results.items():
    print(f"  {route}: object type read {old} -> {new} times")
print(f"App object type reads verified: {passed} checks passed.")
