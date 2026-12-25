"""A Python client that runs: one file, standard library only (A6 of PLAN_AIP_ROUND_2026-12-25).

`/osdk/generate-client` used to emit Python whose methods were `...`. This module writes a
single-file client whose methods call the routes the platform already serves, under `/api/v1`:

  POST /object-sets/search          where(...).fetch_page(page_size, page_token)
  GET  /objects/{type}/{id}          get(primary_key)
  POST /object-sets/aggregate        aggregate(op, prop)
  POST /object-sets/search-around    obj.links(link_type)
  POST /actions/execute              client.apply_action_<id>(**params)
  POST /ontology-functions/{id}/run  client.run_function_<id>(**inputs)

It authenticates with a bearer token, which `production_auth._bearer_principal` resolves; a
token scoped `project:<id>:<perm>` reaches that project alone.

Everything taken from the ontology is untrusted text: a type, property, link, action or
function id becomes a Python identifier only through `_identifier`, which keeps ASCII letters,
digits and underscores, and reaches the file as data only through `repr`. So a crafted id can
change a name in the client but never add a statement to it.
"""
from __future__ import annotations

import keyword
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

_PY = {"string": "str", "integer": "int", "number": "float", "double": "float", "long": "int",
       "boolean": "bool", "geometry": "dict", "json": "Any", "array": "list", "struct": "dict",
       "timestamp": "str", "date": "str"}

# Names the generated module defines or imports at top level; a type's class may not take one.
_MODULE_NAMES = {
    "Any", "Dict", "List", "Optional", "Client", "ClientError", "Page", "ObjectSet", "OntologyObject",
    "dataclass", "json", "urllib", "uuid", "API_PREFIX", "DEFAULT_PROJECT_ID", "GENERATED_FROM",
}
# Attributes and methods an object or the client already has; a property, action or
# function may not shadow one.
_OBJECT_MEMBERS = {"links", "to_dict", "object_id", "object_type_id", "properties"}
_CLIENT_MEMBERS = {"base_url", "token", "project_id", "timeout", "request", "object_types", "objects"}
_ACTION_RESERVED = {"self", "idempotency_key", "approval_request_id"}
_FUNCTION_RESERVED = {"self"}


def _identifier(raw: Any, *, reserved: Iterable[str] = (), prefix: str = "x") -> str:
    """A safe Python identifier for an ontology name: ASCII word characters only, never a
    keyword, never empty, never starting with a digit or an underscore, never in `reserved`."""
    text = re.sub(r"[^0-9A-Za-z_]", "_", str(raw)).strip("_")
    text = re.sub(r"_+", "_", text)
    if not text or text[0].isdigit():
        text = f"{prefix}_{text}" if text else prefix
    if keyword.iskeyword(text) or keyword.issoftkeyword(text) or text in set(reserved):
        text = f"{text}_"
    return text


def _pascal(raw: Any) -> str:
    base = _identifier(raw, prefix="T")
    name = "".join(part[:1].upper() + part[1:] for part in base.split("_") if part)
    return name if name and not name[0].isdigit() else f"T{name}"


class _Names:
    """Unique names within one namespace, a counter appended on a clash."""

    def __init__(self, taken: Iterable[str] = ()):
        self.taken: Set[str] = set(taken)

    def claim(self, name: str) -> str:
        candidate, n = name, 2
        while candidate in self.taken or keyword.iskeyword(candidate):
            candidate, n = f"{name}_{n}", n + 1
        self.taken.add(candidate)
        return candidate


def _py_type(definition: Any) -> str:
    base = definition.get("type", "json") if isinstance(definition, dict) else definition
    return _PY.get(str(base), "Any")


def _client_properties(properties: Dict[str, Any]) -> Dict[str, Any]:
    # `__manager` and its kind are the generator's bookkeeping, not fields of an object.
    return {str(name): definition for name, definition in (properties or {}).items()
            if not str(name).startswith("__")}


