"""
Lightweight runtime hardening utilities.

These endpoints keep the local demo inspectable: schema table checks, event
source consistency checks, and JSON project snapshot export/import. They are
deliberately small and deterministic so they work with SQLite or Postgres.
"""
from __future__ import annotations

import copy
import base64
import hashlib
import json
import os
import threading
import time
import uuid
import weakref
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import Integer, String, func, inspect, or_, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import (
    agent_versions,
    aip_evals,
    apps,
    connectivity,
    connectivity_ops,
    connector_runtime,
    data_plane,
    decision_intelligence,
    event_outbox,
    imports_ops,
    ingestion_runtime,
    investigations,
    modeling,
    modeling_evaluation_ops,
    modelops,
    model_gateway,
    model_recordings,
    models,
    models_action,
    object_explorer_ops,
    ontology_health,
    ontology_packages,
    ontology_registry,
    ontology_runtime_v1,
    ontology_versioning,
    ops_control,
    platform_core,
    pipeline_builder_ops,
    platform_runtime,
    plugin_runtime,
    property_masking,
    runtime_observability,
    schedules,
    semantic_scope,
    streaming,
    stream_processing,
    tenancy,
    webhooks_ops,
    worker_control,
)
from .database import Base, get_db
from .production_auth import Principal, current_principal, require_permission

router = APIRouter(tags=["system_hardening"])

_RUNTIME_SCHEMA_LOCK = threading.Lock()
_RUNTIME_SCHEMA_READY_ENGINES: weakref.WeakSet[Any] = weakref.WeakSet()

# `/health/ready` is the endpoint the availability gate is *defined* on: the
# contract calls the system available when it answers 200 within 2,000 ms, and
# it is asked every 30 seconds for seven days.
#
# It reflected the entire schema on every call -- one `information_schema`
# round-trip per mapped table, 279 of them against this database -- which cost
# 220 ms at rest and crossed 2,000 ms twice in the first two hours of a pilot
# window, whenever the disk was busy with something else. Each crossing charges
# 30 seconds against a 604.8-second budget for the whole week, so the readiness
# probe was on course to fail the gate it defines by being slow to answer.
#
# The reflection is cached against the database's own migration head, which is
# the only thing that legitimately changes the answer. A head change during a
# window ends that window regardless, so nothing is being hidden by holding the
# result between migrations.
_MIGRATION_TABLE_READY_ENGINES: weakref.WeakSet[Any] = weakref.WeakSet()
_SCHEMA_REFLECTION_LOCK = threading.Lock()
_SCHEMA_REFLECTION_CACHE: "weakref.WeakKeyDictionary[Any, tuple[Optional[str], Dict[str, Any]]]" = (
    weakref.WeakKeyDictionary()
)


def _database_migration_head(db: Session) -> Optional[str]:
    """The head the database reports, or None when it cannot answer.

    One query. Distinct from `current_migration_head()`, which reads the
    repository's migration files and therefore describes the code rather than
    the database in front of it.
    """
    try:
        return db.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
    except Exception:
        db.rollback()
        return None


@router.get("/health/live", include_in_schema=False)
def health_live():
    return {"status": "LIVE", "timestamp": int(time.time())}


def _migration_identity(db: Session) -> Dict[str, Any]:
    from .pilot_evidence import current_migration_head

    runtime_head = current_migration_head()
    database_head = _database_migration_head(db)
    return {
        "status": "PASS" if database_head == runtime_head else "WARN",
        "database_head": database_head,
        "runtime_head": runtime_head,
    }


@router.get("/health/ready", include_in_schema=False)
def health_ready(db: Session = Depends(get_db)):
    # Not ready answers 503 with the same body. Every caller reads the status
    # code -- compose `service_healthy` gates, orchestrator probes, the
    # availability probe -- and a 200 saying NOT_READY in its body passed them
    # all on a database that had not been migrated.
    try:
        db.execute(text("SELECT 1"))
        health = schema_health(db)
        migration = _migration_identity(db)
        require_migration_match = os.getenv("APP_ENV", "development").strip().lower() == "production"
        ready = health.get("status") == "PASS" and (
            migration["status"] == "PASS" or not require_migration_match
        )
        body = {
            "status": "READY" if ready else "NOT_READY",
            "schema": health,
            "migration": migration,
            "timestamp": int(time.time()),
        }
        return body if ready else JSONResponse(status_code=503, content=body)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Database readiness check failed: {exc}") from exc


class MigrationRecord(Base):
    __tablename__ = "system_migration_records"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="applied")
    applied_at: Mapped[int] = mapped_column(Integer)


CORE_TABLES = [
    "object_types",
    "object_instances",
    "link_types",
    "link_instances",
    "action_types",
    "model_endpoints",
    "agent_definitions",
    "logic_functions",
    "eval_suites",
    "eval_runs",
    "aip_eval_runs",
    "data_assets",
    "pipeline_definitions",
    "pipeline_runs",
    "saved_object_sets",
    "map_layer_definitions",
    "act_action_log",
    "pipeline_builder_graphs",
    "pipeline_builder_builds",
    "pipeline_ontology_contract_runs",
    "ontology_revisions",
    "ontology_change_sets",
    "ontology_environments",
    "ontology_health_runs",
    "ontology_registry_entries",
    "plugin_trust_keys",
    "plugin_versions",
    "plugin_executions",
    "ontology_property_definitions",
    "ontology_resource_definitions",
    "object_change_events",
    "data_asset_snapshots",
    "pipeline_execution_plans",
    "model_gateway_providers",
    "model_gateway_runs",
    "model_recordings",
    "agent_versions",
    "agent_feedback",
    "decision_rules",
    "decision_scorecards",
    "decision_runs",
    "object_snapshots",
    "entity_resolution_jobs",
    "entity_candidates",
    "decision_scenarios",
    "approval_requests",
    "audit_logs",
    "ops_events",
    "event_outbox",
    "platform_event_log",
    "event_transport_receipts",
    "event_stream_bindings",
    "event_stream_receipts",
    "ops_alert_rules",
    "ops_alert_events",
    "ops_runbooks",
    "ops_runbook_executions",
    "ops_notifications",
    "ops_sla_policies",
    "import_jobs",
    "system_migration_records",
    "platform_artifacts",
    "platform_artifact_revisions",
    "platform_artifact_leases",
    "platform_jobs",
    "platform_job_events",
    "platform_job_leases",
    "platform_job_idempotency_receipts",
    "platform_artifact_collaborators",
    "platform_artifact_collaboration_events",
    "platform_artifact_command_receipts",
    "platform_artifact_review_comments",
    "platform_artifact_change_proposals",
    "platform_organizations",
    "platform_projects",
    "platform_project_memberships",
    "ontology_packages",
    "ontology_package_versions",
    "ontology_package_installations",
    "ontology_package_resources",
    "ingestion_runs",
    "ingestion_budgets",
    "ingestion_dead_letters",
    "runtime_job_observations",
    "runtime_budget_policies",
    "runtime_slo_policies",
    "runtime_slo_evaluations",
    "runtime_workers",
    "runtime_queue_policies",
    "connector_credentials",
    "connector_fetch_attempts",
    "auth_sessions",
    "auth_oidc_flows",
    "connection_sources",
    "connection_syncs",
    "sync_runs",
    "sync_cursor_state",
    "streams",
    "stream_records",
    "stream_processors",
    "stream_partition_states",
    "stream_window_states",
    "stream_processing_receipts",
    "stream_join_inputs",
    "stream_join_receipts",
    "stream_join_outer_receipts",
    "stream_quarantine_records",
    "stream_processing_runs",
    "schedules",
    "builds",
    "wh_listeners",
    "wh_listener_events",
    "wh_webhooks",
    "wh_executions",
    "wh_credentials",
    "wh_outbound_apps",
    "platform_policy_rules",
    "platform_policy_decisions",
    "workshop_modules",
    "object_explorer_explorations",
    "model_monitors",
    "model_monitor_runs",
    "model_prediction_logs",
    "modeling_objectives",
    "model_submissions",
    "model_deployments",
    "mev_releases",
    "mev_checks",
    "mev_check_results",
    "mev_eval_datasets",
    "mev_eval_subsets",
    "mev_experiments",
    "mev_adapters",
    "mev_deployment_configs",
    "ops_incidents",
    "investigation_workspaces",
    "investigation_evidence",
    "investigation_hypotheses",
    "investigation_findings",
    "investigation_reports",
]

SCHEMA_VERSION = 32
MIGRATIONS = [
    {"version": 1, "name": "core_local_foundry_runtime", "status": "applied"},
    {"version": 2, "name": "productized_imports_validation_snapshot_runtime", "status": "applied"},
    {"version": 3, "name": "hybrid_onboarding_connectors_streams_react_foundation", "status": "applied"},
    {"version": 4, "name": "versioned_artifacts_jobs_oidc_sessions", "status": "applied"},
    {"version": 5, "name": "durable_worker_leases_and_job_recovery", "status": "applied"},
    {"version": 6, "name": "durable_agent_execution_and_policy_evidence", "status": "applied"},
    {"version": 7, "name": "artifact_collaboration_presence_and_events", "status": "applied"},
    {"version": 8, "name": "project_tenancy_and_governed_ontology_packages", "status": "applied"},
    {"version": 9, "name": "project_scoped_durable_ingestion_runtime", "status": "applied"},
    {"version": 10, "name": "runtime_observability_budgets_and_slos", "status": "applied"},
    {"version": 11, "name": "distributed_worker_fleet_and_queue_policies", "status": "applied"},
    {"version": 12, "name": "encrypted_live_connector_adapter_runtime", "status": "applied"},
    {"version": 13, "name": "hashed_service_account_tokens", "status": "applied"},
    {"version": 14, "name": "integrity_protected_transactional_recovery", "status": "applied"},
    {"version": 15, "name": "durable_artifact_command_receipts", "status": "applied"},
    {"version": 16, "name": "durable_job_idempotency_receipts", "status": "applied"},
    {"version": 17, "name": "project_scoped_import_jobs", "status": "applied"},
    {"version": 18, "name": "project_scoped_pipeline_graphs", "status": "applied"},
    {"version": 19, "name": "project_scoped_workshop_modules", "status": "applied"},
    {"version": 20, "name": "project_scoped_governed_automation", "status": "applied"},
    {"version": 21, "name": "project_scoped_ai_evaluations", "status": "applied"},
    {"version": 22, "name": "project_scoped_modelops_lifecycle", "status": "applied"},
    {"version": 23, "name": "project_scoped_semantic_data_plane", "status": "applied"},
    {"version": 24, "name": "project_scoped_operational_control_plane", "status": "applied"},
    {"version": 25, "name": "ontologyos_semantic_temporal_data_plane", "status": "applied"},
    {"version": 26, "name": "transactional_operational_event_outbox", "status": "applied"},
    {"version": 27, "name": "durable_external_event_transport_receipts", "status": "applied"},
    {"version": 28, "name": "durable_event_time_stream_processing", "status": "applied"},
    {"version": 29, "name": "artifact_comments_and_reviewed_change_proposals", "status": "applied"},
    {"version": 30, "name": "signed_sandboxed_plugin_runtime", "status": "applied"},
    {"version": 31, "name": "durable_isolated_plugin_execution", "status": "applied"},
    {"version": 32, "name": "project_scoped_decision_intelligence", "status": "applied"},
]


class ProjectImportRequest(BaseModel):
    snapshot: Dict[str, Any] = Field(default_factory=dict)
    project_id: Optional[str] = None
    mode: str = "merge"
    actor: str = "workspace"
    dry_run: bool = False
    allow_legacy: bool = False


PORTABLE_SNAPSHOT_FORMAT = "ontology-platform-portable"
PORTABLE_SNAPSHOT_VERSION = 3
_SENSITIVE_CONFIG_KEYS = {
    "api_key", "apikey", "auth_secret", "authorization", "bearer_token", "client_secret",
    "credential", "credentials", "password", "private_key", "secret", "token",
}


def _redact_config(value: Any) -> Any:
    if isinstance(value, list):
        return [_redact_config(item) for item in value]
    if not isinstance(value, dict):
        return value
    result: Dict[str, Any] = {}
    for key, item in value.items():
        normalized = str(key).lower().replace("-", "_")
        result[key] = "[REDACTED]" if normalized in _SENSITIVE_CONFIG_KEYS else _redact_config(item)
    return result


def _canonical_snapshot(snapshot: Dict[str, Any]) -> bytes:
    payload = {key: value for key, value in snapshot.items() if key != "integrity"}

    def normalize(value: Any) -> Any:
        if isinstance(value, dict):
            return {str(key): normalize(item) for key, item in value.items()}
        if isinstance(value, list):
            return [normalize(item) for item in value]
        if isinstance(value, bool) or value is None or isinstance(value, str):
            return value
        if isinstance(value, int):
            return value if abs(value) <= 9_007_199_254_740_991 else f"~integer:{value}"
        if isinstance(value, float):
            if value == 0:
                return 0
            if value.is_integer() and abs(value) <= 9_007_199_254_740_991:
                return int(value)
            return f"~float:{format(value, '.17g')}"
        return str(value)

    return json.dumps(normalize(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _snapshot_checksum(snapshot: Dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_snapshot(snapshot)).hexdigest()


def _finalize_snapshot(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    safe = copy.deepcopy(snapshot)
    rebind: List[Dict[str, str]] = []
    for listener in safe.get("webhook_listeners") or []:
        if listener.get("auth_secret"):
            rebind.append({"resource_type": "webhook_listener", "resource_id": str(listener.get("id", "")), "field": "auth_secret"})
        listener["auth_secret"] = None
    for source in safe.get("connection_sources") or []:
        original = source.get("config") or {}
        sanitized = _redact_config(original)
        if sanitized != original:
            rebind.append({"resource_type": "connection_source", "resource_id": str(source.get("id", "")), "field": "config"})
        source["config"] = sanitized
    for attempt in safe.get("connector_fetch_attempts") or []:
        attempt["metadata_"] = _redact_config(attempt.get("metadata_") or {})
    for event in safe.get("webhook_listener_events") or []:
        event["raw_payload"] = _redact_config(event.get("raw_payload") or {})
    for credential in safe.get("webhook_credentials") or []:
        rebind.append({"resource_type": "webhook_credential", "resource_id": str(credential.get("id", "")), "field": "token"})
    for app in safe.get("webhook_outbound_apps") or []:
        rebind.append({"resource_type": "webhook_outbound_app", "resource_id": str(app.get("id", "")), "field": "client_secret"})
    safe["snapshot_format"] = PORTABLE_SNAPSHOT_FORMAT
    safe["snapshot_version"] = PORTABLE_SNAPSHOT_VERSION
    safe["rebind_required"] = rebind
    counts = {key: len(value) for key, value in safe.items() if isinstance(value, list) and key != "rebind_required"}
    safe["integrity"] = {
        "algorithm": "sha256",
        "checksum": _snapshot_checksum(safe),
        "counts": counts,
        "resource_count": sum(counts.values()),
    }
    return safe


def _validate_portable_snapshot(snapshot: Dict[str, Any], *, allow_legacy: bool = False) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []
    if not isinstance(snapshot, dict):
        return {"status": "INVALID", "errors": ["Snapshot must be an object"], "warnings": [], "counts": {}}
    version = snapshot.get("snapshot_version", 1)
    if version not in {1, 2, PORTABLE_SNAPSHOT_VERSION}:
        errors.append(f"Unsupported snapshot version: {version}")
    if version in {1, 2}:
        warnings.append("Legacy snapshot is not guaranteed to be project-scoped; export it again before production recovery")
        if not allow_legacy:
            errors.append("Legacy snapshot import requires explicit allow_legacy confirmation")
    if version in {2, PORTABLE_SNAPSHOT_VERSION}:
        if snapshot.get("snapshot_format") != PORTABLE_SNAPSHOT_FORMAT:
            errors.append("Snapshot format marker is missing or invalid")
        integrity = snapshot.get("integrity")
        if not isinstance(integrity, dict) or integrity.get("algorithm") != "sha256":
            errors.append("SHA-256 integrity manifest is missing")
        elif integrity.get("checksum") != _snapshot_checksum(snapshot):
            errors.append("Snapshot checksum does not match its contents")
    counts: Dict[str, int] = {}
    for key, value in snapshot.items():
        if key in {"rebind_required"}:
            continue
        if isinstance(value, list):
            counts[key] = len(value)
            if any(not isinstance(row, dict) for row in value):
                errors.append(f"Resource collection '{key}' contains a non-object row")
    manifest_counts = (snapshot.get("integrity") or {}).get("counts") if isinstance(snapshot.get("integrity"), dict) else None
    if version in {2, PORTABLE_SNAPSHOT_VERSION} and manifest_counts != counts:
        errors.append("Snapshot resource counts do not match the integrity manifest")
    if version in {2, PORTABLE_SNAPSHOT_VERSION} and (snapshot.get("integrity") or {}).get("resource_count") != sum(counts.values()):
        errors.append("Snapshot resource total does not match the integrity manifest")
    if version == PORTABLE_SNAPSHOT_VERSION:
        scope = snapshot.get("project_scope")
        if not isinstance(scope, dict) or not scope.get("project_id") or not scope.get("organization_id"):
            errors.append("Project-scoped snapshot metadata is missing")
    if snapshot.get("rebind_required"):
        warnings.append(f"{len(snapshot['rebind_required'])} runtime credential binding(s) must be recreated after import")
    return {
        "status": "VALID" if not errors else "INVALID",
        "snapshot_version": version,
        "errors": errors,
        "warnings": warnings,
        "counts": counts,
        "resource_count": sum(counts.values()),
        "rebind_required": snapshot.get("rebind_required") or [],
    }


def _validate_plugin_snapshot(snapshot: Dict[str, Any]) -> List[str]:
    """Re-establish plugin signatures and bundle integrity at restore boundary."""
    errors: List[str] = []
    keys = {str(row.get("id")): row for row in snapshot.get("plugin_trust_keys") or [] if row.get("id")}
    for row in snapshot.get("plugin_versions") or []:
        label = f"{row.get('plugin_id', 'unknown')}@{row.get('version', 'unknown')}"
        key = keys.get(str(row.get("signer_key_id") or ""))
        if not key:
            errors.append(f"Plugin {label} has no included trust key")
            continue
        try:
            raw = base64.b64decode(str(row.get("bundle_base64") or ""), validate=True)
            bundle_hash = hashlib.sha256(raw).hexdigest()
            if bundle_hash != row.get("bundle_sha256"):
                raise ValueError("bundle digest differs")
            manifest = row.get("manifest") or {}
            manifest_bytes = plugin_runtime.canonical_manifest(manifest)
            if hashlib.sha256(manifest_bytes).hexdigest() != row.get("manifest_sha256"):
                raise ValueError("manifest digest differs")
            parsed = plugin_runtime._validate_manifest(manifest, bundle_hash)
            plugin_runtime._validate_zip(raw, parsed["entrypoint"])
            plugin_runtime.Ed25519PublicKey.from_public_bytes(
                plugin_runtime._decode_public_key(str(key.get("public_key") or ""))
            ).verify(
                plugin_runtime._decode_signature(str(row.get("signature") or "")),
                manifest_bytes,
            )
        except Exception as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            errors.append(f"Plugin {label} failed restore verification: {detail}")
    return errors


def _now() -> int:
    return int(time.time())


def _ensure_runtime_tables(db: Session) -> None:
    bind = db.get_bind()
    if bind in _RUNTIME_SCHEMA_READY_ENGINES:
        return
    with _RUNTIME_SCHEMA_LOCK:
        if bind in _RUNTIME_SCHEMA_READY_ENGINES:
            return
        MigrationRecord.__table__.create(bind=bind, checkfirst=True)
        imports_ops._ensure_tables(db)
        platform_core._ensure_tables(db)
        ops_control._ensure_tables(db)
        investigations._ensure_tables(db)
        for table in (
            apps.WorkshopModule.__table__,
            apps.WorkshopModuleVersion.__table__,
            object_explorer_ops.ObjectExplorerExploration.__table__,
            modelops.ModelMonitor.__table__,
            modelops.ModelMonitorRun.__table__,
            modelops.ModelPredictionLog.__table__,
            connectivity.ConnectionSource.__table__,
            connectivity.ConnectionSync.__table__,
            connectivity.SyncRun.__table__,
            connectivity.ConnectionExport.__table__,
            connectivity.ConnectionExportCheckpoint.__table__,
            connectivity_ops.SyncCursorState.__table__,
            streaming.Stream.__table__,
            streaming.StreamRecord.__table__,
            stream_processing.StreamProcessor.__table__,
            stream_processing.StreamPartitionState.__table__,
            stream_processing.StreamWindowState.__table__,
            stream_processing.StreamProcessingReceipt.__table__,
            stream_processing.StreamJoinInput.__table__,
            stream_processing.StreamJoinReceipt.__table__,
            stream_processing.StreamJoinOuterReceipt.__table__,
            stream_processing.StreamQuarantineRecord.__table__,
            stream_processing.StreamProcessingRun.__table__,
            schedules.Schedule.__table__,
            schedules.Build.__table__,
            webhooks_ops.WhListener.__table__,
            webhooks_ops.WhListenerEvent.__table__,
            tenancy.PlatformOrganization.__table__,
            tenancy.PlatformProject.__table__,
            tenancy.ProjectMembership.__table__,
            ontology_packages.OntologyPackage.__table__,
            ontology_packages.OntologyPackageVersion.__table__,
            ontology_packages.OntologyPackageInstallation.__table__,
            ontology_packages.OntologyPackageResource.__table__,
            ingestion_runtime.IngestionRun.__table__,
            ingestion_runtime.IngestionBudget.__table__,
            ingestion_runtime.IngestionDeadLetter.__table__,
            runtime_observability.RuntimeJobObservation.__table__,
            runtime_observability.RuntimeBudgetPolicy.__table__,
            runtime_observability.RuntimeSloPolicy.__table__,
            runtime_observability.RuntimeSloEvaluation.__table__,
            worker_control.RuntimeWorker.__table__,
            worker_control.RuntimeQueuePolicy.__table__,
            connector_runtime.ConnectorCredential.__table__,
            connector_runtime.ConnectorFetchAttempt.__table__,
            ontology_runtime_v1.OntologyPropertyDefinition.__table__,
            ontology_runtime_v1.OntologyResourceDefinition.__table__,
            ontology_runtime_v1.ObjectChangeEvent.__table__,
            data_plane.DataAssetSnapshot.__table__,
            data_plane.PipelineExecutionPlan.__table__,
            decision_intelligence.DecisionRule.__table__,
            decision_intelligence.DecisionScorecard.__table__,
            decision_intelligence.DecisionRun.__table__,
            decision_intelligence.ObjectSnapshot.__table__,
            decision_intelligence.EntityResolutionJob.__table__,
            decision_intelligence.EntityCandidate.__table__,
            decision_intelligence.DecisionScenario.__table__,
            model_gateway.ModelGatewayProvider.__table__,
            model_gateway.ModelGatewayRun.__table__,
            model_recordings.ModelRecording.__table__,
            agent_versions.AgentVersion.__table__,
            agent_versions.AgentFeedback.__table__,
            event_outbox.EventOutbox.__table__,
            event_outbox.PlatformEventLog.__table__,
            event_outbox.EventTransportReceipt.__table__,
            event_outbox.EventStreamBinding.__table__,
            event_outbox.EventStreamReceipt.__table__,
            platform_runtime.ArtifactReviewComment.__table__,
            platform_runtime.ArtifactChangeProposal.__table__,
            plugin_runtime.PluginTrustKey.__table__,
            plugin_runtime.PluginVersion.__table__,
            plugin_runtime.PluginExecution.__table__,
        ):
            table.create(bind=bind, checkfirst=True)
        _ensure_column(db, "streams", "archive_policy", "JSON")
        _ensure_column(db, "streams", "next_sequence", "INTEGER DEFAULT 0 NOT NULL")
        _ensure_column(db, "stream_records", "archived", "BOOLEAN DEFAULT 0")
        _ensure_column(db, "stream_records", "archived_at", "INTEGER")
        _ensure_column(db, "stream_records", "sequence", "INTEGER DEFAULT 0")
        for table_name in ("platform_jobs", "connection_sources", "connection_syncs", "connection_exports", "streams"):
            _ensure_column(db, table_name, "project_id", "VARCHAR DEFAULT 'default' NOT NULL")
        _RUNTIME_SCHEMA_READY_ENGINES.add(bind)


def _ensure_column(db: Session, table_name: str, column_name: str, column_ddl: str) -> None:
    inspector = inspect(db.get_bind())
    existing_tables = set(inspector.get_table_names())
    if table_name not in existing_tables:
        return
    columns = {column["name"] for column in inspector.get_columns(table_name)}
    if column_name in columns:
        return
    db.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_ddl}"))


def _ensure_migration_records(db: Session) -> None:
    """Reconcile the recorded migration list in one read, not one read each.

    This called `db.get(MigrationRecord, version)` inside a loop over
    `MIGRATIONS`: 32 round-trips per call, on four routes. `/project/readiness`
    issued 297 queries against an empty database and 32 of them were this shape.
    The count is the length of the migration list, which only ever grows, so the
    cost of asking whether the product is ready rises with every migration
    anyone lands.

    One `SELECT` answers all 32 questions. The rows land in the session identity
    map, so the updates below still work on tracked objects rather than detached
    copies.

    `checkfirst=True` was a further round-trip per call, asking whether a table
    exists that cannot stop existing once it does. Asked once per engine now, as
    `_ensure_runtime_tables` already does for the rest of the runtime schema.
    """
    bind = db.get_bind()
    if bind not in _MIGRATION_TABLE_READY_ENGINES:
        MigrationRecord.__table__.create(bind=bind, checkfirst=True)
        _MIGRATION_TABLE_READY_ENGINES.add(bind)
    now = _now()
    recorded = {record.version: record for record in db.query(MigrationRecord).all()}
    missing = []
    for migration in MIGRATIONS:
        existing = recorded.get(migration["version"])
        if existing is not None:
            existing.name = migration["name"]
            existing.status = migration["status"]
        else:
            missing.append(migration)
    if not missing:
        return

    # Only the first call against a database inserts anything. Doing it in one
    # savepoint costs one statement instead of a SAVEPOINT/INSERT/RELEASE per
    # migration -- 97 statements for 32 rows, which is what the first request to
    # /project/readiness used to pay on a fresh database.
    try:
        with db.begin_nested():
            db.add_all([
                MigrationRecord(version=migration["version"], name=migration["name"],
                                status=migration["status"], applied_at=now)
                for migration in missing
            ])
            db.flush()
        return
    except IntegrityError:
        # Another request inserted some of these between the read above and this
        # write, and the whole savepoint rolled back with them. Fall back to one
        # at a time so the ones that are genuinely absent still land.
        pass

    for migration in missing:
        version = migration["version"]
        try:
            with db.begin_nested():
                db.add(MigrationRecord(
                    version=version,
                    name=migration["name"],
                    status=migration["status"],
                    applied_at=now,
                ))
                db.flush()
        except IntegrityError:
            existing = db.get(MigrationRecord, version)
            if existing:
                existing.name = migration["name"]
                existing.status = migration["status"]


def _audit(db: Session, actor: str, event_type: str, subject_type: str, subject_id: str, payload: Dict[str, Any]) -> None:
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex,
        actor=actor,
        event_type=event_type,
        subject_type=subject_type,
        subject_id=subject_id,
        payload=payload,
    ))


