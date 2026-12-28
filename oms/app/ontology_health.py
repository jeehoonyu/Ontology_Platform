"""Operational health, governance, and generated-view services for the ontology."""
from __future__ import annotations

import json
import re
import time
import uuid
from collections import Counter
from itertools import groupby
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import Integer, JSON, String, and_, distinct, exists, func, or_
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column

from . import models, models_action, object_views_ops, ontology_core, ontology_pitfalls, ops_control, pattern_rules, platform_core, property_masking, property_pairs, runtime, tenancy, type_hierarchy, workspace_routes
from .database import Base, get_db
from .production_auth import Principal, require_permission

router = APIRouter(tags=["ontology-health"])


class OntologyHealthRun(Base):
    __tablename__ = "ontology_health_runs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    object_type_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String, nullable=False, index=True)
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    findings: Mapped[list] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[int] = mapped_column(Integer, nullable=False, index=True)


class OntologyHealthRequest(BaseModel):
    project_id: str = "default"
    object_type_id: Optional[str] = None
    stale_after_seconds: int = Field(default=30 * 24 * 60 * 60, ge=60)


class StandardViewGenerateRequest(BaseModel):
    replace: bool = False
    publish: bool = True


class OntologyPolicySimulationRequest(BaseModel):
    principal: str
    action: str = "view"
    purpose: Optional[str] = None
    resource_id: Optional[str] = None
    context: Dict[str, Any] = Field(default_factory=dict)
    hypothetical_rules: List[platform_core.PolicyRuleCreate] = Field(default_factory=list)


def _now() -> int:
    return int(time.time())


def _next_run_timestamp(db: Session, project_id: str) -> int:
    latest = db.query(OntologyHealthRun.created_at).filter(OntologyHealthRun.project_id == project_id).order_by(OntologyHealthRun.created_at.desc()).first()
    return max(_now(), int(latest[0]) + 1 if latest else 0)


def _run_dict(row: OntologyHealthRun) -> Dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "object_type_id": row.object_type_id,
        "status": row.status,
        "score": row.score,
        "summary": row.summary or {},
        "metrics": row.metrics or {},
        "findings": row.findings or [],
        "created_by": row.created_by,
        "created_at": row.created_at,
    }


