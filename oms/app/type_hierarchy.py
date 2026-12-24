"""The class hierarchy an installed package keeps, read for queries that ask for it (D7).

Since I52 a package version records each object type's `parents`, and an install copies them
onto the installed type as `properties["__manager"]["parents"]`, mapped to the installed ids
(`<namespace>__<id>`). The runtime still treats every type alone; a query that names a type
covers that type only. `include_subtypes` on the object list and on object search asks for the
type and every type below it, so a FIBO `Party` list can show its `Person` objects. Returning
subtypes by default would change what every existing query returns, so it is asked for.

The walk stays inside the named type's project, follows recorded parents only, is cycle-safe
(each type is visited once) and is bounded: a set wider than `MAX_SUBTYPE_SET` is refused rather
than cut short, since a cut set would give a total that is silently wrong.
"""
from collections import defaultdict, deque
from typing import Any, Dict, List

from fastapi import HTTPException
from sqlalchemy.orm import Session

from . import models

MAX_SUBTYPE_SET = 5000


def recorded_parents(properties: Any) -> List[str]:
    """The parents an install recorded on a type, or none."""
    manager = properties.get("__manager") if isinstance(properties, dict) else None
    parents = manager.get("parents") if isinstance(manager, dict) else None
    if not isinstance(parents, list):
        return []
    return [parent for parent in parents if isinstance(parent, str) and parent]


def with_subtypes(db: Session, object_type_id: str, project_id: str, *, limit: int = MAX_SUBTYPE_SET) -> List[str]:
    """`object_type_id` first, then every type of the same project that has it as an ancestor.

    Breadth first, each level sorted by id, so the set is the same on every call.
    """
    children: Dict[str, List[str]] = defaultdict(list)
    for type_id, properties in db.query(models.ObjectType.id, models.ObjectType.properties).filter(
            models.ObjectType.project_id == project_id).all():
        for parent in recorded_parents(properties):
            if parent != type_id:
                children[parent].append(type_id)
    ordered, seen, queue = [object_type_id], {object_type_id}, deque([object_type_id])
    while queue:
        for child in sorted(children.get(queue.popleft(), ())):
            if child in seen:
                continue
            if len(ordered) >= limit:
                raise HTTPException(status_code=422, detail={
                    "message": f"'{object_type_id}' has more than {limit} types below it; name a narrower type",
                    "object_type_id": object_type_id, "limit": limit})
            seen.add(child)
            ordered.append(child)
            queue.append(child)
    return ordered
