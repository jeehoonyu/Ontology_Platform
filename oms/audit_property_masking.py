"""Count the route handlers that read objects and never consult the property mask, and ratchet it down.

R16 of GOAL_REPAIR_2026-08-23. A property flagged `sensitive` is masked for a caller without
`view_sensitive`, and `app/property_masking.py` is the one place that decides and applies that.
Steps 1 to 3 put it on the v1 query, graph and history, every record of a past state, the object
routes, object sets, GIS and Object Explorer. They did not reach the long tail: analytics, Vertex,
Fusion, Workshop, Slate, Quiver and the rest still hand back what they read. This is the count of
that tail, so it can only fall and a new raw reader cannot arrive unseen.

**What is measured.** Every route handler in `oms/app` (a function decorated `@router.<verb>` or
`@app.<verb>`, `delete` aside) whose body names an object store or an object reader -- the
`ObjectInstance` model, a snapshot, a change event, the outbox or event log, or one of the
runtime functions that returns objects -- and whether that body names `property_masking`, or
calls a function in its own module that does.

**What the number is not.** It is coarse in both directions. A handler that reads objects only
to count them, or to write one the caller sent, is counted though it returns no value; one that
reaches objects through a helper in another module is not counted at all; and one that names
the mask and applies it to half its output passes. It is a ratchet, not a verdict: what it can
honestly say is that the count fell, and that a new handler returning raw objects raises it.

  python oms/audit_property_masking.py
  python oms/audit_property_masking.py --verbose
  python oms/audit_property_masking.py --set-baseline
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

REPO_ROOT = Path(__file__).resolve().parent.parent
APP = REPO_ROOT / "oms" / "app"
BASELINE = REPO_ROOT / "docs" / "property-masking-baseline.json"

VERBS = {"get", "post", "put", "patch", "api_route", "websocket"}
ROUTERS = {"router", "app", "api_router", "public_router"}

# Names whose appearance in a handler means it reads object instances or a record of one.
OBJECT_SOURCES = frozenset({
    "ObjectInstance", "ObjectSnapshot", "ObjectChangeEvent", "EventOutbox", "PlatformEventLog",
    "query_object_set", "aggregate_object_set", "search_around_objects", "build_object_profile",
    "evaluate_saved_object_set", "spatial_query_objects", "object_set_feature_collection",
    "evaluate_geofence", "render_map_layer", "_logic_object_rows", "_object_to_dict",
    "_object_dict", "_timeline", "explain_object_by_id", "evaluate_decision_scope_inline",
    "run_scenario_inline", "evaluate_object_rows_inline", "build_context_pack", "plan_agent_session",
    "AgentToolRun", "_invoke_agent",
})
MASK_MODULE = "property_masking"


def _is_route(node: ast.AST) -> bool:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if (isinstance(target, ast.Attribute) and target.attr in VERBS
                and isinstance(target.value, ast.Name) and (target.value.id in ROUTERS or target.value.id.endswith("router"))):
            return True
    return False


def _names(node: ast.AST) -> Set[str]:
    found: Set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            found.add(child.id)
        elif isinstance(child, ast.Attribute):
            found.add(child.attr)
    return found


def _called(node: ast.AST) -> Set[str]:
    found: Set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func = child.func
            if isinstance(func, ast.Name):
                found.add(func.id)
            elif isinstance(func, ast.Attribute):
                found.add(func.attr)
    return found


def _module_sites(path: Path) -> List[Dict[str, Any]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    # One level of helper: a function of this module that names the mask module masks for its callers.
    maskers = {node.name for node in functions if not _is_route(node) and MASK_MODULE in _names(node)}
    sites: List[Dict[str, Any]] = []
    for node in ast.walk(tree):
        if not _is_route(node):
            continue
        names = _names(node)
        sources = sorted(names & OBJECT_SOURCES)
        if not sources:
            continue
        masked = MASK_MODULE in names or bool(_called(node) & maskers)
        sites.append({"module": path.name, "line": node.lineno, "handler": node.name,
                      "sources": sources, "masked": masked})
    return sites


def read(app_dir: Optional[Path] = None) -> Dict[str, Any]:
    root = Path(app_dir) if app_dir else APP
    sites: List[Dict[str, Any]] = []
    for path in sorted(root.glob("*.py")):
        if path.name == f"{MASK_MODULE}.py":
            continue
        sites.extend(_module_sites(path))
    unmasked = [site for site in sites if not site["masked"]]
    modules: Dict[str, int] = {}
    for site in unmasked:
        modules[site["module"]] = modules.get(site["module"], 0) + 1
    return {
        "object_readers": len(sites),
        "masked_readers": len(sites) - len(unmasked),
        "unmasked_readers": len(unmasked),
        "modules": dict(sorted(modules.items(), key=lambda item: (-item[1], item[0]))),
        "sites": sites,
    }


def unmasked_handlers(reading: Dict[str, Any]) -> Iterable[str]:
    return (f"{site['module']}:{site['handler']}" for site in reading["sites"] if not site["masked"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--set-baseline", action="store_true")
    args = parser.parse_args()

    reading = read()
    print(f"{reading['object_readers']} route handlers read objects; "
          f"{reading['masked_readers']} consult the property mask, {reading['unmasked_readers']} do not")
    for module, count in list(reading["modules"].items())[:15]:
        print(f"    {count:>4}  {module}")
    if args.verbose:
        for site in reading["sites"]:
            if not site["masked"]:
                print(f"      {site['module']}:{site['line']}  {site['handler']}  ({', '.join(site['sources'])})")

    if args.set_baseline:
        BASELINE.write_text(json.dumps({
            "provenance": {
                "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "stale_after": "recomputed each run",
            },
            "note": ("Ratchet, R16 of GOAL_REPAIR. Route handlers that name an object store or reader "
                     "and never name property_masking. Coarse in both directions; what it can honestly "
                     "say is that the count fell, and that a new raw reader cannot arrive unnoticed."),
            "unmasked_object_readers_ceiling": reading["unmasked_readers"],
            "object_readers_reference": reading["object_readers"],
            "masked_readers_reference": reading["masked_readers"],
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"\nBaseline set: ceiling {reading['unmasked_readers']}.")
        return 0

    if not BASELINE.exists():
        print("\nNo baseline recorded. Run with --set-baseline to start the ratchet.")
        return 1

    ceiling = json.loads(BASELINE.read_text(encoding="utf-8"))["unmasked_object_readers_ceiling"]
    if reading["unmasked_readers"] > ceiling:
        print(f"\nRATCHET BROKEN: {reading['unmasked_readers']} handlers read objects without the "
              f"property mask, above the ceiling of {ceiling}. A viewer without view_sensitive "
              f"reads a masked value through each.")
        return 1
    if reading["unmasked_readers"] < ceiling:
        print(f"\nRatchet held, and improved: {ceiling} -> {reading['unmasked_readers']}. "
              f"Re-run with --set-baseline to lock it in.")
        return 0
    print(f"\nRatchet held: {reading['unmasked_readers']} <= {ceiling}.")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from enforcement_runs import recording  # noqa: E402

    sys.exit(recording("audit_property_masking", main))
