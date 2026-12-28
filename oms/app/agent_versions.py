"""Versions, releases and feedback for agents (G1 of PLAN_EVALS_ROUND_2026-12-28).

A **version** is an immutable snapshot of everything that decides how an agent behaves: its
display name, system prompt, object types, actions and approval flag (`agent_definitions`), and
its tools, retrieval, model provider and model (`agent_tool_configs`). Versions are numbered 1, 2,
... per agent (in its project) and identified by a SHA-256 over the snapshot as sorted-key JSON.

When one is recorded:

- `PATCH /aip/agents/{id}` (the agent's own fields) and `PUT /aip/agents/{id}/tools` record a
  version when the snapshot changed; saving the same configuration records nothing.
- `POST /aip/agents/{id}/versions` records one on demand, with a note; when the configuration is
  the latest version's, that version is returned (`created: false`).
- Lazily: the first time an agent with no version is read here or invoked, its current state
  becomes version 1. An agent whose configuration was changed some other way (a restore, a
  bootstrap) gets its next version the same way, so the version a run names is always the
  configuration it ran with. No data migration backfills versions; these are `created_by: system`.

An agent always runs its current configuration: a version is a record of it, not something to run.
Invoke responses, `agent_tool_runs.agent_version` and a model-mode eval run's summary
(`agent_version`) name the version used.

**Release**: `POST /aip/agents/{id}/versions/{v}/release` with an `eval_suite_id`. The suite must be
in the agent's project, target this agent and run in `mode: model`, and have a `PASSED` run made
on exactly version `v`; otherwise 409 with the reason. Releasing needs `publish`, as model releases
do. Each release is kept in the version's `releases`; "the release" is the version released last (the highest `release_sequence`).

**Feedback**: one thumbs up (+1) or down (-1), with an optional comment, per person per agent run.
Posting again replaces it; `DELETE` takes the caller's own back. Comments are user text: shown
as text, never followed.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import JSON, Boolean, Integer, String, UniqueConstraint, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import models, models_action, semantic_scope, tenancy
from .database import Base, get_db
from .production_auth import Principal, require_permission

router = APIRouter(tags=["agent_versions"])

# What decides behaviour, in the order a diff lists it.
AGENT_FIELDS = ("display_name", "system_prompt", "allowed_object_types", "allowed_actions", "approval_required")
CONFIG_FIELDS = ("tools", "retrieval", "model_provider_id", "model_name")
SNAPSHOT_FIELDS = AGENT_FIELDS + CONFIG_FIELDS
VERSIONS_LIST_MAX = 200
FEEDBACK_LIST_MAX = 200
COMMENT_MAX_CHARS = 2000
NOTE_MAX_CHARS = 500
# A release looks for its passing run among the suite's latest runs.
RELEASE_RUNS_SCANNED = 200
SYSTEM_ACTOR = "system"
NOTE_FIRST = "Recorded automatically: the agent had no version yet."
NOTE_DRIFT = "Recorded automatically: the configuration changed outside the versioned routes."


def _now() -> int:
    return int(time.time())


# ---------------------------------------------------------------------------
# ORM models
# ---------------------------------------------------------------------------
class AgentVersion(Base):
    __tablename__ = "agent_versions"
    # Numbered per agent within its project (an agent has one project; one moved by a restore
    # starts again at 1 there, and its old project's versions stay that project's).
    __table_args__ = (UniqueConstraint("project_id", "agent_id", "version", name="uq_agent_versions_agent_version"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, index=True)
    agent_id: Mapped[str] = mapped_column(String, index=True)
    version: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    snapshot_hash: Mapped[str] = mapped_column(String)
    note: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[int] = mapped_column(Integer)
    released: Mapped[bool] = mapped_column(Boolean, default=False)
    released_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    released_by: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    release_eval_run_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # The agent's release count when this version was last released: the highest is the release
    # (seconds alone tie when two releases land in the same second).
    release_sequence: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Every release of this version, oldest first: [{released_at, released_by, eval_suite_id, eval_run_id}].
    releases: Mapped[list] = mapped_column(JSON, default=list)


class AgentFeedback(Base):
    __tablename__ = "agent_feedback"
    __table_args__ = (UniqueConstraint("agent_run_id", "created_by", name="uq_agent_feedback_run_author"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, index=True)
    agent_id: Mapped[str] = mapped_column(String, index=True)
    agent_run_id: Mapped[str] = mapped_column(String, index=True)
    # The version the run used, copied from the run so feedback can be read per version.
    agent_version: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rating: Mapped[int] = mapped_column(Integer)
    comment: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------
def _ids(values: Any) -> List[str]:
    return sorted({str(value) for value in (values or []) if value})


def snapshot(agent: models.AgentDefinition, cfg: Any) -> Dict[str, Any]:
    """What decides the agent's behaviour now. Object type and action ids are a set (sorted);
    tools keep their order, which is the order the keyword path runs them in."""
    return {
        "display_name": agent.display_name,
        "system_prompt": agent.system_prompt or "",
        "allowed_object_types": _ids(agent.allowed_object_types),
        "allowed_actions": _ids(agent.allowed_actions),
        "approval_required": bool(agent.approval_required),
        "tools": list((cfg.tools if cfg is not None else None) or []),
        "retrieval": dict((cfg.retrieval if cfg is not None else None) or {}),
        "model_provider_id": (cfg.model_provider_id if cfg is not None else None) or None,
        "model_name": (cfg.model_name if cfg is not None else None) or None,
    }


def snapshot_hash(snap: Dict[str, Any]) -> str:
    canonical = json.dumps(snap, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _config(db: Session, agent: models.AgentDefinition):
    from . import aip_agents
    return aip_agents._tool_config(db, agent)


def _latest(db: Session, agent: models.AgentDefinition) -> Optional[AgentVersion]:
    """The agent's highest version in its project."""
    return (db.query(AgentVersion).filter(AgentVersion.project_id == agent.project_id,
                                          AgentVersion.agent_id == agent.id)
            .order_by(AgentVersion.version.desc()).first())


