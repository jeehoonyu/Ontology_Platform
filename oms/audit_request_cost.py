"""Ratchet: no route may run one statement shape over and over.

`/health/ready` issued 275 catalog round-trips per call and was found by
accident, because it is the one endpoint an unrelated gate happens to be defined
on. `_ensure_migration_records` ran one `SELECT` per migration on four routes.
`maintenance_summary` counted six object types with six statements, and the
route that called it called it twice. None of those were visible in the source;
all of them were obvious the moment anyone counted statements.

**What is gated and what is only reported.** The gate is the *repeated shape*:
one statement executed many times in a single request is the N+1 signature, and
it is what none of the fixed defects could have hidden from. Totals are reported
and never gated, because a large total is often correct -- `/project/export`
issues 139 queries and 138 of them are distinct, one per exported collection,
which is what exporting everything costs. Gating totals would fail that endpoint
forever and teach everyone to route around this file.

That is the rule this project has now learned three times: gate the thing
ordinary work does not do, report the thing it does.

**Writes are measured too** (R13 of GOAL_REPAIR_2026-08-23). The ratchet was
built after `POST /pipeline-builder/workers/run-next` repeated one `INSERT` a
thousand times, and it selected `GET` routes only, so it had never seen that
route. Two kinds of `POST` are measured now, after every `GET`, so the writes
cannot change what the reads cost:

  - *Walked:* every collection `POST` the same selection admits, called with the
    smallest body its own OpenAPI schema accepts (each required field filled
    with a placeholder of its type). Only a 2xx answer is recorded: a refused
    request measures validation, not the write. Keys are `POST /path`.
  - *Scenarios:* a route whose cost lives behind a body no schema can invent --
    `run-next` with no queued job answers in a few statements and proves
    nothing. Each scenario builds its own data and is measured at two sizes.
    The repeat ceiling applies to it as to any route, and it also fails if its
    statement count follows the rows, which is the defect that created this file.

  python oms/audit_request_cost.py                  # check against the baseline
  python oms/audit_request_cost.py --write-baseline # re-record it deliberately

The baseline is `docs/request-cost-baseline.json`. Rewriting it is a commit with
an author and a diff, which is the point: a number that moves silently is not a
ratchet.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE = REPO_ROOT / "docs" / "request-cost-baseline.json"

# No route may execute one statement shape more than this many times. Chosen
# from the measured surface after the loops were removed: the worst remaining is
# 4, so 6 leaves room for an honest change and still catches a ×13 or a ×32 the
# day it lands. This is the ratchet -- the count of routes above it must stay 0.
REPEAT_CEILING = 6

# Routes that reach outside the process block on their own timeouts, and
# streaming routes never return a body at all. Neither says anything about
# database cost. `/events/stream` stalled the first census at route 52 of 154.
OUTBOUND = ("connector", "webhook", "model", "gateway", "egress", "kafka", "s3",
            "minio", "sftp", "plugin", "oidc", "sso", "login", "metrics", "auth")
STREAMING = ("stream", "sse", "watch", "follow", "tail", "subscribe")


def measure_surface() -> Dict[str, Dict[str, Any]]:
    """Boot the app on a scratch database and cost every collection route.

    A temporary SQLite file, never the caller's DATABASE_URL: an audit that
    measures whatever database happens to be configured measures the machine it
    runs on rather than the code it is checking.
    """
    scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(scratch.name, 'request-cost.db').as_posix()}"
    os.environ["AUTH_MODE"] = "local"
    os.environ["APP_ENV"] = "test"
    sys.path.insert(0, str(REPO_ROOT / "oms"))

    from fastapi.routing import APIRoute
    from fastapi.testclient import TestClient

    from app.database import engine
    from app.main import app
    from request_cost import counting, summarize

    client = TestClient(app)
    # The first call creates the runtime schema and populates one-off records.
    # Measuring it would record setup as the cost of serving.
    client.get("/health/live")
    client.get("/health/ready")

    paths = sorted({
        route.path for route in app.routes
        if isinstance(route, APIRoute) and "GET" in route.methods and "{" not in route.path
        and 1 <= route.path.strip("/").count("/") + 1 <= 2
        and not any(word in route.path.lower() for word in OUTBOUND + STREAMING)
    })

    measured: Dict[str, Dict[str, Any]] = {}
    for path in paths:
        try:
            client.get(path)  # warm, so first-call setup is not charged here
            with counting(engine) as collected:
                response = client.get(path)
        except Exception:
            continue
        if response.status_code >= 500:
            continue
        summary = summarize(collected)
        measured[path] = {
            "queries": summary["queries"],
            "distinct_shapes": summary["distinct_shapes"],
            "worst_repeat": summary["worst_repeat"],
        }
    # Writes after every read, so nothing they create is charged to a GET.
    measured.update(_measure_posts(client, app, engine, counting, summarize))
    for key, scenario in SCENARIOS.items():
        try:
            row = scenario(client, engine, counting, summarize)
        except Exception as exc:  # a scenario that cannot run is reported, not skipped silently
            row = {"queries": 0, "distinct_shapes": 0, "worst_repeat": 0,
                   "error": f"{type(exc).__name__}: {exc}"[:200]}
        measured[key] = row
    scratch.cleanup()
    return measured


def _example(schema: Dict[str, Any], components: Dict[str, Any], depth: int = 0) -> Any:
    """The smallest value a JSON schema accepts: required fields only, placeholders."""
    seen = 0
    while "$ref" in schema and seen < 20:
        schema = components.get(schema["$ref"].rsplit("/", 1)[-1], {})
        seen += 1
    if depth > 6:
        return None
    if "enum" in schema:
        return schema["enum"][0]
    if "default" in schema:
        return schema["default"]
    options = schema.get("anyOf") or schema.get("oneOf")
    if options:
        concrete = [option for option in options if option.get("type") != "null"]
        return _example(concrete[0], components, depth + 1) if concrete else None
    if schema.get("allOf"):
        return _example(schema["allOf"][0], components, depth + 1)
    kind = schema.get("type")
    if kind == "string":
        return "request-cost-probe"
    if kind == "integer":
        return 1
    if kind == "number":
        return 1.0
    if kind == "boolean":
        return False
    if kind == "array":
        return []
    if kind == "object" or "properties" in schema:
        required = set(schema.get("required") or [])
        return {name: _example(value, components, depth + 1)
                for name, value in (schema.get("properties") or {}).items() if name in required}
    return None


def _post_paths(app: Any) -> List[str]:
    from fastapi.routing import APIRoute

    return sorted({
        route.path for route in app.routes
        if isinstance(route, APIRoute) and "POST" in route.methods and "{" not in route.path
        and 1 <= route.path.strip("/").count("/") + 1 <= 2
        and not any(word in route.path.lower() for word in OUTBOUND + STREAMING)
        and f"POST {route.path}" not in SCENARIOS
    })


def _measure_posts(client: Any, app: Any, engine: Any, counting: Any,
                   summarize: Any) -> Dict[str, Dict[str, Any]]:
    spec = app.openapi()
    components = (spec.get("components") or {}).get("schemas") or {}
    measured: Dict[str, Dict[str, Any]] = {}
    for path in _post_paths(app):
        operation = ((spec.get("paths") or {}).get(path) or {}).get("post") or {}
        schema = (((operation.get("requestBody") or {}).get("content") or {})
                  .get("application/json") or {}).get("schema")
        body = _example(schema, components) if schema else {}
        try:
            client.post(path, json=body)  # warm, as for a GET
            with counting(engine) as collected:
                response = client.post(path, json=body)
        except Exception:
            continue
        if not 200 <= response.status_code < 300:
            continue
        summary = summarize(collected)
        measured[f"POST {path}"] = {
            "queries": summary["queries"],
            "distinct_shapes": summary["distinct_shapes"],
            "worst_repeat": summary["worst_repeat"],
        }
    return measured


# A scenario's statement count may grow by less than one statement per this many
# rows between its two sizes. One per row is the defect; a fixed cost is flat.
ROWS_PER_ALLOWED_STATEMENT = 10


def _pipeline_delivery_run_next(client: Any, engine: Any, counting: Any,
                                summarize: Any) -> Dict[str, Any]:
    """`POST /pipeline-builder/workers/run-next` delivering a dataset, at two sizes.

    The route that created this ratchet: one delivery of 1,000 rows issued 1,006
    outbox inserts in one request. Measured on its own queued delivery, because
    with an empty queue the route answers in a handful of statements.
    """
    points = []
    # Fresh ids each run: the measurement may be taken twice in one process, on
    # one database, and literals do not change a statement's shape.
    run = uuid.uuid4().hex[:8]
    for rows in SCENARIO_ROWS:
        tag = f"request_cost_delivery_{rows}_{run}"
        steps = (
            ("/data-assets", {"id": f"{tag}_in", "display_name": tag, "kind": "dataset",
                              "asset_schema": {},
                              "records": [{"id": f"r{index}", "value": index} for index in range(rows)]}),
            ("/pipeline-builder/graphs", {
                "id": tag, "display_name": tag,
                "nodes": [{"id": "input", "type": "input_dataset", "config": {"asset_id": f"{tag}_in"}},
                          {"id": "output", "type": "dataset_output", "config": {"asset_id": f"{tag}_out"}}],
                "edges": [{"source": "input", "target": "output"}]}),
            (f"/pipeline-builder/graphs/{tag}/deliver/async", {
                "output_asset_id": f"{tag}_out", "primary_key": "id", "idempotency_key": tag}),
        )
        for path, body in steps:
            response = client.post(path, json=body)
            if response.status_code >= 300:
                raise RuntimeError(f"scenario setup {path} answered {response.status_code}")
        with counting(engine) as collected:
            response = client.post("/pipeline-builder/workers/run-next",
                                   json={"worker_id": "request-cost-audit"})
        job = (response.json() or {}).get("job") or {}
        if response.status_code != 200 or job.get("status") != "SUCCEEDED":
            raise RuntimeError(f"the delivery did not run: {response.status_code} {job.get('status')}")
        points.append((rows, summarize(collected)))
    (small_rows, small), (large_rows, large) = points[0], points[-1]
    return {
        "queries": large["queries"],
        "distinct_shapes": large["distinct_shapes"],
        "worst_repeat": max(small["worst_repeat"], large["worst_repeat"]),
        "scale": {"rows": [small_rows, large_rows],
                  "queries": [small["queries"], large["queries"]]},
    }


SCENARIO_ROWS = (25, 250)
SCENARIOS = {
    "POST /pipeline-builder/workers/run-next": _pipeline_delivery_run_next,
}


def follows_data(row: Dict[str, Any]) -> bool:
    """Whether a scenario's statement count grew with its rows."""
    scale = row.get("scale") or {}
    rows, queries = scale.get("rows") or [], scale.get("queries") or []
    if len(rows) != 2 or len(queries) != 2 or rows[1] <= rows[0]:
        return False
    return (queries[1] - queries[0]) * ROWS_PER_ALLOWED_STATEMENT >= rows[1] - rows[0]


