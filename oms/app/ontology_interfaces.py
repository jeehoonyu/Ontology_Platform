"""
Foundry INTERFACES (polymorphic shared contracts) and SHARED PROPERTY TYPES.

Tables:
    shared_property_types  - reusable property definitions with base type + constraints
    ontology_interfaces    - named interface contracts that object types can implement
"""

from .database import Base, get_db
from . import models, models_action, production_auth, semantic_scope, tenancy
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import String, Integer, JSON, Boolean, Float, ForeignKey, or_
from sqlalchemy.orm import Mapped, mapped_column, Session
from pydantic import BaseModel, ConfigDict, Field
from typing import Optional, List, Any, Dict
import time, uuid

# ---------------------------------------------------------------------------
# SQLAlchemy models
# ---------------------------------------------------------------------------

def _interface_base_types() -> set:
    """Interfaces must speak the same type language as object types.

    This set was previously seven names of its own, including "geo", which no
    object type can declare -- the ontology vocabulary has geopoint and
    geoshape. An interface therefore could not express a geometry requirement
    that an object type could satisfy, which is why conformance compared
    property names and ignored types entirely.

    The legacy names are retained as aliases so interfaces created under the old
    vocabulary keep validating.
    """
    from .ontology_core import FOUNDRY_BASE_TYPES

    return set(FOUNDRY_BASE_TYPES) | LEGACY_BASE_TYPE_ALIASES.keys()


# Old interface-only names -> the ontology base type they mean.
LEGACY_BASE_TYPE_ALIASES = {"geo": "geoshape"}


def normalize_base_type(base_type: str) -> str:
    """Resolve a legacy interface type name onto the ontology vocabulary."""
    return LEGACY_BASE_TYPE_ALIASES.get(base_type, base_type)


class _ValidBaseTypes(frozenset):
    """Membership is evaluated against the live ontology vocabulary.

    Kept as a set-like object because callers do `x in VALID_BASE_TYPES` and
    `sorted(VALID_BASE_TYPES)`; resolving lazily avoids an import cycle with
    ontology_core at module load.
    """

    def __contains__(self, item):  # type: ignore[override]
        return item in _interface_base_types()

    def __iter__(self):
        return iter(sorted(_interface_base_types()))

    def __len__(self):
        return len(_interface_base_types())


VALID_BASE_TYPES = _ValidBaseTypes()


class SharedPropertyType(Base):
    """Reusable, governed property definition that can be referenced by interfaces."""
    __tablename__ = "shared_property_types"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String)
    base_type: Mapped[str] = mapped_column(String)  # string/integer/double/boolean/date/timestamp/geo
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    constraints: Mapped[dict] = mapped_column(JSON, default=dict)
    # Empty for a shared property type every project may apply, as every one was before
    # migration 0077; a project id for that project's own (C1, as interfaces in D2).
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    created_at: Mapped[int] = mapped_column(Integer)


class SptApplication(Base):
    """
    Link table tracking applications of a SharedPropertyType onto a specific
    object-type property. When a shared property type is applied, its governed
    metadata (base_type, display_name, description) is written into the target
    ObjectType.properties[property_name] and locked. Detach removes the lock.
    """
    __tablename__ = "spt_applications"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    shared_property_type_id: Mapped[str] = mapped_column(
        String, ForeignKey("shared_property_types.id"), index=True
    )
    object_type_id: Mapped[str] = mapped_column(
        String, ForeignKey("object_types.id"), index=True
    )
    property_name: Mapped[str] = mapped_column(String, index=True)
    locked: Mapped[bool] = mapped_column(Boolean, default=True)
    inherited_metadata: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer)


class OntologyInterface(Base):
    """Polymorphic shared contract that multiple object types can implement."""
    __tablename__ = "ontology_interfaces"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # {prop_name: {base_type: str, required: bool}}
    properties: Mapped[dict] = mapped_column(JSON, default=dict)
    # list of interface ids this interface extends
    extends: Mapped[list] = mapped_column(JSON, default=list)
    # The project the interface belongs to, or None for one every project shares, as every
    # interface was before decision D2 (migration 0071).
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