def record(db: Session, agent: models.AgentDefinition, cfg: Any = None, *, actor: str,
           note: Optional[str] = None, use_cfg: bool = False, automatic: bool = False) -> Tuple[AgentVersion, bool]:
    """The version matching the agent's current configuration: the latest one when it matches,
    otherwise a new one (flushed, not committed). Returns (version, created).

    `cfg` is the agent's tool configuration when the caller has it (pass `use_cfg=True`, also for
    an agent without one); otherwise it is read. An `automatic` record is the system's, with a note
    that says why it was made."""
    if not use_cfg:
        cfg = _config(db, agent)
    snap = snapshot(agent, cfg)
    digest = snapshot_hash(snap)
    latest = _latest(db, agent)
    if latest is not None and latest.snapshot_hash == digest:
        return latest, False
    if automatic:
        actor, note = SYSTEM_ACTOR, (NOTE_FIRST if latest is None else NOTE_DRIFT)
    row = AgentVersion(
        id=uuid.uuid4().hex, project_id=agent.project_id, agent_id=agent.id,
        version=(latest.version + 1) if latest is not None else 1, snapshot=snap, snapshot_hash=digest,
        note=(note or None), created_by=actor, created_at=_now(), released=False, releases=[],
    )
    try:
        with db.begin_nested():
            db.add(row)
    except IntegrityError:
        # Another request recorded this number first; theirs stands if it is this configuration.
        latest = _latest(db, agent)
        if latest is not None and latest.snapshot_hash == digest:
            return latest, False
        raise HTTPException(status_code=409, detail="The agent's versions changed while recording; try again")
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex, actor=actor, event_type="aip.agent.version_recorded", subject_type="agent",
        subject_id=agent.id, payload={"project_id": agent.project_id, "version": row.version,
                                      "snapshot_hash": digest}))
    return row, True


