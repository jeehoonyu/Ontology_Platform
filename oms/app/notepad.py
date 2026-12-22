"""
Notepad & Reports local equivalent. A Notepad document combines formatted text
with LIVE embedded artifacts (object references, object tables, metric cards) that
resolve against the ontology at render time — mirroring Foundry Notepad as
documented in the public Foundry documentation. Deterministic and local.
"""
import time
import uuid
from typing import Optional, List, Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import String, Integer, JSON, func
from sqlalchemy.orm import Mapped, mapped_column, Session
from pydantic import BaseModel, ConfigDict, Field

from .database import Base, get_db
from . import models, models_action, production_auth, property_masking, semantic_scope, templating, tenancy
from .production_auth import Principal

router = APIRouter(tags=["notepad"])


def _now() -> int:
    return int(time.time())


# ---------------------------------------------------------------------------
# ORM model
# ---------------------------------------------------------------------------
class NotepadDocument(Base):
    __tablename__ = "notepad_documents"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    title: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String, default="document")  # document/report
    owner: Mapped[str] = mapped_column(String, default="system")
    # blocks: [{type: text|heading|object_reference|object_table|metric|chart|embed, ...}]
    blocks: Mapped[list] = mapped_column(JSON, default=list)
    # The project that owns the document. Documents made before documents had projects
    # have none: only a principal holding every project reaches them until one is
    # assigned (migration 0051).
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


