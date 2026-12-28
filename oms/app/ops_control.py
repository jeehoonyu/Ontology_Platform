"""
Local deterministic operational control plane.

This module provides an append-only operational event stream, alert rules,
incidents, runbooks, notifications, and SLA metadata. It is intentionally
bounded: runbook steps call local deterministic APIs and high-impact actions are
staged as approvals instead of mutating objects directly.
"""
from __future__ import annotations

import os
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import Boolean, Integer, JSON, String, case, func
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import models, models_action, production_auth, property_masking, semantic_scope, tenancy, workspace_routes
from .database import Base, get_db

router = APIRouter(tags=["ops_control"])


SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "warn": 2, "warning": 2, "high": 3, "error": 3, "critical": 4}


def severity_rank(value: Any, unknown: int) -> int:
    """The owner's ranking (GOAL_HONEST_UI N7d): `warning` ranks with `warn`, `error` with
    `high`. Words compare trimmed and lowercased; a word not in the map ranks `unknown`."""
    return SEVERITY_RANK.get(str(value or "").strip().lower(), unknown)


# An incident is open until it is resolved or closed. Operations used to count three statuses
# as open (OPEN, TRIAGE, INVESTIGATING) and the Command Center everything but CLOSED, so a
# RESOLVED incident was open on one screen and not the other, and a status neither list named
# was open only on the Command Center. Status is free text, so the definition names the two
# ways an incident ends and treats anything else as still open. Both screens read this, and
# `CLOSED_INCIDENT_STATUSES` in frontend/src/api/opsApi.ts mirrors it for the Resolve button;
# test_incident_open_definition.py holds the two equal.
CLOSED_INCIDENT_STATUSES = ("RESOLVED", "CLOSED")


def incident_is_open(status: Any) -> bool:
    return status not in CLOSED_INCIDENT_STATUSES


def open_incident_clause():
    """`incident_is_open`, as a filter on `Incident` for a query that counts in SQL."""
    return Incident.status.notin_(CLOSED_INCIDENT_STATUSES)


# A notification is unacknowledged until someone acknowledges it, whatever else its status says (a
# restored row can carry any): the inbox's count and /ops/summary's both read this clause, so the
# sidebar's Notifications row and Operations' metric cannot disagree (GOAL_HOME H8a).
ACKNOWLEDGED = "ACKED"


def unacknowledged_clause():
    return OpsNotification.status != ACKNOWLEDGED


def _inbox_query(db: Session, principal: production_auth.Principal, recipient: str = "workspace"):
    return semantic_scope.accessible_query(db, principal, OpsNotification).filter(OpsNotification.recipient == recipient)


def _subject_url(kind: Optional[str], subject_id: Optional[str], type_id: Optional[str] = None) -> Optional[str]:
    """The screen that opens a subject, where routes.json has a kind for it; else None."""
    entry = workspace_routes.KINDS.get(kind or "")
    if not entry or not subject_id or (entry.get("requires") and not type_id):
        return None
    return workspace_routes.app_url(kind, subject_id, **({"type": type_id} if entry.get("requires") else {}))


def _notification_links(db: Session, principal: production_auth.Principal, notes: List["OpsNotification"]) -> Dict[str, Optional[str]]:
    """Each notification's screen. An alert's is its object's, else its subject's where a screen
    opens that kind, read in one scoped statement for the page; a runbook's has none, so its title
    stays text. Alerts and runbooks are the only notifications anything writes."""
    alert_ids = sorted({note.subject_id for note in notes if note.subject_type == "alert" and note.subject_id})
    alerts = {alert.id: alert for alert in semantic_scope.accessible_query(db, principal, AlertEvent)
              .filter(AlertEvent.id.in_(alert_ids)).all()} if alert_ids else {}
    links: Dict[str, Optional[str]] = {}
    for note in notes:
        alert = alerts.get(note.subject_id) if note.subject_type == "alert" else None
        links[note.id] = ((_subject_url("object", alert.object_id, alert.object_type_id)
                           or _subject_url(alert.subject_type, alert.subject_id)) if alert else None)
    return links


def _now() -> int:
    return int(time.time())


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class OpsEvent(Base):
    __tablename__ = "ops_events"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    source: Mapped[str] = mapped_column(String, index=True)
    event_type: Mapped[str] = mapped_column(String, index=True)
    severity: Mapped[str] = mapped_column(String, default="info", index=True)
    status: Mapped[str] = mapped_column(String, default="OPEN", index=True)
    title: Mapped[str] = mapped_column(String)
    message: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    subject_type: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    subject_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    object_type_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    object_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer, index=True)


