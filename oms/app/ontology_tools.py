"""The ontology tools a language model may call: one layer for agents, Logic and MCP (A1, A2).

Five tools, each with a JSON Schema for its arguments, each executed as the *caller*: the
principal's project permissions, the projects the call is confined to, and the caller's property
mask. A model only chooses arguments; it never chooses whose rights a tool runs under, so an
argument written by a prompt injection (another project's type id, a masked field in a filter)
reads as not found or is refused, exactly as the same request from the caller would be.

  search_objects   objects of one type, equality filters, at most 50; or, without a type,
                   the object types and action types the caller can use
  get_object       one object by id
  aggregate        count, sum, avg, min or max over a type, optionally grouped
  run_function     an ontology function (`/ontology-functions`), read-only; needs `execute`, as the route does
  propose_action   stages an approval request (`/approvals`) for a person to decide; it
                   never applies an action

Results are compact JSON that name object, function and approval ids, so an answer can cite
them. `execute` never raises for a tool's own failure: it returns `{"error": ...}` with
`is_error`, so a model can read the refusal and an MCP client gets `isError`.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from fastapi import HTTPException
from sqlalchemy.orm import Session

from . import models, models_action, property_masking, runtime, semantic_scope, session_pins, tenancy
from .production_auth import Principal

SEARCH_LIMIT_MAX = 50
SEARCH_LIMIT_DEFAULT = 10
GROUPS_MAX = 100
DISCOVERY_MAX = 100
VALUE_OPS = frozenset({"sum", "avg", "min", "max"})
AGG_OPS = ("count", "sum", "avg", "min", "max")

_FILTERS_SCHEMA = {
    "type": "object",
    "description": "Equality filters: property name to the value it must equal.",
    "additionalProperties": {"type": ["string", "number", "integer", "boolean", "null"]},
}

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "search_objects",
        "description": ("Find objects of one object type with equality filters (at most 50 returned, with the total "
                        "count). Call it without object_type_id to list the object types, their properties and the "
                        "action types you can use."),
        "input_schema": {
            "type": "object",
            "properties": {
                "object_type_id": {"type": "string", "description": "The object type to search. Omit to list types."},
                "filters": _FILTERS_SCHEMA,
                "limit": {"type": "integer", "minimum": 1, "maximum": SEARCH_LIMIT_MAX, "default": SEARCH_LIMIT_DEFAULT},
                "project_id": {"type": "string", "description": "Confine the search to one project."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_object",
        "description": "Read one object by its id: its type, project and properties.",
        "input_schema": {
            "type": "object",
            "properties": {
                "object_id": {"type": "string"},
                "object_type_id": {"type": "string", "description": "Optional; the read fails if the object is of another type."},
            },
            "required": ["object_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "aggregate",
        "description": ("Count objects of a type, or compute sum, avg, min or max of a numeric property, optionally "
                        "with equality filters and grouped by one property (at most 100 groups)."),
        "input_schema": {
            "type": "object",
            "properties": {
                "object_type_id": {"type": "string"},
                "op": {"type": "string", "enum": list(AGG_OPS), "default": "count"},
                "field": {"type": "string", "description": "The numeric property; required unless op is count."},
                "filters": _FILTERS_SCHEMA,
                "group_by": {"type": "string"},
            },
            "required": ["object_type_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_function",
        "description": "Run an ontology function (a saved query or aggregate over an object type) and return its output.",
        "input_schema": {
            "type": "object",
            "properties": {"function_id": {"type": "string"}},
            "required": ["function_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "propose_action",
        "description": ("Propose an ontology action with parameters. It is NOT applied: it becomes a pending approval "
                        "request that a person approves or rejects. Returns the approval request id."),
        "input_schema": {
            "type": "object",
            "properties": {
                "action_type_id": {"type": "string"},
                "parameters": {"type": "object", "description": "The action's parameters by name."},
                "reason": {"type": "string", "maxLength": 1000, "description": "Why the action is proposed."},
            },
            "required": ["action_type_id"],
            "additionalProperties": False,
        },
    },
]
TOOL_NAMES = frozenset(tool["name"] for tool in TOOL_DEFINITIONS)
READ_TOOLS = frozenset(TOOL_NAMES - {"propose_action"})


def openai_tools(names: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """The tools in OpenAI's `tools` shape, all of them or the ones named."""
    wanted = set(names) if names is not None else set(TOOL_NAMES)
    return [{"type": "function", "function": {"name": tool["name"], "description": tool["description"],
                                              "parameters": tool["input_schema"]}}
            for tool in TOOL_DEFINITIONS if tool["name"] in wanted]