_RUNTIME = '''
API_PREFIX = "/api/v1"


class ClientError(Exception):
    """A call the platform refused: `status` is the HTTP status, `detail` what it said."""

    def __init__(self, status: int, detail: Any):
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


def _send(method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float):
    """One HTTP exchange; returns (status, body bytes). Replaceable, e.g. to add a proxy."""
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _quote(value: Any) -> str:
    return urllib.parse.quote(str(value), safe="")


class Page(list):
    """One page of objects; `next_page_token` is None on the last page."""

    def __init__(self, items, next_page_token=None, total=None):
        super().__init__(items)
        self.next_page_token = next_page_token
        self.total = total


class OntologyObject:
    """Fields common to every generated object class."""

    _type_id = ""
    _fields: Dict[str, str] = {}

    def _bind(self, client: "Client", row: Dict[str, Any]):
        self._client = client
        self.object_id = row.get("id")
        self.object_type_id = row.get("object_type_id", self._type_id)
        self.properties = dict(row.get("properties") or {})
        return self

    @classmethod
    def _from_row(cls, client: "Client", row: Dict[str, Any]):
        values = row.get("properties") or {}
        instance = cls(**{attr: values.get(name) for attr, name in cls._fields.items()})
        return instance._bind(client, row)

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.properties)

    def links(self, link_type: str) -> List["OntologyObject"]:
        """The objects this one reaches over `link_type` (either end of the link)."""
        known = _LINKS.get((self._type_id, link_type))
        if known is None:
            raise ValueError(f"{self._type_id!r} has no link type {link_type!r} in this client")
        other_type, direction = known
        data = self._client.request("POST", "/object-sets/search-around", {
            "object_ids": [self.object_id], "link_type_id": link_type, "direction": direction,
            "target_object_type_id": other_type, "depth": 1,
        })
        end, far = ("source_object_id", "target_object_id") if direction == "outgoing" else (
            "target_object_id", "source_object_id")
        reached = {edge[far] for edge in data.get("edges") or [] if edge.get(end) == self.object_id}
        return [_wrap(self._client, node) for node in data.get("nodes") or [] if node.get("id") in reached]


def _wrap(client: "Client", row: Dict[str, Any]) -> OntologyObject:
    cls = _TYPES.get(row.get("object_type_id"))
    if cls is None:
        return OntologyObject()._bind(client, row)
    return cls._from_row(client, row)


_AGGREGATE_OPS = {"count", "sum", "avg", "min", "max"}


class ObjectSet:
    """The objects of one type, narrowed by `where`. Nothing is read until a call asks."""

    _type_id = ""

    def __init__(self, client: "Client", filters: Optional[Dict[str, Any]] = None):
        self._client = client
        self._filters = dict(filters or {})

    def where(self, _filters: Optional[Dict[str, Any]] = None, **filters: Any) -> "ObjectSet":
        """Equality per property (`where(status="open")`) or an operator dict
        (`where(score={"gt": 5})`: equals, not_equals, contains, exists, gt, gte, lt, lte,
        in, regex). Pass `_filters` for property names that are not Python identifiers."""
        return type(self)(self._client, {**self._filters, **(_filters or {}), **filters})

    def fetch_page(self, page_size: int = 50, page_token: Optional[str] = None) -> Page:
        data = self._client.request("POST", "/object-sets/search", {
            "object_type_id": self._type_id, "filters": self._filters, "limit": int(page_size),
            "cursor": page_token, "with_total": True, "include_lineage": False,
        })
        return Page([_wrap(self._client, row) for row in data.get("objects") or []],
                    data.get("next_cursor"), data.get("total"))

    def iterate(self, page_size: int = 100):
        """Every object of the set, a page at a time."""
        token = None
        while True:
            page = self.fetch_page(page_size, token)
            yield from page
            token = page.next_page_token
            if not token:
                return

    def get(self, primary_key: str) -> OntologyObject:
        """The object whose id is `primary_key`; ClientError(404) when there is none."""
        row = self._client.request("GET", f"/objects/{_quote(self._type_id)}/{_quote(primary_key)}")
        return _wrap(self._client, row)

    def aggregate(self, op: str, prop: Optional[str] = None):
        """count, sum, avg, min or max over the set; `prop` names the property (count needs none)."""
        op = str(op).lower()
        if op not in _AGGREGATE_OPS:
            raise ValueError(f"op must be one of {sorted(_AGGREGATE_OPS)}")
        if op != "count" and not prop:
            raise ValueError(f"{op} needs a property")
        metrics = [{"operation": op, "field": prop, "alias": "value"}] if prop else []
        data = self._client.request("POST", "/object-sets/aggregate", {
            "object_type_id": self._type_id, "filters": self._filters, "metrics": metrics,
            "max_rollup_age_seconds": 0,
        })
        if not metrics:
            return data.get("total", 0)
        groups = data.get("groups") or []
        return groups[0].get("value") if groups else None


_UNSET = object()


class _ClientBase:
    def __init__(self, base_url: str, token: str, project_id: Optional[str] = None, timeout: float = 30.0):
        self.base_url = str(base_url).rstrip("/")
        self.token = token
        self.project_id = DEFAULT_PROJECT_ID if project_id is None else project_id
        self.timeout = timeout

    def request(self, method: str, path: str, body: Any = None, query: Optional[Dict[str, Any]] = None) -> Any:
        url = self.base_url + API_PREFIX + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        status, raw = _send(method, url, headers, payload, self.timeout)
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            data = raw.decode("utf-8", "replace")
        if status >= 400:
            detail = data.get("detail", data) if isinstance(data, dict) else data
            raise ClientError(status, detail)
        return data

    def object_types(self) -> List[Dict[str, Any]]:
        """The object types the token sees in this client's project."""
        return self.request("GET", "/object-types", query={"project_id": self.project_id})

    def objects(self, object_type_id: str) -> ObjectSet:
        """The object set of any type by id, for a type added after this file was generated."""
        cls = _SETS.get(object_type_id)
        if cls is not None:
            return cls(self)
        generic = type("ObjectSet_", (ObjectSet,), {"_type_id": object_type_id})
        return generic(self)

    def _apply_action(self, action_type_id: str, parameters: Dict[str, Any],
                      idempotency_key: Optional[str], approval_request_id: Optional[str]) -> Dict[str, Any]:
        body = {"action_type_id": action_type_id,
                "parameters": {name: value for name, value in parameters.items() if value is not _UNSET},
                "idempotency_key": idempotency_key or uuid.uuid4().hex}
        if approval_request_id:
            body["approval_request_id"] = approval_request_id
        return self.request("POST", "/actions/execute", body)

    def _run_function(self, function_id: str, inputs: Dict[str, Any]) -> Dict[str, Any]:
        run = self.request("POST", f"/ontology-functions/{_quote(function_id)}/run", {"inputs": inputs})
        return (run or {}).get("output", run)
'''


