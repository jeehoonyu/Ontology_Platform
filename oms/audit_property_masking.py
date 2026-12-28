"""Count the route handlers that read objects and can hand back a property value unmasked, and ratchet it.

R16 of GOAL_REPAIR_2026-08-23. A property flagged `sensitive` is masked for a caller without
`view_sensitive`, and `app/property_masking.py` is the one place that decides and applies that.
Steps 1 to 3 put it on the v1 query, graph and history, every record of a past state, the object
routes, object sets, GIS and Object Explorer; the long tail followed. This is the count of what is
left, so it can only fall and a new raw reader cannot arrive unseen.

**What is read.** Every route handler in `oms/app` (a function decorated `@router.<verb>` or
`@app.<verb>`, `delete` aside) whose body names an object store or an object reader -- the
`ObjectInstance` model, a snapshot, a change event, the outbox or event log, or one of the
runtime functions that returns objects (`OBJECT_SOURCES`).

**Masked.** A reader is masked when its body names `property_masking`, or uses a function or
class that does: one of its own module, or one it imports from another module of the app, by
name or through a module alias (`_notepad.LiveScope`, which masks every object a Notepad
document resolves).

**Value-free.** An unmasked reader is then followed value by value (`_Flow`): what it read is
tainted, either as a *row* (an object, an outbox event, a query over them, a reader's result)
or as a *value* (a property map, a payload, anything taken out of a row but its id and
bookkeeping columns, `METADATA`). Taint follows assignment, loops, comprehensions, containers,
mutating methods and calls; a call to a function of the handler's own module is followed into
that function. It is cleared only by what cannot carry a value: a count (`.count()`,
`func.count`, `len`), a bookkeeping column or key (`row.id`, `snap.get("seq")`), whether a row
exists (`row is None`, `not row`), and whether a property map has a key
(`name in obj.properties`). A handler none of whose `return`, `raise` or `yield` can carry
taint returns no property value -- counts, ids, or the caller's own input -- and is listed, not
counted.

**Allowlisted.** What the flow cannot settle and a reading of the code can is in `ALLOWLIST`,
one sentence of reason each, pinned to a hash of the handler and of every function of its own
module it calls. An entry fails the audit when that hash moves (read it again), and when its
handler is gone, masked or cleared by the flow (remove it), so an allowlisted handler cannot
start returning something else unseen.

**What the number is not.** It reads one module at a time. A handler that reaches objects only
through a helper in another module that is not in `OBJECT_SOURCES` is not read at all; a value
that only steers a branch (`if obj.properties["x"]: return 1`) is not followed; a count filtered
by a value is a count; and a handler that names the mask and applies it to half its output
passes. What it can honestly say is that no handler it reads hands back a value it can follow
there, and that a new one that does raises the count.

  python oms/audit_property_masking.py
  python oms/audit_property_masking.py --verbose
  python oms/audit_property_masking.py --set-baseline
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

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

# Columns of a row, and keys of a record of one, that carry no property value: identity and
# bookkeeping. Anything else taken out of a row is a value.
METADATA = frozenset({
    "id", "object_id", "object_type_id", "project_id", "link_type_id", "seq", "sequence",
    "status", "event_type", "topic", "aggregate_type", "aggregate_id", "actor", "attempts",
    "max_attempts", "available_at", "created_at", "updated_at", "completed_at", "is_active",
    "object_version", "transaction_time", "valid_from", "valid_to", "source_type", "source_id",
    "source_asset_id", "idempotency_key", "version",
})
# Whole property maps: `key in <one of these>` asks whether a property is set, not what it holds.
PROPERTY_MAPS = frozenset({"properties", "before_state", "after_state", "payload", "lineage"})
# Query and result methods that keep what they are called on: a query over rows still holds rows,
# and narrowing, ordering or fetching it adds nothing of what its arguments hold.
CHAIN = frozenset({
    "filter", "filter_by", "where", "order_by", "group_by", "having", "limit", "offset",
    "options", "distinct", "execution_options", "yield_per", "first", "all", "one", "one_or_none",
    "scalar", "scalar_one", "scalar_one_or_none", "subquery", "cte", "c",
})
# Query methods that also bring in what they are given.
JOINS = frozenset({"join", "outerjoin", "select_from", "correlate", "union", "union_all", "add_entity",
                   "add_columns"})
# Calls whose result is a number or a type test, whatever they are given.
COUNTERS = frozenset({"len", "isinstance", "hasattr", "callable"})
# Methods that put their arguments into what they are called on.
MUTATORS = frozenset({"append", "extend", "insert", "add", "update", "setdefault", "appendleft"})
# A session holds what is added to it, but reading from it is what the sources already say.
SESSIONS = frozenset({"db", "session", "self"})

CLEAN, ROW, VALUE = 0, 1, 2

# Unmasked readers whose answer the flow cannot clear and a reading of the code can. Each entry
# says why, and is pinned to `fingerprint` (the handler and the functions of its own module it
# calls): a change to any of them fails the audit until the handler is read again.
ALLOWLIST: Dict[str, Dict[str, str]] = {
    "pilot_recovery.py:write_recovery_mark": {
        "reason": "Reads and writes only its own `pilot-recovery-mark:` outbox row, by an id this module builds, "
                  "and answers that row's own payload (kind, sequence, written_at, migration_head), which this "
                  "module wrote and which holds no object state.",
        "fingerprint": "3dcf2168cf8d9ecb016959ac9dbb4a0f26432018f5b469e02a05d233c85c7967",
    },
    "pilot_recovery.py:highest_recovery_mark": {
        "reason": "Reads only outbox rows of event type `pilot.recovery.mark`, which only this module writes, "
                  "and answers their own payload (kind, sequence, written_at, migration_head).",
        "fingerprint": "e1309b2a86556083cfdb4facf5c2f2b6c44211481f4027979b8bb8701e84675b",
    },
    "pilot_recovery.py:write_recovery_probe": {
        "reason": "Reads and writes only its own `pilot-recovery-probe:` outbox row, by an id this module builds, "
                  "and answers that row's own payload, which holds no object state.",
        "fingerprint": "82eb86ad8568c2d6060c3cca26a451dec15e2edbe1e0f2be6205e092edf48e68",
    },
}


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


def _maskers(tree: ast.Module) -> Set[str]:
    """Top-level functions and classes of a module that name the mask module."""
    return {node.name for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and not _is_route(node) and MASK_MODULE in _names(node)}


def _imports(tree: ast.Module) -> Tuple[Dict[str, str], Dict[str, Tuple[str, str]]]:
    """This module's aliases for sibling modules, and the names it imports from them."""
    modules: Dict[str, str] = {}
    names: Dict[str, Tuple[str, str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level != 1:
            continue
        for alias in node.names:
            local = alias.asname or alias.name
            if node.module is None:
                modules[local] = alias.name
            else:
                names[local] = (node.module.split(".")[0], alias.name)
    return modules, names


def _masked_elsewhere(handler: ast.AST, tree: ast.Module, maskers_by_module: Dict[str, Set[str]]) -> bool:
    """Whether the handler uses a mask helper it imports from another module of the app."""
    modules, names = _imports(tree)
    for node in ast.walk(handler):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            module = modules.get(node.value.id)
            if module and node.attr in maskers_by_module.get(module, set()):
                return True
        elif isinstance(node, ast.Name) and node.id in names:
            module, name = names[node.id]
            if name in maskers_by_module.get(module, set()):
                return True
    return False


def _root(node: ast.AST) -> Optional[str]:
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Call, ast.Starred)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def _position(node: ast.AST) -> bool:
    """A literal list position: `rows[0]`, `rows[-1]`."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        node = node.operand
    return isinstance(node, ast.Constant) and type(node.value) is int


def _shape(node: ast.AST) -> Optional[int]:
    """The width of a literal list of equal-width tuples, which a loop unpacks position by position."""
    if not isinstance(node, (ast.List, ast.Tuple)) or not node.elts:
        return None
    widths = {len(element.elts) if isinstance(element, (ast.Tuple, ast.List)) else -1 for element in node.elts}
    return widths.pop() if len(widths) == 1 and -1 not in widths else None


def _key(node: ast.AST) -> Optional[str]:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


class _Flow:
    """Where what a function read can go: a small taint analysis over one function body.

    The environment only grows (a name once tainted stays tainted) and the body is read again
    until it stops changing, so neither the order of statements nor a loop can hide a flow.
    """

    def __init__(self, functions: Dict[str, ast.AST], depth: int = 0, cache: Optional[Dict] = None):
        self.functions = functions
        self.depth = depth
        self.cache: Dict[Any, int] = {} if cache is None else cache
        self.env: Dict[str, int] = {}
        self.closures: Set[str] = set()
        self.closure_args: Dict[str, int] = {}
        self.shapes: Dict[str, List[int]] = {}
        self.reshaped: Set[str] = set()
        self.changed = False

    # -- the environment ----------------------------------------------------------------------
    def _taint(self, name: Optional[str], level: int) -> None:
        if name and level > self.env.get(name, CLEAN):
            self.env[name] = level
            self.changed = True

    def _bind(self, target: ast.AST, level: int, value: Optional[ast.AST] = None) -> None:
        if isinstance(target, ast.Name):
            self._taint(target.id, level)
        elif isinstance(target, (ast.Tuple, ast.List)):
            pairs = isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts)
            for index, element in enumerate(target.elts):
                if pairs:
                    self._bind(element, self.expr(value.elts[index]), value.elts[index])
                else:
                    self._bind(element, level)
        elif isinstance(target, ast.Starred):
            self._bind(target.value, level)
        elif isinstance(target, ast.Subscript):
            self._taint(_root(target), max(level, self.expr(target.slice)))
        elif isinstance(target, ast.Attribute) and _root(target) not in SESSIONS:
            self._taint(_root(target), level)

    def _positions(self, iterable: ast.AST) -> Optional[List[int]]:
        """Per position, the worst a literal list of tuples holds, read directly or through a name
        that is only ever assigned such lists."""
        if isinstance(iterable, ast.Name):
            return None if iterable.id in self.reshaped else self.shapes.get(iterable.id)
        width = _shape(iterable)
        if width is None:
            return None
        return [max(self.expr(element.elts[index]) for element in iterable.elts) for index in range(width)]

    def _bind_each(self, target: ast.AST, iterable: ast.AST) -> None:
        """Bind a loop's target to one element of what it iterates."""
        positions = self._positions(iterable)
        if positions is not None and isinstance(target, (ast.Tuple, ast.List)) and len(target.elts) == len(positions):
            for element, level in zip(target.elts, positions):
                self._bind(element, level)
        else:
            self._bind(target, self.expr(iterable))

    # -- expressions --------------------------------------------------------------------------
    def expr(self, node: Optional[ast.AST]) -> int:
        if node is None or isinstance(node, ast.Constant):
            return CLEAN
        if isinstance(node, ast.Name):
            return ROW if node.id in OBJECT_SOURCES else self.env.get(node.id, CLEAN)
        if isinstance(node, ast.Attribute):
            if node.attr in OBJECT_SOURCES:
                return ROW
            base = self.expr(node.value)
            if base == ROW:
                return CLEAN if node.attr in METADATA else ROW if node.attr in CHAIN else VALUE
            return base
        if isinstance(node, ast.Subscript):
            base = self.expr(node.value)
            if base == CLEAN:
                return self.expr(node.slice)
            if _key(node.slice) in METADATA:
                return CLEAN
            if isinstance(node.slice, ast.Slice) or _position(node.slice):
                return base  # some of the rows, or one of them
            return VALUE
        if isinstance(node, ast.Call):
            return self.call(node)
        if isinstance(node, ast.UnaryOp):
            level = self.expr(node.operand)
            return CLEAN if isinstance(node.op, ast.Not) and level == ROW else level
        if isinstance(node, ast.Compare):
            return self.compare(node)
        if isinstance(node, ast.BoolOp):
            return max(self.expr(value) for value in node.values)
        if isinstance(node, ast.BinOp):
            return max(self.expr(node.left), self.expr(node.right))
        if isinstance(node, ast.IfExp):
            return max(self.expr(node.body), self.expr(node.orelse))
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return max((self.expr(element) for element in node.elts), default=CLEAN)
        if isinstance(node, ast.Dict):
            return max((self.expr(part) for part in [*node.keys, *node.values] if part is not None), default=CLEAN)
        if isinstance(node, ast.JoinedStr):
            return max((self.expr(value) for value in node.values), default=CLEAN)
        if isinstance(node, ast.FormattedValue):
            return self.expr(node.value)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            level = CLEAN
            for generator in node.generators:
                self._bind_each(generator.target, generator.iter)
                for condition in generator.ifs:
                    level = max(level, self.expr(condition))
            if isinstance(node, ast.DictComp):
                return max(level, self.expr(node.key), self.expr(node.value))
            return max(level, self.expr(node.elt))
        if isinstance(node, (ast.Starred, ast.Await, ast.Yield, ast.YieldFrom)):
            return self.expr(node.value)
        if isinstance(node, ast.NamedExpr):
            level = self.expr(node.value)
            self._bind(node.target, level)
            return level
        if isinstance(node, ast.Lambda):
            return self.expr(node.body)
        return max((self.expr(child) for child in ast.iter_child_nodes(node)
                    if isinstance(child, ast.expr)), default=CLEAN)

    def compare(self, node: ast.Compare) -> int:
        left = self.expr(node.left)
        if (left == ROW and all(isinstance(op, (ast.Is, ast.IsNot)) for op in node.ops)
                and all(isinstance(c, ast.Constant) and c.value is None for c in node.comparators)):
            return CLEAN  # whether a row exists
        if left == CLEAN and all(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
            container = node.comparators[0]
            if isinstance(container, ast.BoolOp) and isinstance(container.op, ast.Or):
                container = container.values[0]
            if isinstance(container, ast.Attribute) and container.attr in PROPERTY_MAPS:
                return CLEAN  # whether a property is set
        return VALUE if max([left, *(self.expr(c) for c in node.comparators)]) else CLEAN

    def call(self, node: ast.Call) -> int:
        func = node.func
        args = [self.expr(arg) for arg in node.args] + [self.expr(kw.value) for kw in node.keywords]
        given = max(args, default=CLEAN)
        if isinstance(func, ast.Name):
            if func.id in COUNTERS:
                return CLEAN
            if func.id == "bool":
                return CLEAN if given == ROW else given
            if func.id in self.closures:
                if given > self.closure_args.get(func.id, CLEAN):
                    self.closure_args[func.id] = given
                    self.changed = True
                return self.env.get(func.id, CLEAN)
            if func.id in self.functions and func.id not in OBJECT_SOURCES:
                summary = self.summary(func.id, node, args)
                if summary is not None:
                    return summary
        if isinstance(func, ast.Attribute):
            if func.attr == "count":
                return CLEAN
            base = self.expr(func.value)
            if func.attr == "get" and base and node.args and _key(node.args[0]) in METADATA:
                return CLEAN
            if func.attr == "with_entities":
                return given
            if func.attr in CHAIN:
                return base
            if func.attr in JOINS:
                return max(base, given)
            if func.attr in MUTATORS and _root(func.value) not in SESSIONS:
                self._taint(_root(func.value), given)
        return max(self.expr(func), given)

    def summary(self, name: str, node: ast.Call, args: List[int]) -> Optional[int]:
        """What a function of the handler's own module answers, given what it is passed."""
        if self.depth >= 3 or any(isinstance(arg, ast.Starred) for arg in node.args) \
                or any(keyword.arg is None for keyword in node.keywords):
            return None
        function = self.functions[name]
        params = [*function.args.posonlyargs, *function.args.args]
        bound: Dict[str, int] = {}
        for index in range(min(len(node.args), len(params))):
            bound[params[index].arg] = args[index]
        for offset, keyword in enumerate(node.keywords):
            bound[keyword.arg] = args[len(node.args) + offset]
        key = (name, tuple(sorted(bound.items())))
        if key not in self.cache:
            self.cache[key] = VALUE  # a recursive call answers the worst until it is known
            flow = _Flow(self.functions, self.depth + 1, self.cache)
            flow.env.update(bound)
            self.cache[key] = flow.run(function)
        return self.cache[key]

    # -- statements ---------------------------------------------------------------------------
    def statements(self, body: List[ast.stmt], sinks: List[Tuple[str, int]]) -> None:
        for statement in body:
            self.statement(statement, sinks)

    def statement(self, node: ast.stmt, sinks: List[Tuple[str, int]]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # A closure: its parameters hold the worst it is called with, and calling it
            # answers the worst it returns. Its own returns are not the handler's.
            self.closures.add(node.name)
            for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
                self._taint(arg.arg, self.closure_args.get(node.name, CLEAN))
            inner: List[Tuple[str, int]] = []
            self.statements(node.body, inner)
            self._taint(node.name, max((level for _, level in inner), default=CLEAN))
            return
        if isinstance(node, ast.ClassDef):
            return
        if isinstance(node, ast.Return):
            sinks.append(("return", self.expr(node.value)))
        elif isinstance(node, ast.Raise):
            sinks.append(("raise", self.expr(node.exc)))
        elif isinstance(node, ast.Assign):
            level = self.expr(node.value)
            for target in node.targets:
                self._bind(target, level, node.value)
                if isinstance(target, ast.Name) and _shape(node.value) is not None:
                    positions = self._positions(node.value)
                    known = self.shapes.get(target.id)
                    if known is not None and len(known) == len(positions):
                        positions = [max(pair) for pair in zip(known, positions)]
                    elif known is not None:
                        positions = [max([*known, *positions])] * len(positions)
                    if positions != known:
                        self.shapes[target.id] = positions
                        self.changed = True
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            if node.value is not None:
                self._bind(node.target, self.expr(node.value))
        elif isinstance(node, ast.Expr):
            level = self.expr(node.value)
            if isinstance(node.value, (ast.Yield, ast.YieldFrom)):
                sinks.append(("yield", level))
        else:
            if isinstance(node, (ast.For, ast.AsyncFor)):
                self._bind_each(node.target, node.iter)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    level = self.expr(item.context_expr)
                    if item.optional_vars is not None:
                        self._bind(item.optional_vars, level)
            elif isinstance(node, (ast.If, ast.While)):
                self.expr(node.test)  # a walrus in a test still binds
            for field in ("body", "orelse", "finalbody"):
                self.statements(getattr(node, field, None) or [], sinks)
            for handler in getattr(node, "handlers", None) or []:
                self.statements(handler.body, sinks)
            for case in getattr(node, "cases", None) or []:
                self.statements(case.body, sinks)

    def run(self, function: ast.AST) -> int:
        """The worst taint any `return`, `raise` or `yield` of the function can carry.

        A generator answers what it yields; its bare `return` ends it and answers nothing."""
        self.reshaped |= _reshaped(function)
        sinks: List[Tuple[str, int]] = []
        for _ in range(12):
            self.changed = False
            sinks = []
            self.statements(function.body, sinks)
            if not self.changed:
                break
        else:
            return VALUE  # it never settled: count it rather than guess
        if any(kind == "yield" for kind, _ in sinks):
            sinks = [(kind, level) for kind, level in sinks if kind != "return"]
        return max((level for _, level in sinks), default=CLEAN)


def _reshaped(function: ast.AST) -> Set[str]:
    """Names that are bound, grown or changed other than by assigning a literal list of tuples."""
    names: Set[str] = set()
    literal = {id(target) for node in ast.walk(function)
               if isinstance(node, ast.Assign) and _shape(node.value) is not None
               for target in node.targets if isinstance(target, ast.Name)}
    for node in ast.walk(function):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and id(node) not in literal:
            names.add(node.id)
        elif isinstance(node, (ast.Subscript, ast.Attribute)) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(_root(node) or "")
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr in MUTATORS | {"pop", "remove", "clear", "sort", "reverse"}):
            names.add(_root(node.func.value) or "")
    return names


def returns_values(handler: ast.AST, functions: Dict[str, ast.AST]) -> bool:
    """Whether anything the handler read can reach what it answers, as far as `_Flow` follows it."""
    return _Flow(functions).run(handler) > CLEAN


def fingerprint(handler: ast.AST, functions: Dict[str, ast.AST]) -> str:
    """A hash of the handler and of every function of its own module it calls.

    Read as `ast.unparse` gives it back, so comments, blank lines and where the code sits in its
    file do not move it, and neither does the Python version (`ast.dump` changed shape in 3.13)."""
    digest = hashlib.sha256(ast.unparse(handler).encode("utf-8"))
    for name in sorted(_called(handler) & set(functions)):
        digest.update(b"\0" + name.encode("utf-8") + b"\0")
        digest.update(ast.unparse(functions[name]).encode("utf-8"))
    return digest.hexdigest()


def _module_sites(path: Path, tree: ast.Module, maskers_by_module: Dict[str, Set[str]]) -> List[Dict[str, Any]]:
    functions = {node.name: node for node in tree.body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not _is_route(node)}
    # A function or class of this module that names the mask masks for its callers.
    maskers = maskers_by_module.get(path.stem, set())
    sites: List[Dict[str, Any]] = []
    for node in ast.walk(tree):
        if not _is_route(node):
            continue
        names = _names(node)
        sources = sorted(names & OBJECT_SOURCES)
        if not sources:
            continue
        masked = (MASK_MODULE in names or bool(names & maskers)
                  or _masked_elsewhere(node, tree, maskers_by_module))
        site = {"module": path.name, "line": node.lineno, "handler": node.name,
                "sources": sources, "masked": masked}
        if not masked:
            site["returns_values"] = returns_values(node, functions)
            site["fingerprint"] = fingerprint(node, functions)
        sites.append(site)
    return sites


def read(app_dir: Optional[Path] = None, allowlist: Optional[Dict[str, Dict[str, str]]] = None) -> Dict[str, Any]:
    root = Path(app_dir) if app_dir else APP
    allowlist = ALLOWLIST if allowlist is None else allowlist
    paths = [path for path in sorted(root.glob("*.py")) if path.name != f"{MASK_MODULE}.py"]
    trees = {path: ast.parse(path.read_text(encoding="utf-8"), filename=str(path)) for path in paths}
    maskers_by_module = {path.stem: _maskers(tree) for path, tree in trees.items()}
    sites: List[Dict[str, Any]] = []
    for path, tree in trees.items():
        sites.extend(_module_sites(path, tree, maskers_by_module))
    problems: List[str] = []
    by_key = {f"{site['module']}:{site['handler']}": site for site in sites}
    for key, entry in sorted(allowlist.items()):
        site = by_key.get(key)
        if site is None:
            problems.append(f"{key} is allowlisted but no longer reads objects; remove the entry")
        elif site["masked"]:
            problems.append(f"{key} is allowlisted but now consults the mask; remove the entry")
        elif not site["returns_values"]:
            problems.append(f"{key} is allowlisted but the flow now clears it; remove the entry")
        elif site["fingerprint"] != entry.get("fingerprint"):
            problems.append(f"{key} changed since it was allowlisted (fingerprint {site['fingerprint'][:16]}, "
                            f"pinned {str(entry.get('fingerprint'))[:16]}); read it again, and pin "
                            f"{site['fingerprint']} only if it still answers no property value")
        else:
            site["allowlisted"] = entry["reason"]
    unmasked = [site for site in sites if not site["masked"]]
    counted = [site for site in unmasked if site["returns_values"] and not site.get("allowlisted")]
    modules: Dict[str, int] = {}
    for site in counted:
        modules[site["module"]] = modules.get(site["module"], 0) + 1
    return {
        "object_readers": len(sites),
        "masked_readers": len(sites) - len(unmasked),
        "unmasked_readers": len(unmasked),
        "value_free_readers": sum(1 for site in unmasked if not site["returns_values"]),
        "allowlisted_readers": sum(1 for site in unmasked if site.get("allowlisted")),
        "value_returning_readers": len(counted),
        "allowlist_problems": problems,
        "modules": dict(sorted(modules.items(), key=lambda item: (-item[1], item[0]))),
        "sites": sites,
    }


def unmasked_handlers(reading: Dict[str, Any]) -> Iterable[str]:
    """Handlers that read objects and never consult the mask, whatever they answer."""
    return (f"{site['module']}:{site['handler']}" for site in reading["sites"] if not site["masked"])


def value_returning_handlers(reading: Dict[str, Any]) -> Iterable[str]:
    """The counted ones: unmasked, something they read can reach their answer, not allowlisted."""
    return (f"{site['module']}:{site['handler']}" for site in reading["sites"]
            if not site["masked"] and site["returns_values"] and not site.get("allowlisted"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--set-baseline", action="store_true")
    args = parser.parse_args()

    reading = read()
    print(f"{reading['object_readers']} route handlers read objects; "
          f"{reading['masked_readers']} consult the property mask, {reading['unmasked_readers']} do not: "
          f"{reading['value_free_readers']} answer no property value, {reading['allowlisted_readers']} "
          f"allowlisted, {reading['value_returning_readers']} can answer one")
    for module, count in list(reading["modules"].items())[:15]:
        print(f"    {count:>4}  {module}")
    if args.verbose:
        for site in reading["sites"]:
            if site["masked"]:
                continue
            verdict = ("allowlisted" if site.get("allowlisted") else
                       "CAN RETURN A VALUE" if site["returns_values"] else "value-free")
            print(f"      {site['module']}:{site['line']}  {site['handler']}  {verdict}  ({', '.join(site['sources'])})")
    for problem in reading["allowlist_problems"]:
        print(f"\nALLOWLIST: {problem}")

    if args.set_baseline:
        if reading["allowlist_problems"]:
            print("\nRefusing to set a baseline while the allowlist is out of date.")
            return 1
        BASELINE.write_text(json.dumps({
            "provenance": {
                "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "stale_after": "recomputed each run",
            },
            "note": ("Ratchet, R16 of GOAL_REPAIR. Route handlers that name an object store or reader, never "
                     "consult property_masking, and can hand back something they read that the audit follows "
                     "into their answer (not a count, an id, whether a row exists, or the caller's own input); "
                     "allowlisted handlers aside. It reads one module at a time and does not follow a value "
                     "that only steers a branch."),
            "unmasked_object_readers_ceiling": reading["value_returning_readers"],
            "object_readers_reference": reading["object_readers"],
            "masked_readers_reference": reading["masked_readers"],
            "unmasked_readers_reference": reading["unmasked_readers"],
            "value_free_readers_reference": reading["value_free_readers"],
            "allowlisted_readers_reference": reading["allowlisted_readers"],
        }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"\nBaseline set: ceiling {reading['value_returning_readers']}.")
        return 0

    if not BASELINE.exists():
        print("\nNo baseline recorded. Run with --set-baseline to start the ratchet.")
        return 1
    if reading["allowlist_problems"]:
        return 1

    ceiling = json.loads(BASELINE.read_text(encoding="utf-8"))["unmasked_object_readers_ceiling"]
    counted = reading["value_returning_readers"]
    if counted > ceiling:
        print(f"\nRATCHET BROKEN: {counted} handlers read objects without the property mask and can hand "
              f"back what they read, above the ceiling of {ceiling}:")
        for handler in value_returning_handlers(reading):
            print(f"    {handler}")
        print("A viewer without view_sensitive can read a masked value through each: mask it, or answer "
              "only ids and counts.")
        return 1
    if counted < ceiling:
        print(f"\nRatchet held, and improved: {ceiling} -> {counted}. Re-run with --set-baseline to lock it in.")
        return 0
    print(f"\nRatchet held: {counted} <= {ceiling}.")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from enforcement_runs import recording  # noqa: E402

    sys.exit(recording("audit_property_masking", main))
