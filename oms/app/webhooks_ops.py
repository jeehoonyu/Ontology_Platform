"""
Foundry WEBHOOKS (outbound writeback / side-effect) + inbound LISTENERS.

Docs (data-connection/{webhooks-overview,webhooks-setup,webhooks-reference,
listeners-overview,listeners-event-processing}, action-types/{webhooks,set-up-webhook},
administration/configure-outbound-applications).

Two transports
--------------
Mock (the default, `live` false): no HTTP call is made. A webhook stores a
`request_config` and a `mock_response` (the deterministic stand-in for the external
system). "Invoking" builds the request (parameter substitution) and returns the
mock_response unless `mock_response.fail` is true. Unchanged by A3.

Live (`live` true, A3 of docs/PLAN_AIP_ROUND_2026-12-25.md): the webhook is POSTed at
`url` with a JSON envelope {id, event, project_id, webhook_id, created_at, data} and the
headers X-Ontology-Event, X-Ontology-Delivery (stable across retries),
X-Ontology-Timestamp and X-Ontology-Signature = "sha256=" + hex HMAC-SHA256 of
"<timestamp>.<body>". The key is the value of the environment variable named by
`secret_ref` (WEBHOOK_SECRET_<PROJECT>_<NAME>, where <PROJECT> is the webhook's project id
upper-cased with `_` for every character that is not a letter or a digit; checked when stored
and before every send, see `secret_refs`); only the name is stored or returned.
  - writeback invoke: one synchronous signed POST; a non-2xx is the blocking 422 as before,
    and output_parameters are read from the receiver's JSON answer.
  - side-effect invoke, action side effects ({"type": "webhook", "webhook_id": ...}),
    event subscriptions with target {"type": "webhook", "webhook_id": ...}, and ping:
    a `wh_deliveries` row committed with the change it reports, tried once inline
    (WEBHOOK_INLINE_DELIVERY, WEBHOOK_INLINE_TIMEOUT_SECONDS a try, WEBHOOK_INLINE_BUDGET_SECONDS
    for all of a request's tries; what the budget leaves stays queued), then by `deliver_due`
    (worker job `webhook.deliver`, POST /connections/webhooks/workers/run-next) with
    backoff WEBHOOK_RETRY_BASE_SECONDS * 2^(n-1) (30 s, capped at 1 h) up to
    WEBHOOK_MAX_ATTEMPTS (5), then dead_letter; redeliver puts it back.
  - where: http(s) without credentials; in production https only and the host on
    WEBHOOK_ALLOWED_HOSTS (empty = none); only globally routable addresses unless
    WEBHOOK_ALLOW_PRIVATE_NETWORKS -- the model gateway's rules (`outbound_guard`). Checked
    when made live and before every attempt, and each attempt connects only to an address
    checked as it connects; redirects are not followed. Through a forward proxy the proxy
    resolves the name (a known limit, see `outbound_guard`).
  - a side-effect invoke takes at most MAX_PARAMETER_SETS (100) parameter sets.
  - a reader without `view_sensitive` reads a delivery's payload masked (`_reader_deliveries`).
  - an attempt is over within WEBHOOK_TIMEOUT_SECONDS in all and reads at most
    WEBHOOK_MAX_RESPONSE_BYTES (256 KB) of the answer; the claim's lease is that plus 30 s, and
    the outcome is written only if the claim still holds, so a delivery is not sent twice by
    two workers' overlapping attempts.

Tables (all prefixed Wh / wh_ to avoid collisions on the shared Base):
    wh_webhooks         - outbound webhook configs (writeback | side_effect)
    wh_executions       - invocation log (success | failed), idempotency, outputs
    wh_deliveries       - live deliveries: status, attempts, backoff, attempt log, dead letters
    wh_credentials      - per-source api_key/oauth2 credentials
    wh_outbound_apps    - registered OAuth2 outbound applications
    wh_listeners        - inbound listeners (hmac | bearer | api_key | none)
    wh_listener_events  - inbound event log (persisted | validation_error | auth_error)
"""

from .database import Base, get_db
from . import models, models_action, outbound_guard, production_auth, secret_refs, semantic_scope
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import String, Integer, JSON, Boolean, Float, ForeignKey, inspect, or_, false, event
from sqlalchemy.orm import Mapped, mapped_column, Session
from pydantic import BaseModel, ConfigDict, Field
from typing import Optional, List, Any, Dict
import time, uuid, hashlib, hmac, json, os, re, sys, socket, ipaddress, fnmatch, logging
import urllib.parse


router = APIRouter(tags=["webhooks"])


# ---------------------------------------------------------------------------
# SQLAlchemy models
# ---------------------------------------------------------------------------

WEBHOOK_MODES = {"writeback", "side_effect"}
CREDENTIAL_TYPES = {"api_key", "oauth2"}
LISTENER_AUTH_TYPES = {"hmac", "bearer", "api_key", "none"}
# The most parameter sets one side-effect invoke takes (F1 finding 6, PLAN_EVALS_ROUND_2026-12-28).
MAX_PARAMETER_SETS = 100


class WhWebhook(Base):
    __tablename__ = "wh_webhooks"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    source_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    display_name: Mapped[str] = mapped_column(String)
    mode: Mapped[str] = mapped_column(String)  # writeback | side_effect
    # {method, path, headers, query, body_template}
    request_config: Mapped[dict] = mapped_column(JSON, default=dict)
    # list of {name, required} (or dict name->{required})
    input_parameters: Mapped[list] = mapped_column(JSON, default=list)
    # list of keys to extract from mock_response.body
    output_parameters: Mapped[list] = mapped_column(JSON, default=list)
    # {status, body, fail?}
    mock_response: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)
    # Live delivery (A3). Off by default: a webhook that is not live answers from
    # `mock_response` exactly as before and never makes a network call.
    live: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    # The full https URL a live webhook POSTs to.
    url: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # The NAME of the environment variable holding the signing secret, never the secret.
    secret_ref: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    @property
    def secret_configured(self) -> bool:
        return bool(self.secret_ref and secret_ref_allowed(self.secret_ref, self.project_id)
                    and os.getenv(self.secret_ref))


class WhExecution(Base):
    __tablename__ = "wh_executions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    webhook_id: Mapped[str] = mapped_column(String, ForeignKey("wh_webhooks.id"), index=True)
    request_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    response_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    response_status: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String)  # success | failed
    extracted_outputs: Mapped[dict] = mapped_column(JSON, default=dict)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    actor: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer)


class WhDelivery(Base):
    """One event owed to a live webhook, and every attempt made to deliver it.

    pending -> delivering (claimed, lease held) -> delivered | pending (retry later)
    | dead_letter (after `max_attempts` failures; redeliver puts it back to pending).
    """
    __tablename__ = "wh_deliveries"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    webhook_id: Mapped[str] = mapped_column(String, ForeignKey("wh_webhooks.id"), index=True)
    event_type: Mapped[str] = mapped_column(String)
    # action | event_subscription | side_effect_invoke | ping
    source: Mapped[str] = mapped_column(String)
    source_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String, default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    next_attempt_at: Mapped[int] = mapped_column(Integer, index=True)
    lease_expires_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_status_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # [{attempt, at, status_code, error, duration_ms}]
    attempt_log: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)
    delivered_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class WhCredential(Base):
    __tablename__ = "wh_credentials"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    source_id: Mapped[str] = mapped_column(String, index=True)
    credential_type: Mapped[str] = mapped_column(String)  # api_key | oauth2
    token: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    expires_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer)


class WhOutboundApp(Base):
    __tablename__ = "wh_outbound_apps"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    display_name: Mapped[str] = mapped_column(String)
    client_id: Mapped[str] = mapped_column(String)
    client_secret: Mapped[str] = mapped_column(String)
    token_endpoint: Mapped[str] = mapped_column(String)
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[int] = mapped_column(Integer)


class WhListener(Base):
    __tablename__ = "wh_listeners"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    display_name: Mapped[str] = mapped_column(String)
    auth_type: Mapped[str] = mapped_column(String)  # hmac | bearer | api_key | none
    auth_secret: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    target_asset_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    # list of required keys (or dict key->spec)
    event_schema: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer)

    @property
    def credential_configured(self) -> bool:
        return bool(self.auth_secret) if self.auth_type != "none" else True


class WhListenerEvent(Base):
    __tablename__ = "wh_listener_events"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", server_default="default", index=True)
    listener_id: Mapped[str] = mapped_column(String, ForeignKey("wh_listeners.id"), index=True)
    raw_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    auth_valid: Mapped[bool] = mapped_column(Boolean, default=False)
    # persisted | validation_error | auth_error
    processing_status: Mapped[str] = mapped_column(String)
    error_message: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer)


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class WebhookCreate(BaseModel):
    id: Optional[str] = None
    project_id: str = "default"
    source_id: Optional[str] = None
    display_name: str
    mode: str = "writeback"
    request_config: Dict[str, Any] = Field(default_factory=dict)
    input_parameters: List[Dict[str, Any]] = Field(default_factory=list)
    output_parameters: List[str] = Field(default_factory=list)
    mock_response: Dict[str, Any] = Field(default_factory=dict)
    live: bool = False
    url: Optional[str] = Field(default=None, max_length=2048)
    secret_ref: Optional[str] = Field(default=None, max_length=secret_refs.MAX_NAME_LENGTH)