def current_version(db: Session, agent: models.AgentDefinition, cfg: Any) -> int:
    """The version an invoke or eval run uses, recorded first when the agent has none or its
    configuration moved on without one (see the module docstring). Flushed, not committed."""
    row, _ = record(db, agent, cfg, actor=SYSTEM_ACTOR, use_cfg=True, automatic=True)
    return row.version


def _ensure(db: Session, agent: models.AgentDefinition) -> AgentVersion:
    """`current_version` for a read: commits when it recorded one."""
    row, created = record(db, agent, actor=SYSTEM_ACTOR, automatic=True)
    if created:
        db.commit()
    return row


def version_dict(row: AgentVersion, *, current: Optional[int] = None, with_snapshot: bool = True) -> Dict[str, Any]:
    result = {
        "id": row.id, "agent_id": row.agent_id, "project_id": row.project_id, "version": row.version,
        "snapshot_hash": row.snapshot_hash, "note": row.note, "created_by": row.created_by,
        "created_at": row.created_at, "released": bool(row.released), "released_at": row.released_at,
        "released_by": row.released_by, "release_eval_run_id": row.release_eval_run_id,
        "release_sequence": row.release_sequence, "releases": list(row.releases or []),
    }
    if current is not None:
        result["current"] = row.version == current
    if with_snapshot:
        result["snapshot"] = row.snapshot or {}
    return result


# ---------------------------------------------------------------------------
# Access
# ---------------------------------------------------------------------------
def _agent(db: Session, agent_id: str, principal: Principal, permission: str) -> models.AgentDefinition:
    """The agent, when the caller may view its project; otherwise, and when missing, 404, so a
    refusal does not confirm that an agent exists in another project. Viewing it without
    `permission` is 403."""
    agent = db.get(models.AgentDefinition, agent_id)
    granted = tenancy.project_permissions(db, principal, agent.project_id) if agent is not None else set()
    if agent is None or not ({"*", "view"} & granted):
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")
    if "*" not in granted and permission not in granted:
        raise HTTPException(status_code=403, detail={"message": f"Project permission '{permission}' is required",
                                                     "project_id": agent.project_id})
    return agent


def _version(db: Session, agent: models.AgentDefinition, number: int) -> AgentVersion:
    row = db.query(AgentVersion).filter(
        AgentVersion.agent_id == agent.id, AgentVersion.project_id == agent.project_id,
        AgentVersion.version == number,
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Version {number} of agent '{agent.id}' not found")
    return row


def _released_version(db: Session, agent: models.AgentDefinition) -> Optional[AgentVersion]:
    return (db.query(AgentVersion)
            .filter(AgentVersion.agent_id == agent.id, AgentVersion.project_id == agent.project_id,
                    AgentVersion.released.is_(True))
            .order_by(AgentVersion.release_sequence.desc(), AgentVersion.version.desc()).first())


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class AgentUpdate(BaseModel):
    """The agent's own fields; any left out keep their value."""
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=4000)
    system_prompt: Optional[str] = Field(default=None, max_length=20000)
    allowed_object_types: Optional[List[str]] = Field(default=None, max_length=200)
    allowed_actions: Optional[List[str]] = Field(default=None, max_length=200)
    approval_required: Optional[bool] = None
    note: Optional[str] = Field(default=None, max_length=NOTE_MAX_CHARS)


class VersionCreate(BaseModel):
    note: Optional[str] = Field(default=None, max_length=NOTE_MAX_CHARS)


class ReleaseRequest(BaseModel):
    eval_suite_id: str = Field(min_length=1, max_length=200)


class FeedbackCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rating: int
    comment: Optional[str] = Field(default=None, max_length=COMMENT_MAX_CHARS)

    @field_validator("rating")
    @classmethod
    def _rating(cls, value: int) -> int:
        if value not in (1, -1):
            raise ValueError("rating is 1 (thumbs up) or -1 (thumbs down)")
        return value