class AlertRule(Base):
    __tablename__ = "ops_alert_rules"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    display_name: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    source: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    event_type: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    min_severity: Mapped[str] = mapped_column(String, default="high")
    subject_type: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    object_type_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    expression: Mapped[dict] = mapped_column(JSON, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class AlertEvent(Base):
    __tablename__ = "ops_alert_events"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    rule_id: Mapped[str] = mapped_column(String, index=True)
    event_id: Mapped[str] = mapped_column(String, index=True)
    source: Mapped[str] = mapped_column(String, index=True)
    severity: Mapped[str] = mapped_column(String, default="high", index=True)
    status: Mapped[str] = mapped_column(String, default="OPEN", index=True)
    title: Mapped[str] = mapped_column(String)
    message: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    subject_type: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    subject_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    object_type_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    object_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class Incident(Base):
    __tablename__ = "ops_incidents"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    display_name: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    severity: Mapped[str] = mapped_column(String, default="medium", index=True)
    status: Mapped[str] = mapped_column(String, default="OPEN", index=True)
    owner: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    linked_objects: Mapped[list] = mapped_column(JSON, default=list)
    alert_ids: Mapped[list] = mapped_column(JSON, default=list)
    approval_ids: Mapped[list] = mapped_column(JSON, default=list)
    runbook_execution_ids: Mapped[list] = mapped_column(JSON, default=list)
    timeline: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class Runbook(Base):
    __tablename__ = "ops_runbooks"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    display_name: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    steps: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class RunbookExecution(Base):
    __tablename__ = "ops_runbook_executions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    runbook_id: Mapped[str] = mapped_column(String, index=True)
    incident_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    actor: Mapped[str] = mapped_column(String, default="workspace")
    status: Mapped[str] = mapped_column(String, default="RUNNING", index=True)
    inputs: Mapped[dict] = mapped_column(JSON, default=dict)
    step_results: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[int] = mapped_column(Integer)
    completed_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class OpsNotification(Base):
    __tablename__ = "ops_notifications"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    recipient: Mapped[str] = mapped_column(String, default="workspace", index=True)
    severity: Mapped[str] = mapped_column(String, default="info", index=True)
    title: Mapped[str] = mapped_column(String)
    message: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    source: Mapped[str] = mapped_column(String, default="ops", index=True)
    subject_type: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    subject_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, default="UNREAD", index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer)
    acknowledged_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class OpsSlaPolicy(Base):
    __tablename__ = "ops_sla_policies"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    display_name: Mapped[str] = mapped_column(String)
    scope: Mapped[dict] = mapped_column(JSON, default=dict)
    thresholds: Mapped[dict] = mapped_column(JSON, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class OpsEventIngest(BaseModel):
    project_id: str = "default"
    source: str
    event_type: str
    severity: str = "info"
    status: str = "OPEN"
    title: str
    message: Optional[str] = None
    subject_type: Optional[str] = None
    subject_id: Optional[str] = None
    object_type_id: Optional[str] = None
    object_id: Optional[str] = None
    payload: Dict[str, Any] = Field(default_factory=dict)


class AlertRuleCreate(BaseModel):
    id: Optional[str] = None
    project_id: str = "default"
    display_name: str
    description: Optional[str] = None
    source: Optional[str] = None
    event_type: Optional[str] = None
    min_severity: str = "high"
    subject_type: Optional[str] = None
    object_type_id: Optional[str] = None
    expression: Dict[str, Any] = Field(default_factory=dict)
    active: bool = True


class AlertRulePatch(BaseModel):
    display_name: Optional[str] = None
    description: Optional[str] = None
    source: Optional[str] = None
    event_type: Optional[str] = None
    min_severity: Optional[str] = None
    subject_type: Optional[str] = None
    object_type_id: Optional[str] = None
    expression: Optional[Dict[str, Any]] = None
    active: Optional[bool] = None


class AlertEvaluateRequest(BaseModel):
    source: Optional[str] = None
    event_type: Optional[str] = None
    status: Optional[str] = None
    limit: int = 500


class IncidentCreate(BaseModel):
    id: Optional[str] = None
    project_id: str = "default"
    display_name: str
    description: Optional[str] = None
    severity: str = "medium"
    status: str = "OPEN"
    owner: Optional[str] = None
    linked_objects: List[Dict[str, Any]] = Field(default_factory=list)
    alert_ids: List[str] = Field(default_factory=list)
    approval_ids: List[str] = Field(default_factory=list)


class IncidentPatch(BaseModel):
    display_name: Optional[str] = None
    description: Optional[str] = None
    severity: Optional[str] = None
    status: Optional[str] = None
    owner: Optional[str] = None


class IncidentLinkObject(BaseModel):
    object_type_id: str
    object_id: str
    label: Optional[str] = None
    reason: Optional[str] = None


class RunbookCreate(BaseModel):
    id: Optional[str] = None
    project_id: str = "default"
    display_name: str
    description: Optional[str] = None
    steps: List[Dict[str, Any]] = Field(default_factory=list)
    enabled: bool = True


class RunbookExecutionRequest(BaseModel):
    incident_id: Optional[str] = None
    inputs: Dict[str, Any] = Field(default_factory=dict)
    actor: str = "workspace"


def _audit(db: Session, event_type: str, subject_type: str, subject_id: str, payload: Dict[str, Any]) -> None:
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex,
        actor="ops",
        event_type=event_type,
        subject_type=subject_type,
        subject_id=subject_id,
        payload=payload,
    ))


def _event_dict(event: OpsEvent) -> Dict[str, Any]:
    return {
        "id": event.id,
        "project_id": event.project_id,
        "source": event.source,
        "event_type": event.event_type,
        "severity": event.severity,
        "status": event.status,
        "title": event.title,
        "message": event.message,
        "subject_type": event.subject_type,
        "subject_id": event.subject_id,
        "object_type_id": event.object_type_id,
        "object_id": event.object_id,
        "payload": event.payload or {},
        "created_at": event.created_at,
    }


def _rule_dict(rule: AlertRule) -> Dict[str, Any]:
    return {
        "id": rule.id,
        "project_id": rule.project_id,
        "display_name": rule.display_name,
        "description": rule.description,
        "source": rule.source,
        "event_type": rule.event_type,
        "min_severity": rule.min_severity,
        "subject_type": rule.subject_type,
        "object_type_id": rule.object_type_id,
        "expression": rule.expression or {},
        "active": rule.active,
        "created_at": rule.created_at,
        "updated_at": rule.updated_at,
    }


def _alert_dict(alert: AlertEvent) -> Dict[str, Any]:
    return {
        "id": alert.id,
        "project_id": alert.project_id,
        "rule_id": alert.rule_id,
        "event_id": alert.event_id,
        "source": alert.source,
        "severity": alert.severity,
        "status": alert.status,
        "title": alert.title,
        "message": alert.message,
        "subject_type": alert.subject_type,
        "subject_id": alert.subject_id,
        "object_type_id": alert.object_type_id,
        "object_id": alert.object_id,
        "payload": alert.payload or {},
        "created_at": alert.created_at,
        "updated_at": alert.updated_at,
    }


