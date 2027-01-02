"""Links between connected files (PLAN_FILE_SOURCES_2027-01-02).

Each connected file becomes a type of its own, so two modules' files that speak of the same
thing, a ticker or a date, were islands: an agent could read the trade decision for SPY and the
chart levels for SPY, but nothing said they were about the same SPY, and `search_around` had
nothing to follow. This module makes that link, and keeps it current as the files change.

**When two files are linked.** File B is keyed by one column (its key names one row each), and
file A has a column of the same name (compared without case or punctuation, so `Ticker` and
`ticker` match). A's value in that column then names a row of B. The link is made only when the
values agree: at least half of A's distinct values are keys of B, and at least two are (one, when
A has only one value). A column that merely shares a name, such as `score` or `value`, is never a
key, so it never links. Dates are compared on the day: `2026-06-30` and `2026-06-30T00:00:00`
name the same day, unless B keys two rows on one day, in which case that day links nowhere.

A file keyed by the same column as B (two lists of tickers, two daily series) gets one link type,
from the file whose id sorts first, each row to its one partner. A list inside a JSON file that is
one record (a history inside a signal) is linked to that record: every row of the list belongs to
it. Two files of the same type are not linked to each other.

**Keeping them current.** `refresh` runs inside each load that changed something, and inside
disconnecting a file, in the same transaction. It works out the link types and links the files
call for now and makes the stored ones match: new links are added, links to a row that is gone or
retired are removed, a type no file calls for any more is removed with its links. Only link types
this module made are touched; they are marked by their description.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from . import models

MARK = "Made from connected files: "
MATCH_SHARE = 0.5
MATCHES_MIN = 2
SOURCES_LINKED_MAX = 500
DELETE_BATCH = 500
_DAY = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T][0-9:.+\-Z]*$")
_DATE_VALUE = re.compile(r"^\d{4}-\d{2}-\d{2}([ T][0-9:.+\-Z]*)?$")
_ID_PART = re.compile(r"[^A-Za-z0-9_]")
# Key names that say nothing of what they hold: a JSON object keyed by name (`key`, `map_key`), or
# pandas' index. A file keyed by one of these is matched by its values, from columns that hold names.
GENERIC_KEYS = ("key", "map_key", "index")
NAME_HINTS = ("ticker", "symbol", "code", "id", "name", "fund", "date", "asof")
TICKER_NAMES = ("ticker", "tickers", "symbol", "sym", "symbolcode", "tickersymbol", "secid")
DATE_NAMES = ("date", "day", "asof", "asofdate", "asofutc", "tradedate", "datetime", "timestamp")


def column_name(name: str) -> str:
    """A column's name as compared across files: lower case, letters and digits only."""
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _value_text(value: Any) -> Optional[str]:
    """A cell as compared across files, or None for an empty cell or one that cannot name a row."""
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    if isinstance(value, float):
        if value != value or not value.is_integer():
            return None
        value = int(value)
    text = str(value).strip()
    if not text:
        return None
    day = _DAY.match(text)
    return day.group(1) if day else text


def link_type_id(source_type: str, column: str, target_type: str) -> str:
    """A readable id an agent can name: `<from type>__<column>__<to type>`, shortened with a hash
    when long. Types are unique across the platform, so the id is too."""
    readable = f"{source_type}__{_ID_PART.sub('_', column) or 'col'}__{target_type}"
    if len(readable) <= 120:
        return readable
    digest = hashlib.sha1(readable.encode("utf-8")).hexdigest()[:12]
    return f"{readable[:100]}__{digest}"


def _active_rows(db: Session, source) -> List[Tuple[str, Dict[str, Any]]]:
    rows = (db.query(models.ObjectInstance.id, models.ObjectInstance.properties)
            .filter(models.ObjectInstance.project_id == source.project_id,
                    models.ObjectInstance.object_type_id == source.object_type_id,
                    models.ObjectInstance.id.startswith(source.id_prefix, autoescape=True),
                    models.ObjectInstance.is_active.is_(True))
            .yield_per(1000))
    return [(object_id, properties or {}) for object_id, properties in rows]