# ---------------------------------------------------------------------------
# The agent's own fields
# ---------------------------------------------------------------------------
def _assert_references(db: Session, project_id: str, object_type_ids: Optional[List[str]],
                       action_ids: Optional[List[str]]) -> None:
    """As `POST /agents` checks them: each exists and is in the agent's project."""
    if object_type_ids:
        owning = semantic_scope.object_type_projects(db, object_type_ids)
        for type_id in object_type_ids:
            if str(type_id) not in owning:
                raise HTTPException(status_code=404, detail=f"ObjectType '{type_id}' not found")
            if owning[str(type_id)] != project_id:
                raise HTTPException(status_code=403, detail="Agent object type belongs to another project")
    if action_ids:
        actions = semantic_scope.rows_by_id(db, models.ActionType, action_ids)
        for action_id in action_ids:
            action = actions.get(str(action_id)) if action_id else None
            if action is None:
                raise HTTPException(status_code=404, detail=f"ActionType '{action_id}' not found")
            if action.project_id != project_id:
                raise HTTPException(status_code=403, detail="Agent action type belongs to another project")


def agent_dict(agent: models.AgentDefinition) -> Dict[str, Any]:
    return {key: getattr(agent, key) for key in (
        "id", "project_id", "display_name", "description", "system_prompt", "allowed_object_types",
        "allowed_actions", "model_endpoint_id", "approval_required", "created_at", "updated_at")}


