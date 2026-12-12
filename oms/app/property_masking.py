"""
Which object properties a caller may not read, and the one place every read applies that.

R16 of GOAL_REPAIR_2026-08-23. A property whose spec says `sensitive` (or `masked`) is masked
for a caller without `view_sensitive`. Before this module the rule lived in one helper used by
`POST /api/v1/objects/query` and `POST /api/v1/graph/query`, applied to the page they returned
and nothing else. Their aggregates, filters, sort order and cursor all ran on the raw value; a
property whose status was not ACTIVE was not masked at all.

A read can give a masked value away in two ways, so the mask has two halves:

- **Returned.** `properties`, `object` and `objects` replace a masked value with `MASK_VALUE`.
- **Computed.** `refuse` answers 403 when a request filters, sorts, groups, aggregates or
  locates by a masked property. Any of those answers the value by another route: `max(salary)`
  is the salary, a group key is the value, and a filter that matches or does not is an oracle.

Clearance is the caller's own `view_sensitive` (an administrator's `*` includes it). Anything
that is not a `Principal` is uncleared: this fails closed, where `semantic_scope` falls back to
the local administrator for direct Python callers.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from . import models
from .production_auth import Principal

MASK_VALUE = "***"
SENSITIVE_PERMISSION = "view_sensitive"
# What a request names when it reads the whole properties blob at once.
EVERY_PROPERTY = "*"
# Fields of an object row that are not properties, and are never masked.
METADATA_FIELDS = frozenset({
    "id", "project_id", "object_type_id", "source_asset_id", "materialization_id",
    "is_active", "retired_at", "created_at", "updated_at", "lineage",
})


def can_view_sensitive(principal: Any) -> bool:
    return isinstance(principal, Principal) and principal.allows(SENSITIVE_PERMISSION)


def canonical(field: Any) -> Optional[str]:
    """The property a field name reads: `EVERY_PROPERTY` for the whole blob, None for row metadata.

    `properties.salary`, `salary` and `salary.amount` all read `salary`; `properties` reads every
    property at once, which is how a filter or group-by on the blob saw masked values.
    """
    name = str(field or "").strip()
    if name in {"properties", "properties."}:
        return EVERY_PROPERTY
    # An accepted merge keeps each conflicting value under lineage, so the whole lineage and
    # that key read every masked property too.
    if name == "lineage" or name.startswith("lineage.merge_conflicts"):
        return EVERY_PROPERTY
    name = name.removeprefix("properties.")
    head = name.split(".", 1)[0].split("[", 1)[0]
    if not head or head in METADATA_FIELDS:
        return None
    return head


@dataclass(frozen=True)
class PropertyMask:
    by_type: Mapping[str, FrozenSet[str]]
    cleared: bool = False

    def fields(self, object_type_id: Any) -> FrozenSet[str]:
        if self.cleared:
            return frozenset()
        return self.by_type.get(str(object_type_id), frozenset())

    @property
    def empty(self) -> bool:
        return self.cleared or not any(self.by_type.values())

    def is_masked(self, object_type_id: Any, field: Any) -> bool:
        masked = self.fields(object_type_id)
        if not masked:
            return False
        name = canonical(field)
        return name is not None and (name == EVERY_PROPERTY or name in masked)

    def masked_uses(self, object_type_id: Any, uses: Mapping[str, Iterable[Any]]) -> Dict[str, List[str]]:
        """For each use (`filter`, `order_by`, ...), the masked properties it names."""
        masked = self.fields(object_type_id)
        found: Dict[str, List[str]] = {}
        if not masked:
            return found
        for use, fields in uses.items():
            hits: set[str] = set()
            for field in fields or ():
                name = canonical(field)
                if name == EVERY_PROPERTY:
                    hits.update(masked)
                elif name in masked:
                    hits.add(name)
            if hits:
                found[use] = sorted(hits)
        return found

    def refuse(self, object_type_id: Any, uses: Mapping[str, Iterable[Any]]) -> None:
        """403 when the request computes over a masked property; nothing otherwise."""
        found = self.masked_uses(object_type_id, uses)
        if not found:
            return
        fields = sorted({name for names in found.values() for name in names})
        raise HTTPException(status_code=403, detail={
            "message": f"Masked properties cannot be used for {', '.join(sorted(found))} without {SENSITIVE_PERMISSION}",
            "object_type_id": str(object_type_id),
            "fields": fields,
            "uses": sorted(found),
        })

    def properties(self, object_type_id: Any, properties: Any) -> Any:
        masked = self.fields(object_type_id)
        if not masked or not isinstance(properties, dict):
            return properties
        return {key: (MASK_VALUE if key in masked else value) for key, value in properties.items()}

    def lineage(self, object_type_id: Any, lineage: Any) -> Any:
        """Lineage is metadata, but an accepted merge records each conflicting value in it."""
        conflicts = lineage.get("merge_conflicts") if isinstance(lineage, dict) else None
        if not isinstance(conflicts, dict) or not self.fields(object_type_id):
            return lineage
        return {**lineage, "merge_conflicts": {
            object_id: self.properties(object_type_id, values) for object_id, values in conflicts.items()}}

    def object(self, payload: Any) -> Any:
        """An object or snapshot dict (`object_type_id`, `properties`, `lineage`), masked."""
        if not isinstance(payload, dict) or not self.fields(payload.get("object_type_id")):
            return payload
        type_id = payload.get("object_type_id")
        masked = {**payload, "properties": self.properties(type_id, payload.get("properties"))}
        if "lineage" in payload:
            masked["lineage"] = self.lineage(type_id, payload.get("lineage"))
        return masked

    def objects(self, payloads: Iterable[Any]) -> List[Any]:
        return [self.object(payload) for payload in payloads]

    def change(self, payload: Any) -> Any:
        """A change event, or the outbox payload made from one: both states and the evidence's lineage."""
        if not isinstance(payload, dict) or not self.fields(payload.get("object_type_id")):
            return payload
        type_id = payload.get("object_type_id")
        masked = {**payload,
                  "before_state": self.properties(type_id, payload.get("before_state")),
                  "after_state": self.properties(type_id, payload.get("after_state"))}
        evidence = payload.get("evidence")
        if isinstance(evidence, dict) and "lineage" in evidence:
            masked["evidence"] = {**evidence, "lineage": self.lineage(type_id, evidence.get("lineage"))}
        return masked

    def geometry_masked(self, object_type_id: Any, geometry_field: Any = "geometry") -> List[str]:
        """The masked properties a geometry is read from: the field asked for, then the fallbacks."""
        masked = self.fields(object_type_id)
        return sorted(name for name in geometry_sources(geometry_field) if name in masked) if masked else []

    def profile(self, payload: Any) -> Any:
        """An object profile: the object, its spatial summary and its neighbours of any type."""
        if not isinstance(payload, dict) or self.empty:
            return payload
        masked = dict(payload)
        obj = payload.get("object")
        if isinstance(obj, dict):
            masked["object"] = self.object(obj)
            if obj.get("spatial") and self.geometry_masked(obj.get("object_type_id")):
                masked["object"] = {**masked["object"], "spatial": None}
                masked["metrics"] = {**(payload.get("metrics") or {}), "has_geometry": False}
        if isinstance(payload.get("linked_objects"), list):
            masked["linked_objects"] = self.objects(payload["linked_objects"])
        return masked

    def diff(self, object_type_id: Any, changed: Any) -> Any:
        """A `{key: {before, after}}` diff, computed on raw values: a masked key still says it changed."""
        if not isinstance(changed, dict) or not self.fields(object_type_id):
            return changed
        return {key: ({"before": MASK_VALUE, "after": MASK_VALUE} if self.is_masked(object_type_id, key) else change)
                for key, change in changed.items()}

    def listed(self) -> List[str]:
        return sorted(f"{type_id}.{field}" for type_id, fields in self.by_type.items() for field in fields) if not self.cleared else []


