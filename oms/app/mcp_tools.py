"""
Palantir MCP — callable tool surface (AIP).

The base platform only exposed ``/mcp/context`` (a read-only export). This adds an
actual Model-Context-Protocol-style tool catalog and dispatch, reusing existing
ontology / object-set / dataset machinery:

  * search_foundry_ontology         — find object/link types by keyword
  * query_foundry_objects           — filter object instances of a type
  * aggregate_foundry_objects       — group-by count / sum over a property
  * run_sql_query_on_foundry_dataset— SELECT / WHERE / GROUP BY over a dataset's rows
  * create_or_update_foundry_object_type — UPSERT, gated behind a PROPOSAL unless committed
  * check_ontology_answerable       — how much of a question the ontology's names cover

Every tool reads and writes only the projects the caller may reach, as
``/mcp/context`` does: the router asks ``administer``, which is a role, not a
project grant, so a principal scoped to one project must not read another's
types, objects or datasets through here.

Mutating tools stage a PROPOSAL (returned, not applied) unless the call sets
``commit: true`` — mirroring MCP's global-branch / staging gate. A proposal belongs to the
project it would write: staging one needs ``edit`` there, only principals who view that
project list it, and committing it needs ``edit`` there again. Deterministic; local.
Prefix: Mcp / mcp_.
"""
import time
import uuid
from typing import Optional, List, Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import String, Integer, JSON
from sqlalchemy.orm import Mapped, mapped_column, Session
from pydantic import BaseModel, Field

from .database import Base, get_db
from . import models, ontology_profiling, property_masking, runtime, semantic_scope, tenancy
from .production_auth import Principal, current_principal

router = APIRouter(tags=["mcp_tools"])


def _now() -> int:
    return int(time.time())


class McpProposal(Base):
    __tablename__ = "mcp_proposals"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    tool: Mapped[str] = mapped_column(String)
    arguments: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String, default="staged")  # staged | committed
    created_at: Mapped[int] = mapped_column(Integer)
    # The project the mutation would write. NULL for a proposal staged before migration 0059,
    # reachable only by a principal who holds every project.
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)


# ---------------------------------------------------------------------------
# Tool catalog
# ---------------------------------------------------------------------------

_TOOLS: List[Dict[str, Any]] = [
    {"name": "search_foundry_ontology", "description": "Search object and link types by keyword.",
     "input_schema": {"keyword": "string"}},
    {"name": "query_foundry_objects", "description": "Filter object instances of a type.",
     "input_schema": {"object_type_id": "string", "filters": "object?", "limit": "number?"}},
    {"name": "aggregate_foundry_objects", "description": "Group-by count/sum over a property.",
     "input_schema": {"object_type_id": "string", "group_by": "string", "metric": "string?", "agg": "string?"}},
    {"name": "run_sql_query_on_foundry_dataset", "description": "SELECT/WHERE/GROUP BY over a dataset's rows.",
     "input_schema": {"dataset_id": "string", "select": "array?", "where": "object?",
                      "group_by": "string?", "aggregate": "object?"}},
    {"name": "create_or_update_foundry_object_type", "description": "Upsert an object type (staged as a proposal unless commit=true).",
     "input_schema": {"id": "string", "display_name": "string", "properties": "object"},
     "mutating": True},
    {"name": "check_ontology_answerable",
     "description": "Pre-flight before querying: how much of a natural-language question the ontology's "
                    "object types, properties, link types and actions cover, and which terms are missing. "
                    "Ask the user to clarify when it is not answerable instead of guessing.",
     "input_schema": {"question": "string", "project_id": "string?", "threshold": "number?"}},
]
_MUTATING = {t["name"] for t in _TOOLS if t.get("mutating")}
_TOOL_NAMES = {t["name"] for t in _TOOLS}


class McpCallRequest(BaseModel):
    arguments: Dict[str, Any] = Field(default_factory=dict)
    commit: bool = False


# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------

def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# The two tools that read objects take the caller's mask. The router asks `administer`, a tier a
# scoped token can hold without `view_sensitive`, so `*` alone reads raw. R16 of GOAL_REPAIR.
_VALUE_AGGS = frozenset({"sum", "avg", "min", "max"})


Scope = Optional[set]


def _in_scope(scope: Scope, project_id: Optional[str]) -> bool:
    return scope is None or (project_id or "default") in scope


def _scoped(db: Session, model, scope: Scope):
    query = db.query(model)
    if scope is not None:
        query = query.filter(model.project_id.in_(scope)) if scope else query.filter(model.id == "__none__")
    return query


