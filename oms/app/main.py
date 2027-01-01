from fastapi import FastAPI, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func
from sqlalchemy.orm import Session
from typing import Annotated, Any, Dict, List, Optional
from pathlib import Path
import time
import os

from . import action_outbox, models, models_action, object_writes, property_masking, schemas, semantic_scope, type_hierarchy
# New Foundry tool-equivalent modules (self-contained routers + ORM models).
# Importing them here registers their tables on the shared Base before create_all().
from . import workspace_routes
from . import (
    ontology_interfaces,
    ontology_versioning,
    ontology_functions,
    connectivity,
    streaming,
    stream_processing,
    schedules,
    media_sets,
    lineage,
    analytics,
    apps,
    modeling,
    observability,
    security_access,
    security_data,
    cipher,
    marketplace,
    aip_extras,
    dev_toolchain,
    notepad,
    ontology_core,
    aip_agents,
    aip_evals,
    aip_eval_runs,
    agent_versions,
    agent_traces,
    file_sources,
    aip_document,
    datasets_ext,
    workshop_runtime,
    slate_runtime,
    carbon_runtime,
    gis_ops,
    quiver_runtime,
    modeling_metrics,
    observability_checks,
    cipher_ops,
    security_propagation,
    contour_ops,
    object_explorer_ops,
    streaming_ops,
    schedules_ops,
    marketplace_ops,
    osdk_ops,
    compute_ops,
    connectivity_ops,
    media_ops,
    notepad_ops,
    admin_directory,
    admin_auth,
    admin_usage,
    ontology_interfaces_ops,
    lineage_ops,
    webhooks_ops,
    vertex_ops,
    automate_ops,
    aip_content_sources,
    modeling_evaluation_ops,
    fusion_ops,
    object_views_ops,
    pipeline_builder_ops,
    classification_ops,
    autopilot_ops,
    mcp_tools,
    mcp_server,
    decision_intelligence,
    modelops,
    audit_ops,
    ops_control,
    investigations,
    reliability_ops,
    platform_core,
    asset_reliability_scenario,
    ontology_generator,
    imports_ops,
    system_hardening,
    production_auth,
    tenancy,
    ontology_packages,
    ontology_health,
    ontology_registry,
    ontology_runtime_v1,
    data_plane,
    model_gateway,
    platform_runtime,
    financial_market,
    workshop_data,
    ingestion_runtime,
    runtime_observability,
    pilot_observability,
    pilot_recovery,
    worker_control,
    connector_runtime,
    plugin_runtime,
    event_outbox,
    industrial_workflow,
    semantic_scope,
    api_v1_compat,
)
from .database import engine, get_db
from .domain_maintenance import bootstrap_maintenance_copilot, maintenance_summary
from .domain_sentinel import (
    bootstrap_sentinel_operations_graph,
    case_provenance,
    case_subgraph,
    case_timeline,
    create_case,
    create_case_finding,
    create_case_task,
    draft_case_report,
    graph_neighbors,
    ingest_evidence,
    missing_evidence,
    sentinel_summary,
    shortest_path,
    suggest_next_steps,
    summarize_case,
    visible_object as sentinel_visible_object,
    DEFAULT_PROJECT_ID as SENTINEL_PROJECT_ID,
)
from .runtime import (
    _object_to_dict,
    aggregate_object_set,
    apply_action_mutations,
    answer_assist_query,
    build_context_pack,
    build_mcp_context,
    build_object_profile,
    create_audit_log,
    decode_mgrs,
    encode_mgrs,
    evaluate_data_expectations,
    evaluate_automation,
    pipeline_step_reference_errors,
    execute_logic_blocks,
    execute_pipeline_steps,
    extract_document_intelligence,
    generate_cron_from_prompt,
    refresh_facet_counts,
    evaluate_geofence,
    evaluate_saved_object_set,
    list_aip_tool_catalog,
    now_ts,
    object_set_feature_collection,
    plan_agent_session,
    score_eval_case,
    suggest_pipeline_from_prompt,
    stable_object_id,
    query_object_set,
    render_map_layer,
    search_around_objects,
    spatial_query_objects,
    transform_notepad_text,
    validate_action_parameters,
    validate_link_instance_candidate,
    validate_object_properties,
    validate_ontology_integrity,
)
import uuid

from . import body_limits

if os.getenv("SKIP_CREATE_ALL", "0") != "1":
    models.Base.metadata.create_all(bind=engine)
    models_action.Base.metadata.create_all(bind=engine)

app = FastAPI(title="Ontology Artificial Intelligence Platform")
production_auth.validate_auth_configuration()
app.add_middleware(production_auth.ProductionAuthorizationMiddleware)
app.add_middleware(body_limits.BodyLimitMiddleware)
UI_DIR = Path(__file__).resolve().parent / "ui"
REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIST_DIR = REPO_ROOT / "frontend" / "dist"
app.mount("/ui/assets", StaticFiles(directory=str(UI_DIR)), name="ui-assets")
if FRONTEND_DIST_DIR.exists():
    app.mount("/react", StaticFiles(directory=str(FRONTEND_DIST_DIR)), name="react-assets")

# Mount the new Foundry tool-equivalent routers. Each module exposes `router`.
# Modules whose whole surface is administrative, mounted with the permission they
# require. R6 of GOAL_REPAIR_2026-08-23.
#
# Every route in these two mutates identity: POST /admin/tokens issues an API
# token with caller-chosen scopes, POST /admin/users creates a user, and
# POST /admin/roles/grant grants a role. None of them declared a permission, so
# the only gate was ProductionAuthorizationMiddleware, which returns early
# whenever AUTH_MODE is not oidc -- and the default is local, where every caller
# resolves to permissions=["*"].
#
# Mounting it here rather than on twenty signatures is deliberate and was
# available all along: nothing in this codebase used APIRouter(dependencies=...)
# or include_router(..., dependencies=...), so the mechanism was unused rather
# than unsuitable. `administer` is held by the administrator and admin roles,
# which map to "*" in ROLE_PERMISSIONS.
#
# This closes authorization, not tenancy. Several of these tables carry no
# project_id at all, so a gated route can still read across tenants; that is
# tracked separately and must not be mistaken for finished here.
ROUTER_PERMISSIONS = {
    # --- administer ------------------------------------------------------------
    "admin_auth": [Depends(production_auth.require_permission("administer"))],
    "admin_directory": [Depends(production_auth.require_permission("administer"))],
    # --- administer --------------------------------------------------------
    "cipher_ops": [Depends(production_auth.require_permission("administer"))],
    "classification_ops": [Depends(production_auth.require_permission("administer"))],
    "mcp_tools": [Depends(production_auth.require_permission("administer"))],
    "security_access": [Depends(production_auth.require_permission("administer"))],
    "security_data": [Depends(production_auth.require_permission("administer"))],
    "security_propagation": [Depends(production_auth.require_permission("administer"))],
    # --- deploy ------------------------------------------------------------
    "marketplace": [Depends(production_auth.require_permission("deploy"))],
    "marketplace_ops": [Depends(production_auth.require_permission("deploy"))],
    # --- edit --------------------------------------------------------------
    # Four routers reached the mount loop with no entry here and so with
    # `dependencies=[]`: 47 of the 71 mutating handlers the auth census still counts.
    # `dev_toolchain` alone serves 32 routes -- create a repository, commit, merge -- and
    # does not import `production_auth` at all. T7 of GOAL_TENANCY_2026-08-27.
    "automate_ops": [Depends(production_auth.require_permission("execute"))],
    "dev_toolchain": [Depends(production_auth.require_permission("edit"))],
    "lineage_ops": [Depends(production_auth.require_permission("edit"))],
    "object_views_ops": [Depends(production_auth.require_permission("edit"))],
    "aip_content_sources": [Depends(production_auth.require_permission("edit"))],
    "autopilot_ops": [Depends(production_auth.require_permission("edit"))],
    "datasets_ext": [Depends(production_auth.require_permission("edit"))],
    "fusion_ops": [Depends(production_auth.require_permission("edit"))],
    "gis_ops": [Depends(production_auth.require_permission("edit"))],
    "media_ops": [Depends(production_auth.require_permission("edit"))],
    "media_sets": [Depends(production_auth.require_permission("edit"))],
    "notepad": [Depends(production_auth.require_permission("edit"))],
    "observability": [Depends(production_auth.require_permission("edit"))],
    "ontology_interfaces": [Depends(production_auth.require_permission("edit"))],
    "ontology_interfaces_ops": [Depends(production_auth.require_permission("edit"))],
    "vertex_ops": [Depends(production_auth.require_permission("edit"))],
    # --- execute -----------------------------------------------------------
    "aip_document": [Depends(production_auth.require_permission("execute"))],
    "aip_extras": [Depends(production_auth.require_permission("execute"))],
    "analytics": [Depends(production_auth.require_permission("execute"))],
    "compute_ops": [Depends(production_auth.require_permission("execute"))],
    "ontology_functions": [Depends(production_auth.require_permission("execute"))],
    "reliability_ops": [Depends(production_auth.require_permission("execute"))],
    # --- view --------------------------------------------------------------
    "contour_ops": [Depends(production_auth.require_permission("view"))],
    "modeling_metrics": [Depends(production_auth.require_permission("view"))],
    "notepad_ops": [Depends(production_auth.require_permission("view"))],
    "observability_checks": [Depends(production_auth.require_permission("view"))],
    "osdk_ops": [Depends(production_auth.require_permission("view"))],
    "quiver_runtime": [Depends(production_auth.require_permission("view"))],
}

for _ext_module in (
    ontology_interfaces,
    ontology_versioning,
    ontology_functions,
    connectivity,
    streaming,
    stream_processing,
    schedules,
    media_sets,
    lineage,
    analytics,
    apps,
    modeling,
    observability,
    security_access,
    security_data,
    cipher,
    marketplace,
    aip_extras,
    dev_toolchain,
    notepad,
    ontology_core,
    aip_agents,
    aip_evals,
    aip_eval_runs,
    agent_versions,
    agent_traces,
    file_sources,
    aip_document,
    datasets_ext,
    workshop_runtime,
    slate_runtime,
    carbon_runtime,
    gis_ops,
    quiver_runtime,
    modeling_metrics,
    observability_checks,
    cipher_ops,
    security_propagation,
    contour_ops,
    object_explorer_ops,
    streaming_ops,
    schedules_ops,
    marketplace_ops,
    osdk_ops,
    compute_ops,
    connectivity_ops,
    media_ops,
    notepad_ops,
    admin_directory,
    admin_auth,
    admin_usage,
    ontology_interfaces_ops,
    lineage_ops,
    webhooks_ops,
    vertex_ops,
    automate_ops,
    aip_content_sources,
    modeling_evaluation_ops,
    fusion_ops,
    object_views_ops,
    pipeline_builder_ops,
    classification_ops,
    autopilot_ops,
    mcp_tools,
    mcp_server,
    decision_intelligence,
    modelops,
    audit_ops,
    ops_control,
    investigations,
    reliability_ops,
    platform_core,
    asset_reliability_scenario,
    ontology_generator,
    imports_ops,
    system_hardening,
    production_auth,
    tenancy,
    ontology_packages,
    ontology_health,
    ontology_registry,
    ontology_runtime_v1,
    data_plane,
    model_gateway,
    platform_runtime,
    financial_market,
    workshop_data,
    ingestion_runtime,
    runtime_observability,
    pilot_observability,
    pilot_recovery,
    worker_control,
    connector_runtime,
    plugin_runtime,
    event_outbox,
    industrial_workflow,
):
    app.include_router(
        _ext_module.router,
        dependencies=ROUTER_PERMISSIONS.get(_ext_module.__name__.rsplit(".", 1)[-1], []),
    )


def _not_found(resource: str, resource_id: str):
    raise HTTPException(status_code=404, detail=f"{resource} '{resource_id}' not found")


def _resource_references(value, key: str) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        if value.get(key):
            found.add(str(value[key]))
        for nested in value.values():
            found.update(_resource_references(nested, key))
    elif isinstance(value, list):
        for nested in value:
            found.update(_resource_references(nested, key))
    return found


def _assert_automation_references(db: Session, project_id: str, value) -> None:
    object_type_ids = _resource_references(value, "object_type_id")
    owning_projects = semantic_scope.object_type_projects(db, object_type_ids)
    for object_type_id in sorted(object_type_ids):
        if object_type_id not in owning_projects:
            _not_found("ObjectType", object_type_id)
        if owning_projects[object_type_id] != project_id:
            raise HTTPException(status_code=403, detail={
                "message": "Automation cannot reference an object type owned by another project",
                "project_id": project_id,
                "object_type_id": object_type_id,
            })
    action_type_ids = _resource_references(value, "action_type_id")
    actions = semantic_scope.rows_by_id(db, models.ActionType, action_type_ids)
    for action_type_id in sorted(action_type_ids):
        action = actions.get(action_type_id)
        if not action:
            _not_found("ActionType", action_type_id)
        if action.project_id != project_id:
            raise HTTPException(status_code=403, detail={
                "message": "Automation cannot reference an action type owned by another project",
                "project_id": project_id,
                "action_type_id": action_type_id,
            })


