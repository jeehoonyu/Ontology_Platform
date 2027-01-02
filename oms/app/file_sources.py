"""File sources: another project's output file, connected in one step and kept current.

A **file source** ties one CSV, JSON or JSON Lines file to one object type in a project. Its
content is sent to the platform (`POST /file-sources`, then `POST /file-sources/{id}/sync`), read
here, and written as objects:

- **Columns become properties.** A new source with no existing type makes the type, with each
  column's type read from the values (integer, number, boolean, string, array, object). A type the
  source made gains a column that appears later; a type that existed before is never changed, and
  columns it does not declare are left out and named in the answer.
- **Rows become objects, one per key.** The key is the columns named in `key_fields`, or, when
  none are named, found in the first file (`infer_key`): `id`; a date column that alone tells
  the rows apart; otherwise the fewest text and id-like columns, with the date columns always
  in it, then whole-number columns if those are not enough, never a decimal; records keyed by
  name use the name. A file whose rows nothing tells apart is keyed by row position, and the
  answer says so. The key is stored with the source, so later files use the same one. An
  object's id is the source's `id_prefix` followed by the key's values, so the same row keeps
  its id.
- **A sync makes the objects match the file.** A changed row updates its object in place, a new
  row creates one, a row that is gone retires its object (`is_active` false, with an
  `ontology.object.retired` change event, as a pipeline materialization retires rows), and a row
  that comes back reactivates it. Retired objects are not returned to agents and Logic
  (`runtime._logic_object_query`). Nothing is deleted.
- **All or nothing.** A file loads whole, with its children, in one transaction: a duplicate key,
  a missing key value or a value a property refuses, in any part, changes nothing; the answer
  names the part and the rows (at most 20), and a first load that fails leaves nothing behind.
- **Unchanged is cheap.** The hash of the parsed rows, the key and the type is kept; a sync of
  the same content writes nothing and answers UNCHANGED.
- **One file, one command.** A JSON file that is one object (a module's output: a few fields
  about the run, then its results) is connected whole. The object's own fields are one record
  (nested objects kept as `json` values); each record set in it (a list of objects, objects
  keyed by name, or a table by columns) becomes a child source, `<id>_<field>`, read from the
  same file at `records_path = <field>`, with its own type and key. Syncing the parent syncs its children; a list that appears in a
  later file becomes a child then. Deleting the parent deletes its children.

The server never opens a path: the content comes in the request, from the command line
(`ontology_cli.py add-source`, `sync-source`, `watch`) or the browser. `location` is only the
path the sender read, kept so `watch` knows what to read again on that machine.

Added for the goal of [PLAN_FILE_SOURCES_2027-01-01](../../docs/PLAN_FILE_SOURCES_2027-01-01.md).
"""
from __future__ import annotations

import csv
import hashlib
import io
import itertools
import json
import math
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import JSON, Boolean, Integer, String
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import models, object_writes, semantic_scope
from .database import Base, get_db
from .production_auth import Principal, require_permission

router = APIRouter(tags=["file_sources"])

FORMATS = ("csv", "json", "jsonl")
MAX_CONTENT_BYTES = 20 * 1024 * 1024
MAX_ROWS = 50_000
MAX_COLUMNS = 200
MAX_KEY_FIELDS = 4
KEY_SETS_TRIED_MAX = 400
ERRORS_SHOWN = 20
SOURCES_LISTED_MAX = 500
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,99}$")
_INTEGER_TEXT = re.compile(r"^-?(0|[1-9][0-9]*)$")
# A decimal as written in a data file: no leading zero before other digits ("007.5" and "007"
# stay text, as codes do), an optional exponent.
_DECIMAL_TEXT = re.compile(r"^-?((0|[1-9][0-9]*)(\.[0-9]+)?|\.[0-9]+)([eE][-+]?[0-9]+)?$")
# Names that usually are, or are part of, what identifies a row; a key is looked for among them first.
_KEY_HINTS = ("id", "key", "code", "ticker", "symbol", "name", "date", "time", "day", "quarter", "period", "fund")
SYNC_STATUSES = ("CREATED", "SYNCED", "UNCHANGED", "FAILED")


def _now() -> int:
    return int(time.time())


# ---------------------------------------------------------------------------
# ORM model
# ---------------------------------------------------------------------------
class FileSource(Base):
    __tablename__ = "file_sources"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    object_type_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    format: Mapped[str] = mapped_column(String, nullable=False)
    key_fields: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    key_inferred: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    records_path: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    id_prefix: Mapped[str] = mapped_column(String, nullable=False)
    location: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    parent_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    owns_type: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    content_hash: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_status: Mapped[str] = mapped_column(String, nullable=False, default="CREATED")
    last_error: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    last_counts: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    last_synced_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_changed_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[int] = mapped_column(Integer, nullable=False)


# ---------------------------------------------------------------------------
# Reading a file
# ---------------------------------------------------------------------------
class SourceError(ValueError):
    """A file that cannot be read as the source says, with what to fix."""


def _cell(text: Optional[str]) -> Any:
    """A CSV cell as the value it spells: empty is null, `true`/`false` a boolean, a whole number
    without leading zeros an integer, a finite decimal a number, anything else the text itself
    (so `007`, `2026-12-01` and `1e400` stay text)."""
    if text is None:
        return None
    value = text.strip()
    if value == "":
        return None
    lowered = value.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    if _INTEGER_TEXT.match(value):
        return int(value)
    if _DECIMAL_TEXT.match(value):
        number = float(value)
        if math.isfinite(number):
            return number
    return value


def _at_path(data: Any, records_path: Optional[str]) -> Any:
    if not records_path:
        return data
    current = data
    for part in records_path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            raise SourceError(f"records_path '{records_path}': nothing at '{part}'")
    return current


def _is_record_list(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(item, dict) for item in value)


def _is_record_map(value: Any) -> bool:
    """Records keyed by name, as modules often write them: `{"Fund A": {...}, "Fund B": {...}}`. At least
    two entries, every value an object, and the objects alike: each has at least half of its
    fields among those more than half of the objects share (so a settings object whose parts
    differ, `{"rules": {...}, "walk_forward": {...}}`, stays one value)."""
    if not isinstance(value, dict) or len(value) < 2:
        return False
    if not all(isinstance(item, dict) and item for item in value.values()):
        return False
    counts: Dict[str, int] = {}
    for item in value.values():
        for name in item:
            counts[name] = counts.get(name, 0) + 1
    common = {name for name, count in counts.items() if count * 2 > len(value)}
    return bool(common) and all(len(set(item) & common) * 2 >= len(item) for item in value.values())