def _object_type_block(ot_id: str, class_name: str, set_name: str, properties: Dict[str, Any]) -> str:
    names = _Names(_OBJECT_MEMBERS)
    fields: Dict[str, str] = {}
    lines = []
    for prop_name, definition in properties.items():
        attr = names.claim(_identifier(prop_name, reserved=_OBJECT_MEMBERS, prefix="p"))
        fields[attr] = prop_name
        lines.append(f"    {attr}: Optional[{_py_type(definition)}] = None")
    body = "\n".join(lines) or "    pass"
    # Ids reach the file only as repr() literals, never inside a docstring or a comment.
    return (
        f"@dataclass\n"
        f"class {class_name}(OntologyObject):\n"
        f"    _type_id = {ot_id!r}\n"
        f"    _fields = {fields!r}\n"
        f"{body}\n\n\n"
        f"class {set_name}(ObjectSet):\n"
        f"    _type_id = {ot_id!r}\n\n"
        f"    def where(self, _filters=None, **filters) -> {set_name}:\n"
        f"        return super().where(_filters, **filters)\n\n"
        f"    def fetch_page(self, page_size: int = 50, page_token: Optional[str] = None) -> List[{class_name}]:\n"
        f"        return super().fetch_page(page_size, page_token)\n\n"
        f"    def get(self, primary_key: str) -> {class_name}:\n"
        f"        return super().get(primary_key)\n"
    )


