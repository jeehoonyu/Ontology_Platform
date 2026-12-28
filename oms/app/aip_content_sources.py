"""
AIP Assist — custom content sources / RAG context (deepening pass).

Lets teams register custom documentation ("content sources") that AIP Assist can
retrieve from when answering. Faithful to the documented mechanics in
assist/{aip-assist-custom-docs-overview, adding-documentation-to-aip-assist,
aip-assist-registering-content, custom-documentation-best-practices,
agents-in-aip-assist, overview}.

Modeled deterministically (no real LLM, no real embedding model):
  - Ingestion uses the documented **heading-hierarchy** best practice: Markdown is
    chunked by ATX headings (`#`..`######`), building a `heading_path` (e.g.
    "H1 > H2") and accumulating paragraph text per section.
  - Embeddings are deterministic bag-of-tokens hashes (mirrors app/aip_document.py),
    so retrieval is repeatable across runs.
  - Hybrid retrieval mixes a keyword (Jaccard token-overlap) score and a cosine
    embedding score.

CRITIC CORRECTIONS honored:
  - The exact chunking regex and the hybrid-ranking weights are NOT documented.
    Chunking is tied to the documented heading-hierarchy best practice; the
    keyword/embedding blend weights (0.6 / 0.4) are an IMPLEMENTATION CHOICE and are
    flagged as such in code (see _hybrid_score), not presented as documented fact.
  - Deterministic hash embeddings mirror the approach already in aip_document.py.

Model embeddings (A7 of PLAN_AIP_ROUND_2026-12-25): when the source's project has an
embedding provider in the model gateway (an ACTIVE provider whose configuration names
`embedding_model`), chunks are embedded through the gateway, stored in the same JSON
column as {"key", "vector"}, and retrieval ranks by cosine similarity alone. The key
records provider, model and endpoint; a chunk whose key differs from the project's
current one is embedded again before it is ranked. Without such a provider, or when the
provider cannot embed, everything below behaves exactly as before.
"""

from .database import Base, get_db
from . import model_gateway, models, models_action, production_auth, semantic_scope, tenancy
from .production_auth import Principal
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import String, Integer, JSON, Boolean, Float, ForeignKey, select
from sqlalchemy.orm import Mapped, mapped_column, Session
from pydantic import BaseModel, ConfigDict, Field
from typing import Optional, List, Any, Dict
import re, time, uuid, zlib

router = APIRouter(tags=["aip-assist-content-sources"])

# ---------------------------------------------------------------------------
# Constants / helpers
# ---------------------------------------------------------------------------

EMBED_DIM = 64  # documented best practice ties chunking to headings; dim is local choice

VALID_SOURCE_TYPES = {"notepad", "markdown_docs"}
VALID_SCOPE_TYPES = {"always", "by_resource"}

# Ranking blend. IMPLEMENTATION CHOICE — the docs do NOT specify hybrid weights.
KEYWORD_WEIGHT = 0.6
EMBEDDING_WEIGHT = 0.4

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


def _tokens(text: str) -> List[str]:
    return _TOKEN_RE.findall((text or "").lower())


def _embed(text: str) -> List[float]:
    """Deterministic local bag-of-tokens embedding (no model). Hash each token into a
    fixed-dim vector and L2-normalize — stable across runs (mirrors aip_document._embed)."""
    vec = [0.0] * EMBED_DIM
    for tok in _tokens(text):
        vec[zlib.crc32(tok.encode()) % EMBED_DIM] += 1.0
    norm = sum(v * v for v in vec) ** 0.5 or 1.0
    return [round(v / norm, 6) for v in vec]