def _table_parts(value: Any) -> Optional[Tuple[List[str], List[list], Optional[list]]]:
    """A table written by columns: `{"fields"|"columns": [...], "rows"|"data": [[...], ...]}`
    (pandas' "split" form adds `index`). Returns (columns, rows, index) or None."""
    if not isinstance(value, dict):
        return None
    columns = value.get("fields", value.get("columns"))
    rows = value.get("rows", value.get("data"))
    if not (isinstance(columns, list) and columns and all(isinstance(name, str) and name for name in columns)):
        return None
    if not (isinstance(rows, list) and rows and all(isinstance(row, list) and len(row) == len(columns) for row in rows)):
        return None
    if len(set(columns)) != len(columns):
        return None
    index = value.get("index")
    index = index if isinstance(index, list) and len(index) == len(rows) and "index" not in columns else None
    return columns, rows, index


def _is_record_set(value: Any) -> bool:
    return _is_record_list(value) or _is_record_map(value) or _table_parts(value) is not None


def map_key_column(value: Dict[str, Any]) -> str:
    """The column that holds each entry's name when a record map becomes rows: `key`, or
    `map_key` when the records already use `key`."""
    return "map_key" if any("key" in item for item in value.values()) else "key"


def _record_set_rows(value: Any) -> List[Dict[str, Any]]:
    if _is_record_list(value):
        return list(value)
    if _is_record_map(value):
        column = map_key_column(value)
        return [{column: name, **item} for name, item in value.items()]
    columns, rows, index = _table_parts(value)
    if index is not None:
        return [{"index": position, **dict(zip(columns, row))} for position, row in zip(index, rows)]
    return [dict(zip(columns, row)) for row in rows]


def _list_fields(record: Dict[str, Any]) -> List[str]:
    """The fields of one JSON object that hold a set of records (a list of objects, objects keyed
    by name, or a table by columns), in file order."""
    return [name for name, value in record.items() if _is_record_set(value)]


def _json_at(content: str, records_path: Optional[str]) -> Any:
    return _at_path(json.loads(content[1:] if content.startswith("\ufeff") else content), records_path)


def record_lists(content: str, fmt: str, records_path: Optional[str] = None) -> List[str]:
    """The record sets inside a JSON file that is one record: the child sources it holds. Other
    files, and files that do not read, hold none (the parent's own sync says why)."""
    if fmt != "json":
        return []
    try:
        data = _json_at(content, records_path)
    except (json.JSONDecodeError, SourceError):
        return []
    if not isinstance(data, dict) or _is_record_map(data) or _table_parts(data) is not None:
        return []
    return _list_fields(data)


def natural_key(content: str, fmt: str, records_path: Optional[str] = None) -> Optional[List[str]]:
    """The key a file's shape already gives: for records keyed by name, the name column."""
    if fmt != "json":
        return None
    try:
        data = _json_at(content, records_path)
    except (json.JSONDecodeError, SourceError):
        return None
    return [map_key_column(data)] if _is_record_map(data) else None


def child_id(parent_id: str, field: str) -> Optional[str]:
    """`<parent>_<field>` with anything but letters, digits and `_` made `_`; None when that is
    not a usable id (too long)."""
    candidate = parent_id + "_" + (re.sub(r"[^A-Za-z0-9_]", "_", field).strip("_") or "list")
    return candidate if _NAME.match(candidate) else None


def parse_content(content: str, fmt: str, records_path: Optional[str] = None) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The rows a file holds, and notes on what was left out.

    - csv: a header row, then one row per record; cells read by `_cell`.
    - json: a set of records: a list of objects, objects keyed by name (each name becomes the
      `key` column) or a table by columns (`fields`/`columns` with `rows`/`data`); or else one
      object, which is one record (nested objects kept as values; record sets inside it left out
      and named, as each is a child source of its own, see `record_lists`). `records_path` (dots,
      list positions as numbers) picks the part to read.
    - jsonl: one JSON object per line; blank lines are skipped.
    """
    if fmt not in FORMATS:
        raise SourceError(f"format must be one of {', '.join(FORMATS)}")
    notes: List[str] = []
    if content.startswith("\ufeff"):
        content = content[1:]
    rows: List[Dict[str, Any]]
    if fmt == "csv":
        if records_path:
            raise SourceError("records_path is for JSON; a CSV file is read whole")
        reader = csv.reader(io.StringIO(content))
        try:
            header = next(reader)
        except StopIteration:
            raise SourceError("the CSV file is empty: it needs a header row")
        names = [name.strip() for name in header]
        if not names:
            raise SourceError("every CSV column needs a name in the header row")
        # An unnamed first column is a written-out row index (pandas' to_csv); others get numbers.
        taken = set(names)
        for position, name in enumerate(names):
            if not name:
                fill = "index" if position == 0 and "index" not in taken else f"column_{position + 1}"
                if fill in taken:
                    raise SourceError("every CSV column needs a name in the header row")
                names[position] = fill
                taken.add(fill)
        if len(set(names)) != len(names):
            dupes = sorted({name for name in names if names.count(name) > 1})
            raise SourceError(f"CSV columns named twice: {', '.join(dupes)}")
        rows = []
        for number, cells in enumerate(reader, start=2):
            if not any(cell.strip() for cell in cells):
                continue
            if len(cells) > len(names):
                raise SourceError(f"CSV line {number} has {len(cells)} cells for {len(names)} columns")
            row = {name: _cell(cells[index] if index < len(cells) else None) for index, name in enumerate(names)}
            rows.append(row)
            if len(rows) > MAX_ROWS:
                raise SourceError(f"more than {MAX_ROWS} rows")
    elif fmt == "jsonl":
        if records_path:
            raise SourceError("records_path is for JSON; JSON Lines holds one record per line")
        rows = []
        for number, line in enumerate(content.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SourceError(f"line {number} is not JSON: {exc.msg}")
            if not isinstance(value, dict):
                raise SourceError(f"line {number} is not a JSON object")
            rows.append(value)
            if len(rows) > MAX_ROWS:
                raise SourceError(f"more than {MAX_ROWS} rows")
    else:
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise SourceError(f"the file is not JSON: {exc.msg} (line {exc.lineno})")
        data = _at_path(data, records_path)
        if isinstance(data, dict) and (_is_record_map(data) or _table_parts(data) is not None):
            rows = _record_set_rows(data)
        elif isinstance(data, dict):
            nested = _list_fields(data)
            if nested:
                notes.append("record sets kept in their own sources: " + ", ".join(nested))
            rows = [{name: value for name, value in data.items() if name not in nested}]
        elif isinstance(data, list):
            if not all(isinstance(item, dict) for item in data):
                raise SourceError("the records must be JSON objects" + (f" at '{records_path}'" if records_path else ""))
            rows = list(data)
        else:
            raise SourceError("the file must hold a JSON object or a list of objects"
                              + (f" at '{records_path}'" if records_path else ""))
        if len(rows) > MAX_ROWS:
            raise SourceError(f"more than {MAX_ROWS} rows")
    columns = {name for row in rows for name in row}
    if len(columns) > MAX_COLUMNS:
        raise SourceError(f"more than {MAX_COLUMNS} columns")
    bad = sorted(name for name in columns if not isinstance(name, str) or not name or name.startswith("__"))
    if bad:
        raise SourceError(f"column names must be text and may not start with '__': {', '.join(map(str, bad))}")
    return rows, notes


def _kind(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"


def infer_properties(rows: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Each column's property, from its values: one kind, or integer with number as number;
    any other mix, or no value at all, is `json` (any value)."""
    kinds: Dict[str, set] = {}
    order: List[str] = []
    for row in rows:
        for name, value in row.items():
            if name not in kinds:
                kinds[name] = set()
                order.append(name)
            kind = _kind(value)
            if kind:
                kinds[name].add(kind)
    properties: Dict[str, Dict[str, Any]] = {}
    for name in order:
        seen = kinds[name]
        if len(seen) == 1:
            declared = next(iter(seen))
        elif seen == {"integer", "number"}:
            declared = "number"
        else:
            declared = "json"
        properties[name] = {"type": declared}
    return properties


