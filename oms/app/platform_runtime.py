"""Shared versioned artifacts, editing leases, and asynchronous job evidence."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import Boolean, Integer, JSON, String, UniqueConstraint, func, select, text, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import models_action, ops_control, semantic_scope, tenancy
from .database import Base, SessionLocal, get_db
from . import production_auth
from .production_auth import Principal, require_detached_permission, require_permission

router = APIRouter(tags=["platform_runtime"])


def _now() -> int:
    return int(time.time())


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _locked_artifact_for(
    db: Session,
    artifact_id: str,
    principal: Principal,
    permission: str,
) -> "PlatformArtifact":
    """Authorize and lock an artifact before allocating a new revision."""
    _artifact_for(db, artifact_id, principal, permission)
    if db.get_bind().dialect.name == "sqlite":
        # SQLite ignores SELECT FOR UPDATE. BEGIN IMMEDIATE serializes local
        # writers so autosave and explicit save cannot allocate one revision.
        db.rollback()
        db.execute(text("BEGIN IMMEDIATE"))
        return _artifact_for(db, artifact_id, principal, permission)
    # The artifact may already be present in this Session from authorization.
    # Refresh it after waiting for the row lock or a concurrent replica can
    # allocate a revision from stale identity-map state.
    row = db.query(PlatformArtifact).filter(
        PlatformArtifact.id == artifact_id
    ).with_for_update().populate_existing().first()
    if not row:
        raise HTTPException(status_code=404, detail=f"Artifact '{artifact_id}' not found")
    return row


class PlatformArtifact(Base):
    __tablename__ = "platform_artifacts"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", index=True)
    artifact_type: Mapped[str] = mapped_column(String, index=True)
    display_name: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, default="DRAFT", index=True)
    current_revision: Mapped[int] = mapped_column(Integer, default=1)
    published_revision: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    lock_version: Mapped[int] = mapped_column(Integer, default=1)
    owner: Mapped[str] = mapped_column(String, default="workspace", index=True)
    metadata_: Mapped[dict] = mapped_column("metadata", JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class ArtifactRevision(Base):
    __tablename__ = "platform_artifact_revisions"
    __table_args__ = (UniqueConstraint("artifact_id", "revision", name="uq_artifact_revision"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    artifact_id: Mapped[str] = mapped_column(String, index=True)
    revision: Mapped[int] = mapped_column(Integer)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    layout: Mapped[dict] = mapped_column(JSON, default=dict)
    validation: Mapped[dict] = mapped_column(JSON, default=dict)
    author: Mapped[str] = mapped_column(String)
    message: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    restored_from_revision: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer)


class ArtifactLease(Base):
    __tablename__ = "platform_artifact_leases"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    artifact_id: Mapped[str] = mapped_column(String, unique=True, index=True)
    holder: Mapped[str] = mapped_column(String, index=True)
    token: Mapped[str] = mapped_column(String, unique=True, index=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer, index=True)


class ArtifactCollaborationParticipant(Base):
    __tablename__ = "platform_artifact_collaborators"
    __table_args__ = (UniqueConstraint("artifact_id", "principal_id", "client_id", name="uq_artifact_collaborator_client"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    artifact_id: Mapped[str] = mapped_column(String, index=True)
    principal_id: Mapped[str] = mapped_column(String, index=True)
    display_name: Mapped[str] = mapped_column(String)
    client_id: Mapped[str] = mapped_column(String, index=True)
    token: Mapped[str] = mapped_column(String, unique=True, index=True)
    color: Mapped[str] = mapped_column(String)
    cursor: Mapped[dict] = mapped_column(JSON, default=dict)
    selection: Mapped[list] = mapped_column(JSON, default=list)
    joined_at: Mapped[int] = mapped_column(Integer)
    heartbeat_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer, index=True)


class ArtifactCollaborationEvent(Base):
    __tablename__ = "platform_artifact_collaboration_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    artifact_id: Mapped[str] = mapped_column(String, index=True)
    participant_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    actor: Mapped[str] = mapped_column(String, index=True)
    event_type: Mapped[str] = mapped_column(String, index=True)
    lock_version: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer, index=True)


class ArtifactCommandReceipt(Base):
    __tablename__ = "platform_artifact_command_receipts"
    __table_args__ = (
        UniqueConstraint("artifact_id", "command_scope", "idempotency_key", name="uq_artifact_command_receipt"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    artifact_id: Mapped[str] = mapped_column(String, index=True)
    project_id: Mapped[str] = mapped_column(String, index=True)
    command_scope: Mapped[str] = mapped_column(String, index=True)
    idempotency_key: Mapped[str] = mapped_column(String)
    request_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    revision: Mapped[int] = mapped_column(Integer)
    lock_version: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    participant_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    command_ids: Mapped[list] = mapped_column(JSON, default=list)
    rebased_from_lock_version: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, index=True)


class ArtifactReviewComment(Base):
    __tablename__ = "platform_artifact_review_comments"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    artifact_id: Mapped[str] = mapped_column(String, index=True)
    project_id: Mapped[str] = mapped_column(String, index=True)
    revision: Mapped[int] = mapped_column(Integer, index=True)
    target: Mapped[str] = mapped_column(String, index=True)
    thread_id: Mapped[str] = mapped_column(String, index=True)
    parent_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    body: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="OPEN", index=True)
    author: Mapped[str] = mapped_column(String, index=True)
    resolved_by: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    resolved_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, index=True)
    updated_at: Mapped[int] = mapped_column(Integer)


class ArtifactChangeProposal(Base):
    __tablename__ = "platform_artifact_change_proposals"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    artifact_id: Mapped[str] = mapped_column(String, index=True)
    project_id: Mapped[str] = mapped_column(String, index=True)
    base_revision: Mapped[int] = mapped_column(Integer)
    base_lock_version: Mapped[int] = mapped_column(Integer, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    title: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    commands: Mapped[list] = mapped_column(JSON, default=list)
    targets: Mapped[list] = mapped_column(JSON, default=list)
    validation: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String, default="OPEN", index=True)
    author: Mapped[str] = mapped_column(String, index=True)
    reviewer: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    review_note: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    applied_revision: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, index=True)
    updated_at: Mapped[int] = mapped_column(Integer)
    reviewed_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    applied_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class PlatformJob(Base):
    __tablename__ = "platform_jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", index=True)
    job_type: Mapped[str] = mapped_column(String, index=True)
    status: Mapped[str] = mapped_column(String, default="QUEUED", index=True)
    actor: Mapped[str] = mapped_column(String, index=True)
    subject_type: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    subject_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    completed_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class PlatformJobIdempotencyReceipt(Base):
    __tablename__ = "platform_job_idempotency_receipts"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    scope_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    job_id: Mapped[str] = mapped_column(String, unique=True, index=True)
    project_id: Mapped[str] = mapped_column(String, index=True)
    actor: Mapped[str] = mapped_column(String, index=True)
    job_type: Mapped[str] = mapped_column(String, index=True)
    subject_type: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    subject_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String)
    request_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, index=True)


class PlatformJobEvent(Base):
    __tablename__ = "platform_job_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String, index=True)
    event_type: Mapped[str] = mapped_column(String, index=True)
    status: Mapped[str] = mapped_column(String, index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer, index=True)


class PlatformJobLease(Base):
    __tablename__ = "platform_job_leases"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    job_id: Mapped[str] = mapped_column(String, unique=True, index=True)
    worker_id: Mapped[str] = mapped_column(String, index=True)
    token: Mapped[str] = mapped_column(String, unique=True, index=True)
    claimed_at: Mapped[int] = mapped_column(Integer)
    heartbeat_at: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[int] = mapped_column(Integer, index=True)


class ArtifactCreate(BaseModel):
    id: Optional[str] = None
    project_id: str = "default"
    artifact_type: str
    display_name: str
    description: Optional[str] = None
    state: Dict[str, Any] = Field(default_factory=dict)
    layout: Dict[str, Any] = Field(default_factory=dict)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    message: Optional[str] = "Initial draft"


class ArtifactPatch(BaseModel):
    expected_lock_version: int
    display_name: Optional[str] = None
    description: Optional[str] = None
    state: Optional[Dict[str, Any]] = None
    layout: Optional[Dict[str, Any]] = None
    metadata: Optional[Dict[str, Any]] = None
    message: Optional[str] = None
    lease_token: Optional[str] = None


class LeaseRequest(BaseModel):
    ttl_seconds: int = Field(default=120, ge=30, le=900)
    token: Optional[str] = None


class CollaborationJoinRequest(BaseModel):
    client_id: str = Field(min_length=4, max_length=160)
    ttl_seconds: int = Field(default=90, ge=30, le=300)


class CollaborationHeartbeatRequest(BaseModel):
    participant_token: str = Field(min_length=16)
    ttl_seconds: int = Field(default=90, ge=30, le=300)
    cursor: Dict[str, Any] = Field(default_factory=dict)
    selection: List[str] = Field(default_factory=list, max_length=250)


class CollaborationLeaveRequest(BaseModel):
    participant_token: str = Field(min_length=16)


class PublishRequest(BaseModel):
    expected_lock_version: Optional[int] = None
    message: Optional[str] = "Published"


class JobCreate(BaseModel):
    project_id: str = "default"
    job_type: str
    subject_type: Optional[str] = None
    subject_id: Optional[str] = None
    payload: Dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=50, ge=0, le=100)
    max_attempts: int = Field(default=3, ge=1, le=20)
    timeout_seconds: int = Field(default=900, ge=1, le=86400)
    available_at: Optional[int] = None
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=200)
    estimated_compute_seconds: float = Field(default=0.0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0)
    estimated_tokens: float = Field(default=0.0, ge=0)
    estimated_records: float = Field(default=0.0, ge=0)
    depends_on: List[str] = Field(default_factory=list, max_length=100)


class JobClaimRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=200)
    supported_job_types: List[str] = Field(default_factory=list)
    project_id: Optional[str] = None
    lease_seconds: int = Field(default=60, ge=10, le=900)
    job_id: Optional[str] = None


class JobHeartbeatRequest(BaseModel):
    lease_token: str = Field(min_length=1)
    progress: int = Field(ge=0, le=100)
    message: Optional[str] = Field(default=None, max_length=500)
    metrics: Dict[str, Any] = Field(default_factory=dict)
    lease_seconds: int = Field(default=60, ge=10, le=900)


class JobCompleteRequest(BaseModel):
    lease_token: str = Field(min_length=1)
    result: Dict[str, Any] = Field(default_factory=dict)


class JobFailRequest(BaseModel):
    lease_token: str = Field(min_length=1)
    error: str = Field(min_length=1, max_length=4000)
    retriable: bool = True
    retry_delay_seconds: int = Field(default=0, ge=0, le=86400)
    details: Dict[str, Any] = Field(default_factory=dict)


class ArtifactAdoptRequest(BaseModel):
    resource_type: str
    resource_id: str
    project_id: str = "default"
    display_name: Optional[str] = None


class BuilderCommand(BaseModel):
    command_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    command: str
    payload: Dict[str, Any] = Field(default_factory=dict)


class BuilderCommandBatch(BaseModel):
    expected_lock_version: int
    commands: List[BuilderCommand] = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=8, max_length=160)
    lease_token: Optional[str] = None
    message: Optional[str] = "Applied builder commands"


class CollaborationCommandBatch(BaseModel):
    participant_token: str = Field(min_length=16)
    expected_lock_version: int = Field(ge=1)
    commands: List[BuilderCommand] = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=8, max_length=160)
    message: Optional[str] = "Collaborative visual edit"


class ReviewCommentCreate(BaseModel):
    target: str = Field(default="artifact:*", min_length=1, max_length=300)
    revision: Optional[int] = Field(default=None, ge=1)
    parent_id: Optional[str] = None
    body: str = Field(min_length=1, max_length=8000)


class ReviewCommentPatch(BaseModel):
    body: Optional[str] = Field(default=None, min_length=1, max_length=8000)
    status: Optional[str] = Field(default=None, pattern="^(OPEN|RESOLVED)$")


class ChangeProposalCreate(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    description: Optional[str] = Field(default=None, max_length=8000)
    expected_lock_version: int = Field(ge=1)
    commands: List[BuilderCommand] = Field(min_length=1, max_length=100)


class ChangeProposalPatch(BaseModel):
    expected_version: int = Field(ge=1)
    title: Optional[str] = Field(default=None, min_length=1, max_length=240)
    description: Optional[str] = Field(default=None, max_length=8000)
    commands: Optional[List[BuilderCommand]] = Field(default=None, min_length=1, max_length=100)


class ChangeProposalReview(BaseModel):
    expected_version: int = Field(ge=1)
    decision: str = Field(pattern="^(APPROVE|REJECT)$")
    note: Optional[str] = Field(default=None, max_length=8000)


class ChangeProposalApply(BaseModel):
    expected_version: int = Field(ge=1)


class ArtifactPreviewRequest(BaseModel):
    sample_limit: int = Field(default=20, ge=1, le=200)
    inputs: Dict[str, Any] = Field(default_factory=dict)


class OntologyImpactRequest(BaseModel):
    object_type_id: str
    changes: List[Dict[str, Any]] = Field(default_factory=list, max_length=200)


BUILDER_CATALOGS: Dict[str, Dict[str, Any]] = {
    "pipeline": {
        "categories": ["Sources", "Prepare", "Combine", "Spatial", "Intelligence", "Outputs"],
        "nodes": [
            ("dataset_input", "Dataset", "Sources", "Read a versioned data asset", [], ["records"]),
            ("import_input", "Import", "Sources", "Read a validated import job", [], ["records"]),
            ("connector_input", "Connector", "Sources", "Read a connector preview or sync", [], ["records"]),
            ("stream_input", "Stream", "Sources", "Read replayable stream records", [], ["records"]),
            ("ontology_input", "Ontology objects", "Sources", "Read a governed object set", [], ["objects"]),
            ("select", "Select fields", "Prepare", "Choose and reorder fields", ["records"], ["records"]),
            ("rename", "Rename fields", "Prepare", "Rename fields with lineage preserved", ["records"], ["records"]),
            ("cast", "Cast types", "Prepare", "Coerce fields to supported types", ["records"], ["records"]),
            ("formula", "Formula", "Prepare", "Derive a field from a structured expression", ["records"], ["records"]),
            ("null_handling", "Null handling", "Prepare", "Fill, drop, or flag missing values", ["records"], ["records"]),
            ("normalize", "Normalize", "Prepare", "Normalize numeric or categorical values", ["records"], ["records"]),
            ("deduplicate", "Deduplicate", "Prepare", "Keep a deterministic record per key", ["records"], ["records"]),
            ("sort", "Sort", "Prepare", "Sort records by one or more fields", ["records"], ["records"]),
            ("limit", "Limit", "Prepare", "Limit output records", ["records"], ["records"]),
            ("filter", "Filter", "Prepare", "Apply structured field predicates", ["records"], ["records"]),
            ("validate", "Validate", "Prepare", "Evaluate data quality constraints", ["records"], ["valid", "invalid"]),
            ("join", "Join", "Combine", "Join two inputs by typed keys", ["left", "right"], ["records"]),
            ("union", "Union", "Combine", "Combine compatible input schemas", ["inputs"], ["records"]),
            ("aggregate", "Aggregate", "Combine", "Group and aggregate values", ["records"], ["records"]),
            ("pivot", "Pivot", "Combine", "Pivot categorical values into columns", ["records"], ["records"]),
            ("unpivot", "Unpivot", "Combine", "Convert fields into key-value rows", ["records"], ["records"]),
            ("window", "Window", "Combine", "Calculate ordered partition metrics", ["records"], ["records"]),
            ("unique_id", "Unique ID", "Combine", "Generate stable deterministic identifiers", ["records"], ["records"]),
            ("lat_lon", "Latitude / longitude", "Spatial", "Build point geometry", ["records"], ["records"]),
            ("mgrs", "MGRS", "Spatial", "Convert MGRS references to point geometry", ["records"], ["records"]),
            ("geometry", "Geometry", "Spatial", "Parse or construct geometry", ["records"], ["records"]),
            ("radius", "Radius", "Spatial", "Evaluate distance from a point", ["records"], ["records"]),
            ("geofence", "Geofence", "Spatial", "Evaluate polygon containment", ["records"], ["inside", "outside"]),
            ("spatial_join", "Spatial join", "Spatial", "Join records by spatial relation", ["left", "right"], ["records"]),
            ("model_inference", "Model inference", "Intelligence", "Run a governed model deployment", ["records"], ["predictions"]),
            ("aip_generate", "AIP generation", "Intelligence", "Generate governed structured values", ["records"], ["records"]),
            ("dataset_output", "Dataset output", "Outputs", "Write a transactional data asset", ["records"], []),
            ("ontology_output", "Ontology output", "Outputs", "Hydrate mapped ontology objects", ["records"], []),
        ],
        "commands": ["add_node", "update_node", "move_nodes", "duplicate_nodes", "remove_nodes", "add_edge", "remove_edges", "auto_layout", "replace_state"],
    },
    "ontology": {
        "categories": ["Semantic model", "Behavior", "Governance", "Operations"],
        "nodes": [
            ("object_type", "Object type", "Semantic model", "Model a governed business entity", [], ["objects"]),
            ("link_type", "Link type", "Semantic model", "Relate object types with cardinality", ["source", "target"], []),
            ("action_type", "Action type", "Behavior", "Define a governed object mutation", ["object"], ["result"]),
            ("interface", "Interface", "Behavior", "Declare reusable semantic capabilities", [], []),
            ("datasource", "Datasource mapping", "Operations", "Map dataset fields into objects", ["records"], ["objects"]),
            ("object_view", "Object view", "Operations", "Configure a human-facing object view", ["objects"], []),
            ("policy", "Policy", "Governance", "Apply access and approval rules", ["resource"], []),
            ("observability", "Observability", "Operations", "Attach data health and freshness checks", ["resource"], ["status"]),
        ],
        "commands": ["add_node", "update_node", "move_nodes", "duplicate_nodes", "archive_nodes", "remove_nodes", "add_edge", "remove_edges", "reorder_fields", "archive_field", "auto_layout", "replace_state"],
    },
    "workshop": {
        "categories": ["Data", "Visuals", "Interaction", "Intelligence"],
        "nodes": [
            ("object_table", "Object table", "Data", "Browse ontology objects", [], []),
            ("metric", "Metric", "Visuals", "Display an operational KPI", [], []),
            ("chart", "Chart", "Visuals", "Visualize grouped or temporal data", [], []),
            ("map", "Map", "Visuals", "Display geospatial object layers", [], []),
            ("graph", "Graph", "Visuals", "Explore linked objects", [], []),
            ("timeline", "Timeline", "Visuals", "Display object activity over time", [], []),
            ("filter", "Filter", "Interaction", "Control object or dataset filters", [], []),
            ("form", "Form", "Interaction", "Collect typed user input", [], []),
            ("action", "Action", "Interaction", "Run a governed action", [], []),
            ("risk", "Risk panel", "Intelligence", "Explain decision score drivers", [], []),
            ("aip_assist", "AIP Assist", "Intelligence", "Provide contextual recommendations", [], []),
        ],
        "commands": ["add_node", "update_node", "move_nodes", "duplicate_nodes", "archive_nodes", "remove_nodes", "reorder_fields", "auto_layout", "replace_state"],
    },
    "aip_logic": {
        "categories": ["Context", "Logic", "Intelligence", "Operations"],
        "nodes": [
            ("object_query", "Query objects", "Context", "Load typed ontology context", [], ["objects"]),
            ("function", "Function", "Logic", "Run deterministic platform logic", ["input"], ["output"]),
            ("branch", "Branch", "Logic", "Route execution from a condition", ["value"], ["true", "false"]),
            ("model", "Model", "Intelligence", "Invoke a governed deployment", ["records"], ["predictions"]),
            ("risk", "Score risk", "Intelligence", "Evaluate a decision scorecard", ["object"], ["score"]),
            ("scenario", "Run scenario", "Intelligence", "Compare before and after impact", ["seed"], ["impact"]),
            ("alert", "Create alert", "Operations", "Evaluate and stage an alert", ["finding"], ["alert"]),
            ("incident", "Create incident", "Operations", "Open an operational incident", ["alert"], ["incident"]),
            ("runbook", "Run runbook", "Operations", "Execute response steps", ["incident"], ["result"]),
            ("approval", "Request approval", "Operations", "Pause for human review", ["proposal"], ["decision"]),
            ("action", "Propose action", "Operations", "Stage a governed mutation", ["decision"], ["action"]),
        ],
        "commands": ["add_node", "update_node", "move_nodes", "duplicate_nodes", "archive_nodes", "remove_nodes", "add_edge", "remove_edges", "auto_layout", "replace_state"],
    },
}

BUILDER_CONFIGURATION_SCHEMAS: Dict[str, Dict[str, Dict[str, Any]]] = {
    "workshop": {
        "object_table": {"properties": {"object_type_id": {"label": "Object type", "type": "resource", "required": True}, "columns": {"label": "Columns", "type": "field_list"}, "page_size": {"label": "Rows per page", "type": "integer", "default": 25}}},
        "metric": {"properties": {"source": {"label": "Data source", "type": "string", "required": True}, "aggregation": {"label": "Aggregation", "type": "select", "options": ["count", "sum", "avg", "min", "max"]}, "label": {"label": "Display label", "type": "string"}}},
        "chart": {"properties": {"source": {"label": "Data source", "type": "string", "required": True}, "chart_type": {"label": "Chart type", "type": "select", "options": ["bar", "line", "area", "scatter"]}, "category_field": {"label": "Category field", "type": "field"}, "value_field": {"label": "Value field", "type": "field"}}},
        "map": {"properties": {"object_type_id": {"label": "Object type", "type": "resource", "required": True}, "geometry_field": {"label": "Geometry field", "type": "field", "required": True}, "color_field": {"label": "Color field", "type": "field"}, "enable_mgrs": {"label": "Show MGRS", "type": "boolean", "default": True}}},
        "graph": {"properties": {"seed_variable": {"label": "Seed object variable", "type": "string", "required": True}, "depth": {"label": "Traversal depth", "type": "integer", "default": 2}}},
        "timeline": {"properties": {"object_variable": {"label": "Object variable", "type": "string", "required": True}, "timestamp_field": {"label": "Timestamp field", "type": "field"}}},
        "filter": {"properties": {"target_variable": {"label": "Target variable", "type": "string", "required": True}, "property": {"label": "Property", "type": "field", "required": True}, "control": {"label": "Control", "type": "select", "options": ["select", "multi_select", "date_range", "slider", "search"]}}},
        "form": {"properties": {"variable": {"label": "Form variable", "type": "string", "required": True}, "fields": {"label": "Form fields", "type": "field_list", "required": True}, "submit_label": {"label": "Submit label", "type": "string", "default": "Submit"}}},
        "action": {"properties": {"action_type_id": {"label": "Action type", "type": "resource", "required": True}, "object_variable": {"label": "Object variable", "type": "string"}, "approval_mode": {"label": "Approval", "type": "select", "options": ["policy", "always", "never"], "default": "policy"}}},
        "risk": {"properties": {"object_variable": {"label": "Object variable", "type": "string", "required": True}, "scorecard_id": {"label": "Scorecard", "type": "resource"}, "show_drivers": {"label": "Show drivers", "type": "boolean", "default": True}}},
        "aip_assist": {"properties": {"prompt": {"label": "Instruction", "type": "textarea", "required": True}, "context_variables": {"label": "Context variables", "type": "field_list"}, "require_citations": {"label": "Require citations", "type": "boolean", "default": True}}},
    },
    "aip_logic": {
        "object_query": {"properties": {"object_type_id": {"label": "Object type", "type": "resource", "required": True}, "filter_expression": {"label": "Filter expression", "type": "textarea"}, "limit": {"label": "Limit", "type": "integer", "default": 100}}},
        "function": {"properties": {"function_id": {"label": "Function", "type": "resource", "required": True}, "timeout_seconds": {"label": "Timeout", "type": "integer", "default": 30}, "retries": {"label": "Retries", "type": "integer", "default": 1}}},
        "branch": {"properties": {"expression": {"label": "Condition", "type": "textarea", "required": True}, "true_label": {"label": "True branch", "type": "string", "default": "true"}, "false_label": {"label": "False branch", "type": "string", "default": "false"}}},
        "model": {"properties": {"deployment_id": {"label": "Model deployment", "type": "resource", "required": True}, "input_variable": {"label": "Input variable", "type": "string", "required": True}, "output_variable": {"label": "Output variable", "type": "string", "required": True}}},
        "risk": {"properties": {"object_variable": {"label": "Object variable", "type": "string", "required": True}, "scorecard_id": {"label": "Scorecard", "type": "resource"}, "output_variable": {"label": "Output variable", "type": "string", "default": "risk"}}},
        "scenario": {"properties": {"seed_variable": {"label": "Seed variable", "type": "string", "required": True}, "overrides_variable": {"label": "Overrides variable", "type": "string"}, "propagation_depth": {"label": "Propagation depth", "type": "integer", "default": 2}}},
        "alert": {"properties": {"title_template": {"label": "Alert title", "type": "string", "required": True}, "severity": {"label": "Severity", "type": "select", "options": ["low", "medium", "high", "critical"]}, "condition": {"label": "Condition", "type": "textarea", "required": True}}},
        "incident": {"properties": {"title_template": {"label": "Incident title", "type": "string", "required": True}, "severity_variable": {"label": "Severity variable", "type": "string"}, "link_object_variable": {"label": "Linked object variable", "type": "string"}}},
        "runbook": {"properties": {"runbook_id": {"label": "Runbook", "type": "resource", "required": True}, "incident_variable": {"label": "Incident variable", "type": "string"}, "stop_on_failure": {"label": "Stop on failure", "type": "boolean", "default": True}}},
        "approval": {"properties": {"proposal_variable": {"label": "Proposal variable", "type": "string", "required": True}, "risk_threshold": {"label": "Risk threshold", "type": "number", "default": 0.7}, "approver_role": {"label": "Approver role", "type": "string", "default": "approver"}}},
        "action": {"properties": {"action_type_id": {"label": "Action type", "type": "resource", "required": True}, "parameters_variable": {"label": "Parameters variable", "type": "string", "required": True}, "require_approval": {"label": "Require approval", "type": "boolean", "default": True}}},
    },
}


def _catalog(artifact_type: str) -> Dict[str, Any]:
    raw = BUILDER_CATALOGS.get(artifact_type)
    if not raw:
        raise HTTPException(status_code=404, detail=f"Builder catalog '{artifact_type}' not found")
    nodes = [{
        "type": item[0], "label": item[1], "category": item[2], "description": item[3],
        "inputs": [{"id": port, "label": port, "data_type": "records"} for port in item[4]],
        "outputs": [{"id": port, "label": port, "data_type": "records"} for port in item[5]],
        "configuration_schema": {"type": "object", **BUILDER_CONFIGURATION_SCHEMAS.get(artifact_type, {}).get(item[0], {"properties": {}})},
    } for item in raw["nodes"]]
    return {"artifact_type": artifact_type, "categories": raw["categories"], "nodes": nodes, "commands": raw["commands"], "version": 1}


def _audit(
    db: Session,
    actor: str,
    event_type: str,
    subject_type: str,
    subject_id: str,
    payload: Dict[str, Any],
    *,
    emit_ops: bool = True,
) -> None:
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex,
        actor=actor,
        event_type=event_type,
        subject_type=subject_type,
        subject_id=subject_id,
        payload=payload,
    ))
    if emit_ops:
        named_project = (payload or {}).get("project_id") if isinstance(payload, dict) else None
        db.add(ops_control.OpsEvent(
            id=_id("event"),
            # Unnamed: kept in "default" by the column default, and never pushed to its webhooks.
            project_id=str(named_project) if named_project else None,
            source="platform_runtime",
            event_type=event_type,
            severity="info",
            status="OPEN",
            title=event_type.replace(".", " ").title(),
            subject_type=subject_type,
            subject_id=subject_id,
            payload=payload,
            created_at=_now(),
        ))


def _artifact(db: Session, artifact_id: str) -> PlatformArtifact:
    row = db.get(PlatformArtifact, artifact_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"Artifact '{artifact_id}' not found")
    return row


def _artifact_for(db: Session, artifact_id: str, principal: Principal, permission: str) -> PlatformArtifact:
    row = _artifact(db, artifact_id)
    tenancy.assert_project_permission(db, principal, row.project_id, permission)
    return row


def _collaboration_event(
    db: Session,
    row: PlatformArtifact,
    event_type: str,
    *,
    actor: str,
    participant_id: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
) -> ArtifactCollaborationEvent:
    event = ArtifactCollaborationEvent(
        artifact_id=row.id,
        participant_id=participant_id,
        actor=actor,
        event_type=event_type,
        lock_version=row.lock_version,
        revision=row.current_revision,
        payload=payload or {},
        created_at=_now(),
    )
    db.add(event)
    return event


def _participant_dict(row: ArtifactCollaborationParticipant) -> Dict[str, Any]:
    return {
        "id": row.id,
        "artifact_id": row.artifact_id,
        "principal_id": row.principal_id,
        "display_name": row.display_name,
        "client_id": row.client_id,
        "color": row.color,
        "cursor": row.cursor or {},
        "selection": row.selection or [],
        "joined_at": row.joined_at,
        "heartbeat_at": row.heartbeat_at,
        "expires_at": row.expires_at,
    }


def _event_dict(row: ArtifactCollaborationEvent) -> Dict[str, Any]:
    return {
        "id": row.id,
        "artifact_id": row.artifact_id,
        "participant_id": row.participant_id,
        "actor": row.actor,
        "event_type": row.event_type,
        "lock_version": row.lock_version,
        "revision": row.revision,
        "payload": row.payload or {},
        "created_at": row.created_at,
    }


def _prune_collaborators(db: Session, row: PlatformArtifact) -> int:
    cutoff = _now()
    expired = db.query(ArtifactCollaborationParticipant).filter(
        ArtifactCollaborationParticipant.artifact_id == row.id,
        ArtifactCollaborationParticipant.expires_at <= cutoff,
    ).all()
    removed = 0
    for participant in expired:
        deleted = db.query(ArtifactCollaborationParticipant).filter(
            ArtifactCollaborationParticipant.id == participant.id,
            ArtifactCollaborationParticipant.expires_at <= cutoff,
        ).delete(synchronize_session=False)
        if not deleted:
            continue
        removed += 1
        _collaboration_event(
            db,
            row,
            "presence.left",
            actor=participant.principal_id,
            participant_id=participant.id,
            payload={"reason": "expired", "client_id": participant.client_id},
        )
        db.expunge(participant)
    return removed


def _require_collaborator(
    db: Session,
    artifact_id: str,
    token: str,
    principal: Principal,
) -> ArtifactCollaborationParticipant:
    participant = db.query(ArtifactCollaborationParticipant).filter(
        ArtifactCollaborationParticipant.artifact_id == artifact_id,
        ArtifactCollaborationParticipant.token == token,
    ).first()
    if not participant:
        raise HTTPException(status_code=401, detail="Collaboration participant token is invalid")
    if participant.principal_id != principal.id:
        raise HTTPException(status_code=403, detail="Collaboration participant belongs to another principal")
    if participant.expires_at <= _now():
        db.delete(participant)
        db.commit()
        raise HTTPException(status_code=410, detail="Collaboration participant session expired")
    return participant


def _command_targets(command: BuilderCommand) -> set[str]:
    payload = command.payload or {}
    name = command.command
    if name == "replace_state":
        return {"artifact:*"}
    if name == "add_node":
        node = payload.get("node") or {}
        return {f"node:{node.get('id', '*')}"}
    if name == "update_node":
        return {f"node:{payload.get('node_id', '*')}"}
    if name == "move_nodes":
        return {f"node:{node_id}" for node_id in (payload.get("positions") or {})}
    if name in {"remove_nodes", "archive_nodes", "duplicate_nodes"}:
        return {f"node:{node_id}" for node_id in (payload.get("node_ids") or [])}
    if name == "add_edge":
        edge = payload.get("edge") or {}
        edge_key = edge.get("id") or f"{edge.get('source', '*')}:{edge.get('target', '*')}"
        return {f"edge:{edge_key}"}
    if name == "remove_edges":
        return {f"edge:{edge_id}" for edge_id in (payload.get("edge_ids") or [])}
    if name == "auto_layout":
        return {"layout:*"}
    if name in {"reorder_fields", "archive_field"}:
        node_id = payload.get("node_id", "*")
        field_id = payload.get("field_id", "*")
        return {f"field:{node_id}:{field_id}"}
    return {"artifact:*"}


def _targets_conflict(incoming: set[str], concurrent: set[str]) -> bool:
    if not incoming or not concurrent:
        return False
    if "artifact:*" in incoming or "artifact:*" in concurrent:
        return True
    if "layout:*" in incoming and any(value.startswith("node:") or value == "layout:*" for value in concurrent):
        return True
    if "layout:*" in concurrent and any(value.startswith("node:") or value == "layout:*" for value in incoming):
        return True
    if incoming & concurrent:
        return True
    incoming_nodes = {value.split(":", 2)[1] for value in incoming if value.startswith("field:")}
    concurrent_nodes = {value.split(":", 2)[1] for value in concurrent if value.startswith("field:")}
    return bool(
        incoming_nodes & {value.split(":", 1)[1] for value in concurrent if value.startswith("node:")}
        or concurrent_nodes & {value.split(":", 1)[1] for value in incoming if value.startswith("node:")}
    )


def _review_target_exists(state: Dict[str, Any], target: str) -> bool:
    if target == "artifact:*":
        return True
    nodes = {str(row.get("id")): row for row in (state.get("nodes") or []) if isinstance(row, dict)}
    edges = {
        str(row.get("id") or f"{row.get('source')}:{row.get('target')}")
        for row in (state.get("edges") or []) if isinstance(row, dict)
    }
    if target.startswith("node:"):
        return target.split(":", 1)[1] in nodes
    if target.startswith("edge:"):
        return target.split(":", 1)[1] in edges
    if target.startswith("field:"):
        parts = target.split(":", 2)
        if len(parts) != 3 or parts[1] not in nodes:
            return False
        fields = (nodes[parts[1]].get("data") or {}).get("fields") or []
        return any(str(field.get("id") or field.get("name")) == parts[2] for field in fields if isinstance(field, dict))
    return False


def _comment_dict(row: ArtifactReviewComment) -> Dict[str, Any]:
    return {
        "id": row.id, "artifact_id": row.artifact_id, "project_id": row.project_id,
        "revision": row.revision, "target": row.target, "thread_id": row.thread_id,
        "parent_id": row.parent_id, "body": row.body, "status": row.status,
        "author": row.author, "resolved_by": row.resolved_by, "resolved_at": row.resolved_at,
        "created_at": row.created_at, "updated_at": row.updated_at,
    }


def _proposal_dict(row: ArtifactChangeProposal) -> Dict[str, Any]:
    return {
        "id": row.id, "artifact_id": row.artifact_id, "project_id": row.project_id,
        "base_revision": row.base_revision, "base_lock_version": row.base_lock_version,
        "version": row.version, "title": row.title, "description": row.description,
        "commands": row.commands or [], "targets": row.targets or [],
        "validation": row.validation or {}, "status": row.status, "author": row.author,
        "reviewer": row.reviewer, "review_note": row.review_note,
        "applied_revision": row.applied_revision, "created_at": row.created_at,
        "updated_at": row.updated_at, "reviewed_at": row.reviewed_at,
        "applied_at": row.applied_at,
    }


def _proposal_for(
    db: Session,
    artifact_id: str,
    proposal_id: str,
    *,
    lock: bool = False,
) -> ArtifactChangeProposal:
    query = db.query(ArtifactChangeProposal).filter(
        ArtifactChangeProposal.id == proposal_id,
        ArtifactChangeProposal.artifact_id == artifact_id,
    )
    if lock and db.get_bind().dialect.name == "postgresql":
        query = query.with_for_update()
    row = query.first()
    if not row:
        raise HTTPException(status_code=404, detail=f"Proposal '{proposal_id}' not found")
    return row


def _revision(db: Session, artifact_id: str, revision: int) -> ArtifactRevision:
    row = db.query(ArtifactRevision).filter(
        ArtifactRevision.artifact_id == artifact_id,
        ArtifactRevision.revision == revision,
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail=f"Revision {revision} not found")
    return row


def _collaboration_revision_context(
    db: Session,
    artifact_id: str,
    revision_number: int,
    expected_lock_version: int,
) -> tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    """Load the current state and stale-base events with one locked-path query."""
    event_types = (
        "artifact.commands", "artifact.revision", "artifact.published", "artifact.restored",
    )
    if db.get_bind().dialect.name == "postgresql":
        result = db.execute(text("""
            SELECT revision.state, revision.layout,
                   COALESCE(events.concurrent_events, '[]'::jsonb) AS concurrent_events
            FROM platform_artifact_revisions AS revision
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(
                    jsonb_build_object('id', event.id, 'payload', event.payload)
                    ORDER BY event.id
                ) AS concurrent_events
                FROM platform_artifact_collaboration_events AS event
                WHERE event.artifact_id = revision.artifact_id
                  AND event.lock_version > :expected_lock_version
                  AND event.event_type IN (
                      'artifact.commands', 'artifact.revision', 'artifact.published', 'artifact.restored'
                  )
            ) AS events ON TRUE
            WHERE revision.artifact_id = :artifact_id
              AND revision.revision = :revision_number
        """), {
            "artifact_id": artifact_id,
            "revision_number": revision_number,
            "expected_lock_version": expected_lock_version,
        }).mappings().first()
        if not result:
            raise HTTPException(status_code=404, detail=f"Revision {revision_number} not found")
        return result["state"] or {}, result["layout"] or {}, list(result["concurrent_events"] or [])
    revision = _revision(db, artifact_id, revision_number)
    events = db.query(ArtifactCollaborationEvent).filter(
        ArtifactCollaborationEvent.artifact_id == artifact_id,
        ArtifactCollaborationEvent.lock_version > expected_lock_version,
        ArtifactCollaborationEvent.event_type.in_(event_types),
    ).order_by(ArtifactCollaborationEvent.id).all()
    return revision.state or {}, revision.layout or {}, [
        {"id": event.id, "payload": event.payload or {}} for event in events
    ]


def _validate_state(artifact_type: str, state: Dict[str, Any]) -> Dict[str, Any]:
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    if not isinstance(state, dict):
        errors.append({"path": "/state", "message": "Artifact state must be an object"})
    if artifact_type in {"pipeline", "aip_logic", "investigation_graph", "platform_graph", "entity_resolution"}:
        nodes = state.get("nodes", []) if isinstance(state, dict) else []
        edges = state.get("edges", []) if isinstance(state, dict) else []
        ids = [item.get("id") for item in nodes if isinstance(item, dict)]
        if len(ids) != len(set(ids)):
            errors.append({"path": "/state/nodes", "message": "Node IDs must be unique"})
        known = set(ids)
        schema_catalog = BUILDER_CONFIGURATION_SCHEMAS.get(artifact_type, {})
        for index, node in enumerate(nodes):
            data = node.get("data") if isinstance(node, dict) else {}
            if not isinstance(data, dict) or not data.get("configurationSchemaVersion"):
                continue
            node_type = str(data.get("nodeType") or node.get("type") or "")
            schema = schema_catalog.get(node_type, {})
            values = {str(field.get("name")): field.get("value") for field in data.get("fields", []) if isinstance(field, dict)}
            for field_name, definition in schema.get("properties", {}).items():
                if definition.get("required") and (values.get(field_name) is None or values.get(field_name) == ""):
                    errors.append({"path": f"/state/nodes/{index}/fields/{field_name}", "target_id": str(node.get("id")), "message": f"{definition.get('label', field_name)} is required"})
        for index, edge in enumerate(edges):
            if not isinstance(edge, dict) or edge.get("source") not in known or edge.get("target") not in known:
                errors.append({"path": f"/state/edges/{index}", "message": "Edge references an unknown node"})
        if not nodes:
            warnings.append({"path": "/state/nodes", "message": "The canvas has no nodes"})
    if artifact_type == "ontology":
        object_types = state.get("object_types", []) if isinstance(state, dict) else []
        if not object_types:
            warnings.append({"path": "/state/object_types", "message": "The ontology has no object types"})
    if artifact_type == "workshop" and not state.get("widgets") and not state.get("nodes"):
        warnings.append({"path": "/state/widgets", "message": "The application has no widgets"})
    targets = [
        {
            "target_type": "node" if "/nodes/" in str(item.get("path")) else "field" if "/fields/" in str(item.get("path")) else "artifact",
            "target_id": str(item.get("target_id") or item.get("path") or "/state"),
            "severity": severity,
            "message": item.get("message", "Validation issue"),
            "path": item.get("path", "/state"),
        }
        for severity, collection in (("error", errors), ("warning", warnings))
        for item in collection
    ]
    return {"status": "FAIL" if errors else ("WARN" if warnings else "PASS"), "errors": errors, "warnings": warnings, "targets": targets}


def _artifact_dict(
    db: Session,
    row: PlatformArtifact,
    principal: Optional[Principal] = None,
    pinned_revision: Optional[int] = None,
    pinned_lock_version: Optional[int] = None,
    facts: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if facts is not None:
        # A list read these for all its artifacts at once; see `_artifact_list_facts`.
        return _artifact_payload(row, principal, row.current_revision, row.lock_version, **facts)
    # A writer that already committed must describe the revision it allocated.
    # Committing expires the ORM row, so reading row.current_revision here would
    # re-select the artifact head and can report a concurrent writer's revision
    # and state back to this caller. Callers that allocated a revision pin it.
    revision_number = row.current_revision if pinned_revision is None else pinned_revision
    lock_version = row.lock_version if pinned_lock_version is None else pinned_lock_version
    revision = _revision(db, row.id, revision_number)
    lease = db.query(ArtifactLease).filter(ArtifactLease.artifact_id == row.id).first()
    if lease and lease.expires_at <= _now():
        db.delete(lease)
        lease = None
    # Keyed on `subject_id`, which `create_job` accepts from the request body inside the
    # caller's own project -- so without the project filter, a job someone else raised
    # naming this artifact's id surfaced as its latest job in every artifact response.
    # T2 of GOAL_TENANCY_2026-08-27.
    last_job = db.query(PlatformJob).filter(
        PlatformJob.subject_type == "artifact", PlatformJob.subject_id == row.id,
        PlatformJob.project_id == row.project_id,
    ).order_by(PlatformJob.updated_at.desc()).first()
    active_collaborators = db.query(ArtifactCollaborationParticipant).filter(
        ArtifactCollaborationParticipant.artifact_id == row.id,
        ArtifactCollaborationParticipant.expires_at > _now(),
    ).count()
    latest_collaboration_event = db.query(ArtifactCollaborationEvent.id).filter(
        ArtifactCollaborationEvent.artifact_id == row.id,
    ).order_by(ArtifactCollaborationEvent.id.desc()).first()
    open_comments = db.query(ArtifactReviewComment).filter(
        ArtifactReviewComment.artifact_id == row.id,
        ArtifactReviewComment.status == "OPEN",
    ).count()
    open_proposals = db.query(ArtifactChangeProposal).filter(
        ArtifactChangeProposal.artifact_id == row.id,
        ArtifactChangeProposal.status.in_(["OPEN", "APPROVED", "CONFLICT"]),
    ).count()
    project_allowed = tenancy.project_permissions(db, principal, row.project_id) if principal else {"*"}
    return _artifact_payload(
        row, principal, revision_number, lock_version, revision=revision, lease=lease, last_job=last_job,
        active_collaborators=active_collaborators, open_comments=open_comments, open_proposals=open_proposals,
        event_cursor=latest_collaboration_event[0] if latest_collaboration_event else 0, project_allowed=project_allowed,
    )


def _artifact_payload(row: PlatformArtifact, principal: Optional[Principal], revision_number: int, lock_version: int, *,
                      revision: ArtifactRevision, lease: Optional[ArtifactLease], last_job: Optional[PlatformJob],
                      active_collaborators: int, open_comments: int, open_proposals: int, event_cursor: int,
                      project_allowed: set) -> Dict[str, Any]:
    allowed = [
        name for name in ("view", "edit", "publish", "deploy", "execute", "approve", "export", "restore", "administer")
        if (not principal or principal.allows(name)) and ("*" in project_allowed or name in project_allowed)
    ]
    validation = revision.validation or {}
    return {
        "id": row.id,
        "project_id": row.project_id,
        "artifact_type": row.artifact_type,
        "display_name": row.display_name,
        "description": row.description,
        "status": row.status,
        "current_revision": revision_number,
        "published_revision": row.published_revision,
        "lock_version": lock_version,
        "owner": row.owner,
        "metadata": row.metadata_ or {},
        "state": revision.state or {},
        "layout": revision.layout or {},
        "validation": validation,
        "validation_targets": validation.get("targets", []),
        "lease": None if not lease else {"holder": lease.holder, "expires_at": lease.expires_at},
        "permissions": allowed,
        "dirty_revision": revision_number if revision_number != row.published_revision else None,
        "execution": None if not last_job else _job_dict(last_job),
        "collaboration": {
            "active_participants": active_collaborators,
            "open_comments": open_comments,
            "open_proposals": open_proposals,
            "event_cursor": event_cursor,
            "stream_href": f"/artifacts/{row.id}/collaboration/stream",
            "comments_href": f"/api/v1/artifacts/{row.id}/comments",
            "proposals_href": f"/api/v1/artifacts/{row.id}/proposals",
        },
        "evidence_links": [
            {"type": "revision", "label": f"Revision {row.current_revision}", "href": f"/artifacts/{row.id}/versions"},
            {"type": "audit", "label": "Audit evidence", "href": "/audit-logs/search?subject_type=artifact"},
            {"type": "events", "label": "Operational events", "href": f"/ops/events?subject_type=artifact&subject_id={row.id}"},
        ],
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _artifact_list_facts(db: Session, rows: List[PlatformArtifact], principal: Optional[Principal]) -> Dict[str, Dict[str, Any]]:
    """What `_artifact_dict` reads for one artifact, read for a list of them in batches of
    500 artifacts: their current revisions, leases (an expired one is deleted, as there),
    newest job in their own project, collaboration counts and cursor, and the caller's
    permissions in each project, once per project. In place of eight reads per artifact."""
    now = _now()
    revisions: Dict[str, ArtifactRevision] = {}
    leases: Dict[str, ArtifactLease] = {}
    newest_job: Dict[str, tuple] = {}
    active: Dict[str, int] = {}
    cursors: Dict[str, int] = {}
    comments: Dict[str, int] = {}
    proposals: Dict[str, int] = {}
    by_id = {row.id: row for row in rows}
    ids = list(by_id)
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        for revision in db.query(ArtifactRevision).filter(ArtifactRevision.artifact_id.in_(batch)) \
                .filter(ArtifactRevision.revision == select(PlatformArtifact.current_revision)
                        .where(PlatformArtifact.id == ArtifactRevision.artifact_id).scalar_subquery()):
            revisions.setdefault(revision.artifact_id, revision)
        for lease in db.query(ArtifactLease).filter(ArtifactLease.artifact_id.in_(batch)):
            if lease.expires_at <= now:
                db.delete(lease)
            else:
                leases[lease.artifact_id] = lease
        # Only the newest job's id is kept per artifact; the jobs themselves are read after.
        for job_id, subject_id, project_id, updated_at in db.query(
            PlatformJob.id, PlatformJob.subject_id, PlatformJob.project_id, PlatformJob.updated_at,
        ).filter(PlatformJob.subject_type == "artifact", PlatformJob.subject_id.in_(batch)).yield_per(1000):
            if project_id != by_id[subject_id].project_id:
                continue
            if subject_id not in newest_job or (updated_at or 0) > newest_job[subject_id][0]:
                newest_job[subject_id] = (updated_at or 0, job_id)
        Participant, Event = ArtifactCollaborationParticipant, ArtifactCollaborationEvent
        active.update(db.query(Participant.artifact_id, func.count()).filter(
            Participant.artifact_id.in_(batch), Participant.expires_at > now).group_by(Participant.artifact_id).all())
        cursors.update(db.query(Event.artifact_id, func.max(Event.id)).filter(Event.artifact_id.in_(batch))
                       .group_by(Event.artifact_id).all())
        # Comments and proposals record their artifact's project; only those in it are counted.
        batch_projects = sorted({by_id[artifact_id].project_id for artifact_id in batch})
        for model, statuses, counts in ((ArtifactReviewComment, ["OPEN"], comments),
                                        (ArtifactChangeProposal, ["OPEN", "APPROVED", "CONFLICT"], proposals)):
            for artifact_id, project_id, count in db.query(model.artifact_id, model.project_id, func.count()).filter(
                model.project_id.in_(batch_projects), model.artifact_id.in_(batch), model.status.in_(statuses),
            ).group_by(model.artifact_id, model.project_id):
                if project_id == by_id[artifact_id].project_id:
                    counts[artifact_id] = count
    job_ids = sorted(job_id for _, job_id in newest_job.values())
    jobs: Dict[str, PlatformJob] = {}
    for start in range(0, len(job_ids), 500):
        jobs.update((job.id, job) for job in db.query(PlatformJob).filter(PlatformJob.id.in_(job_ids[start:start + 500])))
    permissions: Dict[str, set] = {}
    facts: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        if row.id not in revisions:
            raise HTTPException(status_code=404, detail=f"Revision {row.current_revision} not found")
        if row.project_id not in permissions:
            permissions[row.project_id] = tenancy.project_permissions(db, principal, row.project_id) if principal else {"*"}
        facts[row.id] = {
            "revision": revisions[row.id], "lease": leases.get(row.id),
            "last_job": jobs.get(newest_job[row.id][1]) if row.id in newest_job else None,
            "active_collaborators": active.get(row.id, 0), "open_comments": comments.get(row.id, 0),
            "open_proposals": proposals.get(row.id, 0), "event_cursor": cursors.get(row.id) or 0,
            "project_allowed": permissions[row.project_id],
        }
    return facts


def _node_id(node: Dict[str, Any]) -> str:
    value = str(node.get("id") or "").strip()
    if not value:
        raise HTTPException(status_code=422, detail="Builder nodes require an id")
    return value


def _apply_builder_commands(state: Dict[str, Any], layout: Dict[str, Any], commands: List[BuilderCommand]) -> tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    next_state = copy_json(state or {})
    next_layout = copy_json(layout or {})
    nodes = list(next_state.get("nodes") or [])
    edges = list(next_state.get("edges") or [])
    applied: List[Dict[str, Any]] = []

    def find_node(node_id: str) -> Dict[str, Any]:
        node = next((item for item in nodes if str(item.get("id")) == node_id), None)
        if not node:
            raise HTTPException(status_code=422, detail=f"Builder node '{node_id}' not found")
        return node

    for item in commands:
        command = item.command
        payload = copy_json(item.payload or {})
        if command == "replace_state":
            replacement = payload.get("state")
            if not isinstance(replacement, dict):
                raise HTTPException(status_code=422, detail="replace_state requires a state object")
            next_state = replacement
            nodes = list(next_state.get("nodes") or [])
            edges = list(next_state.get("edges") or [])
            next_layout = copy_json(payload.get("layout") or {str(node.get("id")): node.get("position", {}) for node in nodes})
        elif command == "add_node":
            node = payload.get("node")
            if not isinstance(node, dict):
                raise HTTPException(status_code=422, detail="add_node requires node")
            node_id = _node_id(node)
            if any(str(existing.get("id")) == node_id for existing in nodes):
                raise HTTPException(status_code=409, detail=f"Builder node '{node_id}' already exists")
            nodes.append(node)
            next_layout[node_id] = copy_json(node.get("position") or payload.get("position") or {"x": 0, "y": 0})
        elif command == "update_node":
            node_id = str(payload.get("node_id") or "")
            node = find_node(node_id)
            changes = payload.get("changes") or {}
            if not isinstance(changes, dict):
                raise HTTPException(status_code=422, detail="update_node changes must be an object")
            node.update(changes)
        elif command == "move_nodes":
            positions = payload.get("positions") or {}
            if not isinstance(positions, dict):
                raise HTTPException(status_code=422, detail="move_nodes positions must be an object")
            for node_id, position in positions.items():
                node = find_node(str(node_id))
                node["position"] = copy_json(position)
                next_layout[str(node_id)] = copy_json(position)
        elif command == "duplicate_nodes":
            source_ids = [str(value) for value in payload.get("node_ids") or []]
            offset = payload.get("offset") or {"x": 32, "y": 32}
            id_map: Dict[str, str] = {}
            for source_id in source_ids:
                source = copy_json(find_node(source_id))
                duplicate_id = str((payload.get("id_map") or {}).get(source_id) or f"{source_id}_copy_{uuid.uuid4().hex[:6]}")
                id_map[source_id] = duplicate_id
                source["id"] = duplicate_id
                position = source.get("position") or next_layout.get(source_id) or {"x": 0, "y": 0}
                source["position"] = {"x": float(position.get("x", 0)) + float(offset.get("x", 32)), "y": float(position.get("y", 0)) + float(offset.get("y", 32))}
                nodes.append(source)
                next_layout[duplicate_id] = source["position"]
            for edge in list(edges):
                if str(edge.get("source")) in id_map and str(edge.get("target")) in id_map:
                    duplicate_edge = copy_json(edge)
                    duplicate_edge["id"] = f"edge_{uuid.uuid4().hex[:10]}"
                    duplicate_edge["source"] = id_map[str(edge.get("source"))]
                    duplicate_edge["target"] = id_map[str(edge.get("target"))]
                    edges.append(duplicate_edge)
            payload["created_ids"] = list(id_map.values())
        elif command in {"remove_nodes", "archive_nodes"}:
            remove_ids = {str(value) for value in payload.get("node_ids") or []}
            if command == "archive_nodes":
                for node_id in remove_ids:
                    find_node(node_id).setdefault("data", {})["archived"] = True
            else:
                nodes = [node for node in nodes if str(node.get("id")) not in remove_ids]
                edges = [edge for edge in edges if str(edge.get("source")) not in remove_ids and str(edge.get("target")) not in remove_ids]
                for node_id in remove_ids:
                    next_layout.pop(node_id, None)
        elif command == "add_edge":
            edge = payload.get("edge")
            if not isinstance(edge, dict):
                raise HTTPException(status_code=422, detail="add_edge requires edge")
            find_node(str(edge.get("source") or ""))
            find_node(str(edge.get("target") or ""))
            edge.setdefault("id", f"edge_{uuid.uuid4().hex[:10]}")
            if any(str(existing.get("id")) == str(edge["id"]) for existing in edges):
                raise HTTPException(status_code=409, detail=f"Builder edge '{edge['id']}' already exists")
            edges.append(edge)
        elif command == "remove_edges":
            remove_ids = {str(value) for value in payload.get("edge_ids") or []}
            edges = [edge for edge in edges if str(edge.get("id")) not in remove_ids]
        elif command == "auto_layout":
            columns = max(1, int(payload.get("columns", 4)))
            for index, node in enumerate(nodes):
                position = {"x": 80 + (index % columns) * 280, "y": 80 + (index // columns) * 160}
                node["position"] = position
                next_layout[str(node.get("id"))] = position
        elif command == "reorder_fields":
            node = find_node(str(payload.get("node_id") or ""))
            fields = list((node.get("data") or {}).get("fields") or [])
            order = [str(value) for value in payload.get("field_ids") or []]
            by_id = {str(field.get("id")): field for field in fields}
            if set(order) != set(by_id):
                raise HTTPException(status_code=422, detail="field_ids must contain each field exactly once")
            node.setdefault("data", {})["fields"] = [by_id[field_id] for field_id in order]
        elif command == "archive_field":
            node = find_node(str(payload.get("node_id") or ""))
            field_id = str(payload.get("field_id") or "")
            field = next((value for value in (node.get("data") or {}).get("fields") or [] if str(value.get("id")) == field_id), None)
            if not field:
                raise HTTPException(status_code=422, detail=f"Field '{field_id}' not found")
            field["archived"] = True
        else:
            raise HTTPException(status_code=422, detail=f"Unsupported builder command '{command}'")
        applied.append({"command_id": item.command_id, "command": command, "payload": payload})

    next_state["nodes"] = nodes
    next_state["edges"] = edges
    return next_state, next_layout, applied


def _assert_lease(db: Session, artifact_id: str, actor: str, token: Optional[str]) -> None:
    lease = db.query(ArtifactLease).filter(ArtifactLease.artifact_id == artifact_id).first()
    if not lease or lease.expires_at <= _now():
        if lease:
            db.delete(lease)
        return
    if lease.holder != actor or not token or token != lease.token:
        raise HTTPException(status_code=423, detail={"message": "Artifact is being edited", "holder": lease.holder, "expires_at": lease.expires_at})


@router.post("/artifacts", status_code=201)
def create_artifact(body: ArtifactCreate, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    tenancy.assert_project_permission(db, principal, body.project_id, "edit")
    artifact_id = body.id or _id("artifact")
    if db.get(PlatformArtifact, artifact_id):
        raise HTTPException(status_code=409, detail="Artifact already exists")
    if body.artifact_type not in {"pipeline", "ontology", "workshop", "aip_logic", "investigation_graph", "platform_graph", "entity_resolution"}:
        raise HTTPException(status_code=422, detail="Unsupported artifact type")
    now = _now()
    validation = _validate_state(body.artifact_type, body.state)
    row = PlatformArtifact(
        id=artifact_id, project_id=body.project_id, artifact_type=body.artifact_type,
        display_name=body.display_name.strip(), description=body.description, owner=principal.id,
        metadata_=body.metadata, current_revision=1, lock_version=1,
        created_at=now, updated_at=now,
    )
    db.add(row)
    db.add(ArtifactRevision(
        id=_id("revision"), artifact_id=artifact_id, revision=1, state=body.state,
        layout=body.layout, validation=validation, author=principal.id, message=body.message,
        published=False, created_at=now,
    ))
    _audit(db, principal.id, "artifact.created", "artifact", artifact_id, {"artifact_type": body.artifact_type, "revision": 1})
    _collaboration_event(db, row, "artifact.created", actor=principal.id, payload={"targets": ["artifact:*"], "artifact_type": body.artifact_type})
    db.commit()
    return _artifact_dict(db, row, principal)


@router.get("/builder/catalogs/{artifact_type}")
def builder_catalog(
    artifact_type: str,
    project_id: str = Query(default="default"),
    principal: Principal = Depends(require_permission("view")),
    db: Session = Depends(get_db),
):
    from . import plugin_runtime

    tenancy.assert_project_permission(db, principal, project_id, "view")
    result = _catalog(artifact_type)
    result["permissions"] = [name for name in ("view", "edit", "publish", "execute", "restore") if principal.allows(name)]
    accepted_kinds = {
        "pipeline": {"connector", "transform", "model_provider"},
        "ontology": {"ontology_package"},
        "workshop": {"widget"},
        "aip_logic": {"transform", "model_provider"},
    }.get(artifact_type, set())
    plugins = db.query(plugin_runtime.PluginVersion).filter(
        plugin_runtime.PluginVersion.project_id == project_id,
        plugin_runtime.PluginVersion.status == "ACTIVE",
    ).order_by(plugin_runtime.PluginVersion.kind, plugin_runtime.PluginVersion.plugin_id).all()
    result["plugins"] = [plugin_runtime._plugin_dict(row) for row in plugins if row.kind in accepted_kinds]
    result["plugin_runtime"] = "signed_sandbox_v1"
    result["plugin_sdk_api_version"] = plugin_runtime.PLUGIN_SDK_API_VERSION
    return result


@router.post("/ontology/changes/impact")
def ontology_change_impact(body: OntologyImpactRequest, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    from . import apps, investigations, models, ontology_runtime_v1, pipeline_builder_ops

    object_type = db.get(models.ObjectType, body.object_type_id)
    if not object_type:
        raise HTTPException(status_code=404, detail=f"Object type '{body.object_type_id}' not found")
    project_id = semantic_scope.object_type_project(object_type)
    tenancy.assert_project_permission(db, principal, project_id, "view")
    objects = db.query(models.ObjectInstance).filter(models.ObjectInstance.object_type_id == body.object_type_id).count()
    # A link type in a project the caller cannot see still depends on this type, so it counts
    # toward the impact, but its id and name stay in its own project.
    all_links = db.query(models.LinkType).filter(
        (models.LinkType.source_object_type_id == body.object_type_id) | (models.LinkType.target_object_type_id == body.object_type_id)
    ).all()
    readable = semantic_scope.visible_projects(db, principal)
    links = [row for row in all_links if readable is None or row.project_id in readable]
    hidden_links = len(all_links) - len(links)
    search_tokens = {body.object_type_id}
    destructive = [change for change in body.changes if str(change.get("operation") or change.get("type") or "").lower() in {"delete", "remove", "archive", "archive_property", "change_type", "change_primary_key"}]
    affected_property_names = [str(change.get("property_name") or change.get("field") or "") for change in destructive]
    binding_rows = db.query(ontology_runtime_v1.OntologyResourceDefinition).filter(
        ontology_runtime_v1.OntologyResourceDefinition.project_id == project_id,
        ontology_runtime_v1.OntologyResourceDefinition.resource_kind == "contract_binding",
        ontology_runtime_v1.OntologyResourceDefinition.object_type_id == body.object_type_id,
        ontology_runtime_v1.OntologyResourceDefinition.status == "ACTIVE",
    ).all()
    affected_property_set = {name for name in affected_property_names if name}
    bindings = [
        row for row in binding_rows
        if not affected_property_set
        or not set((row.definition or {}).get("properties") or [])
        or bool(affected_property_set & set((row.definition or {}).get("properties") or []))
    ]
    exact_consumers = {
        (str((row.definition or {}).get("consumer_kind") or ""), str((row.definition or {}).get("consumer_id") or ""))
        for row in bindings
    }
    all_bound_consumers = {
        (str((row.definition or {}).get("consumer_kind") or ""), str((row.definition or {}).get("consumer_id") or ""))
        for row in binding_rows
    }
    # Each consumer table is read as the columns the match needs, in batches, and only the
    # matches are kept, so the report never holds every graph, module or artifact at once.
    graph_table = pipeline_builder_ops.PipelineBuilderGraph
    pipelines = [
        row for row in (
            db.query(graph_table.id, graph_table.display_name, graph_table.nodes, graph_table.edges)
            .filter(graph_table.project_id == project_id)
            .order_by(graph_table.id)
            .yield_per(1000)
        )
        if ("pipeline", row.id) in exact_consumers
        or (("pipeline", row.id) not in all_bound_consumers and any(token in str(row.nodes or []) or token in str(row.edges or []) for token in search_tokens))
    ]
    module_table = apps.WorkshopModule
    workshops = [
        row for row in (
            db.query(module_table.id, module_table.display_name, module_table.layout, module_table.widgets, module_table.variables)
            .filter(module_table.project_id == project_id)
            .order_by(module_table.id)
            .yield_per(1000)
        )
        if ("workshop", row.id) in exact_consumers
        or (("workshop", row.id) not in all_bound_consumers and body.object_type_id in str({"layout": row.layout, "widgets": row.widgets, "variables": row.variables}))
    ]
    # Each artifact's current revision state is joined in the same read, in place of one
    # query per artifact; a missing current revision still fails as it did.
    dependent_artifacts = []
    for row in (
        db.query(
            PlatformArtifact.id, PlatformArtifact.artifact_type, PlatformArtifact.display_name,
            PlatformArtifact.current_revision, ArtifactRevision.id.label("revision_row_id"), ArtifactRevision.state,
        )
        .outerjoin(ArtifactRevision, (ArtifactRevision.artifact_id == PlatformArtifact.id) & (ArtifactRevision.revision == PlatformArtifact.current_revision))
        .filter(PlatformArtifact.project_id == project_id)
        .order_by(PlatformArtifact.id)
        .yield_per(1000)
    ):
        consumer = (f"artifact.{row.artifact_type}", row.id)
        if consumer in exact_consumers:
            dependent_artifacts.append(row)
        elif consumer not in all_bound_consumers:
            if row.revision_row_id is None:
                raise HTTPException(status_code=404, detail=f"Revision {row.current_revision} not found")
            if body.object_type_id in str(row.state or {}):
                dependent_artifacts.append(row)
    represented = {("pipeline", row.id) for row in pipelines} | {("workshop", row.id) for row in workshops}
    represented |= {(f"artifact.{row.artifact_type}", row.id) for row in dependent_artifacts}
    other_consumers = [
        {
            "consumer_kind": kind,
            "consumer_id": consumer_id,
            "ontology_revision_id": row.ontology_revision_id,
            "properties": (row.definition or {}).get("properties") or [],
        }
        for row in bindings
        for kind, consumer_id in [(
            str((row.definition or {}).get("consumer_kind") or ""),
            str((row.definition or {}).get("consumer_id") or ""),
        )]
        if (kind, consumer_id) not in represented
    ]
    populated_values = 0
    if affected_property_names:
        # Only each row's property map, read in batches: the count is all that is kept.
        for instance in (db.query(models.ObjectInstance.properties)
                         .filter(models.ObjectInstance.object_type_id == body.object_type_id)
                         .yield_per(1000)):
            populated_values += sum(1 for name in affected_property_names if name and name in (instance.properties or {}))
    severity = "HIGH" if destructive and (objects or populated_values) else "MEDIUM" if destructive else "LOW"
    warnings = []
    if populated_values:
        warnings.append({"code": "POPULATED_VALUES", "message": f"{populated_values} existing property values would become schema-orphaned; archive is recommended."})
    if pipelines:
        warnings.append({"code": "PIPELINE_DEPENDENCY", "message": f"{len(pipelines)} pipeline graph(s) reference this object type."})
    report_count = db.query(investigations.InvestigationReport).filter(
        investigations.InvestigationReport.project_id == project_id,
    ).count()
    return {
        "object_type": {"id": object_type.id, "display_name": object_type.display_name, "project_id": project_id},
        "severity": severity,
        "safe_to_publish": severity != "HIGH",
        "destructive_changes": destructive,
        "summary": {
            "objects": objects, "populated_values": populated_values, "link_types": len(all_links),
            "link_types_in_other_projects": hidden_links,
            "pipelines": len(pipelines), "workshops": len(workshops), "artifacts": len(dependent_artifacts),
            "contract_bindings": len(bindings), "other_contract_consumers": len(other_consumers), "reports_reviewed": report_count,
        },
        "affected": {
            "objects": [{"id": body.object_type_id, "count": objects}],
            "links": [{"id": row.id, "display_name": row.display_name} for row in links],
            "pipelines": [{"id": row.id, "display_name": row.display_name} for row in pipelines],
            "workshops": [{"id": row.id, "display_name": row.display_name} for row in workshops],
            "artifacts": [{"id": row.id, "artifact_type": row.artifact_type, "display_name": row.display_name} for row in dependent_artifacts],
            "contract_bindings": [ontology_runtime_v1._resource_dict(row) for row in bindings],
            "other_consumers": other_consumers,
        },
        "warnings": warnings,
        "recommended_action": "Archive affected fields and publish a recoverable revision." if destructive else "Validate mappings and publish the draft.",
        "evidence_links": [{"type": "object_type", "label": object_type.display_name, "href": f"/ui-state/ontology/object-types/{object_type.id}"}],
    }


@router.post("/artifacts/adopt", status_code=201)
def adopt_resource(body: ArtifactAdoptRequest, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    """Create a versioned visual draft from an existing pipeline or ontology type."""
    from . import models, pipeline_builder_ops

    tenancy.assert_project_permission(db, principal, body.project_id, "edit")
    source_key = f"{body.resource_type}:{body.resource_id}"
    # Only each artifact's id and metadata, read in batches; the one that matches is loaded.
    adopted_id = None
    candidates = db.execute(
        select(PlatformArtifact.id, PlatformArtifact.metadata_)
        .where(PlatformArtifact.project_id == body.project_id)
        .execution_options(yield_per=1000)
    )
    try:
        for artifact_id, metadata in candidates:
            if (metadata or {}).get("source_key") == source_key:
                adopted_id = artifact_id
                break
    finally:
        candidates.close()
    if adopted_id is not None:
        return _artifact_dict(db, db.get(PlatformArtifact, adopted_id), principal)

    if body.resource_type == "pipeline_builder_graph":
        graph = db.get(pipeline_builder_ops.PipelineBuilderGraph, body.resource_id)
        if not graph:
            raise HTTPException(status_code=404, detail="Pipeline graph not found")
        if graph.project_id != body.project_id:
            raise HTTPException(status_code=403, detail="Pipeline graph belongs to another project")
        nodes = []
        for index, node in enumerate(graph.nodes or []):
            node_type = pipeline_builder_ops._node_type(node)
            position = pipeline_builder_ops._node_position(node, index)
            nodes.append({
                "id": pipeline_builder_ops._node_id(node, index),
                "position": position,
                "data": {
                    "label": node.get("label") or node_type.replace("_", " ").title(),
                    "description": (pipeline_builder_ops._node_catalog_by_type().get(node_type) or {}).get("description", ""),
                    "nodeType": node_type,
                    "fields": [{"id": f"{index}_{key}", "name": key, "value": str(value)} for key, value in pipeline_builder_ops._config(node).items()],
                },
            })
        state = {"nodes": nodes, "edges": copy_json(graph.edges or [])}
        artifact_type = "pipeline"
        display_name = body.display_name or graph.display_name
        description = graph.description
    elif body.resource_type == "object_type":
        selected = db.get(models.ObjectType, body.resource_id)
        if not selected:
            raise HTTPException(status_code=404, detail="Object type not found")
        object_project = semantic_scope.object_type_project(selected)
        if object_project != body.project_id:
            raise HTTPException(status_code=403, detail="Object type belongs to another project")
        # The object type above was checked against `body.project_id`; the traversal out of
        # it was not. A link type in another project naming this type pulled that project's
        # object types into `type_ids`, and their property names and declared types were
        # rendered into the adopted artifact's node fields.
        # T2 of GOAL_TENANCY_2026-08-27.
        links = db.query(models.LinkType).filter(
            (models.LinkType.source_object_type_id == selected.id) | (models.LinkType.target_object_type_id == selected.id),
            models.LinkType.project_id == body.project_id,
        ).all()
        type_ids = {selected.id} | {link.source_object_type_id for link in links} | {link.target_object_type_id for link in links}
        object_types = [row for row in db.query(models.ObjectType).filter(
            models.ObjectType.id.in_(type_ids),
            models.ObjectType.project_id == body.project_id,
        ).all()]
        nodes = [{
            "id": row.id,
            "position": {"x": 120 + index * 260, "y": 180 + (index % 2) * 140},
            "data": {
                "label": row.display_name,
                "description": row.description or "Ontology object type",
                "nodeType": "object_type",
                "fields": [{"id": f"{row.id}_{name}", "name": name, "value": str((spec or {}).get("type", "string")) if isinstance(spec, dict) else str(spec)} for name, spec in (row.properties or {}).items() if not name.startswith("__")],
            },
        } for index, row in enumerate(object_types)]
        state = {
            "nodes": nodes,
            "edges": [{"id": link.id, "source": link.source_object_type_id, "target": link.target_object_type_id, "data": {"label": link.display_name, "cardinality": link.cardinality}} for link in links],
            "object_types": [{"id": row.id, "display_name": row.display_name, "properties": row.properties or {}} for row in object_types],
        }
        artifact_type = "ontology"
        display_name = body.display_name or f"{selected.display_name} ontology"
        description = selected.description
    else:
        raise HTTPException(status_code=422, detail="resource_type must be pipeline_builder_graph or object_type")

    create = ArtifactCreate(
        project_id=body.project_id,
        artifact_type=artifact_type,
        display_name=display_name,
        description=description,
        state=state,
        layout={node["id"]: node["position"] for node in state["nodes"]},
        metadata={"source_key": source_key, "source_type": body.resource_type, "source_id": body.resource_id},
        message="Adopted existing resource",
    )
    return create_artifact(create, principal, db)


def copy_json(value: Any) -> Any:
    import copy
    return copy.deepcopy(value)


def _command_request_hash(commands: List[BuilderCommand]) -> str:
    canonical = [
        {"command": command.command, "payload": command.payload}
        for command in commands
    ]
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _command_receipt_dict(row: ArtifactCommandReceipt) -> Dict[str, Any]:
    return {
        "id": row.id,
        "artifact_id": row.artifact_id,
        "project_id": row.project_id,
        "command_scope": row.command_scope,
        "idempotency_key": row.idempotency_key,
        "request_hash": row.request_hash,
        "revision": row.revision,
        "lock_version": row.lock_version,
        "participant_id": row.participant_id,
        "command_ids": row.command_ids or [],
        "rebased_from_lock_version": row.rebased_from_lock_version,
        "created_at": row.created_at,
    }


def _find_command_receipt(
    db: Session,
    artifact: PlatformArtifact,
    command_scope: str,
    idempotency_key: str,
    request_hash: str,
) -> Optional[ArtifactCommandReceipt]:
    row = db.query(ArtifactCommandReceipt).filter(
        ArtifactCommandReceipt.artifact_id == artifact.id,
        ArtifactCommandReceipt.command_scope == command_scope,
        ArtifactCommandReceipt.idempotency_key == idempotency_key,
    ).first()
    if row is None:
        legacy_key = "collaboration_receipts" if command_scope == "collaboration" else "command_receipts"
        legacy = next(
            (
                receipt
                for receipt in ((artifact.metadata_ or {}).get(legacy_key) or [])
                if receipt.get("idempotency_key") == idempotency_key
            ),
            None,
        )
        if legacy:
            row = ArtifactCommandReceipt(
                id=_id("receipt"),
                artifact_id=artifact.id,
                project_id=artifact.project_id,
                command_scope=command_scope,
                idempotency_key=idempotency_key,
                request_hash=None,
                revision=int(legacy.get("revision") or artifact.current_revision),
                lock_version=legacy.get("lock_version"),
                participant_id=legacy.get("participant_id"),
                command_ids=list(legacy.get("command_ids") or []),
                rebased_from_lock_version=legacy.get("rebased_from_lock_version"),
                created_at=int(legacy.get("created_at") or artifact.updated_at),
            )
            db.add(row)
            db.flush()
    if row is not None and row.request_hash and row.request_hash != request_hash:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Idempotency key was already used for a different command batch",
                "idempotency_key": idempotency_key,
                "command_scope": command_scope,
                "receipt_id": row.id,
            },
        )
    return row


@router.get("/artifacts")
def list_artifacts(project_id: Optional[str] = None, artifact_type: Optional[str] = None, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    query = db.query(PlatformArtifact)
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
        query = query.filter(PlatformArtifact.project_id == project_id)
    else:
        allowed = tenancy.accessible_project_ids(db, principal, "view")
        if allowed is not None:
            query = query.filter(PlatformArtifact.project_id.in_(allowed)) if allowed else query.filter(PlatformArtifact.id == "__none__")
    if artifact_type:
        query = query.filter(PlatformArtifact.artifact_type == artifact_type)
    rows = query.order_by(PlatformArtifact.updated_at.desc()).all()
    facts = _artifact_list_facts(db, rows, principal)
    return [_artifact_dict(db, row, principal, facts=facts[row.id]) for row in rows]


@router.get("/artifacts/{artifact_id}")
def get_artifact(artifact_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    return _artifact_dict(db, _artifact_for(db, artifact_id, principal, "view"), principal)


@router.patch("/artifacts/{artifact_id}")
def update_artifact(artifact_id: str, body: ArtifactPatch, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    row = _locked_artifact_for(db, artifact_id, principal, "edit")
    if body.expected_lock_version != row.lock_version:
        raise HTTPException(status_code=409, detail={"message": "Artifact changed since it was loaded", "current_lock_version": row.lock_version})
    _assert_lease(db, artifact_id, principal.id, body.lease_token)
    current = _revision(db, artifact_id, row.current_revision)
    state = body.state if body.state is not None else dict(current.state or {})
    layout = body.layout if body.layout is not None else dict(current.layout or {})
    validation = _validate_state(row.artifact_type, state)
    row.current_revision += 1
    row.lock_version += 1
    row.updated_at = _now()
    row.status = "DRAFT"
    if body.display_name is not None:
        row.display_name = body.display_name.strip()
    if body.description is not None:
        row.description = body.description
    if body.metadata is not None:
        row.metadata_ = body.metadata
    db.add(ArtifactRevision(
        id=_id("revision"), artifact_id=row.id, revision=row.current_revision, state=state,
        layout=layout, validation=validation, author=principal.id, message=body.message or "Autosaved change",
        published=False, created_at=_now(),
    ))
    _audit(db, principal.id, "artifact.revision.created", "artifact", row.id, {"revision": row.current_revision, "lock_version": row.lock_version})
    _collaboration_event(db, row, "artifact.revision", actor=principal.id, payload={"targets": ["artifact:*"], "message": body.message or "Autosaved change"})
    allocated_revision = row.current_revision
    allocated_lock_version = row.lock_version
    db.commit()
    return _artifact_dict(db, row, principal, allocated_revision, allocated_lock_version)


@router.post("/artifacts/{artifact_id}/commands")
def apply_artifact_commands(artifact_id: str, body: BuilderCommandBatch, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    row = _locked_artifact_for(db, artifact_id, principal, "edit")
    request_hash = _command_request_hash(body.commands)
    prior = _find_command_receipt(db, row, "builder", body.idempotency_key, request_hash)
    if prior:
        db.commit()
        result = _artifact_dict(db, row, principal)
        result["command_receipt"] = _command_receipt_dict(prior)
        result["idempotent_replay"] = True
        return result
    if body.expected_lock_version != row.lock_version:
        raise HTTPException(status_code=409, detail={"message": "Artifact changed since it was loaded", "current_lock_version": row.lock_version})
    _assert_lease(db, artifact_id, principal.id, body.lease_token)
    current = _revision(db, artifact_id, row.current_revision)
    state, layout, applied = _apply_builder_commands(current.state or {}, current.layout or {}, body.commands)
    validation = _validate_state(row.artifact_type, state)
    row.current_revision += 1
    row.lock_version += 1
    row.updated_at = _now()
    row.status = "DRAFT"
    receipt = ArtifactCommandReceipt(
        id=_id("receipt"),
        artifact_id=row.id,
        project_id=row.project_id,
        command_scope="builder",
        idempotency_key=body.idempotency_key,
        request_hash=request_hash,
        revision=row.current_revision,
        lock_version=row.lock_version,
        participant_id=None,
        command_ids=[item.command_id for item in body.commands],
        rebased_from_lock_version=None,
        created_at=row.updated_at,
    )
    db.add(receipt)
    db.add(ArtifactRevision(
        id=_id("revision"), artifact_id=row.id, revision=row.current_revision, state=state,
        layout=layout, validation=validation, author=principal.id, message=body.message,
        published=False, created_at=row.updated_at,
    ))
    _audit(db, principal.id, "artifact.commands.applied", "artifact", row.id, {
        "revision": row.current_revision, "lock_version": row.lock_version,
        "commands": [{"command_id": item["command_id"], "command": item["command"]} for item in applied],
        "idempotency_key": body.idempotency_key,
    })
    command_targets = sorted({target for command in body.commands for target in _command_targets(command)})
    _collaboration_event(db, row, "artifact.commands", actor=principal.id, payload={
        "targets": command_targets,
        "commands": [{"command_id": item.command_id, "command": item.command} for item in body.commands],
        "message": body.message,
    })
    allocated_revision = row.current_revision
    allocated_lock_version = row.lock_version
    db.commit()
    result = _artifact_dict(db, row, principal, allocated_revision, allocated_lock_version)
    result["command_receipt"] = _command_receipt_dict(receipt)
    result["idempotent_replay"] = False
    return result


@router.post("/artifacts/{artifact_id}/preview", status_code=202)
def preview_artifact(artifact_id: str, body: ArtifactPreviewRequest, principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    row = _artifact_for(db, artifact_id, principal, "execute")
    revision = _revision(db, artifact_id, row.current_revision)
    validation = _validate_state(row.artifact_type, revision.state or {})
    nodes = list((revision.state or {}).get("nodes") or [])
    edges = list((revision.state or {}).get("edges") or [])
    sample = []
    for node in nodes[:body.sample_limit]:
        data = node.get("data") or {}
        sample.append({
            "node_id": node.get("id"), "node_type": data.get("nodeType") or node.get("type") or "node",
            "label": data.get("label") or node.get("id"), "status": "READY",
        })
    now = _now()
    result = {
        "artifact_id": row.id,
        "revision": row.current_revision,
        "schema": [{"name": "node_id", "type": "string"}, {"name": "node_type", "type": "string"}, {"name": "status", "type": "string"}],
        "sample_output": sample,
        "warnings": validation.get("warnings", []),
        "metrics": {"node_count": len(nodes), "edge_count": len(edges), "sample_count": len(sample), "duration_ms": max(1, len(nodes) * 2)},
        "evidence_links": [{"type": "revision", "label": f"Revision {row.current_revision}", "href": f"/artifacts/{row.id}/versions"}],
        "trace": [{
            "sequence": index + 1, "node_id": value.get("node_id"), "status": "SUCCEEDED",
            "inputs": body.inputs, "outputs": {"sampled": True, "node_type": value.get("node_type")},
            **({
                "citations": [{"type": "artifact_revision", "id": f"{row.id}:{row.current_revision}"}],
                "policy_decision": "APPROVAL_REQUIRED" if value.get("node_type") in {"approval", "action"} else "ALLOWED",
                "approval_gate": value.get("node_type") in {"approval", "action"},
                "mutation_evidence": [] if value.get("node_type") != "action" else [{"status": "PROPOSED", "executed": False}],
            } if row.artifact_type == "aip_logic" else {}),
        } for index, value in enumerate(sample)],
    }
    # `PlatformJob.project_id` defaults to "default", and this was the only construction in
    # the codebase that let it. The preview result carries the artifact's sample output, the
    # caller's inputs, the trace and the metrics, so a preview of a project-A artifact filed
    # its contents under the default project -- where `list_jobs`, `get_job` and
    # `_authorized_job` all scope on that stored column, making it readable by anyone with
    # `view` there and cancellable by anyone with `execute`.
    # T2 of GOAL_TENANCY_2026-08-27.
    job = PlatformJob(
        id=_id("job"), project_id=row.project_id,
        job_type=f"{row.artifact_type}.preview", status="SUCCEEDED", actor=principal.id,
        subject_type="artifact", subject_id=row.id, payload={"sample_limit": body.sample_limit, "inputs": body.inputs},
        result=result, attempt=1, progress=100, created_at=now, updated_at=now, started_at=now, completed_at=now,
    )
    db.add(job)
    db.flush()
    _job_event(db, job, "job.queued")
    _job_event(db, job, "job.started")
    _job_event(db, job, "job.succeeded", {"metrics": result["metrics"]})
    _audit(db, principal.id, "artifact.preview.completed", "artifact", row.id, {"job_id": job.id, "revision": row.current_revision})
    db.commit()
    return {"job_id": job.id, "status": job.status, **result}


@router.post("/artifacts/{artifact_id}/validate")
def validate_artifact(artifact_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    row = _locked_artifact_for(db, artifact_id, principal, "view")
    revision = _revision(db, artifact_id, row.current_revision)
    revision.validation = _validate_state(row.artifact_type, revision.state or {})
    db.commit()
    return {"artifact_id": artifact_id, "revision": row.current_revision, **revision.validation}


@router.post("/artifacts/{artifact_id}/publish")
def publish_artifact(artifact_id: str, body: PublishRequest, principal: Principal = Depends(require_permission("publish")), db: Session = Depends(get_db)):
    row = _locked_artifact_for(db, artifact_id, principal, "publish")
    if body.expected_lock_version is not None and body.expected_lock_version != row.lock_version:
        raise HTTPException(status_code=409, detail={"message": "Artifact changed since it was loaded", "current_lock_version": row.lock_version})
    revision = _revision(db, artifact_id, row.current_revision)
    revision.validation = _validate_state(row.artifact_type, revision.state or {})
    if revision.validation.get("status") == "FAIL":
        raise HTTPException(status_code=422, detail={"message": "Artifact validation failed", "validation": revision.validation})
    from . import ontology_runtime_v1
    ontology_runtime_v1.bind_ontology_contract(
        db,
        project_id=row.project_id,
        consumer_kind=f"artifact.{row.artifact_type}",
        consumer_id=row.id,
        consumer_version=str(row.current_revision),
        payload={"state": revision.state or {}, "metadata": row.metadata_ or {}},
        actor=principal.id,
    )
    revision.published = True
    revision.message = body.message or revision.message
    row.published_revision = row.current_revision
    row.status = "PUBLISHED"
    row.lock_version += 1
    row.updated_at = _now()
    _audit(db, principal.id, "artifact.published", "artifact", row.id, {"revision": row.current_revision})
    _collaboration_event(db, row, "artifact.published", actor=principal.id, payload={"targets": ["artifact:*"], "revision": row.current_revision})
    db.commit()
    return _artifact_dict(db, row, principal)


@router.get("/artifacts/{artifact_id}/published")
def published_workshop(artifact_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    row = _artifact_for(db, artifact_id, principal, "view")
    if row.artifact_type != "workshop" or row.published_revision is None:
        raise HTTPException(status_code=404, detail="No published dashboard")
    revision = _revision(db, artifact_id, row.published_revision)
    return {
        "id": row.id, "display_name": row.display_name,
        "current_revision": revision.revision, "state": revision.state,
    }


@router.get("/artifacts/{artifact_id}/versions")
def artifact_versions(artifact_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    _artifact_for(db, artifact_id, principal, "view")
    rows = db.query(ArtifactRevision).filter(ArtifactRevision.artifact_id == artifact_id).order_by(ArtifactRevision.revision.desc()).all()
    return [{
        "id": row.id, "revision": row.revision, "author": row.author, "message": row.message,
        "published": row.published, "restored_from_revision": row.restored_from_revision,
        "validation": row.validation, "created_at": row.created_at,
    } for row in rows]


@router.get("/artifacts/{artifact_id}/diff")
def artifact_diff(artifact_id: str, from_revision: int = Query(...), to_revision: Optional[int] = None, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    row = _artifact_for(db, artifact_id, principal, "view")
    before = _revision(db, artifact_id, from_revision)
    after = _revision(db, artifact_id, to_revision or row.current_revision)
    keys = sorted(set((before.state or {}).keys()) | set((after.state or {}).keys()))
    changed = [{"path": f"/{key}", "before": (before.state or {}).get(key), "after": (after.state or {}).get(key)} for key in keys if (before.state or {}).get(key) != (after.state or {}).get(key)]
    layout_changed = before.layout != after.layout
    return {"artifact_id": artifact_id, "from_revision": before.revision, "to_revision": after.revision, "changed": changed, "layout_changed": layout_changed}


@router.post("/artifacts/{artifact_id}/versions/{version}/restore")
def restore_artifact(artifact_id: str, version: int, principal: Principal = Depends(require_permission("restore")), db: Session = Depends(get_db)):
    row = _locked_artifact_for(db, artifact_id, principal, "restore")
    source = _revision(db, artifact_id, version)
    row.current_revision += 1
    row.lock_version += 1
    row.status = "DRAFT"
    row.updated_at = _now()
    db.add(ArtifactRevision(
        id=_id("revision"), artifact_id=artifact_id, revision=row.current_revision,
        state=source.state, layout=source.layout, validation=source.validation, author=principal.id,
        message=f"Restored revision {version}", published=False, restored_from_revision=version, created_at=_now(),
    ))
    _audit(db, principal.id, "artifact.restored", "artifact", artifact_id, {"source_revision": version, "revision": row.current_revision})
    _collaboration_event(db, row, "artifact.restored", actor=principal.id, payload={"targets": ["artifact:*"], "source_revision": version})
    db.commit()
    return _artifact_dict(db, row, principal)


@router.post("/artifacts/{artifact_id}/leases")
def acquire_lease(artifact_id: str, body: LeaseRequest, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    _artifact_for(db, artifact_id, principal, "edit")
    lease = db.query(ArtifactLease).filter(ArtifactLease.artifact_id == artifact_id).first()
    now = _now()
    expired = bool(lease and lease.expires_at <= now)
    if lease and not expired and lease.holder != principal.id:
        raise HTTPException(status_code=423, detail={"message": "Artifact is being edited", "holder": lease.holder, "expires_at": lease.expires_at})
    if lease and lease.holder == principal.id and body.token and body.token != lease.token:
        raise HTTPException(status_code=409, detail="Lease token does not match")
    if not lease:
        lease = ArtifactLease(id=_id("lease"), artifact_id=artifact_id, holder=principal.id, token=uuid.uuid4().hex, created_at=now, updated_at=now, expires_at=now + body.ttl_seconds)
        db.add(lease)
    else:
        lease.holder = principal.id
        lease.updated_at = now
        lease.expires_at = now + body.ttl_seconds
        if expired:
            lease.token = uuid.uuid4().hex
    db.commit()
    return {"artifact_id": artifact_id, "holder": lease.holder, "token": lease.token, "expires_at": lease.expires_at}


@router.post("/artifacts/{artifact_id}/collaboration/join")
def join_artifact_collaboration(
    artifact_id: str,
    body: CollaborationJoinRequest,
    principal: Principal = Depends(require_permission("edit")),
    db: Session = Depends(get_db),
):
    row = _artifact_for(db, artifact_id, principal, "edit")
    _prune_collaborators(db, row)
    now = _now()
    participant = db.query(ArtifactCollaborationParticipant).filter(
        ArtifactCollaborationParticipant.artifact_id == artifact_id,
        ArtifactCollaborationParticipant.principal_id == principal.id,
        ArtifactCollaborationParticipant.client_id == body.client_id,
    ).first()
    event_type = "presence.rejoined" if participant else "presence.joined"
    if participant:
        participant.display_name = principal.display_name
        participant.heartbeat_at = now
        participant.expires_at = now + body.ttl_seconds
    else:
        palette = ["#176b8f", "#16815f", "#9a6500", "#a43d5f", "#6956a8", "#3f6f45"]
        participant = ArtifactCollaborationParticipant(
            id=_id("participant"),
            artifact_id=artifact_id,
            principal_id=principal.id,
            display_name=principal.display_name,
            client_id=body.client_id,
            token=uuid.uuid4().hex,
            color=palette[sum(ord(char) for char in f"{principal.id}:{body.client_id}") % len(palette)],
            cursor={},
            selection=[],
            joined_at=now,
            heartbeat_at=now,
            expires_at=now + body.ttl_seconds,
        )
        db.add(participant)
    _collaboration_event(
        db,
        row,
        event_type,
        actor=principal.id,
        participant_id=participant.id,
        payload={"client_id": body.client_id, "display_name": principal.display_name, "color": participant.color},
    )
    db.commit()
    db.refresh(participant)
    latest = db.query(ArtifactCollaborationEvent.id).filter(ArtifactCollaborationEvent.artifact_id == artifact_id).order_by(ArtifactCollaborationEvent.id.desc()).first()
    return {
        "participant": {**_participant_dict(participant), "token": participant.token},
        "participant_token": participant.token,
        "artifact": _artifact_dict(db, row, principal),
        "event_cursor": latest[0] if latest else 0,
    }


@router.get("/artifacts/{artifact_id}/collaboration")
def artifact_collaboration_state(
    artifact_id: str,
    principal: Principal = Depends(require_permission("view")),
    db: Session = Depends(get_db),
):
    row = _artifact_for(db, artifact_id, principal, "view")
    expired = _prune_collaborators(db, row)
    if expired:
        db.commit()
    participants = db.query(ArtifactCollaborationParticipant).filter(
        ArtifactCollaborationParticipant.artifact_id == artifact_id,
        ArtifactCollaborationParticipant.expires_at > _now(),
    ).order_by(ArtifactCollaborationParticipant.joined_at).all()
    latest = db.query(ArtifactCollaborationEvent.id).filter(ArtifactCollaborationEvent.artifact_id == artifact_id).order_by(ArtifactCollaborationEvent.id.desc()).first()
    return {
        "artifact_id": artifact_id,
        "lock_version": row.lock_version,
        "revision": row.current_revision,
        "participants": [_participant_dict(participant) for participant in participants],
        "event_cursor": latest[0] if latest else 0,
        "last_updated": _now(),
    }


@router.post("/artifacts/{artifact_id}/collaboration/heartbeat")
def heartbeat_artifact_collaboration(
    artifact_id: str,
    body: CollaborationHeartbeatRequest,
    principal: Principal = Depends(require_permission("edit")),
    db: Session = Depends(get_db),
):
    row = _artifact_for(db, artifact_id, principal, "edit")
    participant = _require_collaborator(db, artifact_id, body.participant_token, principal)
    participant_id = participant.id
    participant_payload = _participant_dict(participant)
    now = _now()
    selection = [str(value) for value in body.selection]
    expires_at = now + body.ttl_seconds
    updated = db.query(ArtifactCollaborationParticipant).filter(
        ArtifactCollaborationParticipant.id == participant_id,
        ArtifactCollaborationParticipant.principal_id == principal.id,
        ArtifactCollaborationParticipant.expires_at > now,
    ).update({
        ArtifactCollaborationParticipant.cursor: body.cursor,
        ArtifactCollaborationParticipant.selection: selection,
        ArtifactCollaborationParticipant.heartbeat_at: now,
        ArtifactCollaborationParticipant.expires_at: expires_at,
    }, synchronize_session=False)
    if not updated:
        db.rollback()
        raise HTTPException(status_code=410, detail="Collaboration participant session expired")
    _collaboration_event(
        db,
        row,
        "presence.updated",
        actor=principal.id,
        participant_id=participant_id,
        payload={"cursor": body.cursor, "selection": selection},
    )
    db.commit()
    return {
        **participant_payload,
        "cursor": body.cursor,
        "selection": selection,
        "heartbeat_at": now,
        "expires_at": expires_at,
    }


@router.post("/artifacts/{artifact_id}/collaboration/leave")
def leave_artifact_collaboration(
    artifact_id: str,
    body: CollaborationLeaveRequest,
    principal: Principal = Depends(require_permission("edit")),
    db: Session = Depends(get_db),
):
    row = _artifact_for(db, artifact_id, principal, "edit")
    participant = _require_collaborator(db, artifact_id, body.participant_token, principal)
    participant_id = participant.id
    _collaboration_event(
        db,
        row,
        "presence.left",
        actor=principal.id,
        participant_id=participant.id,
        payload={"reason": "left", "client_id": participant.client_id},
    )
    db.delete(participant)
    db.commit()
    return {"artifact_id": artifact_id, "participant_id": participant_id, "status": "LEFT"}


@router.post("/artifacts/{artifact_id}/collaboration/commands")
def apply_collaborative_commands(
    artifact_id: str,
    body: CollaborationCommandBatch,
    principal: Principal = Depends(require_permission("edit")),
    db: Session = Depends(get_db),
):
    request_hash = _command_request_hash(body.commands)
    incoming_targets = {target for command in body.commands for target in _command_targets(command)}
    prior = None
    # PostgreSQL can authorize and validate the collaboration session before
    # waiting for the artifact row. Only revision allocation and mutation need
    # to be serialized. SQLite retains BEGIN IMMEDIATE semantics.
    if db.get_bind().dialect.name == "postgresql":
        authorized = _artifact_for(db, artifact_id, principal, "edit")
        participant = _require_collaborator(db, artifact_id, body.participant_token, principal)
        prior = _find_command_receipt(db, authorized, "collaboration", body.idempotency_key, request_hash)
        if prior:
            db.commit()
            result = _artifact_dict(db, authorized, principal)
            result["collaboration_receipt"] = _command_receipt_dict(prior)
            result["idempotent_replay"] = True
            return result
        row = db.query(PlatformArtifact).filter(
            PlatformArtifact.id == authorized.id
        ).with_for_update().populate_existing().first()
        if not row:
            raise HTTPException(status_code=404, detail=f"Artifact '{artifact_id}' not found")
    else:
        row = _locked_artifact_for(db, artifact_id, principal, "edit")
        participant = _require_collaborator(db, artifact_id, body.participant_token, principal)
        prior = _find_command_receipt(db, row, "collaboration", body.idempotency_key, request_hash)
        if prior:
            db.commit()
            result = _artifact_dict(db, row, principal)
            result["collaboration_receipt"] = _command_receipt_dict(prior)
            result["idempotent_replay"] = True
            return result
    if body.expected_lock_version > row.lock_version:
        raise HTTPException(status_code=409, detail={"message": "Client revision is newer than the artifact", "current_lock_version": row.lock_version})

    current_state, current_layout, concurrent_events = _collaboration_revision_context(
        db, artifact_id, row.current_revision, body.expected_lock_version,
    )
    concurrent_targets = {
        str(target)
        for event in concurrent_events
        for target in (event.get("payload") or {}).get("targets", ["artifact:*"])
    }
    if _targets_conflict(incoming_targets, concurrent_targets):
        conflict_payload = {
            "message": "Concurrent edits overlap with this command batch",
            "current_lock_version": row.lock_version,
            "expected_lock_version": body.expected_lock_version,
            "incoming_targets": sorted(incoming_targets),
            "concurrent_targets": sorted(concurrent_targets),
            "conflicting_event_ids": [event["id"] for event in concurrent_events],
        }
        _collaboration_event(
            db,
            row,
            "artifact.conflict",
            actor=principal.id,
            participant_id=participant.id,
            payload=conflict_payload,
        )
        db.commit()
        raise HTTPException(status_code=409, detail=conflict_payload)

    state, layout, applied = _apply_builder_commands(current_state, current_layout, body.commands)
    validation = _validate_state(row.artifact_type, state)
    rebased_from = body.expected_lock_version if body.expected_lock_version < row.lock_version else None
    row.current_revision += 1
    row.lock_version += 1
    allocated_revision = row.current_revision
    allocated_lock_version = row.lock_version
    row.updated_at = _now()
    row.status = "DRAFT"
    receipt = ArtifactCommandReceipt(
        id=_id("receipt"),
        artifact_id=row.id,
        project_id=row.project_id,
        command_scope="collaboration",
        idempotency_key=body.idempotency_key,
        request_hash=request_hash,
        revision=row.current_revision,
        lock_version=row.lock_version,
        participant_id=participant.id,
        command_ids=[command.command_id for command in body.commands],
        rebased_from_lock_version=rebased_from,
        created_at=row.updated_at,
    )
    db.add(receipt)
    participant_id_for_heartbeat = participant.id
    heartbeat_at = row.updated_at
    heartbeat_expires_at = max(participant.expires_at, row.updated_at + 60)
    db.add(ArtifactRevision(
        id=_id("revision"),
        artifact_id=row.id,
        revision=row.current_revision,
        state=state,
        layout=layout,
        validation=validation,
        author=principal.id,
        message=body.message,
        published=False,
        created_at=row.updated_at,
    ))
    audit_payload = {
        "revision": row.current_revision,
        "lock_version": row.lock_version,
        "participant_id": participant.id,
        "rebased_from_lock_version": rebased_from,
        "commands": [{"command_id": item["command_id"], "command": item["command"]} for item in applied],
    }
    _collaboration_event(
        db,
        row,
        "artifact.commands",
        actor=principal.id,
        participant_id=participant.id,
        payload={
            "targets": sorted(incoming_targets),
            "commands": [{"command_id": item.command_id, "command": item.command} for item in body.commands],
            "rebased_from_lock_version": rebased_from,
            "message": body.message,
        },
    )
    artifact_id_for_audit = row.id
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        current = _artifact_for(db, artifact_id, principal, "edit")
        concurrent_receipt = _find_command_receipt(
            db, current, "collaboration", body.idempotency_key, request_hash,
        )
        if not concurrent_receipt:
            raise
        db.commit()
        result = _artifact_dict(db, current, principal)
        result["collaboration_receipt"] = _command_receipt_dict(concurrent_receipt)
        result["idempotent_replay"] = True
        return result
    # The receipt and collaboration event are the transactional command log.
    # Materialize the global audit/outbox record after releasing the artifact
    # row so other editors do not wait on secondary evidence fan-out.
    db.query(ArtifactCollaborationParticipant).filter(
        ArtifactCollaborationParticipant.id == participant_id_for_heartbeat,
    ).update({
        ArtifactCollaborationParticipant.heartbeat_at: heartbeat_at,
        ArtifactCollaborationParticipant.expires_at: heartbeat_expires_at,
    }, synchronize_session=False)
    _audit(
        db, principal.id, "artifact.collaboration.commands_applied", "artifact",
        artifact_id_for_audit, audit_payload, emit_ops=False,
    )
    db.commit()
    result = _artifact_dict(db, row, principal, allocated_revision, allocated_lock_version)
    result["collaboration_receipt"] = _command_receipt_dict(receipt)
    result["idempotent_replay"] = False
    return result


@router.post("/artifacts/{artifact_id}/comments", status_code=201)
@router.post("/api/v1/artifacts/{artifact_id}/comments", status_code=201)
def create_artifact_comment(
    artifact_id: str,
    body: ReviewCommentCreate,
    principal: Principal = Depends(require_permission("edit")),
    db: Session = Depends(get_db),
):
    artifact = _artifact_for(db, artifact_id, principal, "edit")
    revision_number = body.revision or artifact.current_revision
    revision = _revision(db, artifact_id, revision_number)
    if not _review_target_exists(revision.state or {}, body.target):
        raise HTTPException(status_code=422, detail={
            "message": "Comment target does not exist in the selected revision",
            "target": body.target, "revision": revision_number,
        })
    parent = None
    if body.parent_id:
        parent = db.query(ArtifactReviewComment).filter(
            ArtifactReviewComment.id == body.parent_id,
            ArtifactReviewComment.artifact_id == artifact_id,
        ).first()
        if not parent:
            raise HTTPException(status_code=404, detail="Parent comment not found")
        if parent.target != body.target:
            raise HTTPException(status_code=409, detail="Replies must use the parent comment target")
    now = _now()
    comment_id = _id("comment")
    comment = ArtifactReviewComment(
        id=comment_id, artifact_id=artifact_id, project_id=artifact.project_id,
        revision=revision_number, target=body.target,
        thread_id=parent.thread_id if parent else comment_id,
        parent_id=parent.id if parent else None, body=body.body.strip(), status="OPEN",
        author=principal.id, resolved_by=None, resolved_at=None, created_at=now, updated_at=now,
    )
    db.add(comment)
    _audit(db, principal.id, "artifact.comment.created", "artifact", artifact_id, {
        "comment_id": comment.id, "revision": revision_number, "target": body.target,
    })
    _collaboration_event(db, artifact, "comment.created", actor=principal.id, payload={
        "comment_id": comment.id, "thread_id": comment.thread_id,
        "revision": revision_number, "target": body.target,
    })
    db.commit()
    return _comment_dict(comment)


@router.get("/artifacts/{artifact_id}/comments")
@router.get("/api/v1/artifacts/{artifact_id}/comments")
def list_artifact_comments(
    artifact_id: str,
    target: Optional[str] = None,
    status: Optional[str] = Query(default=None, pattern="^(OPEN|RESOLVED)$"),
    principal: Principal = Depends(require_permission("view")),
    db: Session = Depends(get_db),
):
    _artifact_for(db, artifact_id, principal, "view")
    query = db.query(ArtifactReviewComment).filter(ArtifactReviewComment.artifact_id == artifact_id)
    if target:
        query = query.filter(ArtifactReviewComment.target == target)
    if status:
        query = query.filter(ArtifactReviewComment.status == status)
    rows = query.order_by(ArtifactReviewComment.created_at, ArtifactReviewComment.id).all()
    return {"comments": [_comment_dict(row) for row in rows], "count": len(rows)}


@router.patch("/artifacts/{artifact_id}/comments/{comment_id}")
@router.patch("/api/v1/artifacts/{artifact_id}/comments/{comment_id}")
def update_artifact_comment(
    artifact_id: str,
    comment_id: str,
    body: ReviewCommentPatch,
    principal: Principal = Depends(require_permission("edit")),
    db: Session = Depends(get_db),
):
    artifact = _artifact_for(db, artifact_id, principal, "edit")
    comment = db.query(ArtifactReviewComment).filter(
        ArtifactReviewComment.id == comment_id,
        ArtifactReviewComment.artifact_id == artifact_id,
    ).first()
    if not comment:
        raise HTTPException(status_code=404, detail="Comment not found")
    if body.body is not None and comment.author != principal.id and not principal.allows("administer"):
        raise HTTPException(status_code=403, detail="Only the comment author can edit its text")
    now = _now()
    event_type = "comment.updated"
    if body.body is not None:
        comment.body = body.body.strip()
    if body.status is not None and body.status != comment.status:
        comment.status = body.status
        event_type = "comment.resolved" if body.status == "RESOLVED" else "comment.reopened"
        comment.resolved_by = principal.id if body.status == "RESOLVED" else None
        comment.resolved_at = now if body.status == "RESOLVED" else None
    comment.updated_at = now
    _audit(db, principal.id, f"artifact.{event_type}", "artifact", artifact_id, {
        "comment_id": comment.id, "status": comment.status, "target": comment.target,
    })
    _collaboration_event(db, artifact, event_type, actor=principal.id, payload={
        "comment_id": comment.id, "thread_id": comment.thread_id,
        "status": comment.status, "target": comment.target,
    })
    db.commit()
    return _comment_dict(comment)


@router.post("/artifacts/{artifact_id}/proposals", status_code=201)
@router.post("/api/v1/artifacts/{artifact_id}/proposals", status_code=201)
def create_artifact_proposal(
    artifact_id: str,
    body: ChangeProposalCreate,
    principal: Principal = Depends(require_permission("edit")),
    db: Session = Depends(get_db),
):
    artifact = _locked_artifact_for(db, artifact_id, principal, "edit")
    if body.expected_lock_version != artifact.lock_version:
        raise HTTPException(status_code=409, detail={
            "message": "Artifact changed since the proposal was prepared",
            "current_lock_version": artifact.lock_version,
        })
    current = _revision(db, artifact_id, artifact.current_revision)
    proposed_state, _, _ = _apply_builder_commands(current.state or {}, current.layout or {}, body.commands)
    validation = _validate_state(artifact.artifact_type, proposed_state)
    targets = sorted({target for command in body.commands for target in _command_targets(command)})
    now = _now()
    proposal = ArtifactChangeProposal(
        id=_id("proposal"), artifact_id=artifact_id, project_id=artifact.project_id,
        base_revision=artifact.current_revision, base_lock_version=artifact.lock_version, version=1,
        title=body.title.strip(), description=body.description,
        commands=[command.model_dump() for command in body.commands], targets=targets,
        validation=validation, status="OPEN", author=principal.id, reviewer=None,
        review_note=None, applied_revision=None, created_at=now, updated_at=now,
        reviewed_at=None, applied_at=None,
    )
    db.add(proposal)
    _audit(db, principal.id, "artifact.proposal.created", "artifact", artifact_id, {
        "proposal_id": proposal.id, "base_revision": proposal.base_revision, "targets": targets,
    })
    _collaboration_event(db, artifact, "proposal.created", actor=principal.id, payload={
        "proposal_id": proposal.id, "title": proposal.title,
        "base_revision": proposal.base_revision, "targets": targets,
    })
    db.commit()
    return _proposal_dict(proposal)


@router.get("/artifacts/{artifact_id}/proposals")
@router.get("/api/v1/artifacts/{artifact_id}/proposals")
def list_artifact_proposals(
    artifact_id: str,
    status: Optional[str] = None,
    principal: Principal = Depends(require_permission("view")),
    db: Session = Depends(get_db),
):
    _artifact_for(db, artifact_id, principal, "view")
    query = db.query(ArtifactChangeProposal).filter(ArtifactChangeProposal.artifact_id == artifact_id)
    if status:
        query = query.filter(ArtifactChangeProposal.status == status.upper())
    rows = query.order_by(ArtifactChangeProposal.updated_at.desc(), ArtifactChangeProposal.id).all()
    return {"proposals": [_proposal_dict(row) for row in rows], "count": len(rows)}


@router.get("/artifacts/{artifact_id}/proposals/{proposal_id}")
@router.get("/api/v1/artifacts/{artifact_id}/proposals/{proposal_id}")
def get_artifact_proposal(
    artifact_id: str,
    proposal_id: str,
    principal: Principal = Depends(require_permission("view")),
    db: Session = Depends(get_db),
):
    _artifact_for(db, artifact_id, principal, "view")
    return _proposal_dict(_proposal_for(db, artifact_id, proposal_id))


@router.patch("/artifacts/{artifact_id}/proposals/{proposal_id}")
@router.patch("/api/v1/artifacts/{artifact_id}/proposals/{proposal_id}")
def update_artifact_proposal(
    artifact_id: str,
    proposal_id: str,
    body: ChangeProposalPatch,
    principal: Principal = Depends(require_permission("edit")),
    db: Session = Depends(get_db),
):
    artifact = _locked_artifact_for(db, artifact_id, principal, "edit")
    proposal = _proposal_for(db, artifact_id, proposal_id, lock=True)
    if proposal.author != principal.id and not principal.allows("administer"):
        raise HTTPException(status_code=403, detail="Only the proposal author can update it")
    if proposal.status not in {"OPEN", "CONFLICT"}:
        raise HTTPException(status_code=409, detail=f"Proposal in {proposal.status} state cannot be updated")
    if proposal.version != body.expected_version:
        raise HTTPException(status_code=409, detail={"message": "Proposal changed", "current_version": proposal.version})
    commands = body.commands or [BuilderCommand.model_validate(command) for command in (proposal.commands or [])]
    current = _revision(db, artifact_id, artifact.current_revision)
    proposed_state, _, _ = _apply_builder_commands(current.state or {}, current.layout or {}, commands)
    proposal.validation = _validate_state(artifact.artifact_type, proposed_state)
    proposal.commands = [command.model_dump() for command in commands]
    proposal.targets = sorted({target for command in commands for target in _command_targets(command)})
    proposal.title = body.title.strip() if body.title is not None else proposal.title
    proposal.description = body.description if body.description is not None else proposal.description
    proposal.base_revision = artifact.current_revision
    proposal.base_lock_version = artifact.lock_version
    proposal.status = "OPEN"
    proposal.reviewer = None
    proposal.review_note = None
    proposal.reviewed_at = None
    proposal.version += 1
    proposal.updated_at = _now()
    _collaboration_event(db, artifact, "proposal.updated", actor=principal.id, payload={
        "proposal_id": proposal.id, "version": proposal.version,
        "base_revision": proposal.base_revision, "targets": proposal.targets,
    })
    db.commit()
    return _proposal_dict(proposal)


@router.post("/artifacts/{artifact_id}/proposals/{proposal_id}/review")
@router.post("/api/v1/artifacts/{artifact_id}/proposals/{proposal_id}/review")
def review_artifact_proposal(
    artifact_id: str,
    proposal_id: str,
    body: ChangeProposalReview,
    principal: Principal = Depends(require_permission("approve")),
    db: Session = Depends(get_db),
):
    artifact = _locked_artifact_for(db, artifact_id, principal, "approve")
    proposal = _proposal_for(db, artifact_id, proposal_id, lock=True)
    if proposal.status != "OPEN":
        raise HTTPException(status_code=409, detail=f"Only an OPEN proposal can be reviewed; current state is {proposal.status}")
    if proposal.version != body.expected_version:
        raise HTTPException(status_code=409, detail={"message": "Proposal changed", "current_version": proposal.version})
    self_review_allowed = os.getenv("ARTIFACT_ALLOW_SELF_REVIEW", "").lower() in {"1", "true", "yes"}
    if os.getenv("APP_ENV", "development").lower() == "production" and proposal.author == principal.id and not self_review_allowed:
        raise HTTPException(status_code=409, detail="Production proposals require an independent reviewer")
    now = _now()
    proposal.status = "APPROVED" if body.decision == "APPROVE" else "REJECTED"
    proposal.reviewer = principal.id
    proposal.review_note = body.note
    proposal.reviewed_at = now
    proposal.updated_at = now
    proposal.version += 1
    _audit(db, principal.id, "artifact.proposal.reviewed", "artifact", artifact_id, {
        "proposal_id": proposal.id, "decision": body.decision, "version": proposal.version,
    })
    _collaboration_event(db, artifact, f"proposal.{proposal.status.lower()}", actor=principal.id, payload={
        "proposal_id": proposal.id, "reviewer": principal.id, "version": proposal.version,
    })
    db.commit()
    return _proposal_dict(proposal)


@router.post("/artifacts/{artifact_id}/proposals/{proposal_id}/apply")
@router.post("/api/v1/artifacts/{artifact_id}/proposals/{proposal_id}/apply")
def apply_artifact_proposal(
    artifact_id: str,
    proposal_id: str,
    body: ChangeProposalApply,
    principal: Principal = Depends(require_permission("edit")),
    db: Session = Depends(get_db),
):
    artifact = _locked_artifact_for(db, artifact_id, principal, "edit")
    proposal = _proposal_for(db, artifact_id, proposal_id, lock=True)
    if proposal.status == "APPLIED":
        return {**_proposal_dict(proposal), "artifact": _artifact_dict(db, artifact, principal), "idempotent_replay": True}
    if proposal.status != "APPROVED":
        raise HTTPException(status_code=409, detail=f"Only an APPROVED proposal can be applied; current state is {proposal.status}")
    if proposal.version != body.expected_version:
        raise HTTPException(status_code=409, detail={"message": "Proposal changed", "current_version": proposal.version})
    concurrent_events = db.query(ArtifactCollaborationEvent).filter(
        ArtifactCollaborationEvent.artifact_id == artifact_id,
        ArtifactCollaborationEvent.lock_version > proposal.base_lock_version,
        ArtifactCollaborationEvent.event_type.in_([
            "artifact.commands", "artifact.revision", "artifact.published",
            "artifact.restored", "proposal.applied",
        ]),
    ).order_by(ArtifactCollaborationEvent.id).all()
    concurrent_targets = {
        str(target) for event in concurrent_events
        for target in (event.payload or {}).get("targets", ["artifact:*"])
    }
    incoming_targets = set(proposal.targets or [])
    if _targets_conflict(incoming_targets, concurrent_targets):
        proposal.status = "CONFLICT"
        proposal.version += 1
        proposal.updated_at = _now()
        conflict = {
            "message": "Approved proposal overlaps with newer artifact changes",
            "proposal_id": proposal.id, "current_lock_version": artifact.lock_version,
            "base_lock_version": proposal.base_lock_version,
            "incoming_targets": sorted(incoming_targets),
            "concurrent_targets": sorted(concurrent_targets),
            "conflicting_event_ids": [event.id for event in concurrent_events],
            "proposal_version": proposal.version,
        }
        _audit(db, principal.id, "artifact.proposal.conflicted", "artifact", artifact_id, conflict)
        _collaboration_event(db, artifact, "proposal.conflicted", actor=principal.id, payload=conflict)
        db.commit()
        raise HTTPException(status_code=409, detail=conflict)
    commands = [BuilderCommand.model_validate(command) for command in (proposal.commands or [])]
    current = _revision(db, artifact_id, artifact.current_revision)
    state, layout, applied = _apply_builder_commands(current.state or {}, current.layout or {}, commands)
    validation = _validate_state(artifact.artifact_type, state)
    artifact.current_revision += 1
    artifact.lock_version += 1
    artifact.updated_at = _now()
    artifact.status = "DRAFT"
    db.add(ArtifactRevision(
        id=_id("revision"), artifact_id=artifact.id, revision=artifact.current_revision,
        state=state, layout=layout, validation=validation, author=principal.id,
        message=f"Applied proposal: {proposal.title}", published=False, created_at=artifact.updated_at,
    ))
    receipt = ArtifactCommandReceipt(
        id=_id("receipt"), artifact_id=artifact.id, project_id=artifact.project_id,
        command_scope="proposal", idempotency_key=f"proposal:{proposal.id}:v{proposal.version}",
        request_hash=_command_request_hash(commands), revision=artifact.current_revision,
        lock_version=artifact.lock_version, participant_id=None,
        command_ids=[command.command_id for command in commands],
        rebased_from_lock_version=(proposal.base_lock_version if proposal.base_lock_version < artifact.lock_version - 1 else None),
        created_at=artifact.updated_at,
    )
    db.add(receipt)
    proposal.status = "APPLIED"
    proposal.applied_revision = artifact.current_revision
    proposal.applied_at = artifact.updated_at
    proposal.updated_at = artifact.updated_at
    proposal.version += 1
    _audit(db, principal.id, "artifact.proposal.applied", "artifact", artifact_id, {
        "proposal_id": proposal.id, "revision": artifact.current_revision,
        "lock_version": artifact.lock_version, "reviewer": proposal.reviewer,
        "commands": [{"command_id": item["command_id"], "command": item["command"]} for item in applied],
    })
    _collaboration_event(db, artifact, "proposal.applied", actor=principal.id, payload={
        "proposal_id": proposal.id, "targets": sorted(incoming_targets),
        "revision": artifact.current_revision, "reviewer": proposal.reviewer,
    })
    db.commit()
    return {
        **_proposal_dict(proposal), "artifact": _artifact_dict(db, artifact, principal),
        "command_receipt": _command_receipt_dict(receipt), "idempotent_replay": False,
    }


@router.get("/artifacts/{artifact_id}/collaboration/events")
def list_artifact_collaboration_events(
    artifact_id: str,
    after: int = 0,
    limit: int = Query(200, ge=1, le=500),
    principal: Principal = Depends(require_permission("view")),
    db: Session = Depends(get_db),
):
    _artifact_for(db, artifact_id, principal, "view")
    rows = db.query(ArtifactCollaborationEvent).filter(
        ArtifactCollaborationEvent.artifact_id == artifact_id,
        ArtifactCollaborationEvent.id > after,
    ).order_by(ArtifactCollaborationEvent.id).limit(limit).all()
    return {"events": [_event_dict(event) for event in rows], "next_cursor": rows[-1].id if rows else after}


@router.get("/artifacts/{artifact_id}/collaboration/stream")
async def stream_artifact_collaboration_events(
    artifact_id: str,
    request: Request,
    after: int = 0,
    once: bool = False,
    last_event_id: Optional[str] = Header(default=None, alias="Last-Event-ID"),
    principal: Principal = Depends(require_detached_permission("view")),
):
    db = SessionLocal()
    try:
        _artifact_for(db, artifact_id, principal, "view")
    finally:
        db.close()

    resume_cursor = after
    if last_event_id:
        try:
            resume_cursor = max(after, int(last_event_id))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Last-Event-ID must be an integer event cursor") from exc

    async def generate():
        cursor = resume_cursor
        idle_cycles = 0
        while True:
            # Off the event loop, as the socket's read is (GOAL_FOUNDATIONS, measured during A8).
            events = await run_in_threadpool(_collaboration_events_after, artifact_id, cursor)
            serialized_events = [
                (event["id"], event["event_type"], json.dumps(event, separators=(",", ":")))
                for event in events
            ]
            for event_id, event_type, event_data in serialized_events:
                cursor = event_id
                yield f"id: {event_id}\nevent: {event_type}\ndata: {event_data}\n\n"
            idle_cycles = 0 if serialized_events else idle_cycles + 1
            if once or await request.is_disconnected():
                break
            if idle_cycles >= 10:
                yield ": keepalive\n\n"
                idle_cycles = 0
            await asyncio.sleep(0.5)

    return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _websocket_origin_allowed(websocket: WebSocket) -> bool:
    if not production_auth.is_production():
        return True
    origin = (websocket.headers.get("origin") or "").strip()
    if not origin:
        return False
    configured = {
        value.strip().rstrip("/")
        for value in os.getenv("WEBSOCKET_ALLOWED_ORIGINS", "").split(",")
        if value.strip()
    }
    public_base = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if public_base:
        configured.add(public_base)
    redirect_uri = os.getenv("OIDC_REDIRECT_URI", "").strip()
    if redirect_uri:
        from urllib.parse import urlsplit
        parsed = urlsplit(redirect_uri)
        configured.add(f"{parsed.scheme}://{parsed.netloc}")
    return origin.rstrip("/") in configured


def _collaboration_events_after(artifact_id: str, cursor: int) -> List[Dict[str, Any]]:
    event_db = SessionLocal()
    try:
        events = event_db.query(ArtifactCollaborationEvent).filter(
            ArtifactCollaborationEvent.artifact_id == artifact_id,
            ArtifactCollaborationEvent.id > cursor,
        ).order_by(ArtifactCollaborationEvent.id).limit(100).all()
        return [_event_dict(event) for event in events]
    finally:
        event_db.close()


@router.websocket("/artifacts/{artifact_id}/collaboration/ws")
async def websocket_artifact_collaboration_events(websocket: WebSocket, artifact_id: str, after: int = 0):
    """Authenticated, resumable fanout over the authoritative collaboration event log."""
    if not _websocket_origin_allowed(websocket):
        await websocket.close(code=4403, reason="WebSocket origin is not allowed")
        return

    auth_db = SessionLocal()
    try:
        if production_auth.auth_mode() == "local":
            principal = production_auth._local_principal()
        else:
            principal = production_auth._bearer_principal(auth_db, websocket.headers.get("authorization")) or production_auth._session_principal(
                auth_db, websocket.cookies.get(production_auth.SESSION_COOKIE)
            )
        if not principal:
            await websocket.close(code=4401, reason="Authentication required")
            return
        if not principal.allows("view"):
            await websocket.close(code=4403, reason="View permission is required")
            return
        artifact = _artifact_for(auth_db, artifact_id, principal, "view")
        auth_db.commit()
        initial_revision = artifact.current_revision
        initial_lock_version = artifact.lock_version
    except HTTPException as exc:
        auth_db.rollback()
        await websocket.close(code=4404 if exc.status_code == 404 else 4403, reason=str(exc.detail)[:120])
        return
    finally:
        auth_db.close()

    cursor = max(0, after)
    idle_cycles = 0
    try:
        await websocket.accept()
        await websocket.send_json({
            "type": "connection.ready",
            "artifact_id": artifact_id,
            "cursor": cursor,
            "revision": initial_revision,
            "lock_version": initial_lock_version,
        })
        while True:
            # The read is synchronous SQLAlchemy, so it runs in the threadpool: on the
            # event loop's thread it held the whole server every half second for each
            # open socket, and for up to the lock timeout behind a write
            # (GOAL_FOUNDATIONS, measured during A8).
            serialized = await run_in_threadpool(_collaboration_events_after, artifact_id, cursor)
            for event in serialized:
                cursor = int(event["id"])
                await websocket.send_json({"type": "event", "cursor": cursor, "event": event})
            idle_cycles = 0 if serialized else idle_cycles + 1
            if idle_cycles >= 20:
                await websocket.send_json({"type": "keepalive", "cursor": cursor})
                idle_cycles = 0
            try:
                message = await asyncio.wait_for(websocket.receive_json(), timeout=0.5)
                message_type = str(message.get("type") or "") if isinstance(message, dict) else ""
                if message_type == "ping":
                    await websocket.send_json({"type": "pong", "cursor": cursor})
                elif message_type == "resume":
                    requested = int(message.get("after", cursor))
                    cursor = max(cursor, requested)
            except asyncio.TimeoutError:
                continue
    except (WebSocketDisconnect, RuntimeError, ValueError):
        return


def _job_event(db: Session, row: PlatformJob, event_type: str, payload: Optional[Dict[str, Any]] = None) -> None:
    db.add(PlatformJobEvent(job_id=row.id, event_type=event_type, status=row.status, payload=payload or {}, created_at=_now()))


def _execution(row: PlatformJob) -> Dict[str, Any]:
    return dict((row.payload or {}).get("__execution") or {})


def _set_execution(row: PlatformJob, **changes: Any) -> None:
    payload = dict(row.payload or {})
    execution = dict(payload.get("__execution") or {})
    execution.update(changes)
    payload["__execution"] = execution
    row.payload = payload


def _job_idempotency_scope(body: JobCreate, actor: str) -> str:
    identity = {
        "project_id": body.project_id,
        "actor": actor,
        "job_type": body.job_type,
        "subject_type": body.subject_type,
        "subject_id": body.subject_id,
        "idempotency_key": body.idempotency_key,
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _job_request_hash(body: JobCreate) -> str:
    request = body.model_dump(exclude={"idempotency_key"})
    encoded = json.dumps(request, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _job_replay(
    db: Session,
    scope_hash: str,
    request_hash: str,
) -> Optional[Dict[str, Any]]:
    receipt = db.query(PlatformJobIdempotencyReceipt).filter(
        PlatformJobIdempotencyReceipt.scope_hash == scope_hash,
    ).first()
    if not receipt:
        return None
    if receipt.request_hash and receipt.request_hash != request_hash:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Idempotency key was already used for a different job request",
                "job_id": receipt.job_id,
                "receipt_id": receipt.id,
            },
        )
    row = db.get(PlatformJob, receipt.job_id)
    if not row:
        raise HTTPException(status_code=409, detail="Idempotency receipt references a missing job")
    result = _job_dict(row, db)
    result["idempotent_replay"] = True
    result["idempotency_receipt_id"] = receipt.id
    return result


def _lease_for_job(db: Session, job_id: str) -> Optional[PlatformJobLease]:
    return db.query(PlatformJobLease).filter(PlatformJobLease.job_id == job_id).first()


def _require_job_lease(db: Session, row: PlatformJob, token: str) -> PlatformJobLease:
    lease = _lease_for_job(db, row.id)
    if not lease or lease.token != token:
        raise HTTPException(status_code=409, detail="Job lease is missing or no longer owned by this worker")
    if lease.expires_at <= _now():
        raise HTTPException(status_code=409, detail="Job lease has expired")
    return lease


def _release_job_lease(db: Session, job_id: str, lease: Optional[PlatformJobLease] = None) -> None:
    """Delete a job's lease. A caller that has just read and checked it passes it in,
    rather than paying for the same read again (R13: `run-next` read one job's lease
    eight times in a request)."""
    if lease is None or lease.job_id != job_id:
        lease = _lease_for_job(db, job_id)
    if lease:
        db.delete(lease)


# The sweeps that claim, list and complete run read at most this many jobs of one status a
# call (R18 of GOAL_REPAIR_2026-08-23). Each sweep starts after the last job the previous one
# read and wraps round to the first, so every RUNNING or BLOCKED job is still visited, within
# ceil(jobs / JOB_SWEEP_BATCH) calls; at or under the batch a call covers them all, as before.
JOB_SWEEP_BATCH = 500
_sweep_after: Dict[str, str] = {}


def _sweep_window(db: Session, status: str) -> List[PlatformJob]:
    """The next window of at most JOB_SWEEP_BATCH jobs in `status`, in id order, locked as read."""
    after = _sweep_after.get(status, "")

    def window(*predicates, limit: int) -> List[PlatformJob]:
        return (db.query(PlatformJob).filter(PlatformJob.status == status, *predicates)
                .order_by(PlatformJob.id).limit(limit).with_for_update(skip_locked=True).all())

    rows = window(PlatformJob.id > after, limit=JOB_SWEEP_BATCH)
    if after and len(rows) < JOB_SWEEP_BATCH:
        rows += window(PlatformJob.id <= after, limit=JOB_SWEEP_BATCH - len(rows))
    _sweep_after[status] = rows[-1].id if len(rows) >= JOB_SWEEP_BATCH else ""
    return rows


def _reap_stale_jobs(db: Session) -> int:
    now = _now()
    reaped = 0
    running = _sweep_window(db, "RUNNING")
    # Each running job's lease, read 500 jobs a query, in place of one query per job (K10 of
    # GOAL_CONTINUOUS: GET /jobs/summary repeated the lease read 20 times for 20 running jobs).
    leases: Dict[str, PlatformJobLease] = {}
    running_ids = [row.id for row in running]
    for start in range(0, len(running_ids), 500):
        for found in db.query(PlatformJobLease).filter(PlatformJobLease.job_id.in_(running_ids[start:start + 500])):
            leases.setdefault(found.job_id, found)
    for row in running:
        lease = leases.get(row.id)
        execution = _execution(row)
        timed_out = bool(row.started_at and row.started_at + int(execution.get("timeout_seconds", 900)) <= now)
        lease_expired = not lease or lease.expires_at <= now
        if not timed_out and not lease_expired:
            continue
        max_attempts = int(execution.get("max_attempts", 3))
        reason = "timeout" if timed_out else "lease_expired"
        prior_worker_id = lease.worker_id if lease else None
        prior_lease_expires_at = lease.expires_at if lease else None
        if lease:
            db.delete(lease)
        row.updated_at = now
        row.error = f"Worker execution {reason.replace('_', ' ')}"
        if row.attempt < max_attempts:
            row.status = "QUEUED"
            row.attempt += 1
            row.progress = 0
            row.started_at = None
            _set_execution(row, available_at=now)
            _job_event(db, row, "job.requeued", {
                "reason": reason, "attempt": row.attempt, "prior_worker_id": prior_worker_id,
                "prior_lease_expires_at": prior_lease_expires_at,
            })
        else:
            row.status = "FAILED"
            row.completed_at = now
            _job_event(db, row, "job.failed", {
                "reason": reason, "attempt": row.attempt, "prior_worker_id": prior_worker_id,
                "prior_lease_expires_at": prior_lease_expires_at,
            })
        if row.job_type == "plugin.execute":
            from . import plugin_runtime
            plugin_runtime.sync_execution_from_job(db, row)
        from . import runtime_observability
        if row.status == "QUEUED":
            runtime_observability.record_job_recovery(db, row, reason, prior_worker_id)
        else:
            runtime_observability.record_job_terminal(db, row, row.status, {"reason": reason}, row.error)
        evidence = {
            "job_type": row.job_type,
            "project_id": row.project_id,
            "reason": reason,
            "attempt": row.attempt,
            "prior_worker_id": prior_worker_id,
        }
        _audit(db, "system", "job.requeued" if row.status == "QUEUED" else "job.failed", "platform_job", row.id, evidence)
        ops_control.record_ops_event(
            db,
            source="runtime",
            event_type="job.requeued" if row.status == "QUEUED" else "job.retry_exhausted",
            severity="warning" if row.status == "QUEUED" else "error",
            title=f"Job {row.id} {'recovered' if row.status == 'QUEUED' else 'exhausted retries'}",
            message=row.error,
            subject_type="platform_job",
            subject_id=row.id,
            payload=evidence,
            project_id=row.project_id,
        )
        reaped += 1
    return reaped


_SUCCESSFUL_JOB_STATUSES = {"SUCCEEDED", "PUBLISHED", "DELIVERED"}
_FAILED_JOB_STATUSES = {"FAILED", "CANCELLED", "DEAD_LETTER"}


def _dependency_rows(db: Session, row: PlatformJob) -> List[PlatformJob]:
    dependency_ids = [str(item) for item in (_execution(row).get("depends_on") or []) if str(item)]
    if not dependency_ids:
        return []
    by_id = {
        dependency.id: dependency
        for dependency in db.query(PlatformJob).filter(PlatformJob.id.in_(dependency_ids)).all()
    }
    return [by_id[item] for item in dependency_ids if item in by_id]


def _release_blocked_jobs(db: Session) -> Dict[str, int]:
    """Advance dependency-gated jobs without making workers poll them early."""
    now = _now()
    released = 0
    failed = 0
    blocked = _sweep_window(db, "BLOCKED")
    for row in blocked:
        dependency_ids = [str(item) for item in (_execution(row).get("depends_on") or []) if str(item)]
        dependencies = _dependency_rows(db, row)
        if len(dependencies) != len(dependency_ids):
            row.status = "FAILED"
            row.error = "One or more job dependencies no longer exist"
        else:
            terminal_failure = next((item for item in dependencies if item.status in _FAILED_JOB_STATUSES), None)
            if terminal_failure:
                row.status = "FAILED"
                row.error = f"Dependency {terminal_failure.id} ended with status {terminal_failure.status}"
            elif dependencies and all(item.status in _SUCCESSFUL_JOB_STATUSES for item in dependencies):
                row.status = "QUEUED"
                row.error = None
                row.updated_at = now
                _set_execution(row, available_at=now)
                _job_event(db, row, "job.dependencies_satisfied", {
                    "depends_on": dependency_ids,
                    "dependency_count": len(dependency_ids),
                })
                _audit(db, "system", "job.dependencies_satisfied", "platform_job", row.id, {
                    "job_type": row.job_type, "depends_on": dependency_ids,
                })
                from . import runtime_observability
                runtime_observability.record_job_progress(
                    db, row, "Job dependencies satisfied", {"depends_on": dependency_ids},
                )
                released += 1
                continue
            else:
                continue
        row.progress = 0
        row.updated_at = row.completed_at = now
        _job_event(db, row, "job.dependency_failed", {
            "depends_on": dependency_ids,
            "dependency_statuses": {item.id: item.status for item in dependencies},
            "error": row.error,
        })
        from . import runtime_observability
        runtime_observability.record_job_terminal(
            db, row, "FAILED", {"depends_on": dependency_ids}, row.error,
        )
        _audit(db, "system", "job.dependency_failed", "platform_job", row.id, {
            "job_type": row.job_type, "depends_on": dependency_ids, "error": row.error,
        })
        failed += 1
    return {"released": released, "failed": failed}


@router.post("/jobs", status_code=201)
def create_job(body: JobCreate, principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    tenancy.assert_project_permission(db, principal, body.project_id, "execute")
    from . import runtime_observability
    scope_hash = _job_idempotency_scope(body, principal.id) if body.idempotency_key else None
    request_hash = _job_request_hash(body) if body.idempotency_key else None
    if scope_hash and request_hash:
        replay = _job_replay(db, scope_hash, request_hash)
        if replay:
            return replay
    dependency_ids = list(dict.fromkeys(str(item).strip() for item in body.depends_on if str(item).strip()))
    if len(dependency_ids) != len(body.depends_on):
        raise HTTPException(status_code=422, detail="Job dependencies must be non-empty and unique")
    dependencies = []
    if dependency_ids:
        dependencies = db.query(PlatformJob).filter(PlatformJob.id.in_(dependency_ids)).all()
        if len(dependencies) != len(dependency_ids):
            found = {row.id for row in dependencies}
            missing = [item for item in dependency_ids if item not in found]
            raise HTTPException(status_code=404, detail={"message": "Job dependency not found", "dependency_ids": missing})
        foreign = [row.id for row in dependencies if row.project_id != body.project_id]
        if foreign:
            raise HTTPException(status_code=404, detail={"message": "Job dependency not found", "dependency_ids": foreign})
        failed_dependencies = [row.id for row in dependencies if row.status in _FAILED_JOB_STATUSES]
        if failed_dependencies:
            raise HTTPException(status_code=409, detail={"message": "Cannot depend on a terminally failed job", "dependency_ids": failed_dependencies})
    estimates = {
        "compute_seconds": body.estimated_compute_seconds,
        "estimated_cost_usd": body.estimated_cost_usd,
        "token_units": body.estimated_tokens,
        "record_units": body.estimated_records,
    }
    now = _now()
    admission = runtime_observability.check_job_admission(db, body.project_id, estimates)
    payload = dict(body.payload)
    payload["__execution"] = {
        "priority": body.priority,
        "max_attempts": body.max_attempts,
        "timeout_seconds": body.timeout_seconds,
        "available_at": body.available_at or now,
        "idempotency_key": body.idempotency_key,
        "depends_on": dependency_ids,
    }
    dependencies_satisfied = all(row.status in _SUCCESSFUL_JOB_STATUSES for row in dependencies)
    initial_status = "QUEUED" if dependencies_satisfied else "BLOCKED"
    row = PlatformJob(id=_id("job"), project_id=body.project_id, job_type=body.job_type, status=initial_status, actor=principal.id, subject_type=body.subject_type, subject_id=body.subject_id, payload=payload, result={}, attempt=1, progress=0, created_at=now, updated_at=now)
    db.add(row)
    db.flush()
    receipt = None
    if scope_hash and request_hash:
        receipt = PlatformJobIdempotencyReceipt(
            id=_id("jobreceipt"), scope_hash=scope_hash, job_id=row.id,
            project_id=row.project_id, actor=row.actor, job_type=row.job_type,
            subject_type=row.subject_type, subject_id=row.subject_id,
            idempotency_key=str(body.idempotency_key), request_hash=request_hash,
            created_at=now,
        )
        db.add(receipt)
    runtime_observability.record_job_queued(db, row, estimates, admission)
    event_type = "job.queued" if initial_status == "QUEUED" else "job.blocked"
    event_payload = {"priority": body.priority, "available_at": body.available_at or now, "depends_on": dependency_ids}
    _job_event(db, row, event_type, event_payload)
    _audit(db, principal.id, event_type, "platform_job", row.id, {"job_type": row.job_type, **event_payload})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if scope_hash and request_hash:
            replay = _job_replay(db, scope_hash, request_hash)
            if replay:
                return replay
        raise
    result = _job_dict(row, db)
    result["idempotent_replay"] = False
    if receipt:
        result["idempotency_receipt_id"] = receipt.id
    return result


def _checkpoint_without_values(checkpoint: Dict[str, Any]) -> Dict[str, Any]:
    """A decision checkpoint as a job read shows it: each finding names its object, without the
    object's property values.

    The partitioned industrial decision keeps its findings in the job payload so a resumed
    worker can carry on, and each finding holds the whole object it scored. Every job read
    returned them, unmasked, to anyone who could see the job (R16 of GOAL_REPAIR_2026-08-23,
    PLAN_MIDTERM P9). The decision run built from them is read through its masked routes."""
    shown = dict(checkpoint)
    for key in ("high_risk_findings", "representative_findings"):
        if isinstance(shown.get(key), list):
            shown[key] = [
                {**finding, "object": {name: finding["object"].get(name) for name in ("id", "object_type_id", "project_id")
                                       if name in finding["object"]}}
                if isinstance(finding, dict) and isinstance(finding.get("object"), dict) else finding
                for finding in shown[key]]
    return shown


_LEASE_UNREAD = object()


def _lease_view(lease: Optional[PlatformJobLease]) -> Optional[Dict[str, Any]]:
    return None if not lease else {"worker_id": lease.worker_id, "claimed_at": lease.claimed_at,
                                   "heartbeat_at": lease.heartbeat_at, "expires_at": lease.expires_at}


def _job_dict(row: PlatformJob, db: Optional[Session] = None, lease: Any = _LEASE_UNREAD) -> Dict[str, Any]:
    """A job as the API returns it. `lease` is the lease's view when the caller already
    knows it -- the one it just wrote, or None for one it just released -- so the
    response does not re-read what this request decided."""
    result = {column: getattr(row, column) for column in ("id", "project_id", "job_type", "status", "actor", "subject_type", "subject_id", "payload", "result", "error", "attempt", "progress", "created_at", "updated_at", "started_at", "completed_at")}
    result["payload"] = {key: value for key, value in (row.payload or {}).items() if key != "__execution"}
    checkpoint = result["payload"].get("industrial_decision_checkpoint")
    if isinstance(checkpoint, dict):
        result["payload"]["industrial_decision_checkpoint"] = _checkpoint_without_values(checkpoint)
    result["execution"] = _execution(row)
    for key in ("execution_strategy", "partition_execution", "strategy_fallback", "agent_task_graph"):
        if key in result["payload"]:
            result[key] = result["payload"][key]
    if db:
        result["lease"] = _lease_view(_lease_for_job(db, row.id)) if lease is _LEASE_UNREAD else lease
        result["dependencies"] = [
            {"id": dependency.id, "job_type": dependency.job_type, "status": dependency.status}
            for dependency in _dependency_rows(db, row)
        ]
    return result


def _authorized_job(db: Session, principal: Principal, job_id: str, permission: str) -> PlatformJob:
    row = db.get(PlatformJob, job_id)
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    tenancy.assert_project_permission(db, principal, row.project_id, permission)
    return row


@router.get("/jobs")
def list_jobs(status: Optional[str] = None, job_type: Optional[str] = None, project_id: Optional[str] = None, limit: int = Query(100, ge=1, le=500), principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    _reap_stale_jobs(db)
    _release_blocked_jobs(db)
    db.commit()
    query = db.query(PlatformJob)
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
        query = query.filter(PlatformJob.project_id == project_id)
    else:
        accessible = tenancy.accessible_project_ids(db, principal)
        if accessible is not None:
            query = query.filter(PlatformJob.project_id.in_(accessible))
    if status:
        query = query.filter(PlatformJob.status == status.upper())
    if job_type:
        query = query.filter(PlatformJob.job_type == job_type)
    return [_job_dict(row, db) for row in query.order_by(PlatformJob.created_at.desc()).limit(limit).all()]


@router.post("/jobs/claim")
def claim_job(body: JobClaimRequest, principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    _reap_stale_jobs(db)
    _release_blocked_jobs(db)
    # Candidate selection and capacity checks must observe lease deletions and
    # QUEUED transitions from the reaper in this same claim transaction.
    db.flush()
    # Reaping assigns recovered jobs an availability timestamp. Capture the
    # dispatch clock afterwards so a second boundary during recovery cannot
    # make the newly queued job invisible until the next worker poll.
    now = _now()
    from . import worker_control
    constraints = worker_control.worker_claim_constraints(
        db, principal, body.worker_id, body.supported_job_types, body.project_id,
    )
    if not constraints["capacity_available"]:
        db.commit()
        return {"job": None, "reason": "WORKER_CAPACITY"}
    query = db.query(PlatformJob).filter(PlatformJob.status == "QUEUED")
    accessible = tenancy.accessible_project_ids(db, principal, "execute")
    if accessible is not None:
        query = query.filter(PlatformJob.project_id.in_(accessible))
    if constraints["project_id"]:
        tenancy.assert_project_permission(db, principal, constraints["project_id"], "execute")
        query = query.filter(PlatformJob.project_id == constraints["project_id"])
    if body.job_id:
        query = query.filter(PlatformJob.id == body.job_id)
    if constraints["job_types"]:
        query = query.filter(PlatformJob.job_type.in_(constraints["job_types"]))
    candidates = query.order_by(PlatformJob.created_at).limit(250).all()
    candidates = [row for row in candidates if int(_execution(row).get("available_at", row.created_at)) <= now]
    candidates = worker_control.rank_candidates(db, candidates)
    for row in candidates:
        if not worker_control.queue_accepts_claim(db, row.project_id):
            continue
        if _lease_for_job(db, row.id):
            continue
        lease = PlatformJobLease(
            id=_id("joblease"), job_id=row.id, worker_id=body.worker_id, token=uuid.uuid4().hex,
            claimed_at=now, heartbeat_at=now, expires_at=now + body.lease_seconds,
        )
        db.add(lease)
        row.status = "RUNNING"
        row.started_at = row.started_at or now
        row.updated_at = now
        row.error = None
        _job_event(db, row, "job.claimed", {"worker_id": body.worker_id, "attempt": row.attempt, "lease_expires_at": lease.expires_at})
        from . import runtime_observability
        runtime_observability.record_job_progress(db, row, "Worker claimed job", {"worker_id": body.worker_id})
        worker_control.record_worker_claim(constraints["worker"])
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            continue
        result = _job_dict(row, db)
        result["lease_token"] = lease.token
        return {"job": result}
    db.commit()
    return {"job": None, "reason": "NO_COMPATIBLE_WORK"}


@router.get("/jobs/summary")
def job_summary(principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    reaped = _reap_stale_jobs(db)
    dependency_changes = _release_blocked_jobs(db)
    db.commit()
    # Counted in SQL: the summary holds no job or lease rows, and the leases are matched to
    # the caller's jobs by a join in place of a list of every job id.
    accessible = tenancy.accessible_project_ids(db, principal)
    counts: Dict[str, int] = {}
    by_type: Dict[str, Dict[str, int]] = {}
    for job_type, status, count in (db.query(PlatformJob.job_type, PlatformJob.status, func.count())
                                    .filter(PlatformJob.project_id.in_(accessible) if accessible is not None else true())
                                    .group_by(PlatformJob.job_type, PlatformJob.status).all()):
        counts[status] = counts.get(status, 0) + count
        type_counts = by_type.setdefault(job_type, {})
        type_counts[status] = type_counts.get(status, 0) + count
    oldest_queued = (db.query(func.min(PlatformJob.created_at))
                     .filter(PlatformJob.project_id.in_(accessible) if accessible is not None else true())
                     .filter(PlatformJob.status == "QUEUED")
                     .scalar())
    active_workers, active_leases = (
        db.query(func.count(func.distinct(PlatformJobLease.worker_id)), func.count(PlatformJobLease.job_id))
        .join(PlatformJob, PlatformJob.id == PlatformJobLease.job_id)
        .filter(PlatformJob.project_id.in_(accessible) if accessible is not None else true())
        .one()
    )
    now = _now()
    return {
        "counts": counts,
        "by_job_type": by_type,
        "active_workers": int(active_workers or 0),
        "active_leases": int(active_leases or 0),
        "oldest_queued_seconds": now - oldest_queued if oldest_queued is not None else 0,
        "reaped_stale_jobs": reaped,
        "dependency_jobs_released": dependency_changes["released"],
        "dependency_jobs_failed": dependency_changes["failed"],
        "last_updated": now,
    }


@router.post("/jobs/{job_id}/heartbeat")
def heartbeat_job(job_id: str, body: JobHeartbeatRequest, principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    row = _authorized_job(db, principal, job_id, "execute")
    if row.status != "RUNNING":
        raise HTTPException(status_code=409, detail="Job is not running")
    lease = _require_job_lease(db, row, body.lease_token)
    now = _now()
    lease.heartbeat_at = now
    lease.expires_at = now + body.lease_seconds
    row.progress = body.progress
    row.updated_at = now
    _job_event(db, row, "job.progress", {"progress": body.progress, "message": body.message, "metrics": body.metrics})
    from . import runtime_observability
    runtime_observability.record_job_progress(db, row, body.message, body.metrics)
    written = _lease_view(lease)
    db.commit()
    return _job_dict(row, db, lease=written)


@router.post("/jobs/{job_id}/complete")
def complete_job(job_id: str, body: JobCompleteRequest, principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    row = _authorized_job(db, principal, job_id, "execute")
    if row.job_type == "plugin.execute":
        raise HTTPException(status_code=409, detail="Plugin jobs must use the signed plugin completion endpoint")
    if row.status != "RUNNING":
        raise HTTPException(status_code=409, detail="Job is not running")
    lease = _require_job_lease(db, row, body.lease_token)
    now = _now()
    row.status = "SUCCEEDED"
    row.progress = 100
    row.result = body.result
    row.error = None
    row.updated_at = row.completed_at = now
    _job_event(db, row, "job.succeeded", {"worker_id": lease.worker_id, "duration_seconds": max(0, now - (row.started_at or now))})
    from . import runtime_observability
    runtime_observability.record_job_terminal(db, row, "SUCCEEDED", body.result)
    _release_job_lease(db, row.id, lease)
    _audit(db, principal.id, "job.succeeded", "platform_job", row.id, {"job_type": row.job_type, "attempt": row.attempt})
    _release_blocked_jobs(db)
    db.commit()
    return _job_dict(row, db, lease=None)  # released above, in this transaction


@router.post("/jobs/{job_id}/fail")
def fail_job(job_id: str, body: JobFailRequest, principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    row = _authorized_job(db, principal, job_id, "execute")
    if row.job_type == "plugin.execute":
        raise HTTPException(status_code=409, detail="Plugin jobs must use the signed plugin failure endpoint")
    if row.status != "RUNNING":
        raise HTTPException(status_code=409, detail="Job is not running")
    lease = _require_job_lease(db, row, body.lease_token)
    now = _now()
    max_attempts = int(_execution(row).get("max_attempts", 3))
    row.error = body.error
    row.updated_at = now
    _release_job_lease(db, row.id)
    if body.retriable and row.attempt < max_attempts:
        row.status = "QUEUED"
        row.attempt += 1
        row.progress = 0
        row.started_at = None
        _set_execution(row, available_at=now + body.retry_delay_seconds)
        _job_event(db, row, "job.retry_scheduled", {"worker_id": lease.worker_id, "attempt": row.attempt, "available_at": now + body.retry_delay_seconds, "error": body.error, "details": body.details})
    else:
        row.status = "FAILED"
        row.completed_at = now
        _job_event(db, row, "job.failed", {"worker_id": lease.worker_id, "attempt": row.attempt, "error": body.error, "details": body.details})
    from . import runtime_observability
    runtime_observability.record_job_terminal(db, row, row.status, body.details, body.error)
    _audit(db, principal.id, "job.failed" if row.status == "FAILED" else "job.retry_scheduled", "platform_job", row.id, {"job_type": row.job_type, "attempt": row.attempt})
    if row.status == "FAILED":
        _release_blocked_jobs(db)
    db.commit()
    return _job_dict(row, db)


@router.get("/jobs/{job_id}")
def get_job(job_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    row = _authorized_job(db, principal, job_id, "view")
    _reap_stale_jobs(db)
    _release_blocked_jobs(db)
    db.commit()
    db.refresh(row)
    result = _job_dict(row, db)
    result["events"] = [{"id": event.id, "event_type": event.event_type, "status": event.status, "payload": event.payload, "created_at": event.created_at} for event in db.query(PlatformJobEvent).filter(PlatformJobEvent.job_id == job_id).order_by(PlatformJobEvent.id).all()]
    return result


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    row = _authorized_job(db, principal, job_id, "execute")
    if row.status in {"SUCCEEDED", "FAILED", "CANCELLED"}:
        raise HTTPException(status_code=409, detail=f"Job is already {row.status}")
    row.status = "CANCELLED"
    row.error = "Cancelled by user"
    row.updated_at = row.completed_at = _now()
    _release_job_lease(db, row.id)
    _job_event(db, row, "job.cancelled", {"actor": principal.id})
    from . import runtime_observability
    runtime_observability.record_job_terminal(db, row, "CANCELLED", {}, "Cancelled by user")
    _audit(db, principal.id, "job.cancelled", "platform_job", row.id, {})
    if row.job_type == "plugin.execute":
        from . import plugin_runtime
        plugin_runtime.sync_execution_from_job(db, row)
    _release_blocked_jobs(db)
    db.commit()
    return _job_dict(row, db)


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: str, principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    row = _authorized_job(db, principal, job_id, "execute")
    if row.status not in {"FAILED", "CANCELLED"}:
        raise HTTPException(status_code=409, detail="Only failed or cancelled jobs can be retried")
    dependencies = _dependency_rows(db, row)
    row.status = "QUEUED" if all(item.status in _SUCCESSFUL_JOB_STATUSES for item in dependencies) else "BLOCKED"
    row.attempt += 1
    row.progress = 0
    row.error = None
    row.result = {}
    row.started_at = row.completed_at = None
    row.updated_at = _now()
    _set_execution(row, available_at=_now())
    _release_job_lease(db, row.id)
    _job_event(db, row, "job.retried", {"attempt": row.attempt, "actor": principal.id})
    from . import runtime_observability
    runtime_observability.record_job_progress(db, row, "Job manually retried", {"attempt": row.attempt})
    _audit(db, principal.id, "job.retried", "platform_job", row.id, {"attempt": row.attempt})
    if row.job_type == "plugin.execute":
        from . import plugin_runtime
        plugin_runtime.sync_execution_from_job(db, row)
    db.commit()
    return _job_dict(row, db)


def _job_events_after(principal: Principal, cursor: int, job_id: Optional[str],
                      allowed_projects: Optional[List[str]]) -> List[Any]:
    db = SessionLocal()
    try:
        query = db.query(PlatformJobEvent).filter(PlatformJobEvent.id > cursor)
        if job_id:
            job = _authorized_job(db, principal, job_id, "view")
            query = query.filter(PlatformJobEvent.job_id == job.id)
        elif allowed_projects is not None:
            query = query.join(PlatformJob, PlatformJob.id == PlatformJobEvent.job_id).filter(PlatformJob.project_id.in_(allowed_projects))
        events = query.order_by(PlatformJobEvent.id).limit(100).all()
        return [
            (
                event.id,
                event.event_type,
                json_dumps({"id": event.id, "job_id": event.job_id, "event_type": event.event_type, "status": event.status, "payload": event.payload, "created_at": event.created_at}),
            )
            for event in events
        ]
    finally:
        db.close()


@router.get("/events/stream")
@router.get("/api/v1/events/stream")
async def event_stream(request: Request, after: int = 0, job_id: Optional[str] = None, once: bool = False, principal: Principal = Depends(require_detached_permission("view"))):
    scope_db = SessionLocal()
    try:
        allowed_projects = tenancy.accessible_project_ids(scope_db, principal)
    finally:
        scope_db.close()
    async def generate():
        cursor = after
        idle_cycles = 0
        while True:
            # Off the event loop, as the collaboration reads are (GOAL_FOUNDATIONS, measured during A8).
            serialized_events = await run_in_threadpool(_job_events_after, principal, cursor, job_id, allowed_projects)
            for event_id, event_type, event_data in serialized_events:
                cursor = event_id
                yield f"id: {event_id}\nevent: {event_type}\ndata: {event_data}\n\n"
            if once:
                break
            if await request.is_disconnected():
                break
            idle_cycles += 1
            if idle_cycles % 15 == 0:
                yield ": heartbeat\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def json_dumps(value: Dict[str, Any]) -> str:
    import json
    return json.dumps(value, separators=(",", ":"), default=str)