def _key_index(rows: Iterable[Tuple[str, Dict[str, Any]]], key: str) -> Dict[str, str]:
    """Key text to object id; a key two rows share (after dates are cut to the day) names neither."""
    index: Dict[str, str] = {}
    shared: Set[str] = set()
    for object_id, properties in rows:
        text = _value_text(properties.get(key))
        if text is None:
            continue
        if text in index:
            shared.add(text)
        index[text] = object_id
    for text in shared:
        index.pop(text, None)
    return index


def column_kind(name: str) -> Optional[str]:
    """What a column's name says it holds, when it says: a ticker (`ticker`, `symbol`, `Sym`,
    `symbolCode`) or a date (`date`, `as_of`, `observation_date`, `report_date_as_yyyy_mm_dd`)."""
    compared = column_name(name)
    if compared in TICKER_NAMES:
        return "ticker"
    if compared in DATE_NAMES or compared.endswith("date") or compared.startswith("date") or compared.startswith("reportdate"):
        return "date"
    return None


def _kinds(rows: List[Tuple[str, Dict[str, Any]]], columns: Dict[str, str]) -> Dict[str, Optional[str]]:
    """Each column's kind: what its name says, or a date when every value is one (pandas writes a
    date index as `index`)."""
    kinds: Dict[str, Optional[str]] = {}
    for column in columns.values():
        kind = column_kind(column)
        if kind is None:
            values = [properties.get(column) for _object_id, properties in rows if properties.get(column) is not None]
            if values and all(isinstance(value, str) and _DATE_VALUE.match(value) for value in values):
                kind = "date"
        kinds[column] = kind
    return kinds


def _columns_for(columns: Dict[str, str], kinds: Dict[str, Optional[str]], key: str, key_kind: Optional[str],
                 generic: bool) -> List[Tuple[str, bool]]:
    """The source's columns that may name a row of a file keyed by `key`, each with whether one
    agreeing value is enough: the column of the key's own name, and each column of the key's
    kind (a ticker, a date) may link on one value; for a file keyed by a generic name (a JSON
    object keyed by name writes its names to `key`), a column whose name says it holds a name or
    code needs two. The values decide. The key's own name comes first, then its kind, then the
    rest, in name order."""
    compared_key = column_name(key)
    found: List[Tuple[int, str, str, bool]] = []
    for compared, column in columns.items():
        kind = kinds.get(column)
        if compared == compared_key and not generic:
            found.append((0, compared, column, True))
        elif key_kind is not None and kind == key_kind:
            found.append((1, compared, column, True))
        elif generic and (kind is not None or any(compared == hint or compared.endswith(hint) for hint in NAME_HINTS)):
            found.append((2 if kind == "ticker" else 3, compared, column, False))
    return [(column, single) for _order, _compared, column, single in sorted(found)]


def _match(source, target, column: str, index: Dict[str, str], rows, add, single_ok: bool) -> None:
    """Link `source` to `target` through `column` when its values agree with the target's keys: at
    least half of its distinct values are keys, and at least two are. A column named as the key
    may link on one value (a signal's one date names that day's bar); a column matched only by what
    it holds needs two, so one value that happens to agree (a file named `A`, a group `A`) links
    nothing."""
    # Keyed by this column itself, each row names at most one row of the target: one to one.
    same_key = list(source.key_fields or []) == [column]
    links: Dict[str, str] = {}
    values: Set[str] = set()
    matched: Set[str] = set()
    for object_id, properties in rows[source.id]:
        text = _value_text(properties.get(column))
        if text is None:
            continue
        values.add(text)
        target_id = index.get(text)
        if target_id is not None:
            matched.add(text)
            links[object_id] = target_id
    least = 1 if single_ok else MATCHES_MIN
    if not values or len(matched) < least or len(matched) < MATCH_SHARE * len(values):
        return
    add(source, target, column, "ONE_TO_ONE" if same_key else "MANY_TO_ONE", links,
        f"{source.id} column {column} names a row of {target.id} ({len(matched)} of {len(values)} values do).")