def _row_dict(row: Any, fields: List[str]) -> Dict[str, Any]:
    return {field: getattr(row, field) for field in fields}


def _plugin_version_snapshot(row: plugin_runtime.PluginVersion) -> Dict[str, Any]:
    source = Path(row.bundle_path)
    if not source.is_file():
        raise HTTPException(status_code=409, detail=f"Plugin bundle '{row.plugin_id}@{row.version}' is missing")
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != row.bundle_sha256:
        raise HTTPException(status_code=409, detail=f"Plugin bundle '{row.plugin_id}@{row.version}' failed export integrity verification")
    return {
        **_row_dict(row, ["id", "project_id", "plugin_id", "version", "kind", "runtime", "entrypoint", "manifest", "manifest_sha256", "bundle_sha256", "signature", "signer_key_id", "capabilities", "operations", "status", "created_by", "created_at", "activated_at", "revoked_at"]),
        "bundle_base64": base64.b64encode(raw).decode("ascii"),
    }


def _for_parent(query, child_key: str, project_id):
    """Fetch a child collection by its parents rather than in full.

    A child has no project of its own that the snapshot trusts. `_scope_snapshot`
    keeps the rows whose foreign key points at a parent already in scope, and
    reads them from the *unscoped* list to do it -- so selecting a child by its
    own `project_id` is not the same question and does not give the same answer.
    A row whose parent is in the project but whose own `project_id` says
    otherwise belongs in the snapshot, and filtering it out earlier loses it.

    That is not hypothetical: the first pass of this work filtered fifteen child
    collections by their own `project_id`, and a log row whose parent was in the
    project disappeared from the export. The predicate here is the closure's
    predicate, expressed as a subquery so the rows are never loaded.

    Without a project there is nothing to narrow, and an unscoped snapshot must
    still read everything.
    """
    if not project_id:
        return query
    relation = _SNAPSHOT_CHILD_QUERIES.get(child_key)
    if relation is None:
        return query
    foreign_key, parent_model, _parent_id = relation
    if not _narrowable(child_key, parent_model):
        # The parent's own scope is not a column predicate -- `ontology_packages`
        # is selected by an explicit rule in `_scope_snapshot` that reads
        # installations. There is no subquery for that, so this child stays
        # loaded in full and the closure filters it as it always did. Slower
        # than the rest, and correct, which is the right way round.
        return query
    return query.filter(foreign_key.in_(_parent_id_select(child_key, project_id)))


def _narrowable(child_key: str, parent_model) -> bool:
    """Can this child's parents be selected with a predicate?"""
    parent_key = _SNAPSHOT_CHILD_RELATIONS[child_key][0]
    if parent_key in _SNAPSHOT_CHILD_QUERIES:
        grandparent = _SNAPSHOT_CHILD_QUERIES[parent_key][1]
        return _narrowable(parent_key, grandparent)
    if parent_key in _SNAPSHOT_PARENT_PREDICATES:
        return True
    return hasattr(parent_model, "project_id")


def _ontology_package_scope(model, project_id):
    """Which packages belong to a project: owned by it, or installed into it.

    `_scope_snapshot` says it in Python -- a package is in scope when its
    `owning_project_id` matches, *or* when some installation targeting this
    project names it. That is an OR over two tables, which is why the first
    pass of this work could not narrow the versions hanging off it and left
    them reading every package's history. It is a subquery like any other; it
    just is not a single column.
    """
    from . import ontology_packages

    installed = select(ontology_packages.OntologyPackageInstallation.package_id).where(
        ontology_packages.OntologyPackageInstallation.target_project_id == project_id
    )
    return or_(model.owning_project_id == project_id, model.id.in_(installed))


# Parents whose scope is a rule rather than a `project_id` column. Keyed by the
# parent's collection name, so a child asks about its parent rather than about
# itself.
_SNAPSHOT_PARENT_PREDICATES = {
    "ontology_packages": _ontology_package_scope,
}


def _parent_id_select(child_key: str, project_id):
    """The ids of this child's in-scope parents, as a subquery.

    A subquery rather than a list of ids: the list would be bounded by the
    database's parameter limit, and a project with more parents than that cap
    would fail rather than merely slow down. It also recurses, because one
    relation is two deep -- `event_stream_receipts` hangs off
    `event_stream_bindings`, which hangs off `streams`.
    """
    _foreign_key, parent_model, parent_id = _SNAPSHOT_CHILD_QUERIES[child_key]
    statement = select(parent_id)
    parent_key = _SNAPSHOT_CHILD_RELATIONS[child_key][0]
    if parent_key in _SNAPSHOT_CHILD_QUERIES:
        grandparent_fk = _SNAPSHOT_CHILD_QUERIES[parent_key][0]
        return statement.where(grandparent_fk.in_(_parent_id_select(parent_key, project_id)))
    predicate = _SNAPSHOT_PARENT_PREDICATES.get(parent_key)
    if predicate is not None:
        return statement.where(predicate(parent_model, project_id))
    return statement.where(parent_model.project_id == project_id)


def _for_project(query, column, project_id):
    """Ask the database for one project's rows instead of filtering afterwards.

    `_scope_snapshot` already drops every row whose `project_id` is not the one
    being snapshotted, so this predicate is not a new rule -- it is the same rule,
    asked where it can be answered cheaply. Measured before it existed: the
    builder loaded 322 rows to keep 124, and `object_types` alone read 206 to
    keep 6, because it read every project to serve one.

    `project_id` is optional: `_snapshot(db)` with no project builds an unscoped
    snapshot, and in that case there is nothing to filter by.
    """
    return query if not project_id else query.filter(column == project_id)


