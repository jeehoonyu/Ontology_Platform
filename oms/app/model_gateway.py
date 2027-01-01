"""Provider-neutral, governed model inference gateway.

External calls are disabled unless a provider explicitly enables them and references
an environment-backed secret. Deterministic inference remains the default for local
deployments, tests, and recovery rehearsals.
"""

from __future__ import annotations

import hashlib
import fnmatch
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Protocol

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Integer, JSON, String, UniqueConstraint
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import model_recordings, models, outbound_guard, property_masking, semantic_scope, tenancy
from .database import Base, get_db
from .production_auth import Principal, require_permission
from .runtime import create_audit_log


router = APIRouter(tags=["model-gateway"])


class ModelGatewayProvider(Base):
    __tablename__ = "model_gateway_providers"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    provider_type: Mapped[str] = mapped_column(String, nullable=False, index=True)
    base_url: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    secret_ref: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    allowed_models: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    policy: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    configuration: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String, nullable=False, index=True)
    created_at: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[int] = mapped_column(Integer, nullable=False)


class ModelGatewayRun(Base):
    __tablename__ = "model_gateway_runs"
    __table_args__ = (
        UniqueConstraint("project_id", "provider_id", "created_by", "idempotency_key", name="uq_model_gateway_run_idempotency"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    provider_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    model_name: Mapped[str] = mapped_column(String, nullable=False, index=True)
    status: Mapped[str] = mapped_column(String, nullable=False, index=True)
    request_hash: Mapped[str] = mapped_column(String, nullable=False, index=True)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    input_summary: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    output: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    usage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    policy_decision: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    trace: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    evidence: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    error: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_by: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[int] = mapped_column(Integer, nullable=False)
    completed_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class ProviderCreate(BaseModel):
    id: Optional[str] = None
    project_id: str = "default"
    display_name: str = Field(min_length=1, max_length=200)
    provider_type: str = Field(default="deterministic", pattern="^(deterministic|openai_compatible|local_http|scripted|replay)$")
    base_url: Optional[str] = None
    secret_ref: Optional[str] = None
    allowed_models: List[str] = Field(default_factory=list)
    policy: Dict[str, Any] = Field(default_factory=dict)
    configuration: Dict[str, Any] = Field(default_factory=dict)


class GatewayMessage(BaseModel):
    role: str = Field(pattern="^(system|user|assistant|tool)$")
    content: str = Field(max_length=200_000)


class OntologyObjectReference(BaseModel):
    object_type_id: str
    object_id: str
    fields: List[str] = Field(default_factory=list)


class GatewayInferenceRequest(BaseModel):
    project_id: str = "default"
    provider_id: str
    model_name: str
    messages: List[GatewayMessage] = Field(min_length=1, max_length=100)
    ontology_objects: List[OntologyObjectReference] = Field(default_factory=list, max_length=100)
    response_schema: Dict[str, Any] = Field(default_factory=dict)
    parameters: Dict[str, Any] = Field(default_factory=dict)
    proposed_action_type_id: Optional[str] = None
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=200)


class ModelAdapter(Protocol):
    def infer(self, provider: ModelGatewayProvider, request: GatewayInferenceRequest, context: List[Dict[str, Any]]) -> Dict[str, Any]: ...


class DeterministicAdapter:
    def infer(self, provider: ModelGatewayProvider, request: GatewayInferenceRequest, context: List[Dict[str, Any]]) -> Dict[str, Any]:
        user_text = "\n".join(message.content for message in request.messages if message.role == "user")
        digest = hashlib.sha256(json.dumps({
            "model": request.model_name,
            "messages": [message.model_dump() for message in request.messages],
            "context": context,
            "parameters": request.parameters,
        }, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        object_count = len(context)
        content = f"Deterministic analysis {digest[:12]}: reviewed {object_count} governed ontology object(s)."
        if user_text:
            content += f" Request focus: {user_text[:240]}"
        structured = {"summary": content, "confidence": round(0.55 + int(digest[:2], 16) / 2550, 3), "evidence_count": object_count}
        if request.response_schema:
            structured["response_schema_applied"] = True
        return {
            "content": content,
            "structured_output": structured,
            "usage": {"input_units": sum(len(message.content) for message in request.messages), "output_units": len(content), "estimated_cost_usd": 0.0},
            "provider_trace": {"adapter": "deterministic", "digest": digest},
        }


def _allowed_model_host(hostname: str) -> bool:
    allowlist = [value.strip().lower() for value in os.getenv("MODEL_GATEWAY_ALLOWED_HOSTS", "").split(",") if value.strip()]
    if os.getenv("APP_ENV", "development").lower() == "production" and not allowlist:
        return False
    return not allowlist or any(fnmatch.fnmatch(hostname.lower(), pattern) for pattern in allowlist)


def _validate_model_url(url: str, *, resolve: bool = True) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise RuntimeError("Model provider URL must use http or https")
    if parsed.username or parsed.password:
        raise RuntimeError("Credentials must not be embedded in model provider URLs")
    if not _allowed_model_host(parsed.hostname):
        raise RuntimeError("Model provider host is not in MODEL_GATEWAY_ALLOWED_HOSTS")
    if not resolve:
        return
    allow_private = _model_private_allowed()
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)}
    except socket.gaierror as exc:
        raise RuntimeError("Model provider host could not be resolved") from exc
    # Only globally routable addresses (`outbound_guard.address_allowed`): a list of bad ranges
    # let 100.64.0.0/10 and others through. The connection itself is pinned to checked
    # addresses by `_model_opener`, so the name cannot resolve differently in between.
    if not all(outbound_guard.address_allowed(address, allow_private) for address in addresses):
        raise RuntimeError(MODEL_PRIVATE_REFUSAL)


MODEL_PRIVATE_REFUSAL = "Private or local model provider addresses are disabled"


def _model_private_allowed() -> bool:
    return os.getenv("MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS", "false").lower() in {"1", "true", "yes"}


def _model_opener() -> urllib.request.OpenerDirector:
    """The opener for every provider and model endpoint call: same-host redirects only, and
    each connection made to an address checked when it is made (see `outbound_guard`)."""
    return outbound_guard.opener(_model_private_allowed(), MODEL_PRIVATE_REFUSAL, _SafeModelRedirectHandler())


class _SafeModelRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_model_url(newurl)
        source = urllib.parse.urlsplit(req.full_url)
        target = urllib.parse.urlsplit(newurl)
        if source.hostname != target.hostname or (source.scheme == "https" and target.scheme != "https"):
            raise RuntimeError("Cross-host and HTTPS-downgrade model provider redirects are disabled")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class OpenAICompatibleAdapter:
    """An OpenAI-shaped chat request, sent to the provider's endpoint or, for a scripted or replay
    provider, answered by `ask_model` without leaving the gateway."""

    def __init__(self, db: Optional[Session] = None):
        self.db = db

    def infer(self, provider: ModelGatewayProvider, request: GatewayInferenceRequest, context: List[Dict[str, Any]]) -> Dict[str, Any]:
        token = None
        if provider.provider_type not in model_recordings.LOCAL_MODEL_TYPES:
            if not bool((provider.configuration or {}).get("external_calls_enabled")):
                raise RuntimeError("External model calls are disabled for this provider")
            if not provider.base_url:
                raise RuntimeError("Provider base_url is required")
            secret_name = provider.secret_ref or ""
            token = os.getenv(secret_name) if secret_name else None
            if not token:
                raise RuntimeError("Configured provider secret reference is unavailable")
        context_message = {
            "role": "system",
            "content": "Governed ontology context:\n" + json.dumps(context, sort_keys=True, default=str),
        }
        payload = {
            "model": request.model_name,
            "messages": [context_message, *[message.model_dump() for message in request.messages]],
            **{key: value for key, value in request.parameters.items() if key in {"temperature", "max_tokens", "top_p", "seed"}},
        }
        if request.response_schema:
            payload["response_format"] = {"type": "json_schema", "json_schema": request.response_schema}
        if provider.provider_type in model_recordings.LOCAL_MODEL_TYPES or model_recordings.records(provider):
            # Scripted, replayed or recorded: through `ask_model`, which keeps the exchange.
            result = ask_model(self.db, provider, payload)
        else:
            body = json.dumps(payload).encode("utf-8")
            endpoint = provider.base_url.rstrip("/")
            if not endpoint.endswith("/chat/completions"):
                endpoint += "/chat/completions"
            _validate_model_url(endpoint)
            http_request = urllib.request.Request(
                endpoint,
                data=body,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                method="POST",
            )
            timeout = max(1, min(int((provider.configuration or {}).get("timeout_seconds", 60)), 300))
            try:
                with _model_opener().open(http_request, timeout=timeout) as response:
                    result = json.loads(response.read().decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"Provider request failed: {exc}") from exc
        choices = result.get("choices") or []
        content = (((choices[0] if choices else {}).get("message") or {}).get("content") or "")
        return {
            "content": content,
            "structured_output": {},
            "usage": result.get("usage") or {},
            "provider_trace": {"adapter": provider.provider_type, "request_id": result.get("id"), "finish_reason": (choices[0] if choices else {}).get("finish_reason")},
        }


def _provider_dict(row: ModelGatewayProvider) -> Dict[str, Any]:
    return {
        "id": row.id, "project_id": row.project_id, "display_name": row.display_name,
        "provider_type": row.provider_type, "base_url": row.base_url,
        "secret_ref": row.secret_ref, "secret_configured": bool(row.secret_ref and os.getenv(row.secret_ref)),
        "allowed_models": row.allowed_models or [], "policy": row.policy or {},
        "configuration": {key: value for key, value in (row.configuration or {}).items() if "secret" not in key.lower() and "token" not in key.lower()},
        "status": row.status, "created_at": row.created_at, "updated_at": row.updated_at,
        # Whether it sends requests to a model, and whether agents may ask it as a model at all
        # (scripted and replay providers answer as one without calling anything).
        "calls_out": calls_out(row), "answers_as_model": answers_as_model(row),
    }


def _run_dict(row: ModelGatewayRun) -> Dict[str, Any]:
    return {
        "id": row.id, "project_id": row.project_id, "provider_id": row.provider_id,
        "model_name": row.model_name, "status": row.status, "request_hash": row.request_hash,
        "idempotency_key": row.idempotency_key,
        "input_summary": row.input_summary or {}, "output": row.output or {}, "usage": row.usage or {},
        "policy_decision": row.policy_decision or {}, "trace": row.trace or [], "evidence": row.evidence or [],
        "error": row.error, "created_by": row.created_by, "created_at": row.created_at, "completed_at": row.completed_at,
    }


def _provider_for(db: Session, principal: Principal, provider_id: str, permission: str) -> ModelGatewayProvider:
    row = db.get(ModelGatewayProvider, provider_id)
    if not row:
        raise HTTPException(status_code=404, detail="Model gateway provider not found")
    tenancy.assert_project_permission(db, principal, row.project_id, permission)
    return row


def _policy(provider: ModelGatewayProvider, request: GatewayInferenceRequest) -> Dict[str, Any]:
    policy = provider.policy or {}
    reasons = []
    input_chars = sum(len(message.content) for message in request.messages)
    max_input_chars = int(policy.get("max_input_chars", 200_000))
    if input_chars > max_input_chars:
        reasons.append(f"Input contains {input_chars} characters; provider limit is {max_input_chars}")
    allowed_models = set(provider.allowed_models or [])
    if allowed_models and request.model_name not in allowed_models:
        reasons.append("Requested model is not in the provider allowlist")
    if provider.status != "ACTIVE":
        reasons.append("Provider is not active")
    return {
        "status": "DENY" if reasons else "ALLOW",
        "reasons": reasons,
        "input_chars": input_chars,
        "max_input_chars": max_input_chars,
        "external_call": provider.provider_type in model_recordings.RECORDING_TYPES,
        "action_mode": "PROPOSE_ONLY" if request.proposed_action_type_id else "NONE",
    }


def _ontology_context(db: Session, principal: Principal, project_id: str, refs: List[OntologyObjectReference],
                      mask: property_masking.PropertyMask) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The objects a request names, as `mask` lets its caller read them. R16 of GOAL_REPAIR.

    A field the request names outright is refused rather than masked: the caller asked for the
    value, and a context of `***` would answer a different question without saying so.
    """
    context = []
    evidence = []
    # Read the named objects and their types in batches, where each ref was one object read, one
    # type read and one permission check. The checks still run ref by ref, in `object_for`'s
    # order, so the first bad ref refuses the request with the answer it always had.
    objects = semantic_scope.rows_by_id(db, models.ObjectInstance, [ref.object_id for ref in refs])
    types = semantic_scope.rows_by_id(db, models.ObjectType, [row.object_type_id for row in objects.values()])
    permitted: set = set()
    for ref in refs:
        obj = objects.get(str(ref.object_id))
        if obj is None:
            raise HTTPException(status_code=404, detail=f"ObjectInstance '{ref.object_id}' not found")
        if obj.project_id not in permitted:
            semantic_scope.assert_project(db, principal, obj.project_id, "view")
            permitted.add(obj.project_id)
        object_type = types.get(str(obj.object_type_id))
        if not object_type or object_type.project_id != obj.project_id:
            raise HTTPException(status_code=409, detail="Object instance has an invalid cross-project type reference")
        if obj.project_id != project_id or obj.object_type_id != ref.object_type_id:
            raise HTTPException(status_code=409, detail=f"Ontology context object '{ref.object_id}' has incompatible scope")
        mask.refuse(obj.object_type_id, {"context": ref.fields})
        properties = dict(obj.properties or {})
        if ref.fields:
            properties = {field: properties.get(field) for field in ref.fields}
        context.append({"object_type_id": obj.object_type_id, "object_id": obj.id,
                        "properties": mask.properties(obj.object_type_id, properties)})
        evidence.append({"type": "ontology_object", "id": obj.id, "object_type_id": obj.object_type_id, "updated_at": obj.updated_at})
    return context, evidence


def _readable(mask: property_masking.PropertyMask, context: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{**item, "properties": mask.properties(item["object_type_id"], item["properties"])} for item in context]


def _request_hash(request: GatewayInferenceRequest, actor: str) -> str:
    payload = request.model_dump(exclude={"idempotency_key"})
    payload["actor"] = actor
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _adapter(provider: ModelGatewayProvider) -> ModelAdapter:
    if provider.provider_type == "deterministic":
        return DeterministicAdapter()
    return OpenAICompatibleAdapter()


# ---------------------------------------------------------------------------
# Embeddings (A7 of PLAN_AIP_ROUND_2026-12-25)
#
# A provider serves embeddings when its configuration names `embedding_model`. The
# deterministic provider answers with the hashed bag of tokens content sources have
# always used; an OpenAI-compatible or local HTTP provider is called at `POST /embeddings`
# under the same URL guard, secret handling and `external_calls_enabled` switch as chat.
# ---------------------------------------------------------------------------

EMBED_TEXTS_MAX = 2048            # texts one embed() call accepts
EMBED_BATCH_DEFAULT = 32          # texts per HTTP request, unless the provider sets embedding_batch_size
EMBED_BATCH_MAX = 256
EMBED_INPUT_CHARS_DEFAULT = 8000  # each text is cut to this, unless the provider sets embedding_max_input_chars
EMBED_INPUT_CHARS_MAX = 32000
EMBED_DIMENSIONS_MAX = 8192
EMBED_RESPONSE_BYTES_MAX = 64 * 1024 * 1024


class EmbeddingUnavailable(RuntimeError):
    """The provider cannot embed now: disabled, misconfigured, refused or unreachable."""


def embedding_model_of(provider: ModelGatewayProvider) -> Optional[str]:
    model = (provider.configuration or {}).get("embedding_model")
    return model.strip() if isinstance(model, str) and model.strip() else None


def embedding_key(provider: ModelGatewayProvider, model_name: str) -> str:
    """What produced a stored vector: a change of provider, model or endpoint changes it."""
    endpoint = hashlib.sha256((provider.base_url or "").encode("utf-8")).hexdigest()[:12]
    return f"{provider.id}|{provider.provider_type}|{model_name}|{endpoint}"


def embedding_provider_for_project(db: Session, project_id: Optional[str]):
    """The project's embedding provider and model, or None: the first ACTIVE provider, by id,
    whose configuration names `embedding_model`."""
    if not project_id:
        return None
    return embedding_providers_for_projects(db, [project_id]).get(project_id)


def embedding_providers_for_projects(db: Session, project_ids) -> Dict[str, tuple]:
    """embedding_provider_for_project for many projects, in one statement per 500 projects."""
    wanted = sorted({project_id for project_id in project_ids if project_id})
    found: Dict[str, tuple] = {}
    for start in range(0, len(wanted), 500):
        rows = (db.query(ModelGatewayProvider)
                .filter(ModelGatewayProvider.project_id.in_(wanted[start:start + 500]),
                        ModelGatewayProvider.status == "ACTIVE")
                .order_by(ModelGatewayProvider.project_id, ModelGatewayProvider.id).limit(5000).all())
        for row in rows:
            model = embedding_model_of(row)
            if model and row.project_id not in found:
                found[row.project_id] = (row, model)
    return found


def _embed_caps(provider: ModelGatewayProvider) -> tuple:
    configuration = provider.configuration or {}
    try:
        batch = int(configuration.get("embedding_batch_size", EMBED_BATCH_DEFAULT))
    except (TypeError, ValueError):
        batch = EMBED_BATCH_DEFAULT
    try:
        chars = int(configuration.get("embedding_max_input_chars", EMBED_INPUT_CHARS_DEFAULT))
    except (TypeError, ValueError):
        chars = EMBED_INPUT_CHARS_DEFAULT
    return max(1, min(batch, EMBED_BATCH_MAX)), max(1, min(chars, EMBED_INPUT_CHARS_MAX))


def _deterministic_embed(texts: List[str]) -> List[List[float]]:
    from .aip_content_sources import _embed as hashed_bag  # the hashed bag content sources always used

    return [hashed_bag(text) for text in texts]


def _openai_compatible_embed(provider: ModelGatewayProvider, model_name: str, texts: List[str], batch: int,
                             db: Optional[Session] = None, pending: Optional[list] = None) -> List[List[float]]:
    """Embed through the provider's `/embeddings`, or, for a replay provider, from its recordings.

    A provider that records hands each batch's exchange to its caller in `pending`, to be written
    with `write_recordings` in whichever transaction suits the caller (a read route's session
    stays read-only); without `pending` it is not kept."""
    replaying = provider.provider_type == "replay"
    if not replaying:
        if not bool((provider.configuration or {}).get("external_calls_enabled")):
            raise EmbeddingUnavailable("External model calls are disabled for this provider")
        if not provider.base_url:
            raise EmbeddingUnavailable("Provider base_url is required")
        secret_name = provider.secret_ref or ""
        token = os.getenv(secret_name) if secret_name else None
        if not token:
            raise EmbeddingUnavailable("Configured provider secret reference is unavailable")
        endpoint = provider.base_url.rstrip("/")
        if endpoint.endswith("/chat/completions"):
            endpoint = endpoint[: -len("/chat/completions")]
        if not endpoint.endswith("/embeddings"):
            endpoint += "/embeddings"
        try:
            _validate_model_url(endpoint)
        except RuntimeError as exc:
            raise EmbeddingUnavailable(str(exc)) from exc
        timeout = max(1, min(int((provider.configuration or {}).get("timeout_seconds", 60)), 300))
    vectors: List[List[float]] = []
    dimensions: Optional[int] = None
    for start in range(0, len(texts), batch):
        part = texts[start:start + batch]
        body = {"model": model_name, "input": part}
        if replaying:
            try:
                result = model_recordings.replay(db, provider, "embedding", body)
            except model_recordings.ReplayMiss as exc:
                raise EmbeddingUnavailable(str(exc)) from exc
        else:
            http_request = urllib.request.Request(
                endpoint,
                data=json.dumps(body).encode("utf-8"),
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                method="POST",
            )
            try:
                with _model_opener().open(http_request, timeout=timeout) as response:
                    raw = response.read(EMBED_RESPONSE_BYTES_MAX + 1)
                if len(raw) > EMBED_RESPONSE_BYTES_MAX:
                    raise EmbeddingUnavailable("Embedding response is larger than the gateway accepts")
                result = json.loads(raw.decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError, RuntimeError) as exc:
                if isinstance(exc, EmbeddingUnavailable):
                    raise
                # The reason names no secret: the token is only ever in the request header.
                raise EmbeddingUnavailable(f"Embedding request failed: {type(exc).__name__}") from exc
            if model_recordings.records(provider) and isinstance(result, dict) and pending is not None:
                pending.append(("embedding", body, result))
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, list) or len(data) != len(part):
            raise EmbeddingUnavailable("Embedding response does not hold one vector per input")
        ordered = sorted(data, key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0)
        for item in ordered:
            vector = item.get("embedding") if isinstance(item, dict) else None
            if (not isinstance(vector, list) or not vector or len(vector) > EMBED_DIMENSIONS_MAX
                    or not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in vector)):
                raise EmbeddingUnavailable("Embedding response holds a vector the gateway cannot use")
            if dimensions is None:
                dimensions = len(vector)
            elif len(vector) != dimensions:
                raise EmbeddingUnavailable("Embedding response mixes vector dimensions")
            vectors.append([float(value) for value in vector])
    return vectors


def embed(provider: ModelGatewayProvider, model_name: str, texts: List[str], *, db: Optional[Session] = None,
          pending: Optional[list] = None) -> List[List[float]]:
    """One vector per text, through the provider. Raises EmbeddingUnavailable; never returns the secret.

    `db` lets a replay provider read its recordings; `pending` collects a recording provider's
    exchanges for the caller to write (`write_recordings`)."""
    if provider.status != "ACTIVE":
        raise EmbeddingUnavailable("Provider is not active")
    allowed_models = set(provider.allowed_models or [])
    if allowed_models and model_name not in allowed_models:
        raise EmbeddingUnavailable("Requested embedding model is not in the provider allowlist")
    if len(texts) > EMBED_TEXTS_MAX:
        raise EmbeddingUnavailable(f"{len(texts)} texts to embed; the gateway embeds at most {EMBED_TEXTS_MAX} per call")
    if not texts:
        return []
    batch, max_chars = _embed_caps(provider)
    cut = [(text or "")[:max_chars] for text in texts]
    if provider.provider_type == "deterministic":
        return _deterministic_embed(cut)
    if provider.provider_type == "scripted":
        return [model_recordings.scripted_vector(text) for text in cut]  # hashed, not semantic
    return _openai_compatible_embed(provider, model_name, cut, batch, db=db, pending=pending)


def write_recordings(session: Session, provider: ModelGatewayProvider, pending: Optional[list]) -> None:
    """Write the exchanges `embed` collected in `pending` (see `model_recordings.save`)."""
    for kind, payload, response in pending or []:
        model_recordings.save(session, provider, kind, payload, response)


class EmbeddingNotPermitted(EmbeddingUnavailable):
    """The caller may read, but not have this provider called for them (no `execute`)."""


def may_embed(db: Session, principal: Any, provider: ModelGatewayProvider) -> bool:
    """Whether a provider may embed on `principal`'s behalf (review finding 5).

    The deterministic, scripted and replay providers call nothing and spend nothing, so any reader
    may use them. Any
    other provider sends text out with the provider's secret: that is running a model, so it
    needs `execute` in the provider's project, as inference does; a view-only caller gets the
    scoring used when a project has no embedding provider."""
    if provider.provider_type == "deterministic" or provider.provider_type in model_recordings.LOCAL_MODEL_TYPES:
        return True
    try:
        semantic_scope.assert_project(db, principal, provider.project_id, "execute")
    except HTTPException:
        return False
    return True


def _record_embedding_run(db: Session, principal: Any, provider: ModelGatewayProvider, model_name: str,
                          texts: List[str], purpose: str, status: str, error: Optional[str],
                          recordings: Optional[list] = None) -> None:
    """One `ModelGatewayRun` per embedding call, written in its own short transaction so a read
    route's session stays read-only and the record survives the caller's rollback. The exchanges
    a recording provider made (`recordings`) are written with it."""
    now = int(time.time())
    run_id = f"model_run_{uuid.uuid4().hex}"
    # Not a digest of the texts: a reader of the project's runs could hash a guess (a name, a
    # salary in a query) and confirm it. The run's own id makes every hash unique and says nothing
    # of what was embedded (F1, PLAN_EVALS_ROUND_2026-12-28); nothing looks an embedding run up by it.
    digest = hashlib.sha256(json.dumps([run_id, provider.id, model_name, len(texts)]).encode("utf-8")).hexdigest()
    with Session(bind=db.get_bind()) as writer:
        writer.add(ModelGatewayRun(
            id=run_id, project_id=provider.project_id, provider_id=provider.id,
            model_name=model_name, status=status, request_hash=digest, idempotency_key=None,
            input_summary={"kind": "embedding", "purpose": purpose, "texts": len(texts),
                           "input_chars": sum(len(text or "") for text in texts)},
            output={"vectors": len(texts)} if status == "SUCCEEDED" else {}, usage={},
            policy_decision={"status": "ALLOW", "kind": "embedding"},
            trace=[{"step": "embedding", "purpose": purpose, "at": now}], evidence=[], error=error,
            created_by=semantic_scope.principal_id(principal), created_at=now, completed_at=now,
        ))
        write_recordings(writer, provider, recordings)
        writer.commit()


def embed_as(db: Session, principal: Any, provider: ModelGatewayProvider, model_name: str, texts: List[str],
             purpose: str) -> List[List[float]]:
    """`embed` on a caller's behalf: refused (EmbeddingNotPermitted) without `may_embed`, and,
    for a provider that calls out, recorded as a run whether it succeeds or fails."""
    if not may_embed(db, principal, provider):
        raise EmbeddingNotPermitted("Embedding with this project's model needs execute in the project")
    if not texts:
        return []
    if provider.provider_type in {"deterministic", "scripted"}:
        return embed(provider, model_name, texts)
    recordings: list = []
    try:
        vectors = embed(provider, model_name, texts, db=db, pending=recordings)
    except EmbeddingUnavailable as exc:
        _record_embedding_run(db, principal, provider, model_name, texts, purpose, "FAILED", str(exc)[:500], recordings)
        raise
    _record_embedding_run(db, principal, provider, model_name, texts, purpose, "SUCCEEDED", None, recordings)
    return vectors


@router.get("/models/gateway/catalog")
@router.get("/api/v1/models/gateway/catalog")
def gateway_catalog():
    return {
        "provider_types": ["deterministic", "openai_compatible", "local_http", "scripted", "replay"],
        "default_provider_type": "deterministic",
        "secret_contract": "Environment variable reference only; secret values are never persisted or returned",
        "action_contract": "Model output may propose ontology actions but cannot directly execute mutations",
        "tool_calling": list(model_recordings.TOOL_CALLING_MODES),
        "recording_contract": ("A provider with configuration.record saves each exchange (request as sent, after "
                               "masking; response) under configuration.recording_set; a replay provider answers "
                               "from that set by request hash; a scripted provider answers from configuration.script"),
    }


@router.post("/models/gateway/providers", status_code=201)
@router.post("/api/v1/models/gateway/providers", status_code=201)
def create_provider(body: ProviderCreate, principal: Principal = Depends(require_permission("administer")), db: Session = Depends(get_db)):
    tenancy.assert_project_permission(db, principal, body.project_id, "administer")
    provider_id = body.id or f"model_provider_{uuid.uuid4().hex}"
    if db.get(ModelGatewayProvider, provider_id):
        raise HTTPException(status_code=409, detail="Model gateway provider already exists")
    calls = body.provider_type in model_recordings.RECORDING_TYPES
    if calls and not body.base_url:
        raise HTTPException(status_code=422, detail="External and local HTTP providers require base_url")
    if calls and not body.secret_ref:
        raise HTTPException(status_code=422, detail="External and local HTTP providers require an environment secret reference")
    problems = model_recordings.configuration_errors(body.provider_type, body.configuration or {})
    source = (body.configuration or {}).get("source_provider_id")
    if body.provider_type == "replay" and source:
        found = db.get(ModelGatewayProvider, str(source))
        if found is None or found.project_id != body.project_id:
            problems.append("configuration.source_provider_id names no provider in this project")
    if problems:
        raise HTTPException(status_code=422, detail="; ".join(problems))
    if body.base_url:
        try:
            _validate_model_url(body.base_url, resolve=False)
        except RuntimeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    now = int(time.time())
    row = ModelGatewayProvider(
        id=provider_id, project_id=body.project_id, display_name=body.display_name,
        provider_type=body.provider_type, base_url=body.base_url, secret_ref=body.secret_ref,
        allowed_models=body.allowed_models, policy=body.policy,
        configuration=body.configuration, status="ACTIVE", created_at=now, updated_at=now,
    )
    db.add(row)
    create_audit_log(
        db, actor=principal.id, event_type="model_gateway.provider.created", subject_type="model_gateway_provider", subject_id=row.id,
        payload={"project_id": row.project_id, "provider_type": row.provider_type, "allowed_models": row.allowed_models},
    )
    db.commit()
    return _provider_dict(row)


@router.get("/models/gateway/providers")
@router.get("/api/v1/models/gateway/providers")
def list_providers(project_id: Optional[str] = None, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    query = semantic_scope.accessible_query(db, principal, ModelGatewayProvider)
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
        query = query.filter(ModelGatewayProvider.project_id == project_id)
    rows = query.order_by(ModelGatewayProvider.display_name).all()
    return {"providers": [_provider_dict(row) for row in rows]}


# ---------------------------------------------------------------------------
# Editing a provider, and choosing the project's agent default (N6 of PLAN_EVALS_ROUND_2026-12-28)
#
# The model providers screen edits a provider and disables it, which until now only a database
# edit could. The type and the project stay as created. `configuration` keys the list hides (any
# with "secret" or "token" in the name) are kept, since the screen never saw them, and so is
# `agent_default`, which only the agent-default route sets: one provider per project carries it.
# ---------------------------------------------------------------------------
PROVIDER_STATUSES = ("ACTIVE", "DISABLED")


class ProviderUpdate(BaseModel):
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    base_url: Optional[str] = None
    secret_ref: Optional[str] = Field(default=None, max_length=200)
    allowed_models: Optional[List[str]] = None
    policy: Optional[Dict[str, Any]] = None
    configuration: Optional[Dict[str, Any]] = None
    status: Optional[str] = Field(default=None, pattern="^(ACTIVE|DISABLED)$")


class AgentDefaultRequest(BaseModel):
    enabled: bool = True


def _hidden_configuration(configuration: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {key: value for key, value in (configuration or {}).items()
            if "secret" in key.lower() or "token" in key.lower()}


@router.patch("/models/gateway/providers/{provider_id}")
@router.patch("/api/v1/models/gateway/providers/{provider_id}")
def update_provider(provider_id: str, body: ProviderUpdate, principal: Principal = Depends(require_permission("administer")),
                    db: Session = Depends(get_db)):
    row = _provider_for(db, principal, provider_id, "administer")
    changes = body.model_dump(exclude_unset=True)
    base_url = changes.get("base_url", row.base_url) or None
    secret_ref = changes.get("secret_ref", row.secret_ref) or None
    # Only the types that call an endpoint need one; scripted and replay providers answer from
    # their configuration and their recordings, as at creation.
    calls = row.provider_type in model_recordings.RECORDING_TYPES
    if calls and not base_url:
        raise HTTPException(status_code=422, detail="External and local HTTP providers require base_url")
    if calls and not secret_ref:
        raise HTTPException(status_code=422, detail="External and local HTTP providers require an environment secret reference")
    if "configuration" in changes and changes["configuration"] is not None:
        problems = model_recordings.configuration_errors(row.provider_type, changes["configuration"])
        source = changes["configuration"].get("source_provider_id")
        if row.provider_type == "replay" and source:
            found = db.get(ModelGatewayProvider, str(source))
            if found is None or found.project_id != row.project_id:
                problems.append("configuration.source_provider_id names no provider in this project")
        if problems:
            raise HTTPException(status_code=422, detail="; ".join(problems))
    if "base_url" in changes and base_url:
        try:
            _validate_model_url(base_url, resolve=False)
        except RuntimeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if "display_name" in changes and changes["display_name"] is not None:
        row.display_name = changes["display_name"]
    if "base_url" in changes:
        row.base_url = base_url
    if "secret_ref" in changes:
        row.secret_ref = secret_ref
    if "allowed_models" in changes and changes["allowed_models"] is not None:
        row.allowed_models = [str(model) for model in changes["allowed_models"] if str(model).strip()]
    if "policy" in changes and changes["policy"] is not None:
        row.policy = dict(changes["policy"])
    if "configuration" in changes and changes["configuration"] is not None:
        kept = _hidden_configuration(row.configuration)
        submitted = {key: value for key, value in changes["configuration"].items()
                     if key != "agent_default" and key not in kept}
        if (row.configuration or {}).get("agent_default"):
            kept["agent_default"] = True
        row.configuration = {**submitted, **kept}
    if "status" in changes and changes["status"] is not None:
        row.status = changes["status"]
    row.updated_at = int(time.time())
    create_audit_log(
        db, actor=principal.id, event_type="model_gateway.provider.updated", subject_type="model_gateway_provider", subject_id=row.id,
        payload={"project_id": row.project_id, "fields": sorted(changes), "status": row.status},
    )
    db.commit()
    return _provider_dict(row)


@router.post("/models/gateway/providers/{provider_id}/agent-default")
@router.post("/api/v1/models/gateway/providers/{provider_id}/agent-default")
def set_agent_default(provider_id: str, body: AgentDefaultRequest, principal: Principal = Depends(require_permission("administer")),
                      db: Session = Depends(get_db)):
    """Makes this provider the one every agent in its project that names none asks, and clears the
    mark on the project's other providers; `enabled: false` clears it on this one only."""
    row = _provider_for(db, principal, provider_id, "administer")
    cleared: List[str] = []
    if body.enabled:
        if row.status != "ACTIVE":
            raise HTTPException(status_code=409, detail="A disabled provider cannot be the agent default; enable it first")
        others = (db.query(ModelGatewayProvider)
                  .filter(ModelGatewayProvider.project_id == row.project_id, ModelGatewayProvider.id != row.id).yield_per(200))
        for other in others:
            if (other.configuration or {}).get("agent_default"):
                other.configuration = {key: value for key, value in (other.configuration or {}).items() if key != "agent_default"}
                other.updated_at = int(time.time())
                cleared.append(other.id)
        row.configuration = {**(row.configuration or {}), "agent_default": True}
    else:
        row.configuration = {key: value for key, value in (row.configuration or {}).items() if key != "agent_default"}
    row.updated_at = int(time.time())
    create_audit_log(
        db, actor=principal.id, event_type="model_gateway.provider.agent_default", subject_type="model_gateway_provider", subject_id=row.id,
        payload={"project_id": row.project_id, "enabled": body.enabled, "cleared": cleared},
    )
    db.commit()
    return {"provider": _provider_dict(row), "cleared": sorted(cleared), "calls_out": calls_out(row)}


@router.post("/models/gateway/infer")
@router.post("/api/v1/models/gateway/infer")
def infer(body: GatewayInferenceRequest, principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    provider = _provider_for(db, principal, body.provider_id, "execute")
    if provider.project_id != body.project_id:
        raise HTTPException(status_code=409, detail="Provider belongs to another project")
    if body.proposed_action_type_id:
        action = db.get(models.ActionType, body.proposed_action_type_id)
        if not action or action.project_id != body.project_id:
            raise HTTPException(status_code=404, detail="Proposed ontology action type not found")
    request_hash = _request_hash(body, principal.id)
    if body.idempotency_key:
        previous = db.query(ModelGatewayRun).filter(
            ModelGatewayRun.project_id == body.project_id,
            ModelGatewayRun.provider_id == provider.id,
            ModelGatewayRun.created_by == principal.id,
            ModelGatewayRun.idempotency_key == body.idempotency_key,
        ).first()
        if previous:
            if previous.request_hash != request_hash:
                raise HTTPException(status_code=409, detail="Idempotency key was already used with a different inference request")
            if previous.status == "SUCCEEDED":
                return {**_run_dict(previous), "cached": True}
            raise HTTPException(status_code=409, detail={"message": "Idempotent inference already has a terminal or active run", "run_id": previous.id, "status": previous.status})
    # `sensitive` is what anyone may read, and the caller's mask unless they are cleared. Whether a
    # cleared caller's raw values may go to an external provider is the owner's (D2b); until then
    # they go, and the run says so.
    sensitive = property_masking.uncleared(db, project_ids=[body.project_id],
                                           object_type_ids=sorted({ref.object_type_id for ref in body.ontology_objects}))
    cleared = property_masking.can_view_sensitive(principal)
    context, evidence = _ontology_context(db, principal, body.project_id, body.ontology_objects,
                                          property_masking.CLEARED if cleared else sensitive)
    decision = _policy(provider, body)
    decision["sensitive_context"] = "none" if sensitive.empty else ("raw" if cleared else "masked")
    now = int(time.time())
    run = ModelGatewayRun(
        id=f"model_run_{uuid.uuid4().hex}", project_id=body.project_id, provider_id=provider.id,
        model_name=body.model_name, status="RUNNING", request_hash=request_hash,
        idempotency_key=body.idempotency_key,
        input_summary={"message_count": len(body.messages), "input_chars": decision["input_chars"], "ontology_object_count": len(context)},
        output={}, usage={}, policy_decision=decision,
        trace=[{"step": "policy", "status": decision["status"], "at": now}, {"step": "ontology_context", "objects": len(context), "at": now}],
        evidence=evidence, error=None, created_by=principal.id, created_at=now, completed_at=None,
    )
    db.add(run)
    if decision["status"] != "ALLOW":
        run.status = "DENIED"
        run.error = "; ".join(decision["reasons"])
        run.completed_at = int(time.time())
        create_audit_log(db, actor=principal.id, event_type="model_gateway.inference.denied", subject_type="model_gateway_run", subject_id=run.id, payload={"project_id": body.project_id, "policy_decision": decision})
        db.commit()
        raise HTTPException(status_code=403, detail={"message": "Model gateway policy denied inference", "run_id": run.id, "policy_decision": decision})
    try:
        # The deterministic adapter sends nothing out, but its digest is stored where any viewer of
        # the project reads it; a digest over a raw salary is an offline oracle for it.
        adapter = _adapter(provider)
        if isinstance(adapter, OpenAICompatibleAdapter):
            adapter.db = db  # a replay reads, and a recording provider writes, the request's session
        result = adapter.infer(provider, body, _readable(sensitive, context)
                                          if provider.provider_type == "deterministic" else context)
        action_proposal = None
        if body.proposed_action_type_id:
            action_proposal = {"action_type_id": body.proposed_action_type_id, "status": "PROPOSED", "execution_allowed": False, "next_step": "Submit through governed action approval workflow"}
        run.output = {"content": result.get("content", ""), "structured_output": result.get("structured_output") or {}, "action_proposal": action_proposal}
        run.usage = result.get("usage") or {}
        run.trace = [*(run.trace or []), {"step": "provider", "status": "SUCCEEDED", **(result.get("provider_trace") or {}), "at": int(time.time())}]
        run.status = "SUCCEEDED"
        run.completed_at = int(time.time())
        create_audit_log(db, actor=principal.id, event_type="model_gateway.inference.succeeded", subject_type="model_gateway_run", subject_id=run.id, payload={"project_id": body.project_id, "provider_id": provider.id, "model_name": body.model_name, "usage": run.usage, "evidence_count": len(evidence)})
        db.commit()
        return {**_run_dict(run), "cached": False}
    except Exception as exc:
        run.status = "FAILED"
        run.error = str(exc)
        run.completed_at = int(time.time())
        run.trace = [*(run.trace or []), {"step": "provider", "status": "FAILED", "error_type": type(exc).__name__, "at": int(time.time())}]
        create_audit_log(db, actor=principal.id, event_type="model_gateway.inference.failed", subject_type="model_gateway_run", subject_id=run.id, payload={"project_id": body.project_id, "provider_id": provider.id, "error_type": type(exc).__name__})
        db.commit()
        raise HTTPException(status_code=502, detail={"message": "Model provider inference failed", "run_id": run.id, "error": str(exc)}) from exc


@router.get("/models/gateway/runs")
@router.get("/api/v1/models/gateway/runs")
def list_runs(project_id: Optional[str] = None, provider_id: Optional[str] = None, limit: int = 100, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    query = semantic_scope.accessible_query(db, principal, ModelGatewayRun)
    if project_id:
        tenancy.assert_project_permission(db, principal, project_id, "view")
        query = query.filter(ModelGatewayRun.project_id == project_id)
    if provider_id:
        provider = _provider_for(db, principal, provider_id, "view")
        query = query.filter(ModelGatewayRun.provider_id == provider.id, ModelGatewayRun.project_id == provider.project_id)
    rows = query.order_by(ModelGatewayRun.created_at.desc()).limit(max(1, min(limit, 1000))).all()
    cleared = property_masking.can_view_sensitive(semantic_scope.effective_principal(principal))
    return {"runs": [_reader_run(_run_dict(row), cleared) for row in rows]}


RAW_ANSWER_HIDDEN = ("[hidden: the model read sensitive values for a caller cleared to see them; "
                     "only such a caller reads this answer]")


def _reader_run(run: Dict[str, Any], cleared: bool) -> Dict[str, Any]:
    """A run as a reader of the project's runs may see it (F1 finding 4, PLAN_EVALS_ROUND_2026-12-28).

    A run whose `policy_decision.sensitive_context` is "raw" sent sensitive values to the model for
    a caller cleared to see them, so the model's answer, its structured output and the arguments
    of its tool calls may quote them: a reader without `view_sensitive` reads a note in their
    place, as an agent run's answer is hidden (`aip_agents._masked_run`)."""
    if cleared or (run.get("policy_decision") or {}).get("sensitive_context") != "raw":
        return run
    output = dict(run.get("output") or {})
    if "content" in output:
        output["content"] = RAW_ANSWER_HIDDEN
    if output.get("structured_output"):
        output["structured_output"] = {"hidden": RAW_ANSWER_HIDDEN}
    if isinstance(output.get("tool_calls"), list):
        output["tool_calls"] = [{**call, "arguments": property_masking.MASK_VALUE}
                                if isinstance(call, dict) and call.get("arguments") is not None else call
                                for call in output["tool_calls"]]
    return {**run, "output": output}


# ---------------------------------------------------------------------------
# Recordings (N1 of PLAN_EVALS_ROUND_2026-12-28): see `model_recordings`.
# ---------------------------------------------------------------------------

def _recordings_scope(db: Session, provider: ModelGatewayProvider, recording_set: Optional[str]):
    """A provider's recordings: those it made, or, for a replay provider, the set it answers from."""
    query = db.query(model_recordings.ModelRecording).filter(
        model_recordings.ModelRecording.project_id == provider.project_id)
    if provider.provider_type == "replay":
        query = query.filter(model_recordings.ModelRecording.recording_set == (recording_set or model_recordings.recording_set_of(provider)))
    else:
        query = query.filter(model_recordings.ModelRecording.provider_id == provider.id)
        if recording_set:
            query = query.filter(model_recordings.ModelRecording.recording_set == recording_set)
    return query


@router.get("/models/gateway/providers/{provider_id}/recordings")
@router.get("/api/v1/models/gateway/providers/{provider_id}/recordings")
def list_recordings(provider_id: str, recording_set: Optional[str] = None, limit: int = 100,
                    principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    """A provider's recordings, newest first. A request can hold raw values (a cleared caller's
    context, or tool results from a provider whose policy allows sensitive context), so the
    request and response bodies are shown only to a caller with `view_sensitive`."""
    provider = _provider_for(db, principal, provider_id, "view")
    rows = (_recordings_scope(db, provider, recording_set)
            .order_by(model_recordings.ModelRecording.created_at.desc(), model_recordings.ModelRecording.id)
            .limit(max(1, min(limit, model_recordings.RECORDINGS_LIST_MAX))).all())
    with_bodies = property_masking.can_view_sensitive(principal)
    return {"provider_id": provider.id, "project_id": provider.project_id, "bodies_withheld": not with_bodies,
            "recordings": [model_recordings.recording_dict(row, with_bodies) for row in rows]}


class RecordingIn(BaseModel):
    kind: str = Field(pattern="^(chat|embedding)$")
    request: Dict[str, Any]
    response: Dict[str, Any]


class RecordingsImport(BaseModel):
    recording_set: str = Field(min_length=1, max_length=model_recordings.RECORDING_SET_MAX)
    recordings: List[RecordingIn] = Field(min_length=1, max_length=model_recordings.RECORDINGS_IMPORT_MAX)


@router.post("/models/gateway/providers/{provider_id}/recordings", status_code=201)
@router.post("/api/v1/models/gateway/providers/{provider_id}/recordings", status_code=201)
def import_recordings(provider_id: str, body: RecordingsImport,
                      principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    """Load recordings made elsewhere (a developer's run against a local model, read back with
    `GET .../recordings` by a caller with `view_sensitive`) into this provider's project, so a
    replay provider in CI answers from them. Each request's hash is computed here, never taken
    from the file; a request already in the set is replaced."""
    provider = _provider_for(db, principal, provider_id, "edit")
    configured = model_recordings.recording_set_of(provider)
    if provider.provider_type == "replay" and body.recording_set != configured:
        raise HTTPException(status_code=422, detail=f"This replay provider answers from the set '{configured}'")
    target = model_recordings.importing_provider(provider, body.recording_set)
    for item in body.recordings:
        model_recordings.save(db, target, item.kind, item.request, item.response)
    create_audit_log(db, actor=principal.id, event_type="model_gateway.recordings.imported",
                     subject_type="model_gateway_provider", subject_id=provider.id,
                     payload={"project_id": provider.project_id, "recording_set": body.recording_set,
                              "recordings": len(body.recordings)})
    db.commit()
    return {"provider_id": provider.id, "recording_set": body.recording_set, "imported": len(body.recordings)}


@router.delete("/models/gateway/providers/{provider_id}/recordings")
@router.delete("/api/v1/models/gateway/providers/{provider_id}/recordings")
def delete_recording_set(provider_id: str, recording_set: str,
                         principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    """Delete what a provider recorded (or, for a replay provider, what was imported into it) in
    one set, to record it again. Another provider's recordings in the same set are kept."""
    provider = _provider_for(db, principal, provider_id, "edit")
    if not recording_set.strip():
        raise HTTPException(status_code=422, detail="recording_set is required")
    Recording = model_recordings.ModelRecording
    ids = [row_id for (row_id,) in db.query(Recording.id).filter(
        Recording.project_id == provider.project_id, Recording.provider_id == provider.id,
        Recording.recording_set == recording_set).limit(100_000).all()]
    for start in range(0, len(ids), 500):
        (db.query(model_recordings.ModelRecording)
         .filter(model_recordings.ModelRecording.id.in_(ids[start:start + 500]))
         .delete(synchronize_session=False))
    create_audit_log(db, actor=principal.id, event_type="model_gateway.recordings.deleted",
                     subject_type="model_gateway_provider", subject_id=provider.id,
                     payload={"project_id": provider.project_id, "recording_set": recording_set, "deleted": len(ids)})
    db.commit()
    return {"provider_id": provider.id, "recording_set": recording_set, "deleted": len(ids)}


# ---------------------------------------------------------------------------
# Tool calling (A1 of PLAN_AIP_ROUND_2026-12-25)
#
# An agent or a Logic block hands the gateway its messages and the ontology tools it may use;
# the gateway sends OpenAI-style `tools`, runs each `tool_calls` entry through the caller's
# executor (which runs the tool as the caller, see `ontology_tools`), and loops until the model
# answers. Every loop is bounded: rounds, tool calls, and the bytes of each result and of all
# results together. The run is recorded as `/models/gateway/infer` records one, without the
# tool results themselves, which a reader of the project's runs may not be entitled to.
# ---------------------------------------------------------------------------
TOOL_LOOP_MAX_ROUNDS = 6
TOOLS_SPENT_NOTE = "No more tools can be called. Answer the question now from the tool results above."
TOOL_LOOP_MAX_CALLS = 20
TOOL_RESULT_MAX_BYTES = 16_000
TOOL_RESULTS_MAX_BYTES = 120_000
# The name of the one entry that records the calls a round asked for past TOOL_LOOP_MAX_CALLS.
SKIPPED_CALLS_NAME = "tool_call_limit"


def calls_out(provider: Optional[ModelGatewayProvider]) -> bool:
    """Whether the provider sends requests to a model: active, not deterministic, and enabled."""
    return bool(provider is not None and provider.status == "ACTIVE"
                and provider.provider_type in model_recordings.RECORDING_TYPES
                and (provider.configuration or {}).get("external_calls_enabled"))


def answers_as_model(provider: Optional[ModelGatewayProvider]) -> bool:
    """Whether an agent or Logic block may ask the provider as a model: one that calls out, or an
    active scripted or replay provider, which answer as a model without calling anything."""
    return calls_out(provider) or bool(provider is not None and provider.status == "ACTIVE"
                                       and provider.provider_type in model_recordings.LOCAL_MODEL_TYPES)


def _tool_calling(db: Optional[Session], provider: ModelGatewayProvider) -> str:
    """The provider's tool-calling mode; a replay provider that sets none takes its source's, so
    a replay sends what the recording run sent."""
    configuration = provider.configuration or {}
    source = configuration.get("source_provider_id")
    if provider.provider_type == "replay" and not configuration.get("tool_calling") and source and db is not None:
        found = db.get(ModelGatewayProvider, str(source))
        if found is not None and found.project_id == provider.project_id:
            return model_recordings.tool_calling(found.configuration)
    return model_recordings.tool_calling(configuration)


def ask_model(db: Optional[Session], provider: ModelGatewayProvider, payload: Dict[str, Any], *,
              round_index: int = 0, tool_loop: bool = False) -> Dict[str, Any]:
    """One chat request, answered as the provider's type answers it: from its script, from its
    recordings, or by its endpoint (and recorded when it records). In a tool loop with
    `tool_calling: "prompted"` the request is rewritten for a model without native tool calls and
    the reply read back into tool calls (`model_recordings.prompted_payload`); the recording and
    its hash are of the request as sent."""
    prompted = tool_loop and _tool_calling(db, provider) == "prompted"
    sent = model_recordings.prompted_payload(payload) if prompted else payload
    if provider.provider_type == "scripted":
        response = model_recordings.scripted_response(provider.configuration or {}, payload.get("messages") or [],
                                                      round_index, prompted)
    elif provider.provider_type == "replay":
        response = model_recordings.replay(db, provider, "chat", sent)
    else:
        response = _chat_completion(provider, sent)
        if model_recordings.records(provider) and db is not None:
            model_recordings.save(db, provider, "chat", sent, response)
    return model_recordings.prompted_response(response, round_index) if prompted else response


def provider_model(provider: ModelGatewayProvider, requested: Optional[str] = None) -> Optional[str]:
    """The model to ask: the one requested, else the provider's `configuration.default_model`,
    else its first allowed model."""
    if requested:
        return requested
    configured = (provider.configuration or {}).get("default_model")
    if configured:
        return str(configured)
    allowed = provider.allowed_models or []
    return str(allowed[0]) if allowed else None


def tool_mask(db: Session, principal: Principal, provider: ModelGatewayProvider,
              project_ids: List[str]) -> property_masking.PropertyMask:
    """The mask tool results are read with before they reach the model. A provider that calls out
    gets the uncleared mask even for a cleared caller, unless its policy sets
    `allow_sensitive_context`: a sensitive value never leaves for a model by default."""
    if provider.provider_type != "deterministic" and not bool((provider.policy or {}).get("allow_sensitive_context")):
        return property_masking.uncleared(db, project_ids=project_ids)
    return property_masking.for_principal(db, principal, project_ids=project_ids)


def _chat_completion(provider: ModelGatewayProvider, payload: Dict[str, Any]) -> Dict[str, Any]:
    """One POST to the provider's `/chat/completions`, with the adapter's guards."""
    if not calls_out(provider):
        raise RuntimeError("External model calls are disabled for this provider")
    if not provider.base_url:
        raise RuntimeError("Provider base_url is required")
    token = os.getenv(provider.secret_ref) if provider.secret_ref else None
    if not token:
        raise RuntimeError("Configured provider secret reference is unavailable")
    endpoint = provider.base_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint += "/chat/completions"
    _validate_model_url(endpoint)
    http_request = urllib.request.Request(
        endpoint, data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, method="POST",
    )
    timeout = max(1, min(int((provider.configuration or {}).get("timeout_seconds", 60)), 300))
    max_response = int((provider.configuration or {}).get("max_response_bytes", 2_000_000))
    try:
        with _model_opener().open(http_request, timeout=timeout) as response:
            raw = response.read(max_response + 1)
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"Provider request failed: {exc}") from exc
    if len(raw) > max_response:
        raise RuntimeError("Provider response exceeds max_response_bytes")
    try:
        result = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Provider returned invalid JSON: {exc}") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Provider returned an unexpected response")
    return result


def _add_usage(total: Dict[str, Any], usage: Any) -> None:
    if isinstance(usage, dict):
        for key, value in usage.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                total[key] = total.get(key, 0) + value


def run_tool_loop(
    db: Session,
    principal: Principal,
    *,
    provider_id: str,
    project_id: str,
    model_name: Optional[str],
    messages: List[Dict[str, Any]],
    tools: List[Dict[str, Any]],
    execute: Any,
    origin: str,
    parameters: Optional[Dict[str, Any]] = None,
    max_rounds: int = TOOL_LOOP_MAX_ROUNDS,
    max_tool_calls: int = TOOL_LOOP_MAX_CALLS,
    max_result_bytes: int = TOOL_RESULT_MAX_BYTES,
    max_total_bytes: int = TOOL_RESULTS_MAX_BYTES,
    sensitive_context: str = "masked",
    commit: bool = True,
) -> Dict[str, Any]:
    """Ask the provider, running the tools it calls through `execute(name, arguments)`, which
    returns `{"result", "citations", "is_error"}` (`ontology_tools.execute`). Returns the final
    content, the tool calls made, their citations and the gateway run id.

    The provider must belong to `project_id` and the caller needs `execute` there. A
    deterministic provider answers with no tool calls. Limits may be lowered, never raised.

    Transactions (review finding 6): each tool call runs in a savepoint, so a tool that fails
    leaves nothing behind and one that succeeds (a `propose_action` approval request) stays.
    Nothing the caller did before is rolled back. With `commit` (an agent invocation, which owns
    its request) the run is committed, failed or not, with the approval requests it lists. With
    `commit=False` (a step of a Logic run) nothing is committed here: the run row and its tools'
    writes are flushed into the caller's transaction, which keeps or discards them together.
    """
    from . import ontology_tools

    provider = _provider_for(db, principal, provider_id, "execute")
    if provider.project_id != project_id:
        raise HTTPException(status_code=409, detail="Provider belongs to another project")
    model = provider_model(provider, model_name)
    if not model:
        raise HTTPException(status_code=422, detail="No model named: set model_name or the provider's configuration.default_model")
    max_rounds = max(1, min(int(max_rounds), TOOL_LOOP_MAX_ROUNDS))
    max_tool_calls = max(0, min(int(max_tool_calls), TOOL_LOOP_MAX_CALLS))
    max_result_bytes = max(256, min(int(max_result_bytes), TOOL_RESULT_MAX_BYTES))
    max_total_bytes = max(256, min(int(max_total_bytes), TOOL_RESULTS_MAX_BYTES))
    actor = semantic_scope.principal_id(principal)
    request = GatewayInferenceRequest(
        project_id=project_id, provider_id=provider.id, model_name=model,
        messages=[GatewayMessage(role=item["role"], content=str(item.get("content") or "")) for item in messages],
        parameters=dict(parameters or {}),
    )
    decision = _policy(provider, request)
    decision["tools"] = sorted(tool["function"]["name"] for tool in tools)
    decision["limits"] = {"max_rounds": max_rounds, "max_tool_calls": max_tool_calls,
                          "max_result_bytes": max_result_bytes, "max_total_bytes": max_total_bytes}
    decision["sensitive_context"] = sensitive_context
    decision["origin"] = origin
    now = int(time.time())
    request_hash = hashlib.sha256(json.dumps({"request": request.model_dump(), "tools": decision["tools"],
                                              "actor": actor, "origin": origin}, sort_keys=True, default=str)
                                  .encode("utf-8")).hexdigest()
    run = ModelGatewayRun(
        id=f"model_run_{uuid.uuid4().hex}", project_id=project_id, provider_id=provider.id, model_name=model,
        status="RUNNING", request_hash=request_hash, idempotency_key=None,
        input_summary={"message_count": len(messages), "input_chars": decision["input_chars"],
                       "ontology_object_count": 0, "tools": decision["tools"], "origin": origin},
        output={}, usage={}, policy_decision=decision,
        trace=[{"step": "policy", "status": decision["status"], "at": now}],
        evidence=[], error=None, created_by=actor, created_at=now, completed_at=None,
    )
    db.add(run)
    if decision["status"] != "ALLOW":
        run.status = "DENIED"
        run.error = "; ".join(decision["reasons"])
        run.completed_at = int(time.time())
        create_audit_log(db, actor=actor, event_type="model_gateway.inference.denied", subject_type="model_gateway_run",
                         subject_id=run.id, payload={"project_id": project_id, "policy_decision": decision})
        db.commit() if commit else db.flush()
        raise HTTPException(status_code=403, detail={"message": "Model gateway policy denied inference", "run_id": run.id,
                                                     "policy_decision": decision})
    db.flush()

    def run_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        savepoint = db.begin_nested()
        try:
            outcome = execute(name, arguments)
        except Exception:
            savepoint.rollback()
            raise
        if outcome.get("is_error"):
            savepoint.rollback()
        else:
            savepoint.commit()
        return outcome

    calls: List[Dict[str, Any]] = []
    citations: List[Dict[str, str]] = []
    usage: Dict[str, Any] = {}
    rounds = 0
    stopped = "answered"
    bytes_used = 0
    executed = 0  # tool calls run so far (not the skipped-calls note)
    loop_started = time.perf_counter()
    try:
        if provider.provider_type == "deterministic":
            result = DeterministicAdapter().infer(provider, request, [])
            content = result.get("content", "")
            usage = result.get("usage") or {}
            rounds = 1
            run.trace = [*(run.trace or []), {"step": "provider", "status": "SUCCEEDED", "adapter": "deterministic",
                                              "at": int(time.time())}]
        else:
            conversation: List[Dict[str, Any]] = [dict(item) for item in messages]
            allowed = {key: value for key, value in (parameters or {}).items()
                       if key in {"temperature", "max_tokens", "top_p", "seed"}}
            content = ""
            while True:
                rounds += 1
                payload: Dict[str, Any] = {"model": model, "messages": conversation, **allowed}
                offer_tools = bool(tools) and executed < max_tool_calls and rounds < max_rounds
                if offer_tools:
                    payload["tools"] = tools
                    payload["tool_choice"] = "auto"
                elif tools and calls:
                    # The tools are spent: say so, or a small model asks for another call and the
                    # run ends with no answer (file-data eval: llama3.2 3B, prompted, three of
                    # fifteen runs). Only the request carries it; the conversation is unchanged.
                    payload["messages"] = [*conversation, {"role": "user", "content": TOOLS_SPENT_NOTE}]
                asked = time.perf_counter()
                response = ask_model(db, provider, payload, round_index=rounds - 1, tool_loop=True)
                _add_usage(usage, response.get("usage"))
                choices = response.get("choices") or []
                message = ((choices[0] if choices else {}) or {}).get("message") or {}
                requested = message.get("tool_calls") if isinstance(message.get("tool_calls"), list) else []
                if not requested and offer_tools:
                    # A call written as the reply's text (E1 finding): run it as the call it is.
                    written = model_recordings.text_tool_call(message.get("content"), rounds - 1)
                    if written is not None:
                        requested = [written]
                        message = {"role": "assistant", "content": None, "tool_calls": requested}
                # Each round's time and tokens, for an agent run's trace (G2, PLAN_EVALS_ROUND_2026-12-28).
                round_usage: Dict[str, Any] = {}
                _add_usage(round_usage, response.get("usage"))
                run.trace = [*(run.trace or []), {"step": "provider", "round": rounds, "status": "SUCCEEDED",
                                                  "request_id": response.get("id"), "tool_calls": len(requested),
                                                  "finish_reason": (choices[0] if choices else {}).get("finish_reason"),
                                                  "duration_ms": max(0, round((time.perf_counter() - asked) * 1000)),
                                                  "usage": round_usage, "at": int(time.time())}]
                if not requested or not offer_tools:
                    content = message.get("content") or ""
                    if requested:
                        stopped = "max_rounds" if rounds >= max_rounds else "max_tool_calls"
                    break
                # Calls past the cap are not run, one by one or at all: the model's turn keeps only
                # the calls that run (each needs its tool answer), and one entry says how many
                # were dropped (F1 finding 7, PLAN_EVALS_ROUND_2026-12-28).
                accepted = requested[:max(0, max_tool_calls - executed)]
                dropped = len(requested) - len(accepted)
                conversation.append({"role": "assistant", "content": message.get("content"), "tool_calls": accepted})
                for item in accepted:
                    call_id = str((item or {}).get("id") or f"call_{len(calls)}")
                    function = (item or {}).get("function") or {}
                    name = str(function.get("name") or "")
                    raw_arguments = function.get("arguments")
                    started = time.perf_counter()
                    executed += 1
                    arguments: Any = None
                    try:
                        arguments = json.loads(raw_arguments) if isinstance(raw_arguments, str) else (raw_arguments or {})
                    except json.JSONDecodeError:
                        arguments = None
                    if not isinstance(arguments, dict):
                        outcome = {"result": {"error": "arguments are not a JSON object", "status": 422},
                                   "citations": [], "is_error": True}
                    else:
                        outcome = run_tool(name, arguments)
                    text = ontology_tools.compact(outcome["result"], max_result_bytes)
                    if bytes_used + len(text.encode("utf-8")) > max_total_bytes:
                        outcome = {"result": {"error": "tool result budget for this run is spent", "status": 429},
                                   "citations": [], "is_error": True}
                        text = ontology_tools.compact(outcome["result"], max_result_bytes)
                        stopped = "max_result_bytes"
                    bytes_used += len(text.encode("utf-8"))
                    conversation.append({"role": "tool", "tool_call_id": call_id, "content": text})
                    calls.append({"id": call_id, "name": name, "arguments": arguments, "result": outcome["result"],
                                  "citations": outcome["citations"], "is_error": outcome["is_error"],
                                  "skipped": False, "bytes": len(text.encode("utf-8")), "round": rounds,
                                  "duration_ms": max(1, round((time.perf_counter() - started) * 1000))})
                    for citation in outcome["citations"]:
                        if citation not in citations:
                            citations.append(citation)
                if dropped:
                    stopped = "max_tool_calls"
                    calls.append({"id": f"skipped_round_{rounds}", "name": SKIPPED_CALLS_NAME, "arguments": None,
                                  "result": {"error": f"tool call limit reached for this run: {dropped} more "
                                                      f"call(s) were not run", "status": 429, "skipped_calls": dropped},
                                  "citations": [], "is_error": True, "skipped": True, "bytes": 0, "duration_ms": 0,
                                  "round": rounds})
        run.output = {"content": content, "citations": citations, "stopped": stopped, "rounds": rounds,
                      "duration_ms": max(0, round((time.perf_counter() - loop_started) * 1000)),
                      "tool_calls": [{"id": call["id"], "name": call["name"], "arguments": call["arguments"],
                                      "is_error": call["is_error"], "skipped": call["skipped"],
                                      "citations": call["citations"], "bytes": call["bytes"],
                                      "round": call.get("round"), "duration_ms": call["duration_ms"]}
                                     for call in calls]}
        run.evidence = citations
        run.usage = usage
        run.status = "SUCCEEDED"
        run.completed_at = int(time.time())
        create_audit_log(db, actor=actor, event_type="model_gateway.inference.succeeded", subject_type="model_gateway_run",
                         subject_id=run.id, payload={"project_id": project_id, "provider_id": provider.id,
                                                     "model_name": model, "usage": usage, "tool_calls": len(calls),
                                                     "rounds": rounds, "origin": origin})
        db.commit() if commit else db.flush()
    except Exception as exc:
        # The caller's earlier work and the approval requests already proposed are kept: the
        # output lists each proposal's request, and they are committed (or not) together.
        # Only a database error, which leaves the session unusable, is rolled back (and then
        # no approval request outlives it, so none is listed).
        if isinstance(exc, SQLAlchemyError):
            db.rollback()
            db.add(run)
            calls = [call for call in calls if call["name"] != "propose_action"]
        run.status = "FAILED"
        run.error = str(exc)[:2000]
        run.completed_at = int(time.time())
        run.output = {"duration_ms": max(0, round((time.perf_counter() - loop_started) * 1000)), "tool_calls": [
            {"id": call["id"], "name": call["name"], "is_error": call["is_error"], "round": call.get("round"),
             **({"approval_request_id": call["result"].get("approval_request_id")}
                if call["name"] == "propose_action" and not call["is_error"] and isinstance(call["result"], dict) else {})}
            for call in calls]}
        # Proposals made before the provider failed are kept (and committed with the run), so the
        # caller is told where they wait (F1, PLAN_EVALS_ROUND_2026-12-28).
        approval_request_ids = [item["approval_request_id"] for item in run.output["tool_calls"]
                                if item.get("approval_request_id")]
        run.trace = [*(run.trace or []), {"step": "provider", "status": "FAILED", "error_type": type(exc).__name__,
                                          "at": int(time.time())}]
        create_audit_log(db, actor=actor, event_type="model_gateway.inference.failed", subject_type="model_gateway_run",
                         subject_id=run.id, payload={"project_id": project_id, "provider_id": provider.id,
                                                     "error_type": type(exc).__name__, "origin": origin})
        db.commit() if commit else db.flush()
        # The ids go before the error, whose text can be long, so a client that keeps only the start
        # of an error body still reads them.
        raise HTTPException(status_code=502, detail={"message": "Model provider inference failed", "run_id": run.id,
                                                     "approval_request_ids": approval_request_ids if commit else [],
                                                     "error": str(exc)}) from exc
    return {"content": content, "tool_calls": calls, "citations": citations, "run_id": run.id, "rounds": rounds,
            "stopped": stopped, "usage": usage, "provider_id": provider.id, "model_name": model,
            "sensitive_context": sensitive_context}
