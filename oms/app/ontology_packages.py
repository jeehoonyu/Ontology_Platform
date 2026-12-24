"""Governed, portable ontology packages with project-scoped installation."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import Integer, JSON, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import models, models_action, ontology_core, ontology_interchange, ontology_package_diff, ontology_pitfalls, pattern_rules, property_masking, property_pairs, semantic_scope, tenancy, type_hierarchy
from .database import Base, get_db
from .production_auth import Principal, require_permission

router = APIRouter(tags=["ontology_packages"])
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$")
API_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def _now() -> int:
    return int(time.time())


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


class OntologyPackage(Base):
    __tablename__ = "ontology_packages"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    organization_id: Mapped[str] = mapped_column(String, index=True)
    owning_project_id: Mapped[str] = mapped_column(String, index=True)
    display_name: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, default="DRAFT", index=True)
    current_version: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_by: Mapped[str] = mapped_column(String)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class OntologyPackageVersion(Base):
    __tablename__ = "ontology_package_versions"
    __table_args__ = (UniqueConstraint("package_id", "version", name="uq_ontology_package_version"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    package_id: Mapped[str] = mapped_column(String, index=True)
    version: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="DRAFT", index=True)
    manifest: Mapped[dict] = mapped_column(JSON, default=dict)
    checksum: Mapped[str] = mapped_column(String, index=True)
    validation: Mapped[dict] = mapped_column(JSON, default=dict)
    author: Mapped[str] = mapped_column(String)
    created_at: Mapped[int] = mapped_column(Integer)
    published_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class OntologyPackageInstallation(Base):
    __tablename__ = "ontology_package_installations"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    package_id: Mapped[str] = mapped_column(String, index=True)
    package_version_id: Mapped[str] = mapped_column(String, index=True)
    version: Mapped[str] = mapped_column(String)
    target_project_id: Mapped[str] = mapped_column(String, index=True)
    namespace: Mapped[str] = mapped_column(String, index=True)
    status: Mapped[str] = mapped_column(String, default="ACTIVE", index=True)
    installed_resources: Mapped[list] = mapped_column(JSON, default=list)
    prior_state: Mapped[list] = mapped_column(JSON, default=list)
    previous_installation_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    installed_by: Mapped[str] = mapped_column(String)
    installed_at: Mapped[int] = mapped_column(Integer)
    rolled_back_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class OntologyPackageResource(Base):
    __tablename__ = "ontology_package_resources"
    __table_args__ = (UniqueConstraint("target_project_id", "resource_type", "resource_id", name="uq_package_project_resource"),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    package_id: Mapped[str] = mapped_column(String, index=True)
    installation_id: Mapped[str] = mapped_column(String, index=True)
    target_project_id: Mapped[str] = mapped_column(String, index=True)
    namespace: Mapped[str] = mapped_column(String)
    resource_type: Mapped[str] = mapped_column(String)
    resource_id: Mapped[str] = mapped_column(String, index=True)
    source_resource_id: Mapped[str] = mapped_column(String)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class PackageCreate(BaseModel):
    id: str = Field(min_length=2, max_length=120, pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")
    organization_id: str
    owning_project_id: str
    display_name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None


class PackageVersionCreate(BaseModel):
    version: str
    manifest: Dict[str, Any]


class PackageCaptureRequest(BaseModel):
    version: str
    object_type_ids: List[str] = Field(min_length=1)
    action_type_ids: List[str] = Field(default_factory=list)
    dependencies: List[Dict[str, str]] = Field(default_factory=list)


class PackageRdfFile(BaseModel):
    format: Literal["turtle", "jsonld", "rdfxml"]
    content: str = Field(min_length=1, max_length=ontology_interchange.MAX_INPUT_BYTES)


class PackageRdfImport(BaseModel):
    version: str
    format: Literal["turtle", "jsonld", "rdfxml", "jsonschema"] = "turtle"
    content: str = Field(default="", max_length=ontology_interchange.MAX_INPUT_BYTES)
    # Or the files of a modular ontology, read as one model (I50); `content` is then left empty.
    files: List[PackageRdfFile] = Field(default_factory=list, max_length=ontology_interchange.MAX_FILES)
    # Carry the file's typed individuals as reference data of their types (I27).
    individuals_as_reference_data: bool = False


class PackagePublishRequest(BaseModel):
    expected_checksum: Optional[str] = None
    # A breaking change published under the same major version (1.x to 1.y) is refused unless
    # the publisher says so (I23).
    allow_breaking: bool = False


class PackageInstallRequest(BaseModel):
    target_project_id: str
    namespace: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    expected_checksum: Optional[str] = None
    # An upgrade that would make objects already stored fail their type's new rules is
    # refused unless the caller says it knows (I14); the preview route shows which.
    allow_invalid_objects: bool = False


def _checksum(manifest: Dict[str, Any]) -> str:
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _package(db: Session, package_id: str) -> OntologyPackage:
    row = db.get(OntologyPackage, package_id)
    if not row:
        raise HTTPException(status_code=404, detail="Ontology package not found")
    return row


def _version(db: Session, package_id: str, version: str) -> OntologyPackageVersion:
    row = db.query(OntologyPackageVersion).filter(OntologyPackageVersion.package_id == package_id, OntologyPackageVersion.version == version).first()
    if not row:
        raise HTTPException(status_code=404, detail="Ontology package version not found")
    return row


def _audit(db: Session, principal: Principal, event_type: str, subject_id: str, payload: Dict[str, Any]) -> None:
    db.add(models_action.AuditLog(id=_id("audit"), actor=principal.id, event_type=event_type, subject_type="ontology_package", subject_id=subject_id, payload=payload))


def _validate_manifest(db: Session, manifest: Dict[str, Any]) -> Dict[str, Any]:
    issues: List[Dict[str, str]] = []
    if manifest.get("schema_version") != 1:
        issues.append({"severity": "ERROR", "path": "schema_version", "message": "schema_version must be 1"})
    object_types = manifest.get("object_types") or []
    link_types = manifest.get("link_types") or []
    action_types = manifest.get("action_types") or []
    if not isinstance(object_types, list) or not isinstance(link_types, list) or not isinstance(action_types, list):
        issues.append({"severity": "ERROR", "path": "resources", "message": "Resource collections must be arrays"})
        object_types, link_types, action_types = [], [], []
    object_ids = [str(row.get("id", "")) for row in object_types if isinstance(row, dict)]
    if len(object_ids) != len(set(object_ids)):
        issues.append({"severity": "ERROR", "path": "object_types", "message": "Object type IDs must be unique"})
    # The object types of each declared, published dependency, which links and mutations may
    # name as `<package_id>:<type_id>` (I22).
    dependency_types: Dict[str, set] = {}
    for dependency in manifest.get("dependencies") or []:
        if isinstance(dependency, dict) and dependency.get("package_id") and dependency.get("version"):
            published = db.query(OntologyPackageVersion).filter(
                OntologyPackageVersion.package_id == dependency["package_id"],
                OntologyPackageVersion.version == dependency["version"],
                OntologyPackageVersion.status == "PUBLISHED",
            ).first()
            if published:
                dependency_types[str(dependency["package_id"])] = {
                    str(item.get("id")) for item in (published.manifest or {}).get("object_types") or [] if isinstance(item, dict)}

    def known_type(reference: Any) -> bool:
        package_id, type_id = split_type_reference(reference)
        if package_id is None:
            return type_id in object_ids
        return type_id in dependency_types.get(package_id, set())
    # I4 of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22: what install and the runtime would otherwise
    # take on trust. A base type the platform does not know validates every value as a
    # string or not at all; a primary key on a base type that cannot be a key cannot
    # identify an object; duplicate link or action ids install as one resource, the
    # second silently overwriting the first.
    allowed_types = ontology_core._allowed_property_types()
    for index, row in enumerate(object_types):
        if not isinstance(row, dict) or not API_NAME.match(str(row.get("id", ""))):
            issues.append({"severity": "ERROR", "path": f"object_types[{index}].id", "message": "A valid API name is required"})
            continue
        if not isinstance(row.get("properties", {}), dict):
            issues.append({"severity": "ERROR", "path": f"object_types[{index}].properties", "message": "Properties must be an object"})
            continue
        properties = row.get("properties") or {}
        for name, spec in properties.items():
            if str(name).startswith("__") or not isinstance(spec, dict):
                continue
            base_type = ontology_interchange.property_base_type(spec)
            if base_type not in allowed_types:
                issues.append({"severity": "ERROR", "path": f"object_types[{index}].properties.{name}",
                               "message": f"Unknown base type '{base_type}'"})
            pattern = spec.get("pattern")
            if pattern:
                try:
                    pattern_rules.compile_pattern(pattern, spec.get("pattern_flags"))
                except re.error:
                    issues.append({"severity": "ERROR", "path": f"object_types[{index}].properties.{name}.pattern",
                                   "message": "Pattern is not a valid regular expression"})
                except ValueError as exc:
                    issues.append({"severity": "ERROR", "path": f"object_types[{index}].properties.{name}.pattern_flags",
                                   "message": str(exc)})
            for message in property_pairs.declaration_errors(name, spec, properties):
                issues.append({"severity": "ERROR", "path": f"object_types[{index}].properties.{name}", "message": message})
        parents = row.get("parents")
        if parents is not None and (not isinstance(parents, list) or any(not isinstance(parent, str) or parent not in object_ids
                                                                          or parent == row.get("id") for parent in parents)):
            issues.append({"severity": "ERROR", "path": f"object_types[{index}].parents",
                           "message": "Parents must be a list of other object types in the package (I52)"})
        title_key = row.get("title_key")
        if title_key is not None and (not isinstance(title_key, str) or title_key not in properties):
            issues.append({"severity": "ERROR", "path": f"object_types[{index}].title_key", "message": "Title key must reference a declared property"})
        primary_key = row.get("primary_key")
        if primary_key and primary_key not in properties:
            issues.append({"severity": "ERROR", "path": f"object_types[{index}].primary_key", "message": "Primary key must reference a declared property"})
        elif primary_key and isinstance(properties.get(primary_key), dict):
            key_type = ontology_interchange.property_base_type(properties[primary_key])
            key_type = {"number": "decimal"}.get(key_type, key_type)
            if key_type not in ontology_core.PK_ALLOWED:
                issues.append({"severity": "ERROR", "path": f"object_types[{index}].primary_key",
                               "message": f"A '{key_type}' property cannot be a primary key"})
    for collection, rows in (("link_types", link_types), ("action_types", action_types)):
        ids = [str(row.get("id", "")) for row in rows if isinstance(row, dict)]
        if len(ids) != len(set(ids)):
            issues.append({"severity": "ERROR", "path": collection, "message": f"{collection.replace('_', ' ').capitalize()[:-1]} IDs must be unique"})
    for index, row in enumerate(action_types):
        if not isinstance(row, dict) or not API_NAME.match(str(row.get("id", ""))):
            issues.append({"severity": "ERROR", "path": f"action_types[{index}].id", "message": "A valid API name is required"})
            continue
        for position, mutation in enumerate((row.get("rules") or {}).get("object_mutations") or [] if isinstance(row.get("rules"), dict) else []):
            target = mutation.get("object_type_id") if isinstance(mutation, dict) else None
            if target and not known_type(target):
                issues.append({"severity": "ERROR", "path": f"action_types[{index}].rules.object_mutations[{position}]",
                               "message": f"Mutation targets object type '{target}', which this package does not contain and no declared dependency holds; once installed it would write nowhere"})
    for index, row in enumerate(link_types):
        if not isinstance(row, dict) or not API_NAME.match(str(row.get("id", ""))):
            issues.append({"severity": "ERROR", "path": f"link_types[{index}].id", "message": "A valid API name is required"})
            continue
        if not known_type(row.get("source_object_type_id")) or not known_type(row.get("target_object_type_id")):
            issues.append({"severity": "ERROR", "path": f"link_types[{index}]",
                           "message": "Link endpoints must be object types in this package, or `<package_id>:<type_id>` of a declared dependency"})

        if row.get("cardinality", "MANY_TO_MANY") not in {"ONE_TO_ONE", "ONE_TO_MANY", "MANY_TO_ONE", "MANY_TO_MANY"}:
            issues.append({"severity": "ERROR", "path": f"link_types[{index}].cardinality", "message": "Unsupported cardinality"})
    dependencies = manifest.get("dependencies") or []
    for index, dependency in enumerate(dependencies):
        if not isinstance(dependency, dict) or not dependency.get("package_id") or not dependency.get("version"):
            issues.append({"severity": "ERROR", "path": f"dependencies[{index}]", "message": "Dependency package_id and version are required"})
            continue
        # A cycle cannot form: a version may name only published versions, and a published
        # version is immutable, so nothing published can come to name a later one. A package
        # naming itself is the one loop left.
        if manifest.get("package_id") and dependency["package_id"] == manifest.get("package_id"):
            issues.append({"severity": "ERROR", "path": f"dependencies[{index}]", "message": "A package cannot depend on itself"})
            continue
        dependency_version = db.query(OntologyPackageVersion).filter(
            OntologyPackageVersion.package_id == dependency["package_id"],
            OntologyPackageVersion.version == dependency["version"],
            OntologyPackageVersion.status == "PUBLISHED",
        ).first()
        if not dependency_version:
            issues.append({"severity": "ERROR", "path": f"dependencies[{index}]", "message": "Dependency is not published"})
    issues.extend(_reference_data_issues(manifest, object_types))
    errors = sum(1 for issue in issues if issue["severity"] == "ERROR")
    return {
        "status": "PASS" if errors == 0 else "FAIL",
        "summary": {"object_types": len(object_types), "link_types": len(link_types), "action_types": len(action_types), "dependencies": len(dependencies), "errors": errors},
        "issues": issues,
        # Advice beside the verdict, never part of it (I5).
        "pitfalls": ontology_pitfalls.scan(manifest) if not errors else None,
        "validated_at": _now(),
    }


REFERENCE_ROW_LIMIT = ontology_interchange.REFERENCE_ROW_LIMIT


def _type_primary_key(item: Dict[str, Any]) -> Optional[str]:
    profile = item.get("profile") if isinstance(item.get("profile"), dict) else {}
    return item.get("primary_key") or profile.get("primary_key")


def _reference_data_issues(manifest: Dict[str, Any], object_types: List[Any]) -> List[Dict[str, str]]:
    from .runtime import validate_object_properties
    """Reference data (I24): rows of this package's own types that install with them.

    `reference_data` is a list of `{"object_type_id": <a type of this package>, "rows": [...]}`.
    Each row is the object's properties; its primary key value names it, so a type with
    reference data must declare a primary key, and no two rows of a type may share one."""
    reference = manifest.get("reference_data")
    if reference is None:
        return []
    if not isinstance(reference, list):
        return [{"severity": "ERROR", "path": "reference_data", "message": "reference_data must be an array"}]
    issues: List[Dict[str, str]] = []
    types = {str(item.get("id")): item for item in object_types if isinstance(item, dict)}
    seen_types: set = set()
    total = 0
    for index, block in enumerate(reference):
        path = f"reference_data[{index}]"
        if not isinstance(block, dict) or not isinstance(block.get("rows"), list):
            issues.append({"severity": "ERROR", "path": path, "message": "Each entry needs object_type_id and a rows array"})
            continue
        type_id = str(block.get("object_type_id") or "")
        item = types.get(type_id)
        if item is None:
            issues.append({"severity": "ERROR", "path": path, "message": f"'{type_id}' is not an object type of this package"})
            continue
        if type_id in seen_types:
            issues.append({"severity": "ERROR", "path": path, "message": f"'{type_id}' has more than one reference_data entry"})
            continue
        seen_types.add(type_id)
        key = _type_primary_key(item)
        if not key:
            issues.append({"severity": "ERROR", "path": path, "message": f"'{type_id}' needs a primary_key to carry reference data"})
            continue
        properties = {name for name in (item.get("properties") or {}) if not str(name).startswith("__")}
        values: set = set()
        for row_index, row in enumerate(block["rows"]):
            total += 1
            row_path = f"{path}.rows[{row_index}]"
            if not isinstance(row, dict):
                issues.append({"severity": "ERROR", "path": row_path, "message": "A row is an object of property values"})
                continue
            value = row.get(key)
            if value in (None, "") or isinstance(value, (dict, list)):
                issues.append({"severity": "ERROR", "path": row_path, "message": f"The row has no value for the primary key '{key}'"})
                continue
            if str(value) in values:
                issues.append({"severity": "ERROR", "path": row_path, "message": f"Primary key '{value}' appears twice"})
            values.add(str(value))
            unknown = sorted(set(row) - properties)
            if unknown:
                issues.append({"severity": "ERROR", "path": row_path, "message": f"Properties not on '{type_id}': {', '.join(unknown)}"})
                continue
            # The checks install makes on each row, made here, so that a row install would
            # refuse is found when the version is validated, with its place (I58).
            # A null value installs (it is left unset), so it is not held against the row here.
            for message in [text for text in validate_object_properties(None, row, schema=item.get("properties") or {})
                            if "got NoneType" not in text][:5]:
                issues.append({"severity": "ERROR", "path": row_path, "message": f"Primary key '{value}': {message}"})
    if total > REFERENCE_ROW_LIMIT:
        issues.append({"severity": "ERROR", "path": "reference_data",
                       "message": f"{total} rows; a package carries at most {REFERENCE_ROW_LIMIT}. Load larger data with a pipeline"})
    return issues


def _reference_object_id(namespace: str, type_id: str, key_value: Any) -> str:
    return _resource_id(namespace, f"{type_id}.{key_value}")


def _package_dict(db: Session, row: OntologyPackage, principal: Principal,
                  counts: Optional[Dict[str, tuple]] = None,
                  permissions: Optional[Dict[str, set]] = None) -> Dict[str, Any]:
    """A package as the API shows it. A list passes its packages' version and active
    installation counts, read grouped, and a cache of each project's permissions."""
    if counts is None:
        versions = db.query(OntologyPackageVersion).filter(OntologyPackageVersion.package_id == row.id).count()
        installs = db.query(OntologyPackageInstallation).filter(OntologyPackageInstallation.package_id == row.id, OntologyPackageInstallation.status == "ACTIVE").count()
    else:
        versions, installs = counts.get(row.id, (0, 0))
    if permissions is None:
        project_allowed = tenancy.project_permissions(db, principal, row.owning_project_id)
    else:
        if row.owning_project_id not in permissions:
            permissions[row.owning_project_id] = tenancy.project_permissions(db, principal, row.owning_project_id)
        project_allowed = permissions[row.owning_project_id]
    allowed = [name for name in ("view", "edit", "publish", "export", "restore", "administer") if principal.allows(name) and ("*" in project_allowed or name in project_allowed)]
    return {
        "id": row.id, "organization_id": row.organization_id, "owning_project_id": row.owning_project_id,
        "display_name": row.display_name, "description": row.description, "status": row.status,
        "current_version": row.current_version, "version_count": versions, "active_installations": installs,
        "permissions": allowed,
        "created_by": row.created_by, "created_at": row.created_at, "updated_at": row.updated_at,
    }