class NptTemplate(Base):
    """
    First-class, reusable Notepad TEMPLATE. Mirrors Foundry Notepad templates:
    a parameterized document fragment whose body blocks can be instantiated into a
    live document, with declared inputs bound to specific blocks. Deterministic/local.
    """
    __tablename__ = "npt_templates"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    # inputs: [{name: str, type: string|number|object, default: Any|None, required: bool}]
    inputs: Mapped[list] = mapped_column(JSON, default=list)
    # widget_bindings: [{block_ref: str, input_name: str}]
    widget_bindings: Mapped[list] = mapped_column(JSON, default=list)
    # body: [block template dict], each may carry a "ref" used by widget_bindings
    body: Mapped[list] = mapped_column(JSON, default=list)
    # The project that owns the template; None for one made before templates had projects.
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class DocumentCreate(BaseModel):
    id: Optional[str] = None
    title: str
    kind: str = "document"
    owner: str = "system"
    blocks: List[Dict[str, Any]] = Field(default_factory=list)
    project_id: str = Field(default="default", pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    title: str
    kind: str
    owner: str
    blocks: List[Any]
    project_id: Optional[str] = None
    created_at: int
    updated_at: int


class BlocksUpdate(BaseModel):
    blocks: List[Dict[str, Any]]


class ExportRequest(BaseModel):
    format: str = "pdf"  # pdf/html/markdown


# ---- Template schemas -----------------------------------------------------
NPT_INPUT_TYPES = {"string", "number", "object"}


class TemplateInputSpec(BaseModel):
    name: str
    type: str = "string"  # string/number/object
    default: Optional[Any] = None
    required: bool = False


class TemplateBindingSpec(BaseModel):
    block_ref: str
    input_name: str


class TemplateCreate(BaseModel):
    id: Optional[str] = None
    name: str
    inputs: List[TemplateInputSpec] = Field(default_factory=list)
    widget_bindings: List[TemplateBindingSpec] = Field(default_factory=list)
    body: List[Dict[str, Any]] = Field(default_factory=list)
    project_id: str = Field(default="default", pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


class TemplateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    inputs: List[Any]
    widget_bindings: List[Any]
    body: List[Any]
    project_id: Optional[str] = None
    created_at: int
    updated_at: int


class ProjectAssign(BaseModel):
    project_id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


class TemplateInputsBody(BaseModel):
    inputs: Dict[str, Any] = Field(default_factory=dict)


class FromTemplateRequest(BaseModel):
    template_id: str
    inputs: Dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Project boundaries for live blocks
# ---------------------------------------------------------------------------
class LiveScope:
    """What a render may resolve: objects and object types in the caller's projects, masked.

    A document's project decides who reads its text; every live block in it still
    resolves as the reader. An object or object type outside the reader's projects reads
    exactly as one that does not exist, and a block that computes over a masked property
    says so instead of returning the value.
    """

    def __init__(self, db: Session, principal: Principal):
        self.db = db
        self.projects = semantic_scope.visible_projects(db, principal)
        # Every project: a type whose project comes from `__manager` still has its specs read.
        self.mask = property_masking.for_principal(db, principal)

        self._objects: Dict[str, Optional["models.ObjectInstance"]] = {}
        self._types: Dict[str, Optional["models.ObjectType"]] = {}

    def prefetch(self, blocks: Any) -> "LiveScope":
        """Read every object and object type `blocks` name, 500 ids a query.

        A render resolved each object reference and each block's type with a read of its own,
        and a document may hold any number of blocks. What is read here is kept for the render;
        an id it does not hold, a missing one included, answers as `db.get` did.
        """
        blocks = [block for block in (blocks or []) if isinstance(block, dict)]
        object_ids = [block.get("object_id") for block in blocks if block.get("type") == "object_reference"]
        type_ids = [block.get("object_type_id") for block in blocks]
        for wanted, model, cache in ((object_ids, models.ObjectInstance, self._objects),
                                     (type_ids, models.ObjectType, self._types)):
            keys = {key for key in wanted if isinstance(key, str) and key}
            found = semantic_scope.rows_by_id(self.db, model, keys)
            cache.update({key: found.get(key) for key in keys})
        return self

    def _in(self, project_id: Optional[str]) -> bool:
        return self.projects is None or project_id in self.projects

    def object(self, object_id: Any) -> Optional["models.ObjectInstance"]:
        if not (isinstance(object_id, str) and object_id):
            return None
        obj = self._objects[object_id] if object_id in self._objects else self.db.get(models.ObjectInstance, object_id)
        return obj if obj is not None and self._in(obj.project_id) else None

    def properties(self, obj: Optional["models.ObjectInstance"]) -> Any:
        return self.mask.properties(obj.object_type_id, obj.properties) if obj is not None else None

    def type_project(self, object_type_id: Any) -> Optional[str]:
        """The type's project if the caller may read it, else None (as for a missing type)."""
        if not (isinstance(object_type_id, str) and object_type_id):
            return None
        ot = self._types[object_type_id] if object_type_id in self._types else self.db.get(models.ObjectType, object_type_id)
        if ot is None:
            return None
        project = semantic_scope.object_type_project(ot)
        return project if self._in(project) else None

    def masked(self, object_type_id: Any, fields: List[Any]) -> List[str]:
        return sorted({name for names in self.mask.masked_uses(object_type_id, {"use": fields}).values() for name in names})


def _actor(principal: Principal) -> str:
    return semantic_scope.principal_id(principal)


def _authorize_notepad_row(db: Session, principal: Principal, project_id: Optional[str], permission: str,
                           label: str) -> None:
    """A document's or template's project decides who reaches it.

    Notepad rows had no project, so any caller listed, read, rewrote and exported every
    tenant's documents and templates. A row with no project predates that; only a
    principal who holds every project reaches it, until one is assigned.
    """
    caller = semantic_scope.effective_principal(principal)
    if project_id is None:
        if tenancy.accessible_project_ids(db, caller, permission) is not None:
            raise HTTPException(status_code=403, detail=f"This {label} is not assigned to a project")
        return
    tenancy.assert_project_permission(db, caller, project_id, permission)


def document_for(db: Session, principal: Principal, document_id: str, permission: str) -> "NotepadDocument":
    doc = db.get(NotepadDocument, document_id)
    if not doc:
        raise HTTPException(status_code=404, detail="NotepadDocument not found")
    _authorize_notepad_row(db, principal, doc.project_id, permission, "document")
    return doc


def template_for(db: Session, principal: Principal, template_id: str, permission: str) -> "NptTemplate":
    tpl = db.get(NptTemplate, template_id)
    if not tpl:
        raise HTTPException(status_code=404, detail="NptTemplate not found")
    _authorize_notepad_row(db, principal, tpl.project_id, permission, "template")
    return tpl


def _in_visible_projects(db: Session, principal: Principal, query, project_column, id_column):
    projects = tenancy.accessible_project_ids(db, semantic_scope.effective_principal(principal), "view")
    if projects is None:
        return query
    # A row with no project is in no project, so it falls out here.
    return query.filter(project_column.in_(projects)) if projects else query.filter(id_column == "__none__")


def _assign_project(db: Session, principal: Principal, row, body: "ProjectAssign", event_type: str, subject_type: str):
    tenancy.assert_project_permission(db, semantic_scope.effective_principal(principal), body.project_id, "edit")
    previous = row.project_id
    row.project_id = body.project_id
    row.updated_at = _now()
    db.add(models_action.AuditLog(id=uuid.uuid4().hex, actor=_actor(principal), event_type=event_type,
                                  subject_type=subject_type, subject_id=row.id,
                                  payload={"from": previous, "to": body.project_id, "project_id": body.project_id}))
    db.commit(); db.refresh(row)
    return row


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@router.post("/notepad/documents", response_model=DocumentRead, status_code=201)
def create_document(body: DocumentCreate, db: Session = Depends(get_db),
                    principal: Principal = Depends(production_auth.current_principal)):
    tenancy.assert_project_permission(db, semantic_scope.effective_principal(principal), body.project_id, "edit")
    did = body.id or uuid.uuid4().hex
    if db.get(NotepadDocument, did):
        raise HTTPException(status_code=400, detail="NotepadDocument already exists")
    now = _now()
    doc = NotepadDocument(id=did, title=body.title, kind=body.kind, owner=body.owner,
                          blocks=body.blocks, project_id=body.project_id, created_at=now, updated_at=now)
    db.add(doc)
    db.add(models_action.AuditLog(id=uuid.uuid4().hex, actor=_actor(principal), event_type="notepad.document.created",
                                  subject_type="notepad_document", subject_id=did,
                                  payload={"kind": body.kind, "project_id": body.project_id}))
    db.commit(); db.refresh(doc)
    return doc


@router.get("/notepad/documents", response_model=List[DocumentRead])
def list_documents(kind: Optional[str] = Query(default=None), db: Session = Depends(get_db),
                   principal: Principal = Depends(production_auth.current_principal)):
    q = _in_visible_projects(db, principal, db.query(NotepadDocument),
                             NotepadDocument.project_id, NotepadDocument.id)
    if kind:
        q = q.filter(NotepadDocument.kind == kind)
    return q.all()


@router.get("/notepad/documents/{document_id}", response_model=DocumentRead)
def get_document(document_id: str, db: Session = Depends(get_db),
                 principal: Principal = Depends(production_auth.current_principal)):
    return document_for(db, principal, document_id, "view")


# POST /notepad/documents/{id}/project -- assign a document to a project. Reaching an
# unassigned document takes every project, so this is how an administrator gives one an owner.
@router.post("/notepad/documents/{document_id}/project", response_model=DocumentRead)
def assign_document_project(document_id: str, body: ProjectAssign, db: Session = Depends(get_db),
                            principal: Principal = Depends(production_auth.current_principal)):
    doc = document_for(db, principal, document_id, "edit")
    return _assign_project(db, principal, doc, body, "notepad.document.project_assigned", "notepad_document")


@router.put("/notepad/documents/{document_id}/blocks", response_model=DocumentRead)
def update_blocks(document_id: str, body: BlocksUpdate, db: Session = Depends(get_db),
                  principal: Principal = Depends(production_auth.current_principal)):
    doc = document_for(db, principal, document_id, "edit")
    doc.blocks = body.blocks
    doc.updated_at = _now()
    db.commit(); db.refresh(doc)
    return doc


@router.get("/notepad/documents/{document_id}/render")
def render_document(document_id: str, db: Session = Depends(get_db),
                    principal: Principal = Depends(production_auth.current_principal)):
    """Resolve embedded live artifacts against the current ontology state, as the caller."""
    doc = document_for(db, principal, document_id, "view")
    scope = LiveScope(db, principal).prefetch(doc.blocks)

    # Every count the blocks need, grouped by type and project in one query per 500 types,
    # in place of a count per block (K10 of GOAL_CONTINUOUS: a 20-block document counted 20
    # times).
    counted: Dict[tuple, int] = {}
    wanted = sorted({(str(block.get("object_type_id")), scope.type_project(block.get("object_type_id")))
                     for block in (doc.blocks or []) if isinstance(block, dict)
                     and (block.get("type") == "object_table"
                          or (block.get("type") == "metric" and block.get("agg", "count") == "count"))
                     and block.get("object_type_id") and scope.type_project(block.get("object_type_id"))})
    for start in range(0, len(wanted), 500):
        batch = wanted[start:start + 500]
        for type_id, project_id, number in (db.query(models.ObjectInstance.object_type_id, models.ObjectInstance.project_id, func.count())
                                            .filter(models.ObjectInstance.object_type_id.in_({item[0] for item in batch}),
                                                    models.ObjectInstance.project_id.in_({item[1] for item in batch}))
                                            .group_by(models.ObjectInstance.object_type_id, models.ObjectInstance.project_id)):
            counted[(type_id, project_id)] = int(number)
    # And the first five ids of each table block's type, numbered within each type by id.
    samples: Dict[tuple, List[str]] = {}
    tables = sorted({pair for pair in wanted if any(
        isinstance(block, dict) and block.get("type") == "object_table" and str(block.get("object_type_id")) == pair[0]
        for block in (doc.blocks or []))})
    for start in range(0, len(tables), 500):
        batch = tables[start:start + 500]
        position = func.row_number().over(partition_by=(models.ObjectInstance.object_type_id, models.ObjectInstance.project_id),
                                          order_by=models.ObjectInstance.id).label("position")
        numbered = (db.query(models.ObjectInstance.object_type_id.label("type_id"), models.ObjectInstance.project_id.label("project_id"),
                             models.ObjectInstance.id.label("object_id"), position)
                    .filter(models.ObjectInstance.object_type_id.in_({item[0] for item in batch}),
                            models.ObjectInstance.project_id.in_({item[1] for item in batch}))
                    .subquery())
        for type_id, project_id, object_id in (db.query(numbered.c.type_id, numbered.c.project_id, numbered.c.object_id)
                                               .filter(numbered.c.position <= 5)
                                               .order_by(numbered.c.type_id, numbered.c.project_id, numbered.c.position)):
            samples.setdefault((type_id, project_id), []).append(object_id)

    resolved: List[Dict[str, Any]] = []
    for block in (doc.blocks or []):
        btype = block.get("type")
        if btype in ("text", "heading"):
            resolved.append({"type": btype, "content": block.get("content", "")})
        elif btype == "object_reference":
            oid = block.get("object_id")
            obj = scope.object(oid)
            resolved.append({
                "type": btype, "object_id": oid,
                "resolved": scope.properties(obj),
                "exists": obj is not None,
            })
        elif btype in ("object_table", "metric"):
            otype = block.get("object_type_id")
            project = scope.type_project(otype)
            # A block shows a count, a few sample ids or one folded number, so the
            # type's objects are counted and streamed in SQL, never loaded whole.
            instances = (db.query(models.ObjectInstance)
                         .filter(models.ObjectInstance.object_type_id == otype,
                                 models.ObjectInstance.project_id == project)) if project else None
            if btype == "metric":
                field = block.get("field")
                masked = scope.masked(otype, [field]) if field and block.get("agg", "count") != "count" else []
                if masked:
                    resolved.append({"type": "metric", "object_type_id": otype, "agg": block.get("agg", "count"),
                                     "field": field, "value": None, "masked_fields": masked})
                    continue
                agg = block.get("agg", "count")
                if agg == "count":
                    value = counted.get((str(otype), project), 0) if instances is not None else 0
                else:
                    total, numbers = 0, 0
                    if field and instances is not None:
                        for (properties,) in instances.with_entities(models.ObjectInstance.properties).yield_per(1000):
                            item = (properties or {}).get(field)
                            if isinstance(item, (int, float)):
                                total += item
                                numbers += 1
                    value = total if agg == "sum" else (total / numbers if numbers else 0)
                resolved.append({"type": "metric", "object_type_id": otype, "agg": agg, "field": field, "value": value})
            else:
                resolved.append({
                    "type": "object_table", "object_type_id": otype,
                    "row_count": counted.get((str(otype), project), 0) if instances is not None else 0,
                    "sample_ids": samples.get((str(otype), project), []) if instances is not None else [],
                })
        else:
            resolved.append(dict(block))
    return {"document_id": document_id, "title": doc.title, "kind": doc.kind, "blocks": resolved}


@router.post("/notepad/documents/{document_id}/export")
def export_document(document_id: str, body: ExportRequest, db: Session = Depends(get_db),
                    principal: Principal = Depends(production_auth.current_principal)):
    doc = document_for(db, principal, document_id, "view")
    db.add(models_action.AuditLog(id=uuid.uuid4().hex, actor=_actor(principal), event_type="notepad.document.exported",
                                  subject_type="notepad_document", subject_id=document_id,
                                  payload={"format": body.format, "project_id": doc.project_id}))
    db.commit()
    return {
        "document_id": document_id, "title": doc.title, "format": body.format,
        "block_count": len(doc.blocks or []),
        "artifact": f"{doc.title.replace(' ', '_')}.{body.format}",
        "status": "generated",
    }


# ---------------------------------------------------------------------------
# Template resource (first-class, reusable, parameterized document fragments)
# ---------------------------------------------------------------------------
def _type_matches(value: Any, declared: str) -> bool:
    """Type-check an input value against a declared template input type."""
    if declared == "string":
        return isinstance(value, str)
    if declared == "number":
        # accept int/float but not bool (which is an int subclass)
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if declared == "object":
        return isinstance(value, dict)
    # unknown declared type -> accept (validation of the spec happens at create)
    return True


def _validate_template_inputs(tpl: NptTemplate, supplied: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Validate supplied inputs against the template's declared inputs.
    Returns a list of error dicts (empty == valid). Errors: missing required
    inputs and type mismatches (string/number/object).
    """
    errors: List[Dict[str, Any]] = []
    for spec in (tpl.inputs or []):
        name = spec.get("name")
        declared = spec.get("type", "string")
        required = bool(spec.get("required", False))
        if name not in supplied:
            if required:
                errors.append({"input": name, "error": "missing_required"})
            continue
        if not _type_matches(supplied[name], declared):
            errors.append({"input": name, "error": "type_mismatch", "expected": declared})
    return errors


def _resolved_inputs(tpl: NptTemplate, supplied: Dict[str, Any]) -> Dict[str, Any]:
    """Merge declared defaults with supplied values (supplied wins)."""
    values: Dict[str, Any] = {}
    for spec in (tpl.inputs or []):
        name = spec.get("name")
        if name is None:
            continue
        if "default" in spec and spec.get("default") is not None:
            values[name] = spec.get("default")
    values.update(supplied)
    return values


@router.post("/notepad/templates", response_model=TemplateRead, status_code=201)
def create_template(body: TemplateCreate, db: Session = Depends(get_db),
                    principal: Principal = Depends(production_auth.current_principal)):
    tenancy.assert_project_permission(db, semantic_scope.effective_principal(principal), body.project_id, "edit")
    tid = body.id or uuid.uuid4().hex
    if db.get(NptTemplate, tid):
        raise HTTPException(status_code=400, detail="NptTemplate already exists")
    for spec in body.inputs:
        if spec.type not in NPT_INPUT_TYPES:
            raise HTTPException(
                status_code=422,
                detail=f"Input '{spec.name}' has invalid type '{spec.type}'; must be one of {sorted(NPT_INPUT_TYPES)}",
            )
    now = _now()
    tpl = NptTemplate(
        id=tid,
        name=body.name,
        inputs=[s.model_dump() for s in body.inputs],
        widget_bindings=[b.model_dump() for b in body.widget_bindings],
        body=body.body,
        project_id=body.project_id,
        created_at=now,
        updated_at=now,
    )
    db.add(tpl)
    db.add(models_action.AuditLog(id=uuid.uuid4().hex, actor=_actor(principal), event_type="notepad.template.created",
                                  subject_type="notepad_template", subject_id=tid,
                                  payload={"name": body.name, "input_count": len(body.inputs),
                                           "project_id": body.project_id}))
    db.commit(); db.refresh(tpl)
    return tpl


@router.get("/notepad/templates", response_model=List[TemplateRead])
def list_templates(db: Session = Depends(get_db),
                   principal: Principal = Depends(production_auth.current_principal)):
    return _in_visible_projects(db, principal, db.query(NptTemplate),
                                NptTemplate.project_id, NptTemplate.id).all()


@router.get("/notepad/templates/{template_id}", response_model=TemplateRead)
def get_template(template_id: str, db: Session = Depends(get_db),
                 principal: Principal = Depends(production_auth.current_principal)):
    return template_for(db, principal, template_id, "view")


@router.post("/notepad/templates/{template_id}/project", response_model=TemplateRead)
def assign_template_project(template_id: str, body: ProjectAssign, db: Session = Depends(get_db),
                            principal: Principal = Depends(production_auth.current_principal)):
    tpl = template_for(db, principal, template_id, "edit")
    return _assign_project(db, principal, tpl, body, "notepad.template.project_assigned", "notepad_template")


@router.post("/notepad/templates/{template_id}/validate")
def validate_template_inputs(template_id: str, body: TemplateInputsBody, db: Session = Depends(get_db),
                             principal: Principal = Depends(production_auth.current_principal)):
    tpl = template_for(db, principal, template_id, "view")
    errors = _validate_template_inputs(tpl, body.inputs)
    if errors:
        raise HTTPException(status_code=422, detail={"template_id": template_id, "errors": errors})
    return {"template_id": template_id, "ok": True}


def _instantiate_block(block: Dict[str, Any], bound: Dict[str, Any], values: Dict[str, Any]) -> Dict[str, Any]:
    """
    Produce a concrete document block from a template block. Inputs bound to this
    block (via widget_bindings -> bound[input_name]) are substituted: any string
    field is interpolated with {input_name} placeholders, and the resolved input
    values are also attached under "inputs" for downstream live resolution.
    """
    out = dict(block)
    out.pop("ref", None)
    if not bound:
        return out
    fmt_values = {k: values.get(k) for k in bound.keys()}
    for key, val in list(out.items()):
        if isinstance(val, str):
            try:
                out[key] = templating.fill(val, {k: ("" if v is None else v) for k, v in fmt_values.items()})
            except Exception:
                pass
    merged_inputs = dict(out.get("inputs") or {})
    for input_name in bound.keys():
        merged_inputs[input_name] = values.get(input_name)
    out["inputs"] = merged_inputs
    return out


@router.post("/notepad/documents/{document_id}/blocks/from-template", response_model=DocumentRead)
def add_blocks_from_template(document_id: str, body: FromTemplateRequest, db: Session = Depends(get_db),
                             principal: Principal = Depends(production_auth.current_principal)):
    doc = document_for(db, principal, document_id, "edit")
    tpl = template_for(db, principal, body.template_id, "view")

    errors = _validate_template_inputs(tpl, body.inputs)
    if errors:
        raise HTTPException(status_code=422, detail={"template_id": body.template_id, "errors": errors})

    values = _resolved_inputs(tpl, body.inputs)

    # block_ref -> {input_name, ...} bindings
    bindings_by_ref: Dict[str, Dict[str, Any]] = {}
    for b in (tpl.widget_bindings or []):
        ref = b.get("block_ref")
        iname = b.get("input_name")
        if ref is None or iname is None:
            continue
        bindings_by_ref.setdefault(ref, {})[iname] = True

    new_blocks: List[Dict[str, Any]] = []
    for tb in (tpl.body or []):
        ref = tb.get("ref")
        bound = bindings_by_ref.get(ref, {}) if ref is not None else {}
        new_blocks.append(_instantiate_block(tb, bound, values))

    doc.blocks = list(doc.blocks or []) + new_blocks
    doc.updated_at = _now()
    db.add(models_action.AuditLog(id=uuid.uuid4().hex, actor=_actor(principal), event_type="notepad.template.instantiated",
                                  subject_type="notepad_document", subject_id=document_id,
                                  payload={"template_id": body.template_id, "blocks_added": len(new_blocks)}))
    db.commit(); db.refresh(doc)
    return doc
