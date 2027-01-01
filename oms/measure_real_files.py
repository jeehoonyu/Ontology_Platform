"""Measure how much of a set of real output files file sources connect (PLAN_FILE_SOURCES_2027-01-01).

Give it the CSV, JSON and JSON Lines files other projects write (paths, or `--list` a file of paths);
it connects each to a scratch project on an in-process server (SQLite in a temporary folder), one
`POST /file-sources` per file, as `add-source` does, and counts:

- **files connected:** the file and every source it made loaded without an error;
- **record sets:** found by a reading of its own, not the platform's: a CSV or JSON Lines file, a
  JSON list of objects, objects keyed by name (two or more, alike: each has at least half of its
  fields among those more than half share), or a table by columns (`fields`/`columns` with
  `rows`/`data`), at the top of the file or one level in;
- **record sets that became rows:** the file itself, or the child source at that field, holds
  one object per record (for a record set at the top, more than one object, or any for a list);
- **keyed by position:** sources whose rows no columns tell apart.

Only counts are printed; `--names` adds the file names of what did not become rows. Nothing is
written outside the temporary folder.

Run:
  python oms/measure_real_files.py ../rates/signals/*.json ../levels/levels.csv
  python oms/measure_real_files.py --list files.txt --names
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Tuple

HERE = Path(__file__).resolve().parent
FORMATS = {".csv": "csv", ".json": "json", ".jsonl": "jsonl", ".ndjson": "jsonl"}


def _record_list(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(item, dict) for item in value)


def _record_map(value: Any) -> bool:
    if not (isinstance(value, dict) and len(value) >= 2 and all(isinstance(item, dict) and item for item in value.values())):
        return False
    counts = Counter(name for item in value.values() for name in item)
    common = {name for name, count in counts.items() if count * 2 > len(value)}
    return bool(common) and all(len(set(item) & common) * 2 >= len(item) for item in value.values())


def _table(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    columns = value.get("fields", value.get("columns"))
    rows = value.get("rows", value.get("data"))
    return (isinstance(columns, list) and bool(columns) and all(isinstance(name, str) for name in columns)
            and isinstance(rows, list) and bool(rows) and all(isinstance(row, list) and len(row) == len(columns) for row in rows))


def record_sets(path: Path, text: str) -> List[Tuple[str, str]]:
    """(field, kind) for each record set: field "" is the whole file."""
    fmt = FORMATS[path.suffix.lower()]
    if fmt != "json":
        return [("", fmt)]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    for test, kind in ((_record_list, "list"), (_record_map, "map"), (_table, "table")):
        if test(data):
            return [("", kind)]
    found = []
    if isinstance(data, dict):
        for field, value in data.items():
            for test, kind in ((_record_list, "list"), (_record_map, "map"), (_table, "table")):
                if test(value):
                    found.append((field, kind))
                    break
    return found


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--list", type=Path, help="a file with one path per line")
    parser.add_argument("--names", action="store_true", help="name the files whose record sets did not become rows")
    args = parser.parse_args(argv)
    files = list(args.files)
    if args.list:
        files += [Path(line.strip()) for line in args.list.read_text().splitlines() if line.strip()]
    files = [path for path in files if path.suffix.lower() in FORMATS]
    if not files:
        parser.error("no CSV, JSON or JSON Lines files given")

    work = Path(tempfile.mkdtemp(prefix="measure_real_files_"))
    os.environ["DATABASE_URL"] = f"sqlite:///{work / 'measure.db'}"
    os.environ["AUTH_MODE"] = "local"
    os.environ["APP_ENV"] = "test"
    sys.path.insert(0, str(HERE))
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app, base_url="http://localhost")
    client.post("/tenancy/organizations", json={"id": "measure", "display_name": "Measure"})
    client.post("/tenancy/projects", json={"id": "measure", "organization_id": "measure", "display_name": "Measure"})

    totals: Counter = Counter()
    found_by_kind: Counter = Counter()
    rows_by_kind: Counter = Counter()
    missed: List[str] = []
    used: set = set()
    started = time.time()
    for path in files:
        totals["files"] += 1
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            totals["files_unreadable"] += 1
            continue
        sets = record_sets(path, text)
        source_id = re.sub(r"[^A-Za-z0-9_]", "_", path.stem).strip("_") or "source"
        source_id = source_id if source_id[0].isalpha() else "src_" + source_id
        base, number = source_id[:90], 1
        while source_id in used:
            number += 1
            source_id = f"{base}_{number}"
        used.add(source_id)
        response = client.post("/file-sources", json={"id": source_id, "project_id": "measure", "content": text,
                                                      "format": FORMATS[path.suffix.lower()]})
        result = response.json() if response.status_code == 201 else None
        sync = (result or {}).get("sync", {})
        children = sync.get("children", [])
        whole = response.status_code == 201 and all(child.get("status") != "FAILED" for child in children)
        totals["files_connected"] += int(whole)
        totals["rows_loaded"] += int(sync.get("rows", 0)) + sum(int(child.get("rows") or 0) for child in children)
        sources = [result["source"]] if result else []
        sources += [client.get(f"/file-sources/{child['id']}").json() for child in children]
        totals["keyed_by_position"] += sum(1 for source in sources if not source.get("key_fields") and source.get("row_count", 0) > 1)
        by_path = {child.get("records_path"): child for child in children if child.get("status") != "FAILED"}
        for field, kind in sets:
            found_by_kind[kind] += 1
            if field == "":
                became = bool(result) and (kind in ("csv", "jsonl", "list") or int(sync.get("rows", 0)) > 1)
            else:
                became = field in by_path
            rows_by_kind[kind] += int(became)
            if not became:
                missed.append(f"{path.name}:{field or '(file)'} ({kind})")
    measures = {
        **{name: totals[name] for name in ("files", "files_connected", "files_unreadable", "rows_loaded", "keyed_by_position")},
        "record_sets": sum(found_by_kind.values()),
        "record_sets_as_rows": sum(rows_by_kind.values()),
        "record_sets_by_kind": dict(found_by_kind),
        "as_rows_by_kind": dict(rows_by_kind),
        "seconds": round(time.time() - started, 1),
    }
    if args.names:
        measures["not_as_rows"] = missed
    print(json.dumps(measures, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