def _cosine(a: List[float], b: List[float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5 or 1.0
    nb = sum(y * y for y in b) ** 0.5 or 1.0
    return dot / (na * nb)


def _keyword_score(query_tokens: set, chunk_tokens: set) -> float:
    """Jaccard token-overlap between query and chunk."""
    if not query_tokens or not chunk_tokens:
        return 0.0
    inter = len(query_tokens & chunk_tokens)
    union = len(query_tokens | chunk_tokens)
    return inter / union if union else 0.0


def _hybrid_score(query: str, chunk_text: str, chunk_embedding: List[float]) -> float:
    """score = 0.6*keyword + 0.4*embedding.

    IMPLEMENTATION CHOICE: the docs do not specify hybrid-ranking weights; the blend
    below is our deterministic choice (NOT documented fact)."""
    q_tokens = set(_tokens(query))
    kw = _keyword_score(q_tokens, set(_tokens(chunk_text)))
    emb = _cosine(_embed(query), chunk_embedding or [])
    return round(KEYWORD_WEIGHT * kw + EMBEDDING_WEIGHT * emb, 6)


# --- Model embeddings through the gateway (A7) ------------------------------

REEMBED_CHUNKS_MAX = model_gateway.EMBED_TEXTS_MAX  # chunks one request embeds again; the rest wait for the next


class _ModelSpec:
    """A project's embedding provider, and the query's vector under it, for one request.

    `principal` is whom a read embeds for: with one, every call goes through
    `model_gateway.embed_as` (needs `execute` for a provider that calls out, and is recorded as
    a run). Ingestion, a write route, embeds without one, as it did, after `_ingest_source` has
    checked that its caller may run the project's embedding model (`model_gateway.may_embed`)."""

    def __init__(self, provider, model: str, key: str, query_vector: Optional[List[float]] = None,
                 principal: Any = None):
        self.provider, self.model, self.key, self.query_vector = provider, model, key, query_vector
        self.principal = principal

    def embed(self, db: Session, texts: List[str], purpose: str) -> List[List[float]]:
        if self.principal is None:
            pending: list = []
            vectors = model_gateway.embed(self.provider, self.model, texts, db=db, pending=pending)
            if pending:  # a recording provider's exchanges, written apart from a read's session
                with Session(bind=db.get_bind()) as writer:
                    model_gateway.write_recordings(writer, self.provider, pending)
                    writer.commit()
            return vectors
        return model_gateway.embed_as(db, self.principal, self.provider, self.model, texts, purpose)


def _model_specs(db: Session, project_ids, query: Optional[str], principal: Any = None) -> Dict[str, _ModelSpec]:
    """The projects with a usable embedding provider. With a query, a project whose provider
    cannot embed it is left out, so its sources rank as they always did; so is one whose
    provider the caller may not have called (`model_gateway.may_embed`)."""
    specs: Dict[str, _ModelSpec] = {}
    for project_id, (provider, model) in model_gateway.embedding_providers_for_projects(db, project_ids).items():
        if principal is not None and not model_gateway.may_embed(db, principal, provider):
            continue
        spec = _ModelSpec(provider, model, model_gateway.embedding_key(provider, model), principal=principal)
        if query is not None:
            try:
                spec.query_vector = spec.embed(db, [query], "content_source_query")[0]
            except model_gateway.EmbeddingUnavailable:
                continue
        specs[project_id] = spec
    return specs


def _model_vector(embedding: Any, key: str) -> Optional[List[float]]:
    if isinstance(embedding, dict) and embedding.get("key") == key and isinstance(embedding.get("vector"), list):
        return embedding["vector"]
    return None


def _chunk_score(query: str, spec: Optional[_ModelSpec], text: str, embedding: Any) -> float:
    """Cosine similarity under the project's model when the chunk holds its vector; otherwise
    today's hybrid score on the hashed bag (computed again if the chunk holds another model's)."""
    if spec is not None and spec.query_vector is not None:
        vector = _model_vector(embedding, spec.key)
        if vector is not None:
            return round(_cosine(spec.query_vector, vector), 6)
    return _hybrid_score(query, text, embedding if isinstance(embedding, list) else _embed(text))


def _refresh_embeddings(db: Session, spec: _ModelSpec, source_ids: List[str]) -> int:
    """Embed again, under the project's current model, the chunks a provider or model change left
    behind. Bounded by REEMBED_CHUNKS_MAX per request; returns how many were written.

    The new vectors are written and committed in a short transaction of their own, so the read
    routes that call this commit nothing of their request's session."""
    stale: List[Any] = []
    for start in range(0, len(source_ids), 500):
        result = db.execute(select(AcsChunk.id, AcsChunk.text, AcsChunk.embedding)
                            .where(AcsChunk.source_id.in_(source_ids[start:start + 500]))
                            .execution_options(yield_per=500))
        try:
            for chunk in result:
                if _model_vector(chunk.embedding, spec.key) is None:
                    stale.append((chunk.id, chunk.text))
                    if len(stale) >= REEMBED_CHUNKS_MAX:
                        break
        finally:
            result.close()  # a cursor left open would hold the database while the vectors are written
        if len(stale) >= REEMBED_CHUNKS_MAX:
            break
    if not stale:
        return 0
    try:
        vectors = spec.embed(db, [text for _, text in stale], "content_source_reembed")
    except model_gateway.EmbeddingUnavailable:
        return 0
    with Session(bind=db.get_bind()) as writer:
        writer.bulk_update_mappings(AcsChunk, [
            {"id": chunk_id, "embedding": {"key": spec.key, "vector": vector}}
            for (chunk_id, _), vector in zip(stale, vectors)])
        writer.commit()
    return len(stale)


def _chunk_markdown(text: str) -> List[Dict[str, Any]]:
    """Heading-hierarchy chunking (documented best practice).

    Parse Markdown by ATX headings (#..######), maintaining a heading stack to build
    `heading_path` like "H1 > H2". Accumulate paragraph text (split on blank lines)
    under each heading into chunks with sequence_index. Returns a list of dicts:
    {heading_path, section_title, text, sequence_index}.
    """
    lines = (text or "").splitlines()
    chunks: List[Dict[str, Any]] = []
    heading_stack: List[Dict[str, Any]] = []  # [{level, title}]
    buffer: List[str] = []
    seq = 0

    def _current_path() -> str:
        return " > ".join(h["title"] for h in heading_stack)

    def _current_title() -> Optional[str]:
        return heading_stack[-1]["title"] if heading_stack else None

    def _flush():
        nonlocal seq, buffer
        body = "\n".join(buffer).strip()
        buffer = []
        if not body:
            return
        # Split body into paragraph chunks on blank lines.
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        for para in paragraphs:
            chunks.append({
                "heading_path": _current_path(),
                "section_title": _current_title(),
                "text": para,
                "sequence_index": seq,
            })
            seq += 1

    for line in lines:
        m = _HEADING_RE.match(line)
        if m:
            # New heading: flush any accumulated body under the prior heading.
            _flush()
            level = len(m.group(1))
            title = m.group(2).strip()
            # Pop the stack down to (and including) the same/deeper levels.
            while heading_stack and heading_stack[-1]["level"] >= level:
                heading_stack.pop()
            heading_stack.append({"level": level, "title": title})
        else:
            buffer.append(line)
    _flush()
    return chunks


# ---------------------------------------------------------------------------
# SQLAlchemy models  (prefix Acs / acs_)
# ---------------------------------------------------------------------------


class AcsSource(Base):
    __tablename__ = "acs_sources"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    source_type: Mapped[str] = mapped_column(String)  # notepad | markdown_docs
    owner: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    ingestion_status: Mapped[str] = mapped_column(String, default="PENDING")  # PENDING|INGESTED|FAILED
    raw_content: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    last_ingested_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class AcsVisibility(Base):
    __tablename__ = "acs_visibility"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    source_id: Mapped[str] = mapped_column(String, ForeignKey("acs_sources.id"), index=True)
    scope_type: Mapped[str] = mapped_column(String, default="always")  # always | by_resource
    resource_ids: Mapped[list] = mapped_column(JSON, default=list)
    updated_at: Mapped[int] = mapped_column(Integer)


class AcsChunk(Base):
    __tablename__ = "acs_chunks"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    source_id: Mapped[str] = mapped_column(String, ForeignKey("acs_sources.id"), index=True)
    heading_path: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    section_title: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    text: Mapped[str] = mapped_column(String)
    sequence_index: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[int] = mapped_column(Integer)


class AcsIngestLog(Base):
    __tablename__ = "acs_ingest_logs"

    # Monotonic surrogate so logs written in the same wall-clock second keep insert order.
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String, index=True)
    source_id: Mapped[str] = mapped_column(String, ForeignKey("acs_sources.id"), index=True)
    event_type: Mapped[str] = mapped_column(String)  # registered|updated|deleted|reingested
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String)  # INGESTED|FAILED
    error_detail: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer)


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------