def plan(db: Session, project_id: str) -> Dict[str, Dict[str, Any]]:
    """The link types the project's connected files call for now, each with its links
    (link id to source and target object ids)."""
    from .file_sources import FileSource

    sources = (db.query(FileSource).filter(FileSource.project_id == project_id)
               .order_by(FileSource.id).limit(SOURCES_LINKED_MAX).all())
    rows = {source.id: _active_rows(db, source) for source in sources}
    columns: Dict[str, Dict[str, str]] = {}
    for source in sources:
        seen: Dict[str, str] = {}
        for _object_id, properties in rows[source.id]:
            for name in properties:
                seen.setdefault(column_name(name), name)
        columns[source.id] = seen
    kinds = {source.id: _kinds(rows[source.id], columns[source.id]) for source in sources}
    wanted: Dict[str, Dict[str, Any]] = {}

    linked_pairs: Set[Tuple[str, str]] = set()

    def add(source, target, column: str, cardinality: str, links: Dict[str, str], description: str) -> None:
        type_id = link_type_id(source.object_type_id, column, target.object_type_id)
        if type_id in wanted or not links or (source.id, target.id) in linked_pairs:
            return  # one link type from a file to another: its first column that agrees
        linked_pairs.add((source.id, target.id))
        wanted[type_id] = {
            "source": source, "target": target, "column": column, "cardinality": cardinality,
            "display_name": f"{source.id} {column} names {target.id}" if column != "in" else f"{source.id} in {target.id}",
            "description": MARK + description,
            "links": {f"{type_id}:{object_id}": (object_id, target_id) for object_id, target_id in links.items()},
        }

    by_id = {source.id: source for source in sources}
    for target in sources:
        if len(target.key_fields or []) != 1:
            continue
        key = target.key_fields[0]
        index = _key_index(rows[target.id], key)
        if not index:
            continue
        generic = key in GENERIC_KEYS
        key_kind = kinds[target.id].get(key) if key in kinds[target.id] else column_kind(key)
        for source in sources:
            if source.id == target.id or source.object_type_id == target.object_type_id:
                continue
            for column, single_ok in _columns_for(columns[source.id], kinds[source.id], key, key_kind, generic):
                _match(source, target, column, index, rows, add, single_ok)
    # Two files that each name the other's rows (two lists of the same funds, each keyed by its own
    # `key`) say one thing twice: the link from the id that sorts first is kept.
    pairs = {(spec["source"].id, spec["target"].id): type_id for type_id, spec in wanted.items()}
    for (source_id, target_id), type_id in pairs.items():
        if source_id > target_id and (target_id, source_id) in pairs:
            wanted.pop(type_id, None)
    for child in sources:
        parent = by_id.get(child.parent_id or "")
        if parent is None or child.object_type_id == parent.object_type_id or len(rows[parent.id]) != 1:
            continue
        parent_id = rows[parent.id][0][0]
        add(child, parent, "in", "MANY_TO_ONE", {object_id: parent_id for object_id, _ in rows[child.id]},
            f"each row of {child.id} is part of the one record of {parent.id}.")
    return wanted


def _stored_types(db: Session, project_id: str) -> Dict[str, models.LinkType]:
    return {row.id: row for row in db.query(models.LinkType)
            .filter(models.LinkType.project_id == project_id, models.LinkType.description.startswith(MARK, autoescape=True))
            .all()}


def _delete_links(db: Session, project_id: str, type_id: str, link_ids: Optional[List[str]] = None) -> int:
    query = db.query(models.LinkInstance).filter(models.LinkInstance.project_id == project_id,
                                                 models.LinkInstance.link_type_id == type_id)
    if link_ids is None:
        return query.delete(synchronize_session=False)
    removed = 0
    for start in range(0, len(link_ids), DELETE_BATCH):
        removed += (db.query(models.LinkInstance)
                    .filter(models.LinkInstance.project_id == project_id, models.LinkInstance.link_type_id == type_id,
                            models.LinkInstance.id.in_(link_ids[start:start + DELETE_BATCH]))
                    .delete(synchronize_session=False))
    return removed


