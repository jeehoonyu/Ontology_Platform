"""The ontology tools a language model may call: one layer for agents, Logic and MCP (A1, A2).

Seven tools, each with a JSON Schema for its arguments, each executed as the *caller*: the
principal's project permissions, the projects the call is confined to, and the caller's property
mask. A model only chooses arguments; it never chooses whose rights a tool runs under, so an
argument written by a prompt injection (another project's type id, a masked field in a filter)
reads as not found or is refused, exactly as the same request from the caller would be.

  search_objects   objects of one type, filtered by equality, ranges (lt, lte, gt, gte), ne,
                   case-insensitive contains and in (`ontology_tool_filters`), at most 50; or,
                   without a type, the object types and action types the caller can use
  get_object       one object by id
  search_around    from up to 50 objects of one type, the objects a link type joins them to,
                   either direction, with the same filters (N5 of PLAN_EVALS_ROUND_2026-12-28)
  semantic_search  objects of one type ranked by meaning against a query, with the project's
                   embedding model; needs `execute`, as `GET /search?mode=semantic` does
  aggregate        count, sum, avg, min or max over a type, optionally grouped
  run_function     an ontology function (`/ontology-functions`), read-only; needs `execute`, as the route does
  propose_action   stages an approval request (`/approvals`) for a person to decide; it
                   never applies an action. In an eval run's sandbox (`EvalSandbox`) it only
                   records the proposal and returns a sandbox id

Results are compact JSON that name object, function and approval ids, so an answer can cite
them. `execute` never raises for a tool's own failure: it returns `{"error": ...}` with
`is_error`, so a model can read the refusal and an MCP client gets `isError`.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from fastapi import HTTPException
from sqlalchemy.orm import Session

from . import (models, models_action, ontology_tool_filters, property_masking, runtime, semantic_scope, session_pins,
               tenancy)
from .production_auth import Principal

SEARCH_LIMIT_MAX = 50
SEARCH_LIMIT_DEFAULT = 10
GROUPS_MAX = 100
DISCOVERY_MAX = 100
VALUE_OPS = frozenset({"sum", "avg", "min", "max"})
AGG_OPS = ("count", "sum", "avg", "min", "max")

# Rows a filter other than plain equality reads before it stops (`scan_truncated` says so).
SCAN_MAX = 20_000
# A small model asks get_object for a name ("Foxtrot") as if it were an id (E1 of
# PLAN_EVALS_ROUND_2026-12-28); the refusal says how to find an object by a property.
NOT_FOUND_HINT = ("object_id is an object's id, as search_objects returns it. To find an object by a property, "
                  'call search_objects with filters such as {"name": {"contains": "..."}}.')
SEEDS_MAX = 50          # search_around: objects it starts from
LINKS_MAX = 2_000       # search_around: links it follows before it stops (`links_truncated`)
LINKED_FROM_MAX = 5     # search_around: start ids named on each linked object
SEMANTIC_QUERY_CHARS_MAX = 2000

_FILTERS_SCHEMA = ontology_tool_filters.FILTERS_SCHEMA

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "search_objects",
        "description": ("Find objects of one object type with filters: equality, ne, lt, lte, gt, gte, contains "
                        "(case-insensitive) and in (at most 50 returned, with the total count). Call it without "
                        "object_type_id to list the object types, their properties, the link types between them and "
                        "the action types you can use."),
        "input_schema": {
            "type": "object",
            "properties": {
                "object_type_id": {"type": "string", "description": "The object type to search. Omit to list types."},
                "filters": _FILTERS_SCHEMA,
                "limit": {"type": "integer", "minimum": 1, "maximum": SEARCH_LIMIT_MAX, "default": SEARCH_LIMIT_DEFAULT},
                "order_by": {"type": "string", "description": ("A property to sort by, highest first when it starts "
                                                               "with '-': order_by '-revenue' with limit 1 finds the "
                                                               "object with the highest revenue.")},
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
        "name": "search_around",
        "description": ("From one or more objects of one type, follow a link type to the objects linked to them, "
                        "in either direction, optionally filtered like search_objects (at most 50 returned, with "
                        "the total count). Each result names the start objects it is linked from."),
        "input_schema": {
            "type": "object",
            "properties": {
                "object_type_id": {"type": "string", "description": "The type of the objects to start from."},
                "object_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": SEEDS_MAX,
                               "description": "The objects to start from."},
                "link_type_id": {"type": "string", "description": "The link type to follow."},
                "direction": {"type": "string", "enum": ["outgoing", "incoming", "both"],
                              "description": ("outgoing follows links whose source is a start object, incoming "
                                              "links whose target is. Omit it: it follows from the end the start "
                                              "type is on, and both ways for a link between a type and itself.")},
                "filters": {**_FILTERS_SCHEMA, "description": "Filters on the linked objects. " + _FILTERS_SCHEMA["description"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": SEARCH_LIMIT_MAX, "default": SEARCH_LIMIT_DEFAULT},
            },
            "required": ["object_type_id", "object_ids", "link_type_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "semantic_search",
        "description": ("Rank the objects of one object type by how closely they match a question or description, "
                        "using the project's embedding model. Returns ids, titles and scores, best first; read an "
                        "object with get_object. Use search_objects for exact values."),
        "input_schema": {
            "type": "object",
            "properties": {
                "object_type_id": {"type": "string"},
                "query": {"type": "string", "minLength": 1, "maxLength": SEMANTIC_QUERY_CHARS_MAX},
                "limit": {"type": "integer", "minimum": 1, "maximum": SEARCH_LIMIT_MAX, "default": SEARCH_LIMIT_DEFAULT},
            },
            "required": ["object_type_id", "query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "aggregate",
        "description": ("Count objects of a type, or compute sum, avg, min or max of a numeric property, optionally "
                        "filtered like search_objects and grouped by one property (at most 100 groups)."),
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
_FUNCTION_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
READ_TOOLS = frozenset(TOOL_NAMES - {"propose_action"})


def openai_tools(names: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """The tools in OpenAI's `tools` shape, all of them or the ones named."""
    wanted = set(names) if names is not None else set(TOOL_NAMES)
    return [{"type": "function", "function": {"name": tool["name"], "description": tool["description"],
                                              "parameters": tool["input_schema"]}}
            for tool in TOOL_DEFINITIONS if tool["name"] in wanted]