@router.patch("/aip/agents/{agent_id}")
def update_agent(agent_id: str, body: AgentUpdate, principal: Principal = Depends(require_permission("edit")),
                 db: Session = Depends(get_db)):
    """Change the agent's prompt, name, object types, actions or approval flag. Records a new
    version when what decides behaviour changed (`version_created`)."""
    agent = _agent(db, agent_id, principal, "edit")
    changes = body.model_dump(exclude_unset=True, exclude={"note"})
    for key in ("display_name", "allowed_object_types", "allowed_actions", "approval_required"):
        if key in changes and changes[key] is None:
            raise HTTPException(status_code=422, detail=f"{key} cannot be null")
    _assert_references(db, agent.project_id, changes.get("allowed_object_types"), changes.get("allowed_actions"))
    for key, value in changes.items():
        setattr(agent, key, value)
    if changes:
        agent.updated_at = _now()
    db.flush()
    row, created = record(db, agent, actor=principal.id, note=body.note)
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex, actor=principal.id, event_type="aip.agent.updated", subject_type="agent",
        subject_id=agent.id, payload={"project_id": agent.project_id, "fields": sorted(changes),
                                      "version": row.version, "version_created": created}))
    db.commit()
    return {**agent_dict(agent), "version": version_dict(row, with_snapshot=False), "version_created": created}


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------
@router.get("/aip/agents/{agent_id}/versions")
def list_versions(agent_id: str, limit: int = Query(50, ge=1, le=VERSIONS_LIST_MAX),
                  principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    """Newest first, without snapshots. `current_version` is the configuration the agent runs now;
    `released_version` the version released last (null before any release)."""
    agent = _agent(db, agent_id, principal, "view")
    current = _ensure(db, agent)
    rows = (db.query(AgentVersion)
            .filter(AgentVersion.agent_id == agent.id, AgentVersion.project_id == agent.project_id)
            .order_by(AgentVersion.version.desc()).limit(limit).all())
    released = _released_version(db, agent)
    return {"agent_id": agent.id, "project_id": agent.project_id, "current_version": current.version,
            "released_version": released.version if released is not None else None,
            "versions": [version_dict(row, current=current.version, with_snapshot=False) for row in rows]}


@router.post("/aip/agents/{agent_id}/versions", status_code=201)
def create_version(agent_id: str, body: VersionCreate, principal: Principal = Depends(require_permission("edit")),
                   db: Session = Depends(get_db)):
    """Record the current configuration as a version, with a note. When it is the latest version's
    configuration, that version comes back unchanged (`created: false`)."""
    agent = _agent(db, agent_id, principal, "edit")
    row, created = record(db, agent, actor=principal.id, note=body.note)
    db.commit()
    return {**version_dict(row, current=row.version), "created": created}


@router.get("/aip/agents/{agent_id}/versions/{version}")
def get_version(agent_id: str, version: int, principal: Principal = Depends(require_permission("view")),
                db: Session = Depends(get_db)):
    agent = _agent(db, agent_id, principal, "view")
    current = _ensure(db, agent)
    return version_dict(_version(db, agent, version), current=current.version)


def _list_change(old: List[Any], new: List[Any]) -> Dict[str, Any]:
    return {"added": [item for item in new if item not in old], "removed": [item for item in old if item not in new]}


def _tools_change(old: List[Any], new: List[Any]) -> Dict[str, Any]:
    def named(tools):
        return {str(tool.get("name")): tool for tool in tools if isinstance(tool, dict)}
    left, right = named(old), named(new)
    return {"added": sorted(set(right) - set(left)), "removed": sorted(set(left) - set(right)),
            "changed": sorted(name for name in set(left) & set(right) if left[name] != right[name]),
            "reordered": [n for n in left if n in right] != [n for n in right if n in left]}


def diff(a: Dict[str, Any], b: Dict[str, Any]) -> List[Dict[str, Any]]:
    changes = []
    for field in SNAPSHOT_FIELDS:
        old, new = a.get(field), b.get(field)
        if old == new:
            continue
        entry: Dict[str, Any] = {"field": field, "old": old, "new": new}
        if field in ("allowed_object_types", "allowed_actions"):
            entry.update(_list_change(old or [], new or []))
        elif field == "tools":
            entry.update(_tools_change(old or [], new or []))
        changes.append(entry)
    return changes


@router.get("/aip/agents/{agent_id}/versions/{version}/diff/{other}")
def diff_versions(agent_id: str, version: int, other: int, principal: Principal = Depends(require_permission("view")),
                  db: Session = Depends(get_db)):
    """What changed from `version` to `other`: each changed field with its old and new value
    (lists of ids also say what was added and removed; tools, by name, which were added, removed,
    changed or reordered)."""
    agent = _agent(db, agent_id, principal, "view")
    _ensure(db, agent)
    a, b = _version(db, agent, version), _version(db, agent, other)
    summary = lambda row: {"version": row.version, "snapshot_hash": row.snapshot_hash,  # noqa: E731
                           "created_at": row.created_at, "created_by": row.created_by, "note": row.note}
    changes = diff(a.snapshot or {}, b.snapshot or {})
    return {"agent_id": agent.id, "a": summary(a), "b": summary(b), "same": not changes, "changes": changes}


# ---------------------------------------------------------------------------
# Release
# ---------------------------------------------------------------------------
def _refuse(reason: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(status_code=409, detail={"reason": reason, "message": message, **extra})


@router.post("/aip/agents/{agent_id}/versions/{version}/release")
def release_version(agent_id: str, version: int, body: ReleaseRequest,
                    principal: Principal = Depends(require_permission("publish")), db: Session = Depends(get_db)):
    """Release `version` on the evidence of a passing model-mode run of `eval_suite_id` made on
    exactly that version. 409 with a `reason` otherwise."""
    from . import aip_eval_runs

    agent = _agent(db, agent_id, principal, "publish")
    row = _version(db, agent, version)
    suite = db.get(models.EvalSuite, body.eval_suite_id)
    if suite is None or suite.project_id != agent.project_id:
        # Another project's suite reads as missing, as its other resources do.
        raise HTTPException(status_code=404, detail=f"EvalSuite '{body.eval_suite_id}' not found")
    if suite.target_agent_id != agent.id:
        raise _refuse("suite_targets_another_agent", "The eval suite targets another agent",
                      suite_id=suite.id, target_agent_id=suite.target_agent_id)
    try:
        mode = aip_eval_runs.settings(suite.criteria, suite.cases)["mode"]
    except HTTPException as exc:
        raise _refuse("suite_settings_invalid", "The eval suite's settings are not valid", detail=exc.detail)
    if mode != "model":
        raise _refuse("suite_not_model_mode", "Only a suite that runs the agent's model (criteria mode 'model') can "
                      "release a version", suite_id=suite.id, mode=mode)
    runs = (db.query(models.EvalRun)
            .filter(models.EvalRun.suite_id == suite.id, models.EvalRun.project_id == suite.project_id)
            .order_by(models.EvalRun.created_at.desc(), models.EvalRun.id.desc())
            .limit(RELEASE_RUNS_SCANNED).all())

    def summary_of(run):
        return next((item for item in (run.results or [])
                     if isinstance(item, dict) and item.get("kind") == "run_summary"), None) or {}

    on_version = [run for run in runs if summary_of(run).get("agent_version") == row.version
                  and summary_of(run).get("agent_id") in (None, agent.id)]
    passing = next((run for run in on_version if run.status == "PASSED"), None)
    if passing is None:
        latest = runs[0] if runs else None
        latest_view = ({"id": latest.id, "status": latest.status, "agent_version": summary_of(latest).get("agent_version"),
                        "created_at": latest.created_at} if latest is not None else None)
        if on_version:
            reason, message = "no_passing_run_on_version", (
                f"No run of the suite on version {row.version} passed; run it again after fixing the agent")
        elif runs:
            reason, message = "no_run_on_version", (
                f"The suite has runs, but none on version {row.version}; run the suite on this version first")
        else:
            reason, message = "no_runs", "The suite has never been run"
        raise _refuse(reason, message, suite_id=suite.id, version=row.version, latest_run=latest_view,
                      runs_on_version=len(on_version))
    now = _now()
    sequence = (db.query(func.max(AgentVersion.release_sequence))
                .filter(AgentVersion.project_id == agent.project_id, AgentVersion.agent_id == agent.id)
                .scalar() or 0) + 1
    row.release_sequence = sequence
    row.released = True
    row.released_at = now
    row.released_by = principal.id
    row.release_eval_run_id = passing.id
    row.releases = list(row.releases or []) + [{"sequence": sequence, "released_at": now, "released_by": principal.id,
                                                "eval_suite_id": suite.id, "eval_run_id": passing.id}]
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex, actor=principal.id, event_type="aip.agent.version_released", subject_type="agent",
        subject_id=agent.id, payload={"project_id": agent.project_id, "version": row.version,
                                      "eval_suite_id": suite.id, "eval_run_id": passing.id}))
    db.commit()
    return {**version_dict(row), "release": row.releases[-1]}