def mcp_tools() -> List[Dict[str, Any]]:
    """The tools in MCP's `tools/list` shape."""
    return [{"name": tool["name"], "description": tool["description"], "inputSchema": tool["input_schema"]}
            for tool in TOOL_DEFINITIONS]


class ToolRefused(Exception):
    def __init__(self, status: int, message: str, **extra: Any):
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


@dataclass
class ToolContext:
    """Who a tool call runs as and where it may reach.

    `projects` is the set of projects the call is confined to (None: every project the principal
    reaches). `object_types` and `action_types`, when set, narrow further, as an agent's own
    configuration does. `origin` names what made the call, for the audit trail and approvals.
    """
    db: Session
    principal: Principal
    mask: property_masking.PropertyMask
    projects: Optional[Set[str]] = None
    object_types: Optional[Set[str]] = None
    action_types: Optional[Set[str]] = None
    origin: str = "tool"
    allowed_tools: Optional[Set[str]] = None
    _checked: Dict[tuple, bool] = field(default_factory=dict)

    @property
    def actor(self) -> str:
        return semantic_scope.principal_id(self.principal)

    def check(self, project_id: Optional[str], permission: str) -> str:
        """The project, after checking the call may reach it with `permission`. Another project
        reads as not found, so a refusal does not confirm that an id exists elsewhere."""
        project = str(project_id or "default")
        if self.projects is not None and project not in self.projects:
            raise ToolRefused(404, "not found")
        key = (project, permission)
        if key not in self._checked:
            try:
                semantic_scope.assert_project(self.db, self.principal, project, permission)
            except HTTPException as exc:
                if permission == "view":
                    raise ToolRefused(404, "not found") from exc
                raise ToolRefused(403, f"Project permission '{permission}' is required", project_id=project) from exc
            self._checked[key] = True
        return project


def _refuse_masked(ctx: ToolContext, object_type_id: str, uses: Dict[str, Any]) -> None:
    found = ctx.mask.masked_uses(object_type_id, uses)
    if found:
        fields = sorted({name for names in found.values() for name in names})
        raise ToolRefused(403, f"Masked properties cannot be used for {', '.join(sorted(found))} "
                               f"without {property_masking.SENSITIVE_PERMISSION}", fields=fields)


def _object_type(ctx: ToolContext, object_type_id: Any) -> tuple:
    if not isinstance(object_type_id, str) or not object_type_id:
        raise ToolRefused(422, "object_type_id is required")
    if ctx.object_types is not None and object_type_id not in ctx.object_types:
        raise ToolRefused(404, f"object type '{object_type_id}' not found")
    row = session_pins.get(ctx.db, models.ObjectType, object_type_id)
    if row is None:
        raise ToolRefused(404, f"object type '{object_type_id}' not found")
    try:
        project = ctx.check(semantic_scope.object_type_project(row), "view")
    except ToolRefused as exc:
        raise ToolRefused(exc.status, f"object type '{object_type_id}' not found" if exc.status == 404 else exc.message)
    return row, project


def _filters(value: Any) -> Dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict) or any(isinstance(item, (dict, list)) for item in value.values()):
        raise ToolRefused(422, "filters must be an object of property names to plain values")
    return {str(key): item for key, item in value.items()}