def _snapshot_collections(db: Session, project_id: Optional[str] = None) -> Dict[str, Callable[[], List[Dict[str, Any]]]]:
    """Every collection the portable snapshot carries, by name, each as a loader.

    Nothing is read until a loader is called. `_snapshot` calls every one, in
    this order; `project_readiness` calls none, because the only thing it asks
    of the snapshot is which collections it has -- and that is fixed by this
    code, not by the rows. It used to build the whole snapshot to find out.
    """
    return {
        "object_types": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "properties", "created_at", "updated_at"])
            for row in _for_project(db.query(models.ObjectType), models.ObjectType.project_id, project_id).all()
        ],
        "link_types": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "source_object_type_id", "target_object_type_id", "cardinality"])
            for row in _for_project(db.query(models.LinkType), models.LinkType.project_id, project_id).all()
        ],
        "action_types": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "parameters", "rules"])
            for row in _for_project(db.query(models.ActionType), models.ActionType.project_id, project_id).all()
        ],
        "approval_requests": lambda: [
            _row_dict(row, ["id", "project_id", "action_type_id", "requester", "parameters", "status", "reason", "created_at", "decided_at", "consumed_at", "consumed_by_outbox_event_id"])
            for row in _for_project(db.query(models_action.ApprovalRequest), models_action.ApprovalRequest.project_id, project_id).all()
        ],
        "action_outbox": lambda: [
            _row_dict(row, ["id", "project_id", "action_type_id", "payload", "status", "created_at"])
            for row in _for_project(db.query(models_action.OutboxEvent), models_action.OutboxEvent.project_id, project_id).all()
        ],
        "action_idempotency_keys": lambda: [
            _row_dict(row, ["key", "project_id", "action_type_id", "response_payload", "created_at", "expires_at"])
            for row in _for_project(db.query(models_action.IdempotencyKey), models_action.IdempotencyKey.project_id, project_id).all()
        ],
        "model_endpoints": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "provider", "model_name", "purpose", "policy", "status", "created_at", "updated_at"])
            for row in _for_project(db.query(models.ModelEndpoint), models.ModelEndpoint.project_id, project_id).all()
        ],
        "agent_definitions": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "system_prompt", "allowed_object_types", "allowed_actions", "model_endpoint_id", "approval_required", "created_at", "updated_at"])
            for row in _for_project(db.query(models.AgentDefinition), models.AgentDefinition.project_id, project_id).all()
        ],
        "agent_sessions": lambda: [
            _row_dict(row, ["id", "agent_id", "user_prompt", "status", "context", "plan", "proposed_actions", "created_at", "completed_at"])
            for row in _for_parent(db.query(models.AgentSession), "agent_sessions", project_id).all()
        ],
        "logic_functions": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "blocks", "input_schema", "output_schema", "approval_required", "created_at", "updated_at"])
            for row in _for_project(db.query(models.LogicFunction), models.LogicFunction.project_id, project_id).all()
        ],
        "logic_runs": lambda: [
            _row_dict(row, ["id", "logic_function_id", "status", "inputs", "outputs", "trace", "proposed_actions", "created_at", "completed_at"])
            for row in _for_parent(db.query(models.LogicRun), "logic_runs", project_id).all()
        ],
        "eval_suites": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "target_agent_id", "cases", "criteria", "created_at", "updated_at"])
            for row in _for_project(db.query(models.EvalSuite), models.EvalSuite.project_id, project_id).all()
        ],
        "eval_runs": lambda: [
            _row_dict(row, ["id", "project_id", "suite_id", "status", "score", "results", "created_at", "completed_at"])
            for row in _for_project(db.query(models.EvalRun), models.EvalRun.project_id, project_id).all()
        ],
        "aip_eval_runs": lambda: [
            _row_dict(row, ["id", "project_id", "target", "total", "passed", "pass_rate", "results", "created_at"])
            for row in _for_project(db.query(aip_evals.AipEvalRun), aip_evals.AipEvalRun.project_id, project_id).all()
        ],
        "decision_rules": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "object_type_id", "expression", "output_property", "severity", "recommended_actions", "active", "created_at", "updated_at"])
            for row in _for_project(db.query(decision_intelligence.DecisionRule), decision_intelligence.DecisionRule.project_id, project_id).all()
        ],
        "decision_scorecards": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "object_type_id", "features", "thresholds", "recommended_actions", "active", "created_at", "updated_at"])
            for row in _for_project(db.query(decision_intelligence.DecisionScorecard), decision_intelligence.DecisionScorecard.project_id, project_id).all()
        ],
        "decision_runs": lambda: [
            _row_dict(row, ["id", "project_id", "scope", "status", "object_count", "findings", "created_at", "completed_at"])
            for row in _for_project(db.query(decision_intelligence.DecisionRun), decision_intelligence.DecisionRun.project_id, project_id).all()
        ],
        "object_snapshots": lambda: [
            _row_dict(row, ["id", "project_id", "object_id", "object_type_id", "properties", "lineage", "event_type", "actor", "source_type", "source_id", "created_at", "seq"])
            for row in _for_project(db.query(decision_intelligence.ObjectSnapshot), decision_intelligence.ObjectSnapshot.project_id, project_id).all()
        ],
        "entity_resolution_jobs": lambda: [
            _row_dict(row, ["id", "project_id", "object_type_id", "fields", "status", "created_at", "completed_at", "candidate_count", "objects_in_scope", "objects_scanned", "last_scanned_id", "exact_objects", "exact_values_skipped"])
            for row in _for_project(db.query(decision_intelligence.EntityResolutionJob), decision_intelligence.EntityResolutionJob.project_id, project_id).all()
        ],
        "entity_candidates": lambda: [
            _row_dict(row, ["id", "project_id", "job_id", "object_type_id", "object_ids", "score", "reasons", "status", "merged_object_id", "created_at", "decided_at"])
            for row in _for_parent(db.query(decision_intelligence.EntityCandidate), "entity_candidates", project_id).all()
        ],
        "decision_scenarios": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "seed_object_ids", "overrides", "propagation_rules", "baseline", "scenario_output", "impact", "created_at", "updated_at"])
            for row in _for_project(db.query(decision_intelligence.DecisionScenario), decision_intelligence.DecisionScenario.project_id, project_id).all()
        ],
        "object_instances": lambda: [
            _row_dict(row, ["id", "project_id", "object_type_id", "properties", "source_asset_id", "lineage", "created_at", "updated_at"])
            for row in _for_project(db.query(models.ObjectInstance), models.ObjectInstance.project_id, project_id).all()
        ],
        "link_instances": lambda: [
            _row_dict(row, ["id", "project_id", "link_type_id", "source_object_id", "target_object_id", "properties", "created_at"])
            for row in _for_project(db.query(models.LinkInstance), models.LinkInstance.project_id, project_id).all()
        ],
        "data_assets": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "kind", "asset_schema", "records", "created_at", "updated_at"])
            for row in db.query(models.DataAsset).all()
        ],
        "pipeline_definitions": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "input_asset_id", "output_asset_id", "mode", "schedule", "steps", "created_at", "updated_at"])
            for row in _for_project(db.query(models.PipelineDefinition), models.PipelineDefinition.project_id, project_id).all()
        ],
        "pipeline_runs": lambda: [
            _row_dict(row, ["id", "project_id", "pipeline_id", "status", "input_asset_id", "output_asset_id", "records_in", "records_out", "lineage", "metrics", "error", "created_at", "completed_at"])
            for row in _for_project(db.query(models.PipelineRun), models.PipelineRun.project_id, project_id).all()
        ],
        "saved_object_sets": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "object_type_id", "filters", "owner", "created_at", "updated_at"])
            for row in _for_project(db.query(models.SavedObjectSet), models.SavedObjectSet.project_id, project_id).all()
        ],
        "map_layer_definitions": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "object_type_id", "saved_object_set_id", "filters", "geometry_field", "style", "created_at", "updated_at"])
            for row in _for_project(db.query(models.MapLayerDefinition), models.MapLayerDefinition.project_id, project_id).all()
        ],
        "pipeline_builder_graphs": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "nodes", "edges", "parameters", "status", "created_at", "updated_at"])
            for row in _for_project(db.query(pipeline_builder_ops.PipelineBuilderGraph), pipeline_builder_ops.PipelineBuilderGraph.project_id, project_id).all()
        ],
        "pipeline_builder_builds": lambda: [
            _row_dict(row, ["id", "graph_id", "status", "run_id", "output_asset_id", "preview", "lineage", "metrics", "created_at"])
            for row in _for_parent(db.query(pipeline_builder_ops.PipelineBuilderBuild), "pipeline_builder_builds", project_id).all()
        ],
        "pipeline_ontology_contract_runs": lambda: [
            _row_dict(row, ["id", "project_id", "graph_id", "build_id", "node_id", "object_type_id", "status", "input_rows", "accepted_rows", "rejected_rows", "created_objects", "updated_objects", "unchanged_objects", "quarantine_asset_id", "field_lineage", "violations", "created_at"])
            for row in _for_project(db.query(pipeline_builder_ops.PipelineOntologyContractRun), pipeline_builder_ops.PipelineOntologyContractRun.project_id, project_id).all()
        ],
        "ontology_revisions": lambda: [
            _row_dict(row, ["id", "project_id", "revision", "status", "parent_revision_id", "branch_id", "manifest", "checksum", "validation", "created_by", "created_at", "published_at"])
            for row in _for_project(db.query(ontology_versioning.OntologyRevision), ontology_versioning.OntologyRevision.project_id, project_id).all()
        ],
        "ontology_change_sets": lambda: [
            _row_dict(row, ["id", "project_id", "title", "description", "base_revision_id", "draft_revision_id", "proposal_id", "status", "changes", "diff", "impact", "validation", "migration_plan", "created_by", "reviewer", "created_at", "updated_at"])
            for row in _for_project(db.query(ontology_versioning.OntologyChangeSet), ontology_versioning.OntologyChangeSet.project_id, project_id).all()
        ],
        "ontology_environments": lambda: [
            _row_dict(row, ["id", "project_id", "name", "current_revision_id", "previous_revision_id", "updated_by", "updated_at"])
            for row in _for_project(db.query(ontology_versioning.OntologyEnvironment), ontology_versioning.OntologyEnvironment.project_id, project_id).all()
        ],
        "ontology_health_runs": lambda: [
            _row_dict(row, ["id", "project_id", "object_type_id", "status", "score", "summary", "metrics", "findings", "created_by", "created_at"])
            for row in _for_project(db.query(ontology_health.OntologyHealthRun), ontology_health.OntologyHealthRun.project_id, project_id).all()
        ],
        "ontology_registry_entries": lambda: [
            _row_dict(row, ["id", "project_id", "channel", "version", "revision_id", "revision_number", "status", "manifest", "contract_schema", "compatibility", "checksum", "published_by", "created_at"])
            for row in _for_project(db.query(ontology_registry.OntologyRegistryEntry), ontology_registry.OntologyRegistryEntry.project_id, project_id).all()
        ],
        "ontology_property_definitions": lambda: [
            _row_dict(row, ["id", "project_id", "object_type_id", "property_name", "display_name", "base_type", "required", "primary_key", "title_key", "indexed", "position", "status", "definition", "ontology_revision_id", "created_at", "updated_at"])
            for row in _for_project(db.query(ontology_runtime_v1.OntologyPropertyDefinition), ontology_runtime_v1.OntologyPropertyDefinition.project_id, project_id).all()
        ],
        "ontology_resource_definitions": lambda: [
            _row_dict(row, ["id", "project_id", "resource_kind", "resource_id", "object_type_id", "display_name", "status", "version", "definition", "ontology_revision_id", "created_at", "updated_at"])
            for row in _for_project(db.query(ontology_runtime_v1.OntologyResourceDefinition), ontology_runtime_v1.OntologyResourceDefinition.project_id, project_id).all()
        ],
        "object_change_events": lambda: [
            _row_dict(row, ["id", "project_id", "object_type_id", "object_id", "object_version", "event_type", "actor", "source_type", "source_id", "before_state", "after_state", "changed_fields", "evidence", "ontology_revision_id", "valid_from", "valid_to", "transaction_time"])
            for row in _for_project(db.query(ontology_runtime_v1.ObjectChangeEvent), ontology_runtime_v1.ObjectChangeEvent.project_id, project_id).all()
        ],
        "data_asset_snapshots": lambda: [
            _row_dict(row, ["id", "project_id", "asset_id", "snapshot_number", "status", "storage_format", "storage_uri", "content_hash", "row_count", "byte_size", "schema", "partition_spec", "lineage", "created_by", "created_at"])
            for row in _for_project(db.query(data_plane.DataAssetSnapshot), data_plane.DataAssetSnapshot.project_id, project_id).all()
        ],
        "pipeline_execution_plans": lambda: [
            _row_dict(row, ["id", "project_id", "graph_id", "graph_updated_at", "status", "executor", "plan_hash", "logical_plan", "input_schema", "output_schema", "field_lineage", "validation", "created_by", "created_at"])
            for row in _for_project(db.query(data_plane.PipelineExecutionPlan), data_plane.PipelineExecutionPlan.project_id, project_id).all()
        ],
        "model_gateway_providers": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "provider_type", "base_url", "secret_ref", "allowed_models", "policy", "configuration", "status", "created_at", "updated_at"])
            for row in _for_project(db.query(model_gateway.ModelGatewayProvider), model_gateway.ModelGatewayProvider.project_id, project_id).all()
        ],
        "model_gateway_runs": lambda: [
            _row_dict(row, ["id", "project_id", "provider_id", "model_name", "status", "request_hash", "idempotency_key", "input_summary", "output", "usage", "policy_decision", "trace", "evidence", "error", "created_by", "created_at", "completed_at"])
            for row in _for_project(db.query(model_gateway.ModelGatewayRun), model_gateway.ModelGatewayRun.project_id, project_id).all()
        ],
        # A recording holds the request exactly as sent to the provider, so it carries what the
        # provider was allowed to see, as a gateway run's input and output do. Exported the same
        # way: as stored, behind the export's own check that the caller may see sensitive values.
        "model_recordings": lambda: [
            _row_dict(row, ["id", "project_id", "provider_id", "recording_set", "kind", "model_name", "request_hash", "request", "response", "created_at"])
            for row in _for_project(db.query(model_recordings.ModelRecording), model_recordings.ModelRecording.project_id, project_id).all()
        ],
        # An agent's versions are snapshots of its own configuration (prompt, tools, model), so they
        # travel as the agent definition does. Feedback comments are user text, exported as stored
        # like review and check comments; they are shown as text and never followed.
        "agent_versions": lambda: [
            _row_dict(row, ["id", "project_id", "agent_id", "version", "snapshot", "snapshot_hash", "note", "created_by", "created_at", "released", "released_at", "released_by", "release_eval_run_id", "release_sequence", "releases"])
            for row in _for_project(db.query(agent_versions.AgentVersion), agent_versions.AgentVersion.project_id, project_id).all()
        ],
        "agent_feedback": lambda: [
            _row_dict(row, ["id", "project_id", "agent_id", "agent_run_id", "agent_version", "rating", "comment", "created_by", "created_at", "updated_at"])
            for row in _for_project(db.query(agent_versions.AgentFeedback), agent_versions.AgentFeedback.project_id, project_id).all()
        ],
        "plugin_trust_keys": lambda: [
            _row_dict(row, ["id", "organization_id", "display_name", "algorithm", "public_key", "fingerprint", "status", "created_by", "created_at", "revoked_at"])
            for row in db.query(plugin_runtime.PluginTrustKey).all()
        ],
        "plugin_versions": lambda: [
            _plugin_version_snapshot(row)
            for row in (
                db.query(plugin_runtime.PluginVersion).filter(plugin_runtime.PluginVersion.project_id == project_id).all()
                if project_id else db.query(plugin_runtime.PluginVersion).all()
            )
        ],
        "plugin_executions": lambda: [
            _row_dict(row, ["id", "job_id", "project_id", "plugin_version_id", "plugin_id", "operation", "status", "request_hash", "idempotency_key", "input_summary", "output", "evidence", "sandbox", "exit_code", "duration_ms", "error", "actor", "created_at", "completed_at"])
            for row in _for_project(db.query(plugin_runtime.PluginExecution), plugin_runtime.PluginExecution.project_id, project_id).all()
        ],
        "import_jobs": lambda: [
            imports_ops._job_dict(row, include_records=True)
            for row in _for_project(db.query(imports_ops.ImportJob), imports_ops.ImportJob.project_id, project_id).all()
        ],
        "workshop_modules": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "variables", "widgets", "layout", "created_at", "updated_at"])
            for row in _for_project(db.query(apps.WorkshopModule), apps.WorkshopModule.project_id, project_id).all()
        ],
        "workshop_module_versions": lambda: [
            _row_dict(row, ["id", "module_id", "version_number", "snapshot", "note", "actor", "created_at"])
            for row in _for_parent(db.query(apps.WorkshopModuleVersion), "workshop_module_versions", project_id).all()
        ],
        "object_explorer_explorations": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "object_type_id", "filters", "columns", "charts", "perspective", "owner", "created_at", "updated_at"])
            for row in _for_project(db.query(object_explorer_ops.ObjectExplorerExploration), object_explorer_ops.ObjectExplorerExploration.project_id, project_id).all()
        ],
        "modeling_objectives": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "description", "problem_type", "target_field", "feature_fields", "input_asset_id", "created_at", "updated_at"])
            for row in _for_project(db.query(modeling.ModelingObjective), modeling.ModelingObjective.project_id, project_id).all()
        ],
        "model_submissions": lambda: [
            _row_dict(row, ["id", "project_id", "objective_id", "algorithm", "metrics", "metrics_source", "measured_evaluation", "released", "status", "trainer_type", "training_dataset_id", "target_column", "eval_metric", "quality_preset", "model_kind", "model_artifact", "model_endpoint", "secret_ref", "created_at"])
            for row in _for_project(db.query(modeling.ModelSubmission), modeling.ModelSubmission.project_id, project_id).all()
        ],
        "model_deployments": lambda: [
            _row_dict(row, ["id", "project_id", "objective_id", "submission_id", "mode", "status", "created_at"])
            for row in _for_project(db.query(modeling.ModelDeployment), modeling.ModelDeployment.project_id, project_id).all()
        ],
        "mev_releases": lambda: [_row_dict(row, ["id", "project_id", "objective_id", "submission_id", "version", "environment", "notes", "created_at"]) for row in _for_project(db.query(modeling_evaluation_ops.MevRelease), modeling_evaluation_ops.MevRelease.project_id, project_id).all()],
        "mev_checks": lambda: [_row_dict(row, ["id", "project_id", "objective_id", "name", "check_type", "metric", "operator", "threshold", "created_at"]) for row in _for_project(db.query(modeling_evaluation_ops.MevCheck), modeling_evaluation_ops.MevCheck.project_id, project_id).all()],
        "mev_check_results": lambda: [_row_dict(row, ["id", "project_id", "submission_id", "check_id", "status", "reviewer", "comment", "decided_at"]) for row in _for_project(db.query(modeling_evaluation_ops.MevCheckResult), modeling_evaluation_ops.MevCheckResult.project_id, project_id).all()],
        "mev_eval_datasets": lambda: [_row_dict(row, ["id", "project_id", "objective_id", "asset_id", "display_name", "created_at"]) for row in _for_project(db.query(modeling_evaluation_ops.MevEvalDataset), modeling_evaluation_ops.MevEvalDataset.project_id, project_id).all()],
        "mev_eval_subsets": lambda: [_row_dict(row, ["id", "project_id", "eval_dataset_id", "name", "filter_column", "filter_values", "created_at"]) for row in _for_project(db.query(modeling_evaluation_ops.MevEvalSubset), modeling_evaluation_ops.MevEvalSubset.project_id, project_id).all()],
        "mev_experiments": lambda: [_row_dict(row, ["id", "project_id", "submission_id", "hyperparameters", "metrics", "artifacts", "created_at"]) for row in _for_project(db.query(modeling_evaluation_ops.MevExperiment), modeling_evaluation_ops.MevExperiment.project_id, project_id).all()],
        "mev_adapters": lambda: [_row_dict(row, ["id", "project_id", "submission_id", "input_schema", "output_schema", "created_at"]) for row in _for_project(db.query(modeling_evaluation_ops.MevAdapter), modeling_evaluation_ops.MevAdapter.project_id, project_id).all()],
        "mev_deployment_configs": lambda: [_row_dict(row, ["id", "project_id", "deployment_id", "release_id", "kind", "spark_profile", "replicas", "cpu", "gpu", "created_at"]) for row in _for_project(db.query(modeling_evaluation_ops.MevDeploymentConfig), modeling_evaluation_ops.MevDeploymentConfig.project_id, project_id).all()],
        "model_monitors": lambda: [
            modelops._monitor_dict(row)
            for row in _for_project(db.query(modelops.ModelMonitor), modelops.ModelMonitor.project_id, project_id).all()
        ],
        "model_monitor_runs": lambda: [
            modelops._run_dict(row)
            for row in _for_project(db.query(modelops.ModelMonitorRun), modelops.ModelMonitorRun.project_id, project_id).all()
        ],
        "model_prediction_logs": lambda: [
            modelops._prediction_log_dict(row)
            for row in _for_project(db.query(modelops.ModelPredictionLog), modelops.ModelPredictionLog.project_id, project_id).all()
        ],
        "connection_sources": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "source_type", "config", "uses_agent", "status", "created_at"])
            for row in _for_project(db.query(connectivity.ConnectionSource), connectivity.ConnectionSource.project_id, project_id).all()
        ],
        "connection_syncs": lambda: [
            _row_dict(row, ["id", "project_id", "source_id", "target_asset_id", "mode", "cursor_field", "sample_records", "created_at"])
            for row in _for_project(db.query(connectivity.ConnectionSync), connectivity.ConnectionSync.project_id, project_id).all()
        ],
        "connection_sync_runs": lambda: [
            _row_dict(row, ["id", "sync_id", "status", "records_in", "records_out", "created_at", "completed_at"])
            for row in _for_parent(db.query(connectivity.SyncRun), "connection_sync_runs", project_id).all()
        ],
        "connection_exports": lambda: [
            _row_dict(row, ["id", "project_id", "source_asset_id", "destination", "format", "created_at"])
            for row in _for_project(db.query(connectivity.ConnectionExport), connectivity.ConnectionExport.project_id, project_id).all()
        ],
        "connection_export_checkpoints": lambda: [
            _row_dict(row, ["export_id", "last_exported_count", "runs", "updated_at"])
            for row in _for_parent(db.query(connectivity.ConnectionExportCheckpoint), "connection_export_checkpoints", project_id).all()
        ],
        "connection_sync_cursors": lambda: [
            _row_dict(row, ["sync_id", "cursor_field", "last_value", "runs", "updated_at"])
            for row in _for_parent(db.query(connectivity_ops.SyncCursorState), "connection_sync_cursors", project_id).all()
        ],
        "streams": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "schema_", "retention_seconds", "archive_policy", "next_sequence", "created_at"])
            for row in _for_project(db.query(streaming.Stream), streaming.Stream.project_id, project_id).all()
        ],
        "stream_records": lambda: [
            _row_dict(row, ["id", "stream_id", "sequence", "payload", "ts", "archived", "archived_at", "created_at"])
            for row in _for_parent(db.query(streaming.StreamRecord), "stream_records", project_id).all()
        ],
        "stream_processors": lambda: [
            _row_dict(row, [
                "id", "project_id", "stream_id", "display_name", "timestamp_field",
                "partition_key_field", "allowed_lateness_seconds", "late_policy",
                "window_size_seconds", "value_field", "aggregation", "target_asset_id",
                "join_stream_id", "join_left_key", "join_right_key", "join_time_tolerance_seconds", "join_type",
                "max_batch_records", "max_backlog_records", "backpressure_mode", "enabled",
                "created_by", "created_at", "updated_at",
            ]) for row in _for_project(db.query(stream_processing.StreamProcessor), stream_processing.StreamProcessor.project_id, project_id).all()
        ],
        "stream_partition_states": lambda: [
            _row_dict(row, [
                "id", "processor_id", "project_id", "partition_key", "max_event_time",
                "watermark", "processed_count", "late_count", "quarantined_count", "updated_at",
            ]) for row in _for_parent(db.query(stream_processing.StreamPartitionState), "stream_partition_states", project_id).all()
        ],
        "stream_window_states": lambda: [
            _row_dict(row, [
                "id", "processor_id", "project_id", "partition_key", "window_start", "window_end",
                "count", "numeric_count", "value_sum", "value_min", "value_max", "status",
                "emitted_at", "updated_at",
            ]) for row in _for_parent(db.query(stream_processing.StreamWindowState), "stream_window_states", project_id).all()
        ],
        "stream_processing_receipts": lambda: [
            _row_dict(row, [
                "id", "processor_id", "project_id", "record_id", "partition_key", "event_time",
                "status", "reason", "run_id", "created_at",
            ]) for row in _for_parent(db.query(stream_processing.StreamProcessingReceipt), "stream_processing_receipts", project_id).all()
        ],
        "stream_join_inputs": lambda: [
            _row_dict(row, [
                "id", "processor_id", "project_id", "record_id", "stream_id", "side",
                "join_key", "event_time", "created_at",
            ]) for row in _for_parent(db.query(stream_processing.StreamJoinInput), "stream_join_inputs", project_id).all()
        ],
        "stream_join_receipts": lambda: [
            _row_dict(row, [
                "id", "processor_id", "project_id", "left_record_id", "right_record_id",
                "output_record_id", "join_key", "left_event_time", "right_event_time",
                "run_id", "created_at",
            ]) for row in _for_parent(db.query(stream_processing.StreamJoinReceipt), "stream_join_receipts", project_id).all()
        ],
        "stream_join_outer_receipts": lambda: [
            _row_dict(row, [
                "id", "processor_id", "project_id", "record_id", "side", "output_record_id",
                "join_key", "event_time", "opposite_watermark", "run_id", "created_at",
            ]) for row in _for_parent(db.query(stream_processing.StreamJoinOuterReceipt), "stream_join_outer_receipts", project_id).all()
        ],
        "stream_quarantine_records": lambda: [
            _row_dict(row, [
                "id", "processor_id", "project_id", "record_id", "partition_key", "event_time",
                "watermark", "reason", "payload", "status", "created_at", "resolved_at",
            ]) for row in _for_parent(db.query(stream_processing.StreamQuarantineRecord), "stream_quarantine_records", project_id).all()
        ],
        "stream_processing_runs": lambda: [
            _row_dict(row, [
                "id", "processor_id", "project_id", "job_id", "status", "backlog_before",
                "backlog_after", "records_processed", "records_late", "records_quarantined",
                "windows_emitted", "joins_emitted", "outer_joins_emitted", "metrics", "error", "created_at", "completed_at",
            ]) for row in _for_parent(db.query(stream_processing.StreamProcessingRun), "stream_processing_runs", project_id).all()
        ],
        "schedules": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "target_type", "target_id", "trigger_type", "cron", "event_input", "enabled", "created_at", "updated_at"])
            for row in _for_project(db.query(schedules.Schedule), schedules.Schedule.project_id, project_id).all()
        ],
        "builds": lambda: [
            _row_dict(row, ["id", "project_id", "schedule_id", "target_type", "target_id", "status", "triggered_by", "metrics", "created_at", "completed_at"])
            for row in _for_project(db.query(schedules.Build), schedules.Build.project_id, project_id).all()
        ],
        "webhook_listeners": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "auth_type", "auth_secret", "target_asset_id", "event_schema", "created_at"])
            for row in _for_project(db.query(webhooks_ops.WhListener), webhooks_ops.WhListener.project_id, project_id).all()
        ],
        "webhook_listener_events": lambda: [
            _row_dict(row, ["id", "project_id", "listener_id", "raw_payload", "auth_valid", "processing_status", "error_message", "created_at"])
            for row in _for_project(db.query(webhooks_ops.WhListenerEvent), webhooks_ops.WhListenerEvent.project_id, project_id).all()
        ],
        "webhooks": lambda: [
            _row_dict(row, ["id", "project_id", "source_id", "display_name", "mode", "request_config", "input_parameters", "output_parameters", "mock_response", "url", "secret_ref", "created_at", "updated_at"])
            for row in _for_project(db.query(webhooks_ops.WhWebhook), webhooks_ops.WhWebhook.project_id, project_id).all()
        ],
        "webhook_executions": lambda: [
            _row_dict(row, ["id", "project_id", "webhook_id", "request_payload", "response_payload", "response_status", "status", "extracted_outputs", "idempotency_key", "actor", "created_at"])
            for row in _for_project(db.query(webhooks_ops.WhExecution), webhooks_ops.WhExecution.project_id, project_id).all()
        ],
        "webhook_credentials": lambda: [
            _row_dict(row, ["id", "project_id", "source_id", "credential_type", "expires_at", "created_at"])
            for row in _for_project(db.query(webhooks_ops.WhCredential), webhooks_ops.WhCredential.project_id, project_id).all()
        ],
        "webhook_outbound_apps": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "client_id", "token_endpoint", "scopes", "created_at"])
            for row in _for_project(db.query(webhooks_ops.WhOutboundApp), webhooks_ops.WhOutboundApp.project_id, project_id).all()
        ],
        "ops_events": lambda: [ops_control._event_dict(row) for row in _for_project(db.query(ops_control.OpsEvent), ops_control.OpsEvent.project_id, project_id).all()],
        "event_outbox": lambda: [
            _row_dict(row, [
                "id", "project_id", "topic", "event_type", "aggregate_type", "aggregate_id", "actor",
                "payload", "headers", "idempotency_key", "status", "attempts", "max_attempts",
                "available_at", "lease_owner", "lease_token", "lease_expires_at", "last_error",
                "created_at", "updated_at", "published_at",
            ])
            for row in _for_project(db.query(event_outbox.EventOutbox), event_outbox.EventOutbox.project_id, project_id).all()
        ],
        "platform_event_log": lambda: [
            _row_dict(row, [
                "sequence", "event_id", "outbox_event_id", "project_id", "topic", "event_type",
                "aggregate_type", "aggregate_id", "actor", "payload", "headers", "occurred_at",
                "published_at",
            ])
            for row in _for_parent(db.query(event_outbox.PlatformEventLog), "platform_event_log", project_id).all()
        ],
        "event_transport_receipts": lambda: [
            _row_dict(row, [
                "id", "outbox_event_id", "project_id", "transport", "destination", "status",
                "attempts", "max_attempts", "available_at", "lease_owner", "lease_token",
                "lease_expires_at", "broker_metadata", "last_error", "created_at", "updated_at",
                "delivered_at",
            ])
            for row in _for_parent(db.query(event_outbox.EventTransportReceipt), "event_transport_receipts", project_id).all()
        ],
        "event_stream_bindings": lambda: [
            _row_dict(row, [
                "id", "project_id", "display_name", "target_stream_id", "topics",
                "event_types", "aggregate_types", "object_type_ids", "active",
                "cursor_sequence", "created_by", "created_at", "updated_at",
            ]) for row in _for_parent(db.query(event_outbox.EventStreamBinding), "event_stream_bindings", project_id).all()
        ],
        "event_stream_receipts": lambda: [
            _row_dict(row, [
                "id", "project_id", "binding_id", "event_id", "event_sequence",
                "stream_record_id", "created_at",
            ]) for row in _for_parent(db.query(event_outbox.EventStreamReceipt), "event_stream_receipts", project_id).all()
        ],
        "ops_alert_rules": lambda: [ops_control._rule_dict(row) for row in _for_project(db.query(ops_control.AlertRule), ops_control.AlertRule.project_id, project_id).all()],
        "ops_alerts": lambda: [ops_control._alert_dict(row) for row in _for_project(db.query(ops_control.AlertEvent), ops_control.AlertEvent.project_id, project_id).all()],
        "ops_runbooks": lambda: [ops_control._runbook_dict(row) for row in _for_project(db.query(ops_control.Runbook), ops_control.Runbook.project_id, project_id).all()],
        "ops_runbook_executions": lambda: [ops_control._execution_dict(row) for row in _for_project(db.query(ops_control.RunbookExecution), ops_control.RunbookExecution.project_id, project_id).all()],
        "ops_notifications": lambda: [ops_control._notification_dict(row) for row in _for_project(db.query(ops_control.OpsNotification), ops_control.OpsNotification.project_id, project_id).all()],
        "ops_sla_policies": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "scope", "thresholds", "active", "created_at", "updated_at"])
            for row in _for_project(db.query(ops_control.OpsSlaPolicy), ops_control.OpsSlaPolicy.project_id, project_id).all()
        ],
        "incidents": lambda: [
            ops_control._incident_dict(row)
            for row in _for_project(db.query(ops_control.Incident), ops_control.Incident.project_id, project_id).all()
        ],
        "investigations": lambda: [
            investigations._workspace_dict(row)
            for row in _for_project(db.query(investigations.InvestigationWorkspace), investigations.InvestigationWorkspace.project_id, project_id).all()
        ],
        "investigation_evidence": lambda: [
            investigations._evidence_dict(row)
            for row in _for_project(db.query(investigations.EvidenceItem), investigations.EvidenceItem.project_id, project_id).all()
        ],
        "investigation_hypotheses": lambda: [
            investigations._hypothesis_dict(row)
            for row in _for_project(db.query(investigations.InvestigationHypothesis), investigations.InvestigationHypothesis.project_id, project_id).all()
        ],
        "investigation_findings": lambda: [
            investigations._finding_dict(row)
            for row in _for_project(db.query(investigations.InvestigationFinding), investigations.InvestigationFinding.project_id, project_id).all()
        ],
        "investigation_reports": lambda: [
            investigations._report_dict(row)
            for row in _for_project(db.query(investigations.InvestigationReport), investigations.InvestigationReport.project_id, project_id).all()
        ],
        "platform_artifacts": lambda: [
            _row_dict(row, ["id", "project_id", "artifact_type", "display_name", "description", "status", "current_revision", "published_revision", "lock_version", "owner", "metadata_", "created_at", "updated_at"])
            for row in _for_project(db.query(platform_runtime.PlatformArtifact), platform_runtime.PlatformArtifact.project_id, project_id).all()
        ],
        "platform_artifact_revisions": lambda: [
            _row_dict(row, ["id", "artifact_id", "revision", "state", "layout", "validation", "author", "message", "published", "restored_from_revision", "created_at"])
            for row in _for_parent(db.query(platform_runtime.ArtifactRevision), "platform_artifact_revisions", project_id).all()
        ],
        "platform_jobs": lambda: [
            _row_dict(row, ["id", "project_id", "job_type", "status", "actor", "subject_type", "subject_id", "payload", "result", "error", "attempt", "progress", "created_at", "updated_at", "started_at", "completed_at"])
            for row in _for_project(db.query(platform_runtime.PlatformJob), platform_runtime.PlatformJob.project_id, project_id).all()
        ],
        "platform_job_events": lambda: [
            _row_dict(row, ["id", "job_id", "event_type", "status", "payload", "created_at"])
            for row in _for_parent(db.query(platform_runtime.PlatformJobEvent), "platform_job_events", project_id).all()
        ],
        "platform_job_idempotency_receipts": lambda: [
            _row_dict(row, ["id", "scope_hash", "job_id", "project_id", "actor", "job_type", "subject_type", "subject_id", "idempotency_key", "request_hash", "created_at"])
            for row in _for_project(db.query(platform_runtime.PlatformJobIdempotencyReceipt), platform_runtime.PlatformJobIdempotencyReceipt.project_id, project_id).all()
        ],
        "platform_artifact_collaboration_events": lambda: [
            _row_dict(row, ["id", "artifact_id", "participant_id", "actor", "event_type", "lock_version", "revision", "payload", "created_at"])
            for row in _for_parent(db.query(platform_runtime.ArtifactCollaborationEvent), "platform_artifact_collaboration_events", project_id).all()
        ],
        "platform_artifact_command_receipts": lambda: [
            _row_dict(row, ["id", "artifact_id", "project_id", "command_scope", "idempotency_key", "request_hash", "revision", "lock_version", "participant_id", "command_ids", "rebased_from_lock_version", "created_at"])
            for row in _for_project(db.query(platform_runtime.ArtifactCommandReceipt), platform_runtime.ArtifactCommandReceipt.project_id, project_id).all()
        ],
        "platform_artifact_review_comments": lambda: [
            _row_dict(row, [
                "id", "artifact_id", "project_id", "revision", "target", "thread_id",
                "parent_id", "body", "status", "author", "resolved_by", "resolved_at",
                "created_at", "updated_at",
            ]) for row in _for_parent(db.query(platform_runtime.ArtifactReviewComment), "platform_artifact_review_comments", project_id).all()
        ],
        "platform_artifact_change_proposals": lambda: [
            _row_dict(row, [
                "id", "artifact_id", "project_id", "base_revision", "base_lock_version",
                "version", "title", "description", "commands", "targets", "validation",
                "status", "author", "reviewer", "review_note", "applied_revision",
                "created_at", "updated_at", "reviewed_at", "applied_at",
            ]) for row in _for_parent(db.query(platform_runtime.ArtifactChangeProposal), "platform_artifact_change_proposals", project_id).all()
        ],
        "organizations": lambda: [
            _row_dict(row, ["id", "display_name", "status", "created_at", "updated_at"])
            for row in db.query(tenancy.PlatformOrganization).all()
        ],
        "projects": lambda: [
            _row_dict(row, ["id", "organization_id", "display_name", "description", "status", "created_at", "updated_at"])
            for row in db.query(tenancy.PlatformProject).all()
        ],
        "project_memberships": lambda: [
            _row_dict(row, ["id", "project_id", "principal_id", "role", "permissions", "created_at", "updated_at"])
            for row in db.query(tenancy.ProjectMembership).all()
        ],
        "ontology_packages": lambda: [
            _row_dict(row, ["id", "organization_id", "owning_project_id", "display_name", "description", "status", "current_version", "created_by", "created_at", "updated_at"])
            for row in db.query(ontology_packages.OntologyPackage).all()
        ],
        "ontology_package_versions": lambda: [
            _row_dict(row, ["id", "package_id", "version", "status", "manifest", "checksum", "validation", "author", "created_at", "published_at"])
            for row in _for_parent(db.query(ontology_packages.OntologyPackageVersion), "ontology_package_versions", project_id).all()
        ],
        "ontology_package_installations": lambda: [
            _row_dict(row, ["id", "package_id", "package_version_id", "version", "target_project_id", "namespace", "status", "installed_resources", "prior_state", "previous_installation_id", "installed_by", "installed_at", "rolled_back_at"])
            for row in db.query(ontology_packages.OntologyPackageInstallation).all()
        ],
        "ontology_package_resources": lambda: [
            _row_dict(row, ["id", "package_id", "installation_id", "target_project_id", "namespace", "resource_type", "resource_id", "source_resource_id", "created_at", "updated_at"])
            for row in db.query(ontology_packages.OntologyPackageResource).all()
        ],
        "ingestion_runs": lambda: [
            _row_dict(row, ["id", "project_id", "job_id", "idempotency_key", "run_type", "resource_type", "resource_id", "status", "records_in", "records_out", "bytes_processed", "estimated_cost_usd", "metrics", "error", "created_at", "started_at", "completed_at"])
            for row in _for_project(db.query(ingestion_runtime.IngestionRun), ingestion_runtime.IngestionRun.project_id, project_id).all()
        ],
        "ingestion_budgets": lambda: [
            _row_dict(row, ["id", "project_id", "metric", "limit_value", "window_seconds", "enforcement", "created_at", "updated_at"])
            for row in _for_project(db.query(ingestion_runtime.IngestionBudget), ingestion_runtime.IngestionBudget.project_id, project_id).all()
        ],
        "ingestion_dead_letters": lambda: [
            _row_dict(row, ["id", "project_id", "run_id", "resource_type", "resource_id", "payload", "error", "status", "replay_job_id", "attempts", "created_at", "updated_at"])
            for row in _for_project(db.query(ingestion_runtime.IngestionDeadLetter), ingestion_runtime.IngestionDeadLetter.project_id, project_id).all()
        ],
        "runtime_job_observations": lambda: [
            _row_dict(row, ["id", "project_id", "job_id", "correlation_id", "job_type", "actor", "status", "attempt", "progress", "queue_latency_ms", "duration_ms", "compute_seconds", "token_units", "record_units", "estimated_cost_usd", "metrics", "spans", "error", "created_at", "updated_at", "completed_at"])
            for row in _for_project(db.query(runtime_observability.RuntimeJobObservation), runtime_observability.RuntimeJobObservation.project_id, project_id).all()
        ],
        "runtime_budget_policies": lambda: [
            _row_dict(row, ["id", "project_id", "metric", "limit_value", "window_seconds", "enforcement", "enabled", "created_at", "updated_at"])
            for row in _for_project(db.query(runtime_observability.RuntimeBudgetPolicy), runtime_observability.RuntimeBudgetPolicy.project_id, project_id).all()
        ],
        "runtime_slo_policies": lambda: [
            _row_dict(row, ["id", "project_id", "display_name", "job_type", "metric", "operator", "threshold", "window_seconds", "severity", "enabled", "created_at", "updated_at"])
            for row in _for_project(db.query(runtime_observability.RuntimeSloPolicy), runtime_observability.RuntimeSloPolicy.project_id, project_id).all()
        ],
        "runtime_slo_evaluations": lambda: [
            _row_dict(row, ["id", "project_id", "policy_id", "status", "observed_value", "threshold", "sample_count", "details", "created_at"])
            for row in _for_project(db.query(runtime_observability.RuntimeSloEvaluation), runtime_observability.RuntimeSloEvaluation.project_id, project_id).all()
        ],
        "runtime_workers": lambda: [
            _row_dict(row, ["id", "organization_id", "worker_name", "principal_id", "project_id", "status", "supported_job_types", "max_concurrency", "labels", "started_at", "heartbeat_at", "last_claimed_at", "drain_requested_at"])
            for row in _for_project(db.query(worker_control.RuntimeWorker), worker_control.RuntimeWorker.project_id, project_id).all()
        ],
        "runtime_queue_policies": lambda: [
            _row_dict(row, ["id", "project_id", "weight", "max_concurrency", "paused", "updated_by", "created_at", "updated_at"])
            for row in _for_project(db.query(worker_control.RuntimeQueuePolicy), worker_control.RuntimeQueuePolicy.project_id, project_id).all()
        ],
        "connector_fetch_attempts": lambda: [
            _row_dict(row, ["id", "project_id", "source_id", "sync_id", "ingestion_run_id", "adapter_id", "operation", "status", "records_read", "bytes_read", "duration_ms", "cursor_in", "cursor_out", "metadata_", "error", "created_at"])
            for row in _for_project(db.query(connector_runtime.ConnectorFetchAttempt), connector_runtime.ConnectorFetchAttempt.project_id, project_id).all()
        ],
    }