class WebhookPatch(BaseModel):
    display_name: Optional[str] = None
    live: Optional[bool] = None
    url: Optional[str] = Field(default=None, max_length=2048)
    secret_ref: Optional[str] = Field(default=None, max_length=secret_refs.MAX_NAME_LENGTH)
    mock_response: Optional[Dict[str, Any]] = None


class WebhookRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    source_id: Optional[str] = None
    display_name: str
    mode: str
    request_config: Dict[str, Any]
    input_parameters: List[Any]
    output_parameters: List[Any]
    mock_response: Dict[str, Any]
    created_at: int
    updated_at: int
    live: bool = False
    url: Optional[str] = None
    # The variable's name; the secret itself is never stored or returned.
    secret_ref: Optional[str] = None
    secret_configured: bool = False


class WebhookInvoke(BaseModel):
    parameters: Dict[str, Any] = Field(default_factory=dict)
    idempotency_key: Optional[str] = None
    actor: Optional[str] = "system"


class WebhookSideEffectInvoke(BaseModel):
    # batch list of parameter sets -> one WhExecution each
    # At most MAX_PARAMETER_SETS in one call (422 above): each set is a stored execution or a
    # queued delivery, written in the request.
    parameter_sets: List[Dict[str, Any]] = Field(default_factory=list, max_length=MAX_PARAMETER_SETS)
    actor: Optional[str] = "system"


class ExecutionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    webhook_id: str
    request_payload: Dict[str, Any]
    response_payload: Dict[str, Any]
    response_status: Optional[int] = None
    status: str
    extracted_outputs: Dict[str, Any]
    idempotency_key: Optional[str] = None
    actor: Optional[str] = None
    created_at: int


class CredentialCreate(BaseModel):
    id: Optional[str] = None
    project_id: str = "default"
    credential_type: str = "api_key"
    token: Optional[str] = None
    expires_at: Optional[int] = None


class AuthorizeRequest(BaseModel):
    outbound_app_id: str
    code: str
    source_id: Optional[str] = None
    ttl_seconds: Optional[int] = 3600


class OutboundAppCreate(BaseModel):
    id: Optional[str] = None
    project_id: str = "default"
    display_name: str
    client_id: str
    client_secret: str
    token_endpoint: str
    scopes: List[str] = Field(default_factory=list)


class OutboundAppRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    display_name: str
    client_id: str
    token_endpoint: str
    scopes: List[str]
    created_at: int


class ListenerCreate(BaseModel):
    id: Optional[str] = None
    project_id: str = "default"
    display_name: str
    # Required, with no default. It was `= "none"`, so a caller who said nothing
    # about authentication got a listener that accepts anything from anyone --
    # `_check_listener_auth` returns True unconditionally for "none" -- and the
    # receiver appends whatever arrives to a project's DataAsset. Silence now
    # produces a 422 instead of an open endpoint. "none" is still available and
    # must be typed. T4 of GOAL_TENANCY_2026-08-27.
    auth_type: str
    auth_secret: Optional[str] = None
    target_asset_id: Optional[str] = None
    # accepts either a list of required keys or a dict key->spec
    event_schema: Any = Field(default_factory=dict)


class ListenerRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    display_name: str
    auth_type: str
    credential_configured: bool = False
    target_asset_id: Optional[str] = None
    event_schema: Any
    created_at: int


class ListenerEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    listener_id: str
    raw_payload: Dict[str, Any]
    auth_valid: bool
    processing_status: str
    error_message: Optional[str] = None
    created_at: int


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now() -> int:
    return int(time.time())


def _required_param_names(input_parameters: Any) -> List[str]:
    """Return names of input parameters marked required.

    Accepts either a list of {name, required} dicts or a dict name->{required}.
    """
    names: List[str] = []
    if isinstance(input_parameters, dict):
        for name, spec in input_parameters.items():
            if isinstance(spec, dict) and spec.get("required"):
                names.append(name)
    elif isinstance(input_parameters, list):
        for item in input_parameters:
            if isinstance(item, dict) and item.get("required"):
                names.append(item.get("name"))
    return [n for n in names if n]


def _substitute_value(value: Any, parameters: Dict[str, Any]) -> Any:
    """Substitute {name} tokens.

    If the value is EXACTLY a single `{name}` token, return the raw parameter
    value (preserving numeric / non-string types). Otherwise do a string-format
    replacement of every `{name}` token found in the string.
    """
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if stripped.startswith("{") and stripped.endswith("}") and stripped.count("{") == 1:
        key = stripped[1:-1]
        if key in parameters:
            return parameters[key]
        return value
    out = value
    for key, pval in parameters.items():
        token = "{" + key + "}"
        if token in out:
            out = out.replace(token, str(pval))
    return out


def _substitute_deep(obj: Any, parameters: Dict[str, Any]) -> Any:
    if isinstance(obj, dict):
        return {k: _substitute_deep(v, parameters) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_substitute_deep(v, parameters) for v in obj]
    return _substitute_value(obj, parameters)


def _build_request(webhook: WhWebhook, parameters: Dict[str, Any]) -> Dict[str, Any]:
    """Build the outbound request from request_config with parameter substitution."""
    cfg = webhook.request_config or {}
    return {
        "method": _substitute_value(cfg.get("method", "POST"), parameters),
        "path": _substitute_value(cfg.get("path", ""), parameters),
        "headers": _substitute_deep(cfg.get("headers", {}) or {}, parameters),
        "query": _substitute_deep(cfg.get("query", {}) or {}, parameters),
        "body": _substitute_deep(cfg.get("body_template", {}) or {}, parameters),
    }


def _extract_outputs(webhook: WhWebhook, response_body: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    keys = webhook.output_parameters or []
    if isinstance(response_body, dict):
        for key in keys:
            if key in response_body:
                out[key] = response_body[key]
    return out


def _credential_status_for_source(db: Session, source_id: Optional[str], project_id: str = "default") -> Dict[str, Any]:
    """Return {needs_refresh, expired} for the latest credential of a source."""
    if not source_id:
        return {"has_credential": False, "needs_refresh": False, "expired": False}
    cred = (
        db.query(WhCredential)
        .filter(WhCredential.project_id == project_id, WhCredential.source_id == source_id)
        .order_by(WhCredential.created_at.desc())
        .first()
    )
    if not cred:
        return {"has_credential": False, "needs_refresh": False, "expired": False}
    expired = cred.expires_at is not None and cred.expires_at <= _now()
    return {"has_credential": True, "needs_refresh": expired, "expired": expired}


def _validate_required_params(webhook: WhWebhook, parameters: Dict[str, Any]) -> None:
    required = _required_param_names(webhook.input_parameters)
    missing = [name for name in required if name not in parameters]
    if missing:
        raise HTTPException(
            status_code=422,
            detail=f"Missing required parameters: {missing}",
        )


def _get_webhook(db: Session, webhook_id: str, principal: Optional[production_auth.Principal] = None, permission: str = "view") -> WhWebhook:
    if principal is None:
        wh = db.query(WhWebhook).filter(WhWebhook.id == webhook_id).first()
        if not wh:
            raise HTTPException(status_code=404, detail=f"Webhook '{webhook_id}' not found")
        return wh
    return semantic_scope.owned_row(db, principal, WhWebhook, webhook_id, permission, "Webhook")


def _validate_source_project(db: Session, source_id: Optional[str], project_id: str) -> None:
    if not source_id:
        return
    from . import connectivity
    # `has_table` asks about one table; `get_table_names` lists every table in
    # the schema to answer the same question. There are 279 of them in a
    # populated deployment, and this runs on a write path. It is the same defect
    # `/health/ready` had, one table instead of all of them.
    if not inspect(db.get_bind()).has_table(connectivity.ConnectionSource.__tablename__):
        return
    source = db.get(connectivity.ConnectionSource, source_id)
    if source and source.project_id != project_id:
        raise HTTPException(status_code=422, detail="Connection source must belong to the same project")


def _required_event_keys(event_schema: Any) -> List[str]:
    if isinstance(event_schema, list):
        return [k for k in event_schema if isinstance(k, str)]
    if isinstance(event_schema, dict):
        # support {key: {required: bool}} or {"required": [...]} or {key: type}
        if "required" in event_schema and isinstance(event_schema["required"], list):
            return [k for k in event_schema["required"] if isinstance(k, str)]
        out = []
        for key, spec in event_schema.items():
            if isinstance(spec, dict):
                if spec.get("required", True):
                    out.append(key)
            else:
                out.append(key)
        return out
    return []


def hmac_signature(secret: str, body_bytes: bytes) -> str:
    """Deterministic signature used by hmac listeners: sha256(secret + body) hex.

    (The brief defines the listener signature as sha256(secret+body) rather than a
    true HMAC; we honor that exact definition for deterministic verification.)
    """
    h = hashlib.sha256()
    h.update((secret or "").encode("utf-8"))
    h.update(body_bytes)
    return h.hexdigest()


def _audit(db: Session, event_type: str, subject_type: str, subject_id: str, payload: dict,
           actor: str = "system"):
    """Record a webhook event. A route passes its caller; only an inbound delivery, which
    has no caller of ours, is recorded as the system."""
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex,
        actor=actor,
        event_type=event_type,
        subject_type=subject_type,
        subject_id=subject_id,
        payload=payload,
    ))