def _object_type(db: Session, otid: Any, scope: Scope) -> models.ObjectType:
    row = db.query(models.ObjectType).filter(models.ObjectType.id == otid).first()
    # Not found and not yours read the same, so the reply does not confirm another project's type.
    if not row or not _in_scope(scope, row.project_id):
        raise HTTPException(status_code=404, detail=f"ObjectType '{otid}' not found")
    return row


def _row_projects(object_type: models.ObjectType):
    """Rows of a type are read from that type's own project, never from wherever else one was recorded."""
    project = semantic_scope.object_type_project(object_type)
    return semantic_scope.instance_projects(object_type, project)


def _t_search(db: Session, args: Dict[str, Any], mask: property_masking.PropertyMask, scope: Scope = None) -> Dict[str, Any]:
    kw = str(args.get("keyword", "")).lower()
    ots = [ot for ot in _scoped(db, models.ObjectType, scope).all()
           if kw in ot.id.lower() or kw in (ot.display_name or "").lower()]
    lts = [lt for lt in _scoped(db, models.LinkType, scope).all()
           if kw in lt.id.lower() or kw in (getattr(lt, "display_name", "") or "").lower()]
    return {"object_types": [{"id": o.id, "display_name": o.display_name} for o in ots],
            "link_types": [{"id": l.id} for l in lts]}


def _t_query(db: Session, args: Dict[str, Any], mask: property_masking.PropertyMask, scope: Scope = None) -> Dict[str, Any]:
    otid = args.get("object_type_id")
    object_type = _object_type(db, otid, scope)
    # Which objects a filter keeps answers the value it names.
    mask.refuse(otid, {"filter": property_masking.filter_fields(args.get("filters") or {})})
    # `count` is every match; `objects` is the first `limit` of them, so a large type is
    # not shipped whole to the client.
    rows, total = runtime._logic_object_rows(db, otid, args.get("filters") or {}, limit=_query_limit(args),
                                             project_id=_row_projects(object_type))
    return {"object_type_id": otid, "count": total, "returned": len(rows), "truncated": len(rows) < total,
            "objects": [{"id": r.id, "properties": mask.properties(otid, r.properties or {})} for r in rows]}


QUERY_LIMIT_DEFAULT = 100
QUERY_LIMIT_MAX = 1000


def _query_limit(args: Dict[str, Any]) -> int:
    """The objects a query returns: `limit` if it is a whole number, within 0..QUERY_LIMIT_MAX."""
    value = args.get("limit")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        return QUERY_LIMIT_DEFAULT
    return max(0, min(int(value), QUERY_LIMIT_MAX))


def _t_aggregate(db: Session, args: Dict[str, Any], mask: property_masking.PropertyMask, scope: Scope = None) -> Dict[str, Any]:
    otid = args.get("object_type_id")
    object_type = _object_type(db, otid, scope)
    group_by = args.get("group_by")
    metric = args.get("metric")
    agg = (args.get("agg") or "count").lower()
    # A group key is the value itself, and a sum, mean or bound reads it; a count does not.
    mask.refuse(otid, {
        "filter": property_masking.filter_fields(args.get("filters") or {}),
        "group_by": [group_by] if group_by else [],
        "aggregate": [metric] if metric and agg in _VALUE_AGGS else [],
    })
    # The rows stream past; only the groups are kept.
    groups: Dict[str, Dict[str, Any]] = {}
    for r in runtime._logic_object_stream(db, otid, args.get("filters") or {}, project_id=_row_projects(object_type)):
        props = r.properties or {}
        key = str(props.get(group_by))
        g = groups.setdefault(key, {"count": 0, "_vals": []})
        g["count"] += 1
        if metric and _is_num(props.get(metric)):
            g["_vals"].append(props[metric])
    out = []
    for k, g in sorted(groups.items()):
        entry = {"group": k, "count": g["count"]}
        if metric:
            vals = g["_vals"]
            if agg == "sum":
                entry["value"] = round(sum(vals), 6)
            elif agg == "avg":
                entry["value"] = round(sum(vals) / len(vals), 6) if vals else None
            elif agg in ("min", "max"):
                entry["value"] = (min(vals) if agg == "min" else max(vals)) if vals else None
        out.append(entry)
    return {"object_type_id": otid, "group_by": group_by, "groups": out}