def interface_for(db: Session, principal: production_auth.Principal, interface_id: str,
                  permission: str = "view") -> "OntologyInterface":
    """An interface the caller may use: a shared one (no project) for anyone the route admits,
    a project's own for a caller with `permission` on that project (decision D2)."""
    row = db.get(OntologyInterface, interface_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"OntologyInterface '{interface_id}' not found")
    if row.project_id:
        semantic_scope.assert_project(db, principal, row.project_id, permission)
    return row


def visible_interfaces(db: Session, principal: production_auth.Principal, project_id: Optional[str] = None):
    """The shared interfaces, with the project's own: of the one named, if the caller may view
    it, else of every project the caller may view."""
    projects = semantic_scope.visible_projects(db, principal, project_id, "view")
    query = db.query(OntologyInterface)
    shared = OntologyInterface.project_id.is_(None)
    if projects is None:
        return query
    if not projects:
        return query.filter(shared)
    return query.filter(or_(shared, OntologyInterface.project_id.in_(sorted(projects))))


def shared_property_type_for(db: Session, principal: production_auth.Principal, spt_id: str,
                             permission: str = "view") -> "SharedPropertyType":
    """A shared property type the caller may use: one with no project for anyone the route
    admits, a project's own for a caller with `permission` on that project (C1)."""
    row = db.get(SharedPropertyType, spt_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"SharedPropertyType '{spt_id}' not found")
    if row.project_id:
        semantic_scope.assert_project(db, principal, row.project_id, permission)
    return row


def visible_shared_property_types(db: Session, principal: production_auth.Principal,
                                  project_id: Optional[str] = None):
    """The shared property types with no project, with the project's own: of the one named, if
    the caller may view it, else of every project the caller may view."""
    projects = semantic_scope.visible_projects(db, principal, project_id, "view")
    query = db.query(SharedPropertyType)
    shared = SharedPropertyType.project_id.is_(None)
    if projects is None:
        return query
    if not projects:
        return query.filter(shared)
    return query.filter(or_(shared, SharedPropertyType.project_id.in_(sorted(projects))))


def usable_from(interface, project_id: Optional[str]) -> bool:
    """Whether something of `project_id` may build on an interface or a shared property type:
    one with no project serves every project, a project's own serves only it."""
    return not interface.project_id or interface.project_id == project_id


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class SharedPropertyTypeCreate(BaseModel):
    id: Optional[str] = None
    display_name: str
    base_type: str
    description: Optional[str] = None
    constraints: Dict[str, Any] = Field(default_factory=dict)
    # Empty for a property type every project shares; a project id for that project's own (C1).
    project_id: Optional[str] = Field(default=None, max_length=200)


class SharedPropertyTypeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    display_name: str
    base_type: str
    description: Optional[str] = None
    constraints: Dict[str, Any]
    project_id: Optional[str] = None
    created_at: int


class SptApplyRequest(BaseModel):
    object_type_id: str
    property_name: str


class SptApplicationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    shared_property_type_id: str
    object_type_id: str
    property_name: str
    locked: bool
    inherited_metadata: Dict[str, Any]
    created_at: int


class InterfacePropertySpec(BaseModel):
    base_type: str
    required: bool = False


class OntologyInterfaceCreate(BaseModel):
    id: Optional[str] = None
    display_name: str
    description: Optional[str] = None
    properties: Dict[str, InterfacePropertySpec] = Field(default_factory=dict)
    extends: List[str] = Field(default_factory=list)
    # Empty for an interface every project shares; a project id for that project's own (D2).
    project_id: Optional[str] = Field(default=None, max_length=200)


class OntologyInterfaceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    display_name: str
    description: Optional[str] = None
    properties: Dict[str, Any]
    extends: List[str]
    project_id: Optional[str] = None
    created_at: int
    updated_at: int


class CheckObjectTypeRequest(BaseModel):
    object_type_id: str


class CheckObjectTypeResponse(BaseModel):
    conforms: bool
    missing: List[str]


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

router = APIRouter(tags=["ontology-interfaces"])


# ---------------------------------------------------------------------------
# Shared Property Types endpoints
# ---------------------------------------------------------------------------

