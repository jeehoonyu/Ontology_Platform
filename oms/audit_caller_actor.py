"""Count the routes that record a name the caller typed as the one who acted, and ratchet it.

R15 closed two routes that *authorized* from a value in their own request body. It left the
quieter half of the same mistake alone: routes that accept `actor`, `reviewer` or a similar
field and write it as the actor of an audit entry, the reviewer of an ontology proposal, the
principal who passed a data checkpoint or who granted a role. Under AUTH_MODE=oidc that name
is whatever the caller chose to type, so the audit trail attributes a grant, a review or a
checkpoint pass to someone who never made it. Forty-five handlers did this when the audit
was written; `execute_action_faithful` and the asset-reliability scenario already resolved
the name through the caller, each with its own copy of the rule.

The rule now lives in one place, `production_auth.acting_as(principal, requested)`: the
authenticated caller under OIDC, the request's name (or the caller) in local mode, where
there is one principal and a demo or script may say who it acts for.

**What is measured.** Every mutating route, every query parameter or body field it accepts
named `actor`, `reviewer`, `requester`, `requested_by`, `triggered_by`, `submitted_by`,
`decided_by`, `created_by`, `performed_by` or `approver`, and whether the handler uses it.
A field the handler never reads costs nothing and is not counted. A use inside a
comparison, a condition or a `raise` is a check (`body.actor != principal.id`) and is not
counted. A handler that passes the field through `acting_as` is not counted. Everything
else is.

**What the number is not.** The check reads the handler's own body. A handler that passes the
raw name to a helper which then resolves it correctly is still counted; the remedy is to
resolve it in the handler, where a reviewer looks. A use that is genuinely not attribution
(a name checked against a membership table, say) is listed with its reason in
`docs/caller-actor-exempt.json`, and an exemption whose handler no longer exists, or no
longer uses the field, fails the gate.

  python oms/audit_caller_actor.py
  python oms/audit_caller_actor.py --verbose
  python oms/audit_caller_actor.py --set-baseline
"""
from __future__ import annotations

import argparse
import ast
import inspect
import json
import os
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any, Dict, List

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE = REPO_ROOT / "docs" / "caller-actor-baseline.json"
EXEMPT = REPO_ROOT / "docs" / "caller-actor-exempt.json"
FIELDS = {"actor", "reviewer", "requester", "requested_by", "triggered_by", "submitted_by",
          "decided_by", "created_by", "performed_by", "approver"}


def _routes() -> List[Any]:
    scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    os.environ.setdefault("DATABASE_URL", f"sqlite:///{Path(scratch.name, 'caller_actor.db').as_posix()}")
    sys.path.insert(0, str(REPO_ROOT / "oms"))
    from fastapi.routing import APIRoute
    from app.main import app

    return [route for route in app.routes if isinstance(route, APIRoute)]


def _fields(route: Any) -> List[Dict[str, Any]]:
    out = []
    for param in route.dependant.query_params:
        if param.name in FIELDS:
            out.append({"kind": "query", "field": param.name, "body": None})
    for param in route.dependant.body_params:
        model = getattr(param, "type_", None) or getattr(getattr(param, "field_info", None), "annotation", None)
        for name in (getattr(model, "model_fields", None) or {}):
            if name in FIELDS:
                out.append({"kind": "body", "field": name, "body": param.name})
    return out


def _is_ref(node: ast.AST, field: Dict[str, Any]) -> bool:
    if field["kind"] == "query":
        return isinstance(node, ast.Name) and node.id == field["field"] and isinstance(node.ctx, ast.Load)
    return (isinstance(node, ast.Attribute) and node.attr == field["field"]
            and isinstance(node.value, ast.Name) and node.value.id == field["body"])