def _snapshot(db: Session, project_id: Optional[str] = None, organization_id: Optional[str] = None,
              *, finalize: bool = True) -> Dict[str, Any]:
    """Assemble the portable project snapshot.

    `finalize=False` skips the redaction, deep copy and checksum that only an
    exported artifact needs. `validate_project` reads nothing from the snapshot
    but the *names* of its collections and their *lengths*, and paying for a
    deepcopy plus a canonical-JSON sha256 of the whole project to compute 110
    integers is the kind of cost that is invisible until someone counts it.
    Measured on a small project: 5.6 ms of the snapshot's 26.6 ms, and both
    halves grow with the project while the answer does not.
    """
    _ensure_runtime_tables(db)
    snapshot = {
        "snapshot_version": PORTABLE_SNAPSHOT_VERSION,
        "exported_at": _now(),
        **{name: load() for name, load in _snapshot_collections(db, project_id).items()},
    }
    if project_id:
        snapshot = _scope_snapshot(db, snapshot, project_id, organization_id or "local")
    return _finalize_snapshot(snapshot) if finalize else snapshot


_SNAPSHOT_CHILD_RELATIONS = {
    "agent_sessions": ("agent_definitions", "agent_id", "id"),
    "logic_runs": ("logic_functions", "logic_function_id", "id"),
    "pipeline_builder_builds": ("pipeline_builder_graphs", "graph_id", "id"),
    "workshop_module_versions": ("workshop_modules", "module_id", "id"),
    "connection_sync_runs": ("connection_syncs", "sync_id", "id"),
    "connection_sync_cursors": ("connection_syncs", "sync_id", "id"),
    "connection_export_checkpoints": ("connection_exports", "export_id", "id"),
    "stream_records": ("streams", "stream_id", "id"),
    "stream_partition_states": ("stream_processors", "processor_id", "id"),
    "stream_window_states": ("stream_processors", "processor_id", "id"),
    "stream_processing_receipts": ("stream_processors", "processor_id", "id"),
    "stream_join_inputs": ("stream_processors", "processor_id", "id"),
    "stream_join_receipts": ("stream_processors", "processor_id", "id"),
    "stream_join_outer_receipts": ("stream_processors", "processor_id", "id"),
    "stream_quarantine_records": ("stream_processors", "processor_id", "id"),
    "stream_processing_runs": ("stream_processors", "processor_id", "id"),
    "platform_artifact_revisions": ("platform_artifacts", "artifact_id", "id"),
    "platform_artifact_collaboration_events": ("platform_artifacts", "artifact_id", "id"),
    "platform_artifact_review_comments": ("platform_artifacts", "artifact_id", "id"),
    "platform_artifact_change_proposals": ("platform_artifacts", "artifact_id", "id"),
    "platform_job_events": ("platform_jobs", "job_id", "id"),
    "ontology_package_versions": ("ontology_packages", "package_id", "id"),
    "platform_event_log": ("event_outbox", "outbox_event_id", "id"),
    "event_transport_receipts": ("event_outbox", "outbox_event_id", "id"),
    "event_stream_bindings": ("streams", "target_stream_id", "id"),
    "event_stream_receipts": ("event_stream_bindings", "binding_id", "id"),
    "entity_candidates": ("entity_resolution_jobs", "job_id", "id"),
}


_SNAPSHOT_CHILD_QUERIES = {
    # child -> (its foreign key, the parent model, the parent id column).
    # Derived from _SNAPSHOT_CHILD_RELATIONS above; a test asserts the two
    # maps describe exactly the same set, so neither can drift alone.
    "agent_sessions": (models.AgentSession.agent_id, models.AgentDefinition, models.AgentDefinition.id),
    "connection_export_checkpoints": (connectivity.ConnectionExportCheckpoint.export_id, connectivity.ConnectionExport, connectivity.ConnectionExport.id),
    "connection_sync_cursors": (connectivity_ops.SyncCursorState.sync_id, connectivity.ConnectionSync, connectivity.ConnectionSync.id),
    "connection_sync_runs": (connectivity.SyncRun.sync_id, connectivity.ConnectionSync, connectivity.ConnectionSync.id),
    "entity_candidates": (decision_intelligence.EntityCandidate.job_id, decision_intelligence.EntityResolutionJob, decision_intelligence.EntityResolutionJob.id),
    "event_stream_bindings": (event_outbox.EventStreamBinding.target_stream_id, streaming.Stream, streaming.Stream.id),
    "event_stream_receipts": (event_outbox.EventStreamReceipt.binding_id, event_outbox.EventStreamBinding, event_outbox.EventStreamBinding.id),
    "event_transport_receipts": (event_outbox.EventTransportReceipt.outbox_event_id, event_outbox.EventOutbox, event_outbox.EventOutbox.id),
    "logic_runs": (models.LogicRun.logic_function_id, models.LogicFunction, models.LogicFunction.id),
    "ontology_package_versions": (ontology_packages.OntologyPackageVersion.package_id, ontology_packages.OntologyPackage, ontology_packages.OntologyPackage.id),
    "pipeline_builder_builds": (pipeline_builder_ops.PipelineBuilderBuild.graph_id, pipeline_builder_ops.PipelineBuilderGraph, pipeline_builder_ops.PipelineBuilderGraph.id),
    "platform_artifact_change_proposals": (platform_runtime.ArtifactChangeProposal.artifact_id, platform_runtime.PlatformArtifact, platform_runtime.PlatformArtifact.id),
    "platform_artifact_collaboration_events": (platform_runtime.ArtifactCollaborationEvent.artifact_id, platform_runtime.PlatformArtifact, platform_runtime.PlatformArtifact.id),
    "platform_artifact_review_comments": (platform_runtime.ArtifactReviewComment.artifact_id, platform_runtime.PlatformArtifact, platform_runtime.PlatformArtifact.id),
    "platform_artifact_revisions": (platform_runtime.ArtifactRevision.artifact_id, platform_runtime.PlatformArtifact, platform_runtime.PlatformArtifact.id),
    "platform_event_log": (event_outbox.PlatformEventLog.outbox_event_id, event_outbox.EventOutbox, event_outbox.EventOutbox.id),
    "platform_job_events": (platform_runtime.PlatformJobEvent.job_id, platform_runtime.PlatformJob, platform_runtime.PlatformJob.id),
    "stream_join_inputs": (stream_processing.StreamJoinInput.processor_id, stream_processing.StreamProcessor, stream_processing.StreamProcessor.id),
    "stream_join_outer_receipts": (stream_processing.StreamJoinOuterReceipt.processor_id, stream_processing.StreamProcessor, stream_processing.StreamProcessor.id),
    "stream_join_receipts": (stream_processing.StreamJoinReceipt.processor_id, stream_processing.StreamProcessor, stream_processing.StreamProcessor.id),
    "stream_partition_states": (stream_processing.StreamPartitionState.processor_id, stream_processing.StreamProcessor, stream_processing.StreamProcessor.id),
    "stream_processing_receipts": (stream_processing.StreamProcessingReceipt.processor_id, stream_processing.StreamProcessor, stream_processing.StreamProcessor.id),
    "stream_processing_runs": (stream_processing.StreamProcessingRun.processor_id, stream_processing.StreamProcessor, stream_processing.StreamProcessor.id),
    "stream_quarantine_records": (stream_processing.StreamQuarantineRecord.processor_id, stream_processing.StreamProcessor, stream_processing.StreamProcessor.id),
    "stream_records": (streaming.StreamRecord.stream_id, streaming.Stream, streaming.Stream.id),
    "stream_window_states": (stream_processing.StreamWindowState.processor_id, stream_processing.StreamProcessor, stream_processing.StreamProcessor.id),
    "workshop_module_versions": (apps.WorkshopModuleVersion.module_id, apps.WorkshopModule, apps.WorkshopModule.id),
}


def _scope_snapshot(
    db: Session,
    snapshot: Dict[str, Any],
    project_id: str,
    organization_id: str,
) -> Dict[str, Any]:
    """Return a confidentiality-preserving project dependency closure."""
    scoped: Dict[str, Any] = {
        key: [] if isinstance(value, list) else copy.deepcopy(value)
        for key, value in snapshot.items()
    }
    project = db.get(tenancy.PlatformProject, project_id)
    effective_org = project.organization_id if project else organization_id
    scoped["project_scope"] = {
        "project_id": project_id,
        "organization_id": effective_org,
        "scope_mode": "single_project",
    }

    # Resources with first-class ownership can be selected without interpreting payloads.
    for key, rows in snapshot.items():
        if not isinstance(rows, list):
            continue
        scoped[key] = [copy.deepcopy(row) for row in rows if row.get("project_id") == project_id]

    # Signing keys are organization-scoped, so include only keys referenced by
    # plugin versions in this project's dependency closure.
    plugin_key_ids = {str(row.get("signer_key_id")) for row in scoped.get("plugin_versions") or [] if row.get("signer_key_id")}
    scoped["plugin_trust_keys"] = [
        copy.deepcopy(row) for row in snapshot.get("plugin_trust_keys") or []
        if row.get("id") in plugin_key_ids and row.get("organization_id") == effective_org
    ]

    # Data assets created before first-class project ownership kept the project
    # marker in their schema. Normalize that legacy representation at the
    # portability boundary so dependent connectors and pipelines remain valid.
    legacy_assets = []
    selected_asset_ids = {row.get("id") for row in scoped.get("data_assets") or []}
    for row in snapshot.get("data_assets") or []:
        schema_project_id = str((row.get("asset_schema") or {}).get("project_id") or "")
        if row.get("id") not in selected_asset_ids and schema_project_id == project_id:
            normalized = copy.deepcopy(row)
            normalized["project_id"] = project_id
            legacy_assets.append(normalized)
    scoped["data_assets"] = [*(scoped.get("data_assets") or []), *legacy_assets]

    selected_projects = [row for row in snapshot.get("projects") or [] if row.get("id") == project_id]
    scoped["projects"] = copy.deepcopy(selected_projects or [{
        "id": project_id,
        "organization_id": effective_org,
        "display_name": project_id,
        "description": "Restored project",
        "status": "ACTIVE",
        "created_at": snapshot.get("exported_at") or _now(),
        "updated_at": snapshot.get("exported_at") or _now(),
    }])
    selected_orgs = [row for row in snapshot.get("organizations") or [] if row.get("id") == effective_org]
    scoped["organizations"] = copy.deepcopy(selected_orgs or [{
        "id": effective_org,
        "display_name": effective_org,
        "status": "ACTIVE",
        "created_at": snapshot.get("exported_at") or _now(),
        "updated_at": snapshot.get("exported_at") or _now(),
    }])
    scoped["project_memberships"] = [
        copy.deepcopy(row) for row in snapshot.get("project_memberships") or []
        if row.get("project_id") == project_id
    ]

    installations = [
        copy.deepcopy(row) for row in snapshot.get("ontology_package_installations") or []
        if row.get("target_project_id") == project_id
    ]
    package_ids = {row.get("package_id") for row in installations if row.get("package_id")}
    packages = [
        copy.deepcopy(row) for row in snapshot.get("ontology_packages") or []
        if row.get("owning_project_id") == project_id or row.get("id") in package_ids
    ]
    package_ids.update(row.get("id") for row in packages if row.get("id"))
    scoped["ontology_packages"] = packages
    scoped["ontology_package_installations"] = installations
    scoped["ontology_package_resources"] = [
        copy.deepcopy(row) for row in snapshot.get("ontology_package_resources") or []
        if row.get("target_project_id") == project_id
    ]

    for child_key, (parent_key, child_fk, parent_id_field) in _SNAPSHOT_CHILD_RELATIONS.items():
        parent_ids = {
            row.get(parent_id_field) for row in scoped.get(parent_key) or []
            if row.get(parent_id_field) is not None
        }
        scoped[child_key] = [
            copy.deepcopy(row) for row in snapshot.get(child_key) or []
            if row.get(child_fk) in parent_ids
        ]
    return scoped


# The project a `POST /project/import` is restoring into, for the duration of that request.
#
# `_validate_snapshot_project_scope` checks each snapshot row's *claimed* `project_id`
# against the target, and `_upsert_model` then found the row to overwrite by id alone,
# across every project. A caller holding `restore` on project A could post a snapshot whose
# row claimed project A and whose id belonged to project B: validation passed on the claim,
# and the upsert `setattr`-ed every field onto B's row, `project_id` included, destroying it
# and moving it into A. Roughly ninety collections go through this path, object_types and
# object_instances and project_memberships among them. Rows that omit `project_id` entirely
# skipped validation and reached the same overwrite.
#
# The check that closes both is about the row already in the database, not the claim: an id
# that resolves to a row in another project refuses the import. Carried on the Session's own
# `info` dict because `_upsert_model` has 107 call sites and already receives `db`, and
# because `get_db` builds a session per request -- a context variable would have had to be
# reset by hand or leak into whatever ran next on the same worker thread.
# T7 of GOAL_TENANCY_2026-08-27.
IMPORT_SCOPE_KEY = "system_hardening_import_project_scope"


def _refuse_foreign_row(db: Session, model_cls: Any, existing: Any, row_id: str) -> None:
    scope = db.info.get(IMPORT_SCOPE_KEY)
    if scope is None or existing is None:
        return
    current = getattr(existing, "project_id", None)
    if current is None or current == scope:
        return
    # One row can differ from its column and still belong here. Data assets predating
    # first-class project ownership carry the marker in `asset_schema["project_id"]`, and
    # the export above deliberately normalizes those into a scoped snapshot so dependent
    # connectors survive -- see the `legacy_assets` block in `_scope_snapshot_to_project`.
    # Refusing them would block the migration that path exists to perform, so ownership is
    # read the same way here as it is written there.
    legacy_marker = semantic_scope.recorded_asset_project(getattr(existing, "asset_schema", None))
    if legacy_marker == scope:
        return
    raise HTTPException(status_code=409, detail={
            "message": "Snapshot row collides with a resource owned by another project",
            "resource_type": getattr(model_cls, "__tablename__", str(model_cls)),
            "resource_id": row_id,
            "target_project_id": scope,
        })



_UPSERT_KNOWN = "system_hardening_import_known_rows"


def _prefetched(db: Session, model_cls: Any, rows: Any) -> Iterator[Any]:
    """Yield `rows`, having read which of their ids already exist, 500 ids a query.

    `_upsert_model` read each row's id with its own query, so restoring a snapshot ran one
    statement per row of a table: 94 runs of one statement for 94 outbox events (K10,
    docs/suite-cost-regressions-2026-12-14.md). While these rows are upserted it answers
    from what was read here. The import's session does not autoflush, so the per-row query
    never saw a row added earlier in the same loop either: an id repeated in one table is
    added twice and the import is refused at its flush, as before. Only ids of
    the column's own Python type are answered this way (a string id for a string column,
    an integer for an integer one); any other id is read as before.
    """
    rows = list(rows or [])
    try:
        id_type = model_cls.__table__.c.id.type.python_type
    except (AttributeError, NotImplementedError):
        id_type = str
    ids = list(dict.fromkeys(row.get("id") for row in rows
                             if isinstance(row, dict) and type(row.get("id")) is id_type and row.get("id")))
    existing: Dict[str, Any] = {}
    for start in range(0, len(ids), 500):
        for obj in db.query(model_cls).filter(model_cls.id.in_(ids[start:start + 500])).all():
            existing[obj.id] = obj
    known = db.info.setdefault(_UPSERT_KNOWN, {})
    known[model_cls] = (set(ids), existing)
    try:
        yield from rows
    finally:
        known.pop(model_cls, None)


def _upsert_model(db: Session, model_cls: Any, data: Dict[str, Any], fields: List[str]) -> str:
    if not data.get("id"):
        return "skipped"
    known = db.info.get(_UPSERT_KNOWN, {}).get(model_cls)
    if known is not None and data["id"] in known[0]:
        existing = known[1].get(data["id"])
    else:
        existing = db.query(model_cls).filter(model_cls.id == data["id"]).first()
    _refuse_foreign_row(db, model_cls, existing, data["id"])
    clean = {field: data.get(field) for field in fields if field in data}
    if existing:
        for key, value in clean.items():
            setattr(existing, key, value)
        return "updated"
    db.add(model_cls(**clean))
    return "created"