# The keys a linked-object reference keeps. A runbook step can hand `create_incident_inline` a
# whole query result (`"$objects.objects"`), with every property value; stored as it came, the
# incident routes then served those values, sensitive ones included, to anyone who could read
# the incident (R16 of GOAL_REPAIR_2026-08-23, PLAN_MIDTERM P9). An incident links objects; it
# does not copy them.
_OBJECT_REFERENCE_KEYS = ("object_type_id", "object_id", "id", "relationship", "role")


def _object_refs(linked_objects: Any) -> List[Dict[str, Any]]:
    return [{key: ref[key] for key in _OBJECT_REFERENCE_KEYS if key in ref}
            for ref in linked_objects or [] if isinstance(ref, dict)]


def _incident_dict(incident: Incident) -> Dict[str, Any]:
    return {
        "id": incident.id,
        "project_id": incident.project_id,
        "display_name": incident.display_name,
        "description": incident.description,
        "severity": incident.severity,
        "status": incident.status,
        "owner": incident.owner,
        "linked_objects": _object_refs(incident.linked_objects),
        "alert_ids": incident.alert_ids or [],
        "approval_ids": incident.approval_ids or [],
        "runbook_execution_ids": incident.runbook_execution_ids or [],
        "timeline": incident.timeline or [],
        "created_at": incident.created_at,
        "updated_at": incident.updated_at,
    }


def _runbook_dict(runbook: Runbook) -> Dict[str, Any]:
    return {
        "id": runbook.id,
        "project_id": runbook.project_id,
        "display_name": runbook.display_name,
        "description": runbook.description,
        "steps": runbook.steps or [],
        "enabled": runbook.enabled,
        "created_at": runbook.created_at,
        "updated_at": runbook.updated_at,
    }


def _execution_dict(execution: RunbookExecution) -> Dict[str, Any]:
    return {
        "id": execution.id,
        "project_id": execution.project_id,
        "runbook_id": execution.runbook_id,
        "incident_id": execution.incident_id,
        "actor": execution.actor,
        "status": execution.status,
        "inputs": execution.inputs or {},
        "step_results": execution.step_results or [],
        "created_at": execution.created_at,
        "completed_at": execution.completed_at,
    }


def _notification_dict(notification: OpsNotification) -> Dict[str, Any]:
    return {
        "id": notification.id,
        "project_id": notification.project_id,
        "recipient": notification.recipient,
        "severity": notification.severity,
        "title": notification.title,
        "message": notification.message,
        "source": notification.source,
        "subject_type": notification.subject_type,
        "subject_id": notification.subject_id,
        "status": notification.status,
        "payload": notification.payload or {},
        "created_at": notification.created_at,
        "acknowledged_at": notification.acknowledged_at,
    }


def _ensure_tables(db: Session) -> None:
    if os.getenv("APP_ENV", "").strip().lower() == "production":
        return
    for table in (
        OpsEvent.__table__,
        AlertRule.__table__,
        AlertEvent.__table__,
        Incident.__table__,
        Runbook.__table__,
        RunbookExecution.__table__,
        OpsNotification.__table__,
        OpsSlaPolicy.__table__,
    ):
        table.create(bind=db.get_bind(), checkfirst=True)


def _get_path(data: Dict[str, Any], field: str) -> Any:
    current: Any = data
    for part in str(field).split("."):
        if isinstance(current, dict):
            current = current.get(part)
        else:
            return None
    return current


def _compare(value: Any, op: str, expected: Any) -> bool:
    if op in {"eq", "=", "=="}:
        return value == expected
    if op in {"ne", "!="}:
        return value != expected
    if op == "contains":
        return str(expected).lower() in str(value).lower()
    if op == "not_null":
        return value is not None
    if op == "truthy":
        return bool(value)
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


def _matches_expression(event: OpsEvent, expression: Dict[str, Any]) -> bool:
    if not expression:
        return True
    if "all" in expression:
        return all(_matches_expression(event, item) for item in expression.get("all") or [])
    if "any" in expression:
        return any(_matches_expression(event, item) for item in expression.get("any") or [])
    event_payload = _event_dict(event)
    field = expression.get("field")
    if not field:
        return True
    value = _get_path(event_payload, field)
    return _compare(value, expression.get("op", "eq"), expression.get("value"))


def _matches_rule(event: OpsEvent, rule: AlertRule) -> bool:
    if not rule.active:
        return False
    if rule.source and rule.source != event.source:
        return False
    if rule.event_type and rule.event_type != event.event_type:
        return False
    if rule.subject_type and rule.subject_type != event.subject_type:
        return False
    if rule.object_type_id and rule.object_type_id != event.object_type_id:
        return False
    if severity_rank(event.severity, 0) < severity_rank(rule.min_severity, 3):
        return False
    return _matches_expression(event, rule.expression or {})


def _create_notification(
    db: Session,
    *,
    title: str,
    message: Optional[str] = None,
    severity: str = "info",
    source: str = "ops",
    subject_type: Optional[str] = None,
    subject_id: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
    recipient: str = "workspace",
    project_id: str = "default",
) -> OpsNotification:
    notification = OpsNotification(
        id=_new_id("note"),
        project_id=project_id,
        recipient=recipient,
        severity=severity,
        title=title,
        message=message,
        source=source,
        subject_type=subject_type,
        subject_id=subject_id,
        status="UNREAD",
        payload=payload or {},
        created_at=_now(),
    )
    db.add(notification)
    return notification