def _uses(function: ast.FunctionDef, field: Dict[str, Any]) -> Dict[str, int]:
    """How the handler reads the field: written as attribution, refused, or resolved."""
    parents: Dict[ast.AST, ast.AST] = {}
    body = list(function.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
        body = body[1:]  # the docstring
    for statement in body:
        for parent in ast.walk(statement):
            for child in ast.iter_child_nodes(parent):
                parents[child] = parent
    counts = {"written": 0, "refused": 0, "resolved": 0}
    for statement in body:
        for node in ast.walk(statement):
            if not _is_ref(node, field):
                continue
            kind = "written"
            cursor = node
            while cursor in parents:
                child, cursor = cursor, parents[cursor]
                if isinstance(cursor, (ast.Compare, ast.Raise)) or (
                        isinstance(cursor, (ast.If, ast.While, ast.IfExp, ast.Assert)) and child is cursor.test):
                    kind = "refused"
                    break
                if (isinstance(cursor, ast.Call) and isinstance(cursor.func, (ast.Attribute, ast.Name))
                        and getattr(cursor.func, "attr", getattr(cursor.func, "id", None)) == "acting_as"):
                    kind = "resolved"
                    break
            counts[kind] += 1
    return counts


def read() -> Dict[str, Any]:
    exempt = json.loads(EXEMPT.read_text(encoding="utf-8"))["exempt"] if EXEMPT.exists() else {}
    seen = set()
    findings: List[Dict[str, Any]] = []
    exempted: List[str] = []
    accepted = 0
    for route in _routes():
        if route.methods <= {"GET", "HEAD", "OPTIONS"} or route.endpoint in seen:
            continue
        seen.add(route.endpoint)
        fields = _fields(route)
        if not fields:
            continue
        accepted += 1
        source = textwrap.dedent(inspect.getsource(route.endpoint))
        function = next(node for node in ast.parse(source).body
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))
        for field in fields:
            counts = _uses(function, field)
            if not counts["written"] or counts["resolved"]:
                continue
            key = f"{route.endpoint.__module__.rsplit('.', 1)[-1]}.{route.endpoint.__name__}:{field['field']}"
            if key in exempt:
                exempted.append(key)
                continue
            findings.append({"key": key, "path": route.path, "line": inspect.getsourcelines(route.endpoint)[1]})
    stale = sorted(key for key in exempt if key not in exempted)
    return {"handlers": accepted, "findings": findings, "exempted": sorted(exempted), "stale_exemptions": stale}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--set-baseline", action="store_true")
    args = parser.parse_args()

    reading = read()
    count = len(reading["findings"])
    print(f"{reading['handlers']} mutating handler(s) accept a name for who acted")
    print(f"    {count:>4}  record it without resolving it through the caller")
    print(f"    {len(reading['exempted']):>4}  use it for something other than attribution "
          f"(docs/caller-actor-exempt.json)")
    if args.verbose:
        for row in reading["findings"]:
            print(f"      {row['key']}  {row['path']}")

    if reading["stale_exemptions"]:
        print(f"\nFAIL -- {len(reading['stale_exemptions'])} exemption(s) name a handler that no longer "
              f"exists or no longer uses the field: {', '.join(reading['stale_exemptions'])}.")
        return 1

    if args.set_baseline:
        BASELINE.write_text(json.dumps({
            "provenance": {
                "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "stale_after": "recomputed each run",
            },
            "note": ("Ratchet. Mutating handlers that write a caller-supplied name (actor, reviewer, "
                     "requester...) as the one who acted, without resolving it through "
                     "production_auth.acting_as. Under AUTH_MODE=oidc that name is whatever the "
                     "caller typed."),
            "caller_named_actor_ceiling": count,
            "handlers_reference": reading["handlers"],
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"\nBaseline set: ceiling {count}.")
        return 0

    if not BASELINE.exists():
        print("\nNo baseline recorded. Run with --set-baseline to start the ratchet.")
        return 0

    ceiling = json.loads(BASELINE.read_text(encoding="utf-8"))["caller_named_actor_ceiling"]
    if count > ceiling:
        print(f"\nRATCHET BROKEN: {count} handlers record a name the caller typed, above the ceiling "
              f"of {ceiling}. Resolve it with production_auth.acting_as(principal, name).")
        for row in reading["findings"]:
            print(f"      {row['key']}  {row['path']}")
        return 1
    if count < ceiling:
        print(f"\nRatchet held, and improved: {ceiling} -> {count}. "
              f"Re-run with --set-baseline to lock it in.")
        return 0
    print(f"\nRatchet held: {count} <= {ceiling}.")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from enforcement_runs import recording  # noqa: E402

    sys.exit(recording("audit_caller_actor", main))