# ---------------------------------------------------------------------------
# Live delivery (A3): host safety, signing, retries, dead letters
# ---------------------------------------------------------------------------

logger = logging.getLogger(__name__)

DELIVERY_STATUSES = ("pending", "delivering", "delivered", "dead_letter")
SECRET_REF_PREFIX = secret_refs.WEBHOOK_PREFIX


def secret_ref_allowed(secret_ref: Optional[str], project_id: Optional[str], db: Optional[Session] = None) -> bool:
    """WEBHOOK_SECRET_<PROJECT>_<NAME>, made for the webhook's own project (`secret_refs`)."""
    return secret_refs.allowed(SECRET_REF_PREFIX, secret_ref, project_id, db)
USER_AGENT = "Ontology-Platform-Webhooks/1"
# An attempt given less than this of an inline budget is not started.
MIN_ATTEMPT_SECONDS = 0.5
RESPONSE_EXCERPT_CHARS = 200


def _env_flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes"}


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(low, min(value, high))


def max_attempts() -> int:
    return _env_int("WEBHOOK_MAX_ATTEMPTS", 5, 1, 10)


def backoff_seconds(attempt: int) -> int:
    """Wait after the `attempt`-th failure: base * 2^(attempt-1), capped at an hour."""
    base = _env_int("WEBHOOK_RETRY_BASE_SECONDS", 30, 1, 3600)
    return min(base * (2 ** max(0, attempt - 1)), 3600)


def _is_production() -> bool:
    return os.getenv("APP_ENV", "development").strip().lower() == "production"


def webhook_host_allowed(hostname: str) -> bool:
    """`WEBHOOK_ALLOWED_HOSTS` (comma-separated, fnmatch patterns). In production an empty list
    allows nothing; elsewhere it allows every host. The model gateway's rule, for webhooks."""
    allowlist = [value.strip().lower() for value in os.getenv("WEBHOOK_ALLOWED_HOSTS", "").split(",") if value.strip()]
    if _is_production() and not allowlist:
        return False
    return not allowlist or any(fnmatch.fnmatch(hostname.lower(), pattern) for pattern in allowlist)


def validate_webhook_url(url: Optional[str], *, resolve: bool = True) -> None:
    """Raise ValueError unless `url` may be delivered to.

    https only in production (http elsewhere too); no credentials in the URL; the host on
    `WEBHOOK_ALLOWED_HOSTS`; and, unless `WEBHOOK_ALLOW_PRIVATE_NETWORKS` is true, every address
    the host resolves to must be globally routable and not multicast (`outbound_guard`).
    Checked when a webhook is made live and again before every attempt, and the attempt's
    connection is pinned to an address checked when it connects."""
    if not url:
        raise ValueError("A live webhook needs a url")
    parsed = urllib.parse.urlsplit(url)
    allowed_schemes = {"https"} if _is_production() else {"http", "https"}
    if parsed.scheme not in allowed_schemes or not parsed.hostname:
        raise ValueError("Webhook url must use https" if _is_production() else "Webhook url must use http or https")
    if parsed.username or parsed.password:
        raise ValueError("Credentials must not be embedded in webhook urls")
    if not webhook_host_allowed(parsed.hostname):
        raise ValueError("Webhook host is not in WEBHOOK_ALLOWED_HOSTS")
    allow_private = _env_flag("WEBHOOK_ALLOW_PRIVATE_NETWORKS")
    try:
        literal = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        literal = None
    if literal is not None:
        addresses = {str(literal)}
    elif not resolve:
        return
    else:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)}
        except socket.gaierror as exc:
            raise ValueError("Webhook host could not be resolved") from exc
    if not all(outbound_guard.address_allowed(address, allow_private) for address in addresses):
        raise ValueError(WEBHOOK_PRIVATE_REFUSAL)


WEBHOOK_PRIVATE_REFUSAL = "Private or local webhook addresses are disabled (WEBHOOK_ALLOW_PRIVATE_NETWORKS)"
# What is read of a receiver's answer: enough for a writeback's JSON outputs, never unbounded.
def _max_response_bytes() -> int:
    return _env_int("WEBHOOK_MAX_RESPONSE_BYTES", 256 * 1024, 1024, 10 * 1024 * 1024)


def _validate_secret_ref(secret_ref: Optional[str], project_id: str, db: Optional[Session] = None) -> None:
    if not secret_ref_allowed(secret_ref, project_id, db):
        raise ValueError(secret_refs.refusal(SECRET_REF_PREFIX, project_id))