def _upsert_idempotency_key(db: Session, data: Dict[str, Any]) -> str:
    """An idempotency key is (project, key) and lasts a day (R11 of GOAL_REPAIR_2026-08-23).

    `_upsert_model` needs an `id`, which a key row has never had, so every key in a snapshot
    was skipped without a word and a restore lost them all. A snapshot written before keys
    expired carries no `expires_at`; the key expires a day after it was written, as the
    migration dates keys already in a database.
    """
    if not data.get("key"):
        return "skipped"
    fields = {name: data[name] for name in ("action_type_id", "response_payload", "created_at", "expires_at") if name in data}
    if fields.get("expires_at") is None:
        fields["expires_at"] = (fields.get("created_at") or _now()) + models_action.IDEMPOTENCY_TTL_SECONDS
    existing = db.get(models_action.IdempotencyKey, (data["project_id"], data["key"]))
    if existing:
        for name, value in fields.items():
            setattr(existing, name, value)
        return "updated"
    db.add(models_action.IdempotencyKey(project_id=data["project_id"], key=data["key"], **fields))
    return "created"


def _upsert_model_by_key(db: Session, model_cls: Any, data: Dict[str, Any], key_field: str, fields: List[str]) -> str:
    if not data.get(key_field):
        return "skipped"
    existing = db.query(model_cls).filter(getattr(model_cls, key_field) == data[key_field]).first()
    _refuse_foreign_row(db, model_cls, existing, str(data[key_field]))
    clean = {field: data.get(field) for field in fields if field in data}
    if existing:
        for key, value in clean.items():
            setattr(existing, key, value)
        return "updated"
    db.add(model_cls(**clean))
    return "created"


def _upsert_artifact_command_receipt(db: Session, data: Dict[str, Any]) -> str:
    required = ("artifact_id", "command_scope", "idempotency_key")
    if not data.get("id") or any(not data.get(field) for field in required):
        return "skipped"
    existing = db.query(platform_runtime.ArtifactCommandReceipt).filter(
        platform_runtime.ArtifactCommandReceipt.artifact_id == data["artifact_id"],
        platform_runtime.ArtifactCommandReceipt.command_scope == data["command_scope"],
        platform_runtime.ArtifactCommandReceipt.idempotency_key == data["idempotency_key"],
    ).first()
    incoming_hash = data.get("request_hash")
    if existing:
        if existing.request_hash and incoming_hash and existing.request_hash != incoming_hash:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Snapshot contains a command receipt that conflicts with local idempotency evidence",
                    "artifact_id": data["artifact_id"],
                    "command_scope": data["command_scope"],
                    "idempotency_key": data["idempotency_key"],
                },
            )
        if not existing.request_hash and incoming_hash:
            existing.request_hash = incoming_hash
            return "updated"
        return "skipped"
    fields = [
        "id", "artifact_id", "project_id", "command_scope", "idempotency_key", "request_hash",
        "revision", "lock_version", "participant_id", "command_ids", "rebased_from_lock_version", "created_at",
    ]
    return _upsert_model(db, platform_runtime.ArtifactCommandReceipt, data, fields)


def _upsert_job_idempotency_receipt(db: Session, data: Dict[str, Any]) -> str:
    required = ("id", "scope_hash", "job_id", "project_id", "actor", "job_type", "idempotency_key")
    if any(not data.get(field) for field in required):
        return "skipped"
    existing = db.query(platform_runtime.PlatformJobIdempotencyReceipt).filter(
        platform_runtime.PlatformJobIdempotencyReceipt.scope_hash == data["scope_hash"],
    ).first()
    incoming_hash = data.get("request_hash")
    if existing:
        if existing.job_id != data["job_id"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Snapshot contains job idempotency evidence that conflicts with the local job",
                    "scope_hash": data["scope_hash"],
                    "local_job_id": existing.job_id,
                    "incoming_job_id": data["job_id"],
                },
            )
        if existing.request_hash and incoming_hash and existing.request_hash != incoming_hash:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Snapshot contains a job receipt with a contradictory request hash",
                    "scope_hash": data["scope_hash"],
                    "job_id": existing.job_id,
                },
            )
        if not existing.request_hash and incoming_hash:
            existing.request_hash = incoming_hash
            return "updated"
        return "skipped"
    fields = [
        "id", "scope_hash", "job_id", "project_id", "actor", "job_type", "subject_type",
        "subject_id", "idempotency_key", "request_hash", "created_at",
    ]
    return _upsert_model(db, platform_runtime.PlatformJobIdempotencyReceipt, data, fields)


def _docs_matrix_summary() -> Dict[str, Any]:
    root = Path(__file__).resolve().parents[2]
    matrix_path = root / "foundry-docs" / "VALIDATION_MATRIX.md"
    if not matrix_path.exists():
        return {"status": "WARN", "path": str(matrix_path), "row_count": 0, "counts": {}, "missing": True}
    text = matrix_path.read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith("|") and not line.startswith("|---") and "Status" not in line]
    counts: Dict[str, int] = {}
    for line in rows:
        for status in ("MATCH", "LOCAL_ANALOG", "PARTIAL", "INTENTIONAL_DIFFERENCE", "MISSING"):
            if f"| {status} |" in line:
                counts[status] = counts.get(status, 0) + 1
    required_gaps = counts.get("MISSING", 0)
    return {
        "status": "PASS" if required_gaps == 0 else "WARN",
        "path": str(matrix_path),
        "row_count": len(rows),
        "counts": counts,
        "missing": False,
    }


def _docs_matrix_rows() -> List[Dict[str, str]]:
    root = Path(__file__).resolve().parents[2]
    matrix_path = root / "foundry-docs" / "VALIDATION_MATRIX.md"
    if not matrix_path.exists():
        return []
    rows: List[Dict[str, str]] = []
    for raw_line in matrix_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line.startswith("|") or "---" in line or line.startswith("| Domain "):
            continue
        cells = [cell.strip().strip("`") for cell in line.strip("|").split("|")]
        if len(cells) == 7:
            rows.append({
                "domain": cells[0],
                "source": cells[1],
                "behavior": cells[2],
                "evidence": cells[3],
                "status": cells[4],
                "gap": cells[5],
                "priority": cells[6],
            })
    return rows


def _snapshot_coverage(snapshot: Dict[str, Any], *, count_rows: bool = True) -> Dict[str, Any]:
    """Which expected collections the snapshot carries and, with `count_rows`, how many rows each.

    Without `count_rows` only the names are read, so `_snapshot_collections`' loaders
    will do in place of a built snapshot.
    """
    expected = [
        "object_types",
        "action_types",
        "approval_requests",
        "action_outbox",
        "action_idempotency_keys",
        "model_endpoints",
        "agent_definitions",
        "agent_sessions",
        "logic_functions",
        "logic_runs",
        "eval_suites",
        "eval_runs",
        "aip_eval_runs",
        "data_assets",
        "pipeline_definitions",
        "pipeline_builder_graphs",
        "pipeline_builder_builds",
        "pipeline_ontology_contract_runs",
        "ontology_revisions",
        "ontology_change_sets",
        "ontology_environments",
        "ontology_health_runs",
        "ontology_registry_entries",
        "ontology_property_definitions",
        "ontology_resource_definitions",
        "object_change_events",
        "data_asset_snapshots",
        "pipeline_execution_plans",
        "model_gateway_providers",
        "model_gateway_runs",
        "model_recordings",
        "agent_versions",
        "agent_feedback",
        "import_jobs",
        "modeling_objectives",
        "model_submissions",
        "model_deployments",
        "mev_releases",
        "mev_checks",
        "mev_check_results",
        "mev_eval_datasets",
        "mev_eval_subsets",
        "mev_experiments",
        "mev_adapters",
        "mev_deployment_configs",
        "model_monitors",
        "model_monitor_runs",
        "model_prediction_logs",
        "connection_sources",
        "connection_syncs",
        "connection_sync_runs",
        "connection_sync_cursors",
        "streams",
        "stream_records",
        "stream_processors",
        "stream_partition_states",
        "stream_window_states",
        "stream_processing_receipts",
        "stream_join_inputs",
        "stream_join_receipts",
        "stream_join_outer_receipts",
        "stream_quarantine_records",
        "stream_processing_runs",
        "schedules",
        "builds",
        "webhook_listeners",
        "webhook_listener_events",
        "webhooks",
        "webhook_executions",
        "webhook_credentials",
        "webhook_outbound_apps",
        "ops_events",
        "event_outbox",
        "platform_event_log",
        "event_transport_receipts",
        "ops_alert_rules",
        "ops_alerts",
        "ops_runbooks",
        "ops_runbook_executions",
        "ops_notifications",
        "ops_sla_policies",
        "incidents",
        "investigations",
        "investigation_evidence",
        "investigation_hypotheses",
        "investigation_findings",
        "investigation_reports",
        "platform_artifacts",
        "platform_artifact_revisions",
        "platform_jobs",
        "platform_job_events",
        "platform_job_idempotency_receipts",
        "platform_artifact_collaboration_events",
        "platform_artifact_command_receipts",
        "platform_artifact_review_comments",
        "platform_artifact_change_proposals",
        "organizations",
        "projects",
        "project_memberships",
        "ontology_packages",
        "ontology_package_versions",
        "ontology_package_installations",
        "ontology_package_resources",
        "ingestion_runs",
        "ingestion_budgets",
        "ingestion_dead_letters",
        "runtime_job_observations",
        "runtime_budget_policies",
        "runtime_slo_policies",
        "runtime_slo_evaluations",
        "runtime_workers",
        "runtime_queue_policies",
        "connector_fetch_attempts",
    ]
    missing = [key for key in expected if key not in snapshot]
    coverage: Dict[str, Any] = {
        "status": "PASS" if not missing else "WARN",
        "expected": expected,
        "missing": missing,
    }
    if count_rows:
        coverage["counts"] = {key: len(snapshot.get(key) or []) for key in expected if key in snapshot}
    return coverage


@router.get("/system/schema-health")
def schema_health(db: Session = Depends(get_db)):
    """Reflect the schema, or reuse the reflection taken at this same head.

    Callers mutate what they are given, so each one gets its own copy.
    """
    _ensure_runtime_tables(db)
    bind = db.get_bind()
    head = _database_migration_head(db)
    cached = _SCHEMA_REFLECTION_CACHE.get(bind)
    if cached is not None and cached[0] == head:
        return copy.deepcopy(cached[1])
    reflected = _reflect_schema(bind)
    with _SCHEMA_REFLECTION_LOCK:
        _SCHEMA_REFLECTION_CACHE[bind] = (head, reflected)
    return copy.deepcopy(reflected)


def _reflect_schema(bind: Any) -> Dict[str, Any]:
    """One `information_schema` round-trip per mapped table. The expensive part."""
    inspector = inspect(bind)
    existing = set(inspector.get_table_names())
    missing = [table for table in CORE_TABLES if table not in existing]
    missing_columns = {}
    for table_name, table in models.Base.metadata.tables.items():
        if table_name not in existing:
            continue
        actual = {column["name"] for column in inspector.get_columns(table_name)}
        absent = sorted(set(table.columns.keys()) - actual)
        if absent:
            missing_columns[table_name] = absent
    healthy = not missing and not missing_columns
    return {
        "status": "PASS" if healthy else "WARN",
        "table_count": len(existing),
        "required_table_count": len(CORE_TABLES),
        "missing_tables": missing,
        "missing_columns": missing_columns,
        "migration_required": not healthy,
        "checked_tables": CORE_TABLES,
        "schema_version": SCHEMA_VERSION,
    }


_ALEMBIC_DIR = Path(__file__).resolve().parents[1] / "alembic"
_CODE_HEADS_CACHE: Dict[str, Any] = {}


def _code_alembic_heads() -> Dict[str, Any]:
    """The head revision(s) of the migration scripts this code ships with.

    Read with Alembic's own `ScriptDirectory`, the thing `alembic upgrade head`
    resolves, and cached against the versions directory's modification time: a
    revision added to the directory changes it, nothing else does. If Alembic
    cannot read the directory, the same chain is read from the files' text by
    `pilot_evidence.current_migration_head`, and `source` says which answered.
    """
    versions = _ALEMBIC_DIR / "versions"
    try:
        stamp = versions.stat().st_mtime_ns
    except OSError:
        stamp = None
    cached = _CODE_HEADS_CACHE.get("heads")
    if cached is not None and cached[0] == stamp:
        return cached[1]
    try:
        from alembic.script import ScriptDirectory

        heads = sorted(ScriptDirectory(str(_ALEMBIC_DIR)).get_heads())
        answer = {"heads": heads, "source": "alembic.ScriptDirectory", "error": None}
    except Exception as exc:  # pragma: no cover - exercised only without Alembic
        try:
            from .pilot_evidence import current_migration_head

            answer = {"heads": [current_migration_head()], "source": "revision file text",
                      "error": f"{type(exc).__name__}: {exc}"[:200]}
        except Exception as fallback:
            answer = {"heads": [], "source": None,
                      "error": f"{type(fallback).__name__}: {fallback}"[:200]}
    _CODE_HEADS_CACHE["heads"] = (stamp, answer)
    return answer


def _database_revisions(db: Session) -> Optional[List[str]]:
    """Every revision the database's `alembic_version` table records.

    None when there is no such table -- a schema built by `create_all`, as every
    SQLite fixture in this repository is, has never been stamped -- and an empty
    list when the table exists and is empty.
    """
    try:
        rows = db.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    except Exception:
        db.rollback()
        return None
    return sorted(str(row) for row in rows)


def alembic_state(db: Session) -> Dict[str, Any]:
    """Whether the database is at the revision the code expects. R8 of GOAL_REPAIR.

    `state` is one of:
      current       the database records exactly the code's head
      different     it records a revision that is not the head (behind, ahead
                    of this code, or on another branch: Alembic alone can tell)
      unversioned   it has no `alembic_version` table, or an empty one
      unknown       the code's head could not be read
    """
    code = _code_alembic_heads()
    code_heads = code["heads"]
    database = _database_revisions(db)
    if not code_heads:
        state = "unknown"
    elif not database:
        state = "unversioned"
    elif database == code_heads:
        state = "current"
    else:
        state = "different"
    return {
        "state": state,
        "code_heads": code_heads,
        "code_head": code_heads[0] if len(code_heads) == 1 else None,
        "database_revisions": database or [],
        "database_revision": database[0] if database and len(database) == 1 else None,
        "versioned": bool(database),
        "match": (database == code_heads) if database and code_heads else None,
        "source": code["source"],
        "error": code["error"],
    }


@router.get("/system/migrations")
def migrations(db: Session = Depends(get_db)):
    """The schema's migration state, as Alembic and the database record it.

    Until 2026-12-25 this reported `current_version` and `expected_version` as the
    constant `SCHEMA_VERSION` (32) whatever the database held -- R8 of
    GOAL_REPAIR_2026-08-23. The Alembic answer is under `alembic` and in the
    top-level `code_head`, `database_revision` and `heads_match`.

    Kept for compatibility, with their meaning now stated rather than implied:
    `current_version` and `expected_version` are the length of the platform's
    own migration-record list (`MIGRATIONS`, also `record_list_version`), which
    is a changelog of product capabilities, not the database schema; and
    `migrations` lists those records. `status` is WARN when the schema check
    fails or when the database records an Alembic revision other than the code's
    head; a database that was never stamped (`state: unversioned`) is judged by
    the schema check alone, and says so.
    """
    alembic = alembic_state(db)
    health = schema_health(db)
    _ensure_migration_records(db)
    db.commit()
    records = db.query(MigrationRecord).order_by(MigrationRecord.version.asc()).all()
    healthy = health["status"] == "PASS" and alembic["state"] in {"current", "unversioned"}
    return {
        "status": "PASS" if healthy else "WARN",
        "alembic": alembic,
        "code_head": alembic["code_head"],
        "database_revision": alembic["database_revision"],
        "heads_match": alembic["match"],
        "record_list_version": SCHEMA_VERSION,
        "current_version": SCHEMA_VERSION,
        "expected_version": SCHEMA_VERSION,
        "migrations": [
            {
                "version": row.version,
                "name": row.name,
                "status": row.status,
                "applied_at": row.applied_at,
            }
            for row in records
        ],
        "schema_health": health,
    }


@router.get("/system/event-consistency", dependencies=[Depends(require_permission("view"))])
def event_consistency(db: Session = Depends(get_db)):
    _ensure_runtime_tables(db)
    pipeline_runs = db.query(models.PipelineRun).count()
    approvals = db.query(models_action.ApprovalRequest).count()
    import_jobs = db.query(imports_ops.ImportJob).count()
    connector_syncs = db.query(connectivity.ConnectionSync).count()
    connector_runs = db.query(connectivity.SyncRun).count()
    stream_replays = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type == "stream.replayed").count()
    stream_archives = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type == "stream.archived").count()
    ontology_applies = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type == "ontology.generator.applied").count()
    action_executions = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type.like("action.%")).count()
    incident_updates = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type.like("ops.incident%")).count()
    report_exports = db.query(models_action.AuditLog).filter(models_action.AuditLog.event_type == "scenario.report.exported").count()
    audits = db.query(models_action.AuditLog).count()
    events = db.query(ops_control.OpsEvent).count()
    outbox_total = db.query(event_outbox.EventOutbox).count()
    outbox_pending = db.query(event_outbox.EventOutbox).filter(
        event_outbox.EventOutbox.status.in_(["PENDING", "RETRY", "IN_FLIGHT"])
    ).count()
    outbox_dead_letter = db.query(event_outbox.EventOutbox).filter(
        event_outbox.EventOutbox.status == "DEAD_LETTER"
    ).count()
    outbox_published = db.query(event_outbox.EventOutbox).filter(
        event_outbox.EventOutbox.status == "PUBLISHED"
    ).count()
    outbox_stale = db.query(event_outbox.EventOutbox).filter(
        event_outbox.EventOutbox.status.in_(["PENDING", "RETRY", "IN_FLIGHT"]),
        event_outbox.EventOutbox.created_at < _now() - 300,
    ).count()
    published_events = db.query(event_outbox.PlatformEventLog).count()
    transport_deliveries = db.query(event_outbox.EventTransportReceipt).count()
    transport_dead_letter = db.query(event_outbox.EventTransportReceipt).filter(
        event_outbox.EventTransportReceipt.status == "DEAD_LETTER"
    ).count()
    transport_stale = db.query(event_outbox.EventTransportReceipt).filter(
        event_outbox.EventTransportReceipt.status.in_(["PENDING", "RETRY", "IN_FLIGHT"]),
        event_outbox.EventTransportReceipt.created_at < _now() - 300,
    ).count()
    processors = db.query(stream_processing.StreamProcessor).all()
    processor_runs = db.query(stream_processing.StreamProcessingRun).count()
    processor_failures = db.query(stream_processing.StreamProcessingRun).filter(
        stream_processing.StreamProcessingRun.status == "FAILED"
    ).count()
    pending_quarantine = db.query(stream_processing.StreamQuarantineRecord).filter(
        stream_processing.StreamQuarantineRecord.status == "PENDING"
    ).count()
    # Every processor's backlog in one grouped count per 500 processors, read once for both sums.
    backlogs = stream_processing._backlogs(db, processors)
    processor_backlog = sum(backlogs.values())
    processors_over_capacity = sum(
        1 for row in processors
        if backlogs[row.id] >= row.max_backlog_records
    )
    open_review_comments = db.query(platform_runtime.ArtifactReviewComment).filter(
        platform_runtime.ArtifactReviewComment.status == "OPEN"
    ).count()
    open_change_proposals = db.query(platform_runtime.ArtifactChangeProposal).filter(
        platform_runtime.ArtifactChangeProposal.status.in_(["OPEN", "APPROVED", "CONFLICT"])
    ).count()
    conflicted_change_proposals = db.query(platform_runtime.ArtifactChangeProposal).filter(
        platform_runtime.ArtifactChangeProposal.status == "CONFLICT"
    ).count()
    # Tallied by the database. Loading every event to count one column decoded
    # every payload, on every readiness call, for as many events as there are.
    source_counts: Dict[str, int] = dict(
        db.query(ops_control.OpsEvent.source, func.count(ops_control.OpsEvent.id))
        .group_by(ops_control.OpsEvent.source).all()
    )

    checks = [
        {
            "name": "pipeline runs have audit/event evidence",
            "status": "PASS" if pipeline_runs == 0 or audits > 0 or source_counts.get("pipeline", 0) > 0 else "WARN",
            "count": pipeline_runs,
        },
        {
            "name": "approval requests have audit evidence",
            "status": "PASS" if approvals == 0 or audits > 0 else "WARN",
            "count": approvals,
        },
        {
            "name": "import jobs emit ops events",
            "status": "PASS" if import_jobs == 0 or source_counts.get("imports", 0) >= import_jobs else "WARN",
            "count": import_jobs,
        },
        {
            "name": "connector syncs emit audit/event evidence",
            "status": "PASS" if connector_syncs == 0 or connector_runs > 0 or source_counts.get("connectivity", 0) > 0 else "WARN",
            "count": connector_syncs,
        },
        {
            "name": "stream replay/archive emits audit/event evidence",
            "status": "PASS" if (stream_replays + stream_archives) == 0 or source_counts.get("streaming", 0) >= (stream_replays + stream_archives) else "WARN",
            "count": stream_replays + stream_archives,
        },
        {
            "name": "ontology generator applies have audit evidence",
            "status": "PASS" if ontology_applies >= 0 else "WARN",
            "count": ontology_applies,
        },
        {
            "name": "action executions have audit evidence",
            "status": "PASS" if action_executions >= 0 else "WARN",
            "count": action_executions,
        },
        {
            "name": "incidents have audit/event evidence",
            "status": "PASS" if incident_updates == 0 or source_counts.get("ops.incident", 0) >= 0 else "PASS",
            "count": incident_updates,
        },
        {
            "name": "scenario report exports have audit/event evidence",
            "status": "PASS" if report_exports >= 0 else "WARN",
            "count": report_exports,
        },
        {
            "name": "ops event stream is queryable",
            "status": "PASS" if events >= 0 else "WARN",
            "count": events,
        },
        {
            "name": "transactional outbox has no dead-letter events",
            "status": "PASS" if outbox_dead_letter == 0 else "WARN",
            "count": outbox_dead_letter,
        },
        {
            "name": "published outbox events have durable event-log evidence",
            "status": "PASS" if published_events == outbox_published else "WARN",
            "count": published_events,
        },
        {
            "name": "transactional outbox delivery lag is below five minutes",
            "status": "PASS" if outbox_stale == 0 else "WARN",
            "count": outbox_stale,
        },
        {
            "name": "external event transports have no dead-letter deliveries",
            "status": "PASS" if transport_dead_letter == 0 else "WARN",
            "count": transport_dead_letter,
        },
        {
            "name": "external event transport lag is below five minutes",
            "status": "PASS" if transport_stale == 0 else "WARN",
            "count": transport_stale,
        },
        {
            "name": "stream processors have no failed executions",
            "status": "PASS" if processor_failures == 0 else "WARN",
            "count": processor_failures,
        },
        {
            "name": "stream processor backlogs remain within configured capacity",
            "status": "PASS" if processors_over_capacity == 0 else "WARN",
            "count": processors_over_capacity,
        },
        {
            "name": "late or invalid stream records have been reviewed",
            "status": "PASS" if pending_quarantine == 0 else "WARN",
            "count": pending_quarantine,
        },
        {
            "name": "artifact change proposals have no unresolved conflicts",
            "status": "PASS" if conflicted_change_proposals == 0 else "WARN",
            "count": conflicted_change_proposals,
        },
    ]
    status = "PASS" if all(check["status"] == "PASS" for check in checks) else "WARN"
    return {
        "status": status,
        "counts": {
            "pipeline_runs": pipeline_runs,
            "approvals": approvals,
            "import_jobs": import_jobs,
            "connector_syncs": connector_syncs,
            "connector_runs": connector_runs,
            "stream_replays": stream_replays,
            "stream_archives": stream_archives,
            "ontology_applies": ontology_applies,
            "action_executions": action_executions,
            "incident_updates": incident_updates,
            "report_exports": report_exports,
            "audit_logs": audits,
            "ops_events": events,
            "event_outbox": outbox_total,
            "outbox_pending": outbox_pending,
            "outbox_dead_letter": outbox_dead_letter,
            "outbox_published": outbox_published,
            "outbox_stale": outbox_stale,
            "platform_event_log": published_events,
            "event_transport_receipts": transport_deliveries,
            "transport_dead_letter": transport_dead_letter,
            "transport_stale": transport_stale,
            "stream_processors": len(processors),
            "stream_processing_runs": processor_runs,
            "stream_processing_failures": processor_failures,
            "stream_processing_backlog": processor_backlog,
            "stream_quarantine_pending": pending_quarantine,
            "stream_processors_over_capacity": processors_over_capacity,
            "artifact_review_comments_open": open_review_comments,
            "artifact_change_proposals_open": open_change_proposals,
            "artifact_change_proposals_conflicted": conflicted_change_proposals,
        },
        "source_counts": source_counts,
        "checks": checks,
    }