_PROJECT_PATTERN = r"^[A-Za-z][A-Za-z0-9_.-]*$"


class SourceCreate(BaseModel):
    id: Optional[str] = None
    display_name: str
    description: Optional[str] = None
    source_type: str = "markdown_docs"
    owner: Optional[str] = None
    content: str = ""  # markdown body to ingest immediately
    project_id: str = Field(default="default", pattern=_PROJECT_PATTERN)


class SourceProjectAssign(BaseModel):
    project_id: str = Field(pattern=_PROJECT_PATTERN)


class SourceUpdate(BaseModel):
    display_name: Optional[str] = None
    description: Optional[str] = None
    content: Optional[str] = None


class SourceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    display_name: str
    description: Optional[str] = None
    source_type: str
    owner: Optional[str] = None
    ingestion_status: str
    last_ingested_at: Optional[int] = None
    project_id: Optional[str] = None
    created_at: int
    updated_at: int


class VisibilityUpdate(BaseModel):
    scope_type: str = "always"
    resource_ids: List[str] = Field(default_factory=list)


class VisibilityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    source_id: str
    scope_type: str
    resource_ids: List[str]
    updated_at: int


class RetrieveRequest(BaseModel):
    query: str
    k: int = 5
    scope_context: Optional[str] = None


class QueryWithSourcesRequest(BaseModel):
    prompt: str
    source_ids: Optional[List[str]] = None
    scope_context: Optional[str] = None
    k: int = 3


