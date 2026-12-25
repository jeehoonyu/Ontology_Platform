"""
Slate reactive runtime (deep-fidelity pass 6, Applications).

Slate is query-centric: **queries** fetch data, **functions** transform it, **widgets**
bind to query/function results, and **events** trigger queries/functions/actions. This
module adds that runtime over the existing `slate_apps` table (additive; existing
/apps/slate endpoints untouched).

Note: Foundry Slate supports custom JavaScript functions. To stay deterministic and
local, this implements a safe **function DSL** (filter/pluck/aggregate/format/concat/
arithmetic) rather than executing arbitrary JS — consistent with the platform's
"deterministic local approximation" design.
"""
import uuid
from typing import Optional, List, Any, Dict, Iterable

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field

from .database import get_db
from . import models, models_action, production_auth, property_masking, runtime, apps, semantic_scope, session_pins, templating

router = APIRouter(tags=["slate_runtime"])


def _get_app(db: Session, app_id: str, principal: production_auth.Principal, permission: str = "view"):
    # The app's project decides who may run it; its queries are then scoped by the runner.
    return apps.slate_app_for(db, principal, app_id, permission)


def _aggregate(rows: Iterable[Dict[str, Any]], agg: str, field: Optional[str]) -> Any:
    # One pass, so a stream of rows works as well as a list.
    count, nums = 0, []
    for r in rows:
        count += 1
        value = r.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            nums.append(value)
    if agg == "count":
        return count
    if agg == "sum":
        return sum(nums)
    if agg == "avg":
        return (sum(nums) / len(nums)) if nums else 0
    if agg == "min":
        return min(nums) if nums else None
    if agg == "max":
        return max(nums) if nums else None
    return count


def _rows(result: Any) -> List[Dict[str, Any]]:
    if isinstance(result, dict) and "objects" in result:
        return [o.get("properties", {}) for o in result["objects"]]
    if isinstance(result, list):
        return result
    return []


# ---------------------------------------------------------------------------
# Query resolution
# ---------------------------------------------------------------------------
def _readable_type(db: Session, principal: Any, type_id: Any) -> Optional[models.ObjectType]:
    """The object type a query names, if the caller may view its project; otherwise None.

    A Slate app belongs to no project, so its live queries are scoped by who runs them: a
    query over a type in a project the caller cannot view reads as a missing type, and rows
    are read only from that type's own project.
    """
    if not isinstance(type_id, str) or not type_id:
        return None
    object_type = session_pins.get(db, models.ObjectType, type_id)
    if object_type is None:
        return None
    readable = semantic_scope.visible_projects(db, principal)
    if readable is not None and semantic_scope.object_type_project(object_type) not in readable:
        return None
    return object_type


def _query_mask(db: Session, principal: Any, object_type: models.ObjectType) -> property_masking.PropertyMask:
    return property_masking.for_principal(db, principal, project_ids=[semantic_scope.object_type_project(object_type)],
                                          object_type_ids=[object_type.id])


def _masked_fields(mask: property_masking.PropertyMask, type_id: str, op: str, field: Any, filters: Any) -> List[str]:
    """Masked properties a query would compute over: its filters, and its field unless it only counts."""
    uses: Dict[str, Any] = {"filter": property_masking.filter_fields(filters or {})}
    if op != "count" and field:
        uses["aggregate"] = [field]
    found = mask.masked_uses(type_id, uses)
    return sorted({name for names in found.values() for name in names})