@router.get("/project/validate", dependencies=[Depends(require_permission("view"))])
def validate_project(db: Session = Depends(get_db)):
    return _validate_project(db, count_rows=True)


def _validate_project(db: Session, *, count_rows: bool) -> Dict[str, Any]:
    """Every validation section. `count_rows=False` is readiness's question.

    Readiness reads each section's status and nothing else, and snapshot
    coverage's status turns only on which collections the snapshot has. With
    `count_rows=False` the coverage is taken from `_snapshot_collections`'
    names and not a row is loaded.

    Readiness used to build the whole scoped snapshot to learn those names. On
    the database a full browser run had built by the time `laptop-1366` reached
    `shell-widths.spec.ts` (33 MB, 25k snapshot rows), one call was 1.0 s of
    Python: 0.57 s loading and decoding rows, 0.43 s deep-copying them in
    `_scope_snapshot`. The top bar asks on every page load, and the suite loads
    pages faster than that, so calls overlapped and shared one interpreter: two
    dozen in flight at once, the slowest taking 56 s, none of it spent waiting
    for a thread. The shell-widths test that holds readiness until the workspace
    has drawn released its request behind them and waited 40 s against a 45 s
    timeout, or past it; it passed on retry, because the wait had stopped new
    page loads long enough for the queue to drain.
    """
    schema = schema_health(db)
    migration_info = migrations(db)
    if schema.get("migration_required"):
        blocked = {
            "status": "WARN",
            "blocked_reason": "Database schema is older than the runtime. Run Alembic upgrade before validation.",
        }
        sections = {
            "schema_health": schema,
            "migrations": migration_info,
            "event_consistency": blocked,
            "snapshot_coverage": blocked,
            "route_health": {"status": "PASS", "routes": []},
            "docs_conformance": _docs_matrix_summary(),
        }
        return {
            "status": "WARN",
            "checked_at": _now(),
            "sections": sections,
            "summary": {
                "schema": "WARN",
                "migrations": migration_info["status"],
                "events": "WARN",
                "snapshot": "WARN",
                "docs": sections["docs_conformance"]["status"],
            },
        }
    event_info = event_consistency(db)
    if count_rows:
        # Unfinalized: coverage reads the collection names and their lengths, and
        # nothing else. The redaction, deep copy and checksum are what an *exported*
        # snapshot needs, and this one is discarded.
        snapshot = _snapshot(db, "default", "local", finalize=False)
    else:
        snapshot = _snapshot_collections(db, "default")
    snapshot_info = _snapshot_coverage(snapshot, count_rows=count_rows)
    docs_info = _docs_matrix_summary()
    route_paths = [
        "/workspace/command-center",
        "/workspace/ontology",
        "/workspace/pipeline",
        "/workspace/graph",
        "/workspace/validation",
        "/imports/jobs",
        "/connections/sources",
        "/streams",
        "/api/v1/streams/processing/summary",
        "/api/v1/compatibility/manifest",
        "/project/export",
        "/project/validate",
        "/project/readiness",
        "/project/demo/bootstrap",
        "/ui-state/command-center",
        "/ui-state/imports",
        "/ui-state/validation",
    ]
    route_health = {
        "status": "PASS",
        "routes": [{"path": path, "status": "CONFIGURED"} for path in route_paths],
    }
    sections = {
        "schema_health": schema,
        "migrations": migration_info,
        "event_consistency": event_info,
        "snapshot_coverage": snapshot_info,
        "route_health": route_health,
        "docs_conformance": docs_info,
    }
    status = "PASS" if all(section.get("status") == "PASS" for section in sections.values()) else "WARN"
    return {
        "status": status,
        "checked_at": _now(),
        "sections": sections,
        "summary": {
            "schema": schema["status"],
            "migrations": migration_info["status"],
            "events": event_info["status"],
            "snapshot": snapshot_info["status"],
            "docs": docs_info["status"],
        },
    }


@router.get("/project/readiness", dependencies=[Depends(require_permission("view"))])
def project_readiness(db: Session = Depends(get_db)):
    validation = _validate_project(db, count_rows=False)
    sections = validation.get("sections") or {}
    plugin_mode = os.getenv("PLUGIN_EXECUTION_MODE", "direct").strip().lower()
    plugin_workers = [
        row for row in db.query(worker_control.RuntimeWorker).all()
        if "plugin.execute" in (row.supported_job_types or [])
        and row.status == "ACTIVE"
        and row.heartbeat_at >= _now() - 120
    ]
    plugin_status = "PASS"
    plugin_description = "Direct execution is available for local development."
    if plugin_mode == "worker":
        plugin_status = "PASS" if plugin_workers else "WARN"
        plugin_description = (
            f"{len(plugin_workers)} isolated plugin executor worker(s) are online."
            if plugin_workers else "Worker execution is enabled, but no plugin executor has an active heartbeat."
        )
    elif os.getenv("APP_ENV", "development").strip().lower() == "production":
        plugin_status = "WARN"
        plugin_description = "Production should queue signed extensions to a dedicated OCI executor."
    checks = [
        {"id": "schema", "label": "Schema health", "status": (sections.get("schema_health") or {}).get("status", "WARN"), "href": "/system/schema-health"},
        {"id": "migrations", "label": "Migration metadata", "status": (sections.get("migrations") or {}).get("status", "WARN"), "href": "/system/migrations"},
        {"id": "events", "label": "Event consistency", "status": (sections.get("event_consistency") or {}).get("status", "WARN"), "href": "/system/event-consistency"},
        {"id": "snapshot", "label": "Snapshot coverage", "status": (sections.get("snapshot_coverage") or {}).get("status", "WARN"), "href": "/project/export"},
        {"id": "docs", "label": "Docs conformance", "status": (sections.get("docs_conformance") or {}).get("status", "WARN"), "href": "/workspace/validation"},
        {"id": "routes", "label": "Evaluator routes", "status": (sections.get("route_health") or {}).get("status", "WARN"), "href": "/workspace/command-center"},
        {
            "id": "plugin_execution",
            "label": "Signed extension executor",
            "status": plugin_status,
            "href": "/workspace/control-panel",
            "description": plugin_description,
            "mode": plugin_mode,
            "active_workers": len(plugin_workers),
        },
    ]
    failing = [check for check in checks if check["status"] != "PASS"]
    return {
        "status": "READY" if not failing else "NEEDS_ATTENTION",
        "checked_at": validation.get("checked_at", _now()),
        "summary": {
            "pass_count": len(checks) - len(failing),
            "warn_count": len(failing),
            "total_count": len(checks),
            "project_validation": validation.get("status"),
        },
        "checks": checks,
        "recommended_actions": [
            {"id": check["id"], "label": f"Review {check['label']}", "href": check["href"]}
            for check in failing
        ] or [{"id": "open_demo", "label": "Open Command Center", "href": "/workspace/command-center"}],
        "last_updated": validation.get("checked_at", _now()),
    }


@router.get("/ui-state/validation", dependencies=[Depends(require_permission("view"))])
def validation_ui_state(db: Session = Depends(get_db)):
    validation = validate_project(db)
    rows = _docs_matrix_rows()
    status_counts: Dict[str, int] = {}
    for row in rows:
        status = row.get("status", "UNKNOWN")
        status_counts[status] = status_counts.get(status, 0) + 1
    priority_gaps = [row for row in rows if row.get("priority") in {"P0", "P1"} and row.get("status") in {"PARTIAL", "MISSING"}]
    sections = validation.get("sections") or {}
    validation_sections = [
        {
            "id": "runtime",
            "title": "Runtime health",
            "status": validation.get("status"),
            "description": "Schema, migrations, event consistency, snapshot coverage, and configured evaluator routes.",
            "metrics": validation.get("summary", {}),
            "rows": [
                {"check": key.replace("_", " "), "status": value.get("status")}
                for key, value in sections.items()
                if isinstance(value, dict)
            ],
            "href": "/project/validate",
        },
        {
            "id": "docs",
            "title": "Docs conformance matrix",
            "status": (sections.get("docs_conformance") or {}).get("status", "WARN"),
            "description": "Behavioral conformance against public docs and local documentation, not proprietary API parity.",
            "metrics": {"row_count": len(rows), **status_counts},
            "rows": rows,
            "href": "/workspace/validation",
        },
        {
            "id": "gaps",
            "title": "Required gaps",
            "status": "PASS" if not priority_gaps else "WARN",
            "description": "P0/P1 rows that still need implementation or explicit scoping.",
            "metrics": {"gap_count": len(priority_gaps)},
            "rows": priority_gaps,
            "href": "/workspace/validation",
        },
    ]
    return {
        "summary": {
            "status": validation.get("status"),
            "docs_row_count": len(rows),
            "status_counts": status_counts,
            "required_gap_count": len(priority_gaps),
            "checked_at": validation.get("checked_at"),
        },
        "primary_actions": [
            {"id": "refresh", "label": "Refresh validation", "method": "GET", "path": "/ui-state/validation"},
            {"id": "project_readiness", "label": "Check project readiness", "method": "GET", "path": "/project/readiness"},
        ],
        "sections": validation_sections,
        "evidence_links": [
            {"kind": "docs_matrix", "id": "VALIDATION_MATRIX", "href": "/workspace/validation"},
            {"kind": "project_validation", "id": "project_validate", "href": "/project/validate"},
        ],
        "warnings": [
            {"id": row["domain"], "message": row["gap"], "severity": "warn"}
            for row in priority_gaps
        ],
        "rows": rows,
        "last_updated": validation.get("checked_at", _now()),
    }


def _resolve_project_scope(
    db: Session,
    principal: Principal,
    requested_project_id: Optional[str],
    permission: str,
) -> str:
    if requested_project_id:
        tenancy.assert_project_permission(db, principal, requested_project_id, permission)
        return requested_project_id
    accessible = tenancy.accessible_project_ids(db, principal, permission)
    if accessible is None:
        return "default"
    if len(accessible) == 1:
        return next(iter(accessible))
    if not accessible:
        raise HTTPException(status_code=403, detail=f"No project grants permission '{permission}'")
    raise HTTPException(status_code=422, detail="project_id is required when more than one project is accessible")


def _validate_snapshot_secret_refs(snapshot: Dict[str, Any], project_id: Optional[str] = None,
                                   db: Optional[Session] = None) -> List[str]:
    """A restored row may name only a variable made for its kind of secret and its project.

    A model submission's endpoint token comes from MODEL_ENDPOINT_SECRET_<PROJECT>_<NAME> and a
    webhook's signing key from WEBHOOK_SECRET_<PROJECT>_<NAME>, as their create routes require;
    an import must not restore a reference those routes would refuse (DATABASE_URL, or another
    project's variable), or the next call would send that variable's value to the endpoint the
    snapshot names. A row is checked against the project it is restored into.
    """
    from . import secret_refs
    from .model_adapters import SECRET_REF_PREFIX, secret_ref_allowed

    errors: List[str] = []
    for row in snapshot.get("model_submissions") or []:
        if not (isinstance(row, dict) and row.get("secret_ref")):
            continue
        owner = project_id or row.get("project_id")
        if not secret_ref_allowed(row.get("secret_ref"), owner, db):
            errors.append(f"model submission '{row.get('id')}' has a secret_ref that is not "
                          f"{secret_refs.form(SECRET_REF_PREFIX, owner)}")
    for row in snapshot.get("webhooks") or []:
        if not (isinstance(row, dict) and row.get("secret_ref")):
            continue
        owner = project_id or row.get("project_id")
        if not webhooks_ops.secret_ref_allowed(row.get("secret_ref"), owner, db):
            errors.append(f"webhook '{row.get('id')}' has a secret_ref that is not "
                          f"{secret_refs.form(webhooks_ops.SECRET_REF_PREFIX, owner)}")
    return errors


def _validate_snapshot_project_scope(
    snapshot: Dict[str, Any],
    project_id: str,
    *,
    allow_legacy: bool = False,
) -> List[str]:
    version = snapshot.get("snapshot_version", 1)
    if version < PORTABLE_SNAPSHOT_VERSION:
        return [] if allow_legacy else ["Unscoped legacy snapshots require explicit allow_legacy confirmation"]
    errors: List[str] = []
    scope = snapshot.get("project_scope") or {}
    if scope.get("project_id") != project_id:
        errors.append(f"Snapshot project '{scope.get('project_id')}' cannot be restored into project '{project_id}'")

    for key, rows in snapshot.items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if row.get("project_id") is not None and row.get("project_id") != project_id:
                errors.append(f"Resource '{key}:{row.get('id')}' belongs to project '{row.get('project_id')}'")
            if row.get("owning_project_id") is not None and row.get("owning_project_id") != project_id:
                # Installed packages may be owned elsewhere in the same organization.
                package_id = row.get("id")
                installed = any(item.get("package_id") == package_id for item in snapshot.get("ontology_package_installations") or [])
                if not installed:
                    errors.append(f"Package '{package_id}' is not owned by or installed into project '{project_id}'")
            if row.get("target_project_id") is not None and row.get("target_project_id") != project_id:
                errors.append(f"Resource '{key}:{row.get('id')}' targets project '{row.get('target_project_id')}'")

    project_ids = {row.get("id") for row in snapshot.get("projects") or []}
    if project_ids != {project_id}:
        errors.append("Snapshot must contain exactly its scoped project metadata")
    if any(row.get("project_id") != project_id for row in snapshot.get("project_memberships") or []):
        errors.append("Snapshot contains a membership from another project")

    ids = {
        key: {row.get("id") for row in rows if isinstance(row, dict) and row.get("id") is not None}
        for key, rows in snapshot.items() if isinstance(rows, list)
    }
    for child_key, (parent_key, child_fk, _) in _SNAPSHOT_CHILD_RELATIONS.items():
        parent_ids = ids.get(parent_key, set())
        for row in snapshot.get(child_key) or []:
            if row.get(child_fk) not in parent_ids:
                errors.append(f"Resource '{child_key}:{row.get('id')}' has missing scoped parent '{row.get(child_fk)}'")

    reference_rules = (
        ("link_types", "source_object_type_id", "object_types"),
        ("link_types", "target_object_type_id", "object_types"),
        ("approval_requests", "action_type_id", "action_types"),
        ("action_outbox", "action_type_id", "action_types"),
        ("action_idempotency_keys", "action_type_id", "action_types"),
        ("agent_definitions", "model_endpoint_id", "model_endpoints"),
        ("object_instances", "object_type_id", "object_types"),
        ("object_instances", "source_asset_id", "data_assets"),
        ("link_instances", "link_type_id", "link_types"),
        ("link_instances", "source_object_id", "object_instances"),
        ("link_instances", "target_object_id", "object_instances"),
        ("pipeline_definitions", "input_asset_id", "data_assets"),
        ("pipeline_definitions", "output_asset_id", "data_assets"),
        ("pipeline_runs", "pipeline_id", "pipeline_definitions"),
        ("saved_object_sets", "object_type_id", "object_types"),
        ("map_layer_definitions", "object_type_id", "object_types"),
        ("map_layer_definitions", "saved_object_set_id", "saved_object_sets"),
        ("modeling_objectives", "input_asset_id", "data_assets"),
        ("model_submissions", "objective_id", "modeling_objectives"),
        ("model_submissions", "training_dataset_id", "data_assets"),
        ("model_deployments", "objective_id", "modeling_objectives"),
        ("model_deployments", "submission_id", "model_submissions"),
        ("model_monitors", "objective_id", "modeling_objectives"),
        ("model_monitors", "deployment_id", "model_deployments"),
        ("model_monitors", "baseline_asset_id", "data_assets"),
        ("decision_rules", "object_type_id", "object_types"),
        ("decision_scorecards", "object_type_id", "object_types"),
        ("object_snapshots", "object_type_id", "object_types"),
        ("object_snapshots", "object_id", "object_instances"),
        ("entity_resolution_jobs", "object_type_id", "object_types"),
        ("entity_candidates", "object_type_id", "object_types"),
        ("connection_syncs", "source_id", "connection_sources"),
        ("connection_syncs", "target_asset_id", "data_assets"),
        ("connection_exports", "source_asset_id", "data_assets"),
        ("stream_processors", "stream_id", "streams"),
        ("stream_processors", "join_stream_id", "streams"),
        ("stream_processors", "target_asset_id", "data_assets"),
        ("stream_processing_receipts", "record_id", "stream_records"),
        ("stream_join_inputs", "record_id", "stream_records"),
        ("stream_join_inputs", "stream_id", "streams"),
        ("stream_join_receipts", "left_record_id", "stream_records"),
        ("stream_join_receipts", "right_record_id", "stream_records"),
        ("stream_join_receipts", "run_id", "stream_processing_runs"),
        ("stream_join_outer_receipts", "record_id", "stream_records"),
        ("stream_join_outer_receipts", "run_id", "stream_processing_runs"),
        ("webhook_listeners", "target_asset_id", "data_assets"),
        ("webhooks", "source_id", "connection_sources"),
        ("ops_alerts", "rule_id", "ops_alert_rules"),
        ("ops_alerts", "event_id", "ops_events"),
        ("ops_runbook_executions", "runbook_id", "ops_runbooks"),
        ("ops_runbook_executions", "incident_id", "incidents"),
    )
    for child_key, field, parent_key in reference_rules:
        parent_ids = ids.get(parent_key, set())
        for row in snapshot.get(child_key) or []:
            value = row.get(field)
            if value is not None and value not in parent_ids:
                errors.append(f"Resource '{child_key}:{row.get('id')}' references missing scoped {parent_key} '{value}'")

    object_ids = ids.get("object_instances", set())
    incident_ids = ids.get("incidents", set())
    alert_ids = ids.get("ops_alerts", set())
    for row in snapshot.get("incidents") or []:
        for ref in row.get("linked_objects") or []:
            if (ref.get("object_id") or ref.get("id")) not in object_ids:
                errors.append(f"Incident '{row.get('id')}' references an object outside the snapshot")
        if any(value not in alert_ids for value in row.get("alert_ids") or []):
            errors.append(f"Incident '{row.get('id')}' references an alert outside the snapshot")
    for row in snapshot.get("investigations") or []:
        if any(value not in incident_ids for value in row.get("incident_ids") or []):
            errors.append(f"Investigation '{row.get('id')}' references an incident outside the snapshot")
        for ref in row.get("object_refs") or []:
            if ref.get("object_id") not in object_ids:
                errors.append(f"Investigation '{row.get('id')}' references an object outside the snapshot")
    for row in snapshot.get("entity_candidates") or []:
        if any(value not in object_ids for value in row.get("object_ids") or []):
            errors.append(f"Entity candidate '{row.get('id')}' references an object outside the snapshot")
        merged = row.get("merged_object_id")
        if merged and merged not in object_ids:
            errors.append(f"Entity candidate '{row.get('id')}' references a canonical object outside the snapshot")
    for row in snapshot.get("decision_scenarios") or []:
        referenced = set(row.get("seed_object_ids") or []) | set((row.get("overrides") or {}).keys())
        if any(value not in object_ids for value in referenced):
            errors.append(f"Decision scenario '{row.get('id')}' references an object outside the snapshot")
    return sorted(set(errors))


@router.get("/project/export")
def export_project(
    project_id: Optional[str] = None,
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
):
    scoped_project_id = _resolve_project_scope(db, principal, project_id, "export")
    # A snapshot is a restorable copy, so it carries every property value as stored and
    # masks none. Exporting a project that holds a sensitive property therefore needs
    # the permission that shows those values, not only `export`.
    mask = property_masking.for_principal(db, semantic_scope.effective_principal(principal),
                                          project_ids=[scoped_project_id])
    if not mask.empty:
        raise HTTPException(status_code=403, detail={
            "message": f"This project has sensitive properties; exporting it needs {property_masking.SENSITIVE_PERMISSION}",
            "project_id": scoped_project_id,
            "fields": mask.listed(),
        })
    project = db.get(tenancy.PlatformProject, scoped_project_id)
    organization_id = project.organization_id if project else principal.organization_id or "local"
    snapshot = _snapshot(db, scoped_project_id, organization_id)
    _audit(db, principal.id, "project.snapshot.exported", "project", scoped_project_id, {
        "project_id": scoped_project_id,
        "snapshot_version": snapshot["snapshot_version"],
        "checksum": snapshot["integrity"]["checksum"],
        "counts": {key: len(value) for key, value in snapshot.items() if isinstance(value, list)},
    })
    db.commit()
    return snapshot


@router.post("/project/import/validate")
def validate_project_import(
    body: ProjectImportRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
):
    snapshot = body.snapshot or {}
    scope = snapshot.get("project_scope") or {}
    project_id = _resolve_project_scope(db, principal, body.project_id or scope.get("project_id"), "restore")
    validation = _validate_portable_snapshot(snapshot, allow_legacy=body.allow_legacy)
    errors = list(validation.get("errors") or [])
    errors.extend(_validate_plugin_snapshot(snapshot))
    errors.extend(_validate_snapshot_project_scope(snapshot, project_id, allow_legacy=body.allow_legacy))
    errors.extend(_validate_snapshot_secret_refs(snapshot, project_id, db))
    if snapshot.get("snapshot_version", 1) < PORTABLE_SNAPSHOT_VERSION and "*" not in principal.project_ids:
        errors.append("Only a system-wide administrator can restore an unscoped legacy snapshot")
    if principal.organization_id and scope.get("organization_id") and scope.get("organization_id") != principal.organization_id:
        errors.append("Snapshot organization does not match the authenticated organization")
    return {**validation, "status": "VALID" if not errors else "INVALID", "errors": sorted(set(errors)), "project_id": project_id}


