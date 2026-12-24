"""One place every object write passes, so validation and history cannot diverge.

There were seven `ObjectInstance(...)` construction sites. Four validated their
properties and five recorded a change event, and the three that did neither were
the same three -- `ontology_core._apply_mutation_set`, `ontology_core._undo`, and
`domain_sentinel._upsert_object_instance`. One fact, three findings:

  * An object created by executing an ActionType was never validated against its
    own type, so a `create-object` mutation could write any shape at all.
  * Objects created down those paths are invisible to every temporal read, not
    stale -- `_query_source` in temporal mode reads `object_change_events` and
    never touches `object_instances`, so an object with no change event does not
    exist as far as any as-of query is concerned.
  * `validate_object_properties` read `models.ObjectType.properties`, while
    property edits are written to `ObjectTypeProfile.properties` once a profile
    exists. The two agree at creation and diverge on the first edit, so a
    property added later with `required=true` was never enforced.

The third is why validation belongs here rather than at each site: the live schema
takes a resolution step, and nine modules already do it correctly while the
validator was the one that did not.

Nothing in this module decides policy. It validates against the resolved schema,
writes the row, and records the change with its actor, source and evidence -- the
same sequence `POST /objects` already performed, made available to the paths that
did not perform it.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import Text, cast, event
from sqlalchemy.orm import Session

from . import models


def _rows_of_type(db: Session, object_type_id: str):
    """Every object of a type, whichever project holds it. Only uniqueness reads this way: a value
    is unique across the type, and narrowing to the caller's project would answer "free" for a
    value another project's object holds. A caller names no object it was not allowed to see."""
    return db.query(models.ObjectInstance).filter(models.ObjectInstance.object_type_id == object_type_id)


def holding_value(db: Session, object_type_id: str, key: str, value: Any) -> List[models.ObjectInstance]:
    """The objects of a type whose `key` property equals `value`, as Python's `==` judges it.

    A primary-key check used to load every object of the type and compare in Python, so
    each create read the whole type. For a string or an integer the database narrows the
    rows first, by the property's text, and Python still makes the final comparison, so
    `5` and `"5"` stay distinct as they were. Any other value keeps the full scan, because
    its text form differs between databases and a narrowing must never drop a match.
    """
    query = _rows_of_type(db, object_type_id)
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        query = query.filter(cast(models.ObjectInstance.properties[key].as_string(), Text) == str(value))
    return [row for row in query.all() if (row.properties or {}).get(key) == value]


def _now() -> int:
    from .runtime import now_ts

    return now_ts()


def resolved_schema(db: Session, object_type: models.ObjectType) -> Dict[str, Any]:
    """The schema as it stands now, from the profile when one exists.

    Delegates to `ontology_runtime_v1._property_specs`, which is the resolution
    `ontology_health`, `pipeline_builder_ops` and the typed query path all already
    use. Duplicating it here is how the two stores drifted apart in the first
    place.

    Guarded on the table existing, the way `record_object_change` and
    `ontology_interfaces_ops` are. Compatibility routers and several suite tests
    construct a deliberate subset of the schema, and a validator that raises
    `no such table: object_type_profiles` on them has not found a schema
    violation -- it has found its own dependency. Where the profile is absent the
    object type's own column is the whole truth, which is exactly the state this
    resolution exists to handle.
    """
    from . import ontology_runtime_v1

    if not _profiles_table_present(db):
        return {name: spec for name, spec in (object_type.properties or {}).items()
                if not str(name).startswith("__")}

    specs, _profile = ontology_runtime_v1._property_specs(db, object_type)
    return specs


def _profiles_table_present(db: Session) -> bool:
    """Ask the catalog once per session, not once per object.

    `sa_inspect(bind)` builds a fresh Inspector with a fresh cache, so calling it
    per record issues one `PRAGMA table_info` per record -- 100 records, 100
    catalog round-trips. That is the shape `audit_request_cost` exists to catch
    (`/health/ready` at 275) and it was measured here at 16x the repeat ceiling
    before it reached a route. The answer cannot change within a session in any
    way this code should react to, so it is cached on the session's own `info`.
    """
    from sqlalchemy import inspect as sa_inspect

    from . import ontology_core

    cache = db.info.setdefault("_object_writes_catalog", {})
    if "profiles" not in cache:
        bind = db.get_bind()
        cache["profiles"] = bool(
            bind is not None
            and sa_inspect(bind).has_table(ontology_core.ObjectTypeProfile.__tablename__))
    return cache["profiles"]