_JSON_TYPES = {"string": "string", "number": "number", "integer": "integer", "boolean": "boolean",
               "array": "array", "object": "object", "date": "string", "datetime": "string", "timestamp": "string"}


def action_tools(actions: Iterable[Any]) -> List[Dict[str, Any]]:
    """Each action type as a tool of its own, in OpenAI's `tools` shape, named by the action type's
    id; a call to it runs as `propose_action` of that type (`_action_called_by_name`), so it
    only ever proposes. An id that is not a valid function name or is a tool's name is left out."""
    tools: List[Dict[str, Any]] = []
    for action in sorted(actions, key=lambda row: row.id):
        if action.id in TOOL_NAMES or not _FUNCTION_NAME.match(action.id):
            continue
        properties: Dict[str, Any] = {}
        required: List[str] = []
        for key, spec in sorted((action.parameters or {}).items()):
            spec = spec if isinstance(spec, dict) else {}
            json_type = _JSON_TYPES.get(str(runtime._schema_type(spec) or "").lower())
            properties[str(key)] = {"type": json_type} if json_type else {}
            if spec.get("description"):
                properties[str(key)]["description"] = str(spec["description"])[:300]
            if runtime._schema_required(spec) or not isinstance(action.parameters.get(key), dict):
                required.append(str(key))
        if "reason" not in properties:
            properties["reason"] = {"type": "string", "maxLength": 1000, "description": "Why the action is proposed."}
        tools.append({"type": "function", "function": {
            "name": action.id,
            "description": (f"Propose the action '{action.display_name or action.id}'. It is NOT applied: it "
                            "becomes a pending approval request that a person approves or rejects."),
            "parameters": {"type": "object", "properties": properties, "required": required,
                           "additionalProperties": False}}})
    return tools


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
class EvalSandbox:
    """An eval run's sandbox (N3 of PLAN_EVALS_ROUND_2026-12-28): `propose_action` validates as
    usual, then records the proposal here and returns a sandbox id instead of opening an
    approval request. Nothing is written."""
    run_id: str
    proposals: List[Dict[str, Any]] = field(default_factory=list)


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
    sandbox: Optional[EvalSandbox] = None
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


def _readable_types(ctx: ToolContext) -> Dict[str, Any]:
    """The object types a call is confined to, for a refusal that lacks one (E1 of the file-data
    eval: a model that left object_type_id out gave up instead of naming one). Empty when the call
    is not confined, so a refusal never lists what the caller may not read."""
    if ctx.object_types is None:
        return {"hint": "call search_objects without object_type_id to list the object types"}
    return {"object_types": sorted(ctx.object_types)[:50]}


def _object_type(ctx: ToolContext, object_type_id: Any) -> tuple:
    if not isinstance(object_type_id, str) or not object_type_id:
        raise ToolRefused(422, "object_type_id is required", **_readable_types(ctx))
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


def _limit(value: Any) -> int:
    if value is None:
        return SEARCH_LIMIT_DEFAULT
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())  # "50": a small model's limit, written as text (E1)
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