def _t_sql(db: Session, args: Dict[str, Any], mask: property_masking.PropertyMask, scope: Scope = None) -> Dict[str, Any]:
    asset = db.query(models.DataAsset).filter(models.DataAsset.id == args.get("dataset_id")).first()
    if not asset or not _in_scope(scope, asset.project_id):
        raise HTTPException(status_code=404, detail=f"DataAsset '{args.get('dataset_id')}' not found")
    rows = list(asset.records or [])
    where = args.get("where") or {}
    rows = [r for r in rows if all(r.get(k) == v for k, v in where.items())]
    group_by = args.get("group_by")
    aggregate = args.get("aggregate") or {}
    if group_by:
        groups: Dict[str, List[dict]] = {}
        for r in rows:
            groups.setdefault(str(r.get(group_by)), []).append(r)
        result = []
        for k, grp in sorted(groups.items()):
            entry = {group_by: k, "count": len(grp)}
            field = aggregate.get("field")
            func = (aggregate.get("func") or "").lower()
            if field and func:
                vals = [g[field] for g in grp if _is_num(g.get(field))]
                if func == "sum":
                    entry[f"{func}_{field}"] = round(sum(vals), 6)
                elif func == "avg":
                    entry[f"{func}_{field}"] = round(sum(vals) / len(vals), 6) if vals else None
                elif func in ("min", "max"):
                    entry[f"{func}_{field}"] = (min(vals) if func == "min" else max(vals)) if vals else None
            result.append(entry)
        return {"dataset_id": asset.id, "grouped": True, "rows": result}
    select = args.get("select")
    if select:
        rows = [{k: r.get(k) for k in select} for r in rows]
    return {"dataset_id": asset.id, "grouped": False, "row_count": len(rows), "rows": rows}


def _t_upsert_object_type(db: Session, args: Dict[str, Any], mask: property_masking.PropertyMask, scope: Scope = None) -> Dict[str, Any]:
    otid = args.get("id")
    if not otid:
        raise HTTPException(status_code=422, detail="id is required")
    now = _now()
    existing = db.query(models.ObjectType).filter(models.ObjectType.id == otid).first()
    project_id = existing.project_id if existing else str(args.get("project_id") or "default")
    if not _in_scope(scope, project_id):
        raise HTTPException(status_code=403, detail={"message": "Project permission 'edit' is required", "project_id": project_id})
    # The type's project is its column (D3); properties that name another one would be read as
    # the owner, so they may only repeat it.
    owner = semantic_scope.object_type_project(existing) if existing else project_id
    named = semantic_scope.recorded_manager_project(args.get("properties"))
    if named and named != owner:
        raise HTTPException(status_code=403, detail={"message": "properties.__manager.project_id names another project",
                                                     "project_id": owner, "named": named})
    if existing:
        existing.display_name = args.get("display_name", existing.display_name)
        existing.properties = args.get("properties", existing.properties)
        existing.updated_at = now
        action = "updated"
    else:
        db.add(models.ObjectType(id=otid, project_id=project_id, display_name=args.get("display_name", otid),
                                 description=args.get("description", ""),
                                 properties=args.get("properties", {}), created_at=now, updated_at=now))
        action = "created"
    db.commit()
    return {"object_type_id": otid, "action": action}


def _vocabulary(db: Session, scope: Scope) -> List[Dict[str, Any]]:
    """The names an agent's question can be matched against: types, their properties, links and actions."""
    entries: List[Dict[str, Any]] = []
    for ot in _scoped(db, models.ObjectType, scope).all():
        entries.append({"kind": "object_type", "id": ot.id, "names": [ot.id, ot.display_name or ""]})
        for prop in (ot.properties or {}).keys():
            if str(prop).startswith("__"):
                continue
            entries.append({"kind": "property", "id": f"{ot.id}.{prop}", "object_type_id": ot.id, "property": prop,
                            "names": [str(prop)]})
    for lt in _scoped(db, models.LinkType, scope).all():
        entries.append({"kind": "link_type", "id": lt.id,
                        "names": [lt.id, getattr(lt, "display_name", "") or ""]})
    for at in _scoped(db, models.ActionType, scope).all():
        entries.append({"kind": "action_type", "id": at.id, "names": [at.id, at.display_name or ""]})
    return entries


def _t_answerable(db: Session, args: Dict[str, Any], mask: property_masking.PropertyMask, scope: Scope = None) -> Dict[str, Any]:
    question = str(args.get("question") or "").strip()
    if not question:
        raise HTTPException(status_code=422, detail="question is required")
    if len(question) > 2000:
        raise HTTPException(status_code=422, detail="question must be at most 2000 characters")
    try:
        threshold = float(args.get("threshold", 0.5))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="threshold must be a number")
    if not 0 < threshold <= 1:
        raise HTTPException(status_code=422, detail="threshold must be in (0, 1]")
    result = ontology_profiling.check_answerable(question, _vocabulary(db, scope), threshold=threshold)
    return {"question": question, **result}