def schema_resolver(db: Session):
    """A resolver that answers once per object type, for callers in a loop.

    Resolving the schema is a per-*type* question asked from per-*record* code.
    `hydrate_objects` runs the loop ten million rows wide in the benchmarks, and
    `validate_ontology_integrity` sweeps every object in a project, so the
    difference between resolving once and resolving per row is the difference
    between a constant and an N. The cache lives as long as the loop, not the
    session, so a schema edited between operations is still seen.
    """
    cache: Dict[str, Dict[str, Any]] = {}

    def resolve(object_type: models.ObjectType) -> Dict[str, Any]:
        if object_type.id not in cache:
            cache[object_type.id] = resolved_schema(db, object_type)
        return cache[object_type.id]

    return resolve


def drop_unrepresentable_nulls(schema: Dict[str, Any],
                               properties: Dict[str, Any]) -> Dict[str, Any]:
    """Remove `None`s the declared type cannot hold, because absence is the ontology's word for them.

    The property language has `required` and no `nullable`. It can say a typed
    property must be present and it can say nothing at all, but it cannot say
    "a string or no string" -- so an unset optional value has exactly one
    representation, which is absence.

    Three independent writers produced `None` into a typed property and each was
    right to: `domain_sentinel` from an `Optional[str] = None` argument,
    `asset_reliability_scenario` from a source row with no `status`, and
    `pipeline_builder_ops`, whose own contract check returns True for None on
    purpose and enforces requiredness separately. Nothing objected while writes
    validated against `ObjectType.properties`, which stops being updated once a
    profile exists. Validating against the profile turned all three into 422s.

    Fixing it three times would have left the fourth writer to find it again, so
    the rule lives here. It is narrow on purpose: a `None` is dropped only where
    the declared type would reject it, so a property declared `json` -- whose
    matcher accepts None -- keeps a null that was meant.

    This does not weaken `required`. A required property that is absent is still
    an error, and it is the same error whether it arrived missing or as None.
    """
    from .runtime import _matches_type, _schema_type

    surviving = {}
    for name, value in (properties or {}).items():
        if value is None:
            spec = schema.get(name)
            if spec is not None and not _matches_type(None, _schema_type(spec)):
                continue
        surviving[name] = value
    return surviving


def validate(db: Session, object_type: models.ObjectType,
             properties: Dict[str, Any]) -> List[str]:
    return _validate_against(object_type, properties, resolved_schema(db, object_type))


def _validate_against(object_type: models.ObjectType, properties: Dict[str, Any],
                      schema: Dict[str, Any]) -> List[str]:
    from .runtime import validate_object_properties

    return validate_object_properties(object_type, properties or {}, schema=schema)


# After this many checks of one property in one transaction, its values are read once and kept
# for the rest of the transaction: a batch of N writes then costs one read, not N scans.
UNIQUE_CACHE_AFTER = 20
_UNIQUE_KEY = "unique_values"


def _value_key(value: Any) -> Any:
    import json

    return json.dumps(value, sort_keys=True, default=str) if isinstance(value, (dict, list)) else (type(value).__name__, value)


def _flush_pending(db: Session) -> None:
    if any(isinstance(item, models.ObjectInstance) for item in (*db.new, *db.dirty, *db.deleted)):
        db.flush()


def _held(db: Session, object_type_id: str, name: str, value: Any, object_id: Optional[str]) -> bool:
    """Whether another object of the type holds `value` in `name`, as the database says once pending writes are flushed."""
    _flush_pending(db)
    return any(row.id != object_id for row in holding_value(db, object_type_id, name, value))