# ---------------------------------------------------------------------------
# Internal ingestion logic
# ---------------------------------------------------------------------------


def _ingest_source(db: Session, source: AcsSource, content: str, event_type: str,
                   principal: Principal) -> Dict[str, Any]:
    """(Re)ingest a source's content into chunks. Returns a summary dict.

    When the source's project has an embedding provider and there is text to embed, the chunks
    are sent to that model with the provider's secret: running a model on the caller's behalf, so
    a provider that calls out needs `execute` in the project, as semantic search and every other
    gateway embedding does (`model_gateway.may_embed`). A caller without it gets 403 before
    anything is changed or sent; the ingest routes themselves need only `edit`, so ingest that
    calls no model (no provider, a local provider, or nothing to chunk) is unchanged."""
    now = int(time.time())
    parsed = _chunk_markdown(content)
    spec = _model_specs(db, [source.project_id], None).get(source.project_id) if source.project_id and parsed else None
    if spec is not None and not model_gateway.may_embed(db, principal, spec.provider):
        raise HTTPException(status_code=403, detail="Ingesting this content source calls its project's embedding "
                                                    "model, which needs execute in the project")
    # Wipe prior chunks.
    db.query(AcsChunk).filter(AcsChunk.source_id == source.id).delete()

    if not parsed:
        source.ingestion_status = "FAILED"
        source.raw_content = content
        source.updated_at = now
        log = AcsIngestLog(
            id=uuid.uuid4().hex, source_id=source.id, event_type=event_type,
            chunk_count=0, status="FAILED",
            error_detail="empty document: no headings or text to chunk",
            created_at=now,
        )
        db.add(log)
        return {"status": "FAILED", "chunk_count": 0, "error_detail": log.error_detail}

    embeddings: List[Any] = [_embed(c["text"]) for c in parsed]
    embedding_note: Optional[str] = None
    if spec is not None:
        # The project's embedding model, through the gateway; if it cannot embed, the chunks keep
        # the hashed bag and the next retrieval embeds them again.
        try:
            vectors: List[List[float]] = []
            texts = [c["text"] for c in parsed]
            pending: list = []
            for start in range(0, len(texts), model_gateway.EMBED_TEXTS_MAX):
                vectors.extend(model_gateway.embed(spec.provider, spec.model, texts[start:start + model_gateway.EMBED_TEXTS_MAX],
                                                    db=db, pending=pending))
            model_gateway.write_recordings(db, spec.provider, pending)  # kept with the ingestion
            embeddings = [{"key": spec.key, "vector": vector} for vector in vectors]
        except model_gateway.EmbeddingUnavailable as exc:
            embedding_note = f"embedding provider unavailable, hashed embeddings kept: {exc}"[:500]
    for c, embedding in zip(parsed, embeddings):
        db.add(AcsChunk(
            id=uuid.uuid4().hex,
            source_id=source.id,
            heading_path=c["heading_path"],
            section_title=c["section_title"],
            text=c["text"],
            sequence_index=c["sequence_index"],
            embedding=embedding,
            created_at=now,
        ))
    source.ingestion_status = "INGESTED"
    source.raw_content = content
    source.last_ingested_at = now
    source.updated_at = now
    db.add(AcsIngestLog(
        id=uuid.uuid4().hex, source_id=source.id, event_type=event_type,
        chunk_count=len(parsed), status="INGESTED", error_detail=embedding_note, created_at=now,
    ))
    summary = {"status": "INGESTED", "chunk_count": len(parsed)}
    if spec is not None:
        summary["embedding"] = "hashed" if embedding_note else "model"
    return summary