def _limit(value: Any) -> int:
    if value is None:
        return SEARCH_LIMIT_DEFAULT
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise ToolRefused(422, "limit must be a whole number")
    return max(1, min(int(value), SEARCH_LIMIT_MAX))


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _fold(op: str, values: List[float], count: int) -> Any:
    if op == "count":
        return count
    if not values:
        return None
    if op == "sum":
        return round(sum(values), 6)
    if op == "avg":
        return round(sum(values) / len(values), 6)
    return min(values) if op == "min" else max(values)


# ---------------------------------------------------------------------------
# The tools
# ---------------------------------------------------------------------------
def _discover(ctx: ToolContext, project_filter: Optional[str]) -> Dict[str, Any]:
    projects = ctx.projects
    if project_filter:
        ctx.check(project_filter, "view")
        projects = {project_filter}
    elif projects is None:
        projects = tenancy.accessible_project_ids(ctx.db, semantic_scope.effective_principal(ctx.principal), "view")
    types_query = ctx.db.query(models.ObjectType)
    actions_query = ctx.db.query(models.ActionType)
    if projects is not None:
        types_query = types_query.filter(models.ObjectType.project_id.in_(sorted(projects) or ["__none__"]))
        actions_query = actions_query.filter(models.ActionType.project_id.in_(sorted(projects) or ["__none__"]))
    if ctx.object_types is not None:
        types_query = types_query.filter(models.ObjectType.id.in_(sorted(ctx.object_types) or ["__none__"]))
    if ctx.action_types is not None:
        actions_query = actions_query.filter(models.ActionType.id.in_(sorted(ctx.action_types) or ["__none__"]))
    object_types = []
    for row in types_query.order_by(models.ObjectType.id).limit(DISCOVERY_MAX).all():
        owner = semantic_scope.object_type_project(row)
        if projects is not None and owner not in projects:
            continue
        props = [name for name in (row.properties or {}) if not str(name).startswith("__")]
        object_types.append({"id": row.id, "display_name": row.display_name, "project_id": owner,
                             "properties": props[:60],
                             "masked_properties": sorted(ctx.mask.fields(row.id))})
    action_types = [{"id": row.id, "display_name": row.display_name, "project_id": row.project_id,
                     "parameters": sorted((row.parameters or {}).keys())}
                    for row in actions_query.order_by(models.ActionType.id).limit(DISCOVERY_MAX).all()]
    return {"object_types": object_types, "action_types": action_types}


