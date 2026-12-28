"""Semantic mode of global search (A7 of PLAN_AIP_ROUND_2026-12-25).

`GET /search?mode=semantic&project_id=...&q=...` embeds the query with the project's
embedding provider (an ACTIVE model gateway provider whose configuration names
`embedding_model`) and ranks a bounded candidate set by cosine similarity:

- object types of the project,
- objects of the project; what is embedded has every sensitive property masked, whoever
  asks, so a masked value never reaches the provider or shapes a score (the title shown
  follows the caller's own mask, as substring search does),
- content-source passages of the project that the caller can already read (sources whose
  visibility is `always`; a by-resource source needs its resource and is left out here).

Every candidate comes from the same project-scoped reads the substring search and the
content-source routes use; semantic mode never widens what a caller can see. The default
mode stays the substring search in platform_core.
"""

from __future__ import annotations

import hashlib
import threading
from array import array
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from . import model_gateway, models, production_auth, property_masking, semantic_scope, workspace_routes

SEMANTIC_KINDS = ("object_type", "object", "content_source")
CANDIDATES_PER_KIND = 200      # rows of each kind ranked; the read is cut here, in id order
CANDIDATE_TEXT_CHARS = 2000    # text embedded per candidate
QUERY_CHARS_MAX = 2000
_CACHE_MAX = 4096
_CACHE_BYTES_MAX = 64 * 1024 * 1024  # 4-byte floats: e.g. 4,096 vectors of 4,096 dimensions

# Vectors of candidate texts, by (provider/model key, text digest): a repeated search does not
# embed the same text again. It holds only texts a caller was allowed to read, under that key.
# Stored as 4-byte floats (`array('f')`, not a list of Python floats at ~32 bytes each) and
# bounded both in entries and in bytes, least recently used out first.
_vector_cache: "OrderedDict[Tuple[str, str], array]" = OrderedDict()
_cache_bytes = 0
# Requests run on a thread pool: a `get` then `move_to_end` from one thread and an eviction from
# another raised KeyError, and two `_cache_bytes +=` could lose one (F1, PLAN_EVALS_ROUND_2026-12-28).
# Every read and write of the cache and its byte count holds this lock; no embedding call does.
_cache_lock = threading.Lock()


def _cache_put(key: Tuple[str, str], vector: List[float]) -> None:
    global _cache_bytes
    packed = array("f", vector)
    size = packed.itemsize * len(packed)
    if size > _CACHE_BYTES_MAX:
        return
    with _cache_lock:
        old = _vector_cache.pop(key, None)
        if old is not None:
            _cache_bytes -= old.itemsize * len(old)
        _vector_cache[key] = packed
        _cache_bytes += size
        while _vector_cache and (len(_vector_cache) > _CACHE_MAX or _cache_bytes > _CACHE_BYTES_MAX):
            _, evicted = _vector_cache.popitem(last=False)
            _cache_bytes -= evicted.itemsize * len(evicted)


def _cache_get(key: Tuple[str, str]) -> Optional[List[float]]:
    """The cached vector, marked as just used; None when it is not (or no longer) cached."""
    with _cache_lock:
        cached = _vector_cache.get(key)
        if cached is None:
            return None
        _vector_cache.move_to_end(key)
        return list(cached)