def _authorize_source(db: Session, principal: Principal, src: AcsSource, permission: str) -> None:
    """A content source's project decides who reaches it.

    Sources had no project and no route named a caller, so anyone with `edit` listed every
    tenant's documentation, read its raw content and chunks, rewrote, re-ingested and
    deleted it, changed its visibility, and had AIP Assist quote it back through suggest,
    retrieve and query-with-sources. A source made before that has none and is reachable
    only by a principal who holds every project, until one is assigned.
    """
    caller = semantic_scope.effective_principal(principal)
    if src.project_id is None:
        if tenancy.accessible_project_ids(db, caller, permission) is not None:
            raise HTTPException(status_code=403, detail="This content source is not assigned to a project")
        return
    tenancy.assert_project_permission(db, caller, src.project_id, permission)


def source_for(db: Session, principal: Principal, source_id: str, permission: str) -> AcsSource:
    src = db.query(AcsSource).filter(AcsSource.id == source_id, AcsSource.ingestion_status != "DELETED").first()
    if not src:
        raise HTTPException(status_code=404, detail=f"AcsSource '{source_id}' not found")
    _authorize_source(db, principal, src, permission)
    return src


def _viewable_sources(db: Session, principal: Principal):
    """Sources in the caller's viewable projects; a source with no project is in none."""
    query = db.query(AcsSource)
    projects = tenancy.accessible_project_ids(db, semantic_scope.effective_principal(principal), "view")
    if projects is None:
        return query
    return query.filter(AcsSource.project_id.in_(projects)) if projects else query.filter(AcsSource.id == "__none__")


def _visibility_for(db: Session, source_id: str) -> Optional[AcsVisibility]:
    return db.query(AcsVisibility).filter(AcsVisibility.source_id == source_id).first()


def _is_in_scope(db: Session, source_id: str, scope_context: Optional[str]) -> bool:
    """always -> always visible; by_resource -> visible only if scope_context in resource_ids."""
    vis = _visibility_for(db, source_id)
    if vis is None or vis.scope_type == "always":
        return True
    # by_resource
    return scope_context is not None and scope_context in (vis.resource_ids or [])


def _retrieve(db: Session, source_id: str, query: str, k: int, spec: Optional[_ModelSpec] = None) -> List[Dict[str, Any]]:
    chunks = db.query(AcsChunk).filter(AcsChunk.source_id == source_id).all()
    scored = []
    for ch in chunks:
        score = _chunk_score(query, spec, ch.text, ch.embedding or [])
        scored.append({
            "chunk_id": ch.id,
            "source_id": ch.source_id,
            "heading_path": ch.heading_path,
            "section_title": ch.section_title,
            "text": ch.text,
            "sequence_index": ch.sequence_index,
            "score": score,
        })
    # Deterministic ordering: score desc, then sequence_index asc (stable tie-break).
    scored.sort(key=lambda r: (-r["score"], r["sequence_index"]))
    return scored[: max(0, k)]


# ---------------------------------------------------------------------------
# CRUD endpoints
# ---------------------------------------------------------------------------