_DISPATCH = {
    "search_foundry_ontology": _t_search,
    "query_foundry_objects": _t_query,
    "aggregate_foundry_objects": _t_aggregate,
    "run_sql_query_on_foundry_dataset": _t_sql,
    "create_or_update_foundry_object_type": _t_upsert_object_type,
    "check_ontology_answerable": _t_answerable,
}


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/mcp/tools")
def list_tools():
    return {"tools": _TOOLS}


def _mask(db: Session, principal: Any, args: Dict[str, Any]) -> property_masking.PropertyMask:
    otid = args.get("object_type_id")
    return property_masking.for_principal(db, principal, object_type_ids=[otid] if otid else None)


def _scope(db: Session, principal: Any, name: str, args: Dict[str, Any]) -> Scope:
    """Projects this call may cover: edit for a mutation, view otherwise; one project if named."""
    permission = "edit" if name in _MUTATING else "view"
    project_id = args.get("project_id") if name == "check_ontology_answerable" else None
    return semantic_scope.visible_projects(db, principal, str(project_id) if project_id else None, permission)


def _target_project(db: Session, name: str, args: Dict[str, Any]) -> str:
    """The project a mutating call would write, decided as the tool itself decides it: an
    existing object type keeps its project, a new one lands where the arguments say."""
    if name == "create_or_update_foundry_object_type" and args.get("id"):
        existing = db.get(models.ObjectType, args.get("id"))
        if existing is not None:
            return existing.project_id
    return str(args.get("project_id") or "default")


def _proposal_for(db: Session, principal: Any, proposal_id: str, permission: str) -> McpProposal:
    principal = semantic_scope.effective_principal(principal)
    proposal = db.get(McpProposal, proposal_id)
    if not proposal:
        raise HTTPException(status_code=404, detail=f"proposal '{proposal_id}' not found")
    if proposal.project_id is None:
        if tenancy.accessible_project_ids(db, principal, permission) is not None:
            raise HTTPException(status_code=403, detail="This proposal is not assigned to a project")
        return proposal
    tenancy.assert_project_permission(db, principal, proposal.project_id, permission)
    return proposal


@router.post("/mcp/tools/{name}/call")
def call_tool(name: str, body: McpCallRequest, db: Session = Depends(get_db),
              principal: Principal = Depends(current_principal)):
    if name not in _TOOL_NAMES:
        raise HTTPException(status_code=404, detail=f"unknown MCP tool '{name}'")
    # Proposal gate: mutating tools stage a proposal unless explicitly committed.
    if name in _MUTATING and not body.commit:
        project_id = _target_project(db, name, body.arguments)
        semantic_scope.assert_project(db, principal, project_id, "edit")
        pid = uuid.uuid4().hex
        db.add(McpProposal(id=pid, tool=name, arguments=body.arguments, status="staged", created_at=_now(),
                           project_id=project_id))
        db.commit()
        return {"staged": True, "proposal_id": pid, "tool": name, "project_id": project_id,
                "note": "mutation staged; POST /mcp/proposals/{id}/commit or recall with commit=true"}
    result = _DISPATCH[name](db, body.arguments, _mask(db, principal, body.arguments),
                             _scope(db, principal, name, body.arguments))
    return {"staged": False, "tool": name, "result": result}


@router.get("/mcp/proposals")
def list_proposals(db: Session = Depends(get_db), principal: Principal = Depends(current_principal)):
    query = db.query(McpProposal)
    projects = tenancy.accessible_project_ids(db, semantic_scope.effective_principal(principal), "view")
    if projects is not None:
        query = query.filter(McpProposal.project_id.in_(projects)) if projects else query.filter(McpProposal.id == "__none__")
    return [{"id": p.id, "tool": p.tool, "status": p.status, "arguments": p.arguments, "project_id": p.project_id}
            for p in query.order_by(McpProposal.created_at.desc()).all()]


@router.post("/mcp/proposals/{proposal_id}/commit")
def commit_proposal(proposal_id: str, db: Session = Depends(get_db),
                    principal: Principal = Depends(current_principal)):
    p = _proposal_for(db, principal, proposal_id, "edit")
    if p.status == "committed":
        raise HTTPException(status_code=400, detail="proposal already committed")
    result = _DISPATCH[p.tool](db, p.arguments, _mask(db, principal, p.arguments),
                               _scope(db, principal, p.tool, p.arguments))
    p.status = "committed"
    db.commit()
    return {"committed": True, "proposal_id": proposal_id, "tool": p.tool, "result": result}