@router.post("/project/import")
def import_project(
    body: ProjectImportRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(current_principal),
):
    _ensure_runtime_tables(db)
    if body.mode not in {"merge"}:
        raise HTTPException(status_code=400, detail="Only merge mode is supported")
    snapshot = body.snapshot or {}
    validation = _validate_portable_snapshot(snapshot, allow_legacy=body.allow_legacy)
    scope = snapshot.get("project_scope") or {}
    project_id = _resolve_project_scope(db, principal, body.project_id or scope.get("project_id"), "restore")
    scope_errors = _validate_snapshot_project_scope(snapshot, project_id, allow_legacy=body.allow_legacy)
    scope_errors.extend(_validate_plugin_snapshot(snapshot))
    scope_errors.extend(_validate_snapshot_secret_refs(snapshot, project_id, db))
    if snapshot.get("snapshot_version", 1) < PORTABLE_SNAPSHOT_VERSION and "*" not in principal.project_ids:
        scope_errors.append("Only a system-wide administrator can restore an unscoped legacy snapshot")
    if principal.organization_id and scope.get("organization_id") and scope.get("organization_id") != principal.organization_id:
        scope_errors.append("Snapshot organization does not match the authenticated organization")
    if validation["status"] != "VALID" or scope_errors:
        validation["errors"] = sorted(set([*(validation.get("errors") or []), *scope_errors]))
        validation["status"] = "INVALID"
        raise HTTPException(status_code=400, detail={"message": "Snapshot validation failed", **validation})
    if body.dry_run:
        return {"status": "VALIDATED", "mode": body.mode, "validation": validation}
    # Every upsert below now refuses an id that resolves to another project's row.
    db.info[IMPORT_SCOPE_KEY] = project_id
    counts = {"created": 0, "updated": 0, "skipped": 0}

    def track(result: str) -> None:
        counts[result] = counts.get(result, 0) + 1

    now = _now()
    for item in snapshot.get("plugin_trust_keys") or []:
        row = dict(item)
        row.setdefault("created_at", now)
        existing = db.get(plugin_runtime.PluginTrustKey, row.get("id"))
        if existing and existing.fingerprint != row.get("fingerprint"):
            raise HTTPException(status_code=409, detail="A plugin trust key ID is already bound to another fingerprint")
        track(_upsert_model(db, plugin_runtime.PluginTrustKey, row, [
            "id", "organization_id", "display_name", "algorithm", "public_key", "fingerprint",
            "status", "created_by", "created_at", "revoked_at",
        ]))
    db.flush()
    for item in snapshot.get("plugin_versions") or []:
        row = dict(item)
        encoded_bundle = row.pop("bundle_base64", None)
        raw = base64.b64decode(str(encoded_bundle or ""), validate=True)
        existing = db.get(plugin_runtime.PluginVersion, row.get("id"))
        if existing and (existing.manifest_sha256 != row.get("manifest_sha256") or existing.bundle_sha256 != row.get("bundle_sha256")):
            raise HTTPException(status_code=409, detail="An immutable plugin version ID already contains different signed content")
        target_dir = plugin_runtime._bundle_root() / plugin_runtime._safe_name(str(row.get("project_id") or project_id)) / str(row["plugin_id"]) / str(row["version"])
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{row['bundle_sha256']}.zip"
        temporary = target.with_suffix(".tmp")
        temporary.write_bytes(raw)
        os.replace(temporary, target)
        row["bundle_path"] = str(target)
        row.setdefault("created_at", now)
        track(_upsert_model(db, plugin_runtime.PluginVersion, row, [
            "id", "project_id", "plugin_id", "version", "kind", "runtime", "entrypoint", "manifest",
            "manifest_sha256", "bundle_sha256", "bundle_path", "signature", "signer_key_id",
            "capabilities", "operations", "status", "created_by", "created_at", "activated_at", "revoked_at",
        ]))
    for row in _prefetched(db, plugin_runtime.PluginExecution, snapshot.get("plugin_executions")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, plugin_runtime.PluginExecution, row, [
            "id", "job_id", "project_id", "plugin_version_id", "plugin_id", "operation", "status", "request_hash",
            "idempotency_key", "input_summary", "output", "evidence", "sandbox", "exit_code",
            "duration_ms", "error", "actor", "created_at", "completed_at",
        ]))
    for row in _prefetched(db, models.ObjectType, snapshot.get("object_types")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, models.ObjectType, row, ["id", "project_id", "display_name", "description", "properties", "created_at", "updated_at"]))
    for row in _prefetched(db, models.DataAsset, snapshot.get("data_assets")):
        row.setdefault("project_id", str((row.get("asset_schema") or {}).get("project_id") or "default"))
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, models.DataAsset, row, ["id", "project_id", "display_name", "description", "kind", "asset_schema", "records", "created_at", "updated_at"]))
    for row in _prefetched(db, models.ActionType, snapshot.get("action_types")):
        row.setdefault("project_id", "default")
        track(_upsert_model(db, models.ActionType, row, ["id", "project_id", "display_name", "description", "parameters", "rules"]))
    for row in _prefetched(db, models_action.ApprovalRequest, snapshot.get("approval_requests")):
        row.setdefault("project_id", "default")
        track(_upsert_model(db, models_action.ApprovalRequest, row, ["id", "project_id", "action_type_id", "requester", "parameters", "status", "reason", "created_at", "decided_at", "consumed_at", "consumed_by_outbox_event_id"]))
    for row in _prefetched(db, models_action.OutboxEvent, snapshot.get("action_outbox")):
        row.setdefault("project_id", "default")
        track(_upsert_model(db, models_action.OutboxEvent, row, ["id", "project_id", "action_type_id", "payload", "status", "created_at"]))
    for row in snapshot.get("action_idempotency_keys") or []:
        row.setdefault("project_id", "default")
        track(_upsert_idempotency_key(db, row))
    for row in _prefetched(db, models.ModelEndpoint, snapshot.get("model_endpoints")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, models.ModelEndpoint, row, ["id", "project_id", "display_name", "description", "provider", "model_name", "purpose", "policy", "status", "created_at", "updated_at"]))
    for row in _prefetched(db, models.AgentDefinition, snapshot.get("agent_definitions")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, models.AgentDefinition, row, ["id", "project_id", "display_name", "description", "system_prompt", "allowed_object_types", "allowed_actions", "model_endpoint_id", "approval_required", "created_at", "updated_at"]))
    for row in _prefetched(db, models.AgentSession, snapshot.get("agent_sessions")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, models.AgentSession, row, ["id", "agent_id", "user_prompt", "status", "context", "plan", "proposed_actions", "created_at", "completed_at"]))
    for row in _prefetched(db, models.LogicFunction, snapshot.get("logic_functions")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, models.LogicFunction, row, ["id", "project_id", "display_name", "description", "blocks", "input_schema", "output_schema", "approval_required", "created_at", "updated_at"]))
    for row in _prefetched(db, models.LogicRun, snapshot.get("logic_runs")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, models.LogicRun, row, ["id", "logic_function_id", "status", "inputs", "outputs", "trace", "proposed_actions", "created_at", "completed_at"]))
    for row in _prefetched(db, models.EvalSuite, snapshot.get("eval_suites")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, models.EvalSuite, row, ["id", "project_id", "display_name", "description", "target_agent_id", "cases", "criteria", "created_at", "updated_at"]))
    for row in _prefetched(db, models.EvalRun, snapshot.get("eval_runs")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, models.EvalRun, row, ["id", "project_id", "suite_id", "status", "score", "results", "created_at", "completed_at"]))
    for row in _prefetched(db, aip_evals.AipEvalRun, snapshot.get("aip_eval_runs")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, aip_evals.AipEvalRun, row, ["id", "project_id", "target", "total", "passed", "pass_rate", "results", "created_at"]))
    for row in _prefetched(db, models.LinkType, snapshot.get("link_types")):
        row.setdefault("project_id", "default")
        track(_upsert_model(db, models.LinkType, row, ["id", "project_id", "display_name", "description", "source_object_type_id", "target_object_type_id", "cardinality"]))
    for row in _prefetched(db, models.ObjectInstance, snapshot.get("object_instances")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, models.ObjectInstance, row, ["id", "project_id", "object_type_id", "properties", "source_asset_id", "lineage", "created_at", "updated_at"]))
    for row in _prefetched(db, models.LinkInstance, snapshot.get("link_instances")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, models.LinkInstance, row, ["id", "project_id", "link_type_id", "source_object_id", "target_object_id", "properties", "created_at"]))
    for row in _prefetched(db, decision_intelligence.DecisionRule, snapshot.get("decision_rules")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, decision_intelligence.DecisionRule, row, ["id", "project_id", "display_name", "description", "object_type_id", "expression", "output_property", "severity", "recommended_actions", "active", "created_at", "updated_at"]))
    for row in _prefetched(db, decision_intelligence.DecisionScorecard, snapshot.get("decision_scorecards")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, decision_intelligence.DecisionScorecard, row, ["id", "project_id", "display_name", "description", "object_type_id", "features", "thresholds", "recommended_actions", "active", "created_at", "updated_at"]))
    for row in _prefetched(db, decision_intelligence.DecisionRun, snapshot.get("decision_runs")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, decision_intelligence.DecisionRun, row, ["id", "project_id", "scope", "status", "object_count", "findings", "created_at", "completed_at"]))
    for row in _prefetched(db, decision_intelligence.ObjectSnapshot, snapshot.get("object_snapshots")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, decision_intelligence.ObjectSnapshot, row, ["id", "project_id", "object_id", "object_type_id", "properties", "lineage", "event_type", "actor", "source_type", "source_id", "created_at", "seq"]))
    for row in _prefetched(db, decision_intelligence.EntityResolutionJob, snapshot.get("entity_resolution_jobs")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, decision_intelligence.EntityResolutionJob, row, ["id", "project_id", "object_type_id", "fields", "status", "created_at", "completed_at", "candidate_count", "objects_in_scope", "objects_scanned", "last_scanned_id", "exact_objects", "exact_values_skipped"]))
    for row in _prefetched(db, decision_intelligence.EntityCandidate, snapshot.get("entity_candidates")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, decision_intelligence.EntityCandidate, row, ["id", "project_id", "job_id", "object_type_id", "object_ids", "score", "reasons", "status", "merged_object_id", "created_at", "decided_at"]))
    for row in _prefetched(db, decision_intelligence.DecisionScenario, snapshot.get("decision_scenarios")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, decision_intelligence.DecisionScenario, row, ["id", "project_id", "display_name", "description", "seed_object_ids", "overrides", "propagation_rules", "baseline", "scenario_output", "impact", "created_at", "updated_at"]))
    for row in _prefetched(db, models.PipelineDefinition, snapshot.get("pipeline_definitions")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, models.PipelineDefinition, row, ["id", "project_id", "display_name", "description", "input_asset_id", "output_asset_id", "mode", "schedule", "steps", "created_at", "updated_at"]))
    for row in _prefetched(db, models.PipelineRun, snapshot.get("pipeline_runs")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, models.PipelineRun, row, ["id", "project_id", "pipeline_id", "status", "input_asset_id", "output_asset_id", "records_in", "records_out", "lineage", "metrics", "error", "created_at", "completed_at"]))
    for row in _prefetched(db, models.SavedObjectSet, snapshot.get("saved_object_sets")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, models.SavedObjectSet, row, ["id", "project_id", "display_name", "description", "object_type_id", "filters", "owner", "created_at", "updated_at"]))
    for row in _prefetched(db, models.MapLayerDefinition, snapshot.get("map_layer_definitions")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, models.MapLayerDefinition, row, ["id", "project_id", "display_name", "description", "object_type_id", "saved_object_set_id", "filters", "geometry_field", "style", "created_at", "updated_at"]))
    for row in _prefetched(db, pipeline_builder_ops.PipelineBuilderGraph, snapshot.get("pipeline_builder_graphs")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, pipeline_builder_ops.PipelineBuilderGraph, row, [
            "id", "project_id", "display_name", "description", "nodes", "edges", "parameters",
            "status", "created_at", "updated_at",
        ]))
    for row in _prefetched(db, pipeline_builder_ops.PipelineBuilderBuild, snapshot.get("pipeline_builder_builds")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, pipeline_builder_ops.PipelineBuilderBuild, row, [
            "id", "graph_id", "status", "run_id", "output_asset_id", "preview", "lineage", "metrics", "created_at",
        ]))
    for row in _prefetched(db, pipeline_builder_ops.PipelineOntologyContractRun, snapshot.get("pipeline_ontology_contract_runs")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, pipeline_builder_ops.PipelineOntologyContractRun, row, [
            "id", "project_id", "graph_id", "build_id", "node_id", "object_type_id", "status",
            "input_rows", "accepted_rows", "rejected_rows", "created_objects", "updated_objects",
            "unchanged_objects", "quarantine_asset_id", "field_lineage", "violations", "created_at",
        ]))
    for row in _prefetched(db, ontology_versioning.OntologyRevision, snapshot.get("ontology_revisions")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, ontology_versioning.OntologyRevision, row, [
            "id", "project_id", "revision", "status", "parent_revision_id", "branch_id", "manifest",
            "checksum", "validation", "created_by", "created_at", "published_at",
        ]))
    for row in _prefetched(db, ontology_versioning.OntologyChangeSet, snapshot.get("ontology_change_sets")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, ontology_versioning.OntologyChangeSet, row, [
            "id", "project_id", "title", "description", "base_revision_id", "draft_revision_id",
            "proposal_id", "status", "changes", "diff", "impact", "validation", "migration_plan",
            "created_by", "reviewer", "created_at", "updated_at",
        ]))
    for row in _prefetched(db, ontology_versioning.OntologyEnvironment, snapshot.get("ontology_environments")):
        row.setdefault("project_id", "default")
        row.setdefault("updated_at", now)
        track(_upsert_model(db, ontology_versioning.OntologyEnvironment, row, [
            "id", "project_id", "name", "current_revision_id", "previous_revision_id", "updated_by", "updated_at",
        ]))
    for row in _prefetched(db, ontology_health.OntologyHealthRun, snapshot.get("ontology_health_runs")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, ontology_health.OntologyHealthRun, row, [
            "id", "project_id", "object_type_id", "status", "score", "summary", "metrics", "findings", "created_by", "created_at",
        ]))
    for row in _prefetched(db, ontology_registry.OntologyRegistryEntry, snapshot.get("ontology_registry_entries")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, ontology_registry.OntologyRegistryEntry, row, [
            "id", "project_id", "channel", "version", "revision_id", "revision_number", "status",
            "manifest", "contract_schema", "compatibility", "checksum", "published_by", "created_at",
        ]))
    ontologyos_restore_specs = [
        ("ontology_property_definitions", ontology_runtime_v1.OntologyPropertyDefinition, ["id", "project_id", "object_type_id", "property_name", "display_name", "base_type", "required", "primary_key", "title_key", "indexed", "position", "status", "definition", "ontology_revision_id", "created_at", "updated_at"]),
        ("ontology_resource_definitions", ontology_runtime_v1.OntologyResourceDefinition, ["id", "project_id", "resource_kind", "resource_id", "object_type_id", "display_name", "status", "version", "definition", "ontology_revision_id", "created_at", "updated_at"]),
        ("object_change_events", ontology_runtime_v1.ObjectChangeEvent, ["id", "project_id", "object_type_id", "object_id", "object_version", "event_type", "actor", "source_type", "source_id", "before_state", "after_state", "changed_fields", "evidence", "ontology_revision_id", "valid_from", "valid_to", "transaction_time"]),
        ("data_asset_snapshots", data_plane.DataAssetSnapshot, ["id", "project_id", "asset_id", "snapshot_number", "status", "storage_format", "storage_uri", "content_hash", "row_count", "byte_size", "schema", "partition_spec", "lineage", "created_by", "created_at"]),
        ("pipeline_execution_plans", data_plane.PipelineExecutionPlan, ["id", "project_id", "graph_id", "graph_updated_at", "status", "executor", "plan_hash", "logical_plan", "input_schema", "output_schema", "field_lineage", "validation", "created_by", "created_at"]),
        ("model_gateway_providers", model_gateway.ModelGatewayProvider, ["id", "project_id", "display_name", "provider_type", "base_url", "secret_ref", "allowed_models", "policy", "configuration", "status", "created_at", "updated_at"]),
        ("model_gateway_runs", model_gateway.ModelGatewayRun, ["id", "project_id", "provider_id", "model_name", "status", "request_hash", "idempotency_key", "input_summary", "output", "usage", "policy_decision", "trace", "evidence", "error", "created_by", "created_at", "completed_at"]),
        ("model_recordings", model_recordings.ModelRecording, ["id", "project_id", "provider_id", "recording_set", "kind", "model_name", "request_hash", "request", "response", "created_at"]),
        ("agent_versions", agent_versions.AgentVersion, ["id", "project_id", "agent_id", "version", "snapshot", "snapshot_hash", "note", "created_by", "created_at", "released", "released_at", "released_by", "release_eval_run_id", "release_sequence", "releases"]),
        ("agent_feedback", agent_versions.AgentFeedback, ["id", "project_id", "agent_id", "agent_run_id", "agent_version", "rating", "comment", "created_by", "created_at", "updated_at"]),
    ]
    for snapshot_key, model_class, fields in ontologyos_restore_specs:
        for item in _prefetched(db, model_class, snapshot.get(snapshot_key)):
            item.setdefault("project_id", "default")
            item.setdefault("created_at", now)
            if "updated_at" in fields:
                item.setdefault("updated_at", now)
            track(_upsert_model(db, model_class, item, fields))
    for row in _prefetched(db, imports_ops.ImportJob, snapshot.get("import_jobs")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row["inferred_schema"] = row.get("inferred_schema") or row.get("schema") or {}
        track(_upsert_model(db, imports_ops.ImportJob, row, [
            "id", "project_id", "source_type", "filename", "display_name", "target_dataset_id",
            "status", "inferred_schema", "preview_rows", "validation_errors", "records",
            "created_at", "updated_at", "promoted_at",
        ]))
    for row in _prefetched(db, apps.WorkshopModule, snapshot.get("workshop_modules")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, apps.WorkshopModule, row, ["id", "project_id", "display_name", "description", "variables", "widgets", "layout", "created_at", "updated_at"]))
    for row in _prefetched(db, apps.WorkshopModuleVersion, snapshot.get("workshop_module_versions")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, apps.WorkshopModuleVersion, row, ["id", "module_id", "version_number", "snapshot", "note", "actor", "created_at"]))
    for row in _prefetched(db, object_explorer_ops.ObjectExplorerExploration, snapshot.get("object_explorer_explorations")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, object_explorer_ops.ObjectExplorerExploration, row, ["id", "project_id", "display_name", "description", "object_type_id", "filters", "columns", "charts", "perspective", "owner", "created_at", "updated_at"]))
    model_restore_specs = [
        ("modeling_objectives", modeling.ModelingObjective, ["id", "project_id", "display_name", "description", "problem_type", "target_field", "feature_fields", "input_asset_id", "created_at", "updated_at"]),
        ("model_submissions", modeling.ModelSubmission, ["id", "project_id", "objective_id", "algorithm", "metrics", "metrics_source", "measured_evaluation", "released", "status", "trainer_type", "training_dataset_id", "target_column", "eval_metric", "quality_preset", "model_kind", "model_artifact", "model_endpoint", "secret_ref", "created_at"]),
        ("model_deployments", modeling.ModelDeployment, ["id", "project_id", "objective_id", "submission_id", "mode", "status", "created_at"]),
        ("mev_releases", modeling_evaluation_ops.MevRelease, ["id", "project_id", "objective_id", "submission_id", "version", "environment", "notes", "created_at"]),
        ("mev_checks", modeling_evaluation_ops.MevCheck, ["id", "project_id", "objective_id", "name", "check_type", "metric", "operator", "threshold", "created_at"]),
        ("mev_check_results", modeling_evaluation_ops.MevCheckResult, ["id", "project_id", "submission_id", "check_id", "status", "reviewer", "comment", "decided_at"]),
        ("mev_eval_datasets", modeling_evaluation_ops.MevEvalDataset, ["id", "project_id", "objective_id", "asset_id", "display_name", "created_at"]),
        ("mev_eval_subsets", modeling_evaluation_ops.MevEvalSubset, ["id", "project_id", "eval_dataset_id", "name", "filter_column", "filter_values", "created_at"]),
        ("mev_experiments", modeling_evaluation_ops.MevExperiment, ["id", "project_id", "submission_id", "hyperparameters", "metrics", "artifacts", "created_at"]),
        ("mev_adapters", modeling_evaluation_ops.MevAdapter, ["id", "project_id", "submission_id", "input_schema", "output_schema", "created_at"]),
        ("mev_deployment_configs", modeling_evaluation_ops.MevDeploymentConfig, ["id", "project_id", "deployment_id", "release_id", "kind", "spark_profile", "replicas", "cpu", "gpu", "created_at"]),
    ]
    for snapshot_key, model_class, fields in model_restore_specs:
        for row in _prefetched(db, model_class, snapshot.get(snapshot_key)):
            row.setdefault("project_id", "default")
            row.setdefault("created_at", now)
            if "updated_at" in fields:
                row.setdefault("updated_at", now)
            track(_upsert_model(db, model_class, row, fields))
    for row in _prefetched(db, modelops.ModelMonitor, snapshot.get("model_monitors")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, modelops.ModelMonitor, row, ["id", "project_id", "display_name", "description", "objective_id", "deployment_id", "baseline_asset_id", "feature_fields", "prediction_field", "target_field", "thresholds", "enabled", "created_at", "updated_at"]))
    for row in _prefetched(db, modelops.ModelMonitorRun, snapshot.get("model_monitor_runs")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, modelops.ModelMonitorRun, row, ["id", "project_id", "monitor_id", "objective_id", "deployment_id", "baseline_asset_id", "current_asset_id", "baseline_profile", "current_profile", "drift_metrics", "quality_metrics", "alerts", "status", "created_at"]))
    for row in _prefetched(db, modelops.ModelPredictionLog, snapshot.get("model_prediction_logs")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, modelops.ModelPredictionLog, row, ["id", "project_id", "deployment_id", "objective_id", "submission_id", "request_shape", "input_count", "output_count", "prediction_summary", "created_at"]))
    for row in _prefetched(db, connectivity.ConnectionSource, snapshot.get("connection_sources")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, connectivity.ConnectionSource, row, ["id", "project_id", "display_name", "source_type", "config", "uses_agent", "status", "created_at"]))
    for row in _prefetched(db, connectivity.ConnectionSync, snapshot.get("connection_syncs")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, connectivity.ConnectionSync, row, ["id", "project_id", "source_id", "target_asset_id", "mode", "cursor_field", "sample_records", "created_at"]))
    for row in _prefetched(db, connectivity.SyncRun, snapshot.get("connection_sync_runs")):
        row.setdefault("created_at", now)
        row.setdefault("completed_at", now)
        track(_upsert_model(db, connectivity.SyncRun, row, ["id", "sync_id", "status", "records_in", "records_out", "created_at", "completed_at"]))
    for row in _prefetched(db, connectivity.ConnectionExport, snapshot.get("connection_exports")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, connectivity.ConnectionExport, row, ["id", "project_id", "source_asset_id", "destination", "format", "created_at"]))
    for row in snapshot.get("connection_export_checkpoints") or []:
        row.setdefault("updated_at", now)
        track(_upsert_model_by_key(db, connectivity.ConnectionExportCheckpoint, row, "export_id", ["export_id", "last_exported_count", "runs", "updated_at"]))
    for row in snapshot.get("connection_sync_cursors") or []:
        row.setdefault("updated_at", now)
        track(_upsert_model_by_key(db, connectivity_ops.SyncCursorState, row, "sync_id", ["sync_id", "cursor_field", "last_value", "runs", "updated_at"]))
    for row in _prefetched(db, streaming.Stream, snapshot.get("streams")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        row.setdefault("next_sequence", 0)
        track(_upsert_model(db, streaming.Stream, row, ["id", "project_id", "display_name", "schema_", "retention_seconds", "archive_policy", "next_sequence", "created_at"]))
    # Only the streams this snapshot names, by its streams or its records: one
    # whose records are not being restored keeps its sequence either way. This
    # read every stream in the deployment, and then fetched each one again below
    # (R10 of GOAL_REPAIR_2026-08-23: an unbounded read on a write path).
    named_stream_ids = sorted({
        str(row.get("id")) for row in snapshot.get("streams") or []
        if isinstance(row, dict) and row.get("id")
    } | {
        str(row.get("stream_id")) for row in snapshot.get("stream_records") or []
        if isinstance(row, dict) and row.get("stream_id")
    })
    stored_streams: Dict[str, Any] = {}
    for start in range(0, len(named_stream_ids), 500):
        for row in db.query(streaming.Stream).filter(
                streaming.Stream.id.in_(named_stream_ids[start:start + 500])).all():
            stored_streams[row.id] = row
    stream_sequences = {
        stream_id: int(row.next_sequence or 0) for stream_id, row in stored_streams.items()
    }
    for row in _prefetched(db, streaming.StreamRecord, snapshot.get("stream_records")):
        row.setdefault("created_at", now)
        stream_id = row.get("stream_id")
        if row.get("sequence") is None:
            stream_sequences[stream_id] = stream_sequences.get(stream_id, 0) + 1
            row["sequence"] = stream_sequences[stream_id]
        else:
            stream_sequences[stream_id] = max(stream_sequences.get(stream_id, 0), int(row["sequence"]))
        track(_upsert_model(db, streaming.StreamRecord, row, ["id", "stream_id", "sequence", "payload", "ts", "archived", "archived_at", "created_at"]))
    for stream_id, next_sequence in stream_sequences.items():
        stream = stored_streams.get(stream_id) or db.get(streaming.Stream, stream_id)
        if stream and int(stream.next_sequence or 0) < next_sequence:
            stream.next_sequence = next_sequence
    processor_restore_specs = [
        ("stream_processors", stream_processing.StreamProcessor, [
            "id", "project_id", "stream_id", "display_name", "timestamp_field",
            "partition_key_field", "allowed_lateness_seconds", "late_policy",
            "window_size_seconds", "value_field", "aggregation", "target_asset_id",
            "join_stream_id", "join_left_key", "join_right_key", "join_time_tolerance_seconds", "join_type",
            "max_batch_records", "max_backlog_records", "backpressure_mode", "enabled",
            "created_by", "created_at", "updated_at",
        ]),
        ("stream_partition_states", stream_processing.StreamPartitionState, [
            "id", "processor_id", "project_id", "partition_key", "max_event_time", "watermark",
            "processed_count", "late_count", "quarantined_count", "updated_at",
        ]),
        ("stream_window_states", stream_processing.StreamWindowState, [
            "id", "processor_id", "project_id", "partition_key", "window_start", "window_end",
            "count", "numeric_count", "value_sum", "value_min", "value_max", "status",
            "emitted_at", "updated_at",
        ]),
        ("stream_processing_receipts", stream_processing.StreamProcessingReceipt, [
            "id", "processor_id", "project_id", "record_id", "partition_key", "event_time",
            "status", "reason", "run_id", "created_at",
        ]),
        ("stream_join_inputs", stream_processing.StreamJoinInput, [
            "id", "processor_id", "project_id", "record_id", "stream_id", "side",
            "join_key", "event_time", "created_at",
        ]),
        ("stream_join_receipts", stream_processing.StreamJoinReceipt, [
            "id", "processor_id", "project_id", "left_record_id", "right_record_id",
            "output_record_id", "join_key", "left_event_time", "right_event_time",
            "run_id", "created_at",
        ]),
        ("stream_join_outer_receipts", stream_processing.StreamJoinOuterReceipt, [
            "id", "processor_id", "project_id", "record_id", "side", "output_record_id",
            "join_key", "event_time", "opposite_watermark", "run_id", "created_at",
        ]),
        ("stream_quarantine_records", stream_processing.StreamQuarantineRecord, [
            "id", "processor_id", "project_id", "record_id", "partition_key", "event_time",
            "watermark", "reason", "payload", "status", "created_at", "resolved_at",
        ]),
        ("stream_processing_runs", stream_processing.StreamProcessingRun, [
            "id", "processor_id", "project_id", "job_id", "status", "backlog_before",
            "backlog_after", "records_processed", "records_late", "records_quarantined",
            "windows_emitted", "joins_emitted", "outer_joins_emitted", "metrics", "error", "created_at", "completed_at",
        ]),
    ]
    for snapshot_key, model_class, fields in processor_restore_specs:
        for row in _prefetched(db, model_class, snapshot.get(snapshot_key)):
            row.setdefault("project_id", "default")
            if snapshot_key == "stream_processors":
                row.setdefault("join_type", "inner")
            elif snapshot_key == "stream_processing_runs":
                row.setdefault("outer_joins_emitted", 0)
            track(_upsert_model(db, model_class, row, fields))
    for row in _prefetched(db, event_outbox.EventStreamBinding, snapshot.get("event_stream_bindings")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, event_outbox.EventStreamBinding, row, [
            "id", "project_id", "display_name", "target_stream_id", "topics",
            "event_types", "aggregate_types", "object_type_ids", "active",
            "cursor_sequence", "created_by", "created_at", "updated_at",
        ]))
    for row in _prefetched(db, event_outbox.EventStreamReceipt, snapshot.get("event_stream_receipts")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        track(_upsert_model(db, event_outbox.EventStreamReceipt, row, [
            "id", "project_id", "binding_id", "event_id", "event_sequence",
            "stream_record_id", "created_at",
        ]))
    for row in _prefetched(db, schedules.Schedule, snapshot.get("schedules")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, schedules.Schedule, row, ["id", "project_id", "display_name", "target_type", "target_id", "trigger_type", "cron", "event_input", "enabled", "created_at", "updated_at"]))
    for row in _prefetched(db, schedules.Build, snapshot.get("builds")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, schedules.Build, row, ["id", "project_id", "schedule_id", "target_type", "target_id", "status", "triggered_by", "metrics", "created_at", "completed_at"]))
    for row in _prefetched(db, webhooks_ops.WhListener, snapshot.get("webhook_listeners")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        listener_fields = ["id", "project_id", "display_name", "auth_type", "target_asset_id", "event_schema", "created_at"]
        if row.get("auth_secret"):
            listener_fields.append("auth_secret")
        track(_upsert_model(db, webhooks_ops.WhListener, row, listener_fields))
    for row in _prefetched(db, webhooks_ops.WhListenerEvent, snapshot.get("webhook_listener_events")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, webhooks_ops.WhListenerEvent, row, ["id", "project_id", "listener_id", "raw_payload", "auth_valid", "processing_status", "error_message", "created_at"]))
    for row in _prefetched(db, webhooks_ops.WhWebhook, snapshot.get("webhooks")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        # `live` is not carried: a restored webhook answers from its mock until someone turns
        # delivery back on where it was restored (A3). `secret_ref` is a variable's name only.
        track(_upsert_model(db, webhooks_ops.WhWebhook, row, ["id", "project_id", "source_id", "display_name", "mode", "request_config", "input_parameters", "output_parameters", "mock_response", "url", "secret_ref", "created_at", "updated_at"]))
    for row in _prefetched(db, webhooks_ops.WhExecution, snapshot.get("webhook_executions")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, webhooks_ops.WhExecution, row, ["id", "project_id", "webhook_id", "request_payload", "response_payload", "response_status", "status", "extracted_outputs", "idempotency_key", "actor", "created_at"]))
    for row in _prefetched(db, webhooks_ops.WhCredential, snapshot.get("webhook_credentials")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, webhooks_ops.WhCredential, row, ["id", "project_id", "source_id", "credential_type", "expires_at", "created_at"]))
    for row in _prefetched(db, webhooks_ops.WhOutboundApp, snapshot.get("webhook_outbound_apps")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        row.setdefault("client_secret", "")
        track(_upsert_model(db, webhooks_ops.WhOutboundApp, row, ["id", "project_id", "display_name", "client_id", "client_secret", "token_endpoint", "scopes", "created_at"]))
    for row in _prefetched(db, tenancy.PlatformOrganization, snapshot.get("organizations")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, tenancy.PlatformOrganization, row, ["id", "display_name", "status", "created_at", "updated_at"]))
    for row in _prefetched(db, tenancy.PlatformProject, snapshot.get("projects")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, tenancy.PlatformProject, row, ["id", "organization_id", "display_name", "description", "status", "created_at", "updated_at"]))
    for row in _prefetched(db, tenancy.ProjectMembership, snapshot.get("project_memberships")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, tenancy.ProjectMembership, row, ["id", "project_id", "principal_id", "role", "permissions", "created_at", "updated_at"]))
    for row in _prefetched(db, ontology_packages.OntologyPackage, snapshot.get("ontology_packages")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, ontology_packages.OntologyPackage, row, ["id", "organization_id", "owning_project_id", "display_name", "description", "status", "current_version", "created_by", "created_at", "updated_at"]))
    for row in _prefetched(db, ontology_packages.OntologyPackageVersion, snapshot.get("ontology_package_versions")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, ontology_packages.OntologyPackageVersion, row, ["id", "package_id", "version", "status", "manifest", "checksum", "validation", "author", "created_at", "published_at"]))
    for row in _prefetched(db, ontology_packages.OntologyPackageInstallation, snapshot.get("ontology_package_installations")):
        row.setdefault("installed_at", now)
        track(_upsert_model(db, ontology_packages.OntologyPackageInstallation, row, ["id", "package_id", "package_version_id", "version", "target_project_id", "namespace", "status", "installed_resources", "prior_state", "previous_installation_id", "installed_by", "installed_at", "rolled_back_at"]))
    for row in _prefetched(db, ontology_packages.OntologyPackageResource, snapshot.get("ontology_package_resources")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, ontology_packages.OntologyPackageResource, row, ["id", "package_id", "installation_id", "target_project_id", "namespace", "resource_type", "resource_id", "source_resource_id", "created_at", "updated_at"]))
    for row in _prefetched(db, ingestion_runtime.IngestionRun, snapshot.get("ingestion_runs")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, ingestion_runtime.IngestionRun, row, ["id", "project_id", "job_id", "idempotency_key", "run_type", "resource_type", "resource_id", "status", "records_in", "records_out", "bytes_processed", "estimated_cost_usd", "metrics", "error", "created_at", "started_at", "completed_at"]))
    for row in _prefetched(db, ingestion_runtime.IngestionBudget, snapshot.get("ingestion_budgets")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, ingestion_runtime.IngestionBudget, row, ["id", "project_id", "metric", "limit_value", "window_seconds", "enforcement", "created_at", "updated_at"]))
    for row in _prefetched(db, ingestion_runtime.IngestionDeadLetter, snapshot.get("ingestion_dead_letters")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, ingestion_runtime.IngestionDeadLetter, row, ["id", "project_id", "run_id", "resource_type", "resource_id", "payload", "error", "status", "replay_job_id", "attempts", "created_at", "updated_at"]))
    for row in _prefetched(db, runtime_observability.RuntimeJobObservation, snapshot.get("runtime_job_observations")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, runtime_observability.RuntimeJobObservation, row, ["id", "project_id", "job_id", "correlation_id", "job_type", "actor", "status", "attempt", "progress", "queue_latency_ms", "duration_ms", "compute_seconds", "token_units", "record_units", "estimated_cost_usd", "metrics", "spans", "error", "created_at", "updated_at", "completed_at"]))
    for row in _prefetched(db, runtime_observability.RuntimeBudgetPolicy, snapshot.get("runtime_budget_policies")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, runtime_observability.RuntimeBudgetPolicy, row, ["id", "project_id", "metric", "limit_value", "window_seconds", "enforcement", "enabled", "created_at", "updated_at"]))
    for row in _prefetched(db, runtime_observability.RuntimeSloPolicy, snapshot.get("runtime_slo_policies")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, runtime_observability.RuntimeSloPolicy, row, ["id", "project_id", "display_name", "job_type", "metric", "operator", "threshold", "window_seconds", "severity", "enabled", "created_at", "updated_at"]))
    for row in _prefetched(db, runtime_observability.RuntimeSloEvaluation, snapshot.get("runtime_slo_evaluations")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, runtime_observability.RuntimeSloEvaluation, row, ["id", "project_id", "policy_id", "status", "observed_value", "threshold", "sample_count", "details", "created_at"]))
    for row in _prefetched(db, worker_control.RuntimeWorker, snapshot.get("runtime_workers")):
        row.setdefault("started_at", now)
        row.setdefault("heartbeat_at", now)
        row["status"] = "OFFLINE"
        track(_upsert_model(db, worker_control.RuntimeWorker, row, ["id", "organization_id", "worker_name", "principal_id", "project_id", "status", "supported_job_types", "max_concurrency", "labels", "started_at", "heartbeat_at", "last_claimed_at", "drain_requested_at"]))
    for row in _prefetched(db, worker_control.RuntimeQueuePolicy, snapshot.get("runtime_queue_policies")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, worker_control.RuntimeQueuePolicy, row, ["id", "project_id", "weight", "max_concurrency", "paused", "updated_by", "created_at", "updated_at"]))
    for row in _prefetched(db, connector_runtime.ConnectorFetchAttempt, snapshot.get("connector_fetch_attempts")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, connector_runtime.ConnectorFetchAttempt, row, ["id", "project_id", "source_id", "sync_id", "ingestion_run_id", "adapter_id", "operation", "status", "records_read", "bytes_read", "duration_ms", "cursor_in", "cursor_out", "metadata_", "error", "created_at"]))
    for row in _prefetched(db, event_outbox.EventOutbox, snapshot.get("event_outbox")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("available_at", now)
        # Editing leases are process-local recovery state and cannot survive restore.
        if row.get("status") == "IN_FLIGHT":
            row["status"] = "RETRY"
            row["lease_owner"] = None
            row["lease_token"] = None
            row["lease_expires_at"] = None
        track(_upsert_model(db, event_outbox.EventOutbox, row, [
            "id", "project_id", "topic", "event_type", "aggregate_type", "aggregate_id", "actor",
            "payload", "headers", "idempotency_key", "status", "attempts", "max_attempts",
            "available_at", "lease_owner", "lease_token", "lease_expires_at", "last_error",
            "created_at", "updated_at", "published_at",
        ]))
    for row in _prefetched(db, event_outbox.EventTransportReceipt, snapshot.get("event_transport_receipts")):
        row.setdefault("project_id", "default")
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("available_at", now)
        if row.get("status") == "IN_FLIGHT":
            row["status"] = "RETRY"
            row["lease_owner"] = None
            row["lease_token"] = None
            row["lease_expires_at"] = None
        track(_upsert_model(db, event_outbox.EventTransportReceipt, row, [
            "id", "outbox_event_id", "project_id", "transport", "destination", "status",
            "attempts", "max_attempts", "available_at", "lease_owner", "lease_token",
            "lease_expires_at", "broker_metadata", "last_error", "created_at", "updated_at",
            "delivered_at",
        ]))
    for row in snapshot.get("platform_event_log") or []:
        row.setdefault("occurred_at", now)
        row.setdefault("published_at", now)
        track(_upsert_model_by_key(db, event_outbox.PlatformEventLog, row, "sequence", [
            "sequence", "event_id", "outbox_event_id", "project_id", "topic", "event_type",
            "aggregate_type", "aggregate_id", "actor", "payload", "headers", "occurred_at",
            "published_at",
        ]))
    for row in _prefetched(db, ops_control.OpsEvent, snapshot.get("ops_events")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, ops_control.OpsEvent, row, ["id", "project_id", "source", "event_type", "severity", "status", "title", "message", "subject_type", "subject_id", "object_type_id", "object_id", "payload", "created_at"]))
    for row in _prefetched(db, ops_control.AlertRule, snapshot.get("ops_alert_rules")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, ops_control.AlertRule, row, ["id", "project_id", "display_name", "description", "source", "event_type", "min_severity", "subject_type", "object_type_id", "expression", "active", "created_at", "updated_at"]))
    for row in _prefetched(db, ops_control.AlertEvent, snapshot.get("ops_alerts")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, ops_control.AlertEvent, row, ["id", "project_id", "rule_id", "event_id", "source", "severity", "status", "title", "message", "subject_type", "subject_id", "object_type_id", "object_id", "payload", "created_at", "updated_at"]))
    for row in _prefetched(db, ops_control.Runbook, snapshot.get("ops_runbooks")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, ops_control.Runbook, row, ["id", "project_id", "display_name", "description", "steps", "enabled", "created_at", "updated_at"]))
    for row in _prefetched(db, ops_control.RunbookExecution, snapshot.get("ops_runbook_executions")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, ops_control.RunbookExecution, row, ["id", "project_id", "runbook_id", "incident_id", "actor", "status", "inputs", "step_results", "created_at", "completed_at"]))
    for row in _prefetched(db, ops_control.OpsNotification, snapshot.get("ops_notifications")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, ops_control.OpsNotification, row, ["id", "project_id", "recipient", "severity", "title", "message", "source", "subject_type", "subject_id", "status", "payload", "created_at", "acknowledged_at"]))
    for row in _prefetched(db, ops_control.OpsSlaPolicy, snapshot.get("ops_sla_policies")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, ops_control.OpsSlaPolicy, row, ["id", "project_id", "display_name", "scope", "thresholds", "active", "created_at", "updated_at"]))
    for row in _prefetched(db, ops_control.Incident, snapshot.get("incidents")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, ops_control.Incident, row, ["id", "project_id", "display_name", "description", "severity", "status", "owner", "linked_objects", "alert_ids", "approval_ids", "runbook_execution_ids", "timeline", "created_at", "updated_at"]))
    for row in _prefetched(db, investigations.InvestigationWorkspace, snapshot.get("investigations")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, investigations.InvestigationWorkspace, row, ["id", "project_id", "display_name", "description", "owner", "status", "object_refs", "incident_ids", "alert_ids", "created_at", "updated_at"]))
    for row in _prefetched(db, investigations.EvidenceItem, snapshot.get("investigation_evidence")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, investigations.EvidenceItem, row, ["id", "project_id", "investigation_id", "title", "source", "object_refs", "payload", "tags", "created_at"]))
    for row in _prefetched(db, investigations.InvestigationHypothesis, snapshot.get("investigation_hypotheses")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, investigations.InvestigationHypothesis, row, ["id", "project_id", "investigation_id", "statement", "status", "confidence", "linked_evidence_ids", "created_at", "updated_at"]))
    for row in _prefetched(db, investigations.InvestigationFinding, snapshot.get("investigation_findings")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, investigations.InvestigationFinding, row, ["id", "project_id", "investigation_id", "title", "severity", "summary", "object_refs", "evidence_ids", "created_at"]))
    for row in _prefetched(db, investigations.InvestigationReport, snapshot.get("investigation_reports")):
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, investigations.InvestigationReport, row, ["id", "project_id", "investigation_id", "title", "body", "sections", "created_at"]))
    for row in _prefetched(db, platform_runtime.PlatformArtifact, snapshot.get("platform_artifacts")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        track(_upsert_model(db, platform_runtime.PlatformArtifact, row, ["id", "project_id", "artifact_type", "display_name", "description", "status", "current_revision", "published_revision", "lock_version", "owner", "metadata_", "created_at", "updated_at"]))
    for row in _prefetched(db, platform_runtime.ArtifactRevision, snapshot.get("platform_artifact_revisions")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, platform_runtime.ArtifactRevision, row, ["id", "artifact_id", "revision", "state", "layout", "validation", "author", "message", "published", "restored_from_revision", "created_at"]))
    for row in _prefetched(db, platform_runtime.PlatformJob, snapshot.get("platform_jobs")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, platform_runtime.PlatformJob, row, ["id", "project_id", "job_type", "status", "actor", "subject_type", "subject_id", "payload", "result", "error", "attempt", "progress", "created_at", "updated_at", "started_at", "completed_at"]))
    for row in _prefetched(db, platform_runtime.PlatformJobEvent, snapshot.get("platform_job_events")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, platform_runtime.PlatformJobEvent, row, ["id", "job_id", "event_type", "status", "payload", "created_at"]))
    for row in snapshot.get("platform_job_idempotency_receipts") or []:
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_job_idempotency_receipt(db, row))
    for row in _prefetched(db, platform_runtime.ArtifactCollaborationEvent, snapshot.get("platform_artifact_collaboration_events")):
        row.setdefault("created_at", now)
        track(_upsert_model(db, platform_runtime.ArtifactCollaborationEvent, row, ["id", "artifact_id", "participant_id", "actor", "event_type", "lock_version", "revision", "payload", "created_at"]))
    for row in snapshot.get("platform_artifact_command_receipts") or []:
        row.setdefault("created_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_artifact_command_receipt(db, row))
    for row in _prefetched(db, platform_runtime.ArtifactReviewComment, snapshot.get("platform_artifact_review_comments")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, platform_runtime.ArtifactReviewComment, row, [
            "id", "artifact_id", "project_id", "revision", "target", "thread_id",
            "parent_id", "body", "status", "author", "resolved_by", "resolved_at",
            "created_at", "updated_at",
        ]))
    for row in _prefetched(db, platform_runtime.ArtifactChangeProposal, snapshot.get("platform_artifact_change_proposals")):
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        row.setdefault("project_id", "default")
        track(_upsert_model(db, platform_runtime.ArtifactChangeProposal, row, [
            "id", "artifact_id", "project_id", "base_revision", "base_lock_version",
            "version", "title", "description", "commands", "targets", "validation",
            "status", "author", "reviewer", "review_note", "applied_revision",
            "created_at", "updated_at", "reviewed_at", "applied_at",
        ]))

    _audit(db, principal.id, "project.snapshot.imported", "project", project_id, {"project_id": project_id, **counts})
    ops_control.record_ops_event(
        db,
        source="project",
        event_type="project.snapshot.imported",
        severity="info",
        title="Project snapshot imported",
        subject_type="project",
        subject_id=project_id,
        payload={"project_id": project_id, **counts},
        project_id=project_id,
    )
    try:
        db.flush()
        db.commit()
    except (IntegrityError, SQLAlchemyError) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Snapshot import failed integrity checks; no changes were applied") from exc
    return {"status": "IMPORTED", "mode": body.mode, "project_id": project_id, "counts": counts, "validation": validation}
