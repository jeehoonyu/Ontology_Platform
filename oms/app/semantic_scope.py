"""Project boundaries for the core ontology and dataset data plane."""
from __future__ import annotations

from typing import Dict, Optional, Set, Tuple, Type, TypeVar

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

from . import models, production_auth, tenancy
from .production_auth import Principal

T = TypeVar("T")


def effective_principal(principal: Principal) -> Principal:
    """Keep direct Python callers compatible while HTTP always resolves auth dependencies."""
    return principal if isinstance(principal, Principal) else production_auth._local_principal()


def principal_id(principal: Principal) -> str:
    return effective_principal(principal).id


def assert_project(db: Session, principal: Principal, project_id: str, permission: str) -> None:
    tenancy.assert_project_permission(db, effective_principal(principal), project_id, permission)


def visible_projects(db: Session, principal: Principal, project_id: Optional[str] = None,
                     permission: str = "view") -> Optional[Set[str]]:
    """The projects a read may cover: the one named, if the caller may, else every one they reach.

    None means every project, which is what a `*` principal reaches. T2 of GOAL_TENANCY_2026-08-27.
    """
    if project_id is not None:
        assert_project(db, principal, project_id, permission)
        return {project_id}
    return tenancy.accessible_project_ids(db, effective_principal(principal), permission)


def accessible_query(db: Session, principal: Principal, model: Type[T], permission: str = "view"):
    query = db.query(model)
    projects = tenancy.accessible_project_ids(db, effective_principal(principal), permission)
    if projects is not None:
        query = query.filter(model.project_id.in_(projects)) if projects else query.filter(model.id == "__none__")
    return query


def owned_row(db: Session, principal: Principal, model: Type[T], resource_id: str,
              permission: str = "view", label: Optional[str] = None) -> T:
    row = db.get(model, resource_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"{label or model.__name__} '{resource_id}' not found")
    assert_project(db, principal, row.project_id, permission)
    return row


def object_type_project(object_type) -> str:
    """The project owning an object type, from the two places this schema records it.

    `ObjectType.project_id` is a column; `properties["__manager"]["project_id"]` is a blob
    written by the ontology generator and read as the owning project by seven modules,
    each with its own copy of the same expression. Nothing keeps the two in agreement, so
    a row can belong to different projects depending on which module reaches it -- that is
    T11 of GOAL_TENANCY_2026-08-27, and it is why threading a project into the runtime's
    object reads made a Workshop console render nothing.

    The column wins where it says anything, because it is what authorization already uses:
    `owned_row` checks it, and `POST /objects` refuses with a 409 when it disagrees with
    the object being created. Where the column was never set -- it defaults to "default" --
    a `__manager` naming a real project is the only record there is, and dropping it would
    silently move those types into the default project. So the fallback is deliberate and
    narrow, and it is here rather than in seven modules so that tightening it later is one
    edit and one decision.
    """
    column = str(getattr(object_type, "project_id", "") or "")
    named = recorded_manager_project(getattr(object_type, "properties", None))
    if column and column != "default":
        return column
    return named or column or "default"


def recorded_manager_project(properties) -> str:
    """The project the second record (`properties["__manager"]["project_id"]`) names, or "".

    This is the only place that reads it (`test_object_type_project_reads.py` holds every other
    module to that). It is a record to reconcile, not an answer: the answer is
    `object_type_project`."""
    manager = (properties or {}).get("__manager") if isinstance(properties, dict) else None
    return str(manager.get("project_id") or "") if isinstance(manager, dict) else ""


def settle_manager_project(project_id, properties, *, legacy: bool = False):
    """The column and properties an object type is stored with once its second record of the
    project, `properties["__manager"]["project_id"]`, is settled (decision D3).

    The record is dropped where it agrees with the column or names no project. Where the two
    name different projects and the column is a real project, both are kept, for an operator to
    settle: dropping either would lose what one record says. Where the column still says
    "default" and the record names a project, the row is one from before D3, which every read
    gives to that project (`object_type_project`): migration 0072 settles it with
    `legacy=True`, moving the column to the record's project; a write (`legacy=False`) leaves
    it as it is, because a write must never move a type past the checks made on its column.
    Returns (project_id, properties, conflict)."""
    manager = properties.get("__manager") if isinstance(properties, dict) else None
    if not isinstance(manager, dict) or "project_id" not in manager:
        return project_id, properties, False
    label = recorded_manager_project(properties)
    column = str(project_id or "")
    if label and label != column and column not in ("", "default"):
        return project_id, properties, True
    if label and label != "default" and column in ("", "default"):
        if not legacy:
            return project_id, properties, False
        project_id = label
    rest = {key: value for key, value in manager.items() if key != "project_id"}
    settled = {key: value for key, value in properties.items() if key != "__manager"}
    if rest:
        settled["__manager"] = rest
    return project_id or "default", settled, False


def asset_project(asset) -> str:
    """The project owning a dataset, from the two places this schema records it (T11).

    `DataAsset.project_id` is a column; `asset_schema["project_id"]` is a marker that datasets
    created before first-class project ownership carry instead, and that several writers still
    set beside the column. Four modules read the marker alone, so a dataset whose writer set
    only the column (the ontology generator's, the data plane's) was "default" to them: refused
    to its own project's models and monitors, and allowed to a default-project one. The column
    wins where it says anything, as for `object_type_project`; the marker is the fallback where
    the column was never set."""
    column = str(getattr(asset, "project_id", "") or "")
    if column and column != "default":
        return column
    return recorded_asset_project(getattr(asset, "asset_schema", None)) or column or "default"