@router.post("/aip/assist/sources", response_model=SourceRead)
def create_source(body: SourceCreate, db: Session = Depends(get_db),
                  principal: Principal = Depends(production_auth.current_principal)):
    tenancy.assert_project_permission(db, semantic_scope.effective_principal(principal), body.project_id, "edit")
    if body.source_type not in VALID_SOURCE_TYPES:
        raise HTTPException(status_code=422, detail=f"source_type must be one of {sorted(VALID_SOURCE_TYPES)}")
    src_id = body.id or uuid.uuid4().hex
    if db.query(AcsSource).filter(AcsSource.id == src_id).first():
        raise HTTPException(status_code=400, detail="AcsSource already exists")

    now = int(time.time())
    src = AcsSource(
        id=src_id,
        display_name=body.display_name,
        description=body.description,
        source_type=body.source_type,
        owner=body.owner,
        ingestion_status="PENDING",
        raw_content=body.content or "",
        project_id=body.project_id,
        created_at=now,
        updated_at=now,
    )
    db.add(src)
    db.flush()

    # Default visibility = always.
    db.add(AcsVisibility(
        id=uuid.uuid4().hex, source_id=src_id, scope_type="always",
        resource_ids=[], updated_at=now,
    ))

    summary = _ingest_source(db, src, body.content or "", event_type="registered", principal=principal)

    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex, actor=semantic_scope.principal_id(principal),
        event_type="aip_assist.content_source.created",
        subject_type="acs_source", subject_id=src_id,
        payload={"display_name": body.display_name, "project_id": body.project_id, **summary},
    ))
    db.commit()
    db.refresh(src)
    return src


@router.get("/aip/assist/sources", response_model=List[SourceRead])
def list_sources(db: Session = Depends(get_db), principal: Principal = Depends(production_auth.current_principal)):
    return (_viewable_sources(db, principal).filter(AcsSource.ingestion_status != "DELETED")
            .order_by(AcsSource.created_at).all())


@router.get("/aip/assist/sources/suggest")
def suggest_sources(prompt: str = Query(...), scope_context: Optional[str] = Query(None),
                    db: Session = Depends(get_db),
                    principal: Principal = Depends(production_auth.current_principal)):
    """Rank the caller's sources by their best chunk score for the prompt (respecting visibility)."""
    # Sources, their visibility and their chunks are read in batches of 500 sources, and chunks as
    # streamed columns, in place of a visibility query and every chunk row per source. Each source
    # keeps the chunk `_retrieve(k=1)` would return: highest score, then lowest sequence index.
    sources = (_viewable_sources(db, principal).filter(AcsSource.ingestion_status == "INGESTED")
               .with_entities(AcsSource.id, AcsSource.display_name, AcsSource.project_id).all())
    source_ids = [src.id for src in sources]
    visibility: Dict[str, Any] = {}
    for start in range(0, len(source_ids), 500):
        for vis in (db.query(AcsVisibility.source_id, AcsVisibility.scope_type, AcsVisibility.resource_ids)
                    .filter(AcsVisibility.source_id.in_(source_ids[start:start + 500])).all()):
            visibility.setdefault(vis.source_id, vis)

    def in_scope(source_id: str) -> bool:
        vis = visibility.get(source_id)
        if vis is None or vis.scope_type == "always":
            return True
        return scope_context is not None and scope_context in (vis.resource_ids or [])

    shown = [src for src in sources if in_scope(src.id)]
    shown_ids = [src.id for src in shown]
    specs = _model_specs(db, {src.project_id for src in shown}, prompt, principal)
    project_of = {src.id: src.project_id for src in shown}
    for project_id, spec in specs.items():
        _refresh_embeddings(db, spec, [src.id for src in shown if src.project_id == project_id])
    best: Dict[str, Any] = {}
    for start in range(0, len(shown_ids), 500):
        for chunk in (db.query(AcsChunk.source_id, AcsChunk.heading_path, AcsChunk.text,
                               AcsChunk.sequence_index, AcsChunk.embedding)
                      .filter(AcsChunk.source_id.in_(shown_ids[start:start + 500]))
                      .yield_per(500)):
            key = (-_chunk_score(prompt, specs.get(project_of.get(chunk.source_id)), chunk.text, chunk.embedding or []),
                   chunk.sequence_index)
            if chunk.source_id not in best or key < best[chunk.source_id][0]:
                best[chunk.source_id] = (key, chunk.heading_path)
    results = []
    for src in shown:
        top = best.get(src.id)
        results.append({
            "source_id": src.id,
            "display_name": src.display_name,
            "best_score": -top[0][0] if top else 0.0,
            "best_heading_path": top[1] if top else None,
        })
    results.sort(key=lambda r: (-r["best_score"], r["source_id"]))
    return {"prompt": prompt, "suggestions": results}