def _action_for(db: Session, action_type_id: str, principal: production_auth.Principal, permission: str) -> models.ActionType:
    action = db.get(models.ActionType, action_type_id)
    if not action:
        _not_found("ActionType", action_type_id)
    tenancy.assert_project_permission(db, principal, action.project_id, permission)
    return action


def _agent_for(db: Session, agent_id: str, principal: production_auth.Principal, permission: str) -> models.AgentDefinition:
    agent = db.get(models.AgentDefinition, agent_id)
    if not agent:
        _not_found("AgentDefinition", agent_id)
    tenancy.assert_project_permission(db, principal, agent.project_id, permission)
    if agent.model_endpoint_id:
        endpoint = db.get(models.ModelEndpoint, agent.model_endpoint_id)
        if not endpoint:
            _not_found("ModelEndpoint", agent.model_endpoint_id)
        if endpoint.project_id != agent.project_id:
            raise HTTPException(status_code=409, detail="Agent model endpoint belongs to another project")
    return agent


def _thread_for(db: Session, thread_id: str, principal: production_auth.Principal, permission: str) -> models.AIPThread:
    """An AIP thread belongs to its project; one started before migration 0058 has none and
    is reachable only by a principal who holds every project."""
    principal = semantic_scope.effective_principal(principal)
    thread = db.get(models.AIPThread, thread_id)
    if not thread:
        _not_found("AIPThread", thread_id)
    if thread.project_id is None:
        if tenancy.accessible_project_ids(db, principal, permission) is not None:
            raise HTTPException(status_code=403, detail="This thread is not assigned to a project")
        return thread
    tenancy.assert_project_permission(db, principal, thread.project_id, permission)
    return thread


def _logic_for(db: Session, logic_id: str, principal: production_auth.Principal, permission: str) -> models.LogicFunction:
    logic = db.get(models.LogicFunction, logic_id)
    if not logic:
        _not_found("LogicFunction", logic_id)
    tenancy.assert_project_permission(db, principal, logic.project_id, permission)
    return logic


def _model_endpoint_for(db: Session, endpoint_id: str, principal: production_auth.Principal, permission: str) -> models.ModelEndpoint:
    endpoint = db.get(models.ModelEndpoint, endpoint_id)
    if not endpoint:
        _not_found("ModelEndpoint", endpoint_id)
    tenancy.assert_project_permission(db, principal, endpoint.project_id, permission)
    return endpoint


def _eval_suite_for(db: Session, suite_id: str, principal: production_auth.Principal, permission: str) -> models.EvalSuite:
    suite = db.get(models.EvalSuite, suite_id)
    if not suite:
        _not_found("EvalSuite", suite_id)
    tenancy.assert_project_permission(db, principal, suite.project_id, permission)
    return suite


def _workspace_shell(legacy: bool = False):
    react_index = FRONTEND_DIST_DIR / "index.html"
    if react_index.exists() and not legacy:
        return FileResponse(react_index)
    return FileResponse(UI_DIR / "index.html")


@app.get("/workspace", include_in_schema=False)
def serve_workspace(request: Request):
    return _workspace_shell(legacy=request.query_params.get("legacy") == "1")


# The workspace views the shell serves: the app registry's ids (frontend/src/apps.json), its
# shell views (the search page and Home, GOAL_HOME H3, H4), and its legacy_only views, which only
# the legacy UI draws. The production image
# ships frontend/dist, not the registry's source, so this is a constant, and
# oms/test_workspace_registry.py holds it equal to the registry (GOAL_FOUNDATIONS A9).
WORKSPACE_VIEWS = workspace_routes.APPS | frozenset({"home", "files", "applications", "search"})


@app.get("/workspace/{view}", include_in_schema=False)
def serve_workspace_view(view: str, request: Request):
    if view not in WORKSPACE_VIEWS:
        _not_found("Workspace", view)
    return _workspace_shell(legacy=request.query_params.get("legacy") == "1")

@app.get("/api/v1")
@app.get("/")
def read_root():
    return {
        "status": "ok",
        "service": "Ontology Artificial Intelligence Platform",
        "capabilities": [
            "ontology_metadata",
            "ontology_generator",
            "runtime_object_graph",
            "object_sets",
            "saved_object_sets",
            "search_around_graph",
            "ontology_validation",
            "data_assets",
            "data_health_expectations",
            "gis_spatial_intelligence",
            "mgrs_grid_reference",
            "map_layers",
            "geojson_feature_exports",
            "geofence_evaluation",
            "pipeline_builder",
            "decision_intelligence",
            "temporal_object_timeline",
            "entity_resolution",
            "scenario_simulation",
            "modelops_workspace",
            "model_drift_monitoring",
            "model_prediction_logs",
            "ops_control_plane",
            "operational_alerts",
            "incident_runbooks",
            "investigation_graph_workspace",
            "data_quality_contracts",
            "lineage_impact_analysis",
            "deterministic_backfills",
            "unified_event_bus",
            "global_search",
            "policy_simulation",
            "shared_activity_timeline",
            "platform_graph_overview",
            "asset_reliability_command_center",
            "data_imports",
            "file_imports",
            "semantic_import_mapping",
            "import_transforms",
            "mapping_suggestions",
            "hybrid_connector_preview",
            "stream_replay",
            "react_vite_frontend",
            "ui_state_contracts",
            "pipeline_canvas_node_preview",
            "ontology_manager_workspace",
            "normalized_ontology_definitions",
            "typed_object_query_v1",
            "typed_graph_query_v1",
            "compatibility_preserving_api_v1",
            "append_only_object_change_events",
            "immutable_dataset_snapshots",
            "portable_pipeline_execution_plans",
            "provider_neutral_model_gateway",
            "asset_reliability_workflow_state",
            "validation_dashboard",
            "project_snapshot",
            "project_validation",
            "schema_health",
            "event_consistency",
            "migration_metadata",
            "scenario_report_export",
            "action_execution_with_hitl",
            "agent_studio",
            "aip_evals",
            "audit_and_lineage",
        ],
    }

# --- Object Type Endpoints ---

@app.post("/api/v1/object-types", response_model=schemas.ObjectType)
@app.post("/object-types", response_model=schemas.ObjectType)
def create_object_type(obj: schemas.ObjectTypeCreate,
                       db: Session = Depends(get_db),
                       principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, obj.project_id, "edit")
    # The type's project is its column (decision D3): a second record naming another project
    # would move it there unchecked, so it may only repeat the column.
    named = semantic_scope.recorded_manager_project(obj.properties)
    if named and named != (obj.project_id or "default"):
        raise HTTPException(status_code=403, detail=(
            f"properties.__manager.project_id names '{named}', but project_id is '{obj.project_id}'; "
            f"name the project in project_id"))
    db_obj = db.query(models.ObjectType).filter(models.ObjectType.id == obj.id).first()
    if db_obj:
        raise HTTPException(status_code=400, detail="ObjectType already exists")
    
    now = int(time.time())
    db_model = models.ObjectType(**obj.model_dump(), created_at=now, updated_at=now)
    db.add(db_model)
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="ontology.object_type.created",
        subject_type="object_type",
        subject_id=obj.id,
        payload=obj.model_dump(),
    )
    ontology_runtime_v1.materialize_semantic_definitions(
        db,
        project_id=obj.project_id,
        actor=semantic_scope.principal_id(principal),
        object_type_ids=[obj.id],
    )
    db.commit()
    db.refresh(db_model)
    return db_model