def recorded_asset_project(asset_schema) -> str:
    """The project a dataset's legacy marker (`asset_schema["project_id"]`) names, or "".

    The only place that reads it (`test_asset_project_reads.py` holds every other module to
    that). A record to reconcile, not an answer: the answer is `asset_project`."""
    return str(asset_schema.get("project_id") or "") if isinstance(asset_schema, dict) else ""


def object_type_projects(db: Session, object_type_ids) -> Dict[str, str]:
    """`object_type_project` for many types at once: their id, project and properties only,
    read in batches of 500, in place of one object type read per caller. A type that does not
    exist is absent from the answer."""
    type_ids = sorted({str(type_id) for type_id in object_type_ids if type_id})
    projects: Dict[str, str] = {}
    for start in range(0, len(type_ids), 500):
        for row in (
            db.query(models.ObjectType.id, models.ObjectType.project_id, models.ObjectType.properties)
            .filter(models.ObjectType.id.in_(type_ids[start:start + 500]))
        ):
            projects[row.id] = object_type_project(row)
    return projects


def object_types_in(query, projects: Optional[Set[str]], batch: int = 500) -> list:
    """The ``ObjectType`` rows of ``query`` that ``object_type_project`` places in ``projects``.

    ``projects`` is what ``visible_projects`` answers: None means every project. The query is
    narrowed in SQL to the rows that can belong to those projects -- a column naming one of them,
    or a column left at "default" (or empty), whose owner the ``__manager`` record may name -- and
    streamed ``batch`` rows at a time; the second record is then read here, as everywhere else.
    So a project-scoped read touches its own project's types and the default ones, never another
    project's (R18 of GOAL_REPAIR_2026-08-23), and keeps exactly the rows the old whole-table read
    kept, in the order the table returns them."""
    if projects is not None:
        column = models.ObjectType.project_id
        query = query.filter(or_(column.in_(sorted(projects)), column.in_(("default", "")), column.is_(None)))
    return [row for row in query.yield_per(batch)
            if projects is None or object_type_project(row) in projects]


def rows_by_id(db: Session, model, ids) -> Dict[str, object]:
    """Read the ``model`` rows whose id is in ``ids``, 500 ids a query, keyed by id. A row that
    does not exist is absent from the answer. Used where a request checks many references."""
    keys = sorted({str(value) for value in ids if value})
    found: Dict[str, object] = {}
    for start in range(0, len(keys), 500):
        for row in db.query(model).filter(model.id.in_(keys[start:start + 500])).all():
            found[str(row.id)] = row
    return found


def instance_projects(object_type, project_id: str) -> Tuple[str, ...]:
    """The `ObjectInstance.project_id` values that put a row of this type in `project_id`.

    An instance's own column wins, as `object_type_project` lets a type's column win. The one
    exception is the same as there: a column left at "default" was never set, so a row of a
    type that a real project owns belongs to that project. Without it, confining a Workshop
    console's reads to its project rendered none of a legacy type's rows (T11 of
    GOAL_TENANCY_2026-08-27); with it, a row recorded in another real project stays out.
    """
    if object_type is not None and project_id != "default" and object_type_project(object_type) == project_id:
        return (project_id, "default")
    return (project_id,)


def object_type_for(db: Session, principal: Principal, object_type_id: str, permission: str = "view") -> models.ObjectType:
    return owned_row(db, principal, models.ObjectType, object_type_id, permission, "ObjectType")


def object_for(db: Session, principal: Principal, object_id: str, permission: str = "view") -> models.ObjectInstance:
    row = owned_row(db, principal, models.ObjectInstance, object_id, permission, "ObjectInstance")
    object_type = db.get(models.ObjectType, row.object_type_id)
    if not object_type or object_type.project_id != row.project_id:
        raise HTTPException(status_code=409, detail="Object instance has an invalid cross-project type reference")
    return row


def link_type_for(db: Session, principal: Principal, link_type_id: str, permission: str = "view") -> models.LinkType:
    row = owned_row(db, principal, models.LinkType, link_type_id, permission, "LinkType")
    source = db.get(models.ObjectType, row.source_object_type_id)
    target = db.get(models.ObjectType, row.target_object_type_id)
    if not source or not target or source.project_id != row.project_id or target.project_id != row.project_id:
        raise HTTPException(status_code=409, detail="Link type has an invalid cross-project object-type reference")
    return row


def link_for(db: Session, principal: Principal, link_id: str, permission: str = "view") -> models.LinkInstance:
    row = owned_row(db, principal, models.LinkInstance, link_id, permission, "LinkInstance")
    link_type = db.get(models.LinkType, row.link_type_id)
    source = db.get(models.ObjectInstance, row.source_object_id)
    target = db.get(models.ObjectInstance, row.target_object_id)
    if any(item is None or item.project_id != row.project_id for item in (link_type, source, target)):
        raise HTTPException(status_code=409, detail="Link instance has an invalid cross-project reference")
    return row


def asset_for(db: Session, principal: Principal, asset_id: str, permission: str = "view") -> models.DataAsset:
    return owned_row(db, principal, models.DataAsset, asset_id, permission, "DataAsset")


def pipeline_for(db: Session, principal: Principal, pipeline_id: str, permission: str = "view") -> models.PipelineDefinition:
    row = owned_row(db, principal, models.PipelineDefinition, pipeline_id, permission, "PipelineDefinition")
    input_asset = db.get(models.DataAsset, row.input_asset_id)
    output_asset = db.get(models.DataAsset, row.output_asset_id) if row.output_asset_id else None
    if not input_asset or input_asset.project_id != row.project_id or (output_asset and output_asset.project_id != row.project_id):
        raise HTTPException(status_code=409, detail="Pipeline has an invalid cross-project dataset reference")
    return row