def enabled() -> bool:
    """Links are made unless ONTOLOGY_FILE_SOURCE_LINKS is `off` (or `0`, `false`): a deployment
    that wants none, or a measure of what they change (the real-model eval's modules suite)."""
    return os.environ.get("ONTOLOGY_FILE_SOURCE_LINKS", "on").strip().lower() not in ("off", "0", "false", "no")


def refresh(db: Session, project_id: str) -> Dict[str, Any]:
    """Make the stored link types and links between the project's connected files match what
    the files call for now. Flushes; the caller commits. Switched off, it changes nothing."""
    if not enabled():
        return {"link_types": 0, "links": 0, "added": 0, "removed": 0, "types_added": 0, "types_removed": 0,
                "switched_off": True}
    db.flush()
    wanted = plan(db, project_id)
    stored = _stored_types(db, project_id)
    now = int(time.time())
    counts = {"link_types": len(wanted), "links": 0, "added": 0, "removed": 0, "types_added": 0, "types_removed": 0}
    for type_id, row in stored.items():
        if type_id not in wanted:
            counts["removed"] += _delete_links(db, project_id, type_id)
            db.delete(row)
            counts["types_removed"] += 1
    db.flush()
    for type_id, spec in wanted.items():
        row = stored.get(type_id)
        if row is None:
            taken = (db.query(models.LinkType.id).filter(models.LinkType.id == type_id).first() is not None)
            if taken:
                counts["link_types"] -= 1
                continue  # an id someone made by hand, here or in another project: not ours to change
            db.add(models.LinkType(id=type_id, project_id=project_id, display_name=spec["display_name"],
                                   description=spec["description"],
                                   source_object_type_id=spec["source"].object_type_id,
                                   target_object_type_id=spec["target"].object_type_id,
                                   cardinality=spec["cardinality"]))
            counts["types_added"] += 1
        else:
            row.display_name, row.description, row.cardinality = spec["display_name"], spec["description"], spec["cardinality"]
        db.flush()
        existing = {link_id: (source_id, target_id) for link_id, source_id, target_id in
                    db.query(models.LinkInstance.id, models.LinkInstance.source_object_id, models.LinkInstance.target_object_id)
                    .filter(models.LinkInstance.project_id == project_id, models.LinkInstance.link_type_id == type_id)
                    .all()}
        links = spec["links"]
        stale = [link_id for link_id, pair in existing.items() if links.get(link_id) != pair]
        counts["removed"] += _delete_links(db, project_id, type_id, stale)
        fresh = [link_id for link_id, pair in links.items() if existing.get(link_id) != pair]
        db.add_all([models.LinkInstance(id=link_id, project_id=project_id, link_type_id=type_id,
                                        source_object_id=links[link_id][0], target_object_id=links[link_id][1],
                                        properties={"file_source_link": spec["column"]}, created_at=now)
                    for link_id in fresh])
        counts["added"] += len(fresh)
        counts["links"] += len(links)
    db.flush()
    return counts


LISTED_MAX = 500


def listed(db: Session, project_id: str) -> List[Dict[str, Any]]:
    """The project's link types made from connected files, with how many links each holds."""
    from sqlalchemy import func

    types = (db.query(models.LinkType)
             .filter(models.LinkType.project_id == project_id, models.LinkType.description.startswith(MARK, autoescape=True))
             .order_by(models.LinkType.id).limit(LISTED_MAX).all())
    if not types:
        return []
    counts = dict(db.query(models.LinkInstance.link_type_id, func.count(models.LinkInstance.id))
                  .filter(models.LinkInstance.project_id == project_id,
                          models.LinkInstance.link_type_id.in_([row.id for row in types]))
                  .group_by(models.LinkInstance.link_type_id).limit(LISTED_MAX).all())
    return [{"id": row.id, "display_name": row.display_name, "source_object_type_id": row.source_object_type_id,
             "target_object_type_id": row.target_object_type_id, "cardinality": row.cardinality,
             "description": row.description[len(MARK):], "links": int(counts.get(row.id, 0))} for row in types]