def unique_errors(db: Session, object_type_id: str, schema: Dict[str, Any], properties: Dict[str, Any],
                  object_id: Optional[str], before: Optional[Dict[str, Any]] = None) -> List[str]:
    """A refusal for each `unique` property whose value another object of the type holds (I38).

    Only a type that declares a unique property pays for this check. Objects created or changed
    earlier in the same transaction are flushed first, because the session does not flush on its
    own and a batch that writes the same value twice must be refused like two separate writes.

    A long batch would scan the type once per write. So once a property has been checked
    UNIQUE_CACHE_AFTER times in a transaction, its values are read once into the session and
    kept current by each write that passes; the cache is dropped at commit or rollback. A value
    the cache says is taken is confirmed against the database before it is refused, so an object
    deleted meanwhile never causes a false refusal."""
    names = [name for name, spec in (schema or {}).items()
             if isinstance(spec, dict) and spec.get("unique") and str(spec.get("status", "active")).lower() == "active"
             and (properties or {}).get(name) is not None]
    if not names:
        return []
    store = db.info.setdefault(_UNIQUE_KEY, {})
    errors: List[str] = []
    for name in names:
        key = (object_type_id, name)
        value = properties[name]
        entry = store.setdefault(key, {"checks": 0, "values": None})
        entry["checks"] += 1
        if entry["values"] is None and entry["checks"] > UNIQUE_CACHE_AFTER:
            _flush_pending(db)
            values: Dict[Any, set] = {}
            for row in _rows_of_type(db, object_type_id):
                held = (row.properties or {}).get(name)
                if held is not None:
                    values.setdefault(_value_key(held), set()).add(row.id)
            entry["values"] = values
        if entry["values"] is None:
            taken = _held(db, object_type_id, name, value, object_id)
        else:
            holders = entry["values"].get(_value_key(value), set()) - {object_id}
            taken = bool(holders) and _held(db, object_type_id, name, value, object_id)
        if taken:
            errors.append(f"Property '{name}' must be unique, and another object of this type already holds this value")
    if not errors and object_id is not None:
        # The write will go ahead: keep any cache of these properties current.
        for name in names:
            entry = store.get((object_type_id, name))
            if entry and entry["values"] is not None:
                if before and before.get(name) is not None:
                    entry["values"].get(_value_key(before[name]), set()).discard(object_id)
                entry["values"].setdefault(_value_key(properties[name]), set()).add(object_id)
    return errors


def _drop_unique_cache(session: Session, *args: Any) -> None:
    session.info.pop(_UNIQUE_KEY, None)


for _event in ("after_commit", "after_rollback", "after_soft_rollback"):
    event.listen(Session, _event, _drop_unique_cache)


def _object_type(db: Session, object_type_id: str) -> Optional[models.ObjectType]:
    return db.get(models.ObjectType, object_type_id)


def create_object(
    db: Session,
    *,
    object_id: str,
    object_type_id: str,
    project_id: str,
    properties: Dict[str, Any],
    actor: str,
    event_type: str,
    source_type: str,
    source_id: Optional[str] = None,
    source_asset_id: Optional[str] = None,
    lineage: Optional[Dict[str, Any]] = None,
    evidence: Optional[Dict[str, Any]] = None,
    now: Optional[int] = None,
    valid_from: Optional[int] = None,
    object_type: Optional[models.ObjectType] = None,
    materialization_id: Optional[str] = None,
    is_active: Optional[bool] = None,
    retired_at: Optional[int] = None,
    schema: Optional[Dict[str, Any]] = None,
) -> models.ObjectInstance:
    """Create one object, validated against its live schema, with its history.

    The materialization columns are named rather than left to the caller to set
    afterwards: `is_active` has a mapped default that SQLAlchemy applies at
    flush, and a caller that assigns it after construction writes a value the
    outbox payload has already read as None. That exact bug was found once
    already, in a6a4218.

    `schema` is for callers in a loop that already hold the type's live schema
    from `schema_resolver`. Resolving it here reads the profile, and for a type
    with no profile `db.get` has nothing to cache, so every call reads again.
    """
    stamp = now if now is not None else _now()
    declared = object_type if object_type is not None else _object_type(db, object_type_id)

    if declared is not None:
        live = schema if schema is not None else resolved_schema(db, declared)
        properties = drop_unrepresentable_nulls(live, properties or {})
        errors = _validate_against(declared, properties, live)
        errors = errors or unique_errors(db, object_type_id, live, properties, object_id)
        if errors:
            raise HTTPException(status_code=422, detail=errors)

    optional: Dict[str, Any] = {}
    if materialization_id is not None:
        optional["materialization_id"] = materialization_id
    if is_active is not None:
        optional["is_active"] = is_active
    if retired_at is not None:
        optional["retired_at"] = retired_at

    instance = models.ObjectInstance(
        id=object_id,
        project_id=project_id,
        object_type_id=object_type_id,
        properties=properties or {},
        source_asset_id=source_asset_id,
        lineage=lineage or {},
        created_at=stamp,
        updated_at=stamp,
        **optional,
    )
    db.add(instance)
    _record(db, instance, before_state={}, event_type=event_type, actor=actor,
            source_type=source_type, source_id=source_id, evidence=evidence,
            valid_from=valid_from)
    return instance