CLEARED = PropertyMask({}, True)

# Where `runtime.extract_geometry` looks after the field it is given.
GEOMETRY_FALLBACKS = ("geometry", "location", "geojson", "longitude", "lon", "lng", "latitude", "lat")


def geometry_sources(geometry_field: Any = "geometry") -> List[str]:
    return [str(geometry_field or "geometry"), *GEOMETRY_FALLBACKS]


def filter_fields(filters: Any) -> List[str]:
    """Every field an object-set filter names, in either shape `runtime._normalize_filters` reads."""
    if isinstance(filters, dict):
        return [str(field) for field in filters]
    if isinstance(filters, list):
        return [str(item["field"]) for item in filters if isinstance(item, dict) and "field" in item]
    return []


def _spec_flags_sensitive(spec: Any) -> bool:
    return isinstance(spec, dict) and bool(spec.get("sensitive") or spec.get("masked"))


def _live_specs(raw: Any) -> Dict[str, Any]:
    """A stored property map, flat or in the nested JSON-schema shape `{"properties": {...}}`."""
    if not isinstance(raw, dict):
        return {}
    specs = {name: spec for name, spec in raw.items() if not str(name).startswith("__")}
    nested = raw.get("properties")
    if isinstance(nested, dict) and not _spec_flags_sensitive(nested) and "base_type" not in nested:
        specs.pop("properties", None)
        specs.update({name: spec for name, spec in nested.items() if not str(name).startswith("__")})
    return specs