def webhook_signature(secret: str, timestamp: str, body: bytes) -> str:
    """`sha256=<hex HMAC-SHA256 of "<timestamp>.<body>">`, the X-Ontology-Signature value."""
    mac = hmac.new(secret.encode("utf-8"), timestamp.encode("ascii") + b"." + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def _validate_live_config(live: bool, url: Optional[str], secret_ref: Optional[str], project_id: str,
                          db: Optional[Session] = None) -> None:
    try:
        if url:
            validate_webhook_url(url, resolve=live)
        if live:
            validate_webhook_url(url)
            _validate_secret_ref(secret_ref, project_id, db)
        elif secret_ref:
            _validate_secret_ref(secret_ref, project_id, db)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _delivery_dict(row: WhDelivery) -> Dict[str, Any]:
    return {
        "id": row.id, "project_id": row.project_id, "webhook_id": row.webhook_id,
        "event_type": row.event_type, "source": row.source, "source_id": row.source_id,
        "payload": row.payload or {}, "status": row.status, "attempts": row.attempts,
        "max_attempts": row.max_attempts, "next_attempt_at": row.next_attempt_at,
        "last_status_code": row.last_status_code, "last_error": row.last_error,
        "attempt_log": row.attempt_log or [], "created_at": row.created_at,
        "updated_at": row.updated_at, "delivered_at": row.delivered_at,
    }


def _masked_like_template(template: Any, built: Any) -> Any:
    """`built` with every value a parameter may have filled replaced by the mask.

    A side-effect request is the webhook's `request_config` with `{name}` tokens replaced by
    the caller's parameters. A leaf is kept only when its template is a plain value equal to
    what was sent; one built from a token, or one that no longer matches the template (the
    webhook was changed since), is masked.
    """
    from .property_masking import MASK_VALUE

    if isinstance(built, dict):
        template = template if isinstance(template, dict) else {}
        return {key: _masked_like_template(template.get(key), value) for key, value in built.items()}
    if isinstance(built, list):
        template = template if isinstance(template, list) else []
        return [_masked_like_template(template[i] if i < len(template) else None, value)
                for i, value in enumerate(built)]
    if isinstance(template, str) and "{" in template:
        return MASK_VALUE
    if template is None or template != built:
        return MASK_VALUE
    return built


def _masked_side_effect_request(webhook: Optional[WhWebhook], request: Any) -> Any:
    from .property_masking import MASK_VALUE

    if not isinstance(request, dict):
        return MASK_VALUE if request not in (None, {}) else request
    cfg = (webhook.request_config or {}) if webhook is not None else {}
    templates = {"method": cfg.get("method", "POST"), "path": cfg.get("path", ""),
                 "headers": cfg.get("headers", {}) or {}, "query": cfg.get("query", {}) or {},
                 "body": cfg.get("body_template", {}) or {}}
    if webhook is None:
        templates = {}
    return {key: _masked_like_template(templates.get(key), value) for key, value in request.items()}


def _reader_deliveries(db: Session, principal: Any, rows: List[WhDelivery]) -> List[Dict[str, Any]]:
    """Deliveries as this reader may see them (F1 finding 1 of PLAN_EVALS_ROUND_2026-12-28).

    An `action.applied` delivery carries the action's parameters, and a parameter written into
    a sensitive property is that property's value: a reader without `view_sensitive` sees `***`
    there, by the action log's rule (`ontology_core._masked_parameter_names`). A side-effect
    invoke carries the request built from its caller's parameters; there every value a
    parameter filled reads `***` for such a reader in a project that has sensitive properties,
    since nothing says which parameter holds which property. What is sent is unchanged.
    """
    from . import property_masking

    payloads = [_delivery_dict(row) for row in rows]
    if not rows:
        return payloads
    reader = semantic_scope.effective_principal(principal)
    if property_masking.can_view_sensitive(reader):
        return payloads
    masks = {project: property_masking.for_principal(db, reader, project_ids=[project])
             for project in sorted({row.project_id for row in rows})}
    if all(mask.empty for mask in masks.values()):
        return payloads
    from .ontology_core import _masked_parameter_names

    action_ids = sorted({str(row.payload.get("action_type_id")) for row in rows
                         if row.source == "action" and isinstance(row.payload, dict) and row.payload.get("action_type_id")})
    actions = {(action.project_id or "default", action.id): action for action in
               db.query(models.ActionType).filter(
                   models.ActionType.id.in_(action_ids),
                   models.ActionType.project_id.in_(sorted(masks))).all()} if action_ids else {}
    hook_ids = sorted({row.webhook_id for row in rows if row.source == "side_effect_invoke"})
    hooks = {(hook.project_id, hook.id): hook for hook in db.query(WhWebhook).filter(
        WhWebhook.id.in_(hook_ids), WhWebhook.project_id.in_(sorted(masks))).all()} if hook_ids else {}
    for row, payload in zip(rows, payloads):
        mask = masks[row.project_id]
        data = payload.get("payload")
        if mask.empty or not isinstance(data, dict):
            continue
        if row.source == "action":
            names = _masked_parameter_names(actions.get((row.project_id, str(data.get("action_type_id")))), mask)
            if not names:
                continue
            masked = dict(data)
            for key in ("parameters", "payload"):
                value = data.get(key)
                if isinstance(value, dict):
                    masked[key] = {name: (property_masking.MASK_VALUE if "*" in names or name in names else item)
                                   for name, item in value.items()}
                elif value is not None and "*" in names:
                    masked[key] = property_masking.MASK_VALUE
            payload["payload"] = masked
        elif row.source == "side_effect_invoke":
            payload["payload"] = {**data, "request": _masked_side_effect_request(
                hooks.get((row.project_id, row.webhook_id)), data.get("request"))}
    return payloads


def enqueue_delivery(db: Session, webhook: WhWebhook, event_type: str, data: Dict[str, Any], *,
                     source: str, source_id: Optional[str] = None, now: Optional[int] = None) -> WhDelivery:
    """Add a pending delivery for a live webhook to the session; the caller commits it with the
    change it reports, so an event is owed exactly when its change is kept."""
    now = _now() if now is None else now
    row = WhDelivery(
        id="whd_" + uuid.uuid4().hex, project_id=webhook.project_id, webhook_id=webhook.id,
        event_type=event_type, source=source, source_id=source_id, payload=data or {},
        status="pending", attempts=0, max_attempts=max_attempts(), next_attempt_at=now,
        lease_expires_at=None, attempt_log=[], created_at=now, updated_at=now,
    )
    db.add(row)
    return row


def _envelope_bytes(row: WhDelivery) -> bytes:
    envelope = {
        "id": row.id, "event": row.event_type, "project_id": row.project_id,
        "webhook_id": row.webhook_id, "created_at": row.created_at, "data": row.payload or {},
    }
    return json.dumps(envelope, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def _post_signed(webhook: WhWebhook, delivery_id: str, event_type: str, body: bytes, now: int,
                 timeout: float) -> outbound_guard.BoundedResponse:
    """One signed POST, over within `timeout` seconds in all (connect, send and the whole answer,
    of which at most `WEBHOOK_MAX_RESPONSE_BYTES` is read), so a slow receiver cannot outlast
    the delivery's lease. Raises ValueError for a refused url or a missing secret, OSError
    (TimeoutError at the deadline) for transport failures. Redirects are not followed: a 3xx
    is a failed attempt."""
    if not webhook.live:
        raise ValueError("Webhook is not live")
    validate_webhook_url(webhook.url)
    # Checked again at every send: a reference stored for one project never signs with another's key.
    from sqlalchemy.orm import object_session
    if not secret_ref_allowed(webhook.secret_ref, webhook.project_id, object_session(webhook)):
        raise ValueError("The webhook's secret reference is not a variable made for its project "
                         f"({secret_refs.form(SECRET_REF_PREFIX, webhook.project_id)})")
    secret = os.getenv(webhook.secret_ref or "") if webhook.secret_ref else None
    if not secret:
        raise ValueError("The webhook's secret reference is not set in this environment")
    timestamp = str(int(now))
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "X-Ontology-Event": event_type,
        "X-Ontology-Delivery": delivery_id,
        "X-Ontology-Timestamp": timestamp,
        "X-Ontology-Signature": webhook_signature(secret, timestamp, body),
    }
    return outbound_guard.post_bounded(
        webhook.url, body, headers, deadline_seconds=timeout, max_bytes=_max_response_bytes(),
        allow_private=_env_flag("WEBHOOK_ALLOW_PRIVATE_NETWORKS"), refusal=WEBHOOK_PRIVATE_REFUSAL)


def _attempt(webhook: Optional[WhWebhook], row: WhDelivery, now: int, timeout: float) -> Dict[str, Any]:
    started = time.monotonic()
    status_code: Optional[int] = None
    error: Optional[str] = None
    excerpt: Optional[str] = None
    try:
        if webhook is None:
            raise ValueError("Webhook no longer exists")
        response = _post_signed(webhook, row.id, row.event_type, _envelope_bytes(row), now, timeout)
        status_code = response.status_code
        excerpt = response.content.decode("utf-8", "replace")[:RESPONSE_EXCERPT_CHARS]
        if not 200 <= status_code < 300:
            error = f"HTTP {status_code}"
    except ValueError as exc:
        error = str(exc)
    except OSError as exc:
        error = f"{type(exc).__name__}: {exc}"[:300]
    return {"at": now, "status_code": status_code, "error": error, "response_excerpt": excerpt,
            "duration_ms": int((time.monotonic() - started) * 1000)}


def _due_query(db: Session, now: int, projects: Optional[set] = None, ids: Optional[List[str]] = None,
               webhook_id: Optional[str] = None):
    query = db.query(WhDelivery).filter(
        WhDelivery.status.in_(("pending", "delivering")),
        WhDelivery.next_attempt_at <= now,
        or_(WhDelivery.lease_expires_at.is_(None), WhDelivery.lease_expires_at <= now),
    )
    if projects is not None:
        query = query.filter(WhDelivery.project_id.in_(sorted(projects)))
    if ids is not None:
        query = query.filter(WhDelivery.id.in_(ids))
    if webhook_id is not None:
        query = query.filter(WhDelivery.webhook_id == webhook_id)
    return query.order_by(WhDelivery.next_attempt_at, WhDelivery.created_at, WhDelivery.id)


def deliver_due(db: Session, now: Optional[int] = None, *, limit: int = 50,
                projects: Optional[set] = None, ids: Optional[List[str]] = None,
                timeout: Optional[float] = None, budget_seconds: Optional[float] = None) -> List[Dict[str, Any]]:
    """Attempt every delivery that is due at `now` (default: the clock), at most `limit`.

    A worker calls this (or the run-next route); the clock is a parameter so a test can step
    through the backoff without sleeping. Each delivery is claimed with a conditional update
    before its request, so two workers never send the same attempt; the claim counts the
    attempt and holds a lease, so a worker that dies mid-request leaves it due again once the
    lease ends. `projects` limits the claim to those projects (None: every project).
    `budget_seconds` bounds the whole call: no delivery is claimed once it is spent, and no
    attempt runs past it; what is left stays due for the next call.
    """
    now = _now() if now is None else int(now)
    timeout = float(timeout if timeout is not None else _env_int("WEBHOOK_TIMEOUT_SECONDS", 10, 1, 60))
    lease = int(timeout) + 30
    candidates = [(row.id, row.project_id, row.status, row.attempts)
                  for row in _due_query(db, now, projects, ids).limit(max(1, min(limit, 500))).all()]
    db.commit()
    results: List[Dict[str, Any]] = []
    started = time.monotonic()
    for delivery_id, project_id, status, attempts in candidates:
        attempt_timeout = timeout
        if budget_seconds is not None:
            remaining = budget_seconds - (time.monotonic() - started)
            if remaining < MIN_ATTEMPT_SECONDS:
                break  # the rest stay pending, due now, for the delivery worker
            attempt_timeout = min(timeout, remaining)
        claimed = db.query(WhDelivery).filter(
            WhDelivery.id == delivery_id, WhDelivery.project_id == project_id,
            WhDelivery.status == status, WhDelivery.attempts == attempts,
        ).update({"status": "delivering", "attempts": attempts + 1,
                  "lease_expires_at": now + lease, "updated_at": now}, synchronize_session=False)
        db.commit()
        if not claimed:
            continue  # another worker took it
        row = db.query(WhDelivery).filter(WhDelivery.id == delivery_id, WhDelivery.project_id == project_id).one()
        webhook = db.query(WhWebhook).filter(WhWebhook.id == row.webhook_id, WhWebhook.project_id == project_id).first()
        outcome = _attempt(webhook, row, now, attempt_timeout)
        outcome["attempt"] = len(row.attempt_log or []) + 1
        values: Dict[str, Any] = {
            "attempt_log": [*(row.attempt_log or []), outcome],
            "last_status_code": outcome["status_code"], "last_error": outcome["error"],
            "lease_expires_at": None, "updated_at": now,
        }
        dead = False
        if outcome["error"] is None:
            values.update(status="delivered", delivered_at=now)
        elif row.attempts >= row.max_attempts:
            values["status"] = "dead_letter"
            dead = True
        else:
            values.update(status="pending", next_attempt_at=now + backoff_seconds(row.attempts))
        # Written only while this worker still holds the claim it made: if the lease ran out and
        # another worker claimed the delivery, that worker's attempt owns the row now.
        kept = db.query(WhDelivery).filter(
            WhDelivery.id == delivery_id, WhDelivery.project_id == project_id,
            WhDelivery.status == "delivering", WhDelivery.attempts == attempts + 1,
            WhDelivery.lease_expires_at == now + lease,
        ).update(values, synchronize_session=False)
        if not kept:
            db.rollback()
            logger.warning("Webhook delivery %s was reclaimed before its attempt finished; outcome not written", delivery_id)
            continue
        if dead:
            _audit(db, "webhooks.delivery.dead_lettered", "webhook", row.webhook_id,
                   {"delivery_id": row.id, "project_id": row.project_id, "attempts": row.attempts,
                    "last_error": outcome["error"]})
        # The action this delivery reports, if any, moves with it in the same commit (R8).
        from . import action_outbox
        action_outbox.settle_for_delivery(db, row, now=now)
        db.commit()
        db.refresh(row)
        results.append(_delivery_dict(row))
    return results


def attempt_inline(db: Session, delivery_ids: List[str]) -> List[Dict[str, Any]]:
    """The first attempt of fresh deliveries, inside the request that made them: each bounded by
    `WEBHOOK_INLINE_TIMEOUT_SECONDS` (default 2) and all of them together by
    `WEBHOOK_INLINE_BUDGET_SECONDS` (default 10), so a batch to a slow receiver cannot hold the
    request for 2 s a delivery; what the budget leaves stays queued for the delivery worker.
    Off with `WEBHOOK_INLINE_DELIVERY=false`; a failure is left to `deliver_due`, never raised to
    the caller whose change already kept."""
    if not delivery_ids or not _env_flag("WEBHOOK_INLINE_DELIVERY", "true"):
        return []
    try:
        return deliver_due(db, ids=list(delivery_ids), limit=len(delivery_ids),
                           timeout=_env_int("WEBHOOK_INLINE_TIMEOUT_SECONDS", 2, 1, 10),
                           budget_seconds=_env_int("WEBHOOK_INLINE_BUDGET_SECONDS", 10, 1, 60))
    except Exception:  # the change is committed; the worker retries what this did not send
        db.rollback()
        logger.exception("Inline webhook delivery failed; left to the delivery worker")
        return []


def live_webhook_for(db: Session, webhook_id: Optional[str], project_id: str) -> Optional[WhWebhook]:
    """The live webhook `webhook_id` of `project_id`, or None (missing, other project, not live)."""
    if not webhook_id:
        return None
    return db.query(WhWebhook).filter(
        WhWebhook.id == str(webhook_id), WhWebhook.project_id == project_id, WhWebhook.live.is_(True),
    ).first()


# Push: an ops event that matches an active subscription whose target is a live webhook of the
# same project owes that webhook a delivery, added in the flush that writes the event.
_TABLES_PRESENT: Dict[int, bool] = {}


def _push_tables_present(session: Session, platform_core) -> bool:
    bind = session.get_bind()
    key = id(getattr(bind, "engine", bind))
    if not _TABLES_PRESENT.get(key):
        inspector = inspect(bind)
        _TABLES_PRESENT[key] = all(inspector.has_table(name) for name in (
            platform_core.EventSubscription.__tablename__, WhDelivery.__tablename__, WhWebhook.__tablename__))
    return _TABLES_PRESENT[key]


def subscription_webhook_id(target: Any) -> Optional[str]:
    if isinstance(target, dict) and target.get("type") == "webhook" and target.get("webhook_id"):
        return str(target["webhook_id"])
    return None


@event.listens_for(Session, "before_flush")
def _push_events_to_live_webhooks(session: Session, _flush_context, _instances) -> None:
    ops_control = sys.modules.get(__package__ + ".ops_control")
    platform_core = sys.modules.get(__package__ + ".platform_core")
    if ops_control is None or platform_core is None:
        return
    # Only an event whose project was named is pushed: one that `record_ops_event` filled in with
    # the "default" fallback (or that was added with no project at all) belongs to no project's
    # subscribers, and pushing it would hand another project's news to "default"'s receivers.
    events = [row for row in session.new if isinstance(row, ops_control.OpsEvent) and getattr(row, "id", None)
              and row.project_id and not getattr(row, "project_defaulted", False)]
    if not events:
        return
    with session.no_autoflush:
        if not _push_tables_present(session, platform_core):
            return
        Sub = platform_core.EventSubscription
        project_ids = sorted({row.project_id for row in events})
        subscriptions = [sub for sub in session.query(Sub).filter(
            Sub.project_id.in_(project_ids), Sub.active.is_(True)).limit(1000).all()
            if subscription_webhook_id(sub.target)]
        if not subscriptions:
            return
        hook_ids = sorted({subscription_webhook_id(sub.target) for sub in subscriptions})
        hooks = {(hook.project_id, hook.id): hook for hook in session.query(WhWebhook).filter(
            WhWebhook.project_id.in_(project_ids), WhWebhook.id.in_(hook_ids), WhWebhook.live.is_(True)).all()}
    for row in events:
        if row.created_at is None:
            row.created_at = _now()
        project_id = row.project_id
        event_dict = ops_control._event_dict(row)
        for sub in subscriptions:
            if sub.project_id != project_id:
                continue
            hook = hooks.get((project_id, subscription_webhook_id(sub.target)))
            if hook is None or not platform_core._matches_event_filters(event_dict, sub.filters or {}):
                continue
            delivery = enqueue_delivery(session, hook, row.event_type, {"subscription_id": sub.id, "event": event_dict},
                                        source="event_subscription", source_id=sub.id)
            if (row.payload or {}).get("outbox_event_id"):
                # Read by the action that wrote the event, to list what it owes (R8).
                session.info.setdefault("ops_event_deliveries", {}).setdefault(row.id, []).append(delivery)


# ---------------------------------------------------------------------------
# Webhook CRUD
# ---------------------------------------------------------------------------

@router.post("/connections/webhooks", response_model=WebhookRead)
def create_webhook(body: WebhookCreate, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    _validate_source_project(db, body.source_id, body.project_id)
    if body.mode not in WEBHOOK_MODES:
        raise HTTPException(status_code=422, detail=f"mode must be one of {sorted(WEBHOOK_MODES)}")
    _validate_live_config(body.live, body.url, body.secret_ref, body.project_id, db)
    wh_id = body.id or uuid.uuid4().hex
    if db.query(WhWebhook).filter(WhWebhook.id == wh_id).first():
        raise HTTPException(status_code=400, detail="Webhook already exists")
    now = _now()
    row = WhWebhook(
        id=wh_id,
        project_id=body.project_id,
        source_id=body.source_id,
        display_name=body.display_name,
        mode=body.mode,
        request_config=body.request_config,
        input_parameters=body.input_parameters,
        output_parameters=body.output_parameters,
        mock_response=body.mock_response,
        live=body.live,
        url=body.url,
        secret_ref=body.secret_ref,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    _audit(db, "webhooks.webhook.created", "webhook", wh_id,
           {"display_name": body.display_name, "mode": body.mode, "live": body.live,
            "project_id": body.project_id}, actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(row)
    return row


@router.get("/connections/webhooks", response_model=List[WebhookRead])
def list_webhooks(db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    return semantic_scope.accessible_query(db, principal, WhWebhook).order_by(WhWebhook.created_at).all()


@router.get("/connections/webhooks/{webhook_id}", response_model=WebhookRead)
def get_webhook(webhook_id: str, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    return _get_webhook(db, webhook_id, principal)


@router.patch("/connections/webhooks/{webhook_id}", response_model=WebhookRead)
def update_webhook(webhook_id: str, body: WebhookPatch, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    """Change a webhook's name, mock response, or live delivery (`live`, `url`, `secret_ref`).
    Turning `live` on checks the url and the secret reference as creating a live one does."""
    wh = _get_webhook(db, webhook_id, principal, "edit")
    changes = body.model_dump(exclude_unset=True)
    for key in ("display_name", "live"):
        if key in changes and (changes[key] is None or changes[key] == ""):
            raise HTTPException(status_code=422, detail=f"{key} must not be empty")
    live = changes.get("live", wh.live)
    url = changes.get("url", wh.url)
    secret_ref = changes.get("secret_ref", wh.secret_ref)
    _validate_live_config(bool(live), url, secret_ref, wh.project_id, db)
    for key, value in changes.items():
        setattr(wh, key, value if key != "mock_response" else (value or {}))
    wh.updated_at = _now()
    _audit(db, "webhooks.webhook.updated", "webhook", webhook_id,
           {"changed": sorted(changes), "live": bool(wh.live), "project_id": wh.project_id},
           actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(wh)
    return wh


# ---------------------------------------------------------------------------
# Live deliveries: list, redeliver, ping, worker
# ---------------------------------------------------------------------------

class DeliveryWorkerRequest(BaseModel):
    worker_id: str = Field(default="webhook-delivery", min_length=1, max_length=200)
    lease_seconds: int = Field(default=120, ge=1, le=3600)


@router.post("/connections/webhooks/workers/run-next")
def run_next_delivery(body: DeliveryWorkerRequest, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    """Attempt the next due delivery in a project where the caller may `execute`
    (job type `webhook.deliver` for the worker daemon)."""
    from . import tenancy, worker_control
    worker_control.effective_worker_job_types(db, principal, body.worker_id, ["webhook.deliver"])
    projects = tenancy.accessible_project_ids(db, principal, "execute")
    done = deliver_due(db, limit=1, projects=projects)
    if not done:
        return {"claimed": False}
    row = db.query(WhDelivery).filter(WhDelivery.id == done[0]["id"], WhDelivery.project_id == done[0]["project_id"]).one()
    return {"claimed": True, "delivery": _reader_deliveries(db, principal, [row])[0]}


@router.get("/connections/webhooks/{webhook_id}/deliveries")
def list_deliveries(webhook_id: str, status: Optional[str] = None, limit: int = Query(100, ge=1, le=500),
                    db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    """A webhook's deliveries, newest first, each with its status and every attempt."""
    wh = _get_webhook(db, webhook_id, principal, "view")
    if status is not None and status not in DELIVERY_STATUSES:
        raise HTTPException(status_code=422, detail=f"status must be one of {list(DELIVERY_STATUSES)}")
    query = db.query(WhDelivery).filter(WhDelivery.project_id == wh.project_id, WhDelivery.webhook_id == webhook_id)
    if status is not None:
        query = query.filter(WhDelivery.status == status)
    rows = query.order_by(WhDelivery.created_at.desc(), WhDelivery.id.desc()).limit(limit).all()
    return {"count": len(rows), "deliveries": _reader_deliveries(db, principal, rows)}


def _delivery_for(db: Session, wh: WhWebhook, delivery_id: str) -> WhDelivery:
    row = db.query(WhDelivery).filter(
        WhDelivery.id == delivery_id, WhDelivery.project_id == wh.project_id, WhDelivery.webhook_id == wh.id,
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Delivery '{delivery_id}' not found")
    return row


@router.get("/connections/webhooks/{webhook_id}/deliveries/{delivery_id}")
def get_delivery(webhook_id: str, delivery_id: str, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    wh = _get_webhook(db, webhook_id, principal, "view")
    return _reader_deliveries(db, principal, [_delivery_for(db, wh, delivery_id)])[0]


@router.post("/connections/webhooks/{webhook_id}/deliveries/{delivery_id}/redeliver")
def redeliver(webhook_id: str, delivery_id: str, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    """Put a dead letter back to pending with a fresh set of attempts (same delivery id, so a
    receiver that deduplicates still can), and try it once now."""
    wh = _get_webhook(db, webhook_id, principal, "edit")
    row = _delivery_for(db, wh, delivery_id)
    if row.status != "dead_letter":
        raise HTTPException(status_code=409, detail="Only a dead-lettered delivery can be redelivered")
    now = _now()
    row.status = "pending"
    row.attempts = 0
    row.max_attempts = max_attempts()
    row.next_attempt_at = now
    row.lease_expires_at = None
    row.updated_at = now
    _audit(db, "webhooks.delivery.redelivered", "webhook", webhook_id,
           {"delivery_id": delivery_id, "project_id": wh.project_id}, actor=semantic_scope.principal_id(principal))
    from . import action_outbox
    action_outbox.settle_for_delivery(db, row, now=now)  # a dead-lettered action is owed again
    db.commit()
    attempt_inline(db, [delivery_id])
    return _reader_deliveries(db, principal, [_delivery_for(db, wh, delivery_id)])[0]


@router.post("/connections/webhooks/{webhook_id}/ping")
def ping_webhook(webhook_id: str, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    """Send a live webhook a signed `webhook.ping`, to check a receiver end to end."""
    wh = _get_webhook(db, webhook_id, principal, "execute")
    if not wh.live:
        raise HTTPException(status_code=409, detail="Only a live webhook can be pinged")
    row = enqueue_delivery(db, wh, "webhook.ping", {"message": "ping"}, source="ping",
                           source_id=semantic_scope.principal_id(principal))
    delivery_id = row.id
    db.commit()
    attempt_inline(db, [delivery_id])
    return _delivery_dict(_delivery_for(db, wh, delivery_id))


# ---------------------------------------------------------------------------
# Invoke (writeback)
# ---------------------------------------------------------------------------

def _live_writeback(wh: WhWebhook, exec_id: str, request_payload: Dict[str, Any], now: int) -> Dict[str, Any]:
    """A live writeback: one signed POST, answered in the shape of `mock_response`
    ({status, body, fail?, error?}) so the rest of the invoke path is shared. Not retried: a
    writeback's failure is returned to its caller, who rolls back."""
    data = {"request": request_payload}
    envelope = json.dumps({"id": exec_id, "event": "webhook.writeback", "project_id": wh.project_id,
                           "webhook_id": wh.id, "created_at": now, "data": data},
                          sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    try:
        response = _post_signed(wh, exec_id, "webhook.writeback", envelope, now,
                                _env_int("WEBHOOK_TIMEOUT_SECONDS", 10, 1, 60))
    except ValueError as exc:
        return {"status": 502, "body": {}, "fail": True, "error": str(exc)}
    except OSError as exc:
        return {"status": 502, "body": {}, "fail": True, "error": f"{type(exc).__name__}: {exc}"[:300]}
    if response.truncated:
        return {"status": 502, "body": {}, "fail": True,
                "error": f"The receiver's answer is larger than {_max_response_bytes()} bytes (WEBHOOK_MAX_RESPONSE_BYTES)"}
    try:
        parsed = json.loads(response.content.decode("utf-8"))
    except ValueError:
        parsed = {"text": response.content.decode("utf-8", "replace")[:RESPONSE_EXCERPT_CHARS]}
    ok = 200 <= response.status_code < 300
    return {"status": response.status_code, "body": parsed, "fail": not ok,
            **({} if ok else {"error": f"HTTP {response.status_code}"})}


@router.post("/connections/webhooks/{webhook_id}/invoke")
def invoke_webhook(webhook_id: str, body: WebhookInvoke, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    """Writeback invoke: failures are BLOCKING (return 422 so the caller rolls back)."""
    body = body.model_copy(update={"actor": production_auth.acting_as(principal, body.actor)})
    wh = _get_webhook(db, webhook_id, principal, "execute")
    _validate_required_params(wh, body.parameters)

    # Idempotency: if this key already succeeded, return the cached execution.
    if body.idempotency_key:
        cached = (
            db.query(WhExecution)
            .filter(
                WhExecution.webhook_id == webhook_id,
                WhExecution.idempotency_key == body.idempotency_key,
                WhExecution.status == "success",
            )
            .first()
        )
        if cached:
            return {
                "status": "success",
                "cached": True,
                "execution_id": cached.id,
                "response_status": cached.response_status,
                "extracted_outputs": cached.extracted_outputs,
            }

    request_payload = _build_request(wh, body.parameters)
    cred_status = _credential_status_for_source(db, wh.source_id, wh.project_id)
    exec_id = uuid.uuid4().hex
    now = _now()
    if wh.live:
        mock = _live_writeback(wh, exec_id, request_payload, now)
    else:
        mock = wh.mock_response or {}
    resp_status = mock.get("status", 200)
    resp_body = mock.get("body", {})
    failed = bool(mock.get("fail"))

    if failed:
        execution = WhExecution(
            id=exec_id,
            project_id=wh.project_id,
            webhook_id=webhook_id,
            request_payload=request_payload,
            response_payload=mock,
            response_status=resp_status if isinstance(resp_status, int) else 500,
            status="failed",
            extracted_outputs={},
            idempotency_key=body.idempotency_key,
            actor=body.actor,
            created_at=now,
        )
        db.add(execution)
        _audit(db, "webhooks.webhook.invoked", "webhook", webhook_id,
               {"status": "failed", "mode": "writeback"}, actor=body.actor)
        db.commit()
        raise HTTPException(
            status_code=422,
            detail={
                "status": "failed",
                "execution_id": exec_id,
                "response_status": execution.response_status,
                "message": "Webhook reported failure; rollback ontology writeback.",
                "needs_refresh": cred_status["needs_refresh"],
            },
        )

    extracted = _extract_outputs(wh, resp_body)
    execution = WhExecution(
        id=exec_id,
        project_id=wh.project_id,
        webhook_id=webhook_id,
        request_payload=request_payload,
        response_payload=mock,
        response_status=resp_status if isinstance(resp_status, int) else 200,
        status="success",
        extracted_outputs=extracted,
        idempotency_key=body.idempotency_key,
        actor=body.actor,
        created_at=now,
    )
    db.add(execution)
    _audit(db, "webhooks.webhook.invoked", "webhook", webhook_id,
           {"status": "success", "mode": "writeback"}, actor=body.actor)
    db.commit()
    return {
        "status": "success",
        "cached": False,
        "execution_id": exec_id,
        "response_status": execution.response_status,
        "extracted_outputs": extracted,
        "needs_refresh": cred_status["needs_refresh"],
    }


# ---------------------------------------------------------------------------
# Side-effect invoke (non-blocking, batch)
# ---------------------------------------------------------------------------

@router.post("/connections/webhooks/{webhook_id}/invoke-side-effect")
def invoke_side_effect(webhook_id: str, body: WebhookSideEffectInvoke, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    """Side-effect invoke: failures are NON-BLOCKING; always return 200.

    Supports a batch list of parameter sets -> one WhExecution each.
    """
    body = body.model_copy(update={"actor": production_auth.acting_as(principal, body.actor)})
    wh = _get_webhook(db, webhook_id, principal, "execute")
    cred_status = _credential_status_for_source(db, wh.source_id, wh.project_id)
    param_sets = body.parameter_sets if body.parameter_sets else [{}]
    results: List[Dict[str, Any]] = []
    now = _now()
    queued: List[str] = []

    for params in param_sets:
        # Validate required params; a missing param logs a failed execution (non-blocking).
        required = _required_param_names(wh.input_parameters)
        missing = [name for name in required if name not in params]
        request_payload = _build_request(wh, params)
        exec_id = uuid.uuid4().hex
        mock = wh.mock_response or {}
        resp_status = mock.get("status", 200)
        resp_body = mock.get("body", {})

        if missing:
            execution = WhExecution(
                id=exec_id, project_id=wh.project_id, webhook_id=webhook_id, request_payload=request_payload,
                response_payload={"error": f"missing required parameters: {missing}"},
                response_status=422, status="failed", extracted_outputs={},
                idempotency_key=None, actor=body.actor, created_at=now,
            )
            db.add(execution)
            results.append({"execution_id": exec_id, "status": "failed",
                            "error": f"missing required parameters: {missing}"})
            continue

        if wh.live:
            # A live side effect is owed, not awaited: it is queued, tried once below, and
            # retried with backoff by the delivery worker until it lands or dead-letters.
            delivery = enqueue_delivery(db, wh, "webhook.side_effect", {"request": request_payload},
                                        source="side_effect_invoke", source_id=body.actor, now=now)
            queued.append(delivery.id)
            results.append({"delivery_id": delivery.id, "status": "queued"})
            continue

        failed = bool(mock.get("fail"))
        if failed:
            execution = WhExecution(
                id=exec_id, project_id=wh.project_id, webhook_id=webhook_id, request_payload=request_payload,
                response_payload=mock,
                response_status=resp_status if isinstance(resp_status, int) else 500,
                status="failed", extracted_outputs={}, idempotency_key=None,
                actor=body.actor, created_at=now,
            )
            db.add(execution)
            results.append({"execution_id": exec_id, "status": "failed"})
        else:
            extracted = _extract_outputs(wh, resp_body)
            execution = WhExecution(
                id=exec_id, project_id=wh.project_id, webhook_id=webhook_id, request_payload=request_payload,
                response_payload=mock,
                response_status=resp_status if isinstance(resp_status, int) else 200,
                status="success", extracted_outputs=extracted, idempotency_key=None,
                actor=body.actor, created_at=now,
            )
            db.add(execution)
            results.append({"execution_id": exec_id, "status": "success",
                            "extracted_outputs": extracted})

    _audit(db, "webhooks.webhook.invoked", "webhook", webhook_id,
           {"mode": "side_effect", "count": len(results)}, actor=body.actor)
    db.commit()
    if queued:
        sent = {item["id"]: item["status"] for item in attempt_inline(db, queued)}
        for result in results:
            if result.get("delivery_id") in sent:
                result["status"] = "success" if sent[result["delivery_id"]] == "delivered" else "queued"
    out = {
        "mode": "side_effect",
        "count": len(results),
        "succeeded": sum(1 for r in results if r["status"] == "success"),
        "failed": sum(1 for r in results if r["status"] == "failed"),
        "results": results,
        "needs_refresh": cred_status["needs_refresh"],
    }
    if wh.live:
        out["queued"] = sum(1 for r in results if r["status"] == "queued")
    return out


# ---------------------------------------------------------------------------
# Test / dry-run (stores nothing)
# ---------------------------------------------------------------------------

@router.post("/connections/webhooks/{webhook_id}/test")
def test_webhook(webhook_id: str, body: WebhookInvoke, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("execute"))):
    """Dry-run: build + return request preview + mock response + extracted outputs.

    Does NOT store a WhExecution.
    """
    wh = _get_webhook(db, webhook_id, principal, "execute")
    _validate_required_params(wh, body.parameters)
    request_payload = _build_request(wh, body.parameters)
    mock = wh.mock_response or {}
    resp_body = mock.get("body", {})
    failed = bool(mock.get("fail"))
    extracted = {} if failed else _extract_outputs(wh, resp_body)
    return {
        "dry_run": True,
        "request_preview": request_payload,
        "mock_response": mock,
        "would_fail": failed,
        "extracted_outputs": extracted,
    }


# ---------------------------------------------------------------------------
# Executions log
# ---------------------------------------------------------------------------

@router.get("/connections/webhooks/{webhook_id}/executions", response_model=List[ExecutionRead])
def list_executions(webhook_id: str, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    wh = _get_webhook(db, webhook_id, principal)
    rows = (
        db.query(WhExecution)
        .filter(WhExecution.project_id == wh.project_id, WhExecution.webhook_id == webhook_id)
        .order_by(WhExecution.created_at)
        .all()
    )
    # The request was built from the caller's parameters; a reader without `view_sensitive`, in a
    # project with sensitive properties, sees `***` wherever a parameter filled it, as in the
    # delivery reads. What was sent and what is stored are unchanged.
    from . import property_masking

    reader = semantic_scope.effective_principal(principal)
    if property_masking.can_view_sensitive(reader) or property_masking.for_principal(
            db, reader, project_ids=[wh.project_id]).empty:
        return rows
    shown = []
    for row in rows:
        item = ExecutionRead.model_validate(row).model_dump()
        item["request_payload"] = _masked_side_effect_request(wh, row.request_payload or {})
        shown.append(item)
    return shown


# ---------------------------------------------------------------------------
# Outbound applications
# ---------------------------------------------------------------------------

@router.post("/outbound-applications", response_model=OutboundAppRead)
def create_outbound_app(body: OutboundAppCreate, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("administer"))):
    semantic_scope.assert_project(db, principal, body.project_id, "administer")
    app_id = body.id or uuid.uuid4().hex
    if db.query(WhOutboundApp).filter(WhOutboundApp.id == app_id).first():
        raise HTTPException(status_code=400, detail="OutboundApp already exists")
    row = WhOutboundApp(
        id=app_id,
        project_id=body.project_id,
        display_name=body.display_name,
        client_id=body.client_id,
        client_secret=body.client_secret,
        token_endpoint=body.token_endpoint,
        scopes=body.scopes,
        created_at=_now(),
    )
    db.add(row)
    _audit(db, "webhooks.outbound_app.created", "outbound_app", app_id,
           {"display_name": body.display_name}, actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(row)
    return row


@router.get("/outbound-applications", response_model=List[OutboundAppRead])
def list_outbound_apps(db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("administer"))):
    return semantic_scope.accessible_query(db, principal, WhOutboundApp, "administer").order_by(WhOutboundApp.created_at).all()


# ---------------------------------------------------------------------------
# Credentials / OAuth
# ---------------------------------------------------------------------------

@router.post("/connections/sources/{source_id}/credentials")
def create_credential(source_id: str, body: CredentialCreate, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("administer"))):
    semantic_scope.assert_project(db, principal, body.project_id, "administer")
    _validate_source_project(db, source_id, body.project_id)
    if body.credential_type not in CREDENTIAL_TYPES:
        raise HTTPException(status_code=422,
                            detail=f"credential_type must be one of {sorted(CREDENTIAL_TYPES)}")
    cred_id = body.id or uuid.uuid4().hex
    if db.query(WhCredential).filter(WhCredential.id == cred_id).first():
        raise HTTPException(status_code=400, detail="Credential already exists")
    row = WhCredential(
        id=cred_id,
        project_id=body.project_id,
        source_id=source_id,
        credential_type=body.credential_type,
        token=body.token,
        expires_at=body.expires_at,
        created_at=_now(),
    )
    db.add(row)
    _audit(db, "webhooks.credential.created", "credential", cred_id,
           {"source_id": source_id, "credential_type": body.credential_type}, actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(row)
    expired = row.expires_at is not None and row.expires_at <= _now()
    return {
        "id": cred_id,
        "project_id": row.project_id,
        "source_id": source_id,
        "credential_type": row.credential_type,
        "expires_at": row.expires_at,
        "expired": expired,
        "needs_refresh": expired,
    }


@router.post("/connections/webhooks/{webhook_id}/authorize")
def authorize_webhook(webhook_id: str, body: AuthorizeRequest, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("administer"))):
    """Simulate an OAuth2 code -> token exchange against a WhOutboundApp.

    Deterministic: token = sha256(client_secret + code). Stores a WhCredential
    (oauth2) for the webhook's source (or the supplied source_id).
    """
    wh = _get_webhook(db, webhook_id, principal, "administer")
    app = db.query(WhOutboundApp).filter(WhOutboundApp.id == body.outbound_app_id, WhOutboundApp.project_id == wh.project_id).first()
    if not app:
        raise HTTPException(status_code=404,
                            detail=f"OutboundApp '{body.outbound_app_id}' not found")
    source_id = body.source_id or wh.source_id
    if not source_id:
        raise HTTPException(status_code=422,
                            detail="No source_id available to bind the credential to")
    _validate_source_project(db, source_id, wh.project_id)

    token = hashlib.sha256((app.client_secret + body.code).encode("utf-8")).hexdigest()
    now = _now()
    ttl = body.ttl_seconds if body.ttl_seconds is not None else 3600
    expires_at = now + ttl
    cred_id = uuid.uuid4().hex
    row = WhCredential(
        id=cred_id,
        project_id=wh.project_id,
        source_id=source_id,
        credential_type="oauth2",
        token=token,
        expires_at=expires_at,
        created_at=now,
    )
    db.add(row)
    _audit(db, "webhooks.webhook.authorized", "webhook", webhook_id,
           {"outbound_app_id": app.id, "source_id": source_id}, actor=semantic_scope.principal_id(principal))
    db.commit()
    return {
        "credential_id": cred_id,
        "source_id": source_id,
        "token": token,
        "expires_at": expires_at,
        "expired": False,
        "needs_refresh": False,
    }


# ---------------------------------------------------------------------------
# Inbound listeners
# ---------------------------------------------------------------------------

@router.post("/listeners", response_model=ListenerRead)
def create_listener(body: ListenerCreate, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("edit"))):
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    if body.auth_type not in LISTENER_AUTH_TYPES:
        raise HTTPException(status_code=422,
                            detail=f"auth_type must be one of {sorted(LISTENER_AUTH_TYPES)}")
    if body.auth_type != "none" and not body.auth_secret:
        raise HTTPException(status_code=422,
                            detail=f"auth_secret is required for auth_type '{body.auth_type}'")
    if body.auth_type == "none" and not principal.allows("administer"):
        # An unauthenticated listener is a public write endpoint into a project's
        # data. It stays possible -- some senders genuinely cannot sign -- but it
        # is not something an editor should be able to stand up as a side effect
        # of ordinary work.
        raise HTTPException(
            status_code=403,
            detail=("auth_type 'none' creates a listener that accepts unauthenticated "
                    "writes into this project and requires the 'administer' permission"))
    if body.target_asset_id:
        asset = semantic_scope.asset_for(db, principal, body.target_asset_id, "edit")
        if asset.project_id != body.project_id:
            raise HTTPException(status_code=422, detail="Listener target asset must belong to the same project")
    listener_id = body.id or uuid.uuid4().hex
    if db.query(WhListener).filter(WhListener.id == listener_id).first():
        raise HTTPException(status_code=400, detail="Listener already exists")
    row = WhListener(
        id=listener_id,
        project_id=body.project_id,
        display_name=body.display_name,
        auth_type=body.auth_type,
        auth_secret=body.auth_secret,
        target_asset_id=body.target_asset_id,
        event_schema=body.event_schema,
        created_at=_now(),
    )
    db.add(row)
    _audit(db, "webhooks.listener.created", "listener", listener_id,
           {"display_name": body.display_name, "auth_type": body.auth_type}, actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(row)
    return row


@router.get("/listeners", response_model=List[ListenerRead])
def list_listeners(db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    return semantic_scope.accessible_query(db, principal, WhListener).order_by(WhListener.created_at).all()


@router.get("/listeners/{listener_id}", response_model=ListenerRead)
def get_listener(listener_id: str, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    return semantic_scope.owned_row(db, principal, WhListener, listener_id, "view", "Listener")


def _check_listener_auth(listener: WhListener, headers: Dict[str, str], body_bytes: bytes) -> bool:
    auth_type = listener.auth_type
    # normalize header keys to lower-case
    lh = {k.lower(): v for k, v in headers.items()}
    if auth_type == "none":
        return True
    # A type that authenticates with a secret, and has none, authenticates nothing. The
    # comparisons below read a missing secret as "", so a bearer or api_key listener
    # without one accepted a request that sent no credential, and an hmac one accepted
    # sha256("" + body), which anyone can compute. A snapshot restore produces exactly
    # these rows -- it nulls every secret and reports `rebind_required` -- so a restored
    # listener was open to anyone until rebound (R15 of GOAL_REPAIR_2026-08-23).
    secret = listener.auth_secret
    if not secret:
        return False
    if auth_type == "hmac":
        provided = lh.get("x-signature", "")
        expected = hmac_signature(secret, body_bytes)
        return hmac.compare_digest(provided, expected)
    if auth_type == "bearer":
        provided = lh.get("authorization", "")
        # accept either "Bearer <secret>" or the raw secret
        if provided.lower().startswith("bearer "):
            provided = provided[7:]
        return hmac.compare_digest(provided, secret)
    if auth_type == "api_key":
        provided = lh.get("x-api-key", "")
        return hmac.compare_digest(provided, secret)
    return False


@router.post("/listeners/{listener_id}/events")
async def receive_listener_event(listener_id: str, request: Request, db: Session = Depends(get_db)):
    """Inbound endpoint.

    - auth fail   -> 401 + WhListenerEvent(auth_error)
    - schema fail -> 202 + WhListenerEvent(validation_error)  [accept-for-retry, no mutation]
    - success     -> 200 + append payload to target DataAsset.records + event(persisted)
    """
    listener = db.query(WhListener).filter(WhListener.id == listener_id).first()
    if not listener:
        raise HTTPException(status_code=404, detail=f"Listener '{listener_id}' not found")

    body_bytes = await request.body()
    try:
        payload = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {"_raw": payload}

    headers = {k: v for k, v in request.headers.items()}
    now = _now()
    event_id = uuid.uuid4().hex

    # 1. Auth validation
    auth_valid = _check_listener_auth(listener, headers, body_bytes)
    if not auth_valid:
        event = WhListenerEvent(
            id=event_id, project_id=listener.project_id, listener_id=listener_id, raw_payload=payload,
            auth_valid=False, processing_status="auth_error",
            error_message="authentication failed", created_at=now,
        )
        db.add(event)
        db.commit()
        raise HTTPException(status_code=401, detail={
            "processing_status": "auth_error", "event_id": event_id,
            "message": "authentication failed",
        })

    # 2. Schema validation
    required_keys = _required_event_keys(listener.event_schema)
    missing = [k for k in required_keys if k not in payload]
    if missing:
        event = WhListenerEvent(
            id=event_id, project_id=listener.project_id, listener_id=listener_id, raw_payload=payload,
            auth_valid=True, processing_status="validation_error",
            error_message=f"missing required keys: {missing}", created_at=now,
        )
        db.add(event)
        db.commit()
        # 202 Accepted-for-retry; do NOT modify the asset.
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=202, content={
            "processing_status": "validation_error", "event_id": event_id,
            "missing_keys": missing,
        })

    # 3. Success -> append to target DataAsset.records
    appended = False
    if listener.target_asset_id:
        asset = db.query(models.DataAsset).filter(
            models.DataAsset.id == listener.target_asset_id,
            models.DataAsset.project_id == listener.project_id,
        ).first()
        if asset:
            records = list(asset.records or [])
            records.append(payload)
            asset.records = records
            asset.updated_at = now
            appended = True

    event = WhListenerEvent(
        id=event_id, project_id=listener.project_id, listener_id=listener_id, raw_payload=payload,
        auth_valid=True, processing_status="persisted",
        error_message=None, created_at=now,
    )
    db.add(event)
    _audit(db, "webhooks.listener.event_persisted", "listener", listener_id,
           {"event_id": event_id, "appended": appended})
    db.commit()
    return {
        "processing_status": "persisted",
        "event_id": event_id,
        "appended": appended,
        "target_asset_id": listener.target_asset_id,
    }


@router.get("/listeners/{listener_id}/events", response_model=List[ListenerEventRead])
def list_listener_events(listener_id: str, db: Session = Depends(get_db), principal: production_auth.Principal = Depends(production_auth.require_permission("view"))):
    listener = semantic_scope.owned_row(db, principal, WhListener, listener_id, "view", "Listener")
    return (
        db.query(WhListenerEvent)
        .filter(WhListenerEvent.project_id == listener.project_id, WhListenerEvent.listener_id == listener_id)
        .order_by(WhListenerEvent.created_at)
        .all()
    )