def _schema_from(object_type: models.ObjectType, profile_properties: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A type's properties: its profile's when it has some, else the type's own, less the
    `__`-prefixed blobs the generator keeps there."""
    if profile_properties:
        return dict(profile_properties)
    return {
        name: spec if isinstance(spec, dict) else {"base_type": str(spec)}
        for name, spec in (object_type.properties or {}).items()
        if not str(name).startswith("__")
    }


def _property_schema(db: Session, object_type: models.ObjectType) -> tuple[Dict[str, Any], Optional[ontology_core.ObjectTypeProfile]]:
    profile = db.get(ontology_core.ObjectTypeProfile, object_type.id)
    return _schema_from(object_type, profile.properties if profile else None), profile


def _type_facts(db: Session, type_ids: List[str]) -> tuple[Dict[str, Any], set, set]:
    """Each type's profile columns, the types with an object view and the types with an
    active policy, read in batches of 500 ids, in place of three reads per type."""
    profiles: Dict[str, Any] = {}
    viewed: set = set()
    governed: set = set()
    Profile, View, Rule = ontology_core.ObjectTypeProfile, object_views_ops.OvView, platform_core.PolicyRule
    for start in range(0, len(type_ids), 500):
        batch = type_ids[start:start + 500]
        for row in db.query(Profile.object_type_id, Profile.properties, Profile.primary_key, Profile.title_key) \
                .filter(Profile.object_type_id.in_(batch)):
            profiles[row.object_type_id] = row
        viewed.update(value for (value,) in db.query(View.object_type_id).filter(View.object_type_id.in_(batch)).distinct())
        governed.update(value for (value,) in db.query(Rule.object_type_id)
                        .filter(Rule.object_type_id.in_(batch), Rule.active == True).distinct())  # noqa: E712
    return profiles, viewed, governed


SAMPLE_LIMIT = 20
_RULE_NAMES = {"InConstraintComponent": "enum", "PatternConstraintComponent": "pattern",
               "MinInclusiveConstraintComponent": "minimum", "MaxInclusiveConstraintComponent": "maximum",
               "MinExclusiveConstraintComponent": "exclusive_minimum", "MaxExclusiveConstraintComponent": "exclusive_maximum",
               "MinLengthConstraintComponent": "min_length", "MaxLengthConstraintComponent": "max_length",
               "LessThanConstraintComponent": "less_than", "LessThanOrEqualsConstraintComponent": "less_than_or_equals",
               "EqualsConstraintComponent": "equals", "DisjointConstraintComponent": "disjoint",
               "MaxCountConstraintComponent": "unique"}


def _value_rules(properties: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The six value rules a property can declare, compiled once per type.

    The same rules, with the same meanings, that `runtime._constraint_errors` applies on
    write: a pattern is searched for, bounds apply to numbers, lengths to strings and lists,
    and an archived property is not enforced.
    """
    rules: Dict[str, Dict[str, Any]] = {}
    for name, spec in properties.items():
        if not isinstance(spec, dict) or str(spec.get("status", "active")).lower() != "active":
            continue
        rule: Dict[str, Any] = {}
        if spec.get("enum"):
            rule["enum"] = list(spec["enum"])
        if spec.get("pattern"):
            try:
                rule["pattern"] = pattern_rules.compile_pattern(spec["pattern"], spec.get("pattern_flags"))
            except (re.error, ValueError):
                pass
        for key in ("minimum", "maximum", "exclusive_minimum", "exclusive_maximum", "min_length", "max_length"):
            if isinstance(spec.get(key), (int, float)) and not isinstance(spec.get(key), bool):
                rule[key] = spec[key]
        if rule:
            rules[name] = rule
    return rules


def _rule_failures(rule: Optional[Dict[str, Any]], value: Any) -> List[tuple]:
    if not rule:
        return []
    failed: List[tuple] = []
    if "enum" in rule and value not in rule["enum"]:
        failed.append(("InConstraintComponent", "is not one of the allowed values"))
    if "pattern" in rule and isinstance(value, str) and rule["pattern"].search(value) is None:
        failed.append(("PatternConstraintComponent", f"does not match {rule['pattern'].pattern!r}"))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in rule and value < rule["minimum"]:
            failed.append(("MinInclusiveConstraintComponent", f"is below {rule['minimum']}"))
        if "maximum" in rule and value > rule["maximum"]:
            failed.append(("MaxInclusiveConstraintComponent", f"is above {rule['maximum']}"))
        if "exclusive_minimum" in rule and value <= rule["exclusive_minimum"]:
            failed.append(("MinExclusiveConstraintComponent", f"is not above {rule['exclusive_minimum']}"))
        if "exclusive_maximum" in rule and value >= rule["exclusive_maximum"]:
            failed.append(("MaxExclusiveConstraintComponent", f"is not below {rule['exclusive_maximum']}"))
    if isinstance(value, (str, list)):
        if "min_length" in rule and len(value) < rule["min_length"]:
            failed.append(("MinLengthConstraintComponent", f"is shorter than {rule['min_length']}"))
        if "max_length" in rule and len(value) > rule["max_length"]:
            failed.append(("MaxLengthConstraintComponent", f"is longer than {rule['max_length']}"))
    return failed


def _sample(samples: List[Dict[str, Any]], object_id: str, path: str, value: Any, component: str, message: str) -> None:
    if len(samples) >= 3 * SAMPLE_LIMIT:
        return
    kind = "rule" if component in _RULE_NAMES else component
    if sum(1 for item in samples if ("rule" if item["component"] in _RULE_NAMES else item["component"]) == kind) < SAMPLE_LIMIT:
        shown = value if isinstance(value, (str, int, float, bool)) or value is None else json.dumps(value, default=str)[:200]
        if isinstance(shown, str):
            shown = shown[:200]
        samples.append({"focus_node": str(object_id), "path": path, "value": shown, "component": component, "message": message})


def _finding(findings: List[Dict[str, Any]], *, code: str, severity: str, category: str,
             resource_type: str, resource_id: str, title: str, detail: str,
             recommendation: str, object_type_id: Optional[str] = None, count: int = 1) -> None:
    findings.append({
        "id": f"{code.lower()}_{len(findings) + 1}",
        "code": code,
        "severity": severity,
        "category": category,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "object_type_id": object_type_id,
        "title": title,
        "detail": detail,
        "recommendation": recommendation,
        "count": count,
        # A finding with no object type opens the ontology, not a type named after its resource.
        "target_href": workspace_routes.app_url("object_type", object_type_id) if object_type_id else "/workspace/ontology",
    })


def _evaluate_health(db: Session, body: OntologyHealthRequest) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    type_query = db.query(models.ObjectType).filter(models.ObjectType.project_id == body.project_id)
    if body.object_type_id:
        type_query = type_query.filter(models.ObjectType.id == body.object_type_id)
    object_types = type_query.order_by(models.ObjectType.id).all()
    if body.object_type_id and not object_types:
        raise HTTPException(status_code=404, detail=f"ObjectType '{body.object_type_id}' not found in project '{body.project_id}'")

    type_ids = {row.id for row in object_types}
    findings: List[Dict[str, Any]] = []
    total_properties = 0
    total_objects = 0
    valid_values = 0
    checked_values = 0
    sourced_objects = 0
    typed_schemas = 0
    now = _now()
    profiles, viewed, governed = _type_facts(db, sorted(type_ids))
    # Types a package installed (I61). A shared vocabulary such as schema.org installs hundreds
    # of types a project never fills; each one had three warnings of its own, so a project of
    # 15,000 sound objects scored 0. An empty type from a package is counted in one note instead.
    from .ontology_packages import OntologyPackageResource

    from_package: set = set()
    ordered_ids = sorted(type_ids)
    for start in range(0, len(ordered_ids), 500):
        from_package.update(value for (value,) in db.query(OntologyPackageResource.resource_id).filter(
            OntologyPackageResource.target_project_id == body.project_id, OntologyPackageResource.resource_type == "object_type",
            OntologyPackageResource.resource_id.in_(ordered_ids[start:start + 500])))
    unused_package_types: List[str] = []

    type_findings: Dict[str, List[Dict[str, Any]]] = {}

    def evaluate_type(object_type: models.ObjectType, objects) -> None:
        nonlocal total_properties, typed_schemas, checked_values, valid_values, total_objects, sourced_objects
        findings: List[Dict[str, Any]] = []
        type_findings[object_type.id] = findings
        profile = profiles.get(object_type.id)
        properties = _schema_from(object_type, profile.properties if profile else None)
        total_properties += len(properties)
        typed_schemas += 1 if properties else 0
        object_count = 0
        type_sourced = 0

        if not object_type.description:
            _finding(findings, code="MISSING_DESCRIPTION", severity="WARN", category="metadata", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Object type has no description",
                     detail=f"{object_type.display_name} is harder to discover and govern without a description.",
                     recommendation="Add an operational description and ownership context.")
        if not properties:
            _finding(findings, code="EMPTY_SCHEMA", severity="ERROR", category="schema", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Object type has no visible properties",
                     detail="The object type cannot carry a useful operational state.", recommendation="Add a primary key and operational properties.")
        # A type with no profile keeps its keys in `__manager`, as a package install and the
        # versioning import write them; capture and the pipeline builder read the same place.
        manager = (object_type.properties or {}).get("__manager") if isinstance(object_type.properties, dict) else None
        manager = manager if isinstance(manager, dict) else {}
        primary_key = (profile.primary_key if profile else None) or manager.get("primary_key")
        title_key = (profile.title_key if profile else None) or manager.get("title_key")
        if not primary_key or primary_key not in properties:
            _finding(findings, code="MISSING_PRIMARY_KEY", severity="ERROR", category="identity", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Stable primary key is not configured",
                     detail="Objects cannot be deterministically hydrated or deduplicated without a primary key.",
                     recommendation="Select a stable, high-cardinality property as the primary key.")
        if not title_key or title_key not in properties:
            _finding(findings, code="MISSING_TITLE_KEY", severity="WARN", category="usability", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Human-readable title key is not configured",
                     detail="Object lists and links will fall back to opaque identifiers.", recommendation="Select a concise display property as the title key.")

        invalid_specs = [name for name, spec in properties.items() if str((spec or {}).get("base_type") or (spec or {}).get("type") or "string") not in ontology_core.FOUNDRY_BASE_TYPES and str((spec or {}).get("base_type") or (spec or {}).get("type") or "string") not in ontology_core.LOCAL_SCHEMA_TYPES]
        if invalid_specs:
            _finding(findings, code="UNSUPPORTED_PROPERTY_TYPE", severity="ERROR", category="schema", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Unsupported property base types",
                     detail=f"Unsupported type definitions: {', '.join(invalid_specs[:8])}.", recommendation="Replace them with a supported ontology base type.", count=len(invalid_specs))

        required = [name for name, spec in properties.items() if isinstance(spec, dict) and spec.get("required")]
        missing_required: Counter[str] = Counter()
        invalid_types: Counter[str] = Counter()
        rules = _value_rules(properties)
        broken_rules: Counter[tuple] = Counter()
        samples: List[Dict[str, Any]] = []
        # A stored run is readable by anyone who may view the project, so an example of a
        # sensitive property's value is kept masked whoever ran it (R16 of GOAL_REPAIR).
        sensitive = {name for name, spec in properties.items() if property_masking._spec_flags_sensitive(spec)}
        primary_values: Counter[str] = Counter()
        # A unique property's values, and the objects holding each (I38).
        unique_names = [name for name, spec in properties.items() if isinstance(spec, dict) and spec.get("unique")
                        and str(spec.get("status", "active")).lower() == "active" and name != primary_key]
        unique_holders: Dict[tuple, List[str]] = {}
        stale_count = 0
        for item in objects:
            object_count += 1
            if item.source_asset_id:
                type_sourced += 1
            values = item.properties or {}
            if now - int(item.updated_at or item.created_at or now) > body.stale_after_seconds:
                stale_count += 1
            if primary_key and values.get(primary_key) not in (None, ""):
                primary_values[str(values.get(primary_key))] += 1
            for name in unique_names:
                if values.get(name) is not None:
                    unique_holders.setdefault((name, json.dumps(values[name], sort_keys=True, default=str)), []).append(item.id)
            for name, spec in properties.items():
                value = values.get(name)
                # An empty string is a value (decision D4), as writes, SHACL `sh:minCount` and
                # JSON Schema `required` take it; a type that wants text declares `min_length: 1`.
                if name in required and value is None:
                    missing_required[name] += 1
                    _sample(samples, item.id, name, None, "MinCountConstraintComponent", f"'{name}' is required and has no value")
                if value is not None:
                    checked_values += 1
                    base_type = str((spec or {}).get("base_type") or (spec or {}).get("type") or "string") if isinstance(spec, dict) else str(spec)
                    # The write path's own check (I8): the run used a looser copy of its own,
                    # which flagged a list in a `json` property that every write accepts, and
                    # passed a geohash string in a `geopoint` property that every write refuses.
                    if runtime._matches_type(value, runtime._schema_type(spec)):
                        valid_values += 1
                        for component, message in _rule_failures(rules.get(name), value):
                            broken_rules[(name, component)] += 1
                            _sample(samples, item.id, name, value if name not in sensitive else property_masking.MASK_VALUE, component,
                                    f"'{name}' {message}")
                    else:
                        invalid_types[name] += 1
                        _sample(samples, item.id, name, value if name not in sensitive else property_masking.MASK_VALUE, "DatatypeConstraintComponent", f"'{name}' is not a {base_type}")
            # Rules between two properties of the object (I33), as the write path applies them.
            for name, component, message in property_pairs.object_failures(properties, values):
                broken_rules[(name, component)] += 1
                value = values.get(name)
                _sample(samples, item.id, name, value if name not in sensitive else property_masking.MASK_VALUE, component, message)
        for (name, _), holders in sorted(unique_holders.items()):
            if len(holders) > 1:
                # SHACL states uniqueness as at most one focus node on the inverse path, so a
                # duplicate is reported as that path's MaxCount failure.
                broken_rules[(name, "MaxCountConstraintComponent")] += len(holders) - 1
                for holder in sorted(holders)[1:]:
                    _sample(samples, holder, name, None, "MaxCountConstraintComponent",
                            f"'{name}' must be unique and {len(holders) - 1} other object(s) hold the same value")
        if missing_required:
            _finding(findings, code="REQUIRED_VALUE_MISSING", severity="ERROR", category="data_quality", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Required object values are missing",
                     detail=", ".join(f"{name}: {count}" for name, count in missing_required.most_common(6)),
                     recommendation="Correct source mappings or quarantine incomplete records.", count=sum(missing_required.values()))
            findings[-1]["samples"] = [item for item in samples if item["component"] == "MinCountConstraintComponent"]
        if invalid_types:
            _finding(findings, code="RUNTIME_TYPE_MISMATCH", severity="ERROR", category="data_quality", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Runtime values violate property types",
                     detail=", ".join(f"{name}: {count}" for name, count in invalid_types.most_common(6)),
                     recommendation="Add coercion and validation transforms before ontology hydration.", count=sum(invalid_types.values()))
            findings[-1]["samples"] = [item for item in samples if item["component"] == "DatatypeConstraintComponent"]
        if broken_rules:
            # I3 of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22: a value rule added after the data was
            # written is enforced on the next write only, so nothing ever looked at the objects
            # already stored. This counts them, per property and rule.
            _finding(findings, code="VALUE_RULE_VIOLATION", severity="ERROR", category="data_quality", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Stored values break declared value rules",
                     detail=", ".join(f"{name} ({_RULE_NAMES[component]}): {count}" for (name, component), count in broken_rules.most_common(10)),
                     recommendation="Correct the objects, or relax the rule if the data is right.", count=sum(broken_rules.values()))
            findings[-1]["samples"] = [item for item in samples if item["component"] in _RULE_NAMES]
        total_objects += object_count
        sourced_objects += type_sourced
        duplicate_count = sum(count - 1 for count in primary_values.values() if count > 1)
        if duplicate_count:
            _finding(findings, code="DUPLICATE_PRIMARY_KEY", severity="ERROR", category="identity", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Duplicate primary-key values detected",
                     detail=f"{duplicate_count} object rows conflict with an existing primary key.",
                     recommendation="Deduplicate upstream records before hydration.", count=duplicate_count)
        if object_count and stale_count:
            _finding(findings, code="STALE_OBJECTS", severity="WARN", category="freshness", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Objects have not been refreshed",
                     detail=f"{stale_count} of {object_count} objects exceed the freshness threshold.",
                     recommendation="Inspect the producing pipeline, connector, or schedule.", count=stale_count)
        if not object_count and object_type.id in from_package:
            unused_package_types.append(object_type.id)
            return
        if not object_count:
            _finding(findings, code="NO_RUNTIME_OBJECTS", severity="WARN", category="materialization", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Object type has no hydrated objects",
                     detail="The schema exists but has no operational instances.", recommendation="Map and deliver a dataset to this object type.")
        elif not type_sourced:
            _finding(findings, code="MISSING_OBJECT_LINEAGE", severity="WARN", category="lineage", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="Hydrated objects lack source dataset lineage",
                     detail="No object instance records a source asset.", recommendation="Hydrate through an ontology-output pipeline node.", count=object_count)

        if object_type.id not in viewed:
            _finding(findings, code="MISSING_OBJECT_VIEW", severity="WARN", category="usability", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="No configured object view",
                     detail="Users only receive the generated fallback presentation.", recommendation="Generate and publish a standard object view.")
        if object_type.id not in governed:
            _finding(findings, code="MISSING_POLICY_COVERAGE", severity="WARN", category="governance", resource_type="object_type",
                     resource_id=object_type.id, object_type_id=object_type.id, title="No explicit object-type policy",
                     detail="Access and action behavior currently relies on project defaults.", recommendation="Add and simulate a scoped policy before production use.")

    # Every type's objects come from one streamed statement, ordered by type, so each type's
    # rows arrive together and are folded into that type's counts before the next type's
    # begin: nothing is kept from one type to the next, as before. Until K10 of
    # GOAL_CONTINUOUS this was one statement per type, 1,000 for a project of 1,000 types.
    by_id = {row.id: row for row in object_types}
    stream = db.query(
        models.ObjectInstance.object_type_id, models.ObjectInstance.id, models.ObjectInstance.properties,
        models.ObjectInstance.updated_at, models.ObjectInstance.created_at, models.ObjectInstance.source_asset_id,
    ).filter(models.ObjectInstance.project_id == body.project_id)
    if body.object_type_id:
        stream = stream.filter(models.ObjectInstance.object_type_id == body.object_type_id)
    if object_types:
        for type_id, rows in groupby(stream.order_by(models.ObjectInstance.object_type_id).yield_per(1000),
                                     key=lambda row: row.object_type_id):
            if type_id in by_id and type_id not in type_findings:
                evaluate_type(by_id[type_id], rows)
    for object_type in object_types:
        if object_type.id not in type_findings:
            evaluate_type(object_type, iter(()))
        findings.extend(type_findings[object_type.id])
    if unused_package_types:
        _finding(findings, code="PACKAGE_TYPES_UNUSED", severity="INFO", category="materialization", resource_type="project",
                 resource_id=body.project_id, title="Installed types with no objects yet",
                 detail=f"{len(unused_package_types)} type(s) a package installed hold no objects: "
                        + ", ".join(unused_package_types[:10]) + (" and more" if len(unused_package_types) > 10 else ""),
                 recommendation="Nothing to do unless the project means to use them; load data into the ones it needs.",
                 count=len(unused_package_types))

    # With a type named, only the link types that touch it are read; the project's otherwise,
    # streamed (R18 of GOAL_REPAIR_2026-08-23).
    link_type_query = db.query(models.LinkType).filter(models.LinkType.project_id == body.project_id)
    if body.object_type_id:
        link_type_query = link_type_query.filter(or_(models.LinkType.source_object_type_id.in_(sorted(type_ids)),
                                                     models.LinkType.target_object_type_id.in_(sorted(type_ids))))
    link_types = list(link_type_query.yield_per(500))
    scoped_links = [link for link in link_types if not body.object_type_id or link.source_object_type_id in type_ids or link.target_object_type_id in type_ids]
    # Orphans and cardinality are counted in SQL. The run used to hold every object id
    # and every link of the project, though each check needs only counts per link type.
    link_query = db.query(models.LinkInstance).filter(
        models.LinkInstance.project_id == body.project_id,
        models.LinkInstance.link_type_id.in_([link.id for link in scoped_links]),
    )
    link_count = link_query.count()
    # The ends' types are looked up in batches, in place of two reads per link type.
    end_ids = sorted({str(end) for link in scoped_links for end in (link.source_object_type_id, link.target_object_type_id) if end})
    existing_types: set = set()
    for start in range(0, len(end_ids), 500):
        existing_types.update(value for (value,) in db.query(models.ObjectType.id).filter(models.ObjectType.id.in_(end_ids[start:start + 500])))
    invalid_link_types = [link for link in scoped_links
                          if link.source_object_type_id not in existing_types or link.target_object_type_id not in existing_types]
    for link in invalid_link_types:
        _finding(findings, code="BROKEN_LINK_TYPE", severity="ERROR", category="relationships", resource_type="link_type", resource_id=link.id,
                 object_type_id=link.source_object_type_id, title="Link type references a missing object type",
                 detail=f"{link.source_object_type_id} -> {link.target_object_type_id}", recommendation="Restore the object type or archive the link definition.")

    def _present(column):
        return exists().where(models.ObjectInstance.id == column, models.ObjectInstance.project_id == body.project_id)

    orphan_query = link_query.filter(or_(~_present(models.LinkInstance.source_object_id),
                                         ~_present(models.LinkInstance.target_object_id)))
    orphan_count = orphan_query.count()
    if orphan_count:
        first_orphan = orphan_query.with_entities(models.LinkInstance.id).first()[0]
        _finding(findings, code="ORPHAN_LINK_INSTANCE", severity="ERROR", category="relationships", resource_type="link_instance", resource_id=first_orphan,
                 title="Link instances reference missing objects", detail=f"{orphan_count} orphan link instances were found.",
                 recommendation="Rehydrate missing objects or quarantine the invalid links.", count=orphan_count)

    # A value seen n times adds n - 1 violations, so each total is rows minus distinct values.
    per_type = models.LinkInstance.link_type_id
    totals = dict(link_query.with_entities(per_type, func.count()).group_by(per_type).all())
    sources = dict(link_query.with_entities(per_type, func.count(distinct(models.LinkInstance.source_object_id))).group_by(per_type).all())
    targets = dict(link_query.with_entities(per_type, func.count(distinct(models.LinkInstance.target_object_id))).group_by(per_type).all())
    pair_rows = link_query.with_entities(per_type, models.LinkInstance.source_object_id, models.LinkInstance.target_object_id).distinct().subquery()
    pairs = dict(db.query(pair_rows.c.link_type_id, func.count()).group_by(pair_rows.c.link_type_id).all())
    # The write path (`runtime.validate_link_instance_candidate`) also refuses a link whose
    # ends are of the wrong types; links stored before a type changed, or by a writer that
    # skipped the check, are counted here, per link type, in one grouped read.
    mismatched = mismatched_link_ends(db, body.project_id, link_query)
    for link in scoped_links:
        if mismatched.get(link.id):
            _finding(findings, code="LINK_END_TYPE_MISMATCH", severity="ERROR", category="relationships", resource_type="link_type",
                     resource_id=link.id, object_type_id=link.source_object_type_id, title="Links join objects of the wrong types",
                     detail=f"{mismatched[link.id]} links do not join a {link.source_object_type_id} (or a type below it) to a {link.target_object_type_id} (or a type below it).",
                     recommendation="Remove or re-point these links; every write path refuses them.", count=mismatched[link.id])
    for link in scoped_links:
        # The same meanings as the write path, which reads the cardinality case-blind:
        # MANY_TO_ONE allows one target per source, ONE_TO_MANY one source per target.
        violations = cardinality_violations(link.cardinality, {
            "total": totals.get(link.id, 0), "pairs": pairs.get(link.id, 0),
            "sources": sources.get(link.id, 0), "targets": targets.get(link.id, 0)})
        if violations:
            _finding(findings, code="CARDINALITY_VIOLATION", severity="ERROR", category="relationships", resource_type="link_type", resource_id=link.id,
                     object_type_id=link.source_object_type_id, title="Link cardinality is violated",
                     detail=f"{violations} relationship assignments conflict with {link.cardinality}.",
                     recommendation="Deduplicate link inputs and enforce relationship validation.", count=violations)

    metrics = {
        "object_types": len(object_types),
        "properties": total_properties,
        "objects": total_objects,
        "link_types": len(scoped_links),
        "links": link_count,
        "schema_coverage": round(typed_schemas / len(object_types), 4) if object_types else 0,
        "type_conformance": round(valid_values / checked_values, 4) if checked_values else 1.0,
        "lineage_coverage": round(sourced_objects / total_objects, 4) if total_objects else 0,
    }
    # The share of types and link types with no error or warning, beside the score (decision D9):
    # the score falls 4 a warning, so 25 warnings make any model 0 whatever its size; this says
    # how much of the model is sound, and leaves the score as it is until D9 is decided.
    subjects = {("object_type", str(item.id)) for item in object_types} | {("link_type", str(link.id)) for link in scoped_links}
    worst = _worst_by_subject(findings, subjects)
    metrics["sound_share"] = round(sum(1 for subject in subjects if subject not in worst) / len(subjects), 4) if subjects else 1.0
    metrics["subjects"] = len(subjects)
    metrics["_score"] = health_score(findings, metrics, subjects)
    # Each type's findings were numbered within that type; number them across the run, as a
    # single list always was, so ids are unchanged.
    for position, finding in enumerate(findings, 1):
        finding["id"] = f"{finding['code'].lower()}_{position}"
    return findings, metrics


def _create_standard_view(db: Session, object_type: models.ObjectType, actor: str, replace: bool, publish: bool) -> Dict[str, Any]:
    existing = db.query(object_views_ops.OvView).filter(object_views_ops.OvView.object_type_id == object_type.id).first()
    if existing and not replace:
        return {"created": False, "view_id": existing.id, "object_type_id": object_type.id, "published_version_id": existing.published_version_id}
    if existing:
        tabs = db.query(object_views_ops.OvTab).filter(object_views_ops.OvTab.view_id == existing.id).all()
        for tab in tabs:
            db.query(object_views_ops.OvWidget).filter(object_views_ops.OvWidget.tab_id == tab.id).delete()
            db.delete(tab)
        db.query(object_views_ops.OvVersion).filter(object_views_ops.OvVersion.view_id == existing.id).delete()
        view = existing
    else:
        view = object_views_ops.OvView(
            id=f"object_view_{uuid.uuid4().hex}", object_type_id=object_type.id, form_factor="full",
            panel_mode=None, panel_config={}, auto_publish=True, created_at=_now(), updated_at=_now(),
        )
        db.add(view)
        db.flush()
    tab = object_views_ops.OvTab(
        id=f"object_view_tab_{uuid.uuid4().hex}", view_id=view.id, tab_type="workshop",
        display_name="Overview", tab_order=0, conditional_visibility={}, created_at=_now(),
    )
    db.add(tab)
    properties, _ = _property_schema(db, object_type)
    visible = list(properties)
    db.add(object_views_ops.OvWidget(
        id=f"object_view_widget_{uuid.uuid4().hex}", tab_id=tab.id, widget_type="property_list",
        widget_order=0, config={"properties": visible, "prominent_only": False}, created_at=_now(),
    ))
    linked = object_views_ops._linked_object_types(db, object_type.id)
    db.add(object_views_ops.OvWidget(
        id=f"object_view_widget_{uuid.uuid4().hex}", tab_id=tab.id, widget_type="links",
        widget_order=1, config={"link_types": [item["link_type_id"] for item in linked]}, created_at=_now(),
    ))
    view.default_tab_id = tab.id
    view.updated_at = _now()
    db.flush()
    version_id = None
    if publish:
        version = object_views_ops.OvVersion(
            id=f"object_view_version_{uuid.uuid4().hex}", view_id=view.id, version_number=1,
            is_published=True, content_snapshot=object_views_ops._view_content_snapshot(db, view),
            description="Generated standard object view", author=actor, created_at=_now(),
        )
        db.add(version)
        view.published_version_id = version.id
        version_id = version.id
    return {"created": True, "view_id": view.id, "object_type_id": object_type.id, "published_version_id": version_id, "property_count": len(visible), "link_type_count": len(linked)}


def cardinality_violations(cardinality: Optional[str], counts: Dict[str, int]) -> int:
    """Links over what `cardinality` allows, from per-link-type counts: `total` links, distinct
    `pairs`, distinct `sources` and distinct `targets`. The meanings are the write path's."""
    total = counts.get("total", 0)
    violations = total - counts.get("pairs", 0)
    rule = (cardinality or "MANY_TO_MANY").upper()
    if rule == "ONE_TO_ONE":
        violations += (total - counts.get("sources", 0)) + (total - counts.get("targets", 0))
    elif rule == "ONE_TO_MANY":
        violations += total - counts.get("targets", 0)
    elif rule == "MANY_TO_ONE":
        violations += total - counts.get("sources", 0)
    return violations


def link_rule_counts(db: Session, project_id: str, link_type_ids: List[str]) -> Dict[str, Dict[str, int]]:
    """Per link type of the project: its links, distinct pairs, sources and targets, and how many
    join present objects of other types than the link type's ends as they stand in the session
    now. Grouped reads, 500 link types at a time; link types with no links are left out."""
    out: Dict[str, Dict[str, int]] = {}
    ordered = sorted(set(link_type_ids))
    per_type = models.LinkInstance.link_type_id
    for start in range(0, len(ordered), 500):
        chunk = ordered[start:start + 500]
        links = db.query(models.LinkInstance).filter(models.LinkInstance.project_id == project_id, per_type.in_(chunk))
        for link_id, total, sources, targets in links.with_entities(
                per_type, func.count(), func.count(distinct(models.LinkInstance.source_object_id)),
                func.count(distinct(models.LinkInstance.target_object_id))).group_by(per_type):
            out[link_id] = {"total": total, "sources": sources, "targets": targets, "pairs": 0, "mismatched": 0}
        pair_rows = links.with_entities(per_type, models.LinkInstance.source_object_id, models.LinkInstance.target_object_id).distinct().subquery()
        for link_id, pairs in db.query(pair_rows.c.link_type_id, func.count()).group_by(pair_rows.c.link_type_id):
            out[link_id]["pairs"] = pairs
        for link_id, mismatched in mismatched_link_ends(db, project_id, links).items():
            out[link_id]["mismatched"] = mismatched
    return out


def mismatched_link_ends(db: Session, project_id: str, links) -> Dict[str, int]:
    """Per link type, how many of `links` (a query of the project's link instances) join present
    objects whose types are not the link type's ends or types below them (F2).

    One grouped read gives each link type's (source type, target type) pairs that differ from its
    ends exactly; those few pairs are then checked against the project's hierarchy, whose parents
    are read once for all of them, not once per link."""
    per_type = models.LinkInstance.link_type_id
    source_object, target_object = aliased(models.ObjectInstance), aliased(models.ObjectInstance)
    groups = links.join(models.LinkType, models.LinkType.id == per_type).join(
        source_object, and_(source_object.id == models.LinkInstance.source_object_id, source_object.project_id == project_id),
    ).join(
        target_object, and_(target_object.id == models.LinkInstance.target_object_id, target_object.project_id == project_id),
    ).filter(or_(source_object.object_type_id != models.LinkType.source_object_type_id,
                 target_object.object_type_id != models.LinkType.target_object_type_id)).with_entities(
        per_type, models.LinkType.source_object_type_id, models.LinkType.target_object_type_id,
        source_object.object_type_id, target_object.object_type_id, func.count(),
    ).group_by(per_type, models.LinkType.source_object_type_id, models.LinkType.target_object_type_id,
               source_object.object_type_id, target_object.object_type_id).all()
    if not groups:
        return {}
    ancestry = type_hierarchy.Ancestry(db, project_id)
    ancestry.load({row[3] for row in groups} | {row[4] for row in groups})
    out: Dict[str, int] = {}
    for link_id, source_end, target_end, source_type, target_type, count in groups:
        if not (ancestry.is_a(source_type, source_end) and ancestry.is_a(target_type, target_end)):
            out[link_id] = out.get(link_id, 0) + count
    return out


def _worst_by_subject(findings: List[Dict[str, Any]], subjects: set) -> Dict[Any, str]:
    """The worst severity among each subject's errors and warnings. A finding names its type or
    link type; one that names neither (orphan links, the project) counts against the project,
    which is then one more subject."""
    worst: Dict[Any, str] = {}
    for item in findings:
        severity = item.get("severity")
        if severity not in ("ERROR", "WARN"):
            continue
        keys = []
        if item.get("resource_type") in ("object_type", "link_type") and (item["resource_type"], str(item.get("resource_id"))) in subjects:
            keys.append((item["resource_type"], str(item.get("resource_id"))))
        if item.get("object_type_id") and ("object_type", str(item["object_type_id"])) in subjects:
            keys.append(("object_type", str(item["object_type_id"])))
        for key in keys or [("project", "")]:
            if worst.get(key) != "ERROR":
                worst[key] = severity
    return worst


# A subject with an error costs a whole share of the score, one with only warnings a quarter.
_SUBJECT_WEIGHT = {"ERROR": 1.0, "WARN": 0.25}


def health_score(findings: List[Dict[str, Any]], metrics: Dict[str, Any], subjects: set) -> int:
    """The share of the model that is sound, weighted by severity (decision D9): 100 times one
    less each flagged subject's weight over the subjects. It was 100 less 12 an error and 4 a
    warning, so 25 warnings made any model 0 whatever its size: all of FIBO with its data, 721
    warnings over 5,240 types and link types, scored 0. With no subjects, the old scale stands."""
    if not subjects:
        counts = Counter(item.get("severity") for item in findings)
        return max(0, 100 - counts["ERROR"] * 12 - counts["WARN"] * 4)
    worst = _worst_by_subject(findings, subjects)
    total = len(subjects) + (1 if ("project", "") in worst else 0)
    lost = sum(_SUBJECT_WEIGHT[severity] for severity in worst.values())
    score = int(round(100 * (1 - lost / total)))
    if worst and score == 100:
        score = 99  # a flagged model never reads as perfect
    return max(0, score)


@router.post("/ontology/health/run")
def run_ontology_health(body: OntologyHealthRequest, principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    tenancy.assert_project_permission(db, principal, body.project_id, "execute")
    findings, metrics = _evaluate_health(db, body)
    severity_counts = Counter(item["severity"] for item in findings)
    score = int(metrics.pop("_score"))
    status = "FAIL" if severity_counts["ERROR"] else ("WARN" if severity_counts["WARN"] else "PASS")
    row = OntologyHealthRun(
        id=f"ontology_health_{uuid.uuid4().hex}", project_id=body.project_id, object_type_id=body.object_type_id,
        status=status, score=score, summary={"findings": len(findings), "errors": severity_counts["ERROR"], "warnings": severity_counts["WARN"], "info": severity_counts["INFO"]},
        metrics=metrics, findings=findings, created_by=principal.id, created_at=_next_run_timestamp(db, body.project_id),
    )
    db.add(row)
    db.add(models_action.AuditLog(id=uuid.uuid4().hex, actor=principal.id, event_type="ontology.health.evaluated", subject_type="ontology_health_run", subject_id=row.id, payload={"project_id": body.project_id, "status": status, "score": score, "summary": row.summary}))
    ops_control.record_ops_event(db, source="ontology", event_type="ontology.health.evaluated", severity="high" if status == "FAIL" else ("medium" if status == "WARN" else "info"), title=f"Ontology health {status}", subject_type="ontology_health_run", subject_id=row.id, payload={"project_id": body.project_id, "score": score, "summary": row.summary}, evaluate_alerts=True)
    db.commit()
    return _run_dict(row)


@router.get("/ontology/health/runs")
def list_ontology_health_runs(project_id: str = "default", object_type_id: Optional[str] = None, limit: int = Query(25, ge=1, le=250), principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    tenancy.assert_project_permission(db, principal, project_id, "view")
    query = db.query(OntologyHealthRun).filter(OntologyHealthRun.project_id == project_id)
    if object_type_id:
        query = query.filter(OntologyHealthRun.object_type_id == object_type_id)
    rows = query.order_by(OntologyHealthRun.created_at.desc()).limit(limit).all()
    return {"count": len(rows), "runs": [_run_dict(row) for row in rows]}


@router.get("/ontology/health/latest")
def latest_ontology_health(project_id: str = "default", object_type_id: Optional[str] = None, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    tenancy.assert_project_permission(db, principal, project_id, "view")
    query = db.query(OntologyHealthRun).filter(OntologyHealthRun.project_id == project_id)
    if object_type_id:
        query = query.filter(OntologyHealthRun.object_type_id == object_type_id)
    row = query.order_by(OntologyHealthRun.created_at.desc()).first()
    return _run_dict(row) if row else {"status": "NOT_RUN", "score": None, "summary": {}, "metrics": {}, "findings": [], "project_id": project_id, "object_type_id": object_type_id, "created_at": None}


@router.get("/ontology/health/runs/{run_id}")
def get_ontology_health_run(run_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    row = db.get(OntologyHealthRun, run_id)
    if not row:
        raise HTTPException(status_code=404, detail="Ontology health run not found")
    tenancy.assert_project_permission(db, principal, row.project_id, "view")
    return _run_dict(row)


SH = "http://www.w3.org/ns/shacl#"
_DATA_CODES = {"REQUIRED_VALUE_MISSING", "RUNTIME_TYPE_MISMATCH", "VALUE_RULE_VIOLATION"}


@router.get("/ontology/health/runs/{run_id}/validation-report")
def ontology_health_validation_report(run_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    """A health run's data findings as a SHACL validation report, in JSON-LD.

    I3 of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22. SHACL (W3C Recommendation, 2017) defines
    the report: one `sh:ValidationReport` whose `sh:conforms` is true only when there are
    no results, and one `sh:ValidationResult` per failure naming the focus node, the path,
    the offending value, the constraint component and the severity. The run counts every
    failure; it keeps up to 20 examples of each kind per object type, so `results` holds
    those examples and `failures` the full count.
    """
    row = db.get(OntologyHealthRun, run_id)
    if not row:
        raise HTTPException(status_code=404, detail="Ontology health run not found")
    tenancy.assert_project_permission(db, principal, row.project_id, "view")
    data_findings = [item for item in row.findings or [] if item.get("code") in _DATA_CODES]
    failures = sum(int(item.get("count") or 0) for item in data_findings)
    results = []
    for finding in data_findings:
        for sample in finding.get("samples") or []:
            results.append({
                "@type": "sh:ValidationResult",
                "sh:focusNode": {"@id": f"urn:ontology-platform:object:{sample['focus_node']}"},
                "sh:resultPath": {"@id": f"urn:ontology-platform:property:{finding.get('object_type_id')}:{sample['path']}"},
                **({"sh:value": sample["value"]} if sample.get("value") is not None else {}),
                "sh:sourceConstraintComponent": {"@id": f"sh:{sample['component']}"},
                "sh:resultSeverity": {"@id": "sh:Violation"},
                "sh:resultMessage": sample.get("message"),
            })
    return {
        "@context": {"sh": SH},
        "@type": "sh:ValidationReport",
        "sh:conforms": failures == 0,
        "sh:result": results,
        "run_id": row.id, "project_id": row.project_id, "failures": failures, "results_shown": len(results),
    }


@router.get("/ontology/pitfalls")
def ontology_pitfalls_report(project_id: str = "default", principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    """The OOPS! catalogue pitfalls in a project's ontology (I5 of GOAL_ONTOLOGY_INTERCHANGE_2026-12-22)."""
    tenancy.assert_project_permission(db, principal, project_id, "view")
    report = ontology_pitfalls.scan(ontology_pitfalls.project_manifest(db, project_id), package=False)
    report["project_id"] = project_id
    return report


@router.get("/ui-state/ontology/health")
def ontology_health_ui_state(project_id: str = "default", object_type_id: Optional[str] = None, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    tenancy.assert_project_permission(db, principal, project_id, "view")
    query = db.query(OntologyHealthRun).filter(OntologyHealthRun.project_id == project_id)
    if object_type_id:
        query = query.filter(OntologyHealthRun.object_type_id == object_type_id)
    latest = query.order_by(OntologyHealthRun.created_at.desc()).first()
    latest_value = _run_dict(latest) if latest else {"status": "NOT_RUN", "score": None, "summary": {}, "metrics": {}, "findings": [], "created_at": None}
    return {
        "summary": {"status": latest_value["status"], "score": latest_value["score"], **latest_value.get("summary", {})},
        "primary_actions": [
            {"id": "run_health", "label": "Run health evaluation", "method": "POST", "path": "/ontology/health/run"},
            {"id": "simulate_policy", "label": "Simulate policy", "method": "POST", "path": "/ontology/policies/simulate"},
        ],
        "sections": {"metrics": latest_value.get("metrics", {}), "findings": latest_value.get("findings", []), "latest_run": latest_value},
        "evidence_links": [{"label": "Health run", "href": f"/ontology/health/runs/{latest.id}", "kind": "ontology_health_run"}] if latest else [],
        "warnings": [item for item in latest_value.get("findings", []) if item.get("severity") in {"ERROR", "WARN"}],
        "permissions": sorted(tenancy.project_permissions(db, principal, project_id)),
        "last_updated": latest_value.get("created_at"),
    }


@router.post("/ontology/object-types/{object_type_id}/generate-standard-view")
def generate_standard_object_view(object_type_id: str, body: StandardViewGenerateRequest, principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    object_type = db.get(models.ObjectType, object_type_id)
    if not object_type:
        raise HTTPException(status_code=404, detail="Object type not found")
    tenancy.assert_project_permission(db, principal, object_type.project_id, "edit")
    result = _create_standard_view(db, object_type, principal.id, body.replace, body.publish)
    db.add(models_action.AuditLog(id=uuid.uuid4().hex, actor=principal.id, event_type="ontology.object_view.generated", subject_type="object_view", subject_id=result["view_id"], payload=result))
    ops_control.record_ops_event(db, source="ontology", event_type="ontology.object_view.generated", severity="info", title=f"Standard view generated for {object_type.display_name}", subject_type="object_view", subject_id=result["view_id"], object_type_id=object_type.id, payload=result, evaluate_alerts=False, project_id=object_type.project_id)
    db.commit()
    return result


@router.post("/ontology/object-types/{object_type_id}/policies/simulate")
def simulate_object_type_policy(object_type_id: str, body: OntologyPolicySimulationRequest, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    object_type = db.get(models.ObjectType, object_type_id)
    if not object_type:
        raise HTTPException(status_code=404, detail="Object type not found")
    tenancy.assert_project_permission(db, principal, object_type.project_id, "view")
    request = platform_core.PolicySimulationRequest(
        principal=body.principal, action=body.action, resource_kind="object_type", resource_id=body.resource_id or object_type_id,
        object_type_id=object_type_id, purpose=body.purpose, context=body.context, hypothetical_rules=body.hypothetical_rules, persist=False,
    )
    evaluation = platform_core.PolicyEvaluateRequest(**request.model_dump(exclude={"hypothetical_rules", "persist"}))
    existing = platform_core._candidate_policy_rules(db, evaluation)
    now = _now()
    hypothetical = [platform_core.PolicyRule(
        id=rule.id or f"hypothetical_{index}", display_name=rule.display_name, description=rule.description,
        effect=rule.effect.upper(), principal=rule.principal, action=rule.action, resource_kind=rule.resource_kind,
        resource_id=rule.resource_id, object_type_id=rule.object_type_id or object_type_id, purpose=rule.purpose,
        condition=rule.condition, mask_properties=rule.mask_properties, row_filter=rule.row_filter, approval=rule.approval,
        break_glass_allowed=rule.break_glass_allowed, priority=rule.priority, active=rule.active, created_at=now, updated_at=now,
    ) for index, rule in enumerate(request.hypothetical_rules)]
    result = platform_core._evaluate_policy_rules(existing + hypothetical, evaluation)
    return {"object_type_id": object_type_id, "persisted": False, "decision": result, "hypothetical_rule_count": len(hypothetical)}