@router.post("/shared-property-types", response_model=SharedPropertyTypeRead)
def create_shared_property_type(
    body: SharedPropertyTypeCreate,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("edit")),
):
    if body.base_type not in VALID_BASE_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"base_type must be one of {sorted(VALID_BASE_TYPES)}",
        )
    if body.project_id:
        semantic_scope.assert_project(db, principal, body.project_id, "edit")
    spt_id = body.id or uuid.uuid4().hex
    # An id is one namespace across projects, so a taken id is refused whoever holds it.
    if db.get(SharedPropertyType, spt_id) is not None:
        raise HTTPException(status_code=400, detail="SharedPropertyType already exists")

    row = SharedPropertyType(
        id=spt_id,
        display_name=body.display_name,
        base_type=body.base_type,
        description=body.description,
        constraints=body.constraints,
        project_id=body.project_id or None,
        created_at=int(time.time()),
    )
    db.add(row)
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex,
        actor=semantic_scope.principal_id(principal),
        event_type="ontology.shared_property_type.created",
        subject_type="shared_property_type",
        subject_id=spt_id,
        payload={"display_name": body.display_name, "base_type": body.base_type},
    ))
    db.commit()
    db.refresh(row)
    return row


@router.get("/shared-property-types", response_model=List[SharedPropertyTypeRead])
def list_shared_property_types(
    project_id: Optional[str] = None,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    return visible_shared_property_types(db, principal, project_id).order_by(
        SharedPropertyType.display_name).all()


# ---------------------------------------------------------------------------
# Shared Property Type INHERITANCE (apply / detach / consumers)
# ---------------------------------------------------------------------------

@router.post(
    "/shared-property-types/{spt_id}/apply",
    response_model=SptApplicationRead,
)
def apply_shared_property_type(
    spt_id: str,
    body: SptApplyRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(
        production_auth.require_permission("edit")),
):
    """
    Link an object-type property to a shared property type. The shared metadata
    (base_type, display_name, description) PROPAGATES into the target
    ObjectType.properties[property_name] and is LOCKED so it tracks the governed
    definition rather than a free-form per-object override.
    """
    spt = shared_property_type_for(db, principal, spt_id)

    # `object_type_id` arrives in the request body. The router's `edit` permission is a
    # tier check -- `require_permission` calls `principal.allows(...)` with no project
    # argument -- so it says nothing about whose object type this is. Unscoped, a caller
    # with `edit` in their own project rewrote another project's property schema and marked
    # it locked. T2 of GOAL_TENANCY_2026-08-27.
    ot = semantic_scope.object_type_for(db, principal, body.object_type_id, "edit")
    if not usable_from(spt, semantic_scope.object_type_project(ot)):
        raise HTTPException(
            status_code=422,
            detail=f"Shared property type '{spt_id}' belongs to project '{spt.project_id}' "
                   f"and cannot be applied to a type of another project")

    # Reject re-applying to a property that is already locked by another SPT.
    existing = db.query(SptApplication).filter(
        SptApplication.object_type_id == body.object_type_id,
        SptApplication.property_name == body.property_name,
    ).first()
    if existing and existing.shared_property_type_id != spt_id:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Property '{body.property_name}' is already locked to shared "
                f"property type '{existing.shared_property_type_id}'"
            ),
        )

    inherited = {
        "base_type": spt.base_type,
        "display_name": spt.display_name,
        "description": spt.description,
        "shared_property_type_id": spt.id,
        "locked": True,
    }

    # Propagate the inherited metadata into the object type's property schema.
    # Reassign the whole dict so SQLAlchemy detects the JSON mutation.
    props = dict(ot.properties or {})
    existing_prop = dict(props.get(body.property_name) or {})
    existing_prop.update(inherited)
    props[body.property_name] = existing_prop
    ot.properties = props
    ot.updated_at = int(time.time())

    if existing:
        app_row = existing
        app_row.locked = True
        app_row.inherited_metadata = inherited
    else:
        app_row = SptApplication(
            id=uuid.uuid4().hex,
            shared_property_type_id=spt_id,
            object_type_id=body.object_type_id,
            property_name=body.property_name,
            locked=True,
            inherited_metadata=inherited,
            created_at=int(time.time()),
        )
        db.add(app_row)

    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex,
        actor=semantic_scope.principal_id(principal),
        event_type="ontology.shared_property_type.applied",
        subject_type="shared_property_type",
        subject_id=spt_id,
        payload={
            "object_type_id": body.object_type_id,
            "property_name": body.property_name,
            "inherited_metadata": inherited,
        },
    ))
    db.commit()
    db.refresh(app_row)
    return app_row