def _resolve_query(db: Session, spec: Dict[str, Any], state: Dict[str, Any], principal: Any = None) -> Any:
    qtype = spec.get("type", "static")
    if qtype == "static":
        return spec.get("value")
    if qtype == "state":
        return state.get(spec.get("key"), spec.get("default"))
    if qtype in ("object_set", "object_aggregation"):
        type_id = spec.get("object_type_id")
        filters = spec.get("filters", {})
        object_type = _readable_type(db, principal, type_id)
        if object_type is None:
            if qtype == "object_aggregation":
                return None
            return {"object_type_id": type_id, "count": 0, "objects": []}
        project = semantic_scope.object_type_project(object_type)
        rows_in = semantic_scope.instance_projects(object_type, project)
        mask = _query_mask(db, principal, object_type)
        if qtype == "object_set":
            hidden = _masked_fields(mask, type_id, "count", None, filters)
            if hidden:
                return {"object_type_id": type_id, "count": None, "objects": [], "masked_fields": hidden}
            rows, count = runtime._logic_object_rows(db, type_id, filters, int(spec.get("limit", 1000)), project_id=rows_in)
            return {"object_type_id": type_id, "count": count,
                    "objects": [{"id": r.id, "properties": mask.properties(type_id, r.properties)} for r in rows]}
        op = spec.get("op", "count")
        if _masked_fields(mask, type_id, op, spec.get("field"), filters):
            return None
        if op not in ("sum", "avg", "min", "max"):
            # A count is the total the database already returns; no row needs fetching.
            return runtime._logic_object_rows(db, type_id, filters, limit=0, project_id=rows_in)[1]
        return _aggregate(((r.properties or {}) for r in runtime._logic_object_stream(db, type_id, filters, project_id=rows_in)),
                          op, spec.get("field"))
    if qtype == "http":  # no real network locally — return the declared mock deterministically
        return {"url": spec.get("url"), "status": "mocked", "response": spec.get("mock_response")}
    return spec.get("value")


def resolve_queries(db: Session, queries: Dict[str, Any], state: Dict[str, Any], principal: Any = None) -> Dict[str, Any]:
    return {name: _resolve_query(db, spec, state, principal) for name, spec in (queries or {}).items() if isinstance(spec, dict)}


# ---------------------------------------------------------------------------
# Function DSL
# ---------------------------------------------------------------------------
def _ref(ref: Any, ctx: Dict[str, Any]) -> Any:
    if isinstance(ref, dict) and "const" in ref:
        return ref["const"]
    if isinstance(ref, str) and ref in ctx:
        return ctx[ref]
    return ref


def _refs_of(spec: Dict[str, Any]) -> List[str]:
    op = spec.get("op")
    if op in ("filter", "pluck", "aggregate"):
        return [spec.get("source")]
    if op == "format":
        return list(spec.get("inputs", {}).values())
    if op in ("concat", "sum", "product", "difference"):
        return list(spec.get("inputs", []))
    return []


