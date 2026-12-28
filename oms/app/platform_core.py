"""
Unified operational intelligence platform layer.

This module is the connective tissue across the existing local Foundry-style
runtime. It deliberately reuses current tables and services where possible:
Ops events become the platform event bus, audit logs and snapshots become
shared timelines, and existing ontology/data/model/ops resources are indexed by
global search.
"""
from __future__ import annotations

import dataclasses
import functools
import os
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import Boolean, Integer, JSON, String, Text, UniqueConstraint, case, cast, func, literal, null, or_
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Mapped, Session, defer, mapped_column

from . import models, models_action, ops_control, production_auth, property_masking, runtime, semantic_scope, tenancy, workspace_routes
from .database import Base, get_db

router = APIRouter(tags=["platform_core"])


def _now() -> int:
    return int(time.time())


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


POLICY_EFFECTS = {"ALLOW", "DENY", "MASK", "ROW_FILTER", "REQUIRE_APPROVAL"}


class EventSubscription(Base):
    __tablename__ = "platform_event_subscriptions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    display_name: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    filters: Mapped[dict] = mapped_column(JSON, default=dict)
    target: Mapped[dict] = mapped_column(JSON, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class PolicyRule(Base):
    __tablename__ = "platform_policy_rules"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    effect: Mapped[str] = mapped_column(String, default="ALLOW", index=True)
    principal: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    action: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    resource_kind: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    resource_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    object_type_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    purpose: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    condition: Mapped[dict] = mapped_column(JSON, default=dict)
    mask_properties: Mapped[list] = mapped_column(JSON, default=list)
    row_filter: Mapped[dict] = mapped_column(JSON, default=dict)
    approval: Mapped[dict] = mapped_column(JSON, default=dict)
    break_glass_allowed: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class PolicyDecisionLog(Base):
    __tablename__ = "platform_policy_decisions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    principal: Mapped[str] = mapped_column(String, index=True)
    action: Mapped[str] = mapped_column(String, index=True)
    resource_kind: Mapped[str] = mapped_column(String, index=True)
    resource_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    decision: Mapped[str] = mapped_column(String, index=True)
    allowed: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    matched_rule_ids: Mapped[list] = mapped_column(JSON, default=list)
    masks: Mapped[list] = mapped_column(JSON, default=list)
    row_filter: Mapped[dict] = mapped_column(JSON, default=dict)
    approval: Mapped[dict] = mapped_column(JSON, default=dict)
    break_glass: Mapped[dict] = mapped_column(JSON, default=dict)
    explanation: Mapped[str] = mapped_column(String)
    context: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer)