def load_baseline() -> Dict[str, Dict[str, int]]:
    if not BASELINE.exists():
        return {}
    try:
        payload = json.loads(BASELINE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    routes = payload.get("routes")
    return routes if isinstance(routes, dict) else {}


def compare(measured: Dict[str, Dict[str, Any]],
            baseline: Dict[str, Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    """Return (failures, notes). Only the repeated shape can fail."""
    failures = [
        f"{path} runs one statement shape {row['worst_repeat']} times "
        f"(ceiling {REPEAT_CEILING})"
        for path, row in sorted(measured.items())
        if row["worst_repeat"] > REPEAT_CEILING
    ]
    for path, row in sorted(measured.items()):
        if row.get("error"):
            failures.append(f"{path} could not be measured: {row['error']}")
        elif follows_data(row):
            scale = row["scale"]
            failures.append(
                f"{path} follows the data: {scale['queries'][0]} statements at "
                f"{scale['rows'][0]} rows, {scale['queries'][1]} at {scale['rows'][1]}")

    notes: List[str] = []
    for path, row in sorted(measured.items()):
        recorded = baseline.get(path)
        if recorded is None:
            notes.append(f"new route {path}: {row['queries']} queries, "
                         f"worst repeat {row['worst_repeat']}")
            continue
        delta = row["queries"] - recorded.get("queries", 0)
        if delta:
            notes.append(f"{path}: {recorded.get('queries')} -> {row['queries']} queries "
                         f"({delta:+d})")
        # Shape drift with no query drift is a real signal and used to be
        # invisible here. Pushing a project filter into 26 child collections
        # rewrote their SQL without changing how many statements ran, so
        # `/project/readiness` went from 160 distinct shapes to 163 and this
        # reported nothing. The baseline records the field; it should say when
        # it moves.
        shapes = row["distinct_shapes"] - recorded.get("distinct_shapes", 0)
        if shapes and not delta:
            notes.append(f"{path}: same {row['queries']} queries, "
                         f"{recorded.get('distinct_shapes')} -> {row['distinct_shapes']} "
                         f"distinct shapes ({shapes:+d})")
    for path in sorted(set(baseline) - set(measured)):
        notes.append(f"route no longer measured: {path}")
    return failures, notes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-baseline", action="store_true",
                        help="Re-record docs/request-cost-baseline.json from this run")
    args = parser.parse_args()

    measured = measure_surface()
    if not measured:
        print("No route was measurable; the audit cannot pass by measuring nothing.")
        return 1

    broken = [f"{path}: {row['error']}" for path, row in measured.items() if row.get("error")]
    if args.write_baseline and broken:
        print("Not recording: a scenario could not be measured.\n  " + "\n  ".join(broken))
        return 1
    if args.write_baseline:
        BASELINE.write_text(json.dumps(
            {"note": "Per-request database round-trips. Written by "
                     "oms/audit_request_cost.py --write-baseline.",
             "repeat_ceiling": REPEAT_CEILING,
             "routes": measured}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        worst = max(row["worst_repeat"] for row in measured.values())
        posts = sum(1 for key in measured if key.startswith("POST "))
        print(f"Recorded {len(measured)} routes ({posts} POST); worst repeated shape is {worst}.")
        return 0

    baseline = load_baseline()
    failures, notes = compare(measured, baseline)

    posts = sum(1 for key in measured if key.startswith("POST "))
    ranked = sorted(measured.items(), key=lambda item: -item[1]["queries"])
    print(f"Request cost over {len(measured)} collection routes, {posts} of them POST "
          f"(ceiling: one shape at most {REPEAT_CEILING} times)\n")
    print("  most expensive:")
    for path, row in ranked[:8]:
        print(f"    {row['queries']:5d} queries, {row['distinct_shapes']:4d} shapes, "
              f"worst repeat {row['worst_repeat']:3d}  {path}")

    if notes:
        print(f"\n  drift, reported and not gated ({len(notes)}):")
        for note in notes[:20]:
            print(f"    {note}")
        if len(notes) > 20:
            print(f"    ... and {len(notes) - 20} more")

    if failures:
        print(f"\nRATCHET BROKEN: {len(failures)} route(s) above the repeat ceiling:")
        for failure in failures:
            print(f"  {failure}")
        return 1
    worst = max(row["worst_repeat"] for row in measured.values())
    print(f"\nNo route repeats a statement shape more than {worst} times "
          f"(ceiling {REPEAT_CEILING}).")
    return 0


if __name__ == "__main__":
    from enforcement_runs import recording

    raise SystemExit(recording("audit_request_cost", main))