@app.get("/api/v1/object-types", response_model=List[schemas.ObjectType])
@app.get("/object-types", response_model=List[schemas.ObjectType])
def list_object_types(db: Session = Depends(get_db), project_id: Optional[str] = None,
                      principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    if project_id:
        semantic_scope.assert_project(db, principal, project_id, "view")
        return db.query(models.ObjectType).filter(models.ObjectType.project_id == project_id).all()
    return semantic_scope.accessible_query(db, principal, models.ObjectType).all()


# --- Object Instance Endpoints ---

@app.post("/api/v1/objects", response_model=schemas.ObjectInstance)
@app.post("/objects", response_model=schemas.ObjectInstance)
def create_object_instance(obj: schemas.ObjectInstanceCreate,
                           db: Session = Depends(get_db),
                           principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, obj.project_id, "edit")
    object_type = semantic_scope.object_type_for(db, principal, obj.object_type_id, "edit")
    if object_type.project_id != obj.project_id:
        raise HTTPException(status_code=409, detail="Object type belongs to another project")
    if obj.source_asset_id:
        source_asset = semantic_scope.asset_for(db, principal, obj.source_asset_id, "view")
        if source_asset.project_id != obj.project_id:
            raise HTTPException(status_code=409, detail="Source dataset belongs to another project")

    object_id = obj.id or stable_object_id(obj.object_type_id, obj.properties)
    existing = db.query(models.ObjectInstance).filter(models.ObjectInstance.id == object_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="ObjectInstance already exists")

    # Enforce the configured primary-key uniqueness when the object type has a
    # profile that declares one (no profile / no PK => no enforcement, so existing
    # callers without a configured profile are unaffected).
    profile = db.query(ontology_core.ObjectTypeProfile).filter(
        ontology_core.ObjectTypeProfile.object_type_id == obj.object_type_id
    ).first()
    if profile and getattr(profile, "primary_key", None):
        pk = profile.primary_key
        pk_value = (obj.properties or {}).get(pk)
        if pk_value is not None:
            clash = next(iter(object_writes.holding_value(db, obj.object_type_id, pk, pk_value)), None)
            if clash:
                raise HTTPException(
                    status_code=409,
                    detail=f"primary key '{pk}'={pk_value!r} already exists for object type '{obj.object_type_id}'",
                )

    now = now_ts()
    # Validation moved inside the write: it now reads the schema as it stands,
    # which is the profile's once one exists, rather than the object type's own
    # column -- which stops being updated on the first property edit.
    db_model = object_writes.create_object(
        db,
        object_id=object_id,
        object_type_id=obj.object_type_id,
        project_id=obj.project_id,
        properties=obj.properties,
        source_asset_id=obj.source_asset_id,
        lineage=obj.lineage,
        actor=semantic_scope.principal_id(principal),
        event_type="ontology.object.created",
        source_type="object_api",
        source_id=object_id,
        evidence={"audit_event": "ontology.object.created", "lineage": obj.lineage},
        object_type=object_type,
        now=now,
    )
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="ontology.object.created",
        subject_type="object_instance",
        subject_id=object_id,
        payload={"project_id": obj.project_id, "object_type_id": obj.object_type_id, "lineage": obj.lineage},
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/api/v1/objects/{object_type_id}", response_model=List[schemas.ObjectInstance])
@app.get("/objects/{object_type_id}", response_model=List[schemas.ObjectInstance])
def list_object_instances(
    object_type_id: str,
    limit: Annotated[int, Query(ge=1, le=10000)] = 100,
    include_subtypes: bool = False,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    object_type = semantic_scope.object_type_for(db, principal, object_type_id, "view")
    # Opt-in (D7): the type and the types below it in the same project, by the parents a
    # package install recorded. Off, the list is the named type's alone, as before.
    type_ids = (type_hierarchy.with_subtypes(db, object_type_id, object_type.project_id)
                if include_subtypes else [object_type_id])
    rows = db.query(models.ObjectInstance).filter(
        models.ObjectInstance.object_type_id.in_(type_ids) if include_subtypes
        else models.ObjectInstance.object_type_id == object_type_id,
        models.ObjectInstance.project_id == object_type.project_id,
    ).limit(limit).all()
    mask = _object_mask(db, principal, object_type.project_id, type_ids)
    return rows if mask.empty else [mask.object(_object_to_dict(row)) for row in rows]


@app.get("/api/v1/objects/{object_type_id}/{object_id}", response_model=schemas.ObjectInstance)
@app.get("/objects/{object_type_id}/{object_id}", response_model=schemas.ObjectInstance)
def get_object_instance(object_type_id: str, object_id: str,
                        db: Session = Depends(get_db),
                        principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    db_obj = semantic_scope.object_for(db, principal, object_id, "view")
    if db_obj.object_type_id != object_type_id:
        _not_found("ObjectInstance", object_id)
    mask = _object_mask(db, principal, db_obj.project_id, [object_type_id])
    return db_obj if mask.empty else mask.object(_object_to_dict(db_obj))


@app.get("/objects/{object_type_id}/{object_id}/profile", response_model=schemas.ObjectProfileResponse)
def get_object_profile(
    object_type_id: str,
    object_id: str,
    linked_limit: Annotated[int, Query(ge=0, le=1000)] = 50,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    db_obj = semantic_scope.object_for(db, principal, object_id, "view")
    if db_obj.object_type_id != object_type_id:
        _not_found("ObjectInstance", object_id)
    try:
        profile = build_object_profile(
            db,
            object_type_id=object_type_id,
            object_id=object_id,
            project_id=db_obj.project_id,
            linked_limit=linked_limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    # The neighbours are of any type in the project.
    return _object_mask(db, principal, db_obj.project_id).profile(profile)

# --- Link Type Endpoints ---

@app.post("/api/v1/link-types", response_model=schemas.LinkType)
@app.post("/link-types", response_model=schemas.LinkType)
def create_link_type(link: schemas.LinkTypeCreate,
                     db: Session = Depends(get_db),
                     principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, link.project_id, "edit")
    db_obj = db.query(models.LinkType).filter(models.LinkType.id == link.id).first()
    if db_obj:
        raise HTTPException(status_code=400, detail="LinkType already exists")

    source = semantic_scope.object_type_for(db, principal, link.source_object_type_id, "edit")
    target = semantic_scope.object_type_for(db, principal, link.target_object_type_id, "edit")
    if source.project_id != link.project_id or target.project_id != link.project_id:
        raise HTTPException(status_code=409, detail="Link endpoints must belong to the same project")
    
    db_model = models.LinkType(**link.model_dump())
    db.add(db_model)
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="ontology.link_type.created",
        subject_type="link_type",
        subject_id=link.id,
        payload=link.model_dump(),
    )
    ontology_runtime_v1.materialize_semantic_definitions(
        db,
        project_id=link.project_id,
        actor=semantic_scope.principal_id(principal),
    )
    db.commit()
    db.refresh(db_model)
    return db_model

@app.get("/api/v1/link-types", response_model=List[schemas.LinkType])
@app.get("/link-types", response_model=List[schemas.LinkType])
def list_link_types(db: Session = Depends(get_db), project_id: Optional[str] = None,
                    principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    if project_id:
        semantic_scope.assert_project(db, principal, project_id, "view")
        return db.query(models.LinkType).filter(models.LinkType.project_id == project_id).all()
    return semantic_scope.accessible_query(db, principal, models.LinkType).all()


@app.patch("/link-types/{link_type_id}", response_model=schemas.LinkType)
def update_link_type(link_type_id: str, patch: schemas.LinkTypePatch,
                     db: Session = Depends(get_db),
                     principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    row = semantic_scope.link_type_for(db, principal, link_type_id, "edit")
    changes = patch.model_dump(exclude_unset=True)
    cardinality = changes.get("cardinality")
    if cardinality is not None and cardinality not in {"ONE_TO_ONE", "ONE_TO_MANY", "MANY_TO_MANY"}:
        raise HTTPException(status_code=422, detail="Unsupported link cardinality")
    for field in ("source_object_type_id", "target_object_type_id"):
        if field in changes:
            endpoint_type = semantic_scope.object_type_for(db, principal, changes[field], "edit")
            if endpoint_type.project_id != row.project_id:
                raise HTTPException(status_code=409, detail="Link endpoints must belong to the same project")
    for field, value in changes.items():
        setattr(row, field, value)
    create_audit_log(db, actor=semantic_scope.principal_id(principal), event_type="ontology.link_type.updated", subject_type="link_type", subject_id=link_type_id, payload={"project_id": row.project_id, **changes})
    ontology_runtime_v1.materialize_semantic_definitions(
        db,
        project_id=row.project_id,
        actor=semantic_scope.principal_id(principal),
    )
    db.commit()
    db.refresh(row)
    return row


@app.post("/api/v1/links", response_model=schemas.LinkInstance)
@app.post("/links", response_model=schemas.LinkInstance)
def create_link_instance(link: schemas.LinkInstanceCreate,
                         db: Session = Depends(get_db),
                         principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, link.project_id, "edit")
    link_type = semantic_scope.link_type_for(db, principal, link.link_type_id, "edit")
    source = semantic_scope.object_for(db, principal, link.source_object_id, "edit")
    target = semantic_scope.object_for(db, principal, link.target_object_id, "edit")
    if any(row.project_id != link.project_id for row in (link_type, source, target)):
        raise HTTPException(status_code=409, detail="Link resources must belong to the same project")

    link_id = link.id or f"{link.link_type_id}:{link.source_object_id}:{link.target_object_id}"
    existing = db.query(models.LinkInstance).filter(models.LinkInstance.id == link_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="LinkInstance already exists")

    link_errors = validate_link_instance_candidate(
        db,
        link_type=link_type,
        source=source,
        target=target,
        exclude_link_id=link_id,
    )
    if link_errors:
        raise HTTPException(status_code=422, detail=link_errors)

    db_model = models.LinkInstance(
        id=link_id,
        project_id=link.project_id,
        link_type_id=link.link_type_id,
        source_object_id=link.source_object_id,
        target_object_id=link.target_object_id,
        properties=link.properties,
        created_at=now_ts(),
    )
    db.add(db_model)
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="ontology.link.created",
        subject_type="link_instance",
        subject_id=link_id,
        payload=link.model_dump(),
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/links", response_model=List[schemas.LinkInstance])
def list_link_instances(link_type_id: Optional[str] = None, db: Session = Depends(get_db), project_id: Optional[str] = None,
                        principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    if project_id:
        semantic_scope.assert_project(db, principal, project_id, "view")
        query = db.query(models.LinkInstance).filter(models.LinkInstance.project_id == project_id)
    else:
        query = semantic_scope.accessible_query(db, principal, models.LinkInstance)
    if link_type_id:
        link_type = semantic_scope.link_type_for(db, principal, link_type_id, "view")
        query = query.filter(models.LinkInstance.link_type_id == link_type_id,
                             models.LinkInstance.project_id == link_type.project_id)
    return query.all()


# --- Property masking, R16 ---

def _object_mask(db: Session, principal: Any, project_id: str, object_type_ids: Optional[List[str]] = None) -> property_masking.PropertyMask:
    return property_masking.for_principal(db, principal, project_ids=[project_id], object_type_ids=object_type_ids)


def _spatial_mask(db: Session, principal: Any, project_id: str, object_type_id: str, geometry_field: Any, filters: Any) -> property_masking.PropertyMask:
    """A spatial read returns the geometry and filters on columns made from it, so a masked
    geometry source refuses the whole read rather than masking a value it has already used."""
    mask = _object_mask(db, principal, project_id, [object_type_id])
    mask.refuse(object_type_id, {
        "filter": property_masking.filter_fields(filters),
        "spatial": mask.geometry_masked(object_type_id, geometry_field),
    })
    return mask


def _masked_features(mask: property_masking.PropertyMask, object_type_id: str, collection: Dict[str, Any]) -> Dict[str, Any]:
    if not mask.fields(object_type_id):
        return collection
    return {**collection, "features": [
        {**feature, "properties": mask.properties(object_type_id, feature.get("properties"))}
        for feature in collection.get("features") or []
    ]}


# --- Object Set and Graph Exploration Endpoints ---

@app.post("/object-sets/search", response_model=schemas.ObjectSetResponse)
def search_object_sets(request: schemas.ObjectSetQuery,
                       db: Session = Depends(get_db),
                       principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    object_type = semantic_scope.object_type_for(db, principal, request.object_type_id, "view")
    # Opt-in (D7): the type and the types below it in the same project; the page, total and
    # cursor count the whole set, and a filter over a property masked on any of them is refused.
    type_ids = (type_hierarchy.with_subtypes(db, request.object_type_id, object_type.project_id)
                if request.include_subtypes else [request.object_type_id])
    mask = _object_mask(db, principal, object_type.project_id, type_ids)
    for type_id in type_ids:
        mask.refuse(type_id, {"filter": property_masking.filter_fields(request.filters)})
    try:
        result = query_object_set(
            db,
            object_type_id=request.object_type_id,
            project_id=object_type.project_id,
            filters=request.filters,
            limit=request.limit,
            offset=request.offset,
            cursor=request.cursor,
            with_total=request.with_total,
            include_lineage=request.include_lineage,
            **({"object_type_ids": type_ids} if request.include_subtypes else {}),
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {**result, "objects": mask.objects(result["objects"])}


@app.post("/object-sets/aggregate", response_model=schemas.ObjectSetAggregateResponse)
def aggregate_object_sets(request: schemas.ObjectSetAggregateRequest,
                          db: Session = Depends(get_db),
                          principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    object_type = semantic_scope.object_type_for(db, principal, request.object_type_id, "view")
    # Before the rollup is read: it stores each group's raw key. R16.
    _object_mask(db, principal, object_type.project_id, [request.object_type_id]).refuse(request.object_type_id, {
        "filter": property_masking.filter_fields(request.filters),
        "group_by": [request.group_by] if request.group_by else [],
        "aggregate": [metric.get("field") for metric in (request.metrics or []) if isinstance(metric, dict) and metric.get("field")],
    })
    try:
        return aggregate_object_set(
            db,
            object_type_id=request.object_type_id,
            project_id=object_type.project_id,
            filters=request.filters,
            group_by=request.group_by,
            metrics=request.metrics,
            max_rollup_age_seconds=request.max_rollup_age_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/object-sets/facets/refresh", response_model=schemas.FacetRollupRefreshResponse)
def refresh_object_set_facets(request: schemas.FacetRollupRefreshRequest,
                              db: Session = Depends(get_db),
                              principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    """Recompute the stored facet counts for one property of one object type.

    The rollup existed since migration 0040 and the read path used it whenever it
    was populated -- but nothing in this application ever populated it, so no
    deployment could reach that path and every facet read paid the exact
    aggregate. Storing counts nothing writes is a capability only on paper.

    Behind "edit" rather than "view" because it both writes stored state and
    pays a full scan of the object type. At ten million objects that is tens of
    seconds of database work, which is not something a reader should be able to
    start.
    """
    object_type = semantic_scope.object_type_for(db, principal, request.object_type_id, "edit")
    # The rollup it writes is read by every viewer of the type, and keyed by the raw value.
    _object_mask(db, principal, object_type.project_id, [request.object_type_id]).refuse(
        request.object_type_id, {"group_by": [request.field]})
    started = time.perf_counter()
    try:
        stored = refresh_facet_counts(
            db, object_type_id=request.object_type_id,
            field=request.field, project_id=object_type.project_id,
        )
    except ValueError as exc:
        # A field SQL cannot group the way Python renders it. Storing counts the
        # exact path would disagree with is worse than not storing any.
        raise HTTPException(status_code=422, detail=str(exc))
    return {**stored, "refresh_seconds": round(time.perf_counter() - started, 3)}


@app.post("/object-sets/search-around", response_model=schemas.ObjectSetSearchAroundResponse)
def search_around_object_set(request: schemas.ObjectSetSearchAroundRequest,
                             db: Session = Depends(get_db),
                             principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    seed_rows = [semantic_scope.object_for(db, principal, object_id, "view") for object_id in request.object_ids]
    project_ids = {row.project_id for row in seed_rows}
    if len(project_ids) != 1:
        raise HTTPException(status_code=409, detail="Search-around seeds must belong to one project")
    project_id = next(iter(project_ids)) if project_ids else "default"
    if request.link_type_id:
        link_type = semantic_scope.link_type_for(db, principal, request.link_type_id, "view")
        if link_type.project_id != project_id:
            raise HTTPException(status_code=409, detail="Link type belongs to another project")
    if request.target_object_type_id:
        target_type = semantic_scope.object_type_for(db, principal, request.target_object_type_id, "view")
        if target_type.project_id != project_id:
            raise HTTPException(status_code=409, detail="Target object type belongs to another project")
    try:
        result = search_around_objects(
            db,
            object_ids=request.object_ids,
            project_id=project_id,
            link_type_id=request.link_type_id,
            direction=request.direction,
            target_object_type_id=request.target_object_type_id,
            depth=request.depth,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {**result, "nodes": _object_mask(db, principal, project_id).objects(result["nodes"])}


@app.post("/object-sets/saved", response_model=schemas.SavedObjectSet)
def create_saved_object_set(request: schemas.SavedObjectSetCreate,
                            db: Session = Depends(get_db),
                            principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, request.project_id, "edit")
    existing = db.query(models.SavedObjectSet).filter(models.SavedObjectSet.id == request.id).first()
    if existing:
        raise HTTPException(status_code=400, detail="SavedObjectSet already exists")
    object_type = semantic_scope.object_type_for(db, principal, request.object_type_id, "view")
    if object_type.project_id != request.project_id:
        raise HTTPException(status_code=409, detail="Object type belongs to another project")

    now = now_ts()
    db_model = models.SavedObjectSet(
        **request.model_dump(),
        created_at=now,
        updated_at=now,
    )
    db.add(db_model)
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="object_set.saved.created",
        subject_type="saved_object_set",
        subject_id=request.id,
        payload=request.model_dump(),
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/object-sets/saved", response_model=List[schemas.SavedObjectSet])
def list_saved_object_sets(db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    return semantic_scope.accessible_query(db, principal, models.SavedObjectSet).order_by(models.SavedObjectSet.updated_at.desc()).all()


@app.get("/object-sets/saved/{object_set_id}", response_model=schemas.SavedObjectSet)
def get_saved_object_set(object_set_id: str,
                         db: Session = Depends(get_db),
                         principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    saved = semantic_scope.owned_row(db, principal, models.SavedObjectSet, object_set_id, "view", "SavedObjectSet")
    return saved


@app.get("/object-sets/saved/{object_set_id}/objects", response_model=schemas.ObjectSetResponse)
def evaluate_saved_object_set_endpoint(
    object_set_id: str,
    limit: int = 100,
    include_lineage: bool = True,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    saved = semantic_scope.owned_row(db, principal, models.SavedObjectSet, object_set_id, "view", "SavedObjectSet")
    # Which objects a filter over a masked property admits answers the filter, whoever wrote it.
    mask = _object_mask(db, principal, saved.project_id, [saved.object_type_id])
    mask.refuse(saved.object_type_id, {"filter": property_masking.filter_fields(saved.filters)})
    result = evaluate_saved_object_set(db, saved_object_set=saved, limit=limit, include_lineage=include_lineage)
    return {**result, "objects": mask.objects(result["objects"])}


@app.get("/ontology/validate", response_model=schemas.OntologyValidationResponse)
def validate_ontology(db: Session = Depends(get_db), project_id: str = "default",
                      principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    semantic_scope.assert_project(db, principal, project_id, "view")
    return validate_ontology_integrity(db, project_id=project_id)


# --- GIS and Spatial Intelligence Endpoints ---

@app.post("/gis/spatial-query", response_model=schemas.GISSpatialQueryResponse)
def query_gis_spatial_objects(request: schemas.GISSpatialQuery,
                              db: Session = Depends(get_db),
                              principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    object_type = semantic_scope.object_type_for(db, principal, request.object_type_id, "view")
    mask = _spatial_mask(db, principal, object_type.project_id, request.object_type_id, request.geometry_field, request.filters)
    try:
        result = spatial_query_objects(
            db,
            object_type_id=request.object_type_id,
            project_id=object_type.project_id,
            filters=request.filters,
            geometry_field=request.geometry_field,
            near=request.near,
            radius_meters=request.radius_meters,
            bbox=request.bbox,
            polygon=request.polygon,
            limit=request.limit,
            include_lineage=request.include_lineage,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {**result, "objects": mask.objects(result["objects"])}


@app.post("/gis/feature-collection", response_model=schemas.GISFeatureCollectionResponse)
def export_gis_feature_collection(request: schemas.GISFeatureCollectionRequest,
                                  db: Session = Depends(get_db),
                                  principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    object_type = semantic_scope.object_type_for(db, principal, request.object_type_id, "view")
    mask = _spatial_mask(db, principal, object_type.project_id, request.object_type_id, request.geometry_field, request.filters)
    try:
        collection = object_set_feature_collection(
            db,
            object_type_id=request.object_type_id,
            project_id=object_type.project_id,
            filters=request.filters,
            geometry_field=request.geometry_field,
            limit=request.limit,
            include_properties=request.include_properties,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return _masked_features(mask, request.object_type_id, collection)


@app.post("/gis/geofence/evaluate", response_model=schemas.GISGeofenceResponse)
def evaluate_gis_geofence(request: schemas.GISGeofenceRequest,
                          db: Session = Depends(get_db),
                          principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    object_type = semantic_scope.object_type_for(db, principal, request.object_type_id, "execute")
    mask = _spatial_mask(db, principal, object_type.project_id, request.object_type_id, request.geometry_field, request.filters)
    try:
        result = evaluate_geofence(
            db,
            object_type_id=request.object_type_id,
            project_id=object_type.project_id,
            geofence=request.geofence,
            bbox=request.bbox,
            filters=request.filters,
            geometry_field=request.geometry_field,
            limit=request.limit,
        )
        summary = result.get("summary", {})
        ops_control.record_ops_event(
            db,
            source="gis",
            event_type="gis.geofence.evaluated",
            severity="high" if summary.get("inside", 0) else "info",
            title=f"Geofence evaluated for {request.object_type_id}",
            subject_type="object_type",
            subject_id=request.object_type_id,
            object_type_id=request.object_type_id,
            payload={"project_id": object_type.project_id, **summary},
        )
        db.commit()
        return {**result, "inside": mask.objects(result["inside"]), "outside": mask.objects(result["outside"])}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/gis/mgrs/encode", dependencies=[Depends(production_auth.require_permission("view"))], response_model=schemas.MGRSCoordinateResponse)
def encode_gis_mgrs(request: schemas.MGRSEncodeRequest):
    try:
        return encode_mgrs(request.latitude, request.longitude, precision=request.precision)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/gis/mgrs/decode", dependencies=[Depends(production_auth.require_permission("view"))], response_model=schemas.MGRSCoordinateResponse)
def decode_gis_mgrs(request: schemas.MGRSDecodeRequest):
    try:
        return decode_mgrs(request.mgrs, center=request.center)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/gis/map-layers", response_model=schemas.MapLayerDefinition)
def create_map_layer(request: schemas.MapLayerDefinitionCreate,
                     db: Session = Depends(get_db),
                     principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, request.project_id, "edit")
    existing = db.query(models.MapLayerDefinition).filter(models.MapLayerDefinition.id == request.id).first()
    if existing:
        raise HTTPException(status_code=400, detail="MapLayerDefinition already exists")
    object_type = semantic_scope.object_type_for(db, principal, request.object_type_id, "view")
    if object_type.project_id != request.project_id:
        raise HTTPException(status_code=409, detail="Map layer object type belongs to another project")
    if request.saved_object_set_id:
        saved = semantic_scope.owned_row(db, principal, models.SavedObjectSet, request.saved_object_set_id, "view", "SavedObjectSet")
        if saved.project_id != request.project_id or saved.object_type_id != request.object_type_id:
            raise HTTPException(status_code=409, detail="Saved object set belongs to another project or object type")

    now = now_ts()
    db_model = models.MapLayerDefinition(
        **request.model_dump(),
        created_at=now,
        updated_at=now,
    )
    db.add(db_model)
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="gis.map_layer.created",
        subject_type="map_layer",
        subject_id=request.id,
        payload=request.model_dump(),
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/gis/map-layers", response_model=List[schemas.MapLayerDefinition])
def list_map_layers(db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    return semantic_scope.accessible_query(db, principal, models.MapLayerDefinition).order_by(models.MapLayerDefinition.updated_at.desc()).all()


@app.get("/gis/map-layers/{layer_id}", response_model=schemas.MapLayerDefinition)
def get_map_layer(layer_id: str,
                  db: Session = Depends(get_db),
                  principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    layer = semantic_scope.owned_row(db, principal, models.MapLayerDefinition, layer_id, "view", "MapLayerDefinition")
    return layer


@app.get("/gis/map-layers/{layer_id}/features", response_model=schemas.MapLayerFeatureCollectionResponse)
def render_gis_map_layer(layer_id: str, limit: int = 1000,
                         db: Session = Depends(get_db),
                         principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    layer = semantic_scope.owned_row(db, principal, models.MapLayerDefinition, layer_id, "view", "MapLayerDefinition")
    try:
        collection = render_map_layer(db, layer=layer, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    # The layer resolves its type and filters through its saved set, so they are read back
    # from what it rendered; nothing reaches the caller before the refusal.
    resolved = collection["layer"]
    mask = _spatial_mask(db, principal, layer.project_id, resolved["object_type_id"], resolved["geometry_field"], resolved["filters"])
    return _masked_features(mask, resolved["object_type_id"], collection)

# --- Action Type Endpoints ---

@app.post("/api/v1/action-types", response_model=schemas.ActionType)
@app.post("/action-types", response_model=schemas.ActionType)
def create_action_type(
    action: schemas.ActionTypeCreate,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("edit")),
):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    tenancy.assert_project_permission(db, principal, action.project_id, "edit")
    _assert_automation_references(db, action.project_id, action.rules)
    db_obj = db.query(models.ActionType).filter(models.ActionType.id == action.id).first()
    if db_obj:
        raise HTTPException(status_code=400, detail="ActionType already exists")
    
    db_model = models.ActionType(**action.model_dump())
    db.add(db_model)
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="ontology.action_type.created",
        subject_type="action_type",
        subject_id=action.id,
        payload=action.model_dump(),
    )
    ontology_runtime_v1.materialize_semantic_definitions(
        db,
        project_id=action.project_id,
        actor=semantic_scope.principal_id(principal),
    )
    db.commit()
    db.refresh(db_model)
    return db_model

@app.get("/api/v1/action-types", response_model=List[schemas.ActionType])
@app.get("/action-types", response_model=List[schemas.ActionType])
def list_action_types(project_id: Optional[str] = None, principal: production_auth.Principal = Depends(production_auth.require_permission("view")), db: Session = Depends(get_db)):
    query = db.query(models.ActionType)
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
        query = query.filter(models.ActionType.project_id == project_id)
    else:
        accessible = tenancy.accessible_project_ids(db, principal, "view")
        if accessible is not None:
            query = query.filter(models.ActionType.project_id.in_(accessible)) if accessible else query.filter(models.ActionType.id == "__none__")
    return query.all()


@app.patch("/action-types/{action_type_id}", response_model=schemas.ActionType)
def update_action_type(action_type_id: str, patch: schemas.ActionTypePatch, principal: production_auth.Principal = Depends(production_auth.require_permission("edit")), db: Session = Depends(get_db)):
    row = _action_for(db, action_type_id, principal, "edit")
    changes = patch.model_dump(exclude_unset=True)
    _assert_automation_references(db, row.project_id, changes.get("rules", row.rules or {}))
    for field, value in changes.items():
        setattr(row, field, value)
    create_audit_log(db, actor=principal.id, event_type="ontology.action_type.updated", subject_type="action_type", subject_id=action_type_id, payload={"project_id": row.project_id, **changes})
    ontology_runtime_v1.materialize_semantic_definitions(
        db,
        project_id=row.project_id,
        actor=principal.id,
    )
    db.commit()
    db.refresh(row)
    return row


# --- Data Assets and Pipeline Builder ---

@app.post("/api/v1/data-assets", response_model=schemas.DataAsset)
@app.post("/data-assets", response_model=schemas.DataAsset)
def create_data_asset(asset: schemas.DataAssetCreate,
                      db: Session = Depends(get_db),
                      principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, asset.project_id, "edit")
    existing = db.query(models.DataAsset).filter(models.DataAsset.id == asset.id).first()
    if existing:
        raise HTTPException(status_code=400, detail="DataAsset already exists")

    now = now_ts()
    payload = asset.model_dump()
    payload["asset_schema"] = {**(payload.get("asset_schema") or {}), "project_id": asset.project_id}
    db_model = models.DataAsset(**payload, created_at=now, updated_at=now)
    db.add(db_model)
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="data.asset.created",
        subject_type="data_asset",
        subject_id=asset.id,
        payload={"project_id": asset.project_id, "kind": asset.kind, "record_count": len(asset.records)},
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/data-assets", response_model=List[schemas.DataAsset])
def list_data_assets(db: Session = Depends(get_db), project_id: Optional[str] = None,
                     principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    if project_id:
        semantic_scope.assert_project(db, principal, project_id, "view")
        return db.query(models.DataAsset).filter(models.DataAsset.project_id == project_id).all()
    return semantic_scope.accessible_query(db, principal, models.DataAsset).all()


@app.get("/data-assets/{asset_id}", response_model=schemas.DataAsset)
def get_data_asset(asset_id: str,
                   db: Session = Depends(get_db),
                   principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    return semantic_scope.asset_for(db, principal, asset_id, "view")


@app.post("/data-assets/{asset_id}/expectations/run", response_model=schemas.DataExpectationsResponse)
def run_data_asset_expectations(
    asset_id: str,
    request: schemas.DataExpectationsRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("execute")),
):
    asset = semantic_scope.asset_for(db, principal, asset_id, "execute")

    result = evaluate_data_expectations(asset.records or [], request.expectations)
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="data.expectations.evaluated",
        subject_type="data_asset",
        subject_id=asset_id,
        payload={"project_id": asset.project_id, "status": result["status"], "summary": result["summary"]},
    )
    ops_control.record_ops_event(
        db,
        source="data_health",
        event_type="data.expectations.evaluated",
        severity="high" if result["status"] == "FAIL" else "medium" if result["status"] == "WARN" else "info",
        title=f"Data expectations {result['status']} for {asset.display_name}",
        subject_type="data_asset",
        subject_id=asset_id,
        payload={"project_id": asset.project_id, "status": result["status"], "summary": result["summary"]},
    )
    db.commit()
    return result


@app.post("/pipelines", response_model=schemas.PipelineDefinition)
def create_pipeline(pipeline: schemas.PipelineDefinitionCreate,
                    db: Session = Depends(get_db),
                    principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, pipeline.project_id, "edit")
    existing = db.query(models.PipelineDefinition).filter(models.PipelineDefinition.id == pipeline.id).first()
    if existing:
        raise HTTPException(status_code=400, detail="PipelineDefinition already exists")

    input_asset = semantic_scope.asset_for(db, principal, pipeline.input_asset_id, "view")
    if input_asset.project_id != pipeline.project_id:
        raise HTTPException(status_code=409, detail="Pipeline input belongs to another project")
    if pipeline.output_asset_id:
        output_asset = semantic_scope.asset_for(db, principal, pipeline.output_asset_id, "view")
        if output_asset.project_id != pipeline.project_id:
            raise HTTPException(status_code=409, detail="Pipeline output belongs to another project")
    reference_errors = pipeline_step_reference_errors(db, pipeline.project_id, pipeline.steps)
    if reference_errors:
        raise HTTPException(status_code=409, detail="; ".join(reference_errors))

    now = now_ts()
    db_model = models.PipelineDefinition(**pipeline.model_dump(), created_at=now, updated_at=now)
    db.add(db_model)
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="pipeline.definition.created",
        subject_type="pipeline",
        subject_id=pipeline.id,
        payload={"project_id": pipeline.project_id, "input_asset_id": pipeline.input_asset_id, "steps": pipeline.steps},
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/pipelines", response_model=List[schemas.PipelineDefinition])
def list_pipelines(db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    return semantic_scope.accessible_query(db, principal, models.PipelineDefinition).all()


@app.post("/pipelines/{pipeline_id}/run", response_model=schemas.PipelineRun)
def run_pipeline(pipeline_id: str, actor: str = "system", db: Session = Depends(get_db),
                 principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    actor = production_auth.acting_as(principal, actor)
    pipeline = semantic_scope.pipeline_for(db, principal, pipeline_id, "execute")
    input_asset = semantic_scope.asset_for(db, principal, pipeline.input_asset_id, "view")

    run_id = str(uuid.uuid4())
    run = models.PipelineRun(
        id=run_id,
        project_id=pipeline.project_id,
        pipeline_id=pipeline.id,
        status="RUNNING",
        input_asset_id=input_asset.id,
        output_asset_id=pipeline.output_asset_id,
        records_in=len(input_asset.records or []),
        records_out=0,
        lineage={},
        metrics={},
        created_at=now_ts(),
    )
    db.add(run)
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="pipeline.run.started",
        subject_type="pipeline_run",
        subject_id=run_id,
        payload={"project_id": pipeline.project_id, "pipeline_id": pipeline.id},
    )
    ops_control.record_ops_event(
        db,
        source="pipeline",
        event_type="pipeline.run.started",
        severity="info",
        title=f"Pipeline {pipeline.display_name} started",
        subject_type="pipeline_run",
        subject_id=run_id,
        payload={"project_id": pipeline.project_id, "pipeline_id": pipeline.id, "input_asset_id": input_asset.id},
    )
    db.commit()
    db.refresh(run)

    try:
        output_records, lineage, metrics = execute_pipeline_steps(
            db,
            pipeline=pipeline,
            run_id=run_id,
            input_asset=input_asset,
        )

        output_asset_id = pipeline.output_asset_id or f"{pipeline.id}_output"
        output_asset = db.query(models.DataAsset).filter(models.DataAsset.id == output_asset_id).first()
        if output_asset and output_asset.project_id != pipeline.project_id:
            raise HTTPException(status_code=409, detail="Pipeline output identifier belongs to another project")
        if not output_asset:
            output_asset = models.DataAsset(
                id=output_asset_id,
                project_id=pipeline.project_id,
                display_name=f"{pipeline.display_name} Output",
                description=f"Materialized output of pipeline {pipeline.id}",
                kind="dataset",
                asset_schema={"project_id": pipeline.project_id},
                records=[],
                created_at=now_ts(),
                updated_at=now_ts(),
            )
            db.add(output_asset)

        output_asset.records = output_records
        output_asset.updated_at = now_ts()

        run.status = "SUCCESS"
        run.output_asset_id = output_asset.id
        run.records_out = len(output_records)
        run.lineage = lineage
        run.metrics = metrics
        run.completed_at = now_ts()
        create_audit_log(
            db,
            actor=semantic_scope.principal_id(principal),
            event_type="pipeline.run.completed",
            subject_type="pipeline_run",
            subject_id=run_id,
            payload={"project_id": pipeline.project_id, "records_out": len(output_records), "metrics": metrics},
        )
        ops_control.record_ops_event(
            db,
            source="pipeline",
            event_type="pipeline.run.completed",
            severity="info",
            title=f"Pipeline {pipeline.display_name} completed",
            subject_type="pipeline_run",
            subject_id=run_id,
            payload={"project_id": pipeline.project_id, "pipeline_id": pipeline.id, "records_out": len(output_records), "metrics": metrics},
        )
        db.commit()
        db.refresh(run)
        return run
    except Exception as exc:
        db.rollback()
        failed_run = db.query(models.PipelineRun).filter(
            models.PipelineRun.id == run_id,
            models.PipelineRun.project_id == pipeline.project_id,
        ).first()
        failed_run.status = "FAILED"
        failed_run.error = str(exc)
        failed_run.completed_at = now_ts()
        create_audit_log(
            db,
            actor=semantic_scope.principal_id(principal),
            event_type="pipeline.run.failed",
            subject_type="pipeline_run",
            subject_id=run_id,
            payload={"project_id": pipeline.project_id, "error": str(exc)},
        )
        ops_control.record_ops_event(
            db,
            source="pipeline",
            event_type="pipeline.run.failed",
            severity="high",
            title=f"Pipeline {pipeline.display_name} failed",
            subject_type="pipeline_run",
            subject_id=run_id,
            payload={"project_id": pipeline.project_id, "pipeline_id": pipeline.id, "error": str(exc)},
        )
        db.commit()
        db.refresh(failed_run)
        return failed_run


@app.get("/pipeline-runs", response_model=List[schemas.PipelineRun])
def list_pipeline_runs(pipeline_id: Optional[str] = None, db: Session = Depends(get_db),
                       principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    query = semantic_scope.accessible_query(db, principal, models.PipelineRun)
    if pipeline_id:
        pipeline = semantic_scope.pipeline_for(db, principal, pipeline_id, "view")
        query = query.filter(models.PipelineRun.pipeline_id == pipeline_id,
                             models.PipelineRun.project_id == pipeline.project_id)
    return query.order_by(models.PipelineRun.created_at.desc()).all()


# --- Model Endpoint Registry ---

@app.post("/model-endpoints", response_model=schemas.ModelEndpoint)
def create_model_endpoint(
    model_endpoint: schemas.ModelEndpointCreate,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("edit")),
):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    tenancy.assert_project_permission(db, principal, model_endpoint.project_id, "edit")
    existing = db.query(models.ModelEndpoint).filter(models.ModelEndpoint.id == model_endpoint.id).first()
    if existing:
        raise HTTPException(status_code=400, detail="ModelEndpoint already exists")
    now = now_ts()
    db_model = models.ModelEndpoint(**model_endpoint.model_dump(), created_at=now, updated_at=now)
    db.add(db_model)
    create_audit_log(
        db,
        actor=principal.id,
        event_type="model.endpoint.created",
        subject_type="model_endpoint",
        subject_id=model_endpoint.id,
        payload={"project_id": model_endpoint.project_id, "provider": model_endpoint.provider, "model_name": model_endpoint.model_name},
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/model-endpoints", response_model=List[schemas.ModelEndpoint])
def list_model_endpoints(project_id: Optional[str] = None, principal: production_auth.Principal = Depends(production_auth.require_permission("view")), db: Session = Depends(get_db)):
    query = db.query(models.ModelEndpoint)
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
        query = query.filter(models.ModelEndpoint.project_id == project_id)
    else:
        accessible = tenancy.accessible_project_ids(db, principal, "view")
        if accessible is not None:
            query = query.filter(models.ModelEndpoint.project_id.in_(accessible)) if accessible else query.filter(models.ModelEndpoint.id == "__none__")
    return query.all()

# --- Action Execution Engine ---

ACTION_IDEMPOTENCY_TTL_SECONDS = models_action.IDEMPOTENCY_TTL_SECONDS


@app.post("/api/v1/actions/execute", response_model=schemas.ActionExecutionResponse)
@app.post("/actions/execute", response_model=schemas.ActionExecutionResponse)
def execute_action(request: schemas.ActionExecutionRequest, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    action_type = _action_for(db, request.action_type_id, principal, "execute")
    # 1. Idempotency Check. A key is the project's, for a day (R11): the same key in another
    # project is a different key, and an expired one is reused as if it were new. It is read
    # before the approval, so a retry of an approved action within the day gets its first
    # result back rather than being refused as a second run.
    now = now_ts()
    existing_key = db.query(models_action.IdempotencyKey).filter(
        models_action.IdempotencyKey.project_id == action_type.project_id,
        models_action.IdempotencyKey.key == request.idempotency_key,
    ).first()
    expired_key = None
    if existing_key and existing_key.expires_at is not None and existing_key.expires_at <= now:
        expired_key, existing_key = existing_key, None

    if existing_key:
        if existing_key.action_type_id != action_type.id:
            raise HTTPException(status_code=409, detail="Idempotency key is already bound to another action")
        return schemas.ActionExecutionResponse(
            status="SUCCESS_CACHED",
            message="Action previously executed.",
            outbox_event_id=existing_key.response_payload.get("outbox_event_id") if existing_key.response_payload else None,
            mutated_object_ids=existing_key.response_payload.get("mutated_object_ids", []) if existing_key.response_payload else [],
        )
    
    # 2. Validate Action Type and parameters
    parameter_errors = validate_action_parameters(action_type, request.parameters)
    if parameter_errors:
        raise HTTPException(status_code=422, detail=parameter_errors)

    rules = action_type.rules or {}
    requires_approval = bool(
        rules.get("requires_approval")
        or rules.get("approval_required")
        or str(rules.get("risk_level", "")).lower() in {"high", "critical"}
    )

    approval = None
    if requires_approval:
        if request.approval_request_id:
            # Locked: two runs of one approval under different keys must not both see it unspent.
            approval = db.query(models_action.ApprovalRequest).filter(
                models_action.ApprovalRequest.id == request.approval_request_id
            ).with_for_update().first()
            if not approval:
                _not_found("ApprovalRequest", request.approval_request_id)
            if approval.project_id != action_type.project_id:
                raise HTTPException(status_code=403, detail="ApprovalRequest belongs to another project")
            if approval.status != models_action.ApprovalStatus.APPROVED.value:
                raise HTTPException(status_code=403, detail="ApprovalRequest is not approved")
            if approval.action_type_id != request.action_type_id or approval.parameters != request.parameters:
                raise HTTPException(status_code=403, detail="ApprovalRequest does not match this action request")
            # An approval runs its action once. It was reusable under any new key (R11).
            if approval.consumed_at is not None:
                raise HTTPException(status_code=409, detail=(
                    f"ApprovalRequest '{approval.id}' was already executed "
                    f"(outbox event '{approval.consumed_by_outbox_event_id}'); request a new approval"))
        else:
            approval_id = str(uuid.uuid4())
            approval = models_action.ApprovalRequest(
                id=approval_id,
                project_id=action_type.project_id,
                action_type_id=request.action_type_id,
                requester=principal.id,
                parameters=request.parameters,
                status=models_action.ApprovalStatus.PENDING.value,
            )
            db.add(approval)
            create_audit_log(
                db,
                actor=principal.id,
                event_type="action.approval.requested",
                subject_type="approval_request",
                subject_id=approval_id,
                payload={"project_id": action_type.project_id, "action_type_id": request.action_type_id, "parameters": request.parameters},
            )
            ops_control.record_ops_event(
                db,
                source="action",
                event_type="action.approval.requested",
                severity="high",
                title=f"Approval requested for {request.action_type_id}",
                subject_type="approval_request",
                subject_id=approval_id,
                payload={"project_id": action_type.project_id, "action_type_id": request.action_type_id, "parameters": request.parameters},
            )
            db.commit()
            return schemas.ActionExecutionResponse(
                status="REQUIRES_APPROVAL",
                message="Action staged for human approval.",
                approval_request_id=approval_id,
            )

    # 3. Transactional Outbox Pattern: Save state mutation + external event in single transaction
    outbox_id = str(uuid.uuid4())
    
    try:
        mutated_object_ids = apply_action_mutations(
            db,
            action_type=action_type,
            parameters=request.parameters,
            actor=principal.id,
        )
        
        # Write Outbox Event for CDC to propagate to external systems
        outbox_event = models_action.OutboxEvent(
            id=outbox_id,
            project_id=action_type.project_id,
            action_type_id=request.action_type_id,
            payload={
                "parameters": request.parameters,
                "actor": principal.id,
                "mutated_object_ids": mutated_object_ids,
                "approval_request_id": request.approval_request_id,
            },
            status=models_action.ActionStatus.PENDING.value
        )
        db.add(outbox_event)
        if approval is not None:
            approval.consumed_at = now
            approval.consumed_by_outbox_event_id = outbox_id

        # Save Idempotency Key. An expired row for the same key is overwritten, not duplicated.
        response_data = {"outbox_event_id": outbox_id, "mutated_object_ids": mutated_object_ids}
        if approval is not None:
            response_data["approval_request_id"] = approval.id
        if expired_key is not None:
            expired_key.action_type_id = request.action_type_id
            expired_key.response_payload = response_data
            expired_key.created_at = now
            expired_key.expires_at = now + ACTION_IDEMPOTENCY_TTL_SECONDS
        else:
            db.add(models_action.IdempotencyKey(
                key=request.idempotency_key,
                project_id=action_type.project_id,
                action_type_id=request.action_type_id,
                response_payload=response_data,
                created_at=now,
                expires_at=now + ACTION_IDEMPOTENCY_TTL_SECONDS,
            ))

        create_audit_log(
            db,
            actor=principal.id,
            event_type="action.executed",
            subject_type="action_type",
            subject_id=request.action_type_id,
            payload={"project_id": action_type.project_id, **response_data},
        )
        executed_event = ops_control.record_ops_event(
            db,
            source="action",
            event_type="action.executed",
            severity="medium" if mutated_object_ids else "info",
            title=f"Action {request.action_type_id} executed",
            subject_type="action_type",
            subject_id=request.action_type_id,
            payload={"project_id": action_type.project_id, **response_data},
        )
        # What this action owes: the `action.executed` event pushed to each live webhook an
        # active subscription of the project points at, added by the flush that writes the
        # event. The outbox row lists them and moves as they are delivered (R8); with none it
        # is DELIVERED now. `GET /actions/outbox/{outbox_event_id}` reads it.
        db.flush()
        owed = (db.info.get("ops_event_deliveries") or {}).pop(executed_event.id, [])
        outbox_status = action_outbox.record_consumers(outbox_event, owed, now=now)

        # Atomic commit
        db.commit()
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Action execution failed: {str(e)}")
        
    return schemas.ActionExecutionResponse(
        status="SUCCESS",
        message="Action processed and outbox event queued.",
        outbox_event_id=outbox_id,
        outbox_status=outbox_status,
        approval_request_id=request.approval_request_id,
        mutated_object_ids=mutated_object_ids,
    )


@app.get("/actions/outbox/{outbox_event_id}")
def get_action_outbox_event(outbox_event_id: str, project_id: Optional[str] = None,
                            principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
                            db: Session = Depends(get_db)):
    """The execution handle `POST /actions/execute` returns: whether what the action owes went
    out (PENDING, DELIVERED or DEAD_LETTER, with each consumer and the last error), not its
    parameters. `view` in the row's project; another project's row answers as missing."""
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
    projects = tenancy.accessible_project_ids(db, principal, "view")
    query = db.query(models_action.OutboxEvent).filter(models_action.OutboxEvent.id == outbox_event_id)
    if project_id:
        query = query.filter(models_action.OutboxEvent.project_id == project_id)
    if projects is not None:
        query = query.filter(models_action.OutboxEvent.project_id.in_(sorted(projects)))
    row = query.first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Action outbox event '{outbox_event_id}' not found")
    return action_outbox.handle_dict(row)


@app.get("/approvals")
def list_approvals(status: Optional[str] = None, project_id: Optional[str] = None,
                   limit: int = Query(50, ge=1, le=500),
                   principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
                   db: Session = Depends(get_db)):
    """The newest approvals, at most `limit`, with how many match before the cut (GOAL_HOME A10a).
    Each row says whether this caller may decide it, by both of the decision route's gates, so a
    screen disables what the server would refuse."""
    Approval = models_action.ApprovalRequest
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
    query = semantic_scope.accessible_query(db, principal, Approval)
    if project_id:
        query = query.filter(Approval.project_id == project_id)
    if status:
        query = query.filter(Approval.status == status.upper())
    # Counted in the page's own statement, over every match before the LIMIT, as the inbox counts
    # (H8a): one snapshot, so the total cannot disagree with its rows. Equal times fall back to the id.
    page = query.add_columns(func.count().over()).order_by(Approval.created_at.desc(), Approval.id.desc()).limit(limit).all()
    rows = [row[0] for row in page]
    actor = semantic_scope.effective_principal(principal)
    # Both of the decision route's gates: approve everywhere, and approve in the row's project.
    approvable = tenancy.accessible_project_ids(db, actor, "approve") if actor.allows("approve") else set()
    return {"count": len(rows), "limit": limit, "total": int(page[0][1]) if page else 0,
            "approvals": [{**schemas.ApprovalRequest.model_validate(row).model_dump(),
                           "can_decide": row.status == models_action.ApprovalStatus.PENDING.value
                                         and (approvable is None or row.project_id in approvable)} for row in rows]}


@app.post("/approvals/{approval_id}/decision", response_model=schemas.ApprovalRequest)
def decide_approval(
    approval_id: str,
    decision: schemas.ApprovalDecisionRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("approve")),
):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    approval = db.query(models_action.ApprovalRequest).filter(
        models_action.ApprovalRequest.id == approval_id
    ).first()
    if not approval:
        _not_found("ApprovalRequest", approval_id)
    tenancy.assert_project_permission(db, principal, approval.project_id, "approve")
    if approval.status != models_action.ApprovalStatus.PENDING.value:
        raise HTTPException(status_code=400, detail="ApprovalRequest is already decided")

    normalized = decision.decision.upper()
    if normalized not in {
        models_action.ApprovalStatus.APPROVED.value,
        models_action.ApprovalStatus.REJECTED.value,
    }:
        raise HTTPException(status_code=422, detail="decision must be APPROVED or REJECTED")

    approval.status = normalized
    approval.reason = decision.reason
    approval.decided_at = now_ts()
    create_audit_log(
        db,
        actor=principal.id,
        event_type="action.approval.decided",
        subject_type="approval_request",
        subject_id=approval_id,
        payload={"project_id": approval.project_id, "decision": normalized, "reason": decision.reason},
    )
    ops_control.record_ops_event(
        db,
        source="action",
        event_type="action.approval.decided",
        severity="medium",
        title=f"Approval {normalized.lower()} for {approval.action_type_id}",
        subject_type="approval_request",
        subject_id=approval_id,
        payload={"project_id": approval.project_id, "decision": normalized, "reason": decision.reason, "action_type_id": approval.action_type_id},
    )
    db.commit()
    db.refresh(approval)
    return approval


# --- Agent Studio and Evals ---

@app.post("/agents", response_model=schemas.AgentDefinition)
def create_agent(
    agent: schemas.AgentDefinitionCreate,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("edit")),
):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    tenancy.assert_project_permission(db, principal, agent.project_id, "edit")
    existing = db.query(models.AgentDefinition).filter(models.AgentDefinition.id == agent.id).first()
    if existing:
        raise HTTPException(status_code=400, detail="AgentDefinition already exists")
    if agent.model_endpoint_id:
        model_endpoint = db.get(models.ModelEndpoint, agent.model_endpoint_id)
        if not model_endpoint:
            _not_found("ModelEndpoint", agent.model_endpoint_id)
        if model_endpoint.project_id != agent.project_id:
            raise HTTPException(status_code=403, detail="Agent model endpoint belongs to another project")

    owning_projects = semantic_scope.object_type_projects(db, agent.allowed_object_types)
    for object_type_id in agent.allowed_object_types:
        if str(object_type_id) not in owning_projects:
            _not_found("ObjectType", object_type_id)
        if owning_projects[str(object_type_id)] != agent.project_id:
            raise HTTPException(status_code=403, detail="Agent object type belongs to another project")
    allowed_actions = semantic_scope.rows_by_id(db, models.ActionType, agent.allowed_actions)
    for action_id in agent.allowed_actions:
        action = allowed_actions.get(str(action_id)) if action_id else None
        if not action:
            _not_found("ActionType", action_id)
        if action.project_id != agent.project_id:
            raise HTTPException(status_code=403, detail="Agent action type belongs to another project")

    now = now_ts()
    db_model = models.AgentDefinition(**agent.model_dump(), created_at=now, updated_at=now)
    db.add(db_model)
    create_audit_log(
        db,
        actor=principal.id,
        event_type="agent.definition.created",
        subject_type="agent",
        subject_id=agent.id,
        payload={"project_id": agent.project_id, "allowed_object_types": agent.allowed_object_types, "allowed_actions": agent.allowed_actions},
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/agents", response_model=List[schemas.AgentDefinition])
def list_agents(project_id: Optional[str] = None, principal: production_auth.Principal = Depends(production_auth.require_permission("view")), db: Session = Depends(get_db)):
    query = db.query(models.AgentDefinition)
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
        query = query.filter(models.AgentDefinition.project_id == project_id)
    else:
        accessible = tenancy.accessible_project_ids(db, principal, "view")
        if accessible is not None:
            query = query.filter(models.AgentDefinition.project_id.in_(accessible)) if accessible else query.filter(models.AgentDefinition.id == "__none__")
    return query.all()


@app.post("/agents/{agent_id}/sessions", response_model=schemas.AgentSession)
def run_agent_session(
    agent_id: str,
    request: schemas.AgentSessionCreate,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("execute")),
):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    agent = _agent_for(db, agent_id, principal, "execute")

    # The session holds what its caller may read, and no route but a backup reads it back. R16.
    context, plan, proposed_actions, status = plan_agent_session(
        db,
        agent=agent,
        user_prompt=request.user_prompt,
        filters=request.filters,
        max_context_objects=request.max_context_objects,
        mask=_object_mask(db, principal, agent.project_id),
    )
    session_id = str(uuid.uuid4())
    db_model = models.AgentSession(
        id=session_id,
        agent_id=agent.id,
        user_prompt=request.user_prompt,
        status=status,
        context=context,
        plan=plan,
        proposed_actions=proposed_actions,
        created_at=now_ts(),
        completed_at=now_ts(),
    )
    db.add(db_model)
    create_audit_log(
        db,
        actor=principal.id,
        event_type="agent.session.completed",
        subject_type="agent_session",
        subject_id=session_id,
        payload={"project_id": agent.project_id, "agent_id": agent.id, "status": status, "proposed_actions": proposed_actions},
    )
    ops_control.record_ops_event(
        db,
        source="agent",
        event_type="agent.session.completed",
        severity="medium" if proposed_actions else "info",
        title=f"Agent {agent.display_name} session {status}",
        subject_type="agent_session",
        subject_id=session_id,
        payload={"project_id": agent.project_id, "agent_id": agent.id, "status": status, "proposed_actions": proposed_actions},
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/agents/{agent_id}/context")
def get_agent_context(
    agent_id: str,
    limit: Annotated[int, Query(ge=1, le=100)] = 5,
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
    db: Session = Depends(get_db),
):
    agent = _agent_for(db, agent_id, principal, "view")
    return build_context_pack(db, allowed_object_types=agent.allowed_object_types or [], limit=limit, project_id=agent.project_id,
                              mask=_object_mask(db, principal, agent.project_id))


# --- AIP Tooling Surface ---

@app.get("/aip/tools", response_model=List[schemas.AIPTool])
def list_aip_tools():
    return list_aip_tool_catalog()


@app.get("/mcp/context")
def get_mcp_context(db: Session = Depends(get_db), project_id: Optional[str] = None,
                    principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    # Over the projects the caller may view, as `/object-types` reads the same rows. T2 of GOAL_TENANCY.
    return build_mcp_context(db, project_ids=semantic_scope.visible_projects(db, principal, project_id))


@app.post("/aip/assist/query", response_model=schemas.AssistResponse)
def query_assist(request: schemas.AssistRequest, db: Session = Depends(get_db),
                 principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    result = answer_assist_query(
        db,
        prompt=request.prompt,
        application_context=request.application_context,
        include_mcp_context=request.include_mcp_context,
        project_ids=semantic_scope.visible_projects(db, principal, request.project_id),
    )
    payload = {"prompt": request.prompt, "referenced_tools": result["referenced_tools"]}
    if request.project_id:
        payload["project_id"] = request.project_id
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="aip.assist.query",
        subject_type="assist",
        subject_id=str(uuid.uuid4()),
        payload=payload,
    )
    db.commit()
    return result


@app.post("/aip/pipeline-builder/generate", dependencies=[Depends(production_auth.require_permission("view"))], response_model=schemas.PipelineAssistResponse)
def generate_pipeline_assist(request: schemas.PipelineAssistRequest, db: Session = Depends(get_db)):
    result = suggest_pipeline_from_prompt(request.prompt, request.sample_fields)
    create_audit_log(
        db,
        actor="pipeline_builder_assist",
        event_type="aip.pipeline_builder.generated",
        subject_type="pipeline_assist",
        subject_id=result["suggested_name"],
        payload={"prompt": request.prompt, "steps": result["steps"]},
    )
    db.commit()
    return result


@app.post("/aip/document-intelligence/extract", dependencies=[Depends(production_auth.require_permission("view"))], response_model=schemas.DocumentExtractionResponse)
def extract_document(request: schemas.DocumentExtractionRequest, db: Session = Depends(get_db)):
    result = extract_document_intelligence(request.text, request.extraction_schema)
    create_audit_log(
        db,
        actor="document_intelligence",
        event_type="aip.document.extracted",
        subject_type="document",
        subject_id=str(uuid.uuid4()),
        payload={"fields": list(result["fields"].keys()), "entities": {k: len(v) for k, v in result["entities"].items()}},
    )
    db.commit()
    return result


@app.post("/aip/notepad/transform", dependencies=[Depends(production_auth.require_permission("view"))], response_model=schemas.NotepadTransformResponse)
def transform_notepad(request: schemas.NotepadTransformRequest, db: Session = Depends(get_db)):
    result = transform_notepad_text(
        text=request.text,
        operation=request.operation,
        instruction=request.instruction,
        target_language=request.target_language,
    )
    create_audit_log(
        db,
        actor="notepad",
        event_type="aip.notepad.transformed",
        subject_type="notepad_text",
        subject_id=str(uuid.uuid4()),
        payload={"operation": request.operation},
    )
    db.commit()
    return result


@app.post("/scheduler/generate-cron", dependencies=[Depends(production_auth.require_permission("view"))], response_model=schemas.SchedulerResponse)
def generate_scheduler_cron(request: schemas.SchedulerRequest):
    return generate_cron_from_prompt(request.prompt)


# --- Maintenance Operations Copilot Domain ---

@app.post("/domains/maintenance/bootstrap", dependencies=[Depends(production_auth.require_permission("edit"))], response_model=schemas.DomainBootstrapResponse)
def bootstrap_maintenance_domain(
    request: schemas.DomainBootstrapRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.current_principal),
):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    # The bootstrap writes its demo ontology into the default project and, when asked, runs its
    # pipelines there under a system principal, so the caller needs those rights on that project.
    tenancy.assert_project_permission(db, principal, "default", "edit")
    if request.run_pipelines:
        tenancy.assert_project_permission(db, principal, "default", "execute")
    request = request.model_copy(update={"actor": production_auth.acting_as(principal, request.actor)})
    result = bootstrap_maintenance_copilot(db, actor=request.actor)
    pipeline_runs = []
    if request.run_pipelines:
        bootstrap_principal = production_auth.Principal(
            id=request.actor,
            display_name=request.actor,
            email=None,
            roles=["system"],
            permissions=["*"],
            project_ids=["*"],
        )
        for pipeline_id in result["recommended_pipeline_order"]:
            run = run_pipeline(pipeline_id, actor=request.actor, principal=bootstrap_principal, db=db)
            pipeline_runs.append({
                "id": run.id,
                "pipeline_id": run.pipeline_id,
                "status": run.status,
                "records_in": run.records_in,
                "records_out": run.records_out,
                "metrics": run.metrics,
            })

    return {**result, "pipeline_runs": pipeline_runs}


@app.get("/domains/maintenance/summary", response_model=schemas.MaintenanceSummary)
def get_maintenance_summary(db: Session = Depends(get_db),
                            principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    return maintenance_summary(db, principal)


# --- Sentinel Operations Graph Domain ---

@app.post("/domains/sentinel/bootstrap", dependencies=[Depends(production_auth.require_permission("edit"))], response_model=schemas.SentinelBootstrapResponse)
def bootstrap_sentinel_domain(
    request: schemas.SentinelBootstrapRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.current_principal),
):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    # The Sentinel graph lives in the default project, so seeding it needs edit there too.
    tenancy.assert_project_permission(db, principal, SENTINEL_PROJECT_ID, "edit")
    request = request.model_copy(update={"actor": production_auth.acting_as(principal, request.actor)})
    return bootstrap_sentinel_operations_graph(db, actor=request.actor)


def _sentinel_scope(db: Session, principal: production_auth.Principal):
    """The projects a Sentinel read may cover and the caller's mask over them.

    Sentinel's graph reads walked every link in the database and returned each object's raw
    properties, so a case graph, a neighborhood or a path showed objects of any project and
    every sensitive value. Reads now stay inside the caller's projects and mask what they may
    not see, as the rest of the platform does.
    """
    projects = semantic_scope.visible_projects(db, principal)
    return projects, property_masking.for_principal(db, principal, project_ids=projects)


def _sentinel_case_scope(db: Session, principal: production_auth.Principal, case_id: str):
    projects, mask = _sentinel_scope(db, principal)
    case = sentinel_visible_object(db, case_id, projects)
    if case is None or case.object_type_id != "sentinel_case":
        _not_found("SentinelCase", case_id)
    return projects, mask


@app.get("/domains/sentinel/summary", response_model=schemas.SentinelSummary)
def get_sentinel_summary(db: Session = Depends(get_db),
                         principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    projects, mask = _sentinel_scope(db, principal)
    return sentinel_summary(db, projects=projects, mask=mask)


def _sentinel_write_scope(db: Session, principal: production_auth.Principal, case_id: Optional[str] = None) -> None:
    """Sentinel writes land in the default project, so they need `edit` there.

    The write routes asked only for `edit` somewhere, so a caller who could not read the
    default project created cases and attached evidence, tasks and findings to its cases.
    A case they cannot see reads as missing, as it does for the read routes.
    """
    tenancy.assert_project_permission(db, principal, SENTINEL_PROJECT_ID, "edit")
    if case_id is not None:
        _sentinel_case_scope(db, principal, case_id)


@app.post("/cases", dependencies=[Depends(production_auth.require_permission("edit"))])
def create_sentinel_case(request: schemas.SentinelCaseCreate, db: Session = Depends(get_db),
                         principal: production_auth.Principal = Depends(production_auth.current_principal)):
    _sentinel_write_scope(db, principal)
    request = request.model_copy(update={"actor": production_auth.acting_as(principal, request.actor)})
    return create_case(
        db,
        case_id=request.id,
        title=request.title,
        description=request.description,
        owner=request.owner,
        sensitivity=request.sensitivity,
        status=request.status,
        actor=request.actor,
    )


@app.get("/cases", response_model=List[schemas.ObjectInstance])
def list_sentinel_cases(limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
                        db: Session = Depends(get_db),
                        principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    """One page of the cases the caller can see, ordered by id.

    The list read every case in one query, so a long-running deployment returned
    and masked its whole case history on each call. `limit` and `offset` page it.
    """
    query = db.query(models.ObjectInstance).filter(
        models.ObjectInstance.object_type_id == "sentinel_case"
    )
    projects = semantic_scope.visible_projects(db, principal)
    if projects is not None:
        query = query.filter(models.ObjectInstance.project_id.in_(projects))
    rows = query.order_by(models.ObjectInstance.id).offset(offset).limit(limit).all()
    mask = property_masking.for_principal(db, principal, object_type_ids=["sentinel_case"])
    return rows if mask.empty else [mask.object(_object_to_dict(row)) for row in rows]


@app.get("/cases/{case_id}", response_model=schemas.ObjectInstance)
def get_sentinel_case(case_id: str, db: Session = Depends(get_db),
                      principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    case = sentinel_visible_object(db, case_id, semantic_scope.visible_projects(db, principal))
    if not case or case.object_type_id != "sentinel_case":
        _not_found("SentinelCase", case_id)
    mask = property_masking.for_principal(db, principal, object_type_ids=["sentinel_case"])
    return case if mask.empty else mask.object(_object_to_dict(case))


@app.post("/cases/{case_id}/evidence", dependencies=[Depends(production_auth.require_permission("edit"))])
def ingest_sentinel_evidence(
    case_id: str,
    request: schemas.SentinelEvidenceIngestRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.current_principal),
):
    _sentinel_write_scope(db, principal, case_id)
    request = request.model_copy(update={"actor": production_auth.acting_as(principal, request.actor)})
    try:
        return ingest_evidence(
            db,
            case_id=case_id,
            evidence_id=request.id,
            title=request.title,
            text=request.text,
            source_uri=request.source_uri,
            source_type=request.source_type,
            sensitivity=request.sensitivity,
            extraction_schema=request.extraction_schema,
            actor=request.actor,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/cases/{case_id}/tasks", dependencies=[Depends(production_auth.require_permission("edit"))])
def create_sentinel_task(
    case_id: str,
    request: schemas.SentinelTaskCreate,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.current_principal),
):
    _sentinel_write_scope(db, principal, case_id)
    request = request.model_copy(update={"actor": production_auth.acting_as(principal, request.actor)})
    return create_case_task(
        db,
        case_id=case_id,
        task_id=request.id,
        title=request.title,
        description=request.description,
        priority=request.priority,
        status=request.status,
        assignee=request.assignee,
        actor=request.actor,
    )


@app.post("/cases/{case_id}/findings", dependencies=[Depends(production_auth.require_permission("edit"))])
def create_sentinel_finding(
    case_id: str,
    request: schemas.SentinelFindingCreate,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.current_principal),
):
    _sentinel_write_scope(db, principal, case_id)
    request = request.model_copy(update={"actor": production_auth.acting_as(principal, request.actor)})
    return create_case_finding(
        db,
        case_id=case_id,
        finding_id=request.id,
        title=request.title,
        summary=request.summary,
        confidence=request.confidence,
        status=request.status,
        actor=request.actor,
    )


@app.get("/cases/{case_id}/graph")
def get_case_graph(case_id: str, depth: int = 2, db: Session = Depends(get_db),
                   principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    projects, mask = _sentinel_case_scope(db, principal, case_id)
    return case_subgraph(db, case_id=case_id, depth=depth, projects=projects, mask=mask)


@app.get("/cases/{case_id}/timeline")
def get_case_timeline(case_id: str, db: Session = Depends(get_db),
                      principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    projects, mask = _sentinel_case_scope(db, principal, case_id)
    return case_timeline(db, case_id=case_id, projects=projects, mask=mask)


@app.get("/cases/{case_id}/provenance")
def get_case_provenance(case_id: str, db: Session = Depends(get_db),
                        principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    projects, _mask = _sentinel_case_scope(db, principal, case_id)
    return case_provenance(db, case_id=case_id, projects=projects)


@app.post("/cases/{case_id}/agent/summarize", dependencies=[Depends(production_auth.require_permission("view"))])
def summarize_sentinel_case(
    case_id: str,
    request: schemas.SentinelCopilotRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    request = request.model_copy(update={"actor": production_auth.acting_as(principal, request.actor)})
    projects, mask = _sentinel_case_scope(db, principal, case_id)
    try:
        result = summarize_case(db, case_id=case_id, projects=projects, mask=mask)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    create_audit_log(
        db,
        actor=request.actor,
        event_type="sentinel.agent.summarized",
        subject_type="sentinel_case",
        subject_id=case_id,
        payload={"instruction": request.instruction},
    )
    db.commit()
    return result


@app.post("/cases/{case_id}/agent/missing-evidence", dependencies=[Depends(production_auth.require_permission("view"))])
def get_missing_sentinel_evidence(
    case_id: str,
    request: schemas.SentinelCopilotRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    request = request.model_copy(update={"actor": production_auth.acting_as(principal, request.actor)})
    projects, mask = _sentinel_case_scope(db, principal, case_id)
    result = missing_evidence(db, case_id=case_id, projects=projects)
    create_audit_log(
        db,
        actor=request.actor,
        event_type="sentinel.agent.missing_evidence",
        subject_type="sentinel_case",
        subject_id=case_id,
        payload=result,
    )
    db.commit()
    return result


@app.post("/cases/{case_id}/agent/suggest-next-steps", dependencies=[Depends(production_auth.require_permission("view"))])
def suggest_sentinel_next_steps(
    case_id: str,
    request: schemas.SentinelCopilotRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    request = request.model_copy(update={"actor": production_auth.acting_as(principal, request.actor)})
    projects, mask = _sentinel_case_scope(db, principal, case_id)
    result = suggest_next_steps(db, case_id=case_id, projects=projects)
    create_audit_log(
        db,
        actor=request.actor,
        event_type="sentinel.agent.next_steps",
        subject_type="sentinel_case",
        subject_id=case_id,
        payload=result,
    )
    db.commit()
    return result


@app.post("/cases/{case_id}/agent/draft-report", dependencies=[Depends(production_auth.require_permission("view"))])
def draft_sentinel_report(
    case_id: str,
    request: schemas.SentinelCopilotRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    request = request.model_copy(update={"actor": production_auth.acting_as(principal, request.actor)})
    projects, mask = _sentinel_case_scope(db, principal, case_id)
    try:
        return draft_case_report(db, case_id=case_id, actor=request.actor, projects=projects, mask=mask)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/graph/neighbors", dependencies=[Depends(production_auth.require_permission("view"))])
def get_graph_neighbors(request: schemas.SentinelGraphQuery, db: Session = Depends(get_db),
                        principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    projects, mask = _sentinel_scope(db, principal)
    if sentinel_visible_object(db, request.object_id, projects) is None:
        _not_found("ObjectInstance", request.object_id)
    return graph_neighbors(db, object_id=request.object_id, depth=request.depth, projects=projects, mask=mask)


@app.post("/graph/shortest-path", dependencies=[Depends(production_auth.require_permission("view"))])
def get_graph_shortest_path(request: schemas.SentinelPathQuery, db: Session = Depends(get_db),
                            principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    projects, mask = _sentinel_scope(db, principal)
    for object_id in (request.source_id, request.target_id):
        if sentinel_visible_object(db, object_id, projects) is None:
            _not_found("ObjectInstance", object_id)
    return shortest_path(
        db,
        source_id=request.source_id,
        target_id=request.target_id,
        max_depth=request.max_depth,
        projects=projects,
        mask=mask,
    )


@app.post("/threads", response_model=schemas.AIPThread)
def create_thread(request: schemas.ThreadCreate, db: Session = Depends(get_db),
                  principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, request.project_id, "edit")
    caller = semantic_scope.principal_id(principal)
    thread_id = str(uuid.uuid4())
    now = now_ts()
    db_model = models.AIPThread(
        id=thread_id,
        title=request.title,
        owner=caller,
        resources=request.resources,
        messages=[],
        created_at=now,
        updated_at=now,
        project_id=request.project_id,
    )
    db.add(db_model)
    create_audit_log(
        db,
        actor=caller,
        event_type="aip.thread.created",
        subject_type="thread",
        subject_id=thread_id,
        payload={"title": request.title, "resources": request.resources},
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/threads", response_model=List[schemas.AIPThread])
def list_threads(db: Session = Depends(get_db),
                 principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    query = db.query(models.AIPThread)
    projects = tenancy.accessible_project_ids(db, semantic_scope.effective_principal(principal), "view")
    if projects is not None:
        query = query.filter(models.AIPThread.project_id.in_(projects)) if projects else query.filter(models.AIPThread.id == "__none__")
    return query.order_by(models.AIPThread.updated_at.desc()).all()


@app.get("/threads/{thread_id}", response_model=schemas.AIPThread)
def get_thread(thread_id: str, db: Session = Depends(get_db),
               principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    return _thread_for(db, thread_id, principal, "view")


@app.post("/threads/{thread_id}/project", response_model=schemas.AIPThread)
def assign_thread_project(thread_id: str, request: schemas.ThreadProjectAssign, db: Session = Depends(get_db),
                          principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    """Move a thread to another project. The caller edits the thread and the project it moves to."""
    thread = _thread_for(db, thread_id, principal, "edit")
    semantic_scope.assert_project(db, principal, request.project_id, "edit")
    previous = thread.project_id
    thread.project_id = request.project_id
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="aip.thread.project_assigned",
        subject_type="thread",
        subject_id=thread_id,
        payload={"from": previous, "to": request.project_id, "project_id": request.project_id},
    )
    db.commit()
    db.refresh(thread)
    return thread


@app.post("/threads/{thread_id}/messages", response_model=schemas.AIPThread)
def add_thread_message(
    thread_id: str,
    request: schemas.ThreadMessageCreate,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("edit")),
):
    thread = _thread_for(db, thread_id, principal, "edit")

    messages = list(thread.messages or [])
    messages.append({
        "id": str(uuid.uuid4()),
        "role": request.role,
        "content": request.content,
        "attachments": request.attachments,
        "created_at": now_ts(),
    })

    if request.role == "user":
        assist_result = answer_assist_query(
            db,
            prompt=request.content,
            application_context=f"thread:{thread.title}",
            include_mcp_context=False,
        )
        messages.append({
            "id": str(uuid.uuid4()),
            "role": "assistant",
            "content": assist_result["answer"],
            "attachments": [{"type": "tool_references", "value": assist_result["referenced_tools"]}],
            "created_at": now_ts(),
        })

    thread.messages = messages
    thread.updated_at = now_ts()
    create_audit_log(
        db,
        actor=semantic_scope.principal_id(principal),
        event_type="aip.thread.message_added",
        subject_type="thread",
        subject_id=thread_id,
        payload={"role": request.role},
    )
    db.commit()
    db.refresh(thread)
    return thread


@app.post("/logic-functions", response_model=schemas.LogicFunction)
def create_logic_function(
    logic: schemas.LogicFunctionCreate,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("edit")),
):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    tenancy.assert_project_permission(db, principal, logic.project_id, "edit")
    _assert_automation_references(db, logic.project_id, logic.blocks)
    existing = db.query(models.LogicFunction).filter(models.LogicFunction.id == logic.id).first()
    if existing:
        raise HTTPException(status_code=400, detail="LogicFunction already exists")
    now = now_ts()
    db_model = models.LogicFunction(**logic.model_dump(), created_at=now, updated_at=now)
    db.add(db_model)
    create_audit_log(
        db,
        actor=principal.id,
        event_type="aip.logic.created",
        subject_type="logic_function",
        subject_id=logic.id,
        payload={"project_id": logic.project_id, "blocks": logic.blocks},
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/logic-functions", response_model=List[schemas.LogicFunction])
def list_logic_functions(project_id: Optional[str] = None, principal: production_auth.Principal = Depends(production_auth.require_permission("view")), db: Session = Depends(get_db)):
    query = db.query(models.LogicFunction)
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
        query = query.filter(models.LogicFunction.project_id == project_id)
    else:
        accessible = tenancy.accessible_project_ids(db, principal, "view")
        if accessible is not None:
            query = query.filter(models.LogicFunction.project_id.in_(accessible)) if accessible else query.filter(models.LogicFunction.id == "__none__")
    return query.all()


@app.post("/logic-functions/{logic_id}/run", response_model=schemas.LogicRun)
def run_logic_function(
    logic_id: str,
    request: schemas.LogicRunRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("execute")),
):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    logic = _logic_for(db, logic_id, principal, "execute")
    _assert_automation_references(db, logic.project_id, logic.blocks)

    run_id = str(uuid.uuid4())
    try:
        # The run goes back to its caller, and no route reads it back but a backup. R16.
        result = execute_logic_blocks(db, logic_function=logic, inputs=request.inputs,
                                      mask=_object_mask(db, principal, logic.project_id), principal=principal)
        status = "ACTION_PROPOSED" if result["proposed_actions"] else "SUCCESS"
        db_model = models.LogicRun(
            id=run_id,
            logic_function_id=logic.id,
            status=status,
            inputs=request.inputs,
            outputs=result["outputs"],
            trace=result["trace"],
            proposed_actions=result["proposed_actions"],
            created_at=now_ts(),
            completed_at=now_ts(),
        )
        db.add(db_model)
        create_audit_log(
            db,
            actor=principal.id,
            event_type="aip.logic.run_completed",
            subject_type="logic_run",
            subject_id=run_id,
            payload={"project_id": logic.project_id, "logic_function_id": logic.id, "status": status},
        )
        db.commit()
        db.refresh(db_model)
        return db_model
    except Exception as exc:
        db.rollback()
        db_model = models.LogicRun(
            id=run_id,
            logic_function_id=logic.id,
            status="FAILED",
            inputs=request.inputs,
            outputs={"error": str(exc)},
            trace=[],
            proposed_actions=[],
            created_at=now_ts(),
            completed_at=now_ts(),
        )
        db.add(db_model)
        db.commit()
        db.refresh(db_model)
        return db_model


# POST/GET /automations and POST /automations/{id}/run are served by automate_ops,
# which registers them first. Copies here could never be reached, so they were removed.


@app.post("/eval-suites", response_model=schemas.EvalSuite)
def create_eval_suite(
    suite: schemas.EvalSuiteCreate,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("edit")),
):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    tenancy.assert_project_permission(db, principal, suite.project_id, "edit")
    existing = db.query(models.EvalSuite).filter(models.EvalSuite.id == suite.id).first()
    if existing:
        raise HTTPException(status_code=400, detail="EvalSuite already exists")
    target_agent = db.query(models.AgentDefinition).filter(models.AgentDefinition.id == suite.target_agent_id).first()
    if not target_agent:
        _not_found("AgentDefinition", suite.target_agent_id)
    if target_agent.project_id != suite.project_id:
        raise HTTPException(status_code=403, detail="Eval suite target agent belongs to another project")
    aip_eval_runs.settings(suite.criteria, suite.cases)  # mode, iterations, objectives (N2)

    now = now_ts()
    db_model = models.EvalSuite(**suite.model_dump(), created_at=now, updated_at=now)
    db.add(db_model)
    create_audit_log(
        db,
        actor=principal.id,
        event_type="eval.suite.created",
        subject_type="eval_suite",
        subject_id=suite.id,
        payload={"project_id": suite.project_id, "target_agent_id": suite.target_agent_id, "case_count": len(suite.cases)},
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/eval-suites", response_model=List[schemas.EvalSuite])
def list_eval_suites(project_id: Optional[str] = None, principal: production_auth.Principal = Depends(production_auth.require_permission("view")), db: Session = Depends(get_db)):
    query = db.query(models.EvalSuite)
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
        query = query.filter(models.EvalSuite.project_id == project_id)
    else:
        accessible = tenancy.accessible_project_ids(db, principal, "view")
        if accessible is not None:
            query = query.filter(models.EvalSuite.project_id.in_(accessible)) if accessible else query.filter(models.EvalSuite.id == "__none__")
    return query.all()


@app.post("/eval-suites/{suite_id}/run", response_model=schemas.EvalRun)
def run_eval_suite(
    suite_id: str,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("execute")),
):
    if not isinstance(principal, production_auth.Principal):
        principal = production_auth._local_principal()
    suite = _eval_suite_for(db, suite_id, principal, "execute")
    agent = db.query(models.AgentDefinition).filter(models.AgentDefinition.id == suite.target_agent_id).first()
    if not agent:
        _not_found("AgentDefinition", suite.target_agent_id)
    if agent.project_id != suite.project_id:
        raise HTTPException(status_code=409, detail="Eval suite target agent no longer belongs to the suite project")
    run_settings = aip_eval_runs.settings(suite.criteria, suite.cases)
    if run_settings["mode"] == "model":
        return aip_eval_runs.run_model_suite(db, suite, agent, principal, run_settings)

    run_id = str(uuid.uuid4())
    results = []
    scores = []
    mask = _object_mask(db, principal, agent.project_id)
    for case in suite.cases or []:
        context, plan, proposed_actions, status = plan_agent_session(
            db,
            agent=agent,
            user_prompt=case.get("prompt", ""),
            filters=case.get("filters", {}),
            max_context_objects=int(case.get("max_context_objects", 5)),
            mask=mask,
        )
        session = models.AgentSession(
            id=str(uuid.uuid4()),
            agent_id=agent.id,
            user_prompt=case.get("prompt", ""),
            status=status,
            context=context,
            plan=plan,
            proposed_actions=proposed_actions,
            created_at=now_ts(),
            completed_at=now_ts(),
        )
        db.add(session)
        result = score_eval_case(session, case)
        results.append(result)
        scores.append(result["score"])

    score = int(sum(scores) / len(scores)) if scores else 0
    db_model = models.EvalRun(
        id=run_id,
        project_id=suite.project_id,
        suite_id=suite.id,
        status="SUCCESS",
        score=score,
        results=results,
        created_at=now_ts(),
        completed_at=now_ts(),
    )
    db.add(db_model)
    create_audit_log(
        db,
        actor=principal.id,
        event_type="eval.run.completed",
        subject_type="eval_run",
        subject_id=run_id,
        payload={"project_id": suite.project_id, "suite_id": suite.id, "score": score},
    )
    db.commit()
    db.refresh(db_model)
    return db_model


@app.get("/eval-runs", response_model=List[schemas.EvalRun])
def list_eval_runs(suite_id: Optional[str] = None, project_id: Optional[str] = None, principal: production_auth.Principal = Depends(production_auth.require_permission("view")), db: Session = Depends(get_db)):
    query = db.query(models.EvalRun)
    if suite_id:
        suite = _eval_suite_for(db, suite_id, principal, "view")
        query = query.filter(models.EvalRun.suite_id == suite_id)
        project_id = suite.project_id
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
        query = query.filter(models.EvalRun.project_id == project_id)
    else:
        accessible = tenancy.accessible_project_ids(db, principal, "view")
        if accessible is not None:
            query = query.filter(models.EvalRun.project_id.in_(accessible)) if accessible else query.filter(models.EvalRun.id == "__none__")
    masks: dict = {}
    return [aip_eval_runs.serialize(db, principal, row, masks) for row in query.order_by(models.EvalRun.created_at.desc()).all()]


@app.get("/audit-logs", response_model=List[schemas.AuditLog])
def list_audit_logs(limit: int = Query(100, ge=1, le=1000), db: Session = Depends(get_db),
                    principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    query = db.query(models_action.AuditLog).order_by(
        models_action.AuditLog.created_at.desc(), models_action.AuditLog.id.desc()
    )
    return audit_ops.readable_rows(db, principal, query, limit)


# Install compatibility aliases only after every router and locally declared
# endpoint exists. Explicit /api/v1 implementations remain authoritative.
api_v1_compat.install_api_v1_compatibility(app)
