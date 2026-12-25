"""Count object-set materializations whose size follows the object type.

Condition B2 of ``docs/GOAL_2026-08-06.md``. The B1 harness measures four query
shapes; this counts the sites, because the product issues more shapes than any
harness enumerates and a fix that only satisfies the measured four would leave
the rest exactly as they are.

An object set is *materialized* when every row of an object type is loaded into
Python before any limit applies. Two primitives do it:

  runtime._query_object_rows   ``query.all()`` with no SQL limit, then a Python
                               filter pass. Callers slice afterwards.
  runtime._logic_object_rows   ``.all()``, then a Python filter, then
                               ``matched[:limit]``. The limit argument never
                               reaches SQL, so a call site asking for five rows
                               loads the type just as thoroughly as one asking
                               for a billion.

The registry below is not a hardcoded verdict. Each primitive is re-checked
against its own source every run, so when one starts expressing a limit in SQL
its call sites stop counting without anyone editing this file. That matters:
the first version of the chaos gate carried a hand-maintained zero that had to
be remembered on the day it changed, and it was not.

  python oms/audit_query_bounds.py
  python oms/audit_query_bounds.py --set-baseline
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = REPO_ROOT / "oms" / "app"
BASELINE = REPO_ROOT / "docs" / "query-bounds-baseline.json"

# Primitives that load an object set. Value is the module they are defined in.
PRIMITIVES = {
    "_logic_object_rows": "runtime.py",
    "iter_object_rows": "runtime.py",
}

# A `limit` argument this large is not a bound. Call sites pass it when what
# they actually want is the exact total, which is condition B3.
NOMINAL_LIMIT = 100_000

# Decorators that make the enclosing function an HTTP entry point.
ROUTE_DECORATORS = {"get", "post", "put", "patch", "delete", "head", "options"}


def _is_route_handler(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in node.decorator_list:
        call = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(call, ast.Attribute) and call.attr in ROUTE_DECORATORS:
            return True
    return False


def _primitive_body(name: str) -> ast.AST:
    source = (APP_DIR / PRIMITIVES[name]).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise SystemExit(f"{name} is not defined in {PRIMITIVES[name]}; update the registry")


def primitive_materializes(name: str) -> bool:
    """Whether the primitive can hold an object set proportional to the type.

    A primitive is safe when it either bounds the query in SQL with a
    ``.limit(...)`` or streams. ``.all()`` on an unbounded query is the tell,
    and a nominal ``.limit(10**9)`` does not count as a bound because it
    satisfies the letter of the check while loading the type.
    """
    node = _primitive_body(name)
    streams = False
    bounded = False
    for inner in ast.walk(node):
        if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute):
            if inner.func.attr == "execution_options":
                streams = any(kw.arg == "yield_per" for kw in inner.keywords)
            if inner.func.attr == "limit":
                argument = inner.args[0] if inner.args else None
                nominal = (isinstance(argument, ast.Constant)
                           and isinstance(argument.value, int)
                           and argument.value > NOMINAL_LIMIT)
                bounded = bounded or not nominal
        if isinstance(inner, ast.Name) and inner.id == "_stream_object_rows":
            streams = True
    return not (streams or bounded)


def nominal_limit_sites() -> List[Dict[str, object]]:
    """Call sites that ask a primitive for effectively everything.

    These are bounded in memory now -- the primitives stream -- but still walk
    every matching row, because the caller wants an exact total. Condition B3
    is about removing the reason they do that, so the count is tracked
    separately rather than folded into the materialization number, where a
    clean zero would read as the whole problem being solved.
    """
    sites: List[Dict[str, object]] = []
    for path in sorted(APP_DIR.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (func.attr if isinstance(func, ast.Attribute)
                    else func.id if isinstance(func, ast.Name) else None)
            if name not in PRIMITIVES:
                continue
            arguments = list(node.args[3:4]) + [
                kw.value for kw in node.keywords if kw.arg == "limit"]
            for argument in arguments:
                value = None
                if isinstance(argument, ast.Constant) and isinstance(argument.value, int):
                    value = argument.value
                elif (isinstance(argument, ast.BinOp) and isinstance(argument.op, ast.Pow)
                      and isinstance(argument.left, ast.Constant)
                      and isinstance(argument.right, ast.Constant)):
                    value = argument.left.value ** argument.right.value
                if value is not None and value > NOMINAL_LIMIT:
                    sites.append({"module": path.name, "line": node.lineno, "limit": value})
    return sites


def find_call_sites() -> List[Dict[str, object]]:
    sites: List[Dict[str, object]] = []
    for path in sorted(APP_DIR.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        # Map each call node to its enclosing function, so route handlers can be
        # told from helpers a handler calls.
        enclosing: Dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for child in ast.walk(node):
                    enclosing.setdefault(child, node)

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (func.attr if isinstance(func, ast.Attribute)
                    else func.id if isinstance(func, ast.Name) else None)
            if name not in PRIMITIVES:
                continue
            holder = enclosing.get(node)
            if isinstance(holder, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if holder.name == name:
                    continue  # the definition's own recursion, not a call site
                holder_name = holder.name
                direct = _is_route_handler(holder)
            else:
                holder_name = "<module>"
                direct = False
            sites.append({
                "module": path.name,
                "function": holder_name,
                "primitive": name,
                "line": node.lineno,
                "route_handler": direct,
            })
    return sites


# Ways to write an object row that never reach the mapper, and so never reach
# the listener that maintains `geo_min_lon`/`geo_indexed`.
MAPPER_BYPASSES = (
    "ObjectInstance.__table__.insert",
    "bulk_insert_mappings",
    "bulk_save_objects",
    "INSERT INTO object_instances",
)


def mapper_bypass_sites() -> List[Dict[str, object]]:
    """Application writes that skip the ORM, and so skip the geo-bounds listener.

    A row written this way arrives with `geo_indexed` false. That is handled --
    `spatial_query_objects` falls back to a scan rather than returning a wrong
    answer -- but it is handled by being slow, silently, for as long as nobody
    runs `runtime.backfill_geo_bounds`. Benchmarks and migrations legitimately
    bulk-load and set the columns themselves; application code should not, so
    this is ratcheted at zero.
    """
    sites: List[Dict[str, object]] = []
    for path in sorted(APP_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), start=1):
            for marker in MAPPER_BYPASSES:
                if marker in line:
                    sites.append({"module": path.name, "line": number, "marker": marker})
    return sites


# --- Write paths (GOAL_REPAIR R10) ------------------------------------------
#
# The two primitives above are read helpers, so everything this file counted was
# a read. A mutating route -- POST, PUT, PATCH, DELETE -- that loads a whole
# table, project or object type into Python before it writes was invisible: the
# ceiling recorded 0 while `POST /interfaces/{id}/query-objects` loaded every
# instance of every implementing type and sliced the answer afterwards, and
# `POST /project/import` read every stream in the deployment to renumber the
# few it restored. This scan reads those paths directly.
#
# A *write path* is a mutating route handler and every module-level function of
# the same module it calls by name (one level: the helpers that do the reading
# for it). A read there is *unbounded* when it ends in `.all()` and nothing in
# its query bounds the rows it returns:
#
#   - no `.limit(...)`, no `yield_per` (streaming), no `group_by` (one row per
#     group, not per record);
#   - no predicate that narrows it to particular records. Equality or `in_` on
#     an id or a parent's id narrows. A predicate on a *breadth* column does
#     not: the project, a status flag -- and, for object and link instances,
#     the object or link type, because "every instance of this type" is exactly
#     the set whose size follows the data (condition B2 above).
#
# It is a syntactic reading, deliberately coarse in the same way the rest of
# this file is: it cannot know that a table is small. What it gives is a count
# that can only fall, so a new whole-table read on a write path fails the build
# and an old one has a name.

MUTATING_DECORATORS = {"post", "put", "patch", "delete"}

# Columns whose equality says which slice of a table, not which records.
BREADTH_COLUMNS = {
    "project_id", "status", "state", "kind", "type", "active", "is_active",
    "enabled", "archived", "deleted", "event_type", "category", "source",
    "organization_id", "tenant_id",
}
# For the instance tables, the type is breadth too: the set follows the data.
INSTANCE_BREADTH = {"object_type_id", "link_type_id"}
INSTANCE_MODELS = {"ObjectInstance", "LinkInstance"}

# Query-chain calls that bound or stream what `.all()` returns.
CHAIN = "<bindings>"
BOUNDING_CALLS = {"limit", "yield_per", "group_by", "first", "one", "one_or_none",
                  "scalar", "count", "exists"}


def _is_mutating_handler(node: ast.AST) -> bool:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    for decorator in node.decorator_list:
        call = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(call, ast.Attribute) and call.attr in MUTATING_DECORATORS:
            return True
        if (isinstance(call, ast.Attribute) and call.attr == "api_route"
                and isinstance(decorator, ast.Call)):
            for keyword in decorator.keywords:
                if keyword.arg == "methods" and isinstance(keyword.value, (ast.List, ast.Tuple)):
                    named = {str(getattr(item, "value", "")).lower() for item in keyword.value.elts}
                    if named & MUTATING_DECORATORS:
                        return True
    return False


def _named(node: ast.AST) -> str | None:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


def _model_name(node: ast.AST) -> str | None:
    """`models.ObjectType` and `models.ObjectType.id` both name ObjectType."""
    while isinstance(node, ast.Attribute):
        if node.attr[:1].isupper():
            return node.attr
        node = node.value
    if isinstance(node, ast.Name) and node.id[:1].isupper():
        return node.id
    return None


def _narrowing_columns(predicate: ast.AST) -> set:
    """Columns a predicate pins by equality, membership or a pattern.

    `None` stands for a column the scan cannot name (`column.in_(...)` on a
    variable): it is counted as narrowing, so the scan errs towards silence
    rather than towards a false alarm.
    """
    columns: set = set()
    for node in ast.walk(predicate):
        if isinstance(node, ast.Compare) and any(isinstance(op, (ast.Eq, ast.Is)) for op in node.ops):
            for side in [node.left, *node.comparators]:
                if isinstance(side, ast.Attribute):
                    columns.add(side.attr)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"in_", "is_", "like", "ilike", "startswith", "contains", "any", "has"}):
            owner = node.func.value
            chunked = (node.func.attr == "in_" and node.args
                       and isinstance(node.args[0], ast.Subscript)
                       and isinstance(node.args[0].slice, ast.Slice))
            # `column.in_(ids[start:start + 500])` reads a named batch of
            # values, whatever the column: the batch is the bound.
            columns.add(None if chunked or not isinstance(owner, ast.Attribute) else owner.attr)
    return columns


def _read_shape(call: ast.Call, assignments: Dict[str, ast.AST]) -> Dict[str, object] | None:
    """Walk the chain under an `.all()` back to its query; None if it is no query."""
    seen_calls: set = set()
    columns: set = set()
    models: set = set()
    rooted = False
    followed: set = set()
    stack: List[ast.AST] = [call.func.value]
    while stack:
        current = stack.pop()
        if isinstance(current, ast.Name) and current.id in assignments and current.id not in followed:
            followed.add(current.id)
            stack.append(assignments[current.id])
            continue
        if not isinstance(current, ast.Call):
            continue
        name = _named(current.func)
        if name == CHAIN:
            stack.extend(current.args)
            continue
        seen_calls.add(name)
        if name in {"query", "select"}:
            rooted = True
            models.update(filter(None, (_model_name(arg) for arg in current.args)))
        elif name in {"filter", "where"}:
            for argument in current.args:
                columns |= _narrowing_columns(argument)
        elif name == "filter_by":
            columns |= {keyword.arg for keyword in current.keywords}
        elif name == "execution_options" and any(k.arg == "yield_per" for k in current.keywords):
            seen_calls.add("yield_per")
        if isinstance(current.func, ast.Attribute):
            stack.append(current.func.value)
            if name in {"execute", "scalars"} and current.args:
                stack.append(current.args[0])
        elif isinstance(current.func, ast.Name) and current.args and name not in {"query", "select"}:
            # A scoping helper: `_for_project(query, column, project)` and the
            # like. Its first argument is the query; it adds a project at most.
            if "project" in (name or ""):
                columns.add("project_id")
            stack.append(current.args[0])
    if not rooted:
        return None
    return {"calls": seen_calls, "columns": columns, "models": models}


def _is_unbounded(shape: Dict[str, object]) -> bool:
    if shape["calls"] & BOUNDING_CALLS:  # type: ignore[operator]
        return False
    breadth = set(BREADTH_COLUMNS)
    if shape["models"] & INSTANCE_MODELS:  # type: ignore[operator]
        breadth |= INSTANCE_BREADTH
    return not (shape["columns"] - breadth)  # type: ignore[operator]


def write_path_reads(app_dir: Path = APP_DIR) -> List[Dict[str, object]]:
    """Unbounded reads on mutating routes and the helpers they call. R10."""
    sites: List[Dict[str, object]] = []
    for path in sorted(app_dir.glob("*.py")):
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except SyntaxError:
            continue
        helpers = {node.name: node for node in tree.body
                   if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        # function -> the route it is reached from (first one found)
        reached: Dict[ast.AST, str] = {}
        for node in ast.walk(tree):
            if not _is_mutating_handler(node):
                continue
            reached.setdefault(node, node.name)  # type: ignore[attr-defined]
            for inner in ast.walk(node):
                if (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name)
                        and inner.func.id in helpers
                        and not _is_route_handler(helpers[inner.func.id])):
                    reached.setdefault(helpers[inner.func.id], node.name)  # type: ignore[attr-defined]
        recorded: set = set()
        for function, route in reached.items():
            bindings: Dict[str, List[ast.AST]] = {}
            for node in ast.walk(function):
                if (isinstance(node, ast.Assign) and len(node.targets) == 1
                        and isinstance(node.targets[0], ast.Name)):
                    bindings.setdefault(node.targets[0].id, []).append(node.value)
            assignments = _refinements(bindings)
            for node in ast.walk(function):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "all" and not node.args):
                    continue
                if node.lineno in recorded:
                    continue
                shape = _read_shape(node, assignments)
                if shape is None or not _is_unbounded(shape):
                    continue
                recorded.add(node.lineno)
                sites.append({
                    "module": path.name,
                    "line": node.lineno,
                    "function": function.name,  # type: ignore[attr-defined]
                    "route": route,
                    "models": sorted(shape["models"]),  # type: ignore[arg-type]
                })
    return sorted(sites, key=lambda site: (str(site["module"]), int(site["line"])))


def _refinements(bindings: Dict[str, List[ast.AST]]) -> Dict[str, ast.AST]:
    """Resolve each name to one chain that carries every binding of it.

    `q = db.query(T)` followed by `q = q.filter(T.id.in_(ids))` is one query
    with one predicate. Keeping only the last binding would point the name at
    itself; keeping only the first would lose the predicate. Both are walked.
    """
    resolved: Dict[str, ast.AST] = {}
    for name, values in bindings.items():
        resolved[name] = (values[0] if len(values) == 1 else
                          ast.Call(func=ast.Name(id=CHAIN, ctx=ast.Load()),
                                   args=list(values), keywords=[]))
    return resolved


def measure() -> Dict[str, object]:
    unbounded = {name for name in PRIMITIVES if primitive_materializes(name)}
    sites = find_call_sites()
    live = [site for site in sites if site["primitive"] in unbounded]
    nominal = nominal_limit_sites()
    writes = write_path_reads()
    return {
        "primitives": {name: ("materializes" if name in unbounded else "bounded")
                       for name in sorted(PRIMITIVES)},
        "call_sites_total": len(sites),
        "unbounded_call_sites": len(live),
        "unbounded_modules": sorted({str(site["module"]) for site in live}),
        "direct_route_handlers": sum(1 for site in live if site["route_handler"]),
        "sites": live,
        "nominal_limit_call_sites": len(nominal),
        "nominal_limit_sites": nominal,
        "mapper_bypass_sites": mapper_bypass_sites(),
        "write_path_unbounded_reads": len(writes),
        "write_path_sites": writes,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--set-baseline", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    reading = measure()
    print("Object-set materialization audit\n")
    for name, state in reading["primitives"].items():
        print(f"  {name:<24} {state}")
    print(f"\n  materializing call sites        {reading['unbounded_call_sites']}")
    print(f"  of those, route handlers        {reading['direct_route_handlers']}")
    print(f"  modules affected                {len(reading['unbounded_modules'])}")
    for module in reading["unbounded_modules"]:
        count = sum(1 for site in reading["sites"] if site["module"] == module)
        print(f"    {module:<28} {count}")
    print(f"\n  call sites asking for everything (B3, still scan)  "
          f"{reading['nominal_limit_call_sites']}")
    bypasses = reading["mapper_bypass_sites"]
    print(f"  application writes bypassing the geo-bounds listener  {len(bypasses)}")
    for site in bypasses:
        print(f"    {site['module']}:{site['line']} {site['marker']}")
    writes = reading["write_path_sites"]
    print(f"  unbounded reads on write paths (R10)                 {len(writes)}")
    for site in writes:
        print(f"    {site['module']}:{site['line']} {site['function']} "
              f"(via {site['route']}) {', '.join(site['models'])}")
    if args.verbose:
        for site in reading["nominal_limit_sites"]:
            print(f"    {site['module']}:{site['line']} limit={site['limit']:,}")
    if args.verbose:
        print()
        for site in reading["sites"]:
            marker = "route" if site["route_handler"] else "     "
            print(f"    {marker} {site['module']}:{site['line']} "
                  f"{site['function']} -> {site['primitive']}")

    if args.set_baseline:
        BASELINE.write_text(json.dumps({
            "unbounded_call_sites_ceiling": reading["unbounded_call_sites"],
            "write_path_unbounded_reads_ceiling": reading["write_path_unbounded_reads"],
            "note": "Ratchet. These counts may fall and must never rise. "
                    "A new call site on an unbounded primitive, or a new unbounded "
                    "read on a mutating route or a helper it calls, fails the build.",
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"\nBaseline set: ceiling {reading['unbounded_call_sites']}, "
              f"write paths {reading['write_path_unbounded_reads']}.")
        return 0

    if not BASELINE.exists():
        print("\nNo baseline recorded. Run with --set-baseline to start the ratchet.")
        return 0
    recorded = json.loads(BASELINE.read_text(encoding="utf-8"))
    ceiling = recorded["unbounded_call_sites_ceiling"]
    write_ceiling = recorded.get("write_path_unbounded_reads_ceiling")
    if write_ceiling is None:
        print("\nRATCHET BROKEN: the baseline records no write-path ceiling. "
              "Run with --set-baseline to record it.")
        return 1
    if reading["write_path_unbounded_reads"] > write_ceiling:
        print(f"\nRATCHET BROKEN: {reading['write_path_unbounded_reads']} unbounded reads "
              f"on write paths, above the ceiling of {write_ceiling}. Bound the new "
              "read with a limit, stream it with yield_per, or narrow it to the "
              "records the write needs.")
        return 1
    if reading["unbounded_call_sites"] > ceiling:
        print(f"\nRATCHET BROKEN: {reading['unbounded_call_sites']} unbounded call "
              f"sites, above the ceiling of {ceiling}.")
        return 1
    if reading["mapper_bypass_sites"]:
        print("\nRATCHET BROKEN: application code writes object rows without the "
              "mapper, so their geographic bounds are never computed. Spatial "
              "queries then fall back to scanning, correctly but silently.")
        return 1
    print(f"\nRatchet held: {reading['unbounded_call_sites']} <= {ceiling}, "
          f"write paths {reading['write_path_unbounded_reads']} <= {write_ceiling}, "
          f"0 mapper bypasses.")
    return 0


if __name__ == "__main__":
    from enforcement_runs import recording  # noqa: E402
    sys.exit(recording("audit_query_bounds", main))