def _search_objects(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    if not args.get("object_type_id"):
        return _discover(ctx, args.get("project_id"))
    object_type, project = _object_type(ctx, args.get("object_type_id"))
    if args.get("project_id") and str(args["project_id"]) != project:
        raise ToolRefused(404, f"object type '{object_type.id}' not found")
    filters = _filters(args.get("filters"))
    _refuse_masked(ctx, object_type.id, {"filter": property_masking.filter_fields(filters)})
    rows, total = runtime._logic_object_rows(ctx.db, object_type.id, filters, limit=_limit(args.get("limit")),
                                             project_id=semantic_scope.instance_projects(object_type, project))
    return {"object_type_id": object_type.id, "project_id": project, "count": total, "returned": len(rows),
            "rows": [{"id": row.id, "properties": ctx.mask.properties(object_type.id, row.properties or {})}
                     for row in rows]}


def _get_object(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    object_id = args.get("object_id")
    if not isinstance(object_id, str) or not object_id:
        raise ToolRefused(422, "object_id is required")
    obj = ctx.db.get(models.ObjectInstance, object_id)
    if obj is None:
        raise ToolRefused(404, f"object '{object_id}' not found")
    project = obj.project_id
    try:
        ctx.check(project, "view")
    except ToolRefused:
        raise ToolRefused(404, f"object '{object_id}' not found")
    if ctx.object_types is not None and obj.object_type_id not in ctx.object_types:
        raise ToolRefused(404, f"object '{object_id}' not found")
    object_type = session_pins.get(ctx.db, models.ObjectType, obj.object_type_id)
    if object_type is None or object_type.project_id != obj.project_id:
        raise ToolRefused(409, "object has an invalid cross-project type reference")
    if args.get("object_type_id") and args["object_type_id"] != obj.object_type_id:
        raise ToolRefused(404, f"object '{object_id}' not found")
    return {"id": obj.id, "object_type_id": obj.object_type_id, "project_id": project,
            "properties": ctx.mask.properties(obj.object_type_id, obj.properties or {}),
            "updated_at": obj.updated_at}


def _aggregate(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    object_type, project = _object_type(ctx, args.get("object_type_id"))
    op = str(args.get("op") or "count").lower()
    if op not in AGG_OPS:
        raise ToolRefused(422, f"op must be one of {', '.join(AGG_OPS)}")
    field_name = args.get("field")
    if op in VALUE_OPS and not field_name:
        raise ToolRefused(422, f"op '{op}' needs a field")
    group_by = args.get("group_by")
    filters = _filters(args.get("filters"))
    # A group key is the value itself, and a sum, mean or bound reads it; a count does not.
    _refuse_masked(ctx, object_type.id, {
        "filter": property_masking.filter_fields(filters),
        "group_by": [group_by] if group_by else [],
        "aggregate": [field_name] if op in VALUE_OPS else [],
    })
    instance_projects = semantic_scope.instance_projects(object_type, project)
    if not group_by and op == "count":
        _, total = runtime._logic_object_rows(ctx.db, object_type.id, filters, limit=0, project_id=instance_projects)
        return {"object_type_id": object_type.id, "project_id": project, "op": op, "value": total, "count": total}
    groups: Dict[str, Dict[str, Any]] = {}
    count = 0
    values: List[float] = []
    for row in runtime._logic_object_stream(ctx.db, object_type.id, filters, project_id=instance_projects):
        props = row.properties or {}
        count += 1
        number = props.get(field_name) if field_name else None
        if group_by:
            key = str(props.get(group_by))
            group = groups.get(key)
            if group is None:
                if len(groups) >= GROUPS_MAX:
                    continue
                group = groups[key] = {"count": 0, "values": []}
            group["count"] += 1
            if _number(number):
                group["values"].append(number)
        elif _number(number):
            values.append(number)
    result: Dict[str, Any] = {"object_type_id": object_type.id, "project_id": project, "op": op,
                              "field": field_name, "count": count}
    if group_by:
        result["group_by"] = group_by
        result["groups"] = [{"group": key, "count": group["count"], "value": _fold(op, group["values"], group["count"])}
                            for key, group in sorted(groups.items())]
        result["groups_truncated"] = len(groups) >= GROUPS_MAX
    else:
        result["value"] = _fold(op, values, count)
    return result


def _run_function(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from . import ontology_functions

    function_id = args.get("function_id")
    if not isinstance(function_id, str) or not function_id:
        raise ToolRefused(422, "function_id is required")
    fn = ctx.db.get(ontology_functions.OntologyFunction, function_id)
    if fn is None:
        raise ToolRefused(404, f"function '{function_id}' not found")
    # Running a function needs `execute`, as `POST /ontology-functions/{id}/run` does: a view-only
    # MCP token reads objects, it does not run functions (F1, PLAN_EVALS_ROUND_2026-12-28). A bound
    # function's project is checked first, so another project's function still reads as not found.
    def needs_execute(project: Optional[str]) -> None:
        if project is not None:
            ctx.check(project, "execute")
        if not semantic_scope.effective_principal(ctx.principal).allows("execute"):
            raise ToolRefused(403, "Permission 'execute' is required to run a function")
    expression = fn.expression or {}
    op = str(expression.get("op", "count")).lower()
    base = {"function_id": fn.id, "display_name": fn.display_name, "kind": fn.kind, "object_type_id": fn.object_type_id}
    if not fn.object_type_id:
        # An unbound function is shared and reads no objects (as `/ontology-functions/{id}/run`).
        needs_execute(None)
        return {**base, "output": 0 if fn.kind != "query" and op == "count" else None, "rows_considered": 0}
    try:
        object_type, project = _object_type(ctx, fn.object_type_id)
    except ToolRefused as exc:
        raise ToolRefused(exc.status, f"function '{function_id}' not found" if exc.status == 404 else exc.message)
    needs_execute(project)
    instance_projects = semantic_scope.instance_projects(object_type, project)
    if fn.kind == "query":
        rows, total = runtime._logic_object_rows(ctx.db, object_type.id, {}, limit=SEARCH_LIMIT_MAX,
                                                 project_id=instance_projects)
        return {**base, "rows_considered": total, "returned": len(rows),
                "rows": [{"id": row.id, "properties": ctx.mask.properties(object_type.id, row.properties or {})}
                         for row in rows]}
    if op not in AGG_OPS:
        raise ToolRefused(422, f"function '{function_id}' has an unsupported op '{op}'")
    field_name = expression.get("field")
    if op in VALUE_OPS:
        _refuse_masked(ctx, object_type.id, {"aggregate": [field_name]})
        values: List[float] = []
        count = 0
        for row in runtime._logic_object_stream(ctx.db, object_type.id, {}, project_id=instance_projects):
            count += 1
            raw = (row.properties or {}).get(field_name)
            try:
                if raw is not None and not isinstance(raw, bool):
                    values.append(float(raw))
            except (TypeError, ValueError):
                pass
        return {**base, "op": op, "field": field_name, "output": _fold(op, values, count), "rows_considered": count}
    _, total = runtime._logic_object_rows(ctx.db, object_type.id, {}, limit=0, project_id=instance_projects)
    return {**base, "op": op, "output": total, "rows_considered": total}


def _propose_action(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    action_type_id = args.get("action_type_id")
    if not isinstance(action_type_id, str) or not action_type_id:
        raise ToolRefused(422, "action_type_id is required")
    if ctx.action_types is not None and action_type_id not in ctx.action_types:
        raise ToolRefused(404, f"action type '{action_type_id}' not found")
    action = ctx.db.get(models.ActionType, action_type_id)
    if action is None:
        raise ToolRefused(404, f"action type '{action_type_id}' not found")
    try:
        ctx.check(action.project_id, "view")
    except ToolRefused:
        raise ToolRefused(404, f"action type '{action_type_id}' not found")
    project = ctx.check(action.project_id, "edit")
    parameters = args.get("parameters") or {}
    if not isinstance(parameters, dict):
        raise ToolRefused(422, "parameters must be an object")
    errors = runtime.validate_action_parameters(action, parameters)
    if errors:
        raise ToolRefused(422, "The proposed parameters are not valid", validation_errors=errors)
    try:
        # A masked value read through a tool must not come back as a proposal's `***`.
        runtime._refuse_masked_parameters(ctx.mask, action.id, parameters)
    except HTTPException as exc:
        raise ToolRefused(403, "A proposed parameter holds a masked value", detail=exc.detail) from exc
    reason = str(args.get("reason") or "")[:1000]
    approval_id = uuid.uuid4().hex
    now = int(time.time())
    ctx.db.add(models_action.ApprovalRequest(
        id=approval_id, project_id=project, action_type_id=action.id, requester=ctx.actor,
        parameters=parameters, status=models_action.ApprovalStatus.PENDING.value,
        reason=(f"Proposed by {ctx.origin}" + (f": {reason}" if reason else ""))[:1200], created_at=now,
    ))
    runtime.create_audit_log(ctx.db, actor=ctx.actor, event_type="aip.tool.action_proposed",
                             subject_type="approval_request", subject_id=approval_id,
                             payload={"project_id": project, "action_type_id": action.id, "origin": ctx.origin})
    from . import ops_control

    ops_control.record_ops_event(
        ctx.db, source="aip_tool", event_type="aip.tool.action_proposed", severity="high",
        title=f"{ctx.origin} proposed {action.id}", subject_type="approval_request", subject_id=approval_id,
        payload={"project_id": project, "action_type_id": action.id, "origin": ctx.origin},
    )
    ctx.db.flush()
    return {"approval_request_id": approval_id, "status": models_action.ApprovalStatus.PENDING.value,
            "action_type_id": action.id, "display_name": action.display_name, "project_id": project,
            "parameters": parameters, "executed": False,
            "requires_approval": True,
            "next_step": "A person approves or rejects it at POST /approvals/{id}/decision; approval does not run it."}


_DISPATCH: Dict[str, Callable[[ToolContext, Dict[str, Any]], Dict[str, Any]]] = {
    "search_objects": _search_objects,
    "get_object": _get_object,
    "aggregate": _aggregate,
    "run_function": _run_function,
    "propose_action": _propose_action,
}


def citations(name: str, result: Dict[str, Any]) -> List[Dict[str, str]]:
    """The ids a result names, for an answer to cite."""
    if not isinstance(result, dict) or result.get("error"):
        return []
    found: List[Dict[str, str]] = []
    if name in {"search_objects", "run_function"}:
        found += [{"type": "ontology_object", "id": str(row["id"])}
                  for row in (result.get("rows") or [])[:20] if isinstance(row, dict) and row.get("id")]
    if name == "search_objects" and result.get("object_type_id"):
        found.append({"type": "object_type", "id": str(result["object_type_id"])})
    if name == "get_object" and result.get("id"):
        found.append({"type": "ontology_object", "id": str(result["id"])})
    if name == "aggregate" and result.get("object_type_id"):
        found.append({"type": "object_type", "id": str(result["object_type_id"])})
    if name == "run_function" and result.get("function_id"):
        found.append({"type": "ontology_function", "id": str(result["function_id"])})
    if name == "propose_action" and result.get("approval_request_id"):
        found.append({"type": "approval_request", "id": str(result["approval_request_id"])})
        found.append({"type": "action_type", "id": str(result.get("action_type_id"))})
    return found


def execute(ctx: ToolContext, name: str, arguments: Any) -> Dict[str, Any]:
    """Run one tool as `ctx` says. Returns `{"result", "citations", "is_error"}` and never raises
    for the tool's own refusal; an unknown tool name is a refusal too."""
    if name not in TOOL_NAMES or (ctx.allowed_tools is not None and name not in ctx.allowed_tools):
        return {"result": {"error": f"unknown tool '{name}'", "status": 404}, "citations": [], "is_error": True}
    if not isinstance(arguments, dict):
        return {"result": {"error": "arguments must be a JSON object", "status": 422}, "citations": [], "is_error": True}
    try:
        result = _DISPATCH[name](ctx, arguments)
    except ToolRefused as exc:
        return {"result": {"error": exc.message, "status": exc.status, **exc.extra}, "citations": [], "is_error": True}
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, (str, dict, list)) else str(exc.detail)
        return {"result": {"error": detail, "status": exc.status_code}, "citations": [], "is_error": True}
    return {"result": result, "citations": citations(name, result), "is_error": False}


def compact(result: Any, max_bytes: int) -> str:
    """A result as JSON of at most `max_bytes`: rows are dropped from the end before anything is
    cut, so what remains still parses and still names its ids."""
    text = json.dumps(result, default=str, separators=(",", ":"), sort_keys=True)
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    if isinstance(result, dict):
        for key in ("rows", "groups", "object_types", "action_types"):
            items = result.get(key)
            if isinstance(items, list) and items:
                trimmed = dict(result)
                keep = len(items)
                while keep > 0:
                    keep //= 2
                    trimmed[key] = items[:keep]
                    trimmed["truncated"] = True
                    text = json.dumps(trimmed, default=str, separators=(",", ":"), sort_keys=True)
                    if len(text.encode("utf-8")) <= max_bytes:
                        return text
    preview = text.encode("utf-8")[: max(0, max_bytes - 64)].decode("utf-8", "ignore")
    return json.dumps({"truncated": True, "partial": preview}, separators=(",", ":"))