def _key_text(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, separators=(",", ":"))
    return quote(text, safe="-_.:@ +=,()")


_ID_LIKE_INTEGERS = ("id", "key", "code", "year", "quarter", "month", "day", "period", "seq", "number", "no")


def _key_candidates(rows: Sequence[Dict[str, Any]], properties: Dict[str, Dict[str, Any]],
                    any_integer: bool = False) -> List[str]:
    """Columns a key may be made of: present and not null in every row, of a kind that names
    something (text, or a whole number whose name says it is an id or a date part; with
    `any_integer`, any whole number, such as a horizon in days)."""
    def allowed(name: str) -> bool:
        declared = properties.get(name, {}).get("type")
        if declared == "string":
            return True
        if declared == "integer":
            lowered = name.lower()
            return any_integer or any(hint in lowered for hint in _ID_LIKE_INTEGERS)
        return False

    return [name for name in properties
            if allowed(name) and all(row.get(name) is not None for row in rows)]


def _hinted(name: str) -> int:
    lowered = name.lower()
    for rank, hint in enumerate(_KEY_HINTS):
        if lowered == hint or lowered.endswith("_" + hint) or lowered.startswith(hint + "_"):
            return rank
    return len(_KEY_HINTS)


_TIME_NAMES = ("date", "time", "timestamp", "datetime", "day", "week", "month", "quarter", "year", "period", "as_of", "asof")


def _time_like(name: str) -> bool:
    lowered = name.lower()
    return any(lowered == hint or lowered.endswith("_" + hint) or lowered.startswith(hint + "_") for hint in _TIME_NAMES)


_DATE_TEXT = re.compile(r"^\d{4}-\d{2}(-\d{2})?([ T][0-9:.+\-Z]*)?$")


def _dated(rows: Sequence[Dict[str, Any]], name: str) -> bool:
    """Whether every value of a column is a date or time written as text (`2026-12-01`,
    `2026-12`, `2026-12-01T09:30:00Z`), whatever the column is called (pandas names it
    `index` or leaves it unnamed)."""
    return all(isinstance(row.get(name), str) and _DATE_TEXT.match(row[name]) for row in rows)


def infer_key(rows: Sequence[Dict[str, Any]], properties: Dict[str, Dict[str, Any]]) -> List[str]:
    """The key, as the module doc says: `id` when it is unique; otherwise the smallest set of up
    to three columns unique across the rows, always with the columns named like a time (`date`,
    `quarter`, `as_of`, ...). A file of today's values usually holds one date; tomorrow's holds
    another, and a key without the date would make the second day's rows the first day's. One
    row: no key, its one object is `<prefix>record`."""
    if len(rows) <= 1:
        return []
    if "id" in properties and all(row.get("id") is not None for row in rows) and _unique(rows, ["id"]):
        return ["id"]
    position = {name: index for index, name in enumerate(properties)}
    # Text and id-like columns first; only if no set of them is unique, any whole-number column
    # too (a `horizon` beside `model` and `portfolio`). Never a decimal.
    for any_integer in (False, True):
        candidates = _key_candidates(rows, properties, any_integer)
        times = [name for name in candidates if _time_like(name) or _dated(rows, name)][:2]
        others = sorted((name for name in candidates if name not in times), key=lambda name: (_hinted(name), position[name]))
        for single in times:  # one row per day: the day alone
            if _unique(rows, [single]):
                return [single]
        if times and _unique(rows, times):
            return sorted(times, key=lambda name: position[name])
        tried = 0
        for size in range(1, MAX_KEY_FIELDS - len(times) + 1):
            for combo in itertools.combinations(others[:16], size):
                tried += 1
                if tried > KEY_SETS_TRIED_MAX:  # a wide file: the first sets, the likeliest, were tried
                    break
                fields = list(times) + list(combo)
                if _unique(rows, fields):
                    return sorted(fields, key=lambda name: position[name])
    raise SourceError(f"no column or set of up to {MAX_KEY_FIELDS} columns is unique in every row; "
                      "name the key with key_fields (--key), or add an id column")


def _unique(rows: Sequence[Dict[str, Any]], fields: List[str]) -> bool:
    seen = set()
    for row in rows:
        value = tuple(_key_text(row.get(name)) for name in fields)
        if value in seen:
            return False
        seen.add(value)
    return True


def object_ids(rows: Sequence[Dict[str, Any]], key_fields: List[str], prefix: str) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Each row's object id, and the rows whose key is missing or repeated."""
    ids: List[str] = []
    problems: List[Dict[str, Any]] = []
    first: Dict[str, int] = {}
    for index, row in enumerate(rows):
        if not key_fields:
            object_id = prefix + ("record" if len(rows) == 1 else f"row{index + 1}")
        else:
            missing = [name for name in key_fields if row.get(name) is None]
            if missing:
                problems.append({"row": index + 1, "error": f"no value for key column {', '.join(missing)}"})
                ids.append("")
                continue
            object_id = prefix + "|".join(_key_text(row[name]) for name in key_fields)
        if object_id in first:
            problems.append({"row": index + 1, "error": f"same key as row {first[object_id] + 1}",
                             "key": {name: row.get(name) for name in key_fields}})
        else:
            first[object_id] = index
        ids.append(object_id)
    return ids, problems