@router.post("/shared-property-types/{spt_id}/detach")
def detach_shared_property_type(
    spt_id: str,
    body: SptApplyRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(
        production_auth.require_permission("edit")),
) -> Dict[str, Any]:
    """
    Remove the inheritance link between a shared property type and an object-type
    property. Unlocks the property (clears the lock flag + shared linkage) but
    leaves the materialized metadata in place so the property is not lost.
    """
    spt = shared_property_type_for(db, principal, spt_id)

    # The object type is checked before the application is looked up: in the other order a
    # 404 or 403 told any caller whether another project's property was locked to this type.
    ot = semantic_scope.object_type_for(db, principal, body.object_type_id, "edit")
    app_row = db.query(SptApplication).filter(
        SptApplication.shared_property_type_id == spt_id,
        SptApplication.object_type_id == body.object_type_id,
        SptApplication.property_name == body.property_name,
    ).first()
    if not app_row:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No application of shared property type '{spt_id}' found on "
                f"'{body.object_type_id}.{body.property_name}'"
            ),
        )

    if ot:
        props = dict(ot.properties or {})
        prop = props.get(body.property_name)
        if isinstance(prop, dict):
            prop = dict(prop)
            prop["locked"] = False
            prop.pop("shared_property_type_id", None)
            props[body.property_name] = prop
            ot.properties = props
            ot.updated_at = int(time.time())

    db.delete(app_row)
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex,
        actor=semantic_scope.principal_id(principal),
        event_type="ontology.shared_property_type.detached",
        subject_type="shared_property_type",
        subject_id=spt_id,
        payload={
            "object_type_id": body.object_type_id,
            "property_name": body.property_name,
        },
    ))
    db.commit()
    return {
        "detached": True,
        "shared_property_type_id": spt_id,
        "object_type_id": body.object_type_id,
        "property_name": body.property_name,
    }


@router.get(
    "/shared-property-types/{spt_id}/consumers",
    response_model=List[SptApplicationRead],
)
def list_shared_property_type_consumers(
    spt_id: str,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    """List the object-type properties inheriting from this SPT that the caller can read.

    A shared property type is shared by every project, so its consumers are other projects'
    object types; each is listed only to a caller who could read that type directly.
    """
    spt = shared_property_type_for(db, principal, spt_id)
    query = db.query(SptApplication).filter(SptApplication.shared_property_type_id == spt_id)
    projects = tenancy.accessible_project_ids(db, semantic_scope.effective_principal(principal), "view")
    if projects is not None:
        readable = db.query(models.ObjectType.id).filter(models.ObjectType.project_id.in_(projects))
        query = query.filter(SptApplication.object_type_id.in_(readable.scalar_subquery()))
    return query.order_by(SptApplication.created_at).all()


# ---------------------------------------------------------------------------
# Interfaces endpoints
# ---------------------------------------------------------------------------

@router.post("/interfaces", response_model=OntologyInterfaceRead)
def create_interface(
    body: OntologyInterfaceCreate,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("edit")),
):
    project_id = body.project_id or None
    if project_id:
        semantic_scope.assert_project(db, principal, project_id, "edit")
    iface_id = body.id or uuid.uuid4().hex
    existing = db.query(OntologyInterface).filter(OntologyInterface.id == iface_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="OntologyInterface already exists")

    # Validate extends references: each parent must be one the caller may read, and one this
    # interface's project may use -- a shared interface extends only shared ones (D2).
    for parent_id in body.extends:
        if not db.get(OntologyInterface, parent_id):
            raise HTTPException(status_code=404, detail=f"Parent interface '{parent_id}' not found")
        parent = interface_for(db, principal, parent_id, "view")
        if not usable_from(parent, project_id):
            raise HTTPException(status_code=422, detail=(
                f"Parent interface '{parent_id}' belongs to project '{parent.project_id}'; "
                + ("a shared interface may extend only shared ones" if not project_id
                   else f"an interface of '{project_id}' may extend only shared ones and its own project's")))

    # Validate property base types
    for prop_name, spec in body.properties.items():
        if spec.base_type not in VALID_BASE_TYPES:
            raise HTTPException(
                status_code=422,
                detail=f"Property '{prop_name}' has invalid base_type '{spec.base_type}'",
            )

    now = int(time.time())
    props_dict = {name: spec.model_dump() for name, spec in body.properties.items()}
    row = OntologyInterface(
        id=iface_id,
        display_name=body.display_name,
        description=body.description,
        properties=props_dict,
        extends=body.extends,
        project_id=project_id,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex,
        actor=semantic_scope.principal_id(principal),
        event_type="ontology.interface.created",
        subject_type="ontology_interface",
        subject_id=iface_id,
        payload={"display_name": body.display_name, "property_count": len(body.properties), "project_id": project_id},
    ))
    db.commit()
    db.refresh(row)
    return row