class PrincipalFavorite(Base):
    """What one principal starred (GOAL_HOME H13a), in the order starred (the integer id). It names no
    project: the principal is a person, not a tenant's thing."""
    __tablename__ = "platform_favorites"
    __table_args__ = (UniqueConstraint("principal_id", "kind", "target_id", name="uq_platform_favorites_target"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    principal_id: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    target_id: Mapped[str] = mapped_column(String, nullable=False)


class EventPublishRequest(BaseModel):
    source: str
    event_type: str
    severity: str = "info"
    title: str
    message: Optional[str] = None
    subject_type: Optional[str] = None
    subject_id: Optional[str] = None
    object_type_id: Optional[str] = None
    object_id: Optional[str] = None
    payload: Dict[str, Any] = Field(default_factory=dict)
    status: str = "OPEN"
    evaluate_alerts: bool = True


class EventSubscriptionCreate(BaseModel):
    id: Optional[str] = None
    project_id: str = Field(default="default", pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")
    display_name: str
    description: Optional[str] = None
    filters: Dict[str, Any] = Field(default_factory=dict)
    target: Dict[str, Any] = Field(default_factory=dict)
    active: bool = True


class PolicyRuleCreate(BaseModel):
    id: Optional[str] = None
    display_name: str
    description: Optional[str] = None
    effect: str = "ALLOW"
    principal: Optional[str] = None
    action: Optional[str] = None
    resource_kind: Optional[str] = None
    resource_id: Optional[str] = None
    object_type_id: Optional[str] = None
    purpose: Optional[str] = None
    condition: Dict[str, Any] = Field(default_factory=dict)
    mask_properties: List[str] = Field(default_factory=list)
    row_filter: Dict[str, Any] = Field(default_factory=dict)
    approval: Dict[str, Any] = Field(default_factory=dict)
    break_glass_allowed: bool = False
    priority: int = 100
    active: bool = True


class PolicyRulePatch(BaseModel):
    display_name: Optional[str] = None
    description: Optional[str] = None
    effect: Optional[str] = None
    principal: Optional[str] = None
    action: Optional[str] = None
    resource_kind: Optional[str] = None
    resource_id: Optional[str] = None
    object_type_id: Optional[str] = None
    purpose: Optional[str] = None
    condition: Optional[Dict[str, Any]] = None
    mask_properties: Optional[List[str]] = None
    row_filter: Optional[Dict[str, Any]] = None
    approval: Optional[Dict[str, Any]] = None
    break_glass_allowed: Optional[bool] = None
    priority: Optional[int] = None
    active: Optional[bool] = None


class PolicyEvaluateRequest(BaseModel):
    principal: str
    action: str
    resource_kind: str
    resource_id: Optional[str] = None
    object_type_id: Optional[str] = None
    purpose: Optional[str] = None
    context: Dict[str, Any] = Field(default_factory=dict)
    break_glass_reason: Optional[str] = None


class PolicySimulationRequest(PolicyEvaluateRequest):
    hypothetical_rules: List[PolicyRuleCreate] = Field(default_factory=list)
    persist: bool = False


class SearchRequest(BaseModel):
    q: str = ""
    kinds: List[str] = Field(default_factory=list)
    limit: int = 25
    include_payload: bool = False


class FavoriteWrite(BaseModel):
    """One star or unstar. A field naming anyone else is ignored: a principal stars for themselves."""
    kind: Literal["app"]
    id: str = Field(min_length=1, max_length=256)
    starred: bool


def _ensure_tables(db: Session) -> None:
    if os.getenv("APP_ENV", "").strip().lower() == "production":
        return
    ops_control._ensure_tables(db)
    for table in (EventSubscription.__table__, PolicyRule.__table__, PolicyDecisionLog.__table__):
        table.create(bind=db.get_bind(), checkfirst=True)


def _audit(db: Session, event_type: str, subject_type: str, subject_id: str, payload: Dict[str, Any], actor: str = "platform") -> None:
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex,
        actor=actor,
        event_type=event_type,
        subject_type=subject_type,
        subject_id=subject_id,
        payload=payload,
    ))


def _event_dict(event: ops_control.OpsEvent) -> Dict[str, Any]:
    return ops_control._event_dict(event)


def _subscription_dict(row: EventSubscription) -> Dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "display_name": row.display_name,
        "description": row.description,
        "filters": row.filters or {},
        "target": row.target or {},
        "active": row.active,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _policy_dict(row: PolicyRule) -> Dict[str, Any]:
    return {
        "id": row.id,
        "display_name": row.display_name,
        "description": row.description,
        "effect": row.effect,
        "principal": row.principal,
        "action": row.action,
        "resource_kind": row.resource_kind,
        "resource_id": row.resource_id,
        "object_type_id": row.object_type_id,
        "purpose": row.purpose,
        "condition": row.condition or {},
        "mask_properties": row.mask_properties or [],
        "row_filter": row.row_filter or {},
        "approval": row.approval or {},
        "break_glass_allowed": row.break_glass_allowed,
        "priority": row.priority,
        "active": row.active,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _decision_dict(row: PolicyDecisionLog) -> Dict[str, Any]:
    return {
        "id": row.id,
        "principal": row.principal,
        "action": row.action,
        "resource_kind": row.resource_kind,
        "resource_id": row.resource_id,
        "decision": row.decision,
        "allowed": row.allowed,
        "matched_rule_ids": row.matched_rule_ids or [],
        "masks": row.masks or [],
        "row_filter": row.row_filter or {},
        "approval": row.approval or {},
        "break_glass": row.break_glass or {},
        "explanation": row.explanation,
        "context": row.context or {},
        "created_at": row.created_at,
    }


def _get_path(data: Dict[str, Any], field: str) -> Any:
    value: Any = data
    for part in str(field or "").split("."):
        if isinstance(value, dict):
            value = value.get(part)
        else:
            return None
    return value


def _compare(value: Any, op: str, expected: Any) -> bool:
    if op in {"eq", "=", "=="}:
        return value == expected
    if op in {"ne", "!="}:
        return value != expected
    if op == "contains":
        return str(expected).lower() in str(value or "").lower()
    if op == "not_null":
        return value is not None
    if op == "truthy":
        return bool(value)
    if op == "in":
        return value in (expected or [])
    try:
        left = float(value)
        right = float(expected)
    except (TypeError, ValueError):
        return False
    if op == "gt":
        return left > right
    if op == "gte":
        return left >= right
    if op == "lt":
        return left < right
    if op == "lte":
        return left <= right
    return False


def _matches_expression(data: Dict[str, Any], expression: Dict[str, Any]) -> bool:
    if not expression:
        return True
    if "all" in expression:
        return all(_matches_expression(data, item) for item in expression.get("all") or [])
    if "any" in expression:
        return any(_matches_expression(data, item) for item in expression.get("any") or [])
    field = expression.get("field")
    if not field:
        return True
    return _compare(_get_path(data, field), expression.get("op", "eq"), expression.get("value"))


def _matches_event_filters(event: Dict[str, Any], filters: Dict[str, Any]) -> bool:
    if not filters:
        return True
    for field in ("source", "event_type", "subject_type", "subject_id", "object_type_id", "object_id", "status"):
        expected = filters.get(field)
        if expected is not None and event.get(field) != expected:
            return False
    min_severity = filters.get("min_severity")
    if min_severity and ops_control.severity_rank(event.get("severity", "info"), 0) < ops_control.severity_rank(min_severity, 0):
        return False
    return _matches_expression(event, filters.get("expression") or {})


# Search (GOAL_HOME H2a). Every kind is a table read through the project scope, then matched,
# scored, ordered and cut in SQL, and counted before the cut: `total` and `counts` are the
# matches there are, not the rows that came back. The ranking is what it was. Per term, a row
# scores 10 when it holds the term and 5 more when its kind's name starts with it. Terms are
# ORed, and ties go to kind, title, then id. A term is matched against the String and JSON
# columns the old text was built from, as stored, and the title a row shows. Words that only the
# old wrapper keys and subtitles held ("schema", "records", "objective"...) no longer match.

SEARCH_TERMS_MAX = 32
SEARCH_TERM_LENGTH_MAX = 256

# Kinds a caller may name that search does not answer, and why. Each becomes a table row once
# it has a project to scope it by and a screen that opens it by URL (decision BN, assumed; the
# owner's).
_SEARCH_HELD_OUT = {
    "automation": "Automate's automations have no project to scope them by, and no screen opens one by URL",
    "workbook": "Fusion's workbooks have no project to scope them by, and no screen opens one by URL",
    "vertex_graph": "Vertex graphs have no project to scope them by, and no screen opens one by URL",
    "media_set": "no screen opens a media set by URL yet",
}


@dataclass(frozen=True)
class _SearchTable:
    model: Any
    kinds: Tuple[str, ...]           # the kinds this table answers, in the registry's order
    fields: Tuple[Any, ...]          # what a term is matched against, as stored text
    title: Any                       # SQL; the merge sorts on what SQL returned
    shape: Callable[[Any, str, Any], Tuple[str, str, Dict[str, Any]]]  # (row, kind, extra) -> subtitle, url, payload
    kind_column: Any = None          # the artifacts' type; None when the table is one kind
    extra: Any = None                # a column the subtitle needs that the row does not load
    options: Tuple[Any, ...] = ()


def _named(model: Any) -> Any:
    return func.coalesce(func.nullif(model.display_name, ""), model.id)


@functools.lru_cache(maxsize=None)
def _search_tables() -> Tuple[_SearchTable, ...]:
    from . import investigations, modeling, pipeline_builder_ops, platform_runtime

    o_type, obj, asset, pipe = models.ObjectType, models.ObjectInstance, models.DataAsset, models.PipelineDefinition
    action, logic, agent = models.ActionType, models.LogicFunction, models.AgentDefinition
    event, incident = ops_control.OpsEvent, ops_control.Incident
    inquiry, objective = investigations.InvestigationWorkspace, modeling.ModelingObjective
    graph, artifact = pipeline_builder_ops.PipelineBuilderGraph, platform_runtime.PlatformArtifact
    # The object's own name, as text whatever JSON type it was stored as, or its id. It is
    # matched too: the stored JSON escapes a non-ASCII name, quotes and backslashes, and the
    # name is the one thing an object is looked for by.
    object_title = cast(func.coalesce(func.nullif(obj.properties["name"].as_string(), ""),
                                      func.nullif(obj.properties["title"].as_string(), ""), obj.id), Text)
    tables = (
        _SearchTable(o_type, ("object_type",), (o_type.id, o_type.display_name, o_type.description, o_type.properties),
                     _named(o_type), lambda row, kind, extra: (
                         row.description or "Ontology object type",
                         workspace_routes.workspace_href("object-explorer", type=row.id),
                         {"properties": row.properties or {}})),
        _SearchTable(obj, ("object",), (obj.id, obj.object_type_id, obj.properties, object_title), object_title,
                     lambda row, kind, extra: (
                         f"{row.object_type_id} object", f"/objects/{row.object_type_id}/{row.id}/profile",
                         {"object_type_id": row.object_type_id, "properties": row.properties or {}})),
        _SearchTable(asset, ("dataset",), (asset.id, asset.display_name, asset.kind, asset.asset_schema), _named(asset),
                     lambda row, kind, extra: (
                         f"{row.kind} - {extra} records", f"/data-assets/{row.id}", {"schema": row.asset_schema or {}}),
                     extra=func.coalesce(func.json_array_length(asset.records), 0), options=(defer(asset.records),)),
        _SearchTable(pipe, ("pipeline",), (pipe.id, pipe.display_name, pipe.mode, pipe.input_asset_id, pipe.output_asset_id,
                                           pipe.steps), _named(pipe),
                     lambda row, kind, extra: (
                         f"{row.mode} pipeline", f"/pipelines/{row.id}",
                         {"input_asset_id": row.input_asset_id, "output_asset_id": row.output_asset_id, "steps": row.steps or []})),
        _SearchTable(action, ("action",), (action.id, action.display_name, action.description, action.parameters, action.rules),
                     _named(action), lambda row, kind, extra: (
                         row.description or "Governed action type", f"/action-types/{row.id}",
                         {"parameters": row.parameters or {}, "rules": row.rules or {}})),
        _SearchTable(logic, ("logic",), (logic.id, logic.display_name, logic.description, logic.blocks), _named(logic),
                     lambda row, kind, extra: (
                         row.description or "AIP Logic function", f"/logic-functions/{row.id}", {"blocks": row.blocks or []})),
        _SearchTable(agent, ("agent",), (agent.id, agent.display_name, agent.description, agent.allowed_object_types,
                                         agent.allowed_actions), _named(agent),
                     lambda row, kind, extra: (
                         row.description or "Agent", f"/agents/{row.id}",
                         {"allowed_object_types": row.allowed_object_types or [], "allowed_actions": row.allowed_actions or []})),
        # Events and incidents are scoped like every other kind, by the project the row is
        # filed under, not a project named in the payload (GOAL_FOUNDATIONS A5).
        _SearchTable(event, ("event",), (event.id, event.project_id, event.source, event.event_type, event.severity,
                                         event.status, event.title, event.message, event.subject_type, event.subject_id,
                                         event.object_type_id, event.object_id, event.payload),
                     func.coalesce(event.title, ""), lambda row, kind, extra: (
                         f"{row.source} {row.event_type} {row.severity}", f"/events/{row.id}", _event_dict(row))),
        _SearchTable(incident, ("incident",), (incident.id, incident.project_id, incident.display_name, incident.description,
                                               incident.severity, incident.status, incident.owner, incident.linked_objects,
                                               incident.alert_ids, incident.approval_ids, incident.runbook_execution_ids,
                                               incident.timeline),
                     func.coalesce(incident.display_name, ""), lambda row, kind, extra: (
                         f"{row.severity} {row.status}", f"/ops/incidents/{row.id}", ops_control._incident_dict(row))),
        _SearchTable(inquiry, ("investigation",), (inquiry.id, inquiry.display_name, inquiry.status, inquiry.object_refs),
                     func.coalesce(inquiry.display_name, ""), lambda row, kind, extra: (
                         f"{row.status} investigation", f"/investigations/{row.id}", {"object_refs": row.object_refs or []})),
        _SearchTable(objective, ("model",), (objective.id, objective.display_name, objective.problem_type,
                                             objective.target_field, objective.feature_fields),
                     func.coalesce(objective.display_name, ""), lambda row, kind, extra: (
                         f"{row.problem_type} objective", f"/modeling/objectives/{row.id}",
                         {"target_field": row.target_field, "feature_fields": row.feature_fields or []})),
        _SearchTable(graph, ("pipeline_graph",), (graph.id, graph.display_name, graph.description, graph.status),
                     _named(graph), lambda row, kind, extra: (
                         f"{row.status} pipeline graph", f"/pipeline-builder/graphs/{row.id}", {"status": row.status})),
        # The builders' artifacts that have a screen, in one statement. The types with none
        # (pipeline, ontology, platform_graph) are never read.
        _SearchTable(artifact, ("aip_logic", "entity_resolution", "investigation_graph", "workshop"),
                     (artifact.id, artifact.display_name, artifact.description, artifact.status), _named(artifact),
                     lambda row, kind, extra: (
                         f"{row.status} {kind.replace('_', ' ')}", f"/artifacts/{row.id}",
                         {"artifact_type": row.artifact_type, "status": row.status}),
                     kind_column=artifact.artifact_type),
    )
    for table in tables:
        if not hasattr(table.model, "project_id"):
            raise RuntimeError(f"search kinds {table.kinds} read {table.model.__name__}, which has no project_id")
    return tables


def _masked_object_table(table: _SearchTable, mask: property_masking.PropertyMask, dialect: str) -> _SearchTable:
    """The object table for a caller who may not read some properties (R16 of GOAL_REPAIR).

    A hit found by a masked value answers it as surely as a payload that shows it, and so does a
    title read from one: the masked keys leave what a term is matched against, and the title, as
    well as the payload. Built per request; the cached table is never changed.
    """
    obj = models.ObjectInstance
    masked = {str(type_id): sorted(fields) for type_id, fields in mask.by_type.items() if fields}
    branches = []
    for type_id, keys in sorted(masked.items()):
        if all(runtime._SAFE_FIELD.match(key) for key in keys):
            if dialect == "postgresql":
                scrubbed = obj.properties.op("-")(postgresql.array(keys, type_=Text))
            else:
                scrubbed = func.json_remove(obj.properties, *(f'$."{key}"' for key in keys))
        else:
            # A key no JSON path names safely: this type's properties are not matched at all, and
            # its objects are found by id, type and title.
            scrubbed = null()
        branches.append((obj.object_type_id == type_id, scrubbed))
    properties = case(*branches, else_=obj.properties)

    def readable(key: str) -> Any:
        value = obj.properties[key].as_string()
        hiding = sorted(type_id for type_id, keys in masked.items() if key in keys)
        return case((obj.object_type_id.in_(hiding), null()), else_=value) if hiding else value

    # A masked name falls to the title, and a masked title to the id, as an empty one does.
    title = cast(func.coalesce(func.nullif(readable("name"), ""), func.nullif(readable("title"), ""), obj.id), Text)
    return dataclasses.replace(table, fields=(obj.id, obj.object_type_id, properties, title), title=title)


def _search_kinds() -> Tuple[str, ...]:
    return tuple(kind for table in _search_tables() for kind in table.kinds)


def _asked_kinds(kinds: List[str]) -> List[str]:
    wanted = {kind.strip().lower() for kind in kinds if kind and kind.strip()}
    known = _search_kinds()
    unknown = sorted(wanted - set(known))
    if unknown:
        named = [f"{kind} ({_SEARCH_HELD_OUT[kind]})" if kind in _SEARCH_HELD_OUT else kind for kind in unknown]
        raise HTTPException(status_code=422, detail={
            "message": f"search does not answer kind(s): {'; '.join(named)}", "unknown": unknown})
    return [kind for kind in known if not wanted or kind in wanted]


def _search_app_url(kind: str, row: Any) -> Optional[str]:
    # Search opens an object type in Object Explorer, to its objects: routes.json's one
    # recorded exception. A kind no screen opens by URL has none.
    if kind == "object_type":
        return workspace_routes.workspace_href("object-explorer", type=row.id)
    if kind not in workspace_routes.KINDS:
        return None
    return workspace_routes.app_url(kind, row.id, **({"type": row.object_type_id} if kind == "object" else {}))


def _holds(field: Any, term: str, sqlite: bool) -> Any:
    """The field holds the (lowered) term, folded as Python folds it on both sides."""
    if sqlite:
        pattern = "%" + term.replace("/", "//").replace("%", "/%").replace("_", "/_") + "%"
        return func.search_fold(cast(field, Text)).like(pattern, escape="/")
    return cast(field, Text).icontains(term, autoescape=True)


def _search_score(table: _SearchTable, asked: List[str], terms: Counter, sqlite: bool) -> Tuple[Any, Any]:
    """The row's score and the predicate a row must meet, in SQL: the old formula, per term."""
    if not terms:
        return literal(1, Integer), None
    constant, parts, matches, always = 0, [], [], False
    for term, times in terms.items():
        hit = or_(*(_holds(field, term, sqlite) for field in table.fields))
        if table.kind_column is None:
            kind = table.kinds[0]
            if term in kind:
                # The kind's name was in the old text, so every row holds the term.
                constant += times * (10 + (5 if kind.startswith(term) else 0))
                always = True
            else:
                parts.append(case((hit, 10 * times), else_=0))
                matches.append(hit)
            continue
        named = [kind for kind in asked if term in kind]
        starts = [kind for kind in asked if kind.startswith(term)]
        held = or_(table.kind_column.in_(named), hit) if named else hit
        parts.append(case((held, 10 * times), else_=0))
        if starts:
            parts.append(case((table.kind_column.in_(starts), 5 * times), else_=0))
        matches.append(held)
    score = literal(constant, Integer)
    for part in parts:
        score = score + part
    return score, None if always else or_(*matches)


def _search(db: Session, q: str, kinds: List[str], limit: int, include_payload: bool,
            principal: production_auth.Principal, ensure_ops: bool) -> Dict[str, Any]:
    asked = _asked_kinds(kinds)
    terms = Counter(q.lower().split())
    if len(terms) > SEARCH_TERMS_MAX:
        raise HTTPException(status_code=422, detail={
            "message": f"q has {len(terms)} different words; search reads at most {SEARCH_TERMS_MAX}"})
    longest = max((len(term) for term in terms), default=0)
    if longest > SEARCH_TERM_LENGTH_MAX:
        raise HTTPException(status_code=422, detail={
            "message": f"a word in q is {longest} characters; search reads words of at most {SEARCH_TERM_LENGTH_MAX}"})
    limit = max(1, min(limit, 250))
    if ensure_ops and {"event", "incident"} & set(asked):
        ops_control._ensure_tables(db)
    # Postgres sorts text by its locale; the merge below sorts by code point, as SQLite does.
    dialect = db.get_bind().dialect.name
    collate, sqlite = dialect == "postgresql", dialect == "sqlite"

    def sort(column: Any) -> Any:
        return column.collate("C") if collate else column

    counts: Dict[str, int] = {kind: 0 for kind in asked}
    rows: List[Dict[str, Any]] = []
    tables, mask = _search_tables(), None
    if "object" in counts and not property_masking.can_view_sensitive(principal):
        # A cleared caller, the administrator among them, pays nothing for this.
        mask = property_masking.for_principal(db, principal, project_ids=tenancy.accessible_project_ids(
            db, semantic_scope.effective_principal(principal), "view"))
        if mask.empty:
            mask = None
        else:
            tables = tuple(_masked_object_table(table, mask, dialect) if table.model is models.ObjectInstance else table
                           for table in tables)
    for table in tables:
        here = [kind for kind in table.kinds if kind in counts]
        if not here:
            continue
        score, match = _search_score(table, here, terms, sqlite)
        score = score.label("score")
        # Counted in the page's own statement, over every match before the LIMIT: the same
        # snapshot as the rows, so a total can never be less than the rows it came with.
        if table.kind_column is None:
            tallies = [func.count().over().label("matched")]
        else:
            tallies = [func.sum(case((table.kind_column == kind, 1), else_=0)).over().label(f"matched_{n}")
                       for n, kind in enumerate(here)]
        try:
            base = semantic_scope.accessible_query(db, principal, table.model)
            if table.kind_column is not None:
                base = base.filter(table.kind_column.in_(here))
            if match is not None:
                base = base.filter(match)
            order = [score.desc(), *([sort(table.kind_column)] if table.kind_column is not None else []),
                     sort(table.title), sort(table.model.id)]
            extra = [table.extra] if table.extra is not None else []
            columns = [score, table.title.label("title"), *extra, *tallies]
            page = base.options(*table.options).add_columns(*columns).order_by(*order).limit(limit).all()
            if page:
                for kind, matched in zip(here, page[0][3 + len(extra):]):
                    counts[kind] = int(matched or 0)
        except OperationalError as error:
            # A table this database has not created holds nothing. Anything else is an error,
            # not a zero: a count that hid one would be the untruth this replaced.
            db.rollback()
            if "no such table" not in str(error.orig).lower():
                raise
            continue
        for item in page:
            entity, kind = item[0], (item[0].artifact_type if table.kind_column is not None else here[0])
            subtitle, url, payload = table.shape(entity, kind, item[3] if table.extra is not None else None)
            row = {"kind": kind, "id": entity.id, "title": str(item[2]), "subtitle": subtitle, "url": url,
                   "app_url": _search_app_url(kind, entity), "project_id": entity.project_id, "score": int(item[1])}
            if include_payload:
                row["payload"] = mask.object(payload) if mask is not None and kind == "object" else payload
            rows.append(row)
    rows.sort(key=lambda row: (-row["score"], row["kind"], row["title"], row["id"]))
    results = rows[:limit]
    return {"query": q, "count": len(results), "total": sum(counts.values()), "counts": counts, "results": results}


def _policy_matches(rule: PolicyRule, req: PolicyEvaluateRequest) -> bool:
    if not rule.active:
        return False
    if rule.principal and rule.principal != req.principal:
        return False
    if rule.action and rule.action != req.action:
        return False
    if rule.resource_kind and rule.resource_kind != req.resource_kind:
        return False
    if rule.resource_id and rule.resource_id != req.resource_id:
        return False
    if rule.object_type_id and rule.object_type_id != req.object_type_id:
        return False
    if rule.purpose and rule.purpose != req.purpose:
        return False
    data = {
        "principal": req.principal,
        "action": req.action,
        "resource_kind": req.resource_kind,
        "resource_id": req.resource_id,
        "object_type_id": req.object_type_id,
        "purpose": req.purpose,
        "context": req.context or {},
    }
    return _matches_expression(data, rule.condition or {})


def _candidate_policy_rules(db: Session, req: PolicyEvaluateRequest) -> List[PolicyRule]:
    """The active rules that can match ``req``: each scope column empty or equal to the request's
    value, the test ``_policy_matches`` makes first, asked of SQL (R18 of GOAL_REPAIR_2026-08-23).
    Every rule ``_policy_matches`` accepts is among them; the condition is still read there."""
    R = PolicyRule
    return db.query(R).filter(
        R.active == True,  # noqa: E712
        or_(R.principal.is_(None), R.principal == "", R.principal == req.principal),
        or_(R.action.is_(None), R.action == "", R.action == req.action),
        or_(R.resource_kind.is_(None), R.resource_kind == "", R.resource_kind == req.resource_kind),
        or_(R.resource_id.is_(None), R.resource_id == "", R.resource_id == req.resource_id),
        or_(R.object_type_id.is_(None), R.object_type_id == "", R.object_type_id == req.object_type_id),
        or_(R.purpose.is_(None), R.purpose == "", R.purpose == req.purpose),
    ).all()


def _evaluate_policy_rules(rules: List[PolicyRule], req: PolicyEvaluateRequest) -> Dict[str, Any]:
    matched = sorted([rule for rule in rules if _policy_matches(rule, req)], key=lambda item: (item.priority, item.id))
    masks: List[str] = []
    row_filter: Dict[str, Any] = {}
    approval: Dict[str, Any] = {}
    denied_by: List[str] = []
    allowed_by: List[str] = []
    break_glass_used = False
    break_glass_rules: List[str] = []

    for rule in matched:
        effect = rule.effect.upper()
        if effect == "ALLOW":
            allowed_by.append(rule.id)
        elif effect == "DENY":
            if req.break_glass_reason and rule.break_glass_allowed:
                break_glass_used = True
                break_glass_rules.append(rule.id)
            else:
                denied_by.append(rule.id)
        elif effect == "MASK":
            for prop in rule.mask_properties or []:
                if prop not in masks:
                    masks.append(prop)
        elif effect == "ROW_FILTER":
            row_filter.update(rule.row_filter or {})
        elif effect == "REQUIRE_APPROVAL":
            approval = {
                **(rule.approval or {}),
                "required": True,
                "rule_id": rule.id,
                "reason": (rule.approval or {}).get("reason") or rule.description or rule.display_name,
            }

    allowed = not denied_by
    decision = "DENY" if denied_by else "ALLOW"
    if approval:
        decision = "REQUIRE_APPROVAL" if allowed else decision
    if masks and allowed and decision == "ALLOW":
        decision = "ALLOW_WITH_MASKS"
    if break_glass_used and allowed:
        decision = f"{decision}_BREAK_GLASS"

    if denied_by:
        explanation = f"Denied by policy rule(s): {', '.join(denied_by)}."
    elif approval:
        explanation = f"Allowed conditionally; approval required by policy rule {approval['rule_id']}."
    elif masks or row_filter:
        explanation = "Allowed with masking or row filters."
    elif allowed_by:
        explanation = f"Allowed by policy rule(s): {', '.join(allowed_by)}."
    else:
        explanation = "Allowed by default; no active policy rule denied the request."

    return {
        "decision": decision,
        "allowed": allowed,
        "matched_rule_ids": [rule.id for rule in matched],
        "masks": masks,
        "row_filter": row_filter,
        "approval": approval,
        "break_glass": {
            "used": break_glass_used,
            "reason": req.break_glass_reason,
            "rule_ids": break_glass_rules,
        },
        "explanation": explanation,
    }


def _persist_policy_decision(db: Session, req: PolicyEvaluateRequest, result: Dict[str, Any]) -> PolicyDecisionLog:
    row = PolicyDecisionLog(
        id=_new_id("policy_decision"),
        principal=req.principal,
        action=req.action,
        resource_kind=req.resource_kind,
        resource_id=req.resource_id,
        decision=result["decision"],
        allowed=bool(result["allowed"]),
        matched_rule_ids=result.get("matched_rule_ids") or [],
        masks=result.get("masks") or [],
        row_filter=result.get("row_filter") or {},
        approval=result.get("approval") or {},
        break_glass=result.get("break_glass") or {},
        explanation=result.get("explanation") or "",
        context={
            "object_type_id": req.object_type_id,
            "purpose": req.purpose,
            "context": req.context or {},
        },
        created_at=_now(),
    )
    db.add(row)
    _audit(db, "policy.decision.evaluated", "policy_decision", row.id, _decision_dict(row), actor=req.principal)
    ops_control.record_ops_event(
        db,
        source="policy",
        event_type="policy.decision.evaluated",
        severity="high" if not row.allowed else "info",
        title=f"Policy {row.decision} for {req.action} on {req.resource_kind}",
        subject_type="policy_decision",
        subject_id=row.id,
        payload=_decision_dict(row),
        evaluate_alerts=True,
    )
    return row


def _timeline_row(kind: str, row_id: str, title: str, created_at: Optional[int], payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "kind": kind,
        "id": row_id,
        "title": title,
        "created_at": created_at or 0,
        "payload": payload,
    }


def _build_timeline(db: Session, principal: production_auth.Principal, *, subject_type: Optional[str], subject_id: Optional[str], object_type_id: Optional[str], object_id: Optional[str], limit: int) -> Dict[str, Any]:
    """Events, audit rows, snapshots and incidents about a subject, as the caller may read them.

    Each source is kept to the caller's projects: ops events, snapshots and incidents by
    their project column, audit rows by the project their payload names (an administrator
    also reads platform rows). A snapshot's properties are masked for a caller without
    `view_sensitive`, as the object itself is.
    """
    from . import audit_ops

    principal = semantic_scope.effective_principal(principal)
    rows: List[Dict[str, Any]] = []
    ops_control._ensure_tables(db)
    bound = max(1, min(limit, 500))

    q_events = semantic_scope.accessible_query(db, principal, ops_control.OpsEvent)
    if subject_type:
        q_events = q_events.filter(ops_control.OpsEvent.subject_type == subject_type)
    if subject_id:
        q_events = q_events.filter(ops_control.OpsEvent.subject_id == subject_id)
    if object_type_id:
        q_events = q_events.filter(ops_control.OpsEvent.object_type_id == object_type_id)
    if object_id:
        q_events = q_events.filter(ops_control.OpsEvent.object_id == object_id)
    for event in q_events.order_by(ops_control.OpsEvent.created_at.desc()).limit(bound).all():
        rows.append(_timeline_row("ops_event", event.id, event.title, event.created_at, _event_dict(event)))

    q_audit = db.query(models_action.AuditLog)
    if subject_type:
        q_audit = q_audit.filter(models_action.AuditLog.subject_type == subject_type)
    if subject_id:
        q_audit = q_audit.filter(models_action.AuditLog.subject_id == subject_id)
    q_audit = q_audit.order_by(models_action.AuditLog.created_at.desc(), models_action.AuditLog.id.desc())
    for audit in audit_ops.readable_rows(db, principal, q_audit, bound):
        rows.append(_timeline_row("audit_log", audit.id, audit.event_type, audit.created_at, {
            "actor": audit.actor,
            "event_type": audit.event_type,
            "subject_type": audit.subject_type,
            "subject_id": audit.subject_id,
            "payload": audit.payload or {},
        }))

    if object_type_id and object_id:
        try:
            from . import decision_intelligence
            decision_intelligence.ObjectSnapshot.__table__.create(bind=db.get_bind(), checkfirst=True)
            snapshots = semantic_scope.accessible_query(db, principal, decision_intelligence.ObjectSnapshot).filter(
                decision_intelligence.ObjectSnapshot.object_type_id == object_type_id,
                decision_intelligence.ObjectSnapshot.object_id == object_id,
            ).order_by(decision_intelligence.ObjectSnapshot.created_at.desc()).limit(bound).all()
            mask = property_masking.for_principal(
                db, principal,
                project_ids=sorted({snapshot.project_id for snapshot in snapshots}) or None,
                object_type_ids=[object_type_id],
            )
            for snapshot in snapshots:
                rows.append(_timeline_row("object_snapshot", snapshot.id, snapshot.event_type, snapshot.created_at, {
                    "object_type_id": snapshot.object_type_id,
                    "object_id": snapshot.object_id,
                    "seq": snapshot.seq,
                    "actor": snapshot.actor,
                    "properties": mask.properties(object_type_id, snapshot.properties or {}),
                    "lineage": snapshot.lineage or {},
                }))
        except OperationalError:
            db.rollback()

        for incident in semantic_scope.accessible_query(db, principal, ops_control.Incident).all():
            linked = incident.linked_objects or []
            if any(ref.get("object_type_id") == object_type_id and ref.get("object_id") == object_id for ref in linked):
                rows.append(_timeline_row("incident", incident.id, incident.display_name, incident.created_at, ops_control._incident_dict(incident)))

    rows.sort(key=lambda item: (item["created_at"], item["kind"], item["id"]), reverse=True)
    return {
        "count": min(len(rows), max(1, limit)),
        "timeline": rows[: max(1, min(limit, 500))],
        "filters": {
            "subject_type": subject_type,
            "subject_id": subject_id,
            "object_type_id": object_type_id,
            "object_id": object_id,
        },
    }


def _graph_overview(db: Session, limit: int, principal: Optional[production_auth.Principal] = None) -> Dict[str, Any]:
    nodes: Dict[str, Dict[str, Any]] = {}
    edges: List[Dict[str, Any]] = []

    def add_node(kind: str, node_id: str, label: str, payload: Optional[Dict[str, Any]] = None) -> None:
        key = f"{kind}:{node_id}"
        nodes[key] = {"id": key, "kind": kind, "resource_id": node_id, "label": label, "payload": payload or {}}

    def add_edge(source: str, target: str, kind: str, label: Optional[str] = None) -> None:
        if source in nodes and target in nodes:
            edges.append({"source": source, "target": target, "kind": kind, "label": label or kind})

    # Each kind is loaded up to `limit`, and how many there are is kept beside it, so the screen
    # can say which kinds it drew only part of. Below the limit the rows loaded are all of them,
    # so the count runs only when a kind reached it.
    totals: Dict[str, int] = {}
    loaded: Dict[str, int] = {}

    def window(kind: str, query: Any) -> List[Any]:
        rows = query.limit(limit).all()
        loaded[kind] = len(rows)
        totals[kind] = len(rows) if len(rows) < limit else query.count()
        return rows

    for ot in window("object_type", semantic_scope.accessible_query(db, principal, models.ObjectType)):
        add_node("object_type", ot.id, ot.display_name or ot.id)
    visible_objects = window("object", semantic_scope.accessible_query(db, principal, models.ObjectInstance))
    visible_object_ids = {obj.id for obj in visible_objects}
    # A node's label is the object's name, then its title, then its id, skipping a value masked for
    # this reader, as an investigation graph labels its nodes.
    mask = property_masking.for_principal(db, semantic_scope.effective_principal(principal))
    for obj in visible_objects:
        props = obj.properties or {}
        label = next((props.get(field) for field in ("name", "title")
                      if props.get(field) and not mask.is_masked(obj.object_type_id, field)), None) or obj.id
        add_node("object", obj.id, str(label), {"object_type_id": obj.object_type_id})
        add_edge(f"object_type:{obj.object_type_id}", f"object:{obj.id}", "has_instance")
        if obj.source_asset_id:
            add_node("dataset", obj.source_asset_id, obj.source_asset_id)
            add_edge(f"dataset:{obj.source_asset_id}", f"object:{obj.id}", "hydrates")
    for link in window("object_link", semantic_scope.accessible_query(db, principal, models.LinkInstance)):
        add_edge(f"object:{link.source_object_id}", f"object:{link.target_object_id}", "object_link", link.link_type_id)
    for asset in window("data_asset", semantic_scope.accessible_query(db, principal, models.DataAsset)):
        add_node("dataset", asset.id, asset.display_name or asset.id, {"kind": asset.kind})
    for pipeline in window("pipeline", semantic_scope.accessible_query(db, principal, models.PipelineDefinition)):
        add_node("pipeline", pipeline.id, pipeline.display_name or pipeline.id)
        add_node("dataset", pipeline.input_asset_id, pipeline.input_asset_id)
        add_edge(f"dataset:{pipeline.input_asset_id}", f"pipeline:{pipeline.id}", "pipeline_input")
        if pipeline.output_asset_id:
            add_node("dataset", pipeline.output_asset_id, pipeline.output_asset_id)
            add_edge(f"pipeline:{pipeline.id}", f"dataset:{pipeline.output_asset_id}", "pipeline_output")
    ops_control._ensure_tables(db)
    accessible_projects = tenancy.accessible_project_ids(db, semantic_scope.effective_principal(principal), "view")
    incident_query = db.query(ops_control.Incident)
    if accessible_projects is None:
        incidents = window("incident", incident_query)
    else:
        # A scoped viewer sees an incident only when it links an object they loaded. The limit
        # was applied before that rule, so fewer showed than they could see; every incident is
        # read now, the visible ones kept up to the limit and all of them counted.
        incidents, visible = [], 0
        for incident in incident_query.yield_per(500):
            linked_ids = {str(ref.get("object_id")) for ref in (incident.linked_objects or []) if ref.get("object_id")}
            if not linked_ids or not linked_ids.intersection(visible_object_ids):
                continue
            visible += 1
            if len(incidents) < limit:
                incidents.append(incident)
        loaded["incident"], totals["incident"] = len(incidents), visible
    for incident in incidents:
        add_node("incident", incident.id, incident.display_name, {"severity": incident.severity, "status": incident.status})
        for ref in incident.linked_objects or []:
            add_edge(f"incident:{incident.id}", f"object:{ref.get('object_id')}", "incident_object")

    return {
        "node_count": len(nodes),
        "edge_count": len(edges),
        "nodes": list(nodes.values()),
        # Every edge between loaded nodes. The list was cut at three times the limit in the
        # order edges were added, so links, pipeline and incident edges went first, and a
        # pipeline's connections could be empty under any count beside them.
        "edges": edges,
        "summary": dict(Counter(node["kind"] for node in nodes.values())),
        "limit": limit,
        "totals": totals,
        "loaded": loaded,
    }


@router.post("/events/publish")
def publish_event(body: EventPublishRequest, db: Session = Depends(get_db),
                  principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    _ensure_tables(db)
    named_project = (body.payload or {}).get("project_id")
    if named_project:
        # The payload's project decides where the event is kept and whose live webhooks hear it,
        # so the caller must be able to publish there.
        semantic_scope.assert_project(db, principal, str(named_project), "execute")
    event = ops_control.record_ops_event(
        db,
        source=body.source,
        event_type=body.event_type,
        severity=body.severity,
        title=body.title,
        message=body.message,
        subject_type=body.subject_type,
        subject_id=body.subject_id,
        object_type_id=body.object_type_id,
        object_id=body.object_id,
        payload=body.payload,
        status=body.status,
        evaluate_alerts=body.evaluate_alerts,
    )
    _audit(db, "platform.event.published", "ops_event", event.id, _event_dict(event))
    db.commit()
    return _event_dict(event)


@router.get("/events")
def list_platform_events(
    source: Optional[str] = None,
    event_type: Optional[str] = None,
    severity: Optional[str] = None,
    status: Optional[str] = None,
    subject_type: Optional[str] = None,
    subject_id: Optional[str] = None,
    object_type_id: Optional[str] = None,
    object_id: Optional[str] = None,
    limit: int = Query(100, ge=1, le=1000),
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    _ensure_tables(db)
    q = semantic_scope.accessible_query(db, principal, ops_control.OpsEvent)
    for field, value in {
        "source": source,
        "event_type": event_type,
        "severity": severity,
        "status": status,
        "subject_type": subject_type,
        "subject_id": subject_id,
        "object_type_id": object_type_id,
        "object_id": object_id,
    }.items():
        if value is not None:
            q = q.filter(getattr(ops_control.OpsEvent, field) == value)
    rows = q.order_by(ops_control.OpsEvent.created_at.desc()).limit(limit).all()
    return {"count": len(rows), "events": [_event_dict(row) for row in rows]}


@router.get("/events/summary")
def events_summary(db: Session = Depends(get_db),
                   principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    # Counted in one grouped query, and only the ten shown are read, so the summary holds at
    # most ten events however many the caller can see.
    event = ops_control.OpsEvent
    visible = semantic_scope.accessible_query(db, principal, event)
    by_source: Counter = Counter()
    by_severity: Counter = Counter()
    by_status: Counter = Counter()
    for source, severity, status, count in (visible.with_entities(event.source, event.severity, event.status, func.count())
                                            .group_by(event.source, event.severity, event.status).all()):
        by_source[source] += count
        by_severity[severity] += count
        by_status[status] += count
    latest = visible.order_by(event.created_at.desc(), event.id).limit(10).all()
    return {
        "total": sum(by_source.values()),
        "by_source": dict(by_source),
        "by_severity": dict(by_severity),
        "by_status": dict(by_status),
        "latest": [_event_dict(row) for row in latest],
    }


def _subscription_for(db: Session, principal: production_auth.Principal, subscription_id: str,
                      permission: str) -> EventSubscription:
    """A subscription belongs to its project. One made before migration 0062 has none and is
    reachable only by a principal who holds every project."""
    principal = semantic_scope.effective_principal(principal)
    sub = db.get(EventSubscription, subscription_id)
    if not sub:
        raise HTTPException(status_code=404, detail=f"EventSubscription '{subscription_id}' not found")
    if sub.project_id is None:
        if tenancy.accessible_project_ids(db, principal, permission) is not None:
            raise HTTPException(status_code=403, detail="This event subscription is not assigned to a project")
        return sub
    semantic_scope.assert_project(db, principal, sub.project_id, permission)
    return sub


def _check_webhook_target(db: Session, target: Dict[str, Any], project_id: str) -> None:
    """A target `{"type": "webhook", "webhook_id": ...}` must name a webhook of the same project.
    One with no `webhook_id` is accepted as before and only read by `evaluate`.
    When that webhook is live, matching events are pushed to it as they are written (A3);
    otherwise the subscription is read by `evaluate`, as before."""
    if not isinstance(target, dict) or target.get("type") != "webhook":
        return
    from . import webhooks_ops
    webhook_id = webhooks_ops.subscription_webhook_id(target)
    if webhook_id is None:
        return  # names no webhook of ours: pull only, as before
    hook = db.query(webhooks_ops.WhWebhook).filter(
        webhooks_ops.WhWebhook.id == webhook_id, webhooks_ops.WhWebhook.project_id == project_id).first()
    if hook is None:
        raise HTTPException(status_code=422, detail="The target webhook must belong to the subscription's project")


@router.post("/events/subscriptions", status_code=201)
def create_event_subscription(body: EventSubscriptionCreate, db: Session = Depends(get_db),
                              principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    """A subscription watches one project's events, and making one needs `edit` there."""
    _ensure_tables(db)
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    sub_id = body.id or _new_id("event_sub")
    if db.get(EventSubscription, sub_id):
        raise HTTPException(status_code=400, detail="EventSubscription already exists")
    _check_webhook_target(db, body.target, body.project_id)
    now = _now()
    row = EventSubscription(
        id=sub_id,
        project_id=body.project_id,
        display_name=body.display_name,
        description=body.description,
        filters=body.filters,
        target=body.target,
        active=body.active,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    _audit(db, "platform.event_subscription.created", "event_subscription", sub_id, _subscription_dict(row),
           actor=semantic_scope.principal_id(principal))
    db.commit()
    return _subscription_dict(row)


@router.get("/events/subscriptions")
def list_event_subscriptions(db: Session = Depends(get_db),
                             principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    projects = semantic_scope.visible_projects(db, principal)
    query = db.query(EventSubscription)
    if projects is not None:
        query = (query.filter(EventSubscription.project_id.in_(projects)) if projects
                 else query.filter(EventSubscription.id == "__none__"))
    rows = query.order_by(EventSubscription.updated_at.desc()).all()
    return {"count": len(rows), "subscriptions": [_subscription_dict(row) for row in rows]}


class SubscriptionProjectAssign(BaseModel):
    project_id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


@router.post("/events/subscriptions/{subscription_id}/project")
def assign_event_subscription_project(subscription_id: str, body: SubscriptionProjectAssign,
                                      db: Session = Depends(get_db),
                                      principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    """Move a subscription, or give an unassigned one a project: `edit` on it and on the target."""
    _ensure_tables(db)
    sub = _subscription_for(db, principal, subscription_id, "edit")
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    previous = sub.project_id
    sub.project_id = body.project_id
    sub.updated_at = _now()
    _audit(db, "platform.event_subscription.project_assigned", "event_subscription", sub.id,
           {"from": previous, "to": body.project_id, "project_id": body.project_id},
           actor=semantic_scope.principal_id(principal))
    db.commit()
    return _subscription_dict(sub)


@router.post("/events/subscriptions/{subscription_id}/evaluate")
def evaluate_event_subscription(subscription_id: str, limit: int = Query(100, ge=1, le=1000),
                                db: Session = Depends(get_db),
                                principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    """Match the subscription against the latest events of its own project only: the read took
    every tenant's latest events before, so a subscription with no filters returned them all."""
    _ensure_tables(db)
    sub = _subscription_for(db, principal, subscription_id, "view")
    query = db.query(ops_control.OpsEvent)
    if sub.project_id is not None:
        query = query.filter(ops_control.OpsEvent.project_id == sub.project_id)
    events = [_event_dict(row) for row in query.order_by(ops_control.OpsEvent.created_at.desc()).limit(limit).all()]
    matches = [event for event in events if _matches_event_filters(event, sub.filters or {})]
    return {"subscription": _subscription_dict(sub), "match_count": len(matches), "events": matches}


@router.post("/search/query")
def search_query(body: SearchRequest, db: Session = Depends(get_db),
                 principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    return _search(db, body.q, body.kinds, body.limit, body.include_payload, principal, ensure_ops=False)


@router.get("/search")
def search_get(q: str = "", kind: List[str] = Query(default=[]), limit: int = Query(25, ge=1, le=250),
               mode: Literal["substring", "semantic"] = "substring", project_id: Optional[str] = None,
               db: Session = Depends(get_db),
               principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    """`count` is the rows returned; `total` and `counts` are every match, counted before the cut.
    `kind` repeats (`?kind=dataset&kind=object`), and a kind search does not answer is a 422.
    `mode=semantic` with `project_id` ranks that project's object types, objects and readable
    content-source passages by the project's embedding model (app/semantic_search.py)."""
    if mode == "semantic":
        from . import semantic_search

        return semantic_search.search(db, principal, q, kind, limit, project_id)
    return _search(db, q, kind, limit, False, principal, ensure_ops=True)


# What a favorite can name (GOAL_HOME H13a, decision FH): an app of the registry. Another kind joins with
# the star on the screen that names it (O17's object types): one entry here and one branch in `_visible`.
FAVORITE_KINDS = ("app",)


def _visible(kind: str, target: str) -> bool:
    """Whether a favorite names something this principal can open now: an app the registry lists."""
    return kind == "app" and target in workspace_routes.APPS


def _favorites(db: Session, principal: production_auth.Principal) -> Dict[str, Any]:
    """In the order starred. Only apps the registry lists are asked for, so the registry bounds the read
    and nothing is cut; a favorite of an app gone from it is left out, and kept."""
    apps = sorted(workspace_routes.APPS)
    stored = (db.query(PrincipalFavorite.kind, PrincipalFavorite.target_id)
              .filter(PrincipalFavorite.principal_id == semantic_scope.principal_id(principal),
                      PrincipalFavorite.kind == "app", PrincipalFavorite.target_id.in_(apps))
              .order_by(PrincipalFavorite.id).limit(len(apps)).all())
    rows = [{"kind": kind, "id": target, "app_url": workspace_routes.workspace_href(target)} for kind, target in stored]
    return {"count": len(rows), "favorites": rows}


@router.get("/ui-state/favorites")
def favorites_get(principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
                  db: Session = Depends(get_db)):
    """The signed-in principal's favorites (GOAL_HOME H13a): the apps they starred, in the order starred."""
    return _favorites(db, principal)


@router.put("/ui-state/favorites")
def favorites_put(body: FavoriteWrite,
                  principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
                  db: Session = Depends(get_db)):
    """Star or unstar one app for the caller, idempotently; answers the list, so every answer feeds one store."""
    who = semantic_scope.principal_id(principal)
    row = (db.query(PrincipalFavorite)
           .filter(PrincipalFavorite.principal_id == who, PrincipalFavorite.kind == body.kind,
                   PrincipalFavorite.target_id == body.id).first())
    if not body.starred and row:
        db.delete(row)
        db.commit()
    elif body.starred and not row:
        if not _visible(body.kind, body.id):
            raise HTTPException(status_code=404, detail=f"No app '{body.id}' to favorite")
        db.add(PrincipalFavorite(principal_id=who, kind=body.kind, target_id=body.id))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()  # the same star from another tab in the same moment: starred either way
    return _favorites(db, principal)


@router.get("/search/commands")
def search_commands():
    commands = [
        {"id": "open-search", "title": "Open Search Workspace", "route": "/workspace/search", "category": "navigation"},
        {"id": "open-graph", "title": "Open Graph Workspace", "route": "/workspace/graph", "category": "navigation"},
        {"id": "open-ops", "title": "Open Ops Control Plane", "route": "/workspace/ops", "category": "navigation"},
        {"id": "open-decision", "title": "Open Decision Intelligence", "route": "/workspace/decision", "category": "navigation"},
        {"id": "open-map", "title": "Open Map Workspace", "route": "/workspace/map", "category": "navigation"},
        {"id": "evaluate-alerts", "title": "Evaluate Alert Rules", "route": "/ops/alerts/evaluate", "category": "operation"},
        {"id": "validate-ontology", "title": "Validate Ontology", "route": "/ontology/validate", "category": "operation"},
    ]
    return {"count": len(commands), "commands": commands}


@router.post("/policies", status_code=201)
def create_policy(body: PolicyRuleCreate, db: Session = Depends(get_db),
                  principal: production_auth.Principal = Depends(production_auth.require_permission("administer"))):
    _ensure_tables(db)
    effect = body.effect.upper()
    if effect not in POLICY_EFFECTS:
        raise HTTPException(status_code=422, detail=f"effect must be one of {sorted(POLICY_EFFECTS)}")
    policy_id = body.id or _new_id("policy")
    if db.get(PolicyRule, policy_id):
        raise HTTPException(status_code=400, detail="PolicyRule already exists")
    now = _now()
    row = PolicyRule(
        id=policy_id,
        display_name=body.display_name,
        description=body.description,
        effect=effect,
        principal=body.principal,
        action=body.action,
        resource_kind=body.resource_kind,
        resource_id=body.resource_id,
        object_type_id=body.object_type_id,
        purpose=body.purpose,
        condition=body.condition,
        mask_properties=body.mask_properties,
        row_filter=body.row_filter,
        approval=body.approval,
        break_glass_allowed=body.break_glass_allowed,
        priority=body.priority,
        active=body.active,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    _audit(db, "policy.rule.created", "policy_rule", row.id, _policy_dict(row))
    db.commit()
    return _policy_dict(row)


@router.get("/policies", dependencies=[Depends(production_auth.require_permission("view"))])
def list_policies(active: Optional[bool] = None, db: Session = Depends(get_db)):
    _ensure_tables(db)
    q = db.query(PolicyRule)
    if active is not None:
        q = q.filter(PolicyRule.active == active)
    rows = q.order_by(PolicyRule.priority.asc(), PolicyRule.created_at.desc()).all()
    return {"count": len(rows), "policies": [_policy_dict(row) for row in rows]}


@router.patch("/policies/{policy_id}")
def patch_policy(policy_id: str, body: PolicyRulePatch, db: Session = Depends(get_db),
                  principal: production_auth.Principal = Depends(production_auth.require_permission("administer"))):
    _ensure_tables(db)
    row = db.get(PolicyRule, policy_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"PolicyRule '{policy_id}' not found")
    patch = body.model_dump(exclude_unset=True)
    if "effect" in patch and patch["effect"] is not None:
        patch["effect"] = patch["effect"].upper()
        if patch["effect"] not in POLICY_EFFECTS:
            raise HTTPException(status_code=422, detail=f"effect must be one of {sorted(POLICY_EFFECTS)}")
    for field, value in patch.items():
        setattr(row, field, value)
    if patch:
        row.updated_at = _now()
    db.commit()
    return _policy_dict(row)


@router.post("/policies/evaluate")
def evaluate_policy(body: PolicyEvaluateRequest, db: Session = Depends(get_db),
                  principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    rules = _candidate_policy_rules(db, body)
    result = _evaluate_policy_rules(rules, body)
    row = _persist_policy_decision(db, body, result)
    db.commit()
    return _decision_dict(row)


@router.post("/policies/simulate")
def simulate_policy(body: PolicySimulationRequest, db: Session = Depends(get_db),
                  principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    existing = _candidate_policy_rules(db, body)
    now = _now()
    hypothetical: List[PolicyRule] = []
    for index, rule in enumerate(body.hypothetical_rules):
        effect = rule.effect.upper()
        if effect not in POLICY_EFFECTS:
            raise HTTPException(status_code=422, detail=f"effect must be one of {sorted(POLICY_EFFECTS)}")
        hypothetical.append(PolicyRule(
            id=rule.id or f"hypothetical_{index}",
            display_name=rule.display_name,
            description=rule.description,
            effect=effect,
            principal=rule.principal,
            action=rule.action,
            resource_kind=rule.resource_kind,
            resource_id=rule.resource_id,
            object_type_id=rule.object_type_id,
            purpose=rule.purpose,
            condition=rule.condition,
            mask_properties=rule.mask_properties,
            row_filter=rule.row_filter,
            approval=rule.approval,
            break_glass_allowed=rule.break_glass_allowed,
            priority=rule.priority,
            active=rule.active,
            created_at=now,
            updated_at=now,
        ))
    req = PolicyEvaluateRequest(**body.model_dump(exclude={"hypothetical_rules", "persist"}))
    result = _evaluate_policy_rules(existing + hypothetical, req)
    if body.persist:
        row = _persist_policy_decision(db, req, result)
        db.commit()
        return {"persisted": True, "decision": _decision_dict(row), "hypothetical_rule_count": len(hypothetical)}
    return {"persisted": False, "decision": result, "hypothetical_rule_count": len(hypothetical)}


@router.get("/policies/decisions", dependencies=[Depends(production_auth.require_permission("administer"))])
def list_policy_decisions(principal: Optional[str] = None, resource_kind: Optional[str] = None, limit: int = Query(100, ge=1, le=1000), db: Session = Depends(get_db)):
    _ensure_tables(db)
    q = db.query(PolicyDecisionLog)
    if principal:
        q = q.filter(PolicyDecisionLog.principal == principal)
    if resource_kind:
        q = q.filter(PolicyDecisionLog.resource_kind == resource_kind)
    rows = q.order_by(PolicyDecisionLog.created_at.desc()).limit(limit).all()
    return {"count": len(rows), "decisions": [_decision_dict(row) for row in rows]}


@router.get("/activity/timeline")
def activity_timeline(
    subject_type: Optional[str] = None,
    subject_id: Optional[str] = None,
    object_type_id: Optional[str] = None,
    object_id: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    _ensure_tables(db)
    return _build_timeline(db, principal, subject_type=subject_type, subject_id=subject_id, object_type_id=object_type_id, object_id=object_id, limit=limit)


@router.get("/activity/objects/{object_type_id}/{object_id}/timeline")
def object_activity_timeline(object_type_id: str, object_id: str, limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db),
                             principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    # An object in a project the caller cannot read is missing to them, as on the object routes.
    obj = db.get(models.ObjectInstance, object_id)
    if obj is not None and obj.object_type_id == object_type_id:
        projects = semantic_scope.visible_projects(db, principal)
        if projects is not None and obj.project_id not in projects:
            raise HTTPException(status_code=404, detail=f"Object '{object_id}' not found")
    return _build_timeline(db, principal, subject_type=None, subject_id=None, object_type_id=object_type_id, object_id=object_id, limit=limit)


@router.get("/graph/overview")
def graph_overview(limit: int = Query(200, ge=1, le=1000), db: Session = Depends(get_db),
                   principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    return _graph_overview(db, limit, principal)
