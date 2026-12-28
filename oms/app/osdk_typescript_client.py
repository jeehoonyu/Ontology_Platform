"""A TypeScript client that runs: one self-contained .ts file per project (H2).

`/osdk/generate-client` returns, per object type, a TypeScript *descriptor* (`sdk[].typescript`):
declarations whose object literal is not valid TypeScript and whose actions have no bodies. This
module writes the TypeScript twin of the Python client (`osdk_python_client`, A6): one file with no
imports, whose only dependency is the platform's built-in `fetch` (Node 18+ and browsers), and
whose methods call the routes the platform already serves under `/api/v1`:

  POST /object-sets/search          client.<type>.where(...).fetchPage({pageSize, pageToken})
  GET  /objects/{type}/{id}          client.<type>.get(primaryKey)
  POST /object-sets/aggregate        client.<type>.aggregate(op, property)
  POST /object-sets/search-around    obj.links(linkType)
  POST /actions/execute              client.applyAction_<id>(params, options)
  POST /ontology-functions/{id}/run  client.runFunction_<id>(inputs)

It sends a bearer token, which `production_auth._bearer_principal` resolves; a token scoped
`project:<id>:<perm>` reaches that project alone.

Everything taken from the ontology is untrusted text. A type, action or function id becomes a
TypeScript identifier only through `_identifier`, which keeps ASCII letters, digits and
underscores; every other use of an ontology string (a property or parameter key, an id sent to
the server) is a JSON string literal written by `_literal` with every non-ASCII character escaped,
which is also a valid TypeScript string literal. No ontology text is written into a comment or a
template literal. So a crafted id can change a name in the client but never add code to it.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .osdk_python_client import _client_properties
from .runtime import _schema_required, _schema_type

FILENAME = "ontology_client.ts"

# Runtime schema types (as `runtime._schema_type` reads them) to TypeScript.
_TS = {"string": "string", "integer": "number", "number": "number", "double": "number",
       "float": "number", "long": "number", "boolean": "boolean", "geometry": "GeoJSON",
       "geojson": "GeoJSON", "json": "unknown", "any": "unknown", "array": "unknown[]",
       "struct": "Record<string, unknown>", "object": "Record<string, unknown>",
       "timestamp": "string", "date": "string"}

# Reserved and strict-mode words, and contextual keywords that cannot name a type or that read
# badly as a member; an identifier from the ontology that is one of them gets a trailing `_`.
_RESERVED_WORDS = {
    "break", "case", "catch", "class", "const", "continue", "debugger", "default", "delete", "do",
    "else", "enum", "export", "extends", "false", "finally", "for", "function", "if", "import", "in",
    "instanceof", "new", "null", "return", "super", "switch", "this", "throw", "true", "try",
    "typeof", "var", "void", "while", "with", "implements", "interface", "let", "package",
    "private", "protected", "public", "static", "yield", "await", "async", "as", "any", "boolean",
    "constructor", "declare", "get", "set", "module", "require", "number", "string", "symbol",
    "type", "from", "of", "namespace", "never", "unknown", "object", "bigint", "undefined",
    "readonly", "keyof", "infer", "is", "asserts", "abstract", "override", "satisfies",
    "accessor", "out", "unique", "global", "arguments", "eval", "prototype",
}

# Names the file declares at top level, and global names it uses: a type's interface may not
# take one, or it would shadow the runtime (an exported `Promise` would break every method).
_MODULE_NAMES = {
    "API_PREFIX", "DEFAULT_PROJECT_ID", "GENERATED_FROM", "LINKS", "LINK_TABLE",
    "GeoJSON", "ClientError", "ClientOptions", "FetchLike", "FetchInit", "Page", "AggregateOp",
    "PropertyFilter", "Filters", "ObjectRow", "LinkEnd", "OntologyObject", "ObjectSet",
    "ClientBase", "Client", "ActionResponse", "ActionApplied", "ActionPendingApproval",
    "ActionResult", "ActionOptions", "FunctionResult", "ObjectSetsByType",
    "Promise", "PromiseLike", "Record", "Partial", "Required", "Readonly", "ReadonlyArray",
    "Pick", "Omit", "Exclude", "Extract", "NonNullable", "ReturnType", "Parameters", "Awaited",
    "Error", "TypeError", "RangeError", "Array", "Object", "String", "Number", "Boolean",
    "Date", "JSON", "Math", "Map", "Set", "WeakMap", "Symbol", "Function", "RegExp", "Infinity",
    "NaN", "AbortController", "AbortSignal", "Response", "Request", "RequestInit", "Headers",
    "URL", "URLSearchParams", "AsyncGenerator", "AsyncIterable", "AsyncIterator", "Iterable",
    "Iterator", "Uint8Array",
    # The runtime's type parameters, kept free so no reader confuses the two.
    "P", "L", "T", "K", "V", "R",
}
# Members ClientBase already has; a type, action or function may not take one.
_CLIENT_MEMBERS = {"baseUrl", "token", "projectId", "timeoutMs", "request", "objectTypes",
                   "objects", "constructor", "_applyAction", "_runFunction", "toString"}


def _identifier(raw: Any, *, reserved: Iterable[str] = (), prefix: str = "x") -> str:
    """A safe TypeScript identifier for an ontology name: ASCII word characters only, never a
    reserved word, never empty, never starting with a digit or an underscore, never in
    `reserved`. The same rules as the Python client's, with TypeScript's reserved words."""
    text = re.sub(r"[^0-9A-Za-z_]", "_", str(raw)).strip("_")
    text = re.sub(r"_+", "_", text)
    if not text or text[0].isdigit():
        text = f"{prefix}_{text}" if text else prefix
    if text in _RESERVED_WORDS or text in set(reserved):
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
        while candidate in self.taken or candidate in _RESERVED_WORDS:
            candidate, n = f"{name}_{n}", n + 1
        self.taken.add(candidate)
        return candidate


def _literal(value: Any) -> str:
    """A JSON value as TypeScript source: ASCII only, so U+2028 and the like are escaped too."""
    return json.dumps(value, ensure_ascii=True)


def _ts_type(definition: Any) -> str:
    declared = _schema_type(definition)
    return _TS.get(str(declared).lower(), "unknown") if declared else "unknown"


def _interface(name: str, body: str) -> str:
    return f"export interface {name} {{\n{body}\n}}\n" if body else f"export interface {name} {{}}\n"


def _shape(name: str, body: str) -> str:
    # A type alias, not an interface: an object type alias is assignable to
    # Record<string, unknown>, so a typed object is also a plain OntologyObject.
    return f"export type {name} = {{\n{body}\n}};\n" if body else f"export type {name} = {{}};\n"


def _interface_body(fields: Sequence[Tuple[str, Any, bool]], *, nullable_optional: bool) -> str:
    lines = []
    for name, definition, required in fields:
        ts = _ts_type(definition)
        if required:
            lines.append(f"  {_literal(name)}: {ts};")
        else:
            lines.append(f"  {_literal(name)}?: {ts}{' | null' if nullable_optional else ''};")
    return "\n".join(lines)


def _action_parameters(parameters: Any) -> List[Tuple[str, Any, bool]]:
    # As `runtime.validate_action_parameters` reads them: a bare type string is required.
    return [(str(name), definition, _schema_required(definition) or not isinstance(definition, dict))
            for name, definition in (parameters or {}).items()] if isinstance(parameters, dict) else []


def _function_inputs(schema: Any) -> Optional[List[Tuple[str, Any, bool]]]:
    """Declared inputs, from a JSON-Schema object (`properties` + `required`) or a flat map of
    name to spec; None when the function declares none, so the method takes any record."""
    if not isinstance(schema, dict) or not schema:
        return None
    if isinstance(schema.get("properties"), dict):
        required = schema.get("required")
        required = {str(n) for n in required} if isinstance(required, list) else set()
        return [(str(name), spec, str(name) in required) for name, spec in schema["properties"].items()]
    if any(not isinstance(spec, (dict, str)) for spec in schema.values()) or "type" in schema:
        return None
    return [(str(name), spec, _schema_required(spec)) for name, spec in schema.items()]


_RUNTIME = r'''
export const API_PREFIX = "/api/v1";

/** A GeoJSON geometry, as the platform stores it. */
export type GeoJSON = { type: string; coordinates?: unknown; [key: string]: unknown };

/** A call the platform refused: `status` is the HTTP status, `detail` what it said. */
export class ClientError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, detail: unknown) {
    super(`${status}: ${typeof detail === "string" ? detail : JSON.stringify(detail)}`);
    this.name = "ClientError";
    this.status = status;
    this.detail = detail;
  }
}

/** The part of `fetch` the client uses; the platform's built-in `fetch` is one. */
export interface FetchInit {
  method: string;
  headers: Record<string, string>;
  body?: string;
  signal?: AbortSignal;
}
export type FetchLike = (url: string, init: FetchInit) => Promise<{ status: number; text(): Promise<string> }>;

export interface ClientOptions {
  /** The project the client is for; defaults to the one it was generated for. */
  projectId?: string | null;
  /** Abort a call after this many milliseconds; 0 waits forever. Default 30000. */
  timeoutMs?: number;
  /** A replacement for the built-in `fetch`, e.g. to add a proxy or a test double. */
  fetch?: FetchLike;
}

/** One page of objects; `nextPageToken` is null on the last page. */
export interface Page<T> {
  data: T[];
  nextPageToken: string | null;
  total: number | null;
}

export type AggregateOp = "count" | "sum" | "avg" | "min" | "max";

/** An operator filter on one property; several operators on one property all apply. */
export interface PropertyFilter<V> {
  equals?: V | null;
  not_equals?: V | null;
  contains?: unknown;
  exists?: boolean;
  gt?: number | string;
  gte?: number | string;
  lt?: number | string;
  lte?: number | string;
  in?: V[];
  regex?: string;
}

/** Equality per property (`{status: "open"}`) or an operator filter (`{score: {gt: 5}}`). */
export type Filters<P> = { [K in keyof P]?: P[K] | PropertyFilter<NonNullable<P[K]>> };

interface ObjectRow {
  id: string;
  object_type_id?: string;
  project_id?: string | null;
  properties?: Record<string, unknown> | null;
}

type LinkEnd = [string, "outgoing" | "incoming"];

const AGGREGATE_OPS: AggregateOp[] = ["count", "sum", "avg", "min", "max"];

function quote(value: string): string {
  return encodeURIComponent(String(value));
}

/** One object: its id, type, project and typed properties. */
export class OntologyObject<P = Record<string, unknown>, L = {}> {
  readonly objectId: string;
  readonly objectTypeId: string;
  readonly projectId: string | null;
  readonly properties: P;
  readonly #client: ClientBase;

  constructor(client: ClientBase, row: ObjectRow, objectTypeId = "") {
    this.#client = client;
    this.objectId = row.id;
    this.objectTypeId = row.object_type_id ?? objectTypeId;
    this.projectId = row.project_id ?? null;
    this.properties = { ...(row.properties ?? {}) } as P;
  }

  toJSON(): { id: string; object_type_id: string; project_id: string | null; properties: P } {
    return { id: this.objectId, object_type_id: this.objectTypeId, project_id: this.projectId,
             properties: this.properties };
  }

  /** The objects this one reaches over `linkType` (either end of the link). */
  async links<K extends keyof L & string>(linkType: K): Promise<Array<L[K]>> {
    const known = LINKS.get(this.objectTypeId)?.get(linkType);
    if (!known) {
      throw new Error(`${JSON.stringify(this.objectTypeId)} has no link type ${JSON.stringify(linkType)} in this client`);
    }
    const [otherType, direction] = known;
    const data = await this.#client.request<{ nodes?: ObjectRow[]; edges?: Array<Record<string, unknown>> }>(
      "POST", "/object-sets/search-around", {
        object_ids: [this.objectId], link_type_id: linkType, direction,
        target_object_type_id: otherType, depth: 1,
      });
    const [end, far] = direction === "outgoing"
      ? ["source_object_id", "target_object_id"] : ["target_object_id", "source_object_id"];
    const reached = new Set((data.edges ?? []).filter((edge) => edge[end] === this.objectId).map((edge) => edge[far]));
    const found = (data.nodes ?? []).filter((node) => reached.has(node.id))
      .map((node) => new OntologyObject(this.#client, node));
    return found as unknown as Array<L[K]>;
  }
}

/** The objects of one type, narrowed by `where`. Nothing is read until a call asks. */
export class ObjectSet<T = OntologyObject, P = Record<string, unknown>> {
  readonly objectTypeId: string;
  readonly #client: ClientBase;
  readonly #filters: Record<string, unknown>;

  constructor(client: ClientBase, objectTypeId: string, filters: Record<string, unknown> = {}) {
    this.#client = client;
    this.objectTypeId = objectTypeId;
    this.#filters = { ...filters };
  }

  /** The filters so far, as the server receives them. */
  get filters(): Record<string, unknown> {
    return { ...this.#filters };
  }

  /** A narrower set: each call adds to (and per property replaces) the filters so far.
   * Operators: equals, not_equals, contains, exists, gt, gte, lt, lte, in, regex. */
  where(filters: Filters<P>): ObjectSet<T, P> {
    return new ObjectSet<T, P>(this.#client, this.objectTypeId,
                               { ...this.#filters, ...(filters as Record<string, unknown>) });
  }

  async fetchPage(options: { pageSize?: number; pageToken?: string | null } = {}): Promise<Page<T>> {
    const data = await this.#client.request<{ objects?: ObjectRow[]; next_cursor?: string | null; total?: number | null }>(
      "POST", "/object-sets/search", {
        object_type_id: this.objectTypeId, filters: this.#filters,
        limit: Math.trunc(options.pageSize ?? 50), cursor: options.pageToken ?? null,
        with_total: true, include_lineage: false,
      });
    return {
      data: (data.objects ?? []).map((row) => this.#wrap(row)),
      nextPageToken: data.next_cursor ?? null,
      total: data.total ?? null,
    };
  }

  /** Every object of the set, a page at a time. */
  async *iterate(pageSize = 100): AsyncGenerator<T, void, undefined> {
    let pageToken: string | null = null;
    do {
      const page: Page<T> = await this.fetchPage({ pageSize, pageToken });
      yield* page.data;
      pageToken = page.nextPageToken;
    } while (pageToken);
  }

  /** The object whose id is `primaryKey`; ClientError(404) when there is none. */
  async get(primaryKey: string): Promise<T> {
    const row = await this.#client.request<ObjectRow>(
      "GET", `/objects/${quote(this.objectTypeId)}/${quote(primaryKey)}`);
    return this.#wrap(row);
  }

  /** count, sum, avg, min or max over the set; `property` names the property (count needs none). */
  aggregate(op: "count"): Promise<number>;
  aggregate(op: AggregateOp, property: keyof P & string): Promise<number | null>;
  async aggregate(op: AggregateOp, property?: string): Promise<number | null> {
    const name = String(op).toLowerCase() as AggregateOp;
    if (!AGGREGATE_OPS.includes(name)) {
      throw new Error(`op must be one of ${AGGREGATE_OPS.join(", ")}`);
    }
    if (name !== "count" && !property) {
      throw new Error(`${name} needs a property`);
    }
    const metrics = property ? [{ operation: name, field: property, alias: "value" }] : [];
    const data = await this.#client.request<{ total?: number; groups?: Array<Record<string, unknown>> }>(
      "POST", "/object-sets/aggregate", {
        object_type_id: this.objectTypeId, filters: this.#filters, metrics, max_rollup_age_seconds: 0,
      });
    if (!metrics.length) {
      return data.total ?? 0;
    }
    const first = (data.groups ?? [])[0];
    const value = first ? first["value"] : null;
    return typeof value === "number" ? value : null;
  }

  #wrap(row: ObjectRow): T {
    return new OntologyObject(this.#client, row, this.objectTypeId) as unknown as T;
  }
}

export interface ActionResponse {
  status: string;
  message: string;
  outbox_event_id?: string | null;
  outbox_status?: string | null;
  approval_request_id?: string | null;
  mutated_object_ids: string[];
}
/** The action ran (or had run under the same idempotency key: SUCCESS_CACHED). */
export interface ActionApplied extends ActionResponse {
  requiresApproval: false;
}
/** The action needs a person's approval first; nothing changed. Run it again with
 * `{approvalRequestId}` once the approval request is approved. */
export interface ActionPendingApproval extends ActionResponse {
  requiresApproval: true;
  status: "REQUIRES_APPROVAL";
  approval_request_id: string;
}
export type ActionResult = ActionApplied | ActionPendingApproval;

export interface ActionOptions {
  /** Sent as the idempotency key; a random one when left out. */
  idempotencyKey?: string;
  /** An approved approval request, for an action that requires approval. */
  approvalRequestId?: string;
}

/** What an ontology function returned: `output`, or `rows` for a query. */
export interface FunctionResult {
  output?: unknown;
  rows?: Array<Record<string, unknown>>;
  rows_considered?: number;
  values_found?: number;
  error?: string;
  [key: string]: unknown;
}

function randomKey(): string {
  const webCrypto = (globalThis as unknown as { crypto?: { randomUUID?: () => string } }).crypto;
  if (webCrypto && typeof webCrypto.randomUUID === "function") {
    return webCrypto.randomUUID().replace(/-/g, "");
  }
  let key = Date.now().toString(16);
  while (key.length < 32) {
    key += Math.floor(Math.random() * 16).toString(16);
  }
  return key;
}

export class ClientBase {
  readonly baseUrl: string;
  readonly token: string;
  readonly projectId: string | null;
  readonly timeoutMs: number;
  readonly #fetch: FetchLike | undefined;

  constructor(baseUrl: string, token: string, options: ClientOptions = {}) {
    this.baseUrl = String(baseUrl).replace(/\/+$/, "");
    this.token = token;
    this.projectId = options.projectId === undefined ? DEFAULT_PROJECT_ID : options.projectId;
    this.timeoutMs = options.timeoutMs ?? 30000;
    this.#fetch = options.fetch;
  }

  /** One call to the platform; throws ClientError for any status of 400 or more. */
  async request<R = unknown>(method: string, path: string, body?: unknown,
                             query?: Record<string, string | number | boolean | null | undefined>): Promise<R> {
    let url = this.baseUrl + API_PREFIX + path;
    if (query) {
      const pairs = Object.entries(query).filter(([, value]) => value !== null && value !== undefined)
        .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`);
      if (pairs.length) {
        url += "?" + pairs.join("&");
      }
    }
    const headers: Record<string, string> = { Accept: "application/json" };
    if (this.token) {
      headers["Authorization"] = `Bearer ${this.token}`;
    }
    const init: FetchInit = { method, headers };
    if (body !== undefined) {
      init.body = JSON.stringify(body);
      headers["Content-Type"] = "application/json";
    }
    const fetcher = this.#fetch ?? (globalThis as unknown as { fetch?: FetchLike }).fetch;
    if (typeof fetcher !== "function") {
      throw new Error("No fetch: use Node 18 or later, a browser, or pass options.fetch");
    }
    const controller = this.timeoutMs > 0 && typeof AbortController === "function" ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), this.timeoutMs) : null;
    if (controller) {
      init.signal = controller.signal;
    }
    let status: number;
    let raw: string;
    try {
      const response = await fetcher.call(globalThis, url, init);
      status = response.status;
      raw = await response.text();
    } finally {
      if (timer !== null) {
        clearTimeout(timer);
      }
    }
    let data: unknown = null;
    if (raw) {
      try {
        data = JSON.parse(raw);
      } catch {
        data = raw;
      }
    }
    if (status >= 400) {
      const detail = data !== null && typeof data === "object" && !Array.isArray(data) && "detail" in data
        ? (data as { detail: unknown }).detail : data;
      throw new ClientError(status, detail);
    }
    return data as R;
  }

  /** The object types the token sees in this client's project. */
  objectTypes(): Promise<Array<Record<string, unknown>>> {
    return this.request("GET", "/object-types", undefined, { project_id: this.projectId });
  }

  /** The object set of any type by id, for a type added after this file was generated. */
  objects(objectTypeId: string): ObjectSet {
    return new ObjectSet(this, objectTypeId);
  }

  protected async _applyAction(actionTypeId: string, parameters: object,
                               options: ActionOptions = {}): Promise<ActionResult> {
    const body: Record<string, unknown> = {
      action_type_id: actionTypeId,
      parameters: Object.fromEntries(Object.entries(parameters).filter(([, value]) => value !== undefined)),
      idempotency_key: options.idempotencyKey ?? randomKey(),
    };
    if (options.approvalRequestId) {
      body["approval_request_id"] = options.approvalRequestId;
    }
    const result = await this.request<ActionResponse>("POST", "/actions/execute", body);
    if (result.status === "REQUIRES_APPROVAL") {
      return { ...result, status: "REQUIRES_APPROVAL", requiresApproval: true,
               approval_request_id: String(result.approval_request_id ?? "") };
    }
    return { ...result, requiresApproval: false };
  }

  protected async _runFunction(functionId: string, inputs: object): Promise<FunctionResult> {
    const run = await this.request<{ output?: FunctionResult } | null>(
      "POST", `/ontology-functions/${quote(functionId)}/run`, { inputs });
    if (run && typeof run === "object" && "output" in run) {
      return (run.output ?? {}) as FunctionResult;
    }
    return (run ?? {}) as FunctionResult;
  }
}
'''


def render(*, object_types: Sequence[Any], link_types: Sequence[Any], action_types: Sequence[Any],
           functions: Sequence[Any], project_id: Optional[str]) -> str:
    """The client's source text: one .ts file, no imports."""
    module_names = _Names(_MODULE_NAMES)
    client_names = _Names(_CLIENT_MEMBERS)
    included = {str(ot.id) for ot in object_types}

    # Each link type, read from both ends, as the Python client keeps it.
    links: Dict[Tuple[str, str], Tuple[str, str]] = {}
    for lt in link_types:
        source, target = str(lt.source_object_type_id), str(lt.target_object_type_id)
        if source not in included or target not in included:
            continue
        links[(source, str(lt.id))] = (target, "outgoing")
        links.setdefault((target, str(lt.id)), (source, "incoming"))

    names: Dict[str, Tuple[str, str, str, str]] = {}
    for ot in object_types:
        pascal = module_names.claim(_pascal(ot.id))
        names[str(ot.id)] = (pascal, module_names.claim(f"{pascal}Properties"),
                             module_names.claim(f"{pascal}Links"), module_names.claim(f"{pascal}ObjectSet"))

    blocks: List[str] = []
    members: List[str] = []
    by_type: List[str] = []
    for ot in object_types:
        ot_id = str(ot.id)
        obj, props, link_iface, set_name = names[ot_id]
        properties = _client_properties(ot.properties)
        fields = [(name, definition, _schema_required(definition)) for name, definition in properties.items()]
        link_lines = "\n".join(f"  {_literal(link_id)}: {names[other][0]};"
                               for (owner, link_id), (other, _) in links.items() if owner == ot_id)
        blocks.append(
            _shape(props, _interface_body(fields, nullable_optional=True)) + "\n"
            + _interface(link_iface, link_lines) + "\n"
            f"export type {obj} = OntologyObject<{props}, {link_iface}>;\n"
            f"export type {set_name} = ObjectSet<{obj}, {props}>;\n")
        member = client_names.claim(_identifier(ot_id, reserved=_CLIENT_MEMBERS, prefix="t"))
        members.append(
            f"  get {member}(): {set_name} {{\n"
            f"    return new ObjectSet<{obj}, {props}>(this, {_literal(ot_id)});\n"
            f"  }}\n")
        by_type.append(f"  {_literal(ot_id)}: {set_name};")

    for at in action_types:
        fields = _action_parameters(at.parameters)
        params = module_names.claim(f"{_pascal(at.id)}Params")
        blocks.append(_shape(params, _interface_body(fields, nullable_optional=False)))
        method = client_names.claim(f"applyAction_{_identifier(at.id, prefix='a')}")
        optional = not any(required for _, _, required in fields)
        argument = f"params: {params} = {{}}" if optional else f"params: {params}"
        members.append(
            f"  {method}({argument}, options: ActionOptions = {{}}): Promise<ActionResult> {{\n"
            f"    return this._applyAction({_literal(str(at.id))}, params, options);\n"
            f"  }}\n")

    for fn in functions:
        declared = _function_inputs(getattr(fn, "input_schema", None))
        method = client_names.claim(f"runFunction_{_identifier(fn.id, prefix='f')}")
        if declared is None:
            input_type = "Record<string, unknown>"
        else:
            input_type = module_names.claim(f"{_pascal(fn.id)}Inputs")
            blocks.append(_shape(input_type, _interface_body(declared, nullable_optional=False)))
        optional = declared is None or not any(required for _, _, required in declared)
        argument = f"inputs: {input_type} = {{}}" if optional else f"inputs: {input_type}"
        members.append(
            f"  {method}({argument}): Promise<FunctionResult> {{\n"
            f"    return this._runFunction({_literal(str(fn.id))}, inputs);\n"
            f"  }}\n")

    link_table = {}
    for (owner, link_id), end in links.items():
        link_table.setdefault(owner, []).append([link_id, list(end)])
    header = (
        "// Ontology client generated by POST /osdk/generate-client (language typescript).\n"
        "//\n"
        "// One file, no imports: it needs only the built-in fetch (Node 18+ or a browser). Usage:\n"
        "//\n"
        "//   const client = new Client(\"http://localhost:8000\", token);\n"
        "//   const page = await client.<object type>.where({ status: \"open\" }).fetchPage({ pageSize: 50 });\n"
        "//   const more = await client.<object type>.fetchPage({ pageSize: 50, pageToken: page.nextPageToken });\n"
        "//\n"
        "// Each object type is a property of Client, each action an applyAction_<id> method and each\n"
        "// ontology function a runFunction_<id> method. A refused call throws ClientError(status, detail).\n"
        "// Regenerate after the ontology changes.\n\n"
        "/* eslint-disable */\n\n"
        f"export const DEFAULT_PROJECT_ID: string | null = {_literal(project_id)};\n"
    )
    registry = (
        "const LINK_TABLE: Array<[string, Array<[string, LinkEnd]>]> = "
        f"{_literal([[owner, ends] for owner, ends in link_table.items()])};\n"
        "const LINKS: Map<string, Map<string, LinkEnd>> = new Map(\n"
        "  LINK_TABLE.map(([owner, ends]): [string, Map<string, LinkEnd>] => [owner, new Map(ends)]));\n\n"
        "/** Each generated object type's id and its typed object set, for `client.objects(id)`. */\n"
        "export interface ObjectSetsByType {\n" + "\n".join(by_type) + "\n}\n"
    )
    client = (
        "/** new Client(baseUrl, token, {projectId, timeoutMs, fetch}). */\n"
        "export class Client extends ClientBase {\n"
        "  override objects<K extends keyof ObjectSetsByType & string>(objectTypeId: K): ObjectSetsByType[K];\n"
        "  override objects(objectTypeId: string): ObjectSet;\n"
        "  override objects(objectTypeId: string): ObjectSet<any, any> {\n"
        "    return super.objects(objectTypeId);\n"
        "  }\n\n"
        + "\n".join(members) + "}\n"
    )
    return "\n".join([header, _RUNTIME.strip("\n") + "\n", "\n".join(blocks), registry, client])