def render(*, object_types: Sequence[Any], link_types: Sequence[Any], action_types: Sequence[Any],
           functions: Sequence[Any], project_id: Optional[str]) -> str:
    """The client module's source text."""
    module_names = _Names(_MODULE_NAMES)
    client_names = _Names(_CLIENT_MEMBERS | {"_apply_action", "_run_function"})
    type_blocks: List[str] = []
    registered: List[Tuple[str, str, str]] = []
    client_members: List[str] = []
    included = {str(ot.id) for ot in object_types}

    for ot in object_types:
        ot_id = str(ot.id)
        class_name = module_names.claim(_pascal(ot_id))
        set_name = module_names.claim(f"{class_name}ObjectSet")
        type_blocks.append(_object_type_block(ot_id, class_name, set_name, _client_properties(ot.properties)))
        registered.append((ot_id, class_name, set_name))
        member = client_names.claim(_identifier(ot_id, reserved=_CLIENT_MEMBERS, prefix="t"))
        client_members.append(
            f"    @property\n"
            f"    def {member}(self) -> {set_name}:\n"
            f"        return {set_name}(self)\n")

    links: Dict[Tuple[str, str], Tuple[str, str]] = {}
    for lt in link_types:
        source, target = str(lt.source_object_type_id), str(lt.target_object_type_id)
        if source not in included or target not in included:
            continue
        links[(source, str(lt.id))] = (target, "outgoing")
        links.setdefault((target, str(lt.id)), (source, "incoming"))

    for at in action_types:
        params = _Names(_ACTION_RESERVED)
        mapping = [(params.claim(_identifier(name, reserved=_ACTION_RESERVED, prefix="p")), str(name))
                   for name in (at.parameters or {}).keys()]
        method = client_names.claim(f"apply_action_{_identifier(at.id, prefix='a')}")
        signature = "".join(f", {attr}=_UNSET" for attr, _ in mapping)
        values = ", ".join(f"{name!r}: {attr}" for attr, name in mapping)
        client_members.append(
            f"    def {method}(self, *{signature}, idempotency_key: Optional[str] = None,\n"
            f"            approval_request_id: Optional[str] = None) -> Dict[str, Any]:\n"
            f"        return self._apply_action({str(at.id)!r}, {{{values}}}, idempotency_key, approval_request_id)\n")

    for fn in functions:
        method = client_names.claim(f"run_function_{_identifier(fn.id, prefix='f')}")
        client_members.append(
            f"    def {method}(self, **inputs: Any) -> Dict[str, Any]:\n"
            f"        return self._run_function({str(fn.id)!r}, inputs)\n")

    header = (
        '"""Ontology client generated by POST /osdk/generate-client.\n\n'
        "Standard library only. Usage:\n\n"
        "    client = Client(\"http://localhost:8000\", token=\"tok_...\")\n"
        "    page = client.<object type>.where(status=\"open\").fetch_page(page_size=50)\n"
        "    more = client.<object type>.fetch_page(50, page.next_page_token)\n\n"
        "Each object type is a property of Client, each action an apply_action_<id> method and\n"
        "each ontology function a run_function_<id> method. Regenerate after the ontology changes.\n"
        '"""\n'
        "from __future__ import annotations\n\n"
        "import json\n"
        "import urllib.error\n"
        "import urllib.parse\n"
        "import urllib.request\n"
        "import uuid\n"
        "from dataclasses import dataclass\n"
        "from typing import Any, Dict, List, Optional\n\n"
        f"DEFAULT_PROJECT_ID = {project_id!r}\n"
    )
    registry = (
        "_TYPES = {" + ", ".join(f"{ot_id!r}: {cls}" for ot_id, cls, _ in registered) + "}\n"
        "_SETS = {" + ", ".join(f"{ot_id!r}: {sets}" for ot_id, _, sets in registered) + "}\n"
        f"_LINKS = {links!r}\n"
    )
    client = (
        "class Client(_ClientBase):\n"
        "    \"\"\"Client(base_url, token, project_id=None). A refused call raises ClientError(status, detail).\"\"\"\n\n"
        + "\n".join(client_members)
    )
    return "\n".join([header, _RUNTIME, "\n\n".join(type_blocks), registry, "\n" + client])