def _predicates(ctx: ToolContext, object_type: Any, filters: Any) -> List[ontology_tool_filters.Predicate]:
    """`filters` checked against the caller's mask first (a masked property is refused before its
    type or values are looked at, so a refusal says nothing about them), then parsed against the
    type's declared property types."""
    from . import object_writes

    if filters is None:
        return []
    schema = object_writes.resolved_schema(ctx.db, object_type)
    try:
        # Rewritten into the documented shape first (E1), so the mask is checked on the
        # properties the filter really names.
        filters, _ = ontology_tool_filters.normalize(filters, schema)
    except ontology_tool_filters.FilterError as exc:
        raise ToolRefused(422, exc.message, **({"field": exc.field} if exc.field else {})) from exc
    if isinstance(filters, dict):
        _refuse_masked(ctx, object_type.id, {"filter": property_masking.filter_fields(filters)})
    try:
        return ontology_tool_filters.parse(filters, schema, runtime._schema_type)
    except ontology_tool_filters.FilterError as exc:
        raise ToolRefused(422, exc.message, **({"field": exc.field} if exc.field else {})) from exc


def _matching_rows(ctx: ToolContext, object_type: Any, project: str,
                   predicates: List[ontology_tool_filters.Predicate], limit: int) -> tuple:
    """`(rows, total, scan)`: plain equality goes to SQL as before; any other operator is checked
    on a stream of the rows equality leaves, which stops after SCAN_MAX rows."""
    equal, rest = ontology_tool_filters.equality_part(predicates)
    instance_projects = semantic_scope.instance_projects(object_type, project)
    if not rest:
        rows, total = runtime._logic_object_rows(ctx.db, object_type.id, equal, limit=limit,
                                                 project_id=instance_projects)
        return rows, total, None
    matched: List[Any] = []
    total = scanned = 0
    truncated = False
    stream = runtime._logic_object_stream(ctx.db, object_type.id, equal, project_id=instance_projects)
    try:
        for row in stream:
            if scanned >= SCAN_MAX:
                truncated = True
                break
            scanned += 1
            if ontology_tool_filters.matches(row.properties, rest):
                total += 1
                if len(matched) < limit:
                    matched.append(row)
    finally:
        stream.close()
    return matched, total, {"scanned": scanned, "scan_truncated": truncated}


def _order_by(ctx: ToolContext, object_type: Any, value: Any) -> Optional[tuple]:
    """`(property, descending)` for `order_by`, or None. Takes `"revenue"`, `"-revenue"` or
    `{"property": "revenue", "direction": "desc"}`. A masked property is refused like a masked
    filter: sorted rows would give its values' order away. Added for E1 of
    PLAN_EVALS_ROUND_2026-12-28: with no way to sort, no model could say which object has the
    highest value."""
    if value is None or value == "":
        return None
    if isinstance(value, dict):
        field = value.get("property") or value.get("field") or value.get("name")
        descending = str(value.get("direction") or "asc").lower() in {"desc", "descending"}
    elif isinstance(value, str):
        field, descending = (value[1:], True) if value.startswith("-") else (value, False)
        if " " in field.strip():  # "revenue desc"
            field, _, direction = field.strip().partition(" ")
            descending = descending or direction.strip().lower() in {"desc", "descending"}
    else:
        raise ToolRefused(422, "order_by must be a property name, '-' before it for highest first")
    if not isinstance(field, str) or not field.strip():
        raise ToolRefused(422, "order_by needs a property name")
    field = field.strip()
    from . import object_writes

    if field not in object_writes.resolved_schema(ctx.db, object_type):
        raise ToolRefused(422, f"order_by: '{object_type.id}' has no property '{field}'", field=field)
    _refuse_masked(ctx, object_type.id, {"order_by": [field]})
    return field, descending


def _sort_key(value: Any) -> tuple:
    """Numbers before strings, each in their own order; anything else (missing too) last."""
    if isinstance(value, bool):
        return (2, 0, "")
    if isinstance(value, (int, float)):
        return (0, value, "")
    if isinstance(value, str):
        return (1, 0, value)
    return (2, 0, "")