@router.get("/aip/assist/sources/ingest-logs")
def list_ingest_logs(source_id: Optional[str] = Query(None), db: Session = Depends(get_db),
                     principal: Principal = Depends(production_auth.current_principal)):
    # A log belongs to its source's project; a deleted source's log stays readable to that project.
    visible = _viewable_sources(db, principal).with_entities(AcsSource.id)
    q = db.query(AcsIngestLog).filter(AcsIngestLog.source_id.in_(visible))
    if source_id:
        q = q.filter(AcsIngestLog.source_id == source_id)
    logs = q.order_by(AcsIngestLog.seq).all()
    return {"count": len(logs), "logs": [
        {
            "id": l.id, "source_id": l.source_id, "event_type": l.event_type,
            "chunk_count": l.chunk_count, "status": l.status,
            "error_detail": l.error_detail, "created_at": l.created_at,
        } for l in logs
    ]}


@router.get("/aip/assist/sources/{source_id}", response_model=SourceRead)
def get_source(source_id: str, db: Session = Depends(get_db),
               principal: Principal = Depends(production_auth.current_principal)):
    return source_for(db, principal, source_id, "view")


@router.post("/aip/assist/sources/{source_id}/project", response_model=SourceRead)
def assign_source_project(source_id: str, body: SourceProjectAssign, db: Session = Depends(get_db),
                          principal: Principal = Depends(production_auth.current_principal)):
    """Move a content source into a project the caller can edit."""
    src = source_for(db, principal, source_id, "edit")
    tenancy.assert_project_permission(db, semantic_scope.effective_principal(principal), body.project_id, "edit")
    previous = src.project_id
    src.project_id = body.project_id
    src.updated_at = int(time.time())
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex, actor=semantic_scope.principal_id(principal),
        event_type="aip_assist.content_source.project_assigned",
        subject_type="acs_source", subject_id=source_id,
        payload={"from": previous, "to": body.project_id, "project_id": body.project_id},
    ))
    db.commit()
    db.refresh(src)
    return src