def content_hash(rows: Sequence[Dict[str, Any]], key_fields: List[str], object_type_id: str) -> str:
    canonical = json.dumps({"rows": list(rows), "key": key_fields, "type": object_type_id},
                           sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
def _owned_rows(db: Session, source: FileSource) -> Iterable[models.ObjectInstance]:
    """The source's objects, active and retired, a batch at a time."""
    return (db.query(models.ObjectInstance)
            .filter(models.ObjectInstance.project_id == source.project_id,
                    models.ObjectInstance.object_type_id == source.object_type_id,
                    models.ObjectInstance.id.startswith(source.id_prefix, autoescape=True))
            .yield_per(1000))


def _retire(db: Session, instance: models.ObjectInstance, source: FileSource, actor: str, now: int) -> None:
    from . import decision_intelligence, ontology_runtime_v1

    before = dict(instance.properties or {})
    instance.is_active = False
    instance.retired_at = now
    instance.updated_at = now
    instance.lineage = {**(instance.lineage or {}), "file_source_id": source.id, "retired_by": "file_source_sync"}
    try:
        decision_intelligence.record_object_snapshot(db, instance, event_type="ontology.object.retired", actor=actor,
                                                     source_type="file_source", source_id=source.id)
    except Exception:
        pass  # a read model recorded best-effort, as everywhere else
    ontology_runtime_v1.record_object_change(
        db, instance, before_state=before, event_type="ontology.object.retired", actor=actor,
        source_type="file_source", source_id=source.id, evidence={"reason": "missing_from_file", "file_source_id": source.id})


def _evolve_owned_type(db: Session, object_type: models.ObjectType, inferred: Dict[str, Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    """A type the source made gains new columns; a column whose values changed kind widens
    (integer to number, anything else to json). Returns (added, widened)."""
    current = dict(object_type.properties or {})
    added, widened = [], []
    for name, spec in inferred.items():
        if name not in current:
            current[name] = spec
            added.append(name)
            continue
        old = (current[name] or {}).get("type") if isinstance(current[name], dict) else None
        new = spec.get("type")
        if old and new and old != new and old != "json" and new != "json":
            wider = "number" if {old, new} == {"integer", "number"} else "json"
            if wider != old:
                current[name] = {**(current[name] if isinstance(current[name], dict) else {}), "type": wider}
                widened.append(name)
        elif old and new == "json" and old != "json":
            current[name] = {**(current[name] if isinstance(current[name], dict) else {}), "type": "json"}
            widened.append(name)
    if added or widened:
        object_type.properties = current
        object_type.updated_at = _now()
    return added, widened


class _LoadFailed(Exception):
    """A part of a file that cannot be loaded, inside a load the caller commits as one."""

    def __init__(self, source_id: str, detail: Dict[str, Any]):
        super().__init__(detail.get("error"))
        self.source_id = source_id
        self.detail = detail


def sync(db: Session, principal: Principal, source: FileSource, content: str, *, force: bool = False,
         location: Optional[str] = None, audit: bool = True, commit: bool = True) -> Dict[str, Any]:
    """Make the source's objects match `content`. Commits on success; on failure rolls back the
    objects, records FAILED on the source and raises 422 with what to fix. With `audit` false the
    caller records the load; with `commit` false the caller commits, and a failure raises
    `_LoadFailed` for the caller to roll back (a file and its children load as one)."""
    actor = semantic_scope.principal_id(principal)
    now = _now()
    if location is not None:
        source.location = location[:1000] or None
    try:
        if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
            raise SourceError(f"the file is larger than {MAX_CONTENT_BYTES // (1024 * 1024)} MB")
        rows, notes = parse_content(content, source.format, source.records_path)
    except SourceError as exc:
        return _fail(db, source, {"error": str(exc)}, now, commit)
    object_type = db.get(models.ObjectType, source.object_type_id)
    if object_type is None or object_type.project_id != source.project_id:
        return _fail(db, source, {"error": f"object type '{source.object_type_id}' is gone from {source.project_id}"}, now, commit)
    inferred = infer_properties(rows)
    added: List[str] = []
    widened: List[str] = []
    if source.owns_type:
        added, widened = _evolve_owned_type(db, object_type, inferred)
    schema = object_writes.resolved_schema(db, object_type)
    declared = {name: spec for name, spec in schema.items() if not str(name).startswith("__")}
    ignored = sorted(name for name in inferred if name not in declared)
    missing_key = [name for name in source.key_fields if name not in declared]
    if missing_key:
        return _fail(db, source, {"error": f"the type does not declare the key column {', '.join(missing_key)}"}, now, commit)
    ids, problems = object_ids(rows, list(source.key_fields), source.id_prefix)
    if problems:
        return _fail(db, source, {"error": "the key does not name one row each", "rows": problems[:ERRORS_SHOWN],
                                  "rows_with_problems": len(problems)}, now, commit)
    digest = content_hash(rows, list(source.key_fields), source.object_type_id)
    if digest == source.content_hash and not force and not (added or widened):
        source.last_status, source.last_error, source.last_synced_at, source.updated_at = "UNCHANGED", None, now, now
        if commit:
            db.commit()
        return {"status": "UNCHANGED", "rows": len(rows), **_zero_counts(), "notes": notes, "columns_ignored": ignored}

    existing = {row.id: row for row in _owned_rows(db, source)}
    counts = _zero_counts()
    errors: List[Dict[str, Any]] = []
    keep = set()
    from . import decision_intelligence, ontology_runtime_v1

    # One grouped read per batch for the history counters, new objects included (they prime to 0),
    # in place of two reads per row.
    ontology_runtime_v1.prime_change_versions(db, source.project_id, ids)
    decision_intelligence.prime_snapshot_seqs(db, source.project_id, source.object_type_id, ids)
    with ontology_runtime_v1.batched_interval_closes(db):
        for index, (row, object_id) in enumerate(zip(rows, ids)):
            keep.add(object_id)
            properties = {name: value for name, value in row.items() if name in declared and value is not None}
            lineage = {"file_source_id": source.id, "row": index + 1}
            try:
                instance = existing.get(object_id)
                if instance is None:
                    object_writes.create_object(
                        db, object_id=object_id, object_type_id=source.object_type_id, project_id=source.project_id,
                        properties=properties, actor=actor, event_type="ontology.object.created",
                        source_type="file_source", source_id=source.id, lineage=lineage,
                        evidence={"file_source_id": source.id, "row": index + 1}, now=now,
                        object_type=object_type, schema=schema)
                    counts["created"] += 1
                elif instance.properties == properties and instance.is_active and instance.retired_at is None:
                    counts["unchanged"] += 1
                else:
                    reactivated = not instance.is_active or instance.retired_at is not None
                    object_writes.update_object(
                        db, instance, properties=properties, actor=actor,
                        event_type="ontology.object.reactivated" if reactivated else "ontology.object.updated",
                        source_type="file_source", source_id=source.id, lineage=lineage,
                        evidence={"file_source_id": source.id, "row": index + 1}, now=now, merge=False, schema=schema)
                    if reactivated:
                        instance.is_active = True
                        instance.retired_at = None
                        counts["reactivated"] += 1
                    else:
                        counts["updated"] += 1
            except HTTPException as exc:
                errors.append({"row": index + 1, "id": object_id, "error": exc.detail})
                if len(errors) >= ERRORS_SHOWN:
                    break
        if not errors:
            for object_id, instance in existing.items():
                if object_id not in keep and instance.is_active:
                    _retire(db, instance, source, actor, now)
                    counts["retired"] += 1
    if errors:
        if not commit:
            raise _LoadFailed(source.id, {"error": "rows the type refuses; nothing was written", "rows": errors})
        db.rollback()
        source = _in_project(db, source.project_id, source.id)
        return _fail(db, source, {"error": "rows the type refuses; nothing was written", "rows": errors}, now)
    source.content_hash = digest
    source.row_count = len(rows)
    source.last_status = "SYNCED"
    source.last_error = None
    source.last_counts = counts
    source.last_synced_at = now
    if any(counts[name] for name in ("created", "updated", "retired", "reactivated")):
        source.last_changed_at = now
    source.updated_at = now
    from .runtime import create_audit_log

    if audit:
        create_audit_log(db, actor=actor, event_type="file_source.synced", subject_type="file_source", subject_id=source.id,
                         payload={"project_id": source.project_id, "object_type_id": source.object_type_id, "rows": len(rows),
                                  **counts, "columns_added": added, "columns_widened": widened})
    if not commit:
        return {"status": "SYNCED", "rows": len(rows), **counts, "notes": notes, "columns_ignored": ignored,
                "columns_added": added, "columns_widened": widened}
    try:
        db.commit()
    except IntegrityError:
        # Another load of this source (watch and a manual sync at once) wrote the same new objects
        # first. Nothing of this one is kept; the next look loads the file against what is there.
        db.rollback()
        source = _in_project(db, source.project_id, source.id)
        return _fail(db, source, {"error": "another load of this source ran at the same time; nothing of this one was "
                                           "written, load it again"}, now)
    return {"status": "SYNCED", "rows": len(rows), **counts, "notes": notes, "columns_ignored": ignored,
            "columns_added": added, "columns_widened": widened}


def _in_project(db: Session, project_id: str, source_id: str) -> Optional[FileSource]:
    """A source read within its project: ids are unique across the platform, as object ids are,
    but every read here names the project it is for."""
    return db.query(FileSource).filter(FileSource.project_id == project_id, FileSource.id == source_id).first()


def _type_in(db: Session, project_id: str, type_id: str) -> Optional[models.ObjectType]:
    return (db.query(models.ObjectType)
            .filter(models.ObjectType.project_id == project_id, models.ObjectType.id == type_id).first())


def _zero_counts() -> Dict[str, int]:
    return {"created": 0, "updated": 0, "unchanged": 0, "retired": 0, "reactivated": 0}


def _fail(db: Session, source: FileSource, detail: Dict[str, Any], now: int, commit: bool = True) -> Dict[str, Any]:
    if not commit:
        raise _LoadFailed(source.id, detail)
    source.last_status = "FAILED"
    source.last_error = detail
    source.last_synced_at = now
    source.updated_at = now
    db.commit()
    raise HTTPException(status_code=422, detail={"source_id": source.id, **detail})


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
class FileSourceCreate(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    project_id: str = Field(min_length=1)
    content: str
    format: str = Field(default="csv")
    display_name: Optional[str] = Field(default=None, max_length=200)
    object_type_id: Optional[str] = Field(default=None, max_length=100)
    key_fields: Optional[List[str]] = None
    records_path: Optional[str] = Field(default=None, max_length=200)
    location: Optional[str] = Field(default=None, max_length=1000)


class FileSourceSync(BaseModel):
    content: str
    force: bool = False
    location: Optional[str] = Field(default=None, max_length=1000)


def source_dict(source: FileSource) -> Dict[str, Any]:
    return {"id": source.id, "project_id": source.project_id, "display_name": source.display_name,
            "object_type_id": source.object_type_id, "format": source.format, "key_fields": list(source.key_fields or []),
            "key_inferred": bool(source.key_inferred), "records_path": source.records_path, "id_prefix": source.id_prefix,
            "location": source.location, "parent_id": source.parent_id, "owns_type": bool(source.owns_type), "row_count": source.row_count,
            "content_hash": source.content_hash, "last_status": source.last_status, "last_error": source.last_error,
            "last_counts": source.last_counts or {}, "last_synced_at": source.last_synced_at,
            "last_changed_at": source.last_changed_at, "created_by": source.created_by, "created_at": source.created_at,
            "updated_at": source.updated_at}


def _source_for(db: Session, principal: Principal, source_id: str, permission: str) -> FileSource:
    source = db.get(FileSource, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail=f"file source '{source_id}' not found")
    try:
        semantic_scope.assert_project(db, principal, source.project_id, permission)
    except HTTPException as exc:
        if exc.status_code == 403 and permission != "view":
            try:
                semantic_scope.assert_project(db, principal, source.project_id, "view")
            except HTTPException:
                raise HTTPException(status_code=404, detail=f"file source '{source_id}' not found")
            raise
        raise HTTPException(status_code=404, detail=f"file source '{source_id}' not found")
    return source


def _plan_source(content: str, fmt: str, records_path: Optional[str], key_fields: List[str],
                 fallback_to_rows: bool) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], List[str], bool, List[str]]:
    """Read the rows a new source would load, and settle its key, before anything is written.
    Returns (rows, properties, key_fields, key_inferred, notes); raises SourceError. A child with
    no unique columns (`fallback_to_rows`) is keyed by row position, and the notes say so."""
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise SourceError(f"the file is larger than {MAX_CONTENT_BYTES // (1024 * 1024)} MB")
    rows, _notes = parse_content(content, fmt, records_path)
    if not rows:
        raise SourceError("the file holds no rows" + (f" at '{records_path}'" if records_path else ""))
    inferred = infer_properties(rows)
    missing = [name for name in key_fields if name not in inferred]
    if missing:
        raise SourceError(f"the file has no column {', '.join(missing)} for the key; its columns: {', '.join(inferred)}")
    notes: List[str] = []
    key_inferred = not key_fields
    natural = natural_key(content, fmt, records_path) if key_inferred else None
    if natural:
        key_fields = natural
    elif key_inferred:
        try:
            key_fields = infer_key(rows, inferred)
        except SourceError:
            if not fallback_to_rows:
                raise
            key_fields = []
            notes.append("no column set is unique, so rows are keyed by position: a row that moves becomes another object")
    ids, problems = object_ids(rows, key_fields, "x:")
    if problems:
        # Said as a person reads it: "row 2: same key as row 1 (ticker AAA)", not the rows as JSON.
        named = []
        for problem in problems[:5]:
            key = problem.get("key") or {}
            values = f" ({', '.join(f'{name} {value}' for name, value in key.items())})" if key else ""
            named.append(f"row {problem['row']}: {problem['error']}{values}")
        more = f"; {len(problems)} rows in all" if len(problems) > 5 else ""
        raise SourceError(f"the key {', '.join(key_fields) or '(none)'} does not name one row each: "
                          + "; ".join(named) + more)
    return rows, inferred, key_fields, key_inferred, notes


def _make_source(db: Session, principal: Principal, *, source_id: str, project_id: str, fmt: str, display_name: str,
                 type_id: str, key_fields: List[str], key_inferred: bool, inferred: Dict[str, Dict[str, Any]],
                 records_path: Optional[str], location: Optional[str], parent_id: Optional[str],
                 type_is_new: bool = False, made_types: Optional[List[str]] = None, audit: bool = True) -> FileSource:
    """Add the source, and its type when the type does not exist (the caller commits). A type it
    makes is compiled at once, or, when the caller gathers `made_types`, by the caller in one go."""
    from . import ontology_runtime_v1
    from .runtime import create_audit_log

    object_type = None if type_is_new else db.get(models.ObjectType, type_id)
    owns_type = object_type is None
    now = _now()
    actor = semantic_scope.principal_id(principal)
    if object_type is None:
        object_type = models.ObjectType(id=type_id, display_name=display_name, project_id=project_id,
                                        properties=inferred, created_at=now, updated_at=now)
        db.add(object_type)
        if audit:
            create_audit_log(db, actor=actor, event_type="ontology.object_type.created", subject_type="object_type",
                             subject_id=type_id, payload={"project_id": project_id, "properties": inferred,
                                                          "file_source_id": source_id})
        if made_types is not None:
            made_types.append(type_id)
        else:
            db.flush()
            ontology_runtime_v1.materialize_semantic_definitions(db, project_id=project_id, actor=actor,
                                                                 object_type_ids=[type_id])
    elif object_type.project_id != project_id:
        semantic_scope.object_type_for(db, principal, type_id, "view")  # 404 when the caller may not see it
        raise HTTPException(status_code=409, detail=f"object type '{type_id}' belongs to another project")
    else:
        semantic_scope.object_type_for(db, principal, type_id, "edit")
    source = FileSource(
        id=source_id, project_id=project_id, display_name=display_name, object_type_id=type_id,
        format=fmt, key_fields=key_fields, key_inferred=key_inferred, records_path=records_path or None,
        id_prefix=f"{source_id}:", location=location or None, parent_id=parent_id, owns_type=owns_type,
        content_hash=None, row_count=0, last_status="CREATED", last_error=None, last_counts={}, last_synced_at=None,
        last_changed_at=None, created_by=actor, created_at=now, updated_at=now)
    db.add(source)
    if audit:
        create_audit_log(db, actor=actor, event_type="file_source.created", subject_type="file_source", subject_id=source_id,
                         payload={"project_id": project_id, "object_type_id": type_id, "format": fmt, "parent_id": parent_id,
                                  "key_fields": key_fields, "key_inferred": key_inferred, "owns_type": owns_type})
    return source


def _child_plans(db: Session, parent: FileSource, content: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The child sources a parent's content calls for that do not exist yet, each planned (rows
    read, key settled), and notes on lists that cannot be children."""
    plans: List[Dict[str, Any]] = []
    notes: List[str] = []
    if parent.parent_id is not None:
        return plans, notes  # one level: a child's own lists stay values of its rows
    existing = {row.records_path for row in db.query(FileSource).filter(
        FileSource.project_id == parent.project_id, FileSource.parent_id == parent.id).all()}
    fields = [field for field in record_lists(content, parent.format, parent.records_path)
              if (f"{parent.records_path}.{field}" if parent.records_path else field) not in existing]
    candidates = {field: child_id(parent.id, field) for field in fields}
    type_names = {field: (candidates[field] if parent.owns_type or parent.object_type_id == parent.id
                          else child_id(parent.object_type_id, field)) for field in fields}
    wanted_ids = sorted({value for value in list(candidates.values()) + list(type_names.values()) if value})
    # Ids are unique across the platform, so whether one is taken is asked of every project, in one
    # read each for sources and types; a taken id is only named as taken, never read further.
    taken_sources = {row for (row,) in db.query(FileSource.id).filter(FileSource.id.in_(wanted_ids)).all()} if wanted_ids else set()
    held_types = ({row.id: row.project_id for row in db.query(models.ObjectType.id, models.ObjectType.project_id)
                   .filter(models.ObjectType.id.in_(wanted_ids)).all()} if wanted_ids else {})
    for field in fields:
        path = f"{parent.records_path}.{field}" if parent.records_path else field
        if path in existing:
            continue
        new_id = candidates[field]
        if new_id is None or new_id in taken_sources:
            notes.append(f"'{field}': no free source id for it; connect it with --records-path {path}")
            continue
        type_id = type_names[field]
        if type_id is None or held_types.get(type_id, parent.project_id) != parent.project_id:
            notes.append(f"'{field}': no usable type id for it; connect it with --records-path {path}")
            continue
        try:
            rows, inferred, key_fields, key_inferred, key_notes = _plan_source(content, parent.format, path, [], True)
        except SourceError as exc:
            notes.append(f"'{field}' not connected: {exc}")
            continue
        plans.append({"source_id": new_id, "type_id": type_id, "type_is_new": type_id not in held_types,
                      "records_path": path, "field": field,
                      "inferred": inferred, "key_fields": key_fields, "key_inferred": key_inferred, "notes": key_notes})
    return plans, notes


def _add_children(db: Session, principal: Principal, parent: FileSource, plans: List[Dict[str, Any]]) -> List[str]:
    """Make the planned children, and compile the types they make in one go."""
    from . import ontology_runtime_v1

    from .runtime import create_audit_log

    made, made_types = [], []
    project_id, parent_id = parent.project_id, parent.id
    for plan in plans:
        _make_source(db, principal, source_id=plan["source_id"], project_id=project_id, fmt=parent.format,
                     display_name=f"{parent.display_name} {plan['field']}", type_id=plan["type_id"],
                     key_fields=plan["key_fields"], key_inferred=plan["key_inferred"], inferred=plan["inferred"],
                     records_path=plan["records_path"], location=parent.location, parent_id=parent_id,
                     type_is_new=plan["type_is_new"], made_types=made_types, audit=False)
        made.append(plan["source_id"])
    if plans:
        # One event for the children a file's record sets made, with the types they made, in place
        # of two per child: they are one act, connecting one file.
        create_audit_log(db, actor=semantic_scope.principal_id(principal), event_type="file_source.children_created",
                         subject_type="file_source", subject_id=parent_id,
                         payload={"project_id": project_id, "object_types_created": list(made_types),
                                  "children": [{"id": plan["source_id"], "records_path": plan["records_path"],
                                                "object_type_id": plan["type_id"], "key_fields": plan["key_fields"],
                                                "key_inferred": plan["key_inferred"]} for plan in plans]})
    if made_types:
        db.flush()
        ontology_runtime_v1.materialize_semantic_definitions(db, project_id=project_id,
                                                             actor=semantic_scope.principal_id(principal),
                                                             object_type_ids=made_types)
    return made


def _children(db: Session, parent: FileSource) -> List[FileSource]:
    return (db.query(FileSource).filter(FileSource.project_id == parent.project_id, FileSource.parent_id == parent.id)
            .order_by(FileSource.id).all())


def sync_with_children(db: Session, principal: Principal, source: FileSource, content: str, *, force: bool = False,
                       location: Optional[str] = None) -> Dict[str, Any]:
    """Load a file: the source, then each of its children from the same content (making the
    children a new record set calls for), as one transaction. A file loads whole or not at all:
    when any part cannot be loaded nothing of it is written, the part and the file's source are
    marked FAILED, and the answer (422) names the part and the rows."""
    plans, child_notes = _child_plans(db, source, content)
    project_id, source_id = source.project_id, source.id
    try:
        result = _load(db, principal, source, content, plans=plans, force=force, location=location)
    except _LoadFailed as failure:
        db.rollback()
        _record_failure(db, project_id, source_id, failure)
        raise HTTPException(status_code=422, detail={"source_id": failure.source_id, **failure.detail})
    except IntegrityError:
        db.rollback()
        _record_failure(db, project_id, source_id, _LoadFailed(source_id, {
            "error": "another load of this file ran at the same time; nothing of this one was written, load it again"}))
        raise HTTPException(status_code=422, detail={
            "source_id": source_id, "error": "another load of this file ran at the same time; nothing of this one was "
                                             "written, load it again"})
    return _with_children(result, result.pop("children", []), child_notes)


def _load(db: Session, principal: Principal, source: FileSource, content: str, *, plans: List[Dict[str, Any]],
          force: bool = False, location: Optional[str] = None) -> Dict[str, Any]:
    """The source and its children written in the session, the load's audit event, one commit."""
    project_id, source_id = source.project_id, source.id
    result = sync(db, principal, source, content, force=force, location=location, audit=False, commit=False)
    if plans:
        _add_children(db, principal, source, plans)
        db.flush()
    children = []
    parts = _children(db, source)
    # Their types in one read, held here so each part's own read of its type is answered from the
    # session (which keeps only what something still refers to).
    part_types = (db.query(models.ObjectType)
                  .filter(models.ObjectType.project_id == project_id,
                          models.ObjectType.id.in_(sorted({part.object_type_id for part in parts}))).all()
                  if len(parts) > 1 else [])
    for child in parts:
        if child.location != source.location:
            child.location = source.location
        outcome = sync(db, principal, child, content, force=force, audit=False, commit=False)
        children.append({"id": child.id, "records_path": child.records_path, **outcome})
    del part_types
    result = {**result, "children": children}
    if any(load.get("status") != "UNCHANGED" for load in [result] + children):
        from . import file_source_links

        # Links between this project's files follow their rows, in the same transaction.
        result["links"] = file_source_links.refresh(db, project_id)
    _audit_load(db, principal, project_id, source_id, result, commit=False)
    db.commit()
    return result


def _record_failure(db: Session, project_id: str, source_id: str, failure: "_LoadFailed") -> None:
    """After a load was rolled back: the part that failed says why; the file's source says which part."""
    now = _now()
    for target_id in dict.fromkeys([failure.source_id, source_id]):
        target = _in_project(db, project_id, target_id)
        if target is None:
            continue
        target.last_status = "FAILED"
        target.last_error = (failure.detail if target_id == failure.source_id
                             else {"error": f"the file was not loaded: {failure.source_id} could not be",
                                   "part": failure.source_id})
        target.last_synced_at = now
        target.updated_at = now
    db.commit()


def _audit_load(db: Session, principal: Principal, project_id: str, source_id: str, result: Dict[str, Any],
                commit: bool = True) -> None:
    """One event for one load of a file, its children's counts in it, when anything changed."""
    from .runtime import create_audit_log

    loads = [result] + list(result.get("children") or [])
    if all(load.get("status") == "UNCHANGED" for load in loads):
        return
    counted = ("rows",) + tuple(_zero_counts())
    create_audit_log(db, actor=semantic_scope.principal_id(principal), event_type="file_source.synced",
                     subject_type="file_source", subject_id=source_id,
                     payload={"project_id": project_id, "status": result.get("status"),
                              **{name: result.get(name, 0) for name in counted},
                              "columns_added": result.get("columns_added", []),
                              "columns_widened": result.get("columns_widened", []),
                              "children": [{"id": child.get("id"), "status": child.get("status"),
                                            **{name: child.get(name, 0) for name in counted}}
                                           for child in result.get("children") or []]})
    if commit:
        db.commit()


def _with_children(result: Dict[str, Any], children: List[Dict[str, Any]], notes: List[str]) -> Dict[str, Any]:
    if children or notes:
        result = {**result, "children": children}
        if notes:
            result["notes"] = list(result.get("notes") or []) + notes
    return result


@router.post("/file-sources", status_code=201)
@router.post("/api/v1/file-sources", status_code=201)
def create_file_source(body: FileSourceCreate, principal: Principal = Depends(require_permission("edit")),
                       db: Session = Depends(get_db)):
    """Connect a file: make the source (and its type, when none is named or the named one does
    not exist yet), a child source for each list of records in a one-object JSON file, and load
    the content into each. Answers the source and what the first sync did, children included."""
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    if not _NAME.match(body.id):
        raise HTTPException(status_code=422, detail="id must start with a letter and hold only letters, digits and '_'")
    fmt = body.format.lower()
    if fmt not in FORMATS:
        raise HTTPException(status_code=422, detail=f"format must be one of {', '.join(FORMATS)}")
    if _in_project(db, body.project_id, body.id) is not None:
        raise HTTPException(status_code=409, detail=f"file source '{body.id}' already exists; sync it with POST /file-sources/{body.id}/sync")
    type_id = body.object_type_id or body.id
    if not _NAME.match(type_id):
        raise HTTPException(status_code=422, detail="object_type_id must start with a letter and hold only letters, digits and '_'")
    key_fields = [name.strip() for name in (body.key_fields or []) if name and name.strip()]
    if len(key_fields) > MAX_KEY_FIELDS or len(set(key_fields)) != len(key_fields):
        raise HTTPException(status_code=422, detail=f"key_fields names at most {MAX_KEY_FIELDS} different columns")
    try:
        _rows, inferred, key_fields, key_inferred, key_notes = _plan_source(body.content, fmt, body.records_path,
                                                                          key_fields, True)
    except SourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    source = _make_source(db, principal, source_id=body.id, project_id=body.project_id, fmt=fmt,
                          display_name=body.display_name or body.id, type_id=type_id, key_fields=key_fields,
                          key_inferred=key_inferred, inferred=inferred, records_path=body.records_path,
                          location=body.location, parent_id=None)
    try:
        db.flush()
    except IntegrityError:
        # An id another project's source (or type) already holds: ids are unique across the platform.
        db.rollback()
        raise HTTPException(status_code=409, detail=f"the id '{body.id}' is taken; connect the file with another --id")
    plans, child_notes = _child_plans(db, source, body.content)
    # The source, its children, their types and the first load are one transaction: a first load
    # that fails leaves nothing behind (fix the file and connect it again).
    try:
        result = _load(db, principal, source, body.content, plans=plans)
    except _LoadFailed as failure:
        db.rollback()
        raise HTTPException(status_code=422, detail={"source_id": failure.source_id, **failure.detail})
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"an id of '{body.id}' or its children is taken, or another "
                                                    f"connection of it ran at the same time; connect it with another --id")
    children_done = result.pop("children", [])
    for entry in children_done:
        plan_notes = next((plan["notes"] for plan in plans if plan["source_id"] == entry["id"]), [])
        if plan_notes:
            entry["notes"] = list(entry.get("notes") or []) + plan_notes
    result = _with_children(result, children_done, child_notes)
    if key_notes:
        result["notes"] = list(result.get("notes") or []) + key_notes
    return {"source": source_dict(_in_project(db, body.project_id, body.id)), "sync": result}


@router.get("/file-sources")
@router.get("/api/v1/file-sources")
def list_file_sources(project_id: str, principal: Principal = Depends(require_permission("view")),
                      db: Session = Depends(get_db)):
    semantic_scope.assert_project(db, principal, project_id, "view")
    rows = (db.query(FileSource).filter(FileSource.project_id == project_id)
            .order_by(FileSource.id).limit(SOURCES_LISTED_MAX).all())
    return {"project_id": project_id, "sources": [source_dict(row) for row in rows]}


@router.get("/file-sources/links")
@router.get("/api/v1/file-sources/links")
def list_file_source_links(project_id: str, principal: Principal = Depends(require_permission("view")),
                           db: Session = Depends(get_db)):
    """The links between a project's connected files (PLAN_FILE_SOURCES_2027-01-02): each link
    type, the files it joins, the column and how many links it holds now."""
    semantic_scope.assert_project(db, principal, project_id, "view")
    from . import file_source_links

    return {"project_id": project_id, "link_types": file_source_links.listed(db, project_id)}


@router.get("/file-sources/{source_id}")
@router.get("/api/v1/file-sources/{source_id}")
def get_file_source(source_id: str, principal: Principal = Depends(require_permission("view")),
                    db: Session = Depends(get_db)):
    return source_dict(_source_for(db, principal, source_id, "view"))


@router.post("/file-sources/{source_id}/sync")
@router.post("/api/v1/file-sources/{source_id}/sync")
def sync_file_source(source_id: str, body: FileSourceSync, principal: Principal = Depends(require_permission("edit")),
                     db: Session = Depends(get_db)):
    """Make the source's objects match this content (the module doc says how)."""
    source = _source_for(db, principal, source_id, "edit")
    project_id = source.project_id
    result = sync_with_children(db, principal, source, body.content, force=body.force, location=body.location)
    return {"source": source_dict(_in_project(db, project_id, source_id)), "sync": result}


@router.delete("/file-sources/{source_id}")
@router.delete("/api/v1/file-sources/{source_id}")
def delete_file_source(source_id: str, retire_objects: bool = Query(default=True),
                       principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    """Disconnect a file. Its objects are retired (the default) or left as they are; the type stays."""
    source = _source_for(db, principal, source_id, "edit")
    project_id = source.project_id
    actor = semantic_scope.principal_id(principal)
    now = _now()
    from .runtime import create_audit_log

    retired_total = 0
    deleted = []
    for target in _children(db, source) + [source]:
        retired = 0
        if retire_objects:
            for instance in list(_owned_rows(db, target)):
                if instance.is_active:
                    _retire(db, instance, target, actor, now)
                    retired += 1
        create_audit_log(db, actor=actor, event_type="file_source.deleted", subject_type="file_source", subject_id=target.id,
                         payload={"project_id": target.project_id, "object_type_id": target.object_type_id,
                                  "parent_id": target.parent_id, "retired": retired})
        retired_total += retired
        deleted.append(target.id)
        db.delete(target)
    from . import file_source_links

    # Its links go with it; the links between the files that stay are kept as they are.
    links = file_source_links.refresh(db, project_id)
    db.commit()
    return {"id": source_id, "deleted": True, "retired": retired_total, "sources_deleted": deleted, "links": links}
