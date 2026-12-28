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

Link ends (F2 of PLAN_EVALS_ROUND_2026-12-28): a link end declared as type T takes an object of T
or of any type below T in the same project, as OWL reads `rdfs:domain` and `rdfs:range`. Every
place that checks a link's ends asks `Ancestry.is_a`; an exact match never reads anything, and a
batch reads the parents it needs level by level (500 ids a query), not once per link.
"""
from collections import defaultdict, deque
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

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


class Ancestry:
    """Which types each type of one project is: itself and every type above it, by recorded parents.

    Parents are read on demand and kept, so a batch asks `load` once with every type it holds and
    each later `is_a` is answered from memory. A parent that is not a type of this project (one
    in another project, or one that no longer exists) is not followed: the hierarchy never crosses
    a project. Cycle-safe: each type is read once and the walk upward visits each type once.
    """

    def __init__(self, db: Optional[Session], project_id: str, rows: Optional[Iterable[Tuple[str, Any]]] = None):
        self.db, self.project_id = db, project_id
        self._parents: Dict[str, List[str]] = {}
        self._absent: Set[str] = set()
        self._above: Dict[str, Set[str]] = {}
        if rows is not None:
            # The caller already holds every type of the project (id, properties): nothing is read.
            for type_id, properties in rows:
                self._parents[str(type_id)] = recorded_parents(properties)
            self.db = None

    def load(self, type_ids: Iterable[str]) -> None:
        """Read the parents of `type_ids` and of every type above them, a level at a time."""
        frontier = sorted({str(type_id) for type_id in type_ids if type_id} - set(self._parents) - self._absent)
        if self.db is None:
            # Built from rows that hold every type of the project: an id not among them is absent.
            self._absent.update(frontier)
            return
        while frontier:
            found: Dict[str, List[str]] = {}
            for start in range(0, len(frontier), 500):
                chunk = frontier[start:start + 500]
                for type_id, properties in self.db.query(models.ObjectType.id, models.ObjectType.properties).filter(
                        models.ObjectType.project_id == self.project_id,
                        models.ObjectType.id.in_(chunk)).limit(len(chunk)).all():
                    found[type_id] = recorded_parents(properties)
            self._parents.update(found)
            self._absent.update(set(frontier) - set(found))
            frontier = sorted({parent for parents in found.values() for parent in parents}
                              - set(self._parents) - self._absent)

    def above(self, type_id: str) -> Set[str]:
        """The types of this project above `type_id` (itself left out)."""
        if type_id in self._above:
            return self._above[type_id]
        self.load([type_id])
        out: Set[str] = set()
        stack = [parent for parent in self._parents.get(type_id, ()) if parent in self._parents]
        while stack:
            parent = stack.pop()
            if parent in out or parent == type_id:
                continue
            out.add(parent)
            stack.extend(grand for grand in self._parents.get(parent, ()) if grand in self._parents and grand not in out)
        self._above[type_id] = out
        return out

    def is_a(self, type_id: Optional[str], end_type_id: Optional[str]) -> bool:
        """Whether an object of `type_id` may stand at a link end declared as `end_type_id`."""
        if not type_id or not end_type_id:
            return False
        if type_id == end_type_id:
            return True
        return end_type_id in self.above(type_id)


def link_end_errors(ancestry: Ancestry, link_type: Any, source: Any, target: Any) -> List[str]:
    """The messages for a link whose ends are not of the link type's end types or below them."""
    errors: List[str] = []
    if not ancestry.is_a(source.object_type_id, link_type.source_object_type_id):
        errors.append(f"Source object '{source.id}' has type '{source.object_type_id}', expected "
                      f"'{link_type.source_object_type_id}' or a type below it")
    if not ancestry.is_a(target.object_type_id, link_type.target_object_type_id):
        errors.append(f"Target object '{target.id}' has type '{target.object_type_id}', expected "
                      f"'{link_type.target_object_type_id}' or a type below it")
    return errors