@router.patch("/aip/assist/sources/{source_id}", response_model=SourceRead)
def update_source(source_id: str, body: SourceUpdate, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    src = source_for(db, principal, source_id, "edit")
    now = int(time.time())
    if body.display_name is not None:
        src.display_name = body.display_name
    if body.description is not None:
        src.description = body.description
    if body.content is not None:
        _ingest_source(db, src, body.content, event_type="updated", principal=principal)
    src.updated_at = now
    db.commit()
    db.refresh(src)
    return src


@router.delete("/aip/assist/sources/{source_id}")
def delete_source(source_id: str, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    src = source_for(db, principal, source_id, "edit")
    now = int(time.time())
    db.query(AcsChunk).filter(AcsChunk.source_id == source_id).delete()
    db.query(AcsVisibility).filter(AcsVisibility.source_id == source_id).delete()
    db.add(AcsIngestLog(
        id=uuid.uuid4().hex, source_id=source_id, event_type="deleted",
        chunk_count=0, status="INGESTED", error_detail=None, created_at=now,
    ))
    # Preserve the source identity so its append-only ingest log remains valid.
    src.ingestion_status = "DELETED"
    src.raw_content = None
    src.updated_at = now
    db.commit()
    return {"deleted": True, "source_id": source_id}


# ---------------------------------------------------------------------------
# Visibility
# ---------------------------------------------------------------------------


@router.put("/aip/assist/sources/{source_id}/visibility", response_model=VisibilityRead)
def set_visibility(source_id: str, body: VisibilityUpdate, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    source_for(db, principal, source_id, "edit")
    if body.scope_type not in VALID_SCOPE_TYPES:
        raise HTTPException(status_code=422, detail=f"scope_type must be one of {sorted(VALID_SCOPE_TYPES)}")
    now = int(time.time())
    vis = _visibility_for(db, source_id)
    if vis is None:
        vis = AcsVisibility(id=uuid.uuid4().hex, source_id=source_id, updated_at=now)
        db.add(vis)
    vis.scope_type = body.scope_type
    vis.resource_ids = body.resource_ids
    vis.updated_at = now
    db.commit()
    db.refresh(vis)
    return vis


@router.get("/aip/assist/sources/{source_id}/visibility", response_model=VisibilityRead)
def get_visibility(source_id: str, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    source_for(db, principal, source_id, "view")
    vis = _visibility_for(db, source_id)
    if vis is None:
        raise HTTPException(status_code=404, detail="visibility not configured")
    return vis


# ---------------------------------------------------------------------------
# Content / reingest
# ---------------------------------------------------------------------------


@router.get("/aip/assist/sources/{source_id}/content")
def get_content(source_id: str, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    src = source_for(db, principal, source_id, "view")
    chunks = db.query(AcsChunk).filter(AcsChunk.source_id == source_id) \
        .order_by(AcsChunk.sequence_index).all()
    return {
        "source_id": source_id,
        "ingestion_status": src.ingestion_status,
        "raw_content": src.raw_content,
        "chunk_count": len(chunks),
        "chunks": [
            {
                "id": c.id, "heading_path": c.heading_path, "section_title": c.section_title,
                "text": c.text, "sequence_index": c.sequence_index,
            } for c in chunks
        ],
    }


@router.post("/aip/assist/sources/{source_id}/reingest")
def reingest_source(source_id: str, body: Optional[SourceUpdate] = None, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    src = source_for(db, principal, source_id, "edit")
    content = (body.content if body and body.content is not None else src.raw_content) or ""
    summary = _ingest_source(db, src, content, event_type="reingested", principal=principal)
    db.commit()
    return {"source_id": source_id, **summary}


# ---------------------------------------------------------------------------
# Retrieval / assist integration
# ---------------------------------------------------------------------------


@router.post("/aip/assist/sources/{source_id}/retrieve")
def retrieve(source_id: str, body: RetrieveRequest, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    src = source_for(db, principal, source_id, "view")
    if not _is_in_scope(db, source_id, body.scope_context):
        return {"source_id": source_id, "in_scope": False, "results": [], "count": 0}
    spec = _model_specs(db, [src.project_id], body.query, principal).get(src.project_id) if src.project_id else None
    if spec is not None:
        _refresh_embeddings(db, spec, [src.id])
    results = _retrieve(db, source_id, body.query, body.k, spec)
    return {
        "source_id": source_id,
        "in_scope": True,
        "query": body.query,
        "count": len(results),
        "results": results,
    }


@router.post("/aip/assist/query-with-sources")
def query_with_sources(body: QueryWithSourcesRequest, db: Session = Depends(get_db),
                       principal: Principal = Depends(production_auth.current_principal)):
    """Retrieve from each in-scope source, synthesize a deterministic templated answer
    with citations {source_id, heading_path}."""
    if body.source_ids:
        sources = []
        for sid in body.source_ids:
            sources.append(source_for(db, principal, sid, "view"))
    else:
        sources = _viewable_sources(db, principal).filter(AcsSource.ingestion_status == "INGESTED").all()

    collected: List[Dict[str, Any]] = []
    shown = [src for src in sources
             if src.ingestion_status == "INGESTED" and _is_in_scope(db, src.id, body.scope_context)]
    specs = _model_specs(db, {src.project_id for src in shown}, body.prompt, principal)
    for project_id, spec in specs.items():
        _refresh_embeddings(db, spec, [src.id for src in shown if src.project_id == project_id])
    for src in shown:
        for r in _retrieve(db, src.id, body.prompt, body.k, specs.get(src.project_id)):
            collected.append(r)

    collected.sort(key=lambda r: (-r["score"], r["source_id"], r["sequence_index"]))
    top = collected[: max(1, body.k)] if collected else []

    citations = [{"source_id": r["source_id"], "heading_path": r["heading_path"]} for r in top]
    if top:
        snippets = " ".join(r["text"] for r in top)
        answer = f"Based on {len(top)} retrieved passage(s): {snippets}"
    else:
        answer = "No relevant content sources found for this prompt."

    return {
        "prompt": body.prompt,
        "answer": answer,
        "citations": citations,
        "retrieved": top,
    }