def _ordered_rows(ctx: ToolContext, object_type: Any, project: str, predicates: List[ontology_tool_filters.Predicate],
                  limit: int, field: str, descending: bool) -> tuple:
    """The first `limit` matching rows by `field`: every match is read (at most SCAN_MAX rows)
    and sorted here, missing values last whichever the direction."""
    equal, rest = ontology_tool_filters.equality_part(predicates)
    instance_projects = semantic_scope.instance_projects(object_type, project)
    present: List[Any] = []
    absent: List[Any] = []
    scanned = 0
    truncated = False
    stream = runtime._logic_object_stream(ctx.db, object_type.id, equal, project_id=instance_projects)
    try:
        for row in stream:
            if scanned >= SCAN_MAX:
                truncated = True
                break
            scanned += 1
            if rest and not ontology_tool_filters.matches(row.properties, rest):
                continue
            value = (row.properties or {}).get(field)
            (absent if _sort_key(value)[0] == 2 else present).append(row)
    finally:
        stream.close()
    # By id first; the sort by value is stable in either direction, so ties stay in id order.
    present.sort(key=lambda row: row.id)
    present.sort(key=lambda row: _sort_key((row.properties or {}).get(field)), reverse=descending)
    ordered = present + sorted(absent, key=lambda row: row.id)
    return ordered[:limit], len(ordered), {"scanned": scanned, "scan_truncated": truncated}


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
    # The link types search_around follows: only those whose two ends are types listed above.
    listed = {item["id"] for item in object_types}
    link_types = []
    if listed:
        links_query = ctx.db.query(models.LinkType).filter(
            models.LinkType.project_id.in_(sorted(projects) if projects is not None else sorted({item["project_id"] for item in object_types})),
            models.LinkType.source_object_type_id.in_(sorted(listed)),
            models.LinkType.target_object_type_id.in_(sorted(listed)))
        link_types = [{"id": row.id, "display_name": row.display_name, "source_object_type_id": row.source_object_type_id,
                       "target_object_type_id": row.target_object_type_id, "cardinality": row.cardinality}
                      for row in links_query.order_by(models.LinkType.id).limit(DISCOVERY_MAX).all()]
    return {"object_types": object_types, "link_types": link_types, "action_types": action_types}