def _cosine(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5 or 1.0
    nb = sum(y * y for y in b) ** 0.5 or 1.0
    return dot / (na * nb)


def _vectors(db: Session, principal: Any, provider: Any, model: str, key: str, texts: List[str]) -> List[List[float]]:
    digests = [hashlib.sha256(text.encode("utf-8")).hexdigest() for text in texts]
    with _cache_lock:
        missing = sorted({digest: text for digest, text in zip(digests, texts)
                          if (key, digest) not in _vector_cache}.items())
    fresh: Dict[str, List[float]] = {}
    if missing:
        vectors = model_gateway.embed_as(db, principal, provider, model, [text for _, text in missing], "semantic_search")
        for (digest, _), vector in zip(missing, vectors):
            fresh[digest] = vector
            _cache_put((key, digest), vector)
    found = []
    for digest in digests:
        vector = fresh.get(digest)
        if vector is None:
            vector = _cache_get((key, digest))
        if vector is None:  # evicted by a very large search: embed it on its own
            vector = model_gateway.embed_as(db, principal, provider, model, [texts[digests.index(digest)]],
                                            "semantic_search")[0]
        found.append(vector)
    return found


def _object_title(properties: Dict[str, Any], object_id: str) -> str:
    for field in ("name", "title"):
        value = properties.get(field)
        if value not in (None, "", property_masking.MASK_VALUE):
            return str(value)
    return object_id


def _object_text(title: str, type_id: str, properties: Dict[str, Any]) -> str:
    parts = [title, type_id]
    for key in sorted(properties):
        value = properties[key]
        if key in {"name", "title"} or value == property_masking.MASK_VALUE:
            continue
        if isinstance(value, str) and value:
            parts.append(f"{key}: {value}")
    return ". ".join(parts)[:CANDIDATE_TEXT_CHARS]


def _candidates(db: Session, principal: production_auth.Principal, project_id: str, kinds: List[str]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if "object_type" in kinds:
        o_type = models.ObjectType
        for row in (semantic_scope.accessible_query(db, principal, o_type).filter(o_type.project_id == project_id)
                    .order_by(o_type.id).limit(CANDIDATES_PER_KIND).all()):
            title = row.display_name or row.id
            rows.append({
                "kind": "object_type", "id": row.id, "title": title,
                "subtitle": row.description or "Ontology object type",
                "url": workspace_routes.workspace_href("object-explorer", type=row.id),
                "app_url": workspace_routes.workspace_href("object-explorer", type=row.id),
                "project_id": row.project_id,
                "text": f"{title}. {row.description or ''}"[:CANDIDATE_TEXT_CHARS],
            })
    if "object" in kinds:
        obj = models.ObjectInstance
        found = (semantic_scope.accessible_query(db, principal, obj).filter(obj.project_id == project_id)
                 .order_by(obj.id).limit(CANDIDATES_PER_KIND).all())
        type_ids = {row.object_type_id for row in found}
        mask = property_masking.for_principal(db, principal, project_ids=[project_id], object_type_ids=type_ids)
        # What is embedded is masked for every caller, a cleared one too: a sensitive value is
        # never sent to an embedding provider, and so never shapes a score.
        sent_mask = property_masking.uncleared(db, project_ids=[project_id], object_type_ids=type_ids)
        for row in found:
            title = _object_title(mask.properties(row.object_type_id, dict(row.properties or {})) or {}, row.id)
            properties = sent_mask.properties(row.object_type_id, dict(row.properties or {})) or {}
            sent_title = _object_title(properties, row.id)
            app_url = (workspace_routes.app_url("object", row.id, type=row.object_type_id)
                       if "object" in workspace_routes.KINDS else None)
            rows.append({
                "kind": "object", "id": row.id, "title": title, "subtitle": f"{row.object_type_id} object",
                "url": f"/objects/{row.object_type_id}/{row.id}/profile", "app_url": app_url,
                "project_id": row.project_id, "text": _object_text(sent_title, row.object_type_id, properties),
            })
    return rows


def _content_source_rows(db: Session, principal: production_auth.Principal, project_id: str,
                         spec: Any) -> List[Tuple[Dict[str, Any], Optional[List[float]]]]:
    """Passages of the project's readable, always-visible sources, with their stored model vectors
    (embedded again first if the provider or model changed)."""
    from . import aip_content_sources as acs

    sources = (acs._viewable_sources(db, principal)
               .filter(acs.AcsSource.project_id == project_id, acs.AcsSource.ingestion_status == "INGESTED")
               .with_entities(acs.AcsSource.id, acs.AcsSource.display_name)
               .order_by(acs.AcsSource.id).limit(CANDIDATES_PER_KIND).all())
    hidden = {row.source_id for row in (db.query(acs.AcsVisibility.source_id)
                                        .filter(acs.AcsVisibility.source_id.in_([src.id for src in sources]),
                                                acs.AcsVisibility.scope_type != "always")
                                        .limit(CANDIDATES_PER_KIND).all())}
    shown = {src.id: src.display_name for src in sources if src.id not in hidden}
    if not shown:
        return []
    acs._refresh_embeddings(db, spec, list(shown))  # commits its own vectors, not this read's session
    out = []
    for chunk in (db.query(acs.AcsChunk.id, acs.AcsChunk.source_id, acs.AcsChunk.heading_path, acs.AcsChunk.text,
                           acs.AcsChunk.embedding)
                  .filter(acs.AcsChunk.source_id.in_(list(shown)))
                  .order_by(acs.AcsChunk.source_id, acs.AcsChunk.sequence_index).limit(CANDIDATES_PER_KIND).all()):
        row = {
            "kind": "content_source", "id": chunk.id, "title": chunk.heading_path or shown[chunk.source_id],
            "subtitle": f"Passage of {shown[chunk.source_id]}", "url": f"/aip/assist/sources/{chunk.source_id}",
            "app_url": None, "project_id": project_id, "source_id": chunk.source_id,
            "text": (chunk.text or "")[:CANDIDATE_TEXT_CHARS],
        }
        out.append((row, acs._model_vector(chunk.embedding, spec.key)))
    return out


def search(db: Session, principal: production_auth.Principal, q: str, kinds: List[str], limit: int,
           project_id: Optional[str]) -> Dict[str, Any]:
    if not project_id:
        raise HTTPException(status_code=422, detail="mode=semantic needs project_id: the project whose embedding model ranks")
    semantic_scope.assert_project(db, principal, project_id, "view")
    wanted = {kind.strip().lower() for kind in kinds if kind and kind.strip()}
    unknown = sorted(wanted - set(SEMANTIC_KINDS))
    if unknown:
        raise HTTPException(status_code=422, detail={
            "message": f"semantic search answers kinds {', '.join(SEMANTIC_KINDS)}; not {', '.join(unknown)}",
            "unknown": unknown})
    asked = [kind for kind in SEMANTIC_KINDS if not wanted or kind in wanted]
    query = (q or "").strip()
    if not query:
        raise HTTPException(status_code=422, detail="mode=semantic needs a query")
    if len(query) > QUERY_CHARS_MAX:
        raise HTTPException(status_code=422, detail=f"q is {len(query)} characters; semantic search reads at most {QUERY_CHARS_MAX}")
    found = model_gateway.embedding_provider_for_project(db, project_id)
    if found is None:
        raise HTTPException(status_code=409, detail="This project has no embedding provider: an ACTIVE model gateway "
                                                    "provider whose configuration names embedding_model")
    provider, model = found
    if not model_gateway.may_embed(db, principal, provider):
        # The project's model is called with its secret on the caller's behalf: running a
        # model, which needs execute (review finding 5). Substring search stays open to readers.
        raise HTTPException(status_code=403, detail="mode=semantic calls this project's embedding model, which "
                                                    "needs execute in the project; search without mode=semantic")
    key = model_gateway.embedding_key(provider, model)
    limit = max(1, min(limit, 250))
    try:
        query_vector = model_gateway.embed_as(db, principal, provider, model, [query], "semantic_search")[0]
        rows = _candidates(db, principal, project_id, asked)
        vectors = _vectors(db, principal, provider, model, key, [row["text"] for row in rows]) if rows else []
        pairs = list(zip(rows, vectors))
        if "content_source" in asked:
            from .aip_content_sources import _ModelSpec

            spec = _ModelSpec(provider, model, key, principal=principal)
            passages = _content_source_rows(db, principal, project_id, spec)
            missing = [row for row, vector in passages if vector is None]
            embedded = iter(_vectors(db, principal, provider, model, key, [row["text"] for row in missing]) if missing else [])
            pairs.extend((row, vector if vector is not None else next(embedded)) for row, vector in passages)
    except model_gateway.EmbeddingUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"The embedding provider could not embed: {exc}") from exc
    counts = {kind: 0 for kind in asked}
    results = []
    for row, vector in pairs:
        counts[row["kind"]] += 1
        item = {key_: value for key_, value in row.items() if key_ != "text"}
        item["score"] = round(_cosine(query_vector, vector), 6)
        results.append(item)
    results.sort(key=lambda row: (-row["score"], row["kind"], row["title"], row["id"]))
    page = results[:limit]
    return {"query": q, "mode": "semantic", "project_id": project_id, "model": model,
            "count": len(page), "total": len(results), "counts": counts, "results": page,
            "candidates_per_kind": CANDIDATES_PER_KIND}



def rank_objects_of_type(db: Session, principal: production_auth.Principal, *, provider: Any, model: str,
                         object_type_id: str, project_ids: Any, query: str) -> Dict[str, Any]:
    """The objects of one type ranked against `query`, for the `semantic_search` agent tool (N5 of
    PLAN_EVALS_ROUND_2026-12-28). The caller has checked the type, the project and the permission.

    The candidates are the type's first CANDIDATES_PER_KIND objects in `project_ids`, by id. As in
    `search`, what is embedded has every sensitive property masked, whoever asks, and so does the
    title returned: it is chosen from the masked properties, so it never holds a masked value even
    for a cleared caller whose answer is stored for others. Raises `model_gateway.EmbeddingUnavailable`
    (or its subclass `EmbeddingNotPermitted`)."""
    obj = models.ObjectInstance
    projects = sorted({str(item) for item in project_ids})
    found = (db.query(obj.id, obj.properties)
             .filter(obj.object_type_id == object_type_id, obj.project_id.in_(projects))
             .order_by(obj.id).limit(CANDIDATES_PER_KIND).all())
    if not found:
        return {"results": [], "candidates": 0, "candidates_truncated": False}
    sent_mask = property_masking.uncleared(db, project_ids=projects, object_type_ids=[object_type_id])
    key = model_gateway.embedding_key(provider, model)
    query_vector = model_gateway.embed_as(db, principal, provider, model, [query], "semantic_search")[0]
    titles, texts = [], []
    for row in found:
        properties = sent_mask.properties(object_type_id, dict(row.properties or {})) or {}
        title = _object_title(properties, row.id)
        titles.append(title)
        texts.append(_object_text(title, object_type_id, properties))
    vectors = _vectors(db, principal, provider, model, key, texts)
    results = [{"id": row.id, "title": title, "score": round(_cosine(query_vector, vector), 6)}
               for row, title, vector in zip(found, titles, vectors)]
    results.sort(key=lambda item: (-item["score"], item["id"]))
    return {"results": results, "candidates": len(found), "candidates_truncated": len(found) >= CANDIDATES_PER_KIND}
