"""An MCP server: `POST /mcp`, Model Context Protocol over streamable HTTP (A2 of PLAN_AIP_ROUND_2026-12-25).

JSON-RPC 2.0, one message per POST, answered with `application/json` (the streamable HTTP
transport allows a JSON response in place of an event stream). Methods:

  initialize                 protocolVersion "2025-06-18", capabilities.tools, serverInfo
  notifications/initialized  and any other notification: 202 with no body
  ping                       {}
  tools/list                 the seven ontology tools of `ontology_tools`
  tools/call                 runs one, as the caller: `structuredContent` and a JSON text block;
                             a tool's own refusal is a result with `isError: true`

A batch (a JSON array) is refused with -32600. `GET /mcp` answers 405: this server opens no
event stream.

Auth is the platform's: a bearer token (a project token `project:<id>:<perm>` under
AUTH_MODE=oidc) or the local principal in AUTH_MODE=local. The route needs `view`; every tool
reads only the projects the caller views, with the caller's property mask, and `propose_action`
needs `edit` in the action's project and only stages an approval request. `?project_id=` confines
a session to one project.

Against DNS rebinding from a browser (a page on evil.example whose name is re-pointed at this
server sends `Host: evil.example` and `Origin: http://evil.example`, so comparing the two proves
nothing): an `Origin` header, when sent, must be a loopback origin (localhost, 127.0.0.1, [::1],
any port) or be listed in `MCP_ALLOWED_ORIGINS` (comma separated, scheme://host[:port]); and the
`Host` header must name a loopback host, the host of `PUBLIC_BASE_URL`, or a host listed in
`MCP_ALLOWED_HOSTS` (comma separated, host names). A request without `Origin` (a non-browser
client) is checked on `Host` alone, as the MCP transport permits.

The REST tool surface in `mcp_tools.py` (`/mcp/tools`, `/mcp/tools/{name}/call`) is unchanged.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from . import ontology_tools, property_masking, semantic_scope

logger = logging.getLogger(__name__)
from .database import get_db
from .production_auth import Principal, require_permission

router = APIRouter(tags=["mcp_server"])

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26")
SERVER_INFO = {"name": "ontology-platform", "title": "Ontology Platform", "version": "1.0.0"}
INSTRUCTIONS = (
    "Tools over this platform's ontology, run with your own permissions. search_objects without an "
    "object_type_id lists the object and action types you can use. propose_action creates an approval "
    "request that a person decides; nothing is changed until then."
)
MAX_BODY_BYTES = 1_000_000

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


def _error(request_id: Any, code: int, message: str, data: Any = None, status: int = 200) -> JSONResponse:
    error: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "error": error}, status_code=status)


def _result(request_id: Any, result: Dict[str, Any]) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result})


LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _hostname(netloc: str) -> Optional[str]:
    """The host name of `host[:port]`, lower case, brackets removed; None if it does not parse."""
    try:
        return urlsplit(f"//{netloc.strip()}").hostname
    except ValueError:
        return None


def _env_list(name: str) -> set:
    return {value.strip() for value in os.getenv(name, "").split(",") if value.strip()}


def _host_allowed(request: Request) -> bool:
    host = _hostname(request.headers.get("host", ""))
    if not host:
        return False
    if host in LOOPBACK_HOSTS:
        return True
    allowed = {h.lower() for h in _env_list("MCP_ALLOWED_HOSTS")}
    public_base = os.getenv("PUBLIC_BASE_URL", "").strip()
    if public_base:
        try:
            public_host = urlsplit(public_base).hostname
        except ValueError:
            public_host = None
        if public_host:
            allowed.add(public_host)
    return host in allowed


def _origin_allowed(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True
    origin = origin.strip().rstrip("/")
    if origin in {value.rstrip("/") for value in _env_list("MCP_ALLOWED_ORIGINS")}:
        return True
    try:
        parsed = urlsplit(origin)
        host = parsed.hostname
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and host in LOOPBACK_HOSTS


def _valid_id(value: Any) -> bool:
    return isinstance(value, (str, int)) and not isinstance(value, bool)


@router.get("/mcp")
def mcp_stream_not_offered(principal: Principal = Depends(require_permission("view"))):
    """This server answers each POST with JSON and offers no server-to-client stream."""
    return Response(status_code=405, headers={"Allow": "POST"})


@router.post("/mcp")
async def mcp_endpoint(request: Request, project_id: Optional[str] = None,
                       principal: Principal = Depends(require_permission("view")),
                       db: Session = Depends(get_db)):
    if not _host_allowed(request):
        return _error(None, INVALID_REQUEST, "Host not allowed", status=403)
    if not _origin_allowed(request):
        return _error(None, INVALID_REQUEST, "Origin not allowed", status=403)
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        return _error(None, INVALID_REQUEST, "Request body too large", status=413)
    try:
        message = json.loads(raw.decode("utf-8") or "null")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(None, PARSE_ERROR, "Parse error", status=400)
    if isinstance(message, list):
        return _error(None, INVALID_REQUEST, "Batch requests are not supported", status=400)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(message.get("id") if isinstance(message, dict) and _valid_id(message.get("id")) else None,
                      INVALID_REQUEST, "Invalid Request", status=400)
    method = message.get("method")
    if "method" not in message:
        # A response or an error the client sends back: accepted, nothing to answer.
        return Response(status_code=202)
    if not isinstance(method, str):
        return _error(None, INVALID_REQUEST, "Invalid Request", status=400)
    if "id" not in message:
        # A notification (notifications/initialized, notifications/cancelled, ...).
        return Response(status_code=202)
    request_id = message.get("id")
    if not _valid_id(request_id):
        return _error(None, INVALID_REQUEST, "Invalid Request: id must be a string or a number", status=400)
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _error(request_id, INVALID_PARAMS, "params must be an object")

    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_VERSIONS else PROTOCOL_VERSION
        return _result(request_id, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                                    "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS})
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        return _result(request_id, {"tools": ontology_tools.mcp_tools()})
    if method == "tools/call":
        return await run_in_threadpool(_call_tool, request_id, params, project_id, principal, db)
    return _error(request_id, METHOD_NOT_FOUND, f"Method not found: {method}")


def _call_tool(request_id: Any, params: Dict[str, Any], project_id: Optional[str], principal: Principal,
               db: Session) -> JSONResponse:
    name = params.get("name")
    arguments = params.get("arguments") or {}
    if not isinstance(name, str) or name not in ontology_tools.TOOL_NAMES:
        return _error(request_id, INVALID_PARAMS, f"Unknown tool: {name}")
    if not isinstance(arguments, dict):
        return _error(request_id, INVALID_PARAMS, "arguments must be an object")
    try:
        projects = semantic_scope.visible_projects(db, principal, project_id, "view")
    except HTTPException:
        return _error(request_id, INVALID_PARAMS, f"Project '{project_id}' is not readable with this token")
    ctx = ontology_tools.ToolContext(
        db=db, principal=principal, projects=projects, origin="mcp client",
        mask=property_masking.for_principal(db, principal, project_ids=sorted(projects) if projects is not None else None),
    )
    try:
        outcome = ontology_tools.execute(ctx, name, arguments)
        if outcome["is_error"]:
            db.rollback()
        else:
            db.commit()
    except Exception:  # a database error, say: a JSON-RPC error with the request's id, never a bare 500
        db.rollback()
        logger.exception("MCP tool %s failed", name)
        return _error(request_id, INTERNAL_ERROR, f"Internal error while running tool {name}; nothing was changed")
    result = outcome["result"]
    return _result(request_id, {
        "content": [{"type": "text", "text": json.dumps(result, default=str, sort_keys=True)}],
        "structuredContent": {**result, "citations": outcome["citations"]} if not outcome["is_error"] else result,
        "isError": outcome["is_error"],
    })