def _evaluate_alert_rules(db: Session, events: List[OpsEvent]) -> List[AlertEvent]:
    _ensure_tables(db)
    rules = db.query(AlertRule).filter(AlertRule.active == True).all()  # noqa: E712
    created: List[AlertEvent] = []
    now = _now()
    for event in events:
        for rule in rules:
            if rule.project_id != event.project_id:
                continue
            if not _matches_rule(event, rule):
                continue
            existing = (
                db.query(AlertEvent)
                .filter(AlertEvent.rule_id == rule.id, AlertEvent.event_id == event.id)
                .first()
            )
            if existing:
                continue
            alert = AlertEvent(
                id=_new_id("alert"),
                project_id=event.project_id,
                rule_id=rule.id,
                event_id=event.id,
                source=event.source,
                severity=event.severity,
                status="OPEN",
                title=f"{rule.display_name}: {event.title}",
                message=event.message,
                subject_type=event.subject_type,
                subject_id=event.subject_id,
                object_type_id=event.object_type_id,
                object_id=event.object_id,
                payload={"event": _event_dict(event), "rule": _rule_dict(rule)},
                created_at=now,
                updated_at=now,
            )
            db.add(alert)
            _create_notification(
                db,
                title=alert.title,
                message=alert.message,
                severity=alert.severity,
                source="ops.alert",
                subject_type="alert",
                subject_id=alert.id,
                payload={"event_id": event.id, "rule_id": rule.id},
                project_id=event.project_id,
            )
            created.append(alert)
    return created


def record_ops_event(
    db: Session,
    *,
    source: str,
    event_type: str,
    severity: str = "info",
    title: str,
    message: Optional[str] = None,
    subject_type: Optional[str] = None,
    subject_id: Optional[str] = None,
    object_type_id: Optional[str] = None,
    object_id: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
    status: str = "OPEN",
    evaluate_alerts: bool = True,
    project_id: Optional[str] = None,
) -> OpsEvent:
    _ensure_tables(db)
    event_payload = payload or {}
    named_project = project_id or event_payload.get("project_id")
    effective_project_id = str(named_project or "default")
    event = OpsEvent(
        id=_new_id("ops_evt"),
        project_id=effective_project_id,
        source=source,
        event_type=event_type,
        severity=severity.lower(),
        status=status,
        title=title,
        message=message,
        subject_type=subject_type,
        subject_id=subject_id,
        object_type_id=object_type_id,
        object_id=object_id,
        payload=event_payload,
        created_at=_now(),
    )
    # An event that named no project is kept in "default", but it is not "default"'s news: it
    # is not pushed to "default"'s live webhooks (F1 finding 5, PLAN_EVALS_ROUND_2026-12-28).
    event.project_defaulted = not named_project
    db.add(event)
    if evaluate_alerts:
        _evaluate_alert_rules(db, [event])
    return event


def _rows_by_id(db: Session, model, ids) -> Dict[str, Any]:
    """Read the ``model`` rows whose id is in ``ids``, 500 ids a query."""
    keys = sorted({str(value) for value in ids if value})
    found: Dict[str, Any] = {}
    for start in range(0, len(keys), 500):
        for row in db.query(model).filter(model.id.in_(keys[start:start + 500])).all():
            found[str(row.id)] = row
    return found


def create_incident_inline(
    db: Session,
    *,
    display_name: str,
    description: Optional[str] = None,
    severity: str = "medium",
    status: str = "OPEN",
    owner: Optional[str] = None,
    linked_objects: Optional[List[Dict[str, Any]]] = None,
    alert_ids: Optional[List[str]] = None,
    approval_ids: Optional[List[str]] = None,
    actor: str = "workspace",
    incident_id: Optional[str] = None,
    project_id: str = "default",
) -> Incident:
    _ensure_tables(db)
    linked_objects = _object_refs(linked_objects)
    object_ids = [ref.get("object_id") or ref.get("id") for ref in linked_objects or []]
    objects = _rows_by_id(db, models.ObjectInstance, object_ids)
    for object_id in object_ids:
        obj = objects.get(str(object_id)) if object_id else None
        if not obj or obj.project_id != project_id:
            raise HTTPException(status_code=422, detail=f"Linked object '{object_id}' is not in project '{project_id}'")
    alerts = _rows_by_id(db, AlertEvent, alert_ids or [])
    for alert_id in alert_ids or []:
        alert = alerts.get(str(alert_id)) if alert_id else None
        if not alert or alert.project_id != project_id:
            raise HTTPException(status_code=422, detail=f"Alert '{alert_id}' is not in project '{project_id}'")
    approvals = _rows_by_id(db, models_action.ApprovalRequest, approval_ids or [])
    for approval_id in approval_ids or []:
        approval = approvals.get(str(approval_id)) if approval_id else None
        if not approval or approval.project_id != project_id:
            raise HTTPException(status_code=422, detail=f"Approval '{approval_id}' is not in project '{project_id}'")
    now = _now()
    incident = Incident(
        id=incident_id or _new_id("incident"),
        project_id=project_id,
        display_name=display_name,
        description=description,
        severity=severity,
        status=status,
        owner=owner,
        linked_objects=linked_objects or [],
        alert_ids=alert_ids or [],
        approval_ids=approval_ids or [],
        runbook_execution_ids=[],
        timeline=[{"at": now, "actor": actor, "event_type": "incident.created", "status": status}],
        created_at=now,
        updated_at=now,
    )
    db.add(incident)
    _audit(db, "ops.incident.created", "incident", incident.id, _incident_dict(incident))
    record_ops_event(
        db,
        source="ops",
        event_type="incident.created",
        severity=severity,
        title=display_name,
        message=description,
        subject_type="incident",
        subject_id=incident.id,
        payload={"status": status, "linked_objects": linked_objects or [], "alert_ids": alert_ids or []},
        project_id=project_id,
    )
    return incident