@router.get("/interfaces", response_model=List[OntologyInterfaceRead])
def list_interfaces(
    project_id: Optional[str] = Query(default=None, max_length=200),
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    """The shared interfaces and the projects' own the caller may view; with `project_id`, the
    shared ones and that project's (decision D2)."""
    return visible_interfaces(db, principal, project_id).order_by(OntologyInterface.display_name, OntologyInterface.id).all()


@router.get("/interfaces/{interface_id}", response_model=OntologyInterfaceRead)
def get_interface(
    interface_id: str,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(production_auth.require_permission("view")),
):
    return interface_for(db, principal, interface_id, "view")


@router.get("/interfaces/{interface_id}/implementers")
def list_interface_implementers(
    interface_id: str,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(
        production_auth.require_permission("view")),
) -> Dict[str, Any]:
    """Return object_type ids whose 'properties' JSON contains all interface property names."""
    iface = interface_for(db, principal, interface_id, "view")

    required_names = set((iface.properties or {}).keys())

    # This enumerated every object type in the installation and returned the ids of those
    # matching the interface -- a directory of other projects' schemas for anyone who could
    # name an interface. T2 of GOAL_TENANCY_2026-08-27.
    implementers: List[str] = []
    all_ots = semantic_scope.accessible_query(db, principal, models.ObjectType, "view").all()
    for ot in all_ots:
        ot_prop_names = set((ot.properties or {}).keys())
        if required_names.issubset(ot_prop_names):
            implementers.append(ot.id)

    return {
        "interface_id": interface_id,
        "required_property_names": sorted(required_names),
        "implementer_object_type_ids": implementers,
    }


@router.post("/interfaces/{interface_id}/check-object-type", response_model=CheckObjectTypeResponse)
def check_object_type_conformance(
    interface_id: str,
    body: CheckObjectTypeRequest,
    db: Session = Depends(get_db),
    principal: production_auth.Principal = Depends(
        production_auth.require_permission("view")),
):
    """Check whether an object type fully satisfies the interface's required properties."""
    iface = interface_for(db, principal, interface_id, "view")

    # The reply names which properties are missing and what types were declared, so an
    # unscoped lookup answered "describe this object type" for any project.
    ot = semantic_scope.object_type_for(db, principal, body.object_type_id, "view")

    ot_prop_names = set((ot.properties or {}).keys())
    # Only required properties must be present
    required_names = {
        name
        for name, spec in (iface.properties or {}).items()
        if spec.get("required", False)
    }
    # If no properties are marked required, all property names must be present
    if not required_names:
        required_names = set((iface.properties or {}).keys())

    missing = sorted(required_names - ot_prop_names)
    return CheckObjectTypeResponse(conforms=len(missing) == 0, missing=missing)