def sensitive_fields(
    db: Session,
    *,
    project_ids: Optional[Iterable[str]] = None,
    object_type_ids: Optional[Iterable[str]] = None,
) -> Dict[str, FrozenSet[str]]:
    """Every sensitive property, by object type, in the given projects and types (None means all).

    Read from both places a spec lives: the materialized property definitions, of any status --
    a deprecated or archived property's values are still on the objects -- and the live specs on
    the profile or the type, which writers that skip materialization leave behind.
    """
    from . import ontology_core, ontology_runtime_v1

    projects = None if project_ids is None else sorted({str(item) for item in project_ids if item})
    types = None if object_type_ids is None else sorted({str(item) for item in object_type_ids if item})
    if projects == [] or types == []:
        return {}
    found: Dict[str, set[str]] = {}

    definitions = db.query(ontology_runtime_v1.OntologyPropertyDefinition)
    if projects is not None:
        definitions = definitions.filter(ontology_runtime_v1.OntologyPropertyDefinition.project_id.in_(projects))
    if types is not None:
        definitions = definitions.filter(ontology_runtime_v1.OntologyPropertyDefinition.object_type_id.in_(types))
    for row in definitions.all():
        if _spec_flags_sensitive(row.definition or {}):
            found.setdefault(row.object_type_id, set()).add(row.property_name)

    object_types = db.query(models.ObjectType)
    if projects is not None:
        object_types = object_types.filter(models.ObjectType.project_id.in_(projects))
    if types is not None:
        object_types = object_types.filter(models.ObjectType.id.in_(types))
    object_types = object_types.all()
    if object_types:
        profiles = {row.object_type_id: row for row in db.query(ontology_core.ObjectTypeProfile).filter(
            ontology_core.ObjectTypeProfile.object_type_id.in_([row.id for row in object_types])).all()}
        for object_type in object_types:
            profile = profiles.get(object_type.id)
            for source in (object_type.properties, profile.properties if profile else None):
                for name, spec in _live_specs(source).items():
                    if _spec_flags_sensitive(spec):
                        found.setdefault(object_type.id, set()).add(str(name))
    return {type_id: frozenset(names) for type_id, names in found.items()}


def uncleared(db: Session, *, project_ids: Optional[Iterable[str]] = None,
              object_type_ids: Optional[Iterable[str]] = None) -> PropertyMask:
    """The mask for nobody in particular: what a worker or a stored result may hold."""
    return PropertyMask(sensitive_fields(db, project_ids=project_ids, object_type_ids=object_type_ids))


def for_principal(db: Session, principal: Any, *, project_ids: Optional[Iterable[str]] = None,
                  object_type_ids: Optional[Iterable[str]] = None) -> PropertyMask:
    """The caller's mask. A cleared caller costs no query."""
    if can_view_sensitive(principal):
        return CLEARED
    return uncleared(db, project_ids=project_ids, object_type_ids=object_type_ids)