def _search_objects(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    if not args.get("object_type_id"):
        return _discover(ctx, args.get("project_id"))
    object_type, project = _object_type(ctx, args.get("object_type_id"))
    if args.get("project_id") and str(args["project_id"]) != project:
        raise ToolRefused(404, f"object type '{object_type.id}' not found")
    predicates = _predicates(ctx, object_type, args.get("filters"))
    order = _order_by(ctx, object_type, args.get("order_by"))
    limit = _limit(args.get("limit"))
    if order is None:
        rows, total, scan = _matching_rows(ctx, object_type, project, predicates, limit)
    else:
        rows, total, scan = _ordered_rows(ctx, object_type, project, predicates, limit, *order)
    result = {"object_type_id": object_type.id, "project_id": project, "count": total, "returned": len(rows),
              "rows": [{"id": row.id, "properties": ctx.mask.properties(object_type.id, row.properties or {})}
                       for row in rows]}
    if order is not None:
        result["order_by"] = ("-" if order[1] else "") + order[0]
    from . import object_writes

    declared = object_writes.resolved_schema(ctx.db, object_type)
    undeclared = sorted({predicate.field for predicate in predicates if predicate.field not in declared})
    if undeclared:
        # Allowed (objects may hold undeclared properties), but a model that misspelled a
        # property otherwise reads an empty result as an answer (E1).
        result["undeclared_properties"] = undeclared
        result["declared_properties"] = sorted(declared)
    nulls = sorted({predicate.field for predicate in predicates if predicate.op == "eq" and predicate.value is None})
    if nulls and not total:
        # A small model fills every property it knows with null (E1 of the file-data eval);
        # null asks for objects without a value there, which explains an empty answer.
        result["null_filters"] = nulls
        result["hint"] = ("a filter of null matches objects that have no value for that property; "
                          "leave a property out of filters to match any value")
    if scan is not None and scan["scan_truncated"]:
        # The count is of the first SCAN_MAX rows read, not the type.
        result.update(scan)
    return result


def _given_object_id(args: Dict[str, Any]) -> Any:
    """object_id as a model gave it: `object_id`, else `id`, else a list of exactly one id under
    `object_ids` (E1 of the file-data eval: each of these meant one object and was refused)."""
    object_id = args.get("object_id")
    if object_id is None:
        object_id = args.get("id")
    if object_id is None and isinstance(args.get("object_ids"), list) and len(args["object_ids"]) == 1:
        object_id = args["object_ids"][0]
    return object_id


def _get_object(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    object_id = _given_object_id(args)
    if not isinstance(object_id, str) or not object_id:
        raise ToolRefused(422, "object_id is required", hint=NOT_FOUND_HINT)
    candidates = [object_id]
    type_given = args.get("object_type_id")
    if isinstance(type_given, str) and type_given and not object_id.startswith(type_given + ":"):
        # A key without its type ("2026-12-22" for rate_signal_history:2026-12-22): an id is the
        # type and the key, so this names one object or none.
        candidates.append(f"{type_given}:{object_id}")
    obj = None
    for candidate in candidates:
        obj = ctx.db.get(models.ObjectInstance, candidate)  # the project is checked below
        if obj is not None:
            object_id = obj.id
            break
    if obj is None:
        raise ToolRefused(404, f"object '{object_id}' not found", hint=NOT_FOUND_HINT)
    project = obj.project_id
    try:
        ctx.check(project, "view")
    except ToolRefused:
        raise ToolRefused(404, f"object '{object_id}' not found", hint=NOT_FOUND_HINT)
    if ctx.object_types is not None and obj.object_type_id not in ctx.object_types:
        raise ToolRefused(404, f"object '{object_id}' not found", hint=NOT_FOUND_HINT)
    object_type = session_pins.get(ctx.db, models.ObjectType, obj.object_type_id)
    if object_type is None or object_type.project_id != obj.project_id:
        raise ToolRefused(409, "object has an invalid cross-project type reference")
    if args.get("object_type_id") and args["object_type_id"] != obj.object_type_id:
        raise ToolRefused(404, f"object '{object_id}' not found", hint=NOT_FOUND_HINT)
    result = {"id": obj.id, "object_type_id": obj.object_type_id, "project_id": project,
              "properties": ctx.mask.properties(obj.object_type_id, obj.properties or {}),
              "updated_at": obj.updated_at}
    if not obj.is_active:
        # Read by its id it is still there, but it is not current: say so, so an answer does
        # not present it as such.
        result["retired"] = True
        result["retired_at"] = obj.retired_at
    return result


def _link_type(ctx: ToolContext, link_type_id: Any) -> Any:
    if not isinstance(link_type_id, str) or not link_type_id:
        raise ToolRefused(422, "link_type_id is required")
    row = ctx.db.get(models.LinkType, link_type_id)
    if row is not None:
        try:
            ctx.check(row.project_id, "view")
        except ToolRefused:
            row = None  # another project's link type reads as not found
    if row is None:
        raise ToolRefused(404, f"link type '{link_type_id}' not found",
                          hint="search_around follows a link type between two object types; to find objects "
                               "by their values, call search_objects with object_type_id and filters")
    return row


def _id_list(value: Any) -> Any:
    """`object_ids` as a list when a model wrote the list as text: JSON ('["decision:AMD"]'), Python
    ("['decision:AMD']"), unquoted ("[decision:AMD]") or one bare id ("decision:AMD"), all seen in
    the modules eval of PLAN_FILE_SOURCES_2027-01-02. Anything else unchanged, for the caller to
    refuse. The ids are still only ids: each is checked like any other."""
    if not isinstance(value, str) or not value.strip() or len(value) > 4000:
        return value
    text = value.strip()
    if text.startswith("["):
        for read in (json.loads, ast.literal_eval):
            try:
                loaded = read(text)
            except (ValueError, SyntaxError, MemoryError, RecursionError):
                continue
            if isinstance(loaded, list):
                return loaded
        if text.endswith("]"):
            items = [item.strip().strip("'\"").strip() for item in text[1:-1].split(",")]
            return [item for item in items if item] or value
        return value
    return [text]


def _search_around(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    """The objects a link type joins to the start objects: two bounded reads (the links that touch
    the start objects, at most LINKS_MAX, then those neighbours of the far type), each confined to
    the projects the call may read; filters and the mask apply to the linked objects."""
    start_type, start_project = _object_type(ctx, args.get("object_type_id"))
    link = _link_type(ctx, args.get("link_type_id"))
    raw_ids = _id_list(args.get("object_ids"))
    if not isinstance(raw_ids, list) or not raw_ids or not all(isinstance(item, str) and item for item in raw_ids):
        raise ToolRefused(422, "object_ids must be a non-empty list of object ids")
    seeds = sorted(set(raw_ids))
    if len(seeds) > SEEDS_MAX:
        raise ToolRefused(422, f"object_ids takes at most {SEEDS_MAX} ids")
    ends = {"outgoing": link.source_object_type_id == start_type.id,
            "incoming": link.target_object_type_id == start_type.id}
    if not any(ends.values()):
        raise ToolRefused(422, f"link type '{link.id}' does not connect object type '{start_type.id}'; it joins "
                               f"'{link.source_object_type_id}' to '{link.target_object_type_id}'")
    direction = args.get("direction")
    if direction is None:
        direction = "both" if all(ends.values()) else ("outgoing" if ends["outgoing"] else "incoming")
    elif direction not in {"outgoing", "incoming", "both"}:
        raise ToolRefused(422, "direction must be outgoing, incoming or both")
    elif direction == "both" and not all(ends.values()) or direction != "both" and not ends[direction]:
        raise ToolRefused(422, f"link type '{link.id}' joins '{link.source_object_type_id}' to "
                               f"'{link.target_object_type_id}': from '{start_type.id}' it is followed "
                               f"{'outgoing' if ends['outgoing'] else 'incoming'}")
    far_type_id = link.target_object_type_id if direction in {"outgoing", "both"} else link.source_object_type_id
    try:
        far_type, far_project = _object_type(ctx, far_type_id)
    except ToolRefused as exc:
        raise ToolRefused(exc.status, f"link type '{link.id}' not found" if exc.status == 404 else exc.message)
    predicates = _predicates(ctx, far_type, args.get("filters"))
    limit = _limit(args.get("limit"))

    Obj, Link = models.ObjectInstance, models.LinkInstance
    start_projects = sorted(semantic_scope.instance_projects(start_type, start_project))
    found = {object_id for (object_id,) in ctx.db.query(Obj.id).filter(
        Obj.id.in_(seeds), Obj.object_type_id == start_type.id,
        Obj.project_id.in_(start_projects)).limit(SEEDS_MAX).all()}
    sides = []
    if direction in {"outgoing", "both"}:
        sides.append(Link.source_object_id.in_(sorted(found)))
    if direction in {"incoming", "both"}:
        sides.append(Link.target_object_id.in_(sorted(found)))
    pairs = []
    if found:
        from sqlalchemy import or_

        pairs = (ctx.db.query(Link.source_object_id, Link.target_object_id)
                 .filter(Link.link_type_id == link.id, Link.project_id.in_(start_projects), or_(*sides))
                 .order_by(Link.id).limit(LINKS_MAX + 1).all())
    links_truncated = len(pairs) > LINKS_MAX
    linked_from: Dict[str, Set[str]] = {}
    for source_id, target_id in pairs[:LINKS_MAX]:
        if direction in {"outgoing", "both"} and source_id in found:
            linked_from.setdefault(target_id, set()).add(source_id)
        if direction in {"incoming", "both"} and target_id in found:
            linked_from.setdefault(source_id, set()).add(target_id)
    far_projects = sorted(semantic_scope.instance_projects(far_type, far_project))
    neighbours = []
    for chunk in runtime._id_chunks(linked_from):
        neighbours.extend(ctx.db.query(Obj.id, Obj.properties).filter(
            Obj.id.in_(chunk), Obj.object_type_id == far_type.id, Obj.is_active.is_(True),
            Obj.project_id.in_(far_projects)).order_by(Obj.id).limit(len(chunk)).all())
    neighbours.sort(key=lambda row: row.id)
    matched = [row for row in neighbours if ontology_tool_filters.matches(row.properties, predicates)]
    result = {
        "object_type_id": far_type.id, "project_id": far_project, "from_object_type_id": start_type.id,
        "link_type_id": link.id, "direction": direction, "object_ids_found": len(found),
        "missing_object_ids": [object_id for object_id in seeds if object_id not in found],
        "count": len(matched), "returned": min(limit, len(matched)),
        "rows": [{"id": row.id, "properties": ctx.mask.properties(far_type.id, row.properties or {}),
                  "linked_from": sorted(linked_from[row.id])[:LINKED_FROM_MAX]} for row in matched[:limit]],
    }
    if links_truncated:
        result["links_truncated"] = True  # the count is of the first LINKS_MAX links' objects
    return result


def _semantic_search(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    """`GET /search?mode=semantic` for one object type: the same embedding provider, the same
    permission (`execute` in the project, since the model is called with the project's secret on
    the caller's behalf), the same rule that a masked value is never embedded."""
    from . import model_gateway, semantic_search

    object_type, project = _object_type(ctx, args.get("object_type_id"))
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ToolRefused(422, "query is required")
    query = query.strip()
    if len(query) > SEMANTIC_QUERY_CHARS_MAX:
        raise ToolRefused(422, f"query takes at most {SEMANTIC_QUERY_CHARS_MAX} characters")
    limit = _limit(args.get("limit"))
    ctx.check(project, "execute")
    found = model_gateway.embedding_provider_for_project(ctx.db, project)
    if found is None:
        raise ToolRefused(409, "This project has no embedding provider, so semantic_search is unavailable; "
                               "use search_objects")
    provider, model = found
    if not model_gateway.may_embed(ctx.db, ctx.principal, provider):
        raise ToolRefused(403, "Project permission 'execute' is required", project_id=project)
    try:
        ranked = semantic_search.rank_objects_of_type(
            ctx.db, ctx.principal, provider=provider, model=model, object_type_id=object_type.id,
            project_ids=semantic_scope.instance_projects(object_type, project), query=query)
    except model_gateway.EmbeddingNotPermitted as exc:
        raise ToolRefused(403, "Project permission 'execute' is required", project_id=project) from exc
    except model_gateway.EmbeddingUnavailable as exc:
        raise ToolRefused(503, f"The embedding provider could not embed: {exc}") from exc
    rows = ranked["results"][:limit]
    return {"object_type_id": object_type.id, "project_id": project, "query": query, "model": model,
            "candidates": ranked["candidates"], "candidates_truncated": ranked["candidates_truncated"],
            "returned": len(rows), "rows": rows}


def _aggregate(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    object_type, project = _object_type(ctx, args.get("object_type_id"))
    op = str(args.get("op") or "count").lower()
    if op not in AGG_OPS:
        raise ToolRefused(422, f"op must be one of {', '.join(AGG_OPS)}")
    field_name = args.get("field")
    if op in VALUE_OPS and not field_name:
        raise ToolRefused(422, f"op '{op}' needs a field")
    group_by = args.get("group_by")
    # A group key is the value itself, and a sum, mean or bound reads it; a count does not.
    _refuse_masked(ctx, object_type.id, {
        "group_by": [group_by] if group_by else [],
        "aggregate": [field_name] if op in VALUE_OPS else [],
    })
    filters, rest = ontology_tool_filters.equality_part(_predicates(ctx, object_type, args.get("filters")))
    instance_projects = semantic_scope.instance_projects(object_type, project)
    if not group_by and op == "count" and not rest:
        _, total = runtime._logic_object_rows(ctx.db, object_type.id, filters, limit=0, project_id=instance_projects)
        return {"object_type_id": object_type.id, "project_id": project, "op": op, "value": total, "count": total}
    groups: Dict[str, Dict[str, Any]] = {}
    count = 0
    values: List[float] = []
    for row in runtime._logic_object_stream(ctx.db, object_type.id, filters, project_id=instance_projects):
        props = row.properties or {}
        if rest and not ontology_tool_filters.matches(props, rest):
            continue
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
        # With the parameters the action takes, for the model's next try (E1).
        raise ToolRefused(422, "The proposed parameters are not valid", validation_errors=errors,
                          expected_parameters=action_parameter_hints(action))
    try:
        # A masked value read through a tool must not come back as a proposal's `***`.
        runtime._refuse_masked_parameters(ctx.mask, action.id, parameters)
    except HTTPException as exc:
        raise ToolRefused(403, "A proposed parameter holds a masked value", detail=exc.detail) from exc
    reason = str(args.get("reason") or "")[:1000]
    if ctx.sandbox is not None:
        return _sandbox_proposal(ctx, action, project, parameters, reason)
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


def _sandbox_proposal(ctx: ToolContext, action: Any, project: str, parameters: Dict[str, Any],
                      reason: str) -> Dict[str, Any]:
    # The id is made from what was proposed and its place among the sandbox's proposals, not
    # drawn at random: the model reads it back in the tool result, so a random id would make
    # the next request differ from a recorded one and a replay of the run miss (E1 finding).
    # Within one sandbox (one eval iteration) the ordinal keeps two equal proposals apart.
    sandbox_id = "sandbox_" + hashlib.sha256(json.dumps(
        [len(ctx.sandbox.proposals), action.id, project, parameters, reason],
        sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]
    ctx.sandbox.proposals.append({"sandbox_proposal_id": sandbox_id, "action_type_id": action.id,
                                  "project_id": project, "parameters": parameters, "reason": reason})
    return {"sandbox_proposal_id": sandbox_id, "approval_request_id": None, "status": "SANDBOXED",
            "sandbox": True, "action_type_id": action.id, "display_name": action.display_name,
            "project_id": project, "parameters": parameters, "executed": False, "requires_approval": True,
            "next_step": "An eval run's sandbox recorded the proposal; no approval request was created."}


_DISPATCH: Dict[str, Callable[[ToolContext, Dict[str, Any]], Dict[str, Any]]] = {
    "search_objects": _search_objects,
    "get_object": _get_object,
    "search_around": _search_around,
    "semantic_search": _semantic_search,
    "aggregate": _aggregate,
    "run_function": _run_function,
    "propose_action": _propose_action,
}


def citations(name: str, result: Dict[str, Any]) -> List[Dict[str, str]]:
    """The ids a result names, for an answer to cite."""
    if not isinstance(result, dict) or result.get("error"):
        return []
    found: List[Dict[str, str]] = []
    if name in {"search_objects", "run_function", "search_around", "semantic_search"}:
        found += [{"type": "ontology_object", "id": str(row["id"])}
                  for row in (result.get("rows") or [])[:20] if isinstance(row, dict) and row.get("id")]
    if name in {"search_objects", "search_around", "semantic_search"} and result.get("object_type_id"):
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
    if name == "propose_action" and result.get("sandbox_proposal_id"):
        found.append({"type": "sandbox_proposal", "id": str(result["sandbox_proposal_id"])})
        found.append({"type": "action_type", "id": str(result.get("action_type_id"))})
    return found


def _action_called_by_name(ctx: ToolContext, name: str, arguments: Any) -> Optional[Dict[str, Any]]:
    """`propose_action`'s arguments when a model calls an action type it may propose by the
    action type's name, as if it were a tool; else None. Every small model in the first real-model
    eval did this (E1 of PLAN_EVALS_ROUND_2026-12-28), and a refusal that told them how to propose
    did not help: they answered with the call written out instead. The call means one thing, and
    it is read as that proposal, with every check `propose_action` makes; it still only opens an
    approval request (or, in an eval, records a sandboxed proposal). Its parameters are the
    call's `parameters` when it gives them, else its arguments, less `reason` and the ids a model
    adds by habit."""
    if name in TOOL_NAMES or not isinstance(arguments, dict) or name not in (ctx.action_types or set()):
        return None
    if ctx.allowed_tools is not None and "propose_action" not in ctx.allowed_tools:
        return None
    given = arguments.get("parameters")
    if isinstance(given, dict):
        parameters = given
    else:
        parameters = {key: value for key, value in arguments.items()
                      if key not in {"reason", "action_type_id", "object_type_id", "parameters"}}
    proposal: Dict[str, Any] = {"action_type_id": name, "parameters": parameters}
    if isinstance(arguments.get("reason"), str):
        proposal["reason"] = arguments["reason"]
    return proposal


def _unknown_tool(ctx: ToolContext, name: str) -> Dict[str, Any]:
    """The refusal of a call to a tool that is not offered, with the tools that are, so a model can
    correct itself (E1 of PLAN_EVALS_ROUND_2026-12-28)."""
    offered = sorted(ctx.allowed_tools if ctx.allowed_tools is not None else TOOL_NAMES)
    return {"error": f"unknown tool '{name}'", "status": 404, "tools": offered}


def action_parameter_hints(action: Any) -> Dict[str, str]:
    """Each parameter of an action type by name, as `type` or `type, required`."""
    hints: Dict[str, str] = {}
    for key, spec in sorted((action.parameters or {}).items()):
        spec = spec if isinstance(spec, dict) else {}
        hints[str(key)] = str(spec.get("type") or "any") + (", required" if spec.get("required") else "")
    return hints


_SEARCH_ARGUMENTS = ("object_type_id", "project_id", "filters", "order_by", "limit")


def _search_called_as_around(ctx: ToolContext, name: str, arguments: Any) -> Optional[Dict[str, Any]]:
    """search_objects' arguments when a model called search_around with an object type and no
    link type and no start objects, else None. With nothing to follow the call can only mean a
    search of that type (E1 of the file-data eval: qwen2.5 1.5B asked search_around for
    rate_signal_history by date and gave up on the refusal). The search makes every check
    search_objects makes."""
    if name != "search_around" or not isinstance(arguments, dict):
        return None
    if arguments.get("link_type_id") or arguments.get("object_ids") or not arguments.get("object_type_id"):
        return None
    if ctx.allowed_tools is not None and "search_objects" not in ctx.allowed_tools:
        return None
    return {key: arguments[key] for key in _SEARCH_ARGUMENTS if key in arguments}


def execute(ctx: ToolContext, name: str, arguments: Any) -> Dict[str, Any]:
    """Run one tool as `ctx` says. Returns `{"result", "citations", "is_error"}` and never raises
    for the tool's own refusal; an unknown tool name is a refusal too."""
    search = _search_called_as_around(ctx, name, arguments)
    if search is not None:
        outcome = execute(ctx, "search_objects", search)
        if isinstance(outcome["result"], dict):
            outcome["result"] = {**outcome["result"], "called_as": name, "read_as": "search_objects"}
        return outcome
    proposal = _action_called_by_name(ctx, name, arguments)
    if proposal is not None:
        outcome = execute(ctx, "propose_action", proposal)
        if isinstance(outcome["result"], dict):
            outcome["result"] = {**outcome["result"], "called_as": name, "read_as": "propose_action"}
        return outcome
    if name not in TOOL_NAMES or (ctx.allowed_tools is not None and name not in ctx.allowed_tools):
        return {"result": _unknown_tool(ctx, name), "citations": [], "is_error": True}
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
        for key in ("rows", "groups", "object_types", "link_types", "action_types"):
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