# ---------------------------------------------------------------------------
# Feedback
# ---------------------------------------------------------------------------
def feedback_dict(row: AgentFeedback) -> Dict[str, Any]:
    return {"id": row.id, "agent_id": row.agent_id, "project_id": row.project_id, "run_id": row.agent_run_id,
            "agent_version": row.agent_version, "rating": row.rating, "comment": row.comment,
            "created_by": row.created_by, "created_at": row.created_at, "updated_at": row.updated_at}


def _run(db: Session, run_id: str, principal: Principal):
    """An agent run the caller may view; another project's run, a run with no project and a
    missing run are all 404."""
    from . import aip_agents

    run = db.get(aip_agents.AgentToolRun, run_id)
    if run is None or not run.project_id:
        raise HTTPException(status_code=404, detail=f"Agent run '{run_id}' not found")
    granted = tenancy.project_permissions(db, principal, run.project_id)
    if not ({"*", "view"} & granted):
        raise HTTPException(status_code=404, detail=f"Agent run '{run_id}' not found")
    return run


def _counts(db: Session, query) -> Dict[str, int]:
    rows = query.with_entities(AgentFeedback.rating, func.count(AgentFeedback.id)).group_by(AgentFeedback.rating).all()
    counts = {rating: count for rating, count in rows}
    return {"up": int(counts.get(1, 0)), "down": int(counts.get(-1, 0))}