def _eval_function(spec: Dict[str, Any], ctx: Dict[str, Any]) -> Any:
    op = spec.get("op")
    if op == "filter":
        rows = _rows(ctx.get(spec.get("source")))
        return [r for r in rows if r.get(spec.get("field")) == spec.get("equals")]
    if op == "pluck":
        rows = _rows(ctx.get(spec.get("source")))
        return [r.get(spec.get("field")) for r in rows]
    if op == "aggregate":
        rows = _rows(ctx.get(spec.get("source")))
        return _aggregate(rows, spec.get("agg", "count"), spec.get("field"))
    if op == "format":
        inputs = {k: _ref(v, ctx) for k, v in spec.get("inputs", {}).items()}
        try:
            return templating.fill(spec.get("template", ""), inputs)
        except Exception:
            return spec.get("template", "")
    if op == "concat":
        return spec.get("separator", "").join("" if (v := _ref(r, ctx)) is None else str(v) for r in spec.get("inputs", []))
    if op in ("sum", "product", "difference"):
        vals = [_ref(r, ctx) for r in spec.get("inputs", [])]
        nums = [v for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if op == "sum":
            return sum(nums)
        if op == "product":
            out = 1
            for n in nums:
                out *= n
            return out
        return (nums[0] - sum(nums[1:])) if nums else 0
    return None


def resolve_functions(functions: Dict[str, Any], resolved_queries: Dict[str, Any], state: Dict[str, Any]) -> Dict[str, Any]:
    resolved: Dict[str, Any] = {}
    pending = {k: v for k, v in (functions or {}).items() if isinstance(v, dict)}
    fnames = set(pending.keys())
    for _ in range(8):
        if not pending:
            break
        progressed = False
        for name, spec in list(pending.items()):
            deps = [r for r in _refs_of(spec) if isinstance(r, str) and r in fnames]
            if any(d not in resolved for d in deps):
                continue
            ctx = {**state, **resolved_queries, **resolved}
            resolved[name] = _eval_function(spec, ctx)
            del pending[name]
            progressed = True
        if not progressed:
            break
    for name in pending:
        resolved[name] = None
    return resolved


# ---------------------------------------------------------------------------
# Widget rendering
# ---------------------------------------------------------------------------
def render_widgets(widgets: Dict[str, Any], resolved_queries: Dict[str, Any], resolved_functions: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    ctx = {**resolved_queries, **resolved_functions}
    for name, widget in (widgets or {}).items():
        wtype = widget.get("type")
        rendered: Dict[str, Any] = {"name": name, "type": wtype, "title": widget.get("title")}
        bound = ctx.get(widget.get("query")) if widget.get("query") else ctx.get(widget.get("function"))
        if wtype in ("object_table", "table", "object_list"):
            rows = _rows(bound)
            rendered["row_count"] = bound.get("count", len(rows)) if isinstance(bound, dict) else len(rows)
            rendered["sample"] = rows[:5]
        else:
            rendered["value"] = bound
        out.append(rendered)
    return out


# ---------------------------------------------------------------------------
# Schemas + endpoints
# ---------------------------------------------------------------------------
class StateRequest(BaseModel):
    state: Dict[str, Any] = Field(default_factory=dict)


class EventRequest(BaseModel):
    state: Dict[str, Any] = Field(default_factory=dict)
    events: List[Dict[str, Any]] = Field(default_factory=list)


def _resolve_all(db: Session, app_, state: Dict[str, Any], principal: Any = None):
    rq = resolve_queries(db, app_.queries or {}, state, principal)
    rf = resolve_functions(app_.functions or {}, rq, state)
    return rq, rf


def build_dependency_graph(
    queries: Dict[str, Any],
    functions: Dict[str, Any],
    widgets: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Expose the query/function/widget DAG used by the Slate resolver.

    Nodes: one per query (typed by its query type), one per function (typed by its
    op), one per widget. Edges: a function depends on the queries/functions it
    references (`_refs_of`); a widget depends on the query or function it binds.
    Reports a topological order over query+function nodes and flags cycles.
    """
    queries = queries or {}
    functions = functions or {}
    widgets = widgets or {}
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []

    for name, spec in queries.items():
        qtype = spec.get("type", "static") if isinstance(spec, dict) else "static"
        nodes.append({"id": name, "kind": "query", "query_type": qtype})

    fn_names = set(functions.keys())
    query_names = set(queries.keys())
    resolvable = query_names | fn_names
    for name, spec in functions.items():
        op = spec.get("op") if isinstance(spec, dict) else None
        nodes.append({"id": name, "kind": "function", "op": op})
        refs = _refs_of(spec) if isinstance(spec, dict) else []
        for ref in refs:
            if isinstance(ref, str) and ref in resolvable:
                edges.append({"from": ref, "to": name, "kind": "function_dependency"})

    for name, widget in widgets.items():
        if not isinstance(widget, dict):
            continue
        nodes.append({"id": f"widget:{name}", "kind": "widget", "widget_type": widget.get("type")})
        bound = widget.get("query") or widget.get("function")
        if bound:
            kind = "widget_query_binding" if widget.get("query") else "widget_function_binding"
            edges.append({"from": bound, "to": f"widget:{name}", "kind": kind})

    # Topological sort over query + function nodes (queries have no in-edges).
    indeg = {n: 0 for n in resolvable}
    adj: Dict[str, List[str]] = {n: [] for n in resolvable}
    for e in edges:
        if e["kind"] == "function_dependency" and e["from"] in resolvable and e["to"] in resolvable:
            indeg[e["to"]] += 1
            adj[e["from"]].append(e["to"])
    queue = sorted([n for n, d in indeg.items() if d == 0])
    order: List[str] = []
    while queue:
        n = queue.pop(0)
        order.append(n)
        for m in adj[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                queue.append(m)
        queue.sort()
    cyclic = sorted([n for n in resolvable if n not in order])
    return {
        "nodes": nodes,
        "edges": edges,
        "topological_order": order,
        "has_cycle": bool(cyclic),
        "cyclic_nodes": cyclic,
    }


@router.get("/apps/slate/{app_id}/dependencies")
def slate_dependencies(app_id: str, db: Session = Depends(get_db),
                       principal: production_auth.Principal = Depends(production_auth.current_principal)):
    app_ = _get_app(db, app_id, principal)
    graph = build_dependency_graph(app_.queries or {}, app_.functions or {}, app_.widgets or {})
    return {"app_id": app_id, **graph}


@router.post("/apps/slate/{app_id}/resolve")
def resolve_app(app_id: str, body: StateRequest, db: Session = Depends(get_db),
                principal: production_auth.Principal = Depends(production_auth.current_principal)):
    app_ = _get_app(db, app_id, principal)
    rq, rf = _resolve_all(db, app_, body.state, principal)
    return {"app_id": app_id, "queries": rq, "functions": rf}


@router.post("/apps/slate/{app_id}/run-query/{query_name}")
def run_query(app_id: str, query_name: str, body: StateRequest, db: Session = Depends(get_db),
              principal: production_auth.Principal = Depends(production_auth.current_principal)):
    app_ = _get_app(db, app_id, principal)
    spec = (app_.queries or {}).get(query_name)
    if not spec:
        raise HTTPException(status_code=404, detail=f"Query '{query_name}' not found")
    return {"app_id": app_id, "query": query_name, "result": _resolve_query(db, spec, body.state, principal)}


@router.post("/apps/slate/{app_id}/render")
def render_app(app_id: str, body: StateRequest, db: Session = Depends(get_db),
               principal: production_auth.Principal = Depends(production_auth.current_principal)):
    app_ = _get_app(db, app_id, principal)
    rq, rf = _resolve_all(db, app_, body.state, principal)
    return {"app_id": app_id, "widgets": render_widgets(app_.widgets or {}, rq, rf)}


@router.post("/apps/slate/{app_id}/event")
def fire_events(app_id: str, body: EventRequest, db: Session = Depends(get_db),
                principal: production_auth.Principal = Depends(
                    production_auth.require_permission("execute"))):
    app_ = _get_app(db, app_id, principal, "execute")
    state = dict(body.state)
    effects: List[Dict[str, Any]] = []
    for event in body.events:
        etype = event.get("type")
        if etype == "set_variable":
            state[event["target"]] = event.get("value")
            effects.append({"type": etype, "status": "applied"})
        elif etype == "run_query":
            spec = (app_.queries or {}).get(event.get("query"))
            state[event.get("target", event.get("query"))] = _resolve_query(db, spec, state, principal) if spec else None
            effects.append({"type": etype, "status": "applied" if spec else "error"})
        elif etype == "call_function":
            rq, rf = _resolve_all(db, app_, state, principal)
            ctx = {**state, **rq, **rf}
            spec = (app_.functions or {}).get(event.get("function"))
            state[event.get("target", event.get("function"))] = _eval_function(spec, ctx) if spec else None
            effects.append({"type": etype, "status": "applied" if spec else "error"})
        elif etype == "apply_action":
            # Three things this did not do, all of which its sibling
            # workshop_runtime._apply_event has always done. It loaded any
            # ActionType by id, so a caller could drive another project's action;
            # it mutated immediately, skipping the approval gate that
            # POST /actions/execute enforces for the identical call; and it wrote
            # actor="slate", so the trail never named who asked. T5 of
            # GOAL_TENANCY_2026-08-27.
            try:
                action = semantic_scope.owned_row(
                    db, principal, models.ActionType, str(event.get("action_type_id") or ""),
                    "execute", "ActionType")
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                action = None
            if not action:
                effects.append({"type": etype, "status": "error", "detail": "action not found"})
            else:
                params = {k: (state.get(v[1:]) if isinstance(v, str) and v.startswith("$") else v)
                          for k, v in (event.get("parameters") or {}).items()}
                rules = action.rules or {}
                requires_approval = bool(
                    rules.get("requires_approval")
                    or rules.get("approval_required")
                    or str(rules.get("risk_level", "")).lower() in {"high", "critical"}
                )
                if requires_approval:
                    approval_id = str(uuid.uuid4())
                    db.add(models_action.ApprovalRequest(
                        id=approval_id,
                        project_id=action.project_id,
                        action_type_id=action.id,
                        requester=principal.id,
                        parameters=params,
                        status=models_action.ApprovalStatus.PENDING.value,
                    ))
                    effects.append({
                        "type": etype, "status": "pending_approval",
                        "action_type_id": action.id, "approval_request_id": approval_id,
                        "mutated_object_ids": [],
                    })
                else:
                    mutated = runtime.apply_action_mutations(
                        db, action_type=action, parameters=params, actor=principal.id)
                    effects.append({"type": etype, "status": "applied",
                                    "action_type_id": action.id, "mutated_object_ids": mutated})
        else:
            effects.append({"type": etype, "status": "ignored"})
    db.commit()
    rq, rf = _resolve_all(db, app_, state, principal)
    return {"app_id": app_id, "state": state, "effects": effects, "queries": rq, "functions": rf}