def _version_dict(row: OntologyPackageVersion, include_manifest: bool = True) -> Dict[str, Any]:
    result = {
        "id": row.id, "package_id": row.package_id, "version": row.version, "status": row.status,
        "checksum": row.checksum, "validation": row.validation or {}, "author": row.author,
        "created_at": row.created_at, "published_at": row.published_at,
    }
    if include_manifest:
        result["manifest"] = row.manifest or {}
    return result


@router.post("/ontology-packages", status_code=201)
def create_package(body: PackageCreate, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    tenancy.assert_project_permission(db, principal, body.owning_project_id, "edit")
    project = db.get(tenancy.PlatformProject, body.owning_project_id)
    if project and project.organization_id != body.organization_id:
        raise HTTPException(status_code=422, detail="Package organization must match the owning project")
    if principal.organization_id and principal.organization_id != body.organization_id:
        raise HTTPException(status_code=403, detail="Package organization does not match the authenticated organization")
    if db.get(OntologyPackage, body.id):
        raise HTTPException(status_code=409, detail="Ontology package already exists")
    now = _now()
    row = OntologyPackage(id=body.id, organization_id=body.organization_id, owning_project_id=body.owning_project_id, display_name=body.display_name, description=body.description, status="DRAFT", current_version=None, created_by=principal.id, created_at=now, updated_at=now)
    db.add(row)
    _audit(db, principal, "ontology.package.created", row.id, {"project_id": body.owning_project_id})
    db.commit()
    return _package_dict(db, row, principal)


@router.get("/ontology-packages")
def list_packages(project_id: Optional[str] = None, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    allowed = tenancy.accessible_project_ids(db, principal, "view")
    query = db.query(OntologyPackage)
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
        query = query.filter(OntologyPackage.owning_project_id == project_id)
    elif allowed is not None:
        query = query.filter(OntologyPackage.owning_project_id.in_(allowed)) if allowed else query.filter(OntologyPackage.id == "__none__")
    rows = query.order_by(OntologyPackage.updated_at.desc()).all()
    # Version and active installation counts are read grouped by package, 500 packages at a
    # time, and each owning project's permissions once, in place of three reads per package.
    package_ids = [row.id for row in rows]
    versions: Dict[str, int] = {}
    installs: Dict[str, int] = {}
    for start in range(0, len(package_ids), 500):
        batch = package_ids[start:start + 500]
        versions.update(db.query(OntologyPackageVersion.package_id, func.count())
                        .filter(OntologyPackageVersion.package_id.in_(batch))
                        .group_by(OntologyPackageVersion.package_id).all())
        installs.update(db.query(OntologyPackageInstallation.package_id, func.count())
                        .filter(OntologyPackageInstallation.package_id.in_(batch), OntologyPackageInstallation.status == "ACTIVE")
                        .group_by(OntologyPackageInstallation.package_id).all())
    counts = {package_id: (versions.get(package_id, 0), installs.get(package_id, 0)) for package_id in package_ids}
    permissions: Dict[str, set] = {}
    return [_package_dict(db, row, principal, counts, permissions) for row in rows]


@router.get("/ontology-packages/{package_id}")
def get_package(package_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    row = _package(db, package_id)
    tenancy.assert_project_permission(db, principal, row.owning_project_id, "view")
    result = _package_dict(db, row, principal)
    result["versions"] = [_version_dict(version, False) for version in db.query(OntologyPackageVersion).filter(OntologyPackageVersion.package_id == package_id).order_by(OntologyPackageVersion.created_at.desc()).all()]
    return result


@router.post("/ontology-packages/{package_id}/versions", status_code=201)
def create_package_version(package_id: str, body: PackageVersionCreate, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    package = _package(db, package_id)
    tenancy.assert_project_permission(db, principal, package.owning_project_id, "edit")
    if not SEMVER.match(body.version):
        raise HTTPException(status_code=422, detail="Version must be semantic versioning, for example 1.2.0")
    if db.query(OntologyPackageVersion).filter(OntologyPackageVersion.package_id == package_id, OntologyPackageVersion.version == body.version).first():
        raise HTTPException(status_code=409, detail="Package version already exists and is immutable")
    manifest = json.loads(json.dumps(body.manifest))
    manifest.setdefault("schema_version", 1)
    manifest.setdefault("package_id", package_id)
    validation = _validate_manifest(db, manifest)
    row = OntologyPackageVersion(id=_id("package_version"), package_id=package_id, version=body.version, status="DRAFT", manifest=manifest, checksum=_checksum(manifest), validation=validation, author=principal.id, created_at=_now(), published_at=None)
    db.add(row)
    package.updated_at = _now()
    _audit(db, principal, "ontology.package.version_created", package_id, {"version": body.version, "checksum": row.checksum, "validation": validation["status"]})
    db.commit()
    return _version_dict(row)


@router.post("/ontology-packages/{package_id}/versions/capture", status_code=201)
def capture_package_version(package_id: str, body: PackageCaptureRequest, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    # Every id here arrives in the request body, and capture copies whatever it resolves --
    # properties, primary key, the whole profile, and each action's rules -- into a manifest
    # the caller then owns. Resolved with a bare `db.get`, that let a caller holding `edit`
    # on their own project name another project's object type and receive its schema. The
    # other reads repaired under T2 took their ids from a stored definition, where the reach
    # depended on what someone had already configured; this one let the caller choose.
    # T2 of GOAL_TENANCY_2026-08-27.
    # The named types, their profiles and the named action types are read in batches of 500
    # first, so the per-id checks below find them already loaded rather than reading each (the
    # maps are held so the session keeps the rows while the checks run).
    loaded_types = _rows_by_key(db, models.ObjectType.id, list(body.object_type_ids))
    profiles = _rows_by_key(db, ontology_core.ObjectTypeProfile.object_type_id, list(body.object_type_ids))
    loaded_actions = _rows_by_key(db, models.ActionType.id, list(body.action_type_ids))
    object_types = []
    captured = set(body.object_type_ids)
    for object_type_id in body.object_type_ids:
        row = semantic_scope.object_type_for(db, principal, object_type_id, "view")
        properties = {name: value for name, value in (row.properties or {}).items() if not name.startswith("__")}
        manager = (row.properties or {}).get("__manager") or {}
        profile = profiles.get(row.id)
        profile_manifest = None if not profile else {
            "api_name": profile.api_name, "primary_key": profile.primary_key, "title_key": profile.title_key,
            "icon": profile.icon, "color": profile.color, "plural_name": profile.plural_name,
            "groups": profile.groups or [], "properties": profile.properties or {},
        }
        # The parents an install recorded (D7) that are captured with it, so the captured
        # version keeps the hierarchy; a parent left out of the capture is not named.
        parents = [parent for parent in type_hierarchy.recorded_parents(row.properties)
                   if parent in captured and parent != row.id]
        object_types.append({"id": row.id, "display_name": row.display_name, "description": row.description, "properties": properties, "primary_key": profile.primary_key if profile else manager.get("primary_key"), "profile": profile_manifest,
                             **({"parents": list(dict.fromkeys(parents))} if parents else {})})
    selected = set(body.object_type_ids)
    links = db.query(models.LinkType).filter(models.LinkType.source_object_type_id.in_(selected), models.LinkType.target_object_type_id.in_(selected)).all()
    link_types = [{"id": row.id, "display_name": row.display_name, "description": row.description, "source_object_type_id": row.source_object_type_id, "target_object_type_id": row.target_object_type_id, "cardinality": row.cardinality} for row in links]
    action_types = []
    for action_type_id in body.action_type_ids:
        row = semantic_scope.owned_row(db, principal, models.ActionType, action_type_id,
                                       "view", "ActionType")
        action_types.append({"id": row.id, "display_name": row.display_name, "description": row.description, "parameters": row.parameters or {}, "rules": row.rules or {}})
    return create_package_version(package_id, PackageVersionCreate(version=body.version, manifest={"schema_version": 1, "package_id": package_id, "object_types": object_types, "link_types": link_types, "action_types": action_types, "dependencies": body.dependencies}), principal, db)


@router.post("/ontology-packages/{package_id}/versions/{version}/validate")
def validate_package_version(package_id: str, version: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    package = _package(db, package_id)
    tenancy.assert_project_permission(db, principal, package.owning_project_id, "view")
    row = _version(db, package_id, version)
    validation = _validate_manifest(db, row.manifest or {})
    if row.status == "DRAFT":
        row.validation = validation
        db.commit()
    return validation


@router.post("/ontology-packages/{package_id}/versions/{version}/publish")
def publish_package_version(package_id: str, version: str, body: PackagePublishRequest, principal: Principal = Depends(require_permission("publish")), db: Session = Depends(get_db)):
    package = _package(db, package_id)
    tenancy.assert_project_permission(db, principal, package.owning_project_id, "publish")
    row = _version(db, package_id, version)
    if body.expected_checksum and body.expected_checksum != row.checksum:
        raise HTTPException(status_code=409, detail="Package checksum changed")
    validation = _validate_manifest(db, row.manifest or {})
    if validation["status"] != "PASS":
        raise HTTPException(status_code=422, detail={"message": "Package validation failed", "validation": validation})
    # The newest published version below this one, by semantic version, is what an installer
    # upgrades from; the change from it decides whether this number is honest (I23).
    compared = _previous_published(db, package_id, version)
    change = None
    if compared is not None:
        change = ontology_package_diff.diff_manifests(compared.manifest or {}, row.manifest or {})
        problem = ontology_package_diff.required_bump(compared.version, version, change["breaking"])
        if problem and not body.allow_breaking:
            raise HTTPException(status_code=409, detail={"message": problem + ", or publish with allow_breaking",
                                                         "compared_with": compared.version,
                                                         "breaking_changes": [item for item in change["changes"] if item["breaking"]]})
    now = _now()
    row.validation = {**validation, "compared_with": compared.version if compared is not None else None,
                      "change_summary": change["summary"] if change else None,
                      "breaking": change["breaking"] if change else None}
    row.status = "PUBLISHED"
    row.published_at = now
    package.current_version = version
    package.status = "PUBLISHED"
    package.updated_at = now
    _audit(db, principal, "ontology.package.published", package_id, {"version": version, "checksum": row.checksum})
    db.commit()
    return _version_dict(row)


def _previous_published(db: Session, package_id: str, version: str) -> Optional["OntologyPackageVersion"]:
    """The highest published semantic version below `version`, or None (I23)."""
    target = ontology_package_diff.parse_version(version)
    if target is None:
        return None
    best = None
    for row in db.query(OntologyPackageVersion).filter(OntologyPackageVersion.package_id == package_id,
                                                       OntologyPackageVersion.status == "PUBLISHED").all():
        parsed = ontology_package_diff.parse_version(row.version)
        if parsed is not None and parsed < target and (best is None or parsed > best[0]):
            best = (parsed, row)
    return best[1] if best else None


@router.get("/ontology-packages/{package_id}/versions/{version}/diff/{other_version}")
def diff_package_versions(package_id: str, version: str, other_version: str, principal: Principal = Depends(require_permission("view")),
                          db: Session = Depends(get_db)):
    """What changed from `version` to `other_version`, each change marked breaking or not (I23)."""
    package = _package(db, package_id)
    tenancy.assert_project_permission(db, principal, package.owning_project_id, "view")
    older, newer = _version(db, package_id, version), _version(db, package_id, other_version)
    change = ontology_package_diff.diff_manifests(older.manifest or {}, newer.manifest or {})
    return {"package_id": package_id, "from": version, "to": other_version, **change,
            "version_problem": ontology_package_diff.required_bump(version, other_version, change["breaking"])}


def _resource_id(namespace: str, source_id: str) -> str:
    return f"{namespace}__{source_id}"


def split_type_reference(reference: Any) -> tuple:
    """`(package_id, type_id)` for `<package_id>:<type_id>`, a type of a declared dependency
    (I22); `(None, type_id)` for a type of the package itself. A package id cannot hold ':'."""
    text = str(reference or "")
    if ":" in text:
        package_id, type_id = text.rsplit(":", 1)
        return package_id, type_id
    return None, text


def _rows_by_key(db: Session, column: Any, keys: List[str]) -> Dict[str, Any]:
    """The rows whose `column` is one of `keys`, read in batches of 500 and keyed by it."""
    out: Dict[str, Any] = {}
    ordered = sorted(set(keys))
    for start in range(0, len(ordered), 500):
        for row in db.query(column.class_).filter(column.in_(ordered[start:start + 500])).all():
            out[getattr(row, column.key)] = row
    return out


def _owned_resources(db: Session, project_id: str, resource_type: str, resource_ids: List[str]) -> Dict[str, OntologyPackageResource]:
    """`_owned_resource` for many ids of one type, read in batches of 500."""
    R = OntologyPackageResource
    out: Dict[str, OntologyPackageResource] = {}
    ordered = sorted(set(resource_ids))
    for start in range(0, len(ordered), 500):
        for row in db.query(R).filter(R.target_project_id == project_id, R.resource_type == resource_type,
                                      R.resource_id.in_(ordered[start:start + 500])).all():
            out[row.resource_id] = row
    return out


def _owned_resource(db: Session, project_id: str, resource_type: str, resource_id: str) -> Optional[OntologyPackageResource]:
    return db.query(OntologyPackageResource).filter(OntologyPackageResource.target_project_id == project_id, OntologyPackageResource.resource_type == resource_type, OntologyPackageResource.resource_id == resource_id).first()


IMPACT_EXAMPLES = 5
# The impact check reads every stored object of a rewritten type, a page of this many at a
# time in id order until none is left; it is a batch size, not a cap on what is checked.
IMPACT_PAGE_SIZE = 500


def _populated_types(db: Session, project_id: str, type_ids: List[str]) -> List[str]:
    """Which of `type_ids` hold at least one object in the project, 500 types a query."""
    ordered = sorted(set(type_ids))
    found: List[str] = []
    for start in range(0, len(ordered), 500):
        found.extend(type_id for (type_id,) in db.query(models.ObjectInstance.object_type_id).filter(
            models.ObjectInstance.project_id == project_id,
            models.ObjectInstance.object_type_id.in_(ordered[start:start + 500]),
        ).group_by(models.ObjectInstance.object_type_id))
    return sorted(found)


def _install_impact(db: Session, project_id: str, types: Dict[str, Any], profiles: Dict[str, Any],
                    old_schemas: Dict[str, Dict[str, Any]], left_in_place: List[Dict[str, str]]) -> Dict[str, Any]:
    """What an install does to the objects already stored in the types it writes (I14).

    Runs after the install's rows are flushed and before they are committed, so the schema
    it checks against is the one writes will use from then on. Every object of a type that
    held objects before the install is checked, 500 a query in id order: against the new
    schema, and against the schema the type had before, so an object that was already failing
    is told apart from one this install breaks. Values held in a property the new version no
    longer declares are counted: they stay stored, but nothing checks or shows them.
    """
    from . import ontology_runtime_v1
    from .runtime import validate_object_properties

    by_type: Dict[str, Dict[str, Any]] = {}
    new_schemas = {type_id: ontology_runtime_v1._property_specs(db, types[type_id], profiles=profiles)[0]
                   for type_id in old_schemas}
    ordered = sorted(old_schemas)
    for start in range(0, len(ordered), 500):
        chunk = ordered[start:start + 500]
        last_id = ""
        while True:
            rows = db.query(models.ObjectInstance.id, models.ObjectInstance.object_type_id,
                            models.ObjectInstance.properties).filter(
                models.ObjectInstance.project_id == project_id,
                models.ObjectInstance.object_type_id.in_(chunk),
                models.ObjectInstance.id > last_id,
            ).order_by(models.ObjectInstance.id).limit(IMPACT_PAGE_SIZE).all()
            if not rows:
                break
            last_id = rows[-1][0]
            for object_id, type_id, properties in rows:
                properties = properties if isinstance(properties, dict) else {}
                new_schema, old_schema = new_schemas[type_id], old_schemas[type_id]
                entry = by_type.setdefault(type_id, {"objects": 0, "newly_invalid": 0, "already_invalid": 0,
                                                     "examples": [], "dropped_properties_with_values": {}})
                entry["objects"] += 1
                errors = validate_object_properties(types[type_id], properties, schema=new_schema)
                if errors:
                    if validate_object_properties(types[type_id], properties, schema=old_schema):
                        entry["already_invalid"] += 1
                    else:
                        entry["newly_invalid"] += 1
                        if len(entry["examples"]) < IMPACT_EXAMPLES:
                            entry["examples"].append({"object_id": object_id, "errors": errors[:3]})
                for name in old_schema:
                    if name not in new_schema and properties.get(name) is not None:
                        dropped = entry["dropped_properties_with_values"]
                        dropped[name] = dropped.get(name, 0) + 1
    return {"objects_checked": sum(entry["objects"] for entry in by_type.values()),
            "newly_invalid_objects": sum(entry["newly_invalid"] for entry in by_type.values()),
            "already_invalid_objects": sum(entry["already_invalid"] for entry in by_type.values()),
            "by_type": {type_id: by_type[type_id] for type_id in sorted(by_type)},
            "resources_left_in_place": left_in_place}


def _link_impact(db: Session, project_id: str, link_rows: Dict[str, Any], old_counts: Dict[str, Dict[str, int]],
                 old_rules: Dict[str, Optional[str]]) -> Dict[str, Any]:
    """The links an install breaks: for each rewritten link type that holds links, how many
    break its rules (cardinality, end types) after the install that did not before (I18)."""
    from . import ontology_health

    new_counts = ontology_health.link_rule_counts(db, project_id, list(old_counts))
    by_link_type: Dict[str, Dict[str, Any]] = {}
    for link_id, before in sorted(old_counts.items()):
        after = new_counts.get(link_id, before)
        old_violations = ontology_health.cardinality_violations(old_rules.get(link_id), before) + before["mismatched"]
        new_violations = ontology_health.cardinality_violations(link_rows[link_id].cardinality, after) + after["mismatched"]
        by_link_type[link_id] = {"links": before["total"], "newly_invalid": max(0, new_violations - old_violations),
                                 "already_invalid": min(old_violations, new_violations),
                                 "cardinality": {"before": old_rules.get(link_id), "after": link_rows[link_id].cardinality},
                                 "wrong_end_types": after["mismatched"]}
    return {"links_checked": sum(entry["links"] for entry in by_link_type.values()),
            "newly_invalid_links": sum(entry["newly_invalid"] for entry in by_link_type.values()),
            "already_invalid_links": sum(entry["already_invalid"] for entry in by_link_type.values()),
            "by_link_type": by_link_type}


@router.post("/ontology-packages/{package_id}/versions/{version}/install/preview")
def preview_package_install(package_id: str, version: str, body: PackageInstallRequest, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    """The install, applied and rolled back: what it would write and what it would do to stored objects."""
    return _install(package_id, version, body, principal, db, dry_run=True)


@router.post("/ontology-packages/{package_id}/versions/{version}/install", status_code=201)
def install_package_version(package_id: str, version: str, body: PackageInstallRequest, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    return _install(package_id, version, body, principal, db, dry_run=False)


def _install(package_id: str, version: str, body: PackageInstallRequest, principal: Principal, db: Session, *, dry_run: bool) -> Dict[str, Any]:
    package = _package(db, package_id)
    tenancy.assert_project_permission(db, principal, package.owning_project_id, "view")
    tenancy.assert_project_permission(db, principal, body.target_project_id, "edit")
    row = _version(db, package_id, version)
    if row.status != "PUBLISHED":
        raise HTTPException(status_code=409, detail="Only published package versions can be installed")
    if body.expected_checksum and body.expected_checksum != row.checksum:
        raise HTTPException(status_code=409, detail="Package checksum does not match")
    manifest = row.manifest or {}
    dependency_namespaces: Dict[str, str] = {}
    for dependency in manifest.get("dependencies") or []:
        installed = db.query(OntologyPackageInstallation).filter(
            OntologyPackageInstallation.package_id == dependency.get("package_id"),
            OntologyPackageInstallation.version == dependency.get("version"),
            OntologyPackageInstallation.target_project_id == body.target_project_id,
            OntologyPackageInstallation.status == "ACTIVE",
        ).first()
        if not installed:
            raise HTTPException(status_code=409, detail={"message": "Package dependency is not installed", "dependency": dependency})
        dependency_namespaces[str(dependency.get("package_id"))] = installed.namespace
    previous = db.query(OntologyPackageInstallation).filter(
        OntologyPackageInstallation.package_id == package_id,
        OntologyPackageInstallation.target_project_id == body.target_project_id,
        OntologyPackageInstallation.namespace == body.namespace,
        OntologyPackageInstallation.status == "ACTIVE",
    ).first()
    if previous and previous.version == version and not dry_run:
        return {
            "id": previous.id, "package_id": package_id, "version": version,
            "target_project_id": body.target_project_id, "namespace": body.namespace,
            "status": previous.status, "installed_resources": previous.installed_resources,
            "previous_installation_id": previous.previous_installation_id,
            "installed_at": previous.installed_at, "idempotent_replay": True,
        }
    installation_id = _id("package_installation")
    prior_state: List[Dict[str, Any]] = []
    installed_resources: List[Dict[str, str]] = []
    now = _now()

    # Every row the install may touch is read up front in batches of 500, in place of three or
    # four reads per resource; rows added below join these maps, so a resource the manifest
    # names twice updates the row its first mention added.
    object_items = manifest.get("object_types") or []
    link_items = manifest.get("link_types") or []
    action_items = manifest.get("action_types") or []
    object_ids = [_resource_id(body.namespace, item["id"]) for item in object_items]
    link_ids = [_resource_id(body.namespace, item["id"]) for item in link_items]
    action_ids = [_resource_id(body.namespace, item["id"]) for item in action_items]
    existing_rows = {
        "object_type": _rows_by_key(db, models.ObjectType.id, object_ids),
        "link_type": _rows_by_key(db, models.LinkType.id, link_ids),
        "action_type": _rows_by_key(db, models.ActionType.id, action_ids),
    }
    existing_profiles = _rows_by_key(db, ontology_core.ObjectTypeProfile.object_type_id, object_ids)
    owned = {
        "object_type": _owned_resources(db, body.target_project_id, "object_type", object_ids),
        "link_type": _owned_resources(db, body.target_project_id, "link_type", link_ids),
        "action_type": _owned_resources(db, body.target_project_id, "action_type", action_ids),
    }

    def assert_ownership(resource_type: str, resource_id: str, existing: Any) -> Optional[OntologyPackageResource]:
        ownership = owned[resource_type].get(resource_id)
        if existing and (not ownership or ownership.package_id != package_id or ownership.namespace != body.namespace):
            raise HTTPException(status_code=409, detail={"message": "Target resource is owned outside this package installation", "resource_type": resource_type, "resource_id": resource_id})
        return ownership

    # The schema each existing type has before this install, to tell an object this install
    # breaks from one that was already failing.
    from . import ontology_runtime_v1

    old_schemas = {resource_id: ontology_runtime_v1._property_specs(db, existing_rows["object_type"][resource_id],
                                                                    profiles=existing_profiles)[0]
                   for resource_id in _populated_types(db, body.target_project_id, list(existing_rows["object_type"]))}
    # The same for links: each rewritten link type's stored links, counted under its rules
    # before the install (cardinality and end types), to compare with the rules after it.
    from . import ontology_health

    old_link_counts = ontology_health.link_rule_counts(db, body.target_project_id, list(existing_rows["link_type"]))
    old_link_rules = {link_id: existing_rows["link_type"][link_id].cardinality for link_id in old_link_counts}
    object_id_map = {item["id"]: _resource_id(body.namespace, item["id"]) for item in manifest.get("object_types") or []}

    def installed_type(reference: Any) -> str:
        """The target project's id for a type the manifest names: its own, or a dependency's (I22)."""
        package_id, type_id = split_type_reference(reference)
        if package_id is None:
            return object_id_map[type_id]
        if package_id not in dependency_namespaces:
            raise HTTPException(status_code=409, detail={"message": "A link or action names a package that is not a declared dependency",
                                                         "reference": str(reference)})
        return _resource_id(dependency_namespaces[package_id], type_id)
    for item in object_items:
        resource_id = object_id_map[item["id"]]
        existing = existing_rows["object_type"].get(resource_id)
        existing_profile = existing_profiles.get(resource_id)
        ownership = assert_ownership("object_type", resource_id, existing)
        prior_state.append({
            "resource_type": "object_type", "resource_id": resource_id,
            "state": {"display_name": existing.display_name, "description": existing.description, "properties": existing.properties} if existing else None,
            "profile_state": None if not existing_profile else {"api_name": existing_profile.api_name, "primary_key": existing_profile.primary_key, "title_key": existing_profile.title_key, "icon": existing_profile.icon, "color": existing_profile.color, "plural_name": existing_profile.plural_name, "groups": existing_profile.groups, "properties": existing_profile.properties, "created_at": existing_profile.created_at, "updated_at": existing_profile.updated_at},
        })
        properties = json.loads(json.dumps(item.get("properties") or {}))
        properties["__package"] = {"package_id": package_id, "version": version, "source_resource_id": item["id"], "target_project_id": body.target_project_id, "namespace": body.namespace}
        if item.get("primary_key"):
            properties.setdefault("__manager", {})["primary_key"] = item["primary_key"]
        if item.get("title_key"):
            properties.setdefault("__manager", {})["title_key"] = item["title_key"]
        # The class hierarchy the version records (I52), named by the installed ids, so a query
        # may ask for a type's subtypes (D7, `type_hierarchy`). Only what this version names is
        # kept: an upgrade that drops a parent drops it here.
        if isinstance(properties.get("__manager"), dict):
            properties["__manager"].pop("parents", None)
            # The installed type's project is the install's target, in its column (D3): a
            # manifest naming another project here would otherwise be read as the owner.
            properties["__manager"].pop("project_id", None)
        parents = list(dict.fromkeys(object_id_map[parent] for parent in item.get("parents") or []
                                     if isinstance(parent, str) and parent in object_id_map and parent != item["id"]))
        if parents:
            properties.setdefault("__manager", {})["parents"] = parents
        if existing:
            existing.project_id = body.target_project_id
            existing.display_name, existing.description, existing.properties, existing.updated_at = item["display_name"], item.get("description"), properties, now
        else:
            existing_rows["object_type"][resource_id] = models.ObjectType(id=resource_id, project_id=body.target_project_id, display_name=item["display_name"], description=item.get("description"), properties=properties, created_at=now, updated_at=now)
            db.add(existing_rows["object_type"][resource_id])
        # Once a type has a profile, writes take its schema from the profile, not the column
        # (`object_writes.resolved_schema`). So the profile must carry the version's properties:
        # a profile in the manifest with no properties used to install an empty schema, and a
        # version with no profile left an earlier version's profile in place, so writes kept
        # enforcing the old rules (I16).
        item_properties = {name: spec for name, spec in (item.get("properties") or {}).items() if not str(name).startswith("__")}
        profile_values = item.get("profile")
        if isinstance(profile_values, dict):
            profile_properties = profile_values.get("properties")
            values = {
                "api_name": profile_values.get("api_name") or item["id"],
                "primary_key": profile_values.get("primary_key") or item.get("primary_key"),
                "title_key": profile_values.get("title_key") or item.get("title_key"), "icon": profile_values.get("icon"),
                "color": profile_values.get("color"), "plural_name": profile_values.get("plural_name"),
                "groups": profile_values.get("groups") or [],
                "properties": json.loads(json.dumps(profile_properties if isinstance(profile_properties, dict) and profile_properties
                                                    else item_properties)),
            }
            if existing_profile:
                for key, value in values.items(): setattr(existing_profile, key, value)
                existing_profile.updated_at = now
            else:
                existing_profiles[resource_id] = ontology_core.ObjectTypeProfile(object_type_id=resource_id, **values, created_at=now, updated_at=now)
                db.add(existing_profiles[resource_id])
        elif existing_profile:
            existing_profile.properties = json.loads(json.dumps(item_properties))
            if item.get("primary_key"):
                existing_profile.primary_key = item["primary_key"]
            if item.get("title_key"):
                existing_profile.title_key = item["title_key"]
            existing_profile.updated_at = now
        if ownership:
            ownership.installation_id, ownership.updated_at = installation_id, now
        else:
            owned["object_type"][resource_id] = OntologyPackageResource(id=_id("package_resource"), package_id=package_id, installation_id=installation_id, target_project_id=body.target_project_id, namespace=body.namespace, resource_type="object_type", resource_id=resource_id, source_resource_id=item["id"], created_at=now, updated_at=now)
            db.add(owned["object_type"][resource_id])
        installed_resources.append({"resource_type": "object_type", "resource_id": resource_id, "source_resource_id": item["id"]})

    for item in link_items:
        resource_id = _resource_id(body.namespace, item["id"])
        existing = existing_rows["link_type"].get(resource_id)
        ownership = assert_ownership("link_type", resource_id, existing)
        prior_state.append({"resource_type": "link_type", "resource_id": resource_id, "state": {"display_name": existing.display_name, "description": existing.description, "source_object_type_id": existing.source_object_type_id, "target_object_type_id": existing.target_object_type_id, "cardinality": existing.cardinality} if existing else None})
        values = {"display_name": item["display_name"], "description": item.get("description"), "source_object_type_id": installed_type(item["source_object_type_id"]), "target_object_type_id": installed_type(item["target_object_type_id"]), "cardinality": item.get("cardinality", "MANY_TO_MANY")}
        if existing:
            existing.project_id = body.target_project_id
            for key, value in values.items(): setattr(existing, key, value)
        else:
            existing_rows["link_type"][resource_id] = models.LinkType(id=resource_id, project_id=body.target_project_id, **values)
            db.add(existing_rows["link_type"][resource_id])
        if ownership:
            ownership.installation_id, ownership.updated_at = installation_id, now
        else:
            owned["link_type"][resource_id] = OntologyPackageResource(id=_id("package_resource"), package_id=package_id, installation_id=installation_id, target_project_id=body.target_project_id, namespace=body.namespace, resource_type="link_type", resource_id=resource_id, source_resource_id=item["id"], created_at=now, updated_at=now)
            db.add(owned["link_type"][resource_id])
        installed_resources.append({"resource_type": "link_type", "resource_id": resource_id, "source_resource_id": item["id"]})

    for item in action_items:
        resource_id = _resource_id(body.namespace, item["id"])
        existing = existing_rows["action_type"].get(resource_id)
        ownership = assert_ownership("action_type", resource_id, existing)
        prior_state.append({"resource_type": "action_type", "resource_id": resource_id, "state": {"project_id": existing.project_id, "display_name": existing.display_name, "description": existing.description, "parameters": existing.parameters, "rules": existing.rules} if existing else None})
        # A mutation names an object type by its id in the package; installed, that type is
        # `<namespace>__<id>` in the target project. Copied as written, the rule still named the
        # source project's type, and running the installed action failed with "belongs to
        # another project". I4 of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22.
        rules = json.loads(json.dumps(item.get("rules") or {}))
        for mutation in rules.get("object_mutations") or [] if isinstance(rules, dict) else []:
            if isinstance(mutation, dict) and mutation.get("object_type_id") and (
                    mutation["object_type_id"] in object_id_map or split_type_reference(mutation["object_type_id"])[0]):
                mutation["object_type_id"] = installed_type(mutation["object_type_id"])
        values = {"project_id": body.target_project_id, "display_name": item["display_name"], "description": item.get("description"), "parameters": item.get("parameters") or {}, "rules": {**rules, "__package": {"package_id": package_id, "version": version, "target_project_id": body.target_project_id}}}
        if existing:
            for key, value in values.items(): setattr(existing, key, value)
        else:
            existing_rows["action_type"][resource_id] = models.ActionType(id=resource_id, **values)
            db.add(existing_rows["action_type"][resource_id])
        if ownership:
            ownership.installation_id, ownership.updated_at = installation_id, now
        else:
            owned["action_type"][resource_id] = OntologyPackageResource(id=_id("package_resource"), package_id=package_id, installation_id=installation_id, target_project_id=body.target_project_id, namespace=body.namespace, resource_type="action_type", resource_id=resource_id, source_resource_id=item["id"], created_at=now, updated_at=now)
            db.add(owned["action_type"][resource_id])
        installed_resources.append({"resource_type": "action_type", "resource_id": resource_id, "source_resource_id": item["id"]})

    # A previous version's resources this version no longer names stay installed, with their
    # data; the install says so rather than leaving them unmentioned.
    now_installed = {(item["resource_type"], item["resource_id"]) for item in installed_resources}
    left_in_place = [{"resource_type": item.get("resource_type"), "resource_id": item.get("resource_id")}
                     for item in (previous.installed_resources if previous else None) or []
                     if isinstance(item, dict) and (item.get("resource_type"), item.get("resource_id")) not in now_installed]
    db.flush()
    impact = _install_impact(db, body.target_project_id, existing_rows["object_type"], existing_profiles,
                             old_schemas, left_in_place)
    impact.update(_link_impact(db, body.target_project_id, existing_rows["link_type"], old_link_counts, old_link_rules))
    # Packages installed here that declared the version this install replaces (I22): they keep
    # working, since the namespace and type ids stay, but they name a version no longer active.
    impact["dependents_on_previous_version"] = []
    if previous:
        others = db.query(OntologyPackageInstallation).filter(
            OntologyPackageInstallation.target_project_id == body.target_project_id,
            OntologyPackageInstallation.status == "ACTIVE", OntologyPackageInstallation.package_id != package_id).all()
        other_versions = _rows_by_key(db, OntologyPackageVersion.id, [other.package_version_id for other in others])
        impact["dependents_on_previous_version"] = sorted(
            other.package_id for other in others
            if any(isinstance(dependency, dict) and dependency.get("package_id") == package_id
                   and dependency.get("version") == previous.version
                   for dependency in ((other_versions[other.package_version_id].manifest or {}).get("dependencies") or []
                                      if other.package_version_id in other_versions else [])))
    if dry_run:
        db.rollback()
        return {"dry_run": True, "package_id": package_id, "version": version, "target_project_id": body.target_project_id,
                "namespace": body.namespace, "installed_resources": installed_resources,
                "previous_version": previous.version if previous else None, "impact": impact,
                # Reference rows are written only by the install itself (I24); the preview counts them.
                "reference_rows": sum(len(block.get("rows") or []) for block in manifest.get("reference_data") or []
                                      if isinstance(block, dict)),
                "would_be_refused": bool(impact["newly_invalid_objects"] or impact["newly_invalid_links"]) and not body.allow_invalid_objects}
    if (impact["newly_invalid_objects"] or impact["newly_invalid_links"]) and not body.allow_invalid_objects:
        db.rollback()
        raise HTTPException(status_code=409, detail={
            "message": "This version would make objects or links already stored break its rules; fix them, or "
                       "install with allow_invalid_objects",
            "impact": impact})
    reference = _install_reference_data(db, manifest, object_id_map, previous, package_id=package_id, version=version,
                                        installation_id=installation_id, namespace=body.namespace,
                                        project_id=body.target_project_id, actor=principal.id)
    prior_state.extend(reference.pop("prior_state"))
    impact["reference_data"] = reference
    installation = OntologyPackageInstallation(id=installation_id, package_id=package_id, package_version_id=row.id, version=version, target_project_id=body.target_project_id, namespace=body.namespace, status="ACTIVE", installed_resources=installed_resources, prior_state=prior_state, previous_installation_id=previous.id if previous else None, installed_by=principal.id, installed_at=now, rolled_back_at=None)
    db.add(installation)
    if previous:
        previous.status = "SUPERSEDED"
    _audit(db, principal, "ontology.package.installed", installation.id, {"package_id": package_id, "version": version, "target_project_id": body.target_project_id, "namespace": body.namespace, "checksum": row.checksum, "resources": installed_resources,
                                                                        "newly_invalid_objects": impact["newly_invalid_objects"], "newly_invalid_links": impact["newly_invalid_links"]})
    db.commit()
    return {"id": installation.id, "package_id": package_id, "version": version, "target_project_id": body.target_project_id, "namespace": body.namespace, "status": installation.status, "installed_resources": installed_resources, "previous_installation_id": installation.previous_installation_id, "installed_at": now, "impact": impact}


def _install_reference_data(db: Session, manifest: Dict[str, Any], object_id_map: Dict[str, str],
                            previous: Optional["OntologyPackageInstallation"], *, package_id: str, version: str,
                            installation_id: str, namespace: str, project_id: str, actor: str) -> Dict[str, Any]:
    """Write a version's reference data into the installed types (I24).

    Each row becomes the object `<namespace>__<type>.<key>`, written through the object write
    path, so it is validated and its history recorded. A row that exists already must have
    been written by this package in this namespace. Rows the previous version carried and this
    one does not are retired, not deleted, as a materialization retires rows it no longer
    produces. `prior_state` lets a rollback restore each row."""
    from . import object_writes, ontology_runtime_v1

    wanted: Dict[str, Dict[str, Any]] = {}
    type_of: Dict[str, str] = {}
    for block in manifest.get("reference_data") or []:
        item = next((entry for entry in manifest.get("object_types") or [] if entry.get("id") == block["object_type_id"]), {})
        key = _type_primary_key(item)
        for row in block["rows"]:
            object_id = _reference_object_id(namespace, block["object_type_id"], row[key])
            wanted[object_id] = json.loads(json.dumps(row))
            type_of[object_id] = object_id_map[block["object_type_id"]]
    carried: List[str] = []
    if previous:
        previous_version = db.query(OntologyPackageVersion).filter(OntologyPackageVersion.id == previous.package_version_id).first()
        for block in ((previous_version.manifest or {}).get("reference_data") or []) if previous_version else []:
            item = next((entry for entry in (previous_version.manifest or {}).get("object_types") or []
                         if entry.get("id") == block.get("object_type_id")), {})
            key = _type_primary_key(item)
            carried.extend(_reference_object_id(namespace, block["object_type_id"], row[key]) for row in block.get("rows") or [])
    existing = _rows_by_key(db, models.ObjectInstance.id, sorted(set(wanted) | set(carried)))
    result = {"created": 0, "updated": 0, "unchanged": 0, "retired": 0, "prior_state": []}
    if not wanted and not carried:
        return result
    lineage = {"package_id": package_id, "version": version, "namespace": namespace, "installation_id": installation_id}
    schemas: Dict[str, Dict[str, Any]] = {}
    resolve = object_writes.schema_resolver(db)
    types = _rows_by_key(db, models.ObjectType.id, sorted(set(type_of.values())))
    ontology_runtime_v1.prime_change_versions(db, project_id, list(existing))
    with ontology_runtime_v1.batched_interval_closes(db):
        for object_id, properties in wanted.items():
            current = existing.get(object_id)
            object_type = types[type_of[object_id]]
            if object_type.id not in schemas:
                schemas[object_type.id] = resolve(object_type)
            if current is not None:
                owner = (current.lineage or {}).get("package_id"), (current.lineage or {}).get("namespace")
                if owner != (package_id, namespace) or current.project_id != project_id or current.object_type_id != object_type.id:
                    raise HTTPException(status_code=409, detail={"message": "A reference data row's object id is taken by an object this "
                                                                            "package did not write", "object_id": object_id})
                if dict(current.properties or {}) == properties and current.is_active:
                    result["unchanged"] += 1
                    continue
                result["prior_state"].append({"resource_type": "reference_object", "resource_id": object_id,
                                              "state": {"properties": dict(current.properties or {}), "is_active": current.is_active}})
                current.is_active, current.retired_at = True, None
                current.lineage = {**(current.lineage or {}), **lineage}
                object_writes.update_object(db, current, properties=properties, merge=False, schema=schemas[object_type.id],
                                            actor=actor, event_type="ontology.package.reference_updated",
                                            source_type="ontology_package_installation", source_id=installation_id, lineage=current.lineage)
                result["updated"] += 1
            else:
                result["prior_state"].append({"resource_type": "reference_object", "resource_id": object_id, "state": None})
                object_writes.create_object(db, object_id=object_id, object_type_id=object_type.id, project_id=project_id,
                                            properties=properties, schema=schemas[object_type.id], object_type=object_type,
                                            lineage=lineage, actor=actor, event_type="ontology.package.reference_created",
                                            source_type="ontology_package_installation", source_id=installation_id)
                result["created"] += 1
        for object_id in carried:
            current = existing.get(object_id)
            if object_id in wanted or current is None or not current.is_active \
                    or (current.lineage or {}).get("package_id") != package_id:
                continue
            result["prior_state"].append({"resource_type": "reference_object", "resource_id": object_id,
                                          "state": {"properties": dict(current.properties or {}), "is_active": True}})
            current.is_active, current.retired_at = False, _now()
            ontology_runtime_v1.record_object_change(db, current, before_state=dict(current.properties or {}),
                                                     event_type="ontology.package.reference_retired", actor=actor,
                                                     source_type="ontology_package_installation", source_id=installation_id)
            result["retired"] += 1
    return result


def _rollback_reference_data(db: Session, prior_items: List[Dict[str, Any]], installation: "OntologyPackageInstallation",
                             actor: str) -> None:
    """Put each reference row back as it was before the install (I24). A row the install
    created is retired; deleting it would also delete its history."""
    from . import object_writes, ontology_runtime_v1

    items = [item for item in prior_items if item.get("resource_type") == "reference_object"]
    rows = _rows_by_key(db, models.ObjectInstance.id, [item["resource_id"] for item in items])
    for item in reversed(items):
        current = rows.get(item["resource_id"])
        if current is None:
            continue
        state = item.get("state")
        if state is None:
            if current.is_active:
                current.is_active, current.retired_at = False, _now()
                ontology_runtime_v1.record_object_change(db, current, before_state=dict(current.properties or {}),
                                                         event_type="ontology.package.reference_retired", actor=actor,
                                                         source_type="ontology_package_rollback", source_id=installation.id)
            continue
        current.is_active, current.retired_at = bool(state.get("is_active", True)), None if state.get("is_active", True) else _now()
        object_writes.update_object(db, current, properties=state.get("properties") or {}, merge=False, actor=actor,
                                    event_type="ontology.package.reference_restored",
                                    source_type="ontology_package_rollback", source_id=installation.id)


@router.get("/ontology-package-installations")
def list_package_installations(project_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    tenancy.assert_project_permission(db, principal, project_id, "view")
    rows = db.query(OntologyPackageInstallation).filter(OntologyPackageInstallation.target_project_id == project_id).order_by(OntologyPackageInstallation.installed_at.desc()).all()
    return [{"id": row.id, "package_id": row.package_id, "version": row.version, "target_project_id": row.target_project_id, "namespace": row.namespace, "status": row.status, "installed_resources": row.installed_resources, "previous_installation_id": row.previous_installation_id, "installed_at": row.installed_at, "rolled_back_at": row.rolled_back_at} for row in rows]


@router.post("/ontology-package-installations/{installation_id}/rollback")
def rollback_package_installation(installation_id: str, principal: Principal = Depends(require_permission("restore")), db: Session = Depends(get_db)):
    installation = db.get(OntologyPackageInstallation, installation_id)
    if not installation:
        raise HTTPException(status_code=404, detail="Package installation not found")
    tenancy.assert_project_permission(db, principal, installation.target_project_id, "restore")
    if installation.status != "ACTIVE":
        raise HTTPException(status_code=409, detail="Only an active installation can be rolled back")
    # Another package installed in this project that depends on this version, and may link to
    # its types (I22), would be left depending on a version no longer installed.
    others = db.query(OntologyPackageInstallation).filter(
        OntologyPackageInstallation.target_project_id == installation.target_project_id,
        OntologyPackageInstallation.status == "ACTIVE",
        OntologyPackageInstallation.id != installation.id,
    ).all()
    versions = _rows_by_key(db, OntologyPackageVersion.id, [other.package_version_id for other in others])
    for other in others:
        for dependency in ((versions.get(other.package_version_id).manifest or {}).get("dependencies") or []
                           if versions.get(other.package_version_id) else []):
            if isinstance(dependency, dict) and dependency.get("package_id") == installation.package_id \
                    and dependency.get("version") == installation.version:
                raise HTTPException(status_code=409, detail={
                    "message": "Another installed package depends on this version; roll that one back first",
                    "dependent_package_id": other.package_id, "dependent_installation_id": other.id})
    prior_items = installation.prior_state or []
    _rollback_reference_data(db, prior_items, installation, principal.id)
    db.flush()
    # The live objects of every type the install created, counted in one grouped read per 500
    # types in place of a count per type; the first such type in install order is named.
    created_types = [item["resource_id"] for item in prior_items
                     if item["resource_type"] == "object_type" and item.get("state") is None]
    live_counts: Dict[str, int] = {}
    ordered_types = sorted(set(created_types))
    for start in range(0, len(ordered_types), 500):
        for type_id, count in db.query(models.ObjectInstance.object_type_id, func.count(models.ObjectInstance.id)).filter(
                models.ObjectInstance.object_type_id.in_(ordered_types[start:start + 500])).group_by(
                models.ObjectInstance.object_type_id):
            live_counts[type_id] = count
    for item in prior_items:
        if item["resource_type"] == "object_type" and item.get("state") is None:
            count = live_counts.get(item["resource_id"], 0)
            if count:
                raise HTTPException(status_code=409, detail={"message": "Rollback would remove an object type with live objects", "resource_id": item["resource_id"], "object_count": count})
    # The rows the rollback restores or removes, read in batches of 500 per kind in place of
    # two or three reads per resource.
    models_by_type = {"object_type": models.ObjectType, "link_type": models.LinkType, "action_type": models.ActionType}
    ids_by_type: Dict[str, List[str]] = {name: [] for name in models_by_type}
    prior_items = [item for item in prior_items if item["resource_type"] in models_by_type]
    for item in prior_items:
        ids_by_type[item["resource_type"]].append(item["resource_id"])
    current_rows = {name: _rows_by_key(db, model.id, ids_by_type[name]) for name, model in models_by_type.items()}
    current_profiles = _rows_by_key(db, ontology_core.ObjectTypeProfile.object_type_id, ids_by_type["object_type"])
    owned_rows = {name: _owned_resources(db, installation.target_project_id, name, ids_by_type[name]) for name in models_by_type}
    for item in reversed(prior_items):
        resource_type, resource_id, state = item["resource_type"], item["resource_id"], item.get("state")
        current = current_rows[resource_type].get(resource_id)
        if resource_type == "object_type":
            current_profile = current_profiles.get(resource_id)
            profile_state = item.get("profile_state")
            if profile_state is None and current_profile:
                db.delete(current_profile)
                current_profiles.pop(resource_id, None)
            elif profile_state:
                if current_profile:
                    for key, value in profile_state.items(): setattr(current_profile, key, value)
                else:
                    current_profiles[resource_id] = ontology_core.ObjectTypeProfile(object_type_id=resource_id, **profile_state)
                    db.add(current_profiles[resource_id])
        if state is None:
            if current:
                db.delete(current)
                current_rows[resource_type].pop(resource_id, None)
            ownership = owned_rows[resource_type].pop(resource_id, None)
            if ownership:
                db.delete(ownership)
        elif current:
            for key, value in state.items(): setattr(current, key, value)
    installation.status = "ROLLED_BACK"
    installation.rolled_back_at = _now()
    previous = db.get(OntologyPackageInstallation, installation.previous_installation_id) if installation.previous_installation_id else None
    if previous:
        previous.status = "ACTIVE"
        previous_ids: Dict[str, List[str]] = {}
        for resource in previous.installed_resources or []:
            previous_ids.setdefault(resource["resource_type"], []).append(resource["resource_id"])
        previous_owned = {name: _owned_resources(db, previous.target_project_id, name, ids)
                          for name, ids in previous_ids.items()}
        for resource in previous.installed_resources or []:
            ownership = previous_owned[resource["resource_type"]].get(resource["resource_id"])
            if ownership:
                ownership.installation_id = previous.id
                ownership.updated_at = _now()
    _audit(db, principal, "ontology.package.rolled_back", installation.id, {"package_id": installation.package_id, "version": installation.version, "restored_installation_id": previous.id if previous else None})
    db.commit()
    return {"id": installation.id, "status": installation.status, "rolled_back_at": installation.rolled_back_at, "restored_installation_id": previous.id if previous else None}


@router.get("/ontology-packages/{package_id}/versions/{version}/export")
def export_package_version(package_id: str, version: str, principal: Principal = Depends(require_permission("export")), db: Session = Depends(get_db)):
    package = _package(db, package_id)
    tenancy.assert_project_permission(db, principal, package.owning_project_id, "export")
    row = _version(db, package_id, version)
    return {"format": "ontology-package-v1", "package": _package_dict(db, package, principal), "version": _version_dict(row), "integrity": {"algorithm": "sha256", "checksum": row.checksum, "verified": row.checksum == _checksum(row.manifest or {})}}


# I1 and I2 of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22: a package version in the W3C's
# vocabularies, OWL 2 for the model and SHACL for the rules on its values, as Turtle or
# JSON-LD, and a version made from such a file. The mapping lives in ontology_interchange.

@router.get("/ontology-packages/{package_id}/versions/{version}/export/rdf")
def export_package_version_rdf(package_id: str, version: str, format: str = Query("turtle", pattern="^(turtle|jsonld|rdfxml)$"),
                               principal: Principal = Depends(require_permission("export")), db: Session = Depends(get_db)):
    package = _package(db, package_id)
    tenancy.assert_project_permission(db, principal, package.owning_project_id, "export")
    row = _version(db, package_id, version)
    content = ontology_interchange.export_manifest(row.manifest or {}, package_id=package_id, version=version, fmt=format)
    return {
        "format": format,
        "media_type": {"turtle": "text/turtle", "jsonld": "application/ld+json", "rdfxml": "application/rdf+xml"}[format],
        "package_id": package_id, "version": version, "checksum": row.checksum,
        "base_iri": ontology_interchange.package_base(package_id, version), "content": content,
    }


MAX_EXPORT_OBJECTS = 50000


@router.get("/ontology-package-installations/{installation_id}/export/rdf")
def export_installation_objects_rdf(installation_id: str, format: str = Query("turtle", pattern="^(turtle|jsonld|rdfxml)$"),
                                    limit: int = Query(10000, ge=1, le=MAX_EXPORT_OBJECTS), after: str = Query(""),
                                    principal: Principal = Depends(require_permission("export")), db: Session = Depends(get_db)):
    """The objects and links of an installed package, as RDF individuals of its classes (I59).

    The counterpart of `rdf/records`: what a project holds under a package's types goes back out
    in the package's own vocabulary, for another RDF tool or another platform. One page of
    objects in id order, after `after`; `next_after` names the next page while there is one.
    """
    installation = db.query(OntologyPackageInstallation).filter(OntologyPackageInstallation.id == installation_id).first()
    if installation is None:
        raise HTTPException(status_code=404, detail="Installation not found")
    tenancy.assert_project_permission(db, principal, installation.target_project_id, "export")
    if installation.status != "ACTIVE":
        raise HTTPException(status_code=409, detail="Only an active installation is exported")
    row = db.query(OntologyPackageVersion).filter(OntologyPackageVersion.id == installation.package_version_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="The installed version is gone")
    manifest = row.manifest or {}
    type_ids = [_resource_id(installation.namespace, str(item.get("id"))) for item in manifest.get("object_types") or []
                if isinstance(item, dict)]
    link_ids = [_resource_id(installation.namespace, str(item.get("id"))) for item in manifest.get("link_types") or []
                if isinstance(item, dict)]
    query = db.query(models.ObjectInstance).filter(
        models.ObjectInstance.project_id == installation.target_project_id,
        models.ObjectInstance.object_type_id.in_(type_ids),
        models.ObjectInstance.is_active.is_(True))
    if after:
        query = query.filter(models.ObjectInstance.id > after)
    page = query.order_by(models.ObjectInstance.id).limit(limit + 1).all()
    more = len(page) > limit
    page = page[:limit]
    ids = [item.id for item in page]
    links: List[tuple] = []
    links_cut = False
    for start in range(0, len(ids), 500):
        chunk = (db.query(models.LinkInstance.link_type_id, models.LinkInstance.source_object_id, models.LinkInstance.target_object_id)
                     .filter(models.LinkInstance.project_id == installation.target_project_id,
                             models.LinkInstance.link_type_id.in_(link_ids),
                             models.LinkInstance.source_object_id.in_(ids[start:start + 500]))
                     .order_by(models.LinkInstance.id).limit(MAX_EXPORT_OBJECTS + 1).all())
        links_cut = links_cut or len(chunk) > MAX_EXPORT_OBJECTS
        links.extend(chunk[:MAX_EXPORT_OBJECTS])
    mask = property_masking.for_principal(db, principal, project_ids=[installation.target_project_id], object_type_ids=type_ids)
    try:
        content = ontology_interchange.export_objects(
            manifest, package_id=installation.package_id, version=installation.version, namespace=installation.namespace,
            # A value the caller may not see is left out of the file (a masked placeholder would
            # not be a value of the property's datatype).
            objects=[(item.id, item.object_type_id, {name: value for name, value in (item.properties or {}).items()
                                                     if not mask.is_masked(item.object_type_id, name)}) for item in page],
            links=[tuple(link) for link in links], fmt=format)
    except ontology_interchange.InterchangeError as exc:
        raise HTTPException(status_code=422, detail={"message": f"These objects cannot be written as {format}; try another format",
                                                     "error": str(exc)[:500]})
    return {"format": format, "installation_id": installation.id, "package_id": installation.package_id,
            "version": installation.version, "objects": len(page), "links": len(links), "links_cut": links_cut,
            "next_after": page[-1].id if more and page else None, "content": content}


@router.post("/ontology-packages/{package_id}/versions/import-rdf", status_code=201)
def import_package_version_rdf(package_id: str, body: PackageRdfImport, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    package = _package(db, package_id)
    tenancy.assert_project_permission(db, principal, package.owning_project_id, "edit")
    if bool(body.content) == bool(body.files):
        raise HTTPException(status_code=422, detail="Give either content or files, not both")
    try:
        if body.files:
            result = ontology_interchange.import_texts([(item.content, item.format) for item in body.files], package_id=package_id,
                                                       individuals=body.individuals_as_reference_data)
        else:
            result = ontology_interchange.import_text(body.content, body.format, package_id=package_id,
                                                      individuals=body.individuals_as_reference_data and body.format != "jsonschema")
    except (ontology_interchange.InterchangeError, ValueError, RecursionError) as exc:
        raise HTTPException(status_code=422, detail={"message": "The files could not be read" if body.files else "The file could not be read as " + body.format, "error": str(exc)[:500]})
    if not result.manifest.get("object_types"):
        raise HTTPException(status_code=422, detail={"message": "The file declares no class this platform can use as an object type", "import_report": result.report})
    created = create_package_version(package_id, PackageVersionCreate(version=body.version, manifest=result.manifest), principal, db)
    created["import_report"] = result.report
    return created


_RECORDS_MODELS: "OrderedDict[str, Tuple[Any, Any, Any]]" = OrderedDict()
_RECORDS_MODELS_LOCK = threading.Lock()
_RECORDS_MODELS_KEPT = 2


def _records_model(files: List[Tuple[str, str]]) -> Tuple[Any, Any, Any]:
    """A model set's triples, manifest and class ids, kept for the last two model sets by
    content: reading schema.org's model takes about a second, and its data comes a page at a
    time. The answer is a function of the files alone, so it is the same for every caller."""
    digest = hashlib.sha256()
    for content, fmt in files:
        for part in (fmt, content):
            raw = part.encode("utf-8")
            digest.update(len(raw).to_bytes(8, "big") + raw)
    key = digest.hexdigest()
    with _RECORDS_MODELS_LOCK:
        if key in _RECORDS_MODELS:
            _RECORDS_MODELS.move_to_end(key)
            return _RECORDS_MODELS[key]
    entry = ontology_interchange.read_records_model(ontology_interchange.parse_files(files))
    with _RECORDS_MODELS_LOCK:
        _RECORDS_MODELS[key] = entry
        while len(_RECORDS_MODELS) > _RECORDS_MODELS_KEPT:
            _RECORDS_MODELS.popitem(last=False)
    return entry


class RdfRecordsRequest(BaseModel):
    format: Literal["turtle", "jsonld", "rdfxml"] = "turtle"
    content: str = Field(default="", max_length=ontology_interchange.MAX_INPUT_BYTES)
    # Or several data files read as one (I64), as a model's individuals spread over its modules.
    files: List[PackageRdfFile] = Field(default_factory=list, max_length=ontology_interchange.MAX_FILES)
    # Object ids are unique across the whole platform, so a second project loading the
    # same individuals gives its records a prefix (its install namespace, say).
    id_prefix: str = Field(default="", max_length=64)
    # The model the data was written against, from its own files (I57), so references become
    # link rows of that model's link types. Nothing in it becomes a record.
    model: List[PackageRdfFile] = Field(default_factory=list, max_length=ontology_interchange.MAX_FILES)


class JsonRecordsRequest(BaseModel):
    schema_: Dict[str, Any] = Field(alias="schema")
    instances: Any
    id_prefix: str = Field(default="", max_length=64)
    # The package the schema was imported as, which names a root object with no `title` (I76).
    package_id: str = Field(default="records", min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_.:-]+$")

    model_config = {"populate_by_name": True}


@router.post("/ontology-packages/json/records")
def json_records(body: JsonRecordsRequest, principal: Principal = Depends(require_permission("view"))):
    """JSON data, as `model_dump()` writes it, as records and link rows for a JSON Schema's types (I15).

    The counterpart of `/ontology-packages/rdf/records` for a project whose model came in as
    JSON Schema. Reads nothing and writes nothing.
    """
    size = len(json.dumps(body.instances, default=str)) + len(json.dumps(body.schema_, default=str))
    if size > ontology_interchange.MAX_INPUT_BYTES:
        raise HTTPException(status_code=413, detail="The schema and instances are larger than the input limit; split the data")
    try:
        return ontology_interchange.jsonschema_instances_to_records(body.schema_, body.instances, id_prefix=body.id_prefix,
                                                                    package_id=body.package_id)
    except (ontology_interchange.InterchangeError, ValueError, RecursionError) as exc:
        raise HTTPException(status_code=422, detail={"message": "The instances could not be read against the schema", "error": str(exc)[:500]})


@router.post("/ontology-packages/rdf/records")
def rdf_records(body: RdfRecordsRequest, principal: Principal = Depends(require_permission("view"))):
    """The individuals in an RDF file as import-job records, one list per class (I9).

    Reads nothing and writes nothing: the records go to `POST /imports/json` in the project
    that installed the matching types, where a pipeline maps them with lineage. References
    between individuals also come back as `links`, one list of `source_id`/`target_id` rows
    per link type of the file's model, for a pipeline's `link_objects` step.
    """
    if bool(body.content) == bool(body.files):
        raise HTTPException(status_code=422, detail="Give either content or files, not both")
    if sum(len(item.content) for item in body.model) > ontology_interchange.MAX_SET_BYTES:
        raise HTTPException(status_code=413, detail="The model files together are larger than the input limit")
    try:
        model = manifest = class_ids = None
        if body.model:
            # One graph, each file's blank nodes kept apart (they were run together, so two
            # files' anonymous restrictions could merge), and the model read once per content:
            # a caller sends the same model with each page of data (I69).
            model, manifest, class_ids = _records_model([(item.content, item.format) for item in body.model])
        data = (ontology_interchange.parse_files([(item.content, item.format) for item in body.files]) if body.files
                else ontology_interchange.parse(body.content, body.format))
        return ontology_interchange.triples_to_records(data, id_prefix=body.id_prefix, model=model,
                                                       manifest=manifest, class_ids=class_ids)
    except (ontology_interchange.InterchangeError, ValueError, RecursionError) as exc:
        raise HTTPException(status_code=422, detail={"message": "The file could not be read as " + body.format, "error": str(exc)[:500]})