def _resolve(value: Any, context: Dict[str, Any]) -> Any:
    if isinstance(value, str) and value.startswith("$"):
        current: Any = context
        for part in value[1:].split("."):
            if isinstance(current, dict):
                current = current.get(part)
            elif isinstance(current, list) and part.isdigit():
                current = current[int(part)] if int(part) < len(current) else None
            else:
                return None
        return current
    if isinstance(value, dict):
        return {key: _resolve(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve(item, context) for item in value]
    return value


def _object_matches(obj: models.ObjectInstance, filters: Dict[str, Any]) -> bool:
    props = obj.properties or {}
    for key, expected in (filters or {}).items():
        actual = props.get(key)
        if isinstance(expected, dict):
            for op, value in expected.items():
                if not _compare(actual, op, value):
                    return False
        elif actual != expected:
            return False
    return True


def execute_runbook_inline(
    db: Session,
    *,
    runbook_id: str,
    incident_id: Optional[str] = None,
    inputs: Optional[Dict[str, Any]] = None,
    actor: str = "workspace",
    project_id: Optional[str] = None,
    mask: Optional[property_masking.PropertyMask] = None,
) -> Dict[str, Any]:
    """Run a runbook's steps in its project.

    `mask` is the caller's: objects a `query_objects` step returns show a masked property as
    `***`. With no caller (a logic block), the result holds what anyone may see, the mask for
    nobody in particular. Later steps still resolve `$` references against the real values,
    since they run inside the runbook's own project.
    """
    _ensure_tables(db)
    runbook = db.get(Runbook, runbook_id)
    if not runbook:
        raise HTTPException(status_code=404, detail=f"Runbook '{runbook_id}' not found")
    if project_id and runbook.project_id != project_id:
        raise HTTPException(status_code=404, detail=f"Runbook '{runbook_id}' not found")
    if not runbook.enabled:
        raise HTTPException(status_code=409, detail="Runbook is disabled")

    execution = RunbookExecution(
        id=_new_id("runbook_exec"),
        project_id=runbook.project_id,
        runbook_id=runbook.id,
        incident_id=incident_id,
        actor=actor,
        status="RUNNING",
        inputs=inputs or {},
        step_results=[],
        created_at=_now(),
    )
    db.add(execution)
    context: Dict[str, Any] = dict(inputs or {})
    if incident_id and not str(incident_id).startswith("$"):
        incident = db.get(Incident, incident_id)
        if not incident or incident.project_id != runbook.project_id:
            raise HTTPException(status_code=404, detail=f"Incident '{incident_id}' not found")
    if incident_id:
        context["incident_id"] = incident_id
    results: List[Dict[str, Any]] = []

    try:
        for index, step in enumerate(runbook.steps or []):
            step_type = step.get("type")
            output = step.get("output") or f"step_{index + 1}"
            result: Dict[str, Any]

            if step_type == "query_objects":
                object_type_id = _resolve(step.get("object_type_id"), context)
                filters = _resolve(step.get("filters") or {}, context)
                limit = int(step.get("limit") or 25)
                # The step keeps its first `limit` matches; reading the whole type to keep
                # them made each run cost the size of the table. Stop at the limit.
                rows = []
                if limit > 0:
                    for obj in db.query(models.ObjectInstance).filter(
                            models.ObjectInstance.project_id == runbook.project_id,
                            models.ObjectInstance.object_type_id == object_type_id,
                    ).yield_per(500):
                        if _object_matches(obj, filters):
                            rows.append(obj)
                            if len(rows) >= limit:
                                break
                raw = [{"id": obj.id, "object_type_id": obj.object_type_id, "properties": obj.properties or {}} for obj in rows]
                shown = mask if mask is not None else property_masking.uncleared(
                    db, project_ids=[runbook.project_id], object_type_ids=[str(object_type_id)])
                result = {"object_type_id": object_type_id, "count": len(rows), "objects": shown.objects(raw)}
                context[output] = {**result, "objects": raw}
                if output == "objects":
                    context["objects"] = context[output]
                results.append({"index": index, "type": step_type, "output": output, "result": result})
                continue
            elif step_type == "score_risk":
                from . import decision_intelligence
                object_type_id = _resolve(step.get("object_type_id"), context)
                object_id = _resolve(step.get("object_id"), context)
                if not object_id and isinstance(context.get("objects"), dict):
                    object_id = (context["objects"].get("objects") or [{}])[0].get("id")
                result = decision_intelligence.score_object_by_id(
                    db,
                    str(object_type_id),
                    str(object_id),
                    step.get("scorecard_ids") or [],
                    project_id=runbook.project_id,
                )
            elif step_type == "run_model_monitor":
                from . import modelops
                monitor_id = _resolve(step.get("monitor_id"), context)
                current_asset_id = _resolve(step.get("current_asset_id"), context)
                result = modelops.run_monitor(monitor_id, modelops.ModelMonitorRunRequest(current_asset_id=current_asset_id), db)
            elif step_type == "run_data_contract":
                from . import reliability_ops
                contract_id = _resolve(step.get("contract_id"), context)
                asset_id = _resolve(step.get("asset_id"), context) if step.get("asset_id") else None
                result = reliability_ops.run_data_contract_inline(db, contract_id=contract_id, asset_id=asset_id,
                                                                  project_id=runbook.project_id)
            elif step_type == "evaluate_alert_rules":
                result = evaluate_alert_rules_inline(db, limit=int(step.get("limit") or 500), project_id=runbook.project_id)
            elif step_type == "propose_action":
                action_id = _resolve(step.get("action_type_id"), context)
                parameters = _resolve(step.get("parameters") or {}, context)
                action = db.get(models.ActionType, action_id)
                if not action or action.project_id != runbook.project_id:
                    raise HTTPException(status_code=404, detail=f"ActionType '{action_id}' not found")
                rules = action.rules or {}
                requires_approval = bool(
                    rules.get("requires_approval")
                    or rules.get("approval_required")
                    or str(rules.get("risk_level", "")).lower() in {"high", "critical"}
                )
                result = {"action_type_id": action_id, "parameters": parameters, "requires_approval": requires_approval, "status": "ACTION_PROPOSED"}
            elif step_type == "request_approval":
                action_id = _resolve(step.get("action_type_id"), context)
                parameters = _resolve(step.get("parameters") or {}, context)
                action = db.get(models.ActionType, action_id)
                if not action or action.project_id != runbook.project_id:
                    raise HTTPException(status_code=404, detail=f"ActionType '{action_id}' not found")
                approval = models_action.ApprovalRequest(
                    id=str(uuid.uuid4()),
                    project_id=action.project_id,
                    action_type_id=action_id,
                    requester=actor,
                    parameters=parameters,
                    status=models_action.ApprovalStatus.PENDING.value,
                )
                db.add(approval)
                if incident_id:
                    incident = db.get(Incident, incident_id)
                    if incident:
                        incident.approval_ids = list(dict.fromkeys([*(incident.approval_ids or []), approval.id]))
                        incident.updated_at = _now()
                result = {"status": "APPROVAL_REQUESTED", "approval_request_id": approval.id, "action_type_id": action_id}
            elif step_type == "create_notification":
                notification = _create_notification(
                    db,
                    title=str(_resolve(step.get("title") or "Runbook notification", context)),
                    message=_resolve(step.get("message"), context),
                    severity=str(_resolve(step.get("severity") or "info", context)),
                    source="runbook",
                    subject_type="runbook_execution",
                    subject_id=execution.id,
                    payload={"runbook_id": runbook.id, "incident_id": incident_id},
                    project_id=runbook.project_id,
                )
                result = _notification_dict(notification)
            elif step_type == "open_incident":
                incident = create_incident_inline(
                    db,
                    display_name=str(_resolve(step.get("display_name") or "Runbook Incident", context)),
                    description=_resolve(step.get("description"), context),
                    severity=str(_resolve(step.get("severity") or "medium", context)),
                    linked_objects=_resolve(step.get("linked_objects") or [], context),
                    actor=actor,
                    project_id=runbook.project_id,
                )
                incident_id = incident.id
                execution.incident_id = incident.id
                result = _incident_dict(incident)
            elif step_type == "update_incident":
                target_incident_id = _resolve(step.get("incident_id") or "$incident_id", context)
                incident = db.get(Incident, target_incident_id)
                if not incident or incident.project_id != runbook.project_id:
                    raise HTTPException(status_code=404, detail=f"Incident '{target_incident_id}' not found")
                for field in ("display_name", "description", "severity", "status", "owner"):
                    if field in step:
                        setattr(incident, field, _resolve(step[field], context))
                incident.updated_at = _now()
                incident.timeline = [*(incident.timeline or []), {"at": incident.updated_at, "actor": actor, "event_type": "incident.updated", "status": incident.status}]
                result = _incident_dict(incident)
            else:
                result = {"status": "SKIPPED", "message": f"Unsupported runbook step '{step_type}'"}

            context[output] = result
            if output == "objects":
                context["objects"] = result
            results.append({"index": index, "type": step_type, "output": output, "result": result})

        execution.status = "SUCCESS"
    except Exception as exc:
        execution.status = "FAILED"
        results.append({"index": len(results), "type": "error", "result": {"message": str(exc)}})

    execution.step_results = results
    execution.completed_at = _now()
    if execution.incident_id:
        incident = db.get(Incident, execution.incident_id)
        if incident:
            incident.runbook_execution_ids = list(dict.fromkeys([*(incident.runbook_execution_ids or []), execution.id]))
            incident.timeline = [*(incident.timeline or []), {"at": execution.completed_at, "actor": actor, "event_type": "runbook.executed", "status": execution.status, "runbook_id": runbook.id}]
            incident.updated_at = execution.completed_at
    record_ops_event(
        db,
        source="runbook",
        event_type="runbook.executed",
        severity="high" if execution.status == "FAILED" else "info",
        title=f"Runbook {runbook.display_name} {execution.status.lower()}",
        subject_type="runbook_execution",
        subject_id=execution.id,
        payload={"runbook_id": runbook.id, "incident_id": execution.incident_id, "status": execution.status},
        project_id=runbook.project_id,
    )
    _audit(db, "ops.runbook.executed", "runbook_execution", execution.id, {"status": execution.status, "runbook_id": runbook.id})
    return _execution_dict(execution)


def evaluate_alert_rules_inline(db: Session, *, limit: int = 500, source: Optional[str] = None, event_type: Optional[str] = None, status: Optional[str] = None, project_id: Optional[str] = None) -> Dict[str, Any]:
    _ensure_tables(db)
    query = db.query(OpsEvent).order_by(OpsEvent.created_at.desc())
    if project_id:
        query = query.filter(OpsEvent.project_id == project_id)
    if source:
        query = query.filter(OpsEvent.source == source)
    if event_type:
        query = query.filter(OpsEvent.event_type == event_type)
    if status:
        query = query.filter(OpsEvent.status == status)
    events = query.limit(max(1, min(limit, 2000))).all()
    alerts = _evaluate_alert_rules(db, events)
    return {"evaluated_events": len(events), "created_alerts": len(alerts), "alerts": [_alert_dict(alert) for alert in alerts]}


@router.get("/ops/summary")
def ops_summary(db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    # Open alerts and incidents are counted in SQL and only the ten shown are read, so the
    # summary holds at most twenty of them however many are open. The ten `latest_alerts`
    # are the newest; the query had no order, and they were whichever the database returned
    # first.
    open_alert_query = semantic_scope.accessible_query(db, principal, AlertEvent).filter(AlertEvent.status == "OPEN")
    severity_counts: Dict[str, int] = {}
    for severity, count in open_alert_query.with_entities(AlertEvent.severity, func.count()).group_by(AlertEvent.severity).all():
        severity_counts[severity] = severity_counts.get(severity, 0) + count
    latest_alerts = open_alert_query.order_by(AlertEvent.created_at.desc(), AlertEvent.id.desc()).limit(10).all()
    # Newest change first, so the ten `latest_incidents` are the ten most recently updated. The
    # query had no order, and the ten were whichever the database returned first. The count is
    # every open incident, and the screen says so when it lists fewer.
    open_incident_query = semantic_scope.accessible_query(db, principal, Incident).filter(open_incident_clause())
    open_incident_count = open_incident_query.count()
    latest_incidents = (open_incident_query
                        .order_by(Incident.updated_at.desc(), Incident.created_at.desc(), Incident.id).limit(10).all())
    # Counted in SQL: the summary needs how many, not the rows (GOAL_HOME A10a).
    pending_approvals = semantic_scope.accessible_query(db, principal, models_action.ApprovalRequest).filter(models_action.ApprovalRequest.status == models_action.ApprovalStatus.PENDING.value).count()
    failed_pipelines = semantic_scope.accessible_query(db, principal, models.PipelineRun).filter(models.PipelineRun.status == "FAILED").order_by(models.PipelineRun.created_at.desc()).limit(10).all()
    latest_events = semantic_scope.accessible_query(db, principal, OpsEvent).order_by(OpsEvent.created_at.desc()).limit(10).all()
    return {
        "events": semantic_scope.accessible_query(db, principal, OpsEvent).count(),
        "open_alerts": sum(severity_counts.values()),
        "open_incidents": open_incident_count,
        "runbooks": semantic_scope.accessible_query(db, principal, Runbook).count(),
        "pending_approvals": pending_approvals,
        "unread_notifications": _inbox_query(db, principal).filter(unacknowledged_clause()).count(),
        "failed_pipelines": [{"id": run.id, "pipeline_id": run.pipeline_id, "error": run.error} for run in failed_pipelines],
        "severity_counts": severity_counts,
        "latest_events": [_event_dict(event) for event in latest_events],
        "latest_alerts": [_alert_dict(alert) for alert in latest_alerts],
        "latest_incidents": [_incident_dict(incident) for incident in latest_incidents],
    }


@router.get("/ops/events")
def list_events(
    source: Optional[str] = None,
    severity: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    _ensure_tables(db)
    query = semantic_scope.accessible_query(db, principal, OpsEvent)
    if source:
        query = query.filter(OpsEvent.source == source)
    if severity:
        query = query.filter(OpsEvent.severity == severity)
    if status:
        query = query.filter(OpsEvent.status == status)
    return [_event_dict(event) for event in query.order_by(OpsEvent.created_at.desc()).limit(limit).all()]


@router.post("/ops/events/ingest")
def ingest_event(body: OpsEventIngest, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    semantic_scope.assert_project(db, principal, body.project_id, "execute")
    event = record_ops_event(db, **body.model_dump())
    _audit(db, "ops.event.ingested", "ops_event", event.id, _event_dict(event))
    db.commit()
    db.refresh(event)
    return _event_dict(event)


@router.post("/ops/alert-rules")
def create_alert_rule(body: AlertRuleCreate, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    _ensure_tables(db)
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    rule_id = body.id or _new_id("alert_rule")
    if db.get(AlertRule, rule_id):
        raise HTTPException(status_code=400, detail="AlertRule already exists")
    now = _now()
    rule = AlertRule(id=rule_id, created_at=now, updated_at=now, **body.model_dump(exclude={"id"}))
    db.add(rule)
    _audit(db, "ops.alert_rule.created", "alert_rule", rule.id, _rule_dict(rule))
    db.commit()
    db.refresh(rule)
    return _rule_dict(rule)


@router.get("/ops/alert-rules")
def list_alert_rules(db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    return [_rule_dict(rule) for rule in semantic_scope.accessible_query(db, principal, AlertRule).order_by(AlertRule.updated_at.desc()).all()]


@router.patch("/ops/alert-rules/{rule_id}")
def patch_alert_rule(rule_id: str, body: AlertRulePatch, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    rule = semantic_scope.owned_row(db, principal, AlertRule, rule_id, "edit", "AlertRule")
    patch = body.model_dump(exclude_unset=True)
    for key, value in patch.items():
        setattr(rule, key, value)
    rule.updated_at = _now()
    _audit(db, "ops.alert_rule.updated", "alert_rule", rule.id, patch)
    db.commit()
    db.refresh(rule)
    return _rule_dict(rule)


@router.post("/ops/alerts/evaluate")
def evaluate_alerts(body: AlertEvaluateRequest = AlertEvaluateRequest(), db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    projects = semantic_scope.accessible_query(db, principal, OpsEvent, "execute").with_entities(OpsEvent.project_id).distinct().all()
    alerts: List[Dict[str, Any]] = []
    evaluated = 0
    for (project_id,) in projects:
        project_result = evaluate_alert_rules_inline(db, limit=body.limit, source=body.source, event_type=body.event_type, status=body.status, project_id=project_id)
        evaluated += project_result["evaluated_events"]
        alerts.extend(project_result["alerts"])
    result = {"evaluated_events": evaluated, "created_alerts": len(alerts), "alerts": alerts}
    db.commit()
    return result


@router.get("/ops/alerts")
def list_alerts(status: Optional[str] = None, severity: Optional[str] = None, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    query = semantic_scope.accessible_query(db, principal, AlertEvent)
    if status:
        query = query.filter(AlertEvent.status == status)
    if severity:
        query = query.filter(AlertEvent.severity == severity)
    return [_alert_dict(alert) for alert in query.order_by(AlertEvent.created_at.desc()).all()]


@router.post("/ops/incidents")
def create_incident(body: IncidentCreate, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    payload = body.model_dump(exclude={"id"})
    incident = create_incident_inline(db, **payload, actor="workspace", incident_id=body.id)
    db.commit()
    db.refresh(incident)
    return _incident_dict(incident)


@router.get("/ops/incidents")
def list_incidents(status: Optional[str] = None, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    query = semantic_scope.accessible_query(db, principal, Incident)
    if status:
        query = query.filter(Incident.status == status)
    return [_incident_dict(incident) for incident in query.order_by(Incident.updated_at.desc()).all()]


@router.get("/ops/incidents/{incident_id}")
def get_incident(incident_id: str, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    incident = semantic_scope.owned_row(db, principal, Incident, incident_id, "view", "Incident")
    return _incident_dict(incident)


@router.patch("/ops/incidents/{incident_id}")
def patch_incident(incident_id: str, body: IncidentPatch, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    incident = semantic_scope.owned_row(db, principal, Incident, incident_id, "edit", "Incident")
    patch = body.model_dump(exclude_unset=True)
    for key, value in patch.items():
        setattr(incident, key, value)
    incident.updated_at = _now()
    incident.timeline = [*(incident.timeline or []), {"at": incident.updated_at, "actor": "workspace", "event_type": "incident.updated", "patch": patch}]
    _audit(db, "ops.incident.updated", "incident", incident.id, patch)
    db.commit()
    db.refresh(incident)
    return _incident_dict(incident)


@router.post("/ops/incidents/{incident_id}/link-object")
def link_incident_object(incident_id: str, body: IncidentLinkObject, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    incident = semantic_scope.owned_row(db, principal, Incident, incident_id, "edit", "Incident")
    obj = db.get(models.ObjectInstance, body.object_id)
    if not obj or obj.project_id != incident.project_id or obj.object_type_id != body.object_type_id:
        raise HTTPException(status_code=404, detail=f"Object '{body.object_id}' not found")
    link = body.model_dump()
    links = incident.linked_objects or []
    if not any(item.get("object_id") == body.object_id and item.get("object_type_id") == body.object_type_id for item in links):
        links.append(link)
    incident.linked_objects = links
    incident.updated_at = _now()
    incident.timeline = [*(incident.timeline or []), {"at": incident.updated_at, "actor": "workspace", "event_type": "incident.object_linked", **link}]
    db.commit()
    db.refresh(incident)
    return _incident_dict(incident)


@router.post("/ops/runbooks")
def create_runbook(body: RunbookCreate, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    _ensure_tables(db)
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    runbook_id = body.id or _new_id("runbook")
    if db.get(Runbook, runbook_id):
        raise HTTPException(status_code=400, detail="Runbook already exists")
    now = _now()
    runbook = Runbook(id=runbook_id, created_at=now, updated_at=now, **body.model_dump(exclude={"id"}))
    db.add(runbook)
    _audit(db, "ops.runbook.created", "runbook", runbook.id, _runbook_dict(runbook))
    db.commit()
    db.refresh(runbook)
    return _runbook_dict(runbook)


@router.get("/ops/runbooks")
def list_runbooks(db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    _ensure_tables(db)
    return [_runbook_dict(runbook) for runbook in semantic_scope.accessible_query(db, principal, Runbook).order_by(Runbook.updated_at.desc()).all()]


@router.post("/ops/runbooks/{runbook_id}/execute")
def execute_runbook(runbook_id: str, body: RunbookExecutionRequest = RunbookExecutionRequest(), db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    body = body.model_copy(update={"actor": production_auth.acting_as(principal, body.actor)})
    runbook = semantic_scope.owned_row(db, principal, Runbook, runbook_id, "execute", "Runbook")
    mask = property_masking.for_principal(db, principal, project_ids=[runbook.project_id])
    # A query step that filters on a masked property would tell this caller, by its count and
    # which objects matched, what the value is; refuse it before anything runs.
    context = dict(body.inputs or {})
    for step in runbook.steps or []:
        if step.get("type") == "query_objects":
            mask.refuse(_resolve(step.get("object_type_id"), context),
                        {"filter": property_masking.filter_fields(_resolve(step.get("filters") or {}, context))})
    result = execute_runbook_inline(db, runbook_id=runbook_id, incident_id=body.incident_id, inputs=body.inputs,
                                    actor=body.actor, project_id=runbook.project_id, mask=mask)
    db.commit()
    return result


@router.get("/ops/inbox")
def inbox(status: Optional[str] = None, recipient: str = "workspace", unacknowledged: bool = False,
          limit: int = Query(50, ge=1, le=500), db: Session = Depends(get_db),
          principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    """The newest notifications, at most `limit`, with how many match before the cut (`total`) and how
    many of those are unacknowledged (GOAL_HOME H8a). `unacknowledged=true` lists only those. Each row
    says the screen its subject opens on, and whether this caller may acknowledge it."""
    _ensure_tables(db)
    query = _inbox_query(db, principal, recipient)
    if status:
        query = query.filter(OpsNotification.status == status)
    if unacknowledged:
        query = query.filter(unacknowledged_clause())
    # Counted in the page's own statement, over every match before the LIMIT, as search counts: one
    # snapshot, so neither count can disagree with its rows. Equal times fall back to the id.
    page = (query.add_columns(func.count().over(), func.sum(case((unacknowledged_clause(), 1), else_=0)).over())
            .order_by(OpsNotification.created_at.desc(), OpsNotification.id.desc()).limit(limit).all())
    notes = [row[0] for row in page]
    links = _notification_links(db, principal, notes)
    # Both of the acknowledge route's gates: edit everywhere, and edit in the row's project.
    editable = tenancy.accessible_project_ids(db, principal, "edit") if principal.allows("edit") else set()
    return {"count": len(notes), "limit": limit,
            "total": int(page[0][1]) if page else 0, "unacknowledged": int(page[0][2] or 0) if page else 0,
            "notifications": [{**_notification_dict(note), "app_url": links[note.id],
                               "can_acknowledge": editable is None or note.project_id in editable} for note in notes]}


@router.post("/ops/inbox/{notification_id}/ack")
def ack_notification(notification_id: str, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    note = semantic_scope.owned_row(db, principal, OpsNotification, notification_id, "edit", "OpsNotification")
    note.status = ACKNOWLEDGED
    note.acknowledged_at = _now()
    db.commit()
    db.refresh(note)
    return _notification_dict(note)