@router.post("/aip/agents/runs/{run_id}/feedback")
def post_feedback(run_id: str, body: FeedbackCreate, principal: Principal = Depends(require_permission("view")),
                  db: Session = Depends(get_db)):
    """Thumbs up (1) or down (-1) on an agent run, with an optional comment. One per person per
    run: posting again replaces the rating and the comment (`replaced: true`)."""
    run = _run(db, run_id, principal)
    now = _now()
    row = db.query(AgentFeedback).filter(AgentFeedback.agent_run_id == run.id,
                                         AgentFeedback.created_by == principal.id).first()
    replaced = row is not None
    comment = (body.comment or "").strip() or None
    if row is None:
        row = AgentFeedback(id=uuid.uuid4().hex, project_id=run.project_id, agent_id=run.agent_id,
                            agent_run_id=run.id, agent_version=getattr(run, "agent_version", None),
                            rating=body.rating, comment=comment, created_by=principal.id,
                            created_at=now, updated_at=now)
        db.add(row)
    else:
        row.rating, row.comment, row.updated_at = body.rating, comment, now
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex, actor=principal.id, event_type="aip.agent.feedback", subject_type="agent_run",
        subject_id=run.id, payload={"project_id": run.project_id, "agent_id": run.agent_id, "rating": body.rating,
                                    "has_comment": comment is not None, "replaced": replaced}))
    db.commit()
    return {**feedback_dict(row), "replaced": replaced}


@router.delete("/aip/agents/runs/{run_id}/feedback")
def delete_feedback(run_id: str, principal: Principal = Depends(require_permission("view")),
                    db: Session = Depends(get_db)):
    """Take back the caller's own thumbs up or down (and its comment) on a run. Only the caller's
    own feedback is removed; with none, 404. Answers the run's counts after the removal."""
    run = _run(db, run_id, principal)
    row = db.query(AgentFeedback).filter(AgentFeedback.agent_run_id == run.id,
                                         AgentFeedback.project_id == run.project_id,
                                         AgentFeedback.created_by == principal.id).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"You have no feedback on agent run '{run_id}'")
    rating = row.rating
    db.delete(row)
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex, actor=principal.id, event_type="aip.agent.feedback_removed", subject_type="agent_run",
        subject_id=run.id, payload={"project_id": run.project_id, "agent_id": run.agent_id, "rating": rating}))
    db.commit()
    counts = _counts(db, db.query(AgentFeedback).filter(AgentFeedback.agent_run_id == run.id,
                                                        AgentFeedback.project_id == run.project_id))
    return {"run_id": run.id, "agent_id": run.agent_id, "removed": True, "mine": None, **counts}


@router.get("/aip/agents/runs/{run_id}/feedback")
def get_run_feedback(run_id: str, principal: Principal = Depends(require_permission("view")),
                     db: Session = Depends(get_db)):
    """The caller's own feedback on a run (`mine`, null when none) and the run's counts."""
    run = _run(db, run_id, principal)
    mine = db.query(AgentFeedback).filter(AgentFeedback.agent_run_id == run.id,
                                          AgentFeedback.created_by == principal.id).first()
    counts = _counts(db, db.query(AgentFeedback).filter(AgentFeedback.agent_run_id == run.id,
                                                        AgentFeedback.project_id == run.project_id))
    return {"run_id": run.id, "agent_id": run.agent_id, "mine": feedback_dict(mine) if mine is not None else None,
            **counts}


@router.get("/aip/agents/{agent_id}/feedback")
def list_feedback(agent_id: str, limit: int = Query(50, ge=1, le=FEEDBACK_LIST_MAX),
                  version: Optional[int] = Query(None, ge=1),
                  principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    """The agent's feedback, newest first (optionally for one version), with up and down counts
    over all of it. Comments are what people typed: show them as text."""
    agent = _agent(db, agent_id, principal, "view")
    query = db.query(AgentFeedback).filter(AgentFeedback.agent_id == agent.id,
                                           AgentFeedback.project_id == agent.project_id)
    if version is not None:
        query = query.filter(AgentFeedback.agent_version == version)
    rows = query.order_by(AgentFeedback.updated_at.desc(), AgentFeedback.id.desc()).limit(limit).all()
    return {"agent_id": agent.id, "version": version, **_counts(db, query),
            "feedback": [feedback_dict(row) for row in rows]}