def update_object(
    db: Session,
    instance: models.ObjectInstance,
    *,
    properties: Dict[str, Any],
    actor: str,
    event_type: str,
    source_type: str,
    source_id: Optional[str] = None,
    lineage: Optional[Dict[str, Any]] = None,
    evidence: Optional[Dict[str, Any]] = None,
    now: Optional[int] = None,
    valid_from: Optional[int] = None,
    merge: bool = True,
    schema: Optional[Dict[str, Any]] = None,
) -> Tuple[models.ObjectInstance, Dict[str, Any]]:
    """Apply a property change, validated, with its history. Returns the before-state.

    `merge` is not a policy switch: the callers genuinely differ. An action
    mutation sets named keys and leaves the rest, while a pipeline hydration
    replaces the row. Both need the same validation and the same change event,
    which is what this exists to guarantee. `schema` is as for `create_object`.
    """
    stamp = now if now is not None else _now()
    before = dict(instance.properties or {})
    after = {**before, **(properties or {})} if merge else dict(properties or {})

    declared = _object_type(db, instance.object_type_id)
    if declared is not None:
        live = schema if schema is not None else resolved_schema(db, declared)
        after = drop_unrepresentable_nulls(live, after)
        errors = _validate_against(declared, after, live)
        changed = {name: value for name, value in after.items() if before.get(name) != value}
        errors = errors or unique_errors(db, instance.object_type_id, live, changed, instance.id, before)
        if errors:
            raise HTTPException(status_code=422, detail=errors)

    instance.properties = after
    if lineage:
        instance.lineage = {**(instance.lineage or {}), **lineage}
    instance.updated_at = stamp

    _record(db, instance, before_state=before, event_type=event_type, actor=actor,
            source_type=source_type, source_id=source_id, evidence=evidence,
            valid_from=valid_from)
    return instance, before


def _record(db: Session, instance: models.ObjectInstance, *, before_state: Dict[str, Any],
            event_type: str, actor: str, source_type: str,
            source_id: Optional[str], evidence: Optional[Dict[str, Any]],
            valid_from: Optional[int] = None) -> None:
    """Append the change event, and the snapshot the decision plane reads.

    Both are best-effort against a partial schema, the way the change recorder
    already is: compatibility routers construct a subset of the tables on
    purpose, and a write that fails because the history table is absent would
    break them for a record nothing in that configuration reads.
    """
    from . import ontology_runtime_v1

    ontology_runtime_v1.record_object_change(
        db, instance,
        before_state=before_state,
        event_type=event_type,
        actor=actor,
        source_type=source_type,
        source_id=source_id,
        evidence=evidence or {},
        # When a caller knows the business time a change took effect, the record
        # carries it. Absent one, the recorder stamps the transaction time, which
        # is what every caller did implicitly before there was a way to say
        # otherwise.
        valid_from=valid_from,
    )
    try:
        from . import decision_intelligence

        decision_intelligence.record_object_snapshot(
            db, instance, event_type=event_type, actor=actor,
            source_type=source_type, source_id=source_id,
        )
    except Exception:
        # The snapshot is a read model. Losing it must not lose the write or the
        # change event, which are the record of what happened.
        pass
