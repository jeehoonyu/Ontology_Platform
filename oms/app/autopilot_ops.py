"""
Autopilot — operational workflow management over the ontology (Applications).

Implements the documented Autopilot mechanics (previously entirely missing):
  * BOARDS that organise objects of a type into workflow STATE columns (Kanban).
  * STATE INFERENCE — a board may read a direct ``state_property`` OR compute each
    object's state from ordered predicate RULES (first match wins), mirroring how
    Autopilot derives an item's column from its data/automation conditions.
  * WORKFLOW DEPENDENCY GRAPH — steps (automation / action / function nodes) with
    ``depends_on`` edges, returned with a topological order and cycle detection,
    the backend equivalent of Autopilot's dependency view.

Read/compute layer; deterministic; local. Prefix: Ap / ap_.
"""
import time
import uuid
from typing import Optional, List, Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import String, Integer, JSON, Boolean
from sqlalchemy.orm import Mapped, mapped_column, Session
from pydantic import BaseModel, ConfigDict, Field

from .database import Base, get_db
from . import models, models_action, production_auth, property_masking, semantic_scope, tenancy
from .production_auth import Principal

router = APIRouter(tags=["autopilot"])


def _now() -> int:
    return int(time.time())


# ---------------------------------------------------------------------------
# ORM
# ---------------------------------------------------------------------------

class ApBoard(Base):
    __tablename__ = "ap_boards"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String)
    object_type_id: Mapped[str] = mapped_column(String, index=True)
    state_property: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    columns: Mapped[list] = mapped_column(JSON, default=list)   # ordered state names
    created_at: Mapped[int] = mapped_column(Integer)


class ApStateRule(Base):
    """Ordered predicate -> state mapping for computed (inferred) board state."""
    __tablename__ = "ap_state_rules"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    board_id: Mapped[str] = mapped_column(String, index=True)
    state: Mapped[str] = mapped_column(String)
    prop: Mapped[str] = mapped_column(String)
    op: Mapped[str] = mapped_column(String)        # == != > >= < <= in
    value: Mapped[Any] = mapped_column(JSON)
    rule_order: Mapped[int] = mapped_column(Integer, default=0)


class ApWorkflow(Base):
    __tablename__ = "ap_workflows"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)
    display_name: Mapped[str] = mapped_column(String)
    created_at: Mapped[int] = mapped_column(Integer)


class ApWorkflowStep(Base):
    __tablename__ = "ap_workflow_steps"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    workflow_id: Mapped[str] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String)
    step_type: Mapped[str] = mapped_column(String)   # automation | action | function
    depends_on: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[int] = mapped_column(Integer)


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class BoardCreate(BaseModel):
    id: Optional[str] = None
    display_name: str
    object_type_id: str
    state_property: Optional[str] = None
    columns: List[str] = Field(default_factory=list)


class BoardRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    display_name: str
    object_type_id: str
    state_property: Optional[str]
    columns: List[str]
    created_at: int


class StateRuleCreate(BaseModel):
    state: str
    prop: str
    op: str = "=="
    value: Any = None
    rule_order: int = 0


_PROJECT_PATTERN = r"^[A-Za-z][A-Za-z0-9_.-]*$"


class WorkflowCreate(BaseModel):
    id: Optional[str] = None
    project_id: str = Field(default="default", pattern=_PROJECT_PATTERN)
    display_name: str


class WorkflowProjectAssign(BaseModel):
    project_id: str = Field(pattern=_PROJECT_PATTERN)


class StepCreate(BaseModel):
    id: Optional[str] = None
    name: str
    step_type: str = "automation"
    depends_on: List[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# A board has no project column of its own: it belongs to the project of the object
# type it tracks. A caller sees and changes only boards over types in projects they
# can view, and a board over any other type answers like one that does not exist.

def _type_project(db: Session, object_type_id: str) -> Optional[str]:
    ot = db.get(models.ObjectType, object_type_id)
    return semantic_scope.object_type_project(ot) if ot is not None else None


def _visible(project_id: Optional[str], projects: Optional[set]) -> bool:
    return project_id is not None and (projects is None or project_id in projects)


def _board(db: Session, board_id: str, principal: Principal, permission: str = "view") -> ApBoard:
    """A board the caller can see, or 404; with `edit`, one whose type they may also change.

    Seeing a board needs `view` on its type's project. Changing one (its state rules decide
    which column every object lands in) needs `edit` there: a viewer could rewrite the rules
    before, since the board was found with `view` alone.
    """
    b = db.query(ApBoard).filter(ApBoard.id == board_id).first()
    project_id = _type_project(db, b.object_type_id) if b else None
    if not b or not _visible(project_id, semantic_scope.visible_projects(db, principal)):
        raise HTTPException(status_code=404, detail=f"ApBoard '{board_id}' not found")
    if permission != "view":
        semantic_scope.assert_project(db, principal, project_id, permission)
    return b


def _workflow(db: Session, workflow_id: str, principal: Principal, permission: str) -> ApWorkflow:
    """A workflow belongs to its project. One made before migration 0061 has none and is
    reachable only by a principal who holds every project."""
    principal = semantic_scope.effective_principal(principal)
    w = db.query(ApWorkflow).filter(ApWorkflow.id == workflow_id).first()
    if not w:
        raise HTTPException(status_code=404, detail=f"ApWorkflow '{workflow_id}' not found")
    if w.project_id is None:
        if tenancy.accessible_project_ids(db, principal, permission) is not None:
            raise HTTPException(status_code=403, detail="This workflow is not assigned to a project")
        return w
    semantic_scope.assert_project(db, principal, w.project_id, permission)
    return w


def _predicate(value: Any, op: str, target: Any) -> bool:
    try:
        if op == "==":
            return value == target
        if op == "!=":
            return value != target
        if op == "in":
            return value in (target or [])
        if op == ">":
            return value is not None and value > target
        if op == ">=":
            return value is not None and value >= target
        if op == "<":
            return value is not None and value < target
        if op == "<=":
            return value is not None and value <= target
    except TypeError:
        return False
    return False


def _infer_state(board: ApBoard, rules: List[ApStateRule], props: Dict[str, Any]) -> Optional[str]:
    if rules:
        for r in sorted(rules, key=lambda x: x.rule_order):
            if _predicate(props.get(r.prop), r.op, r.value):
                return r.state
        return None
    if board.state_property:
        v = props.get(board.state_property)
        return None if v is None else str(v)
    return None


# ---------------------------------------------------------------------------
# Board endpoints
# ---------------------------------------------------------------------------

@router.post("/autopilot/boards", response_model=BoardRead, status_code=201)
def create_board(body: BoardCreate, db: Session = Depends(get_db),
                 principal: Principal = Depends(production_auth.current_principal)):
    project_id = _type_project(db, body.object_type_id)
    if not _visible(project_id, semantic_scope.visible_projects(db, principal)):
        raise HTTPException(status_code=404, detail=f"ObjectType '{body.object_type_id}' not found")
    semantic_scope.assert_project(db, principal, project_id, "edit")
    if not body.state_property and not body.columns:
        raise HTTPException(status_code=422, detail="provide state_property and/or columns")
    bid = body.id or uuid.uuid4().hex
    if db.query(ApBoard).filter(ApBoard.id == bid).first():
        raise HTTPException(status_code=400, detail="ApBoard already exists")
    row = ApBoard(id=bid, display_name=body.display_name, object_type_id=body.object_type_id,
                  state_property=body.state_property, columns=body.columns, created_at=_now())
    db.add(row); db.commit(); db.refresh(row)
    return row


@router.get("/autopilot/boards", response_model=List[BoardRead])
def list_boards(db: Session = Depends(get_db),
                principal: Principal = Depends(production_auth.current_principal)):
    projects = semantic_scope.visible_projects(db, principal)
    boards = db.query(ApBoard).all()
    # Each board's type project, read for all the boards' types in a few batched queries of
    # the three columns that decide it, in place of one object type read per board.
    type_ids = sorted({board.object_type_id for board in boards})
    type_projects: Dict[str, str] = {}
    for start in range(0, len(type_ids), 500):
        for row in (
            db.query(models.ObjectType.id, models.ObjectType.project_id, models.ObjectType.properties)
            .filter(models.ObjectType.id.in_(type_ids[start:start + 500]))
        ):
            type_projects[row.id] = semantic_scope.object_type_project(row)
    return [b for b in boards if _visible(type_projects.get(b.object_type_id), projects)]


@router.get("/autopilot/boards/{board_id}", response_model=BoardRead)
def get_board(board_id: str, db: Session = Depends(get_db),
              principal: Principal = Depends(production_auth.current_principal)):
    return _board(db, board_id, principal)


@router.post("/autopilot/boards/{board_id}/state-rules", status_code=201)
def add_state_rule(board_id: str, body: StateRuleCreate, db: Session = Depends(get_db),
                   principal: Principal = Depends(production_auth.current_principal)):
    _board(db, board_id, principal, "edit")
    rid = uuid.uuid4().hex
    db.add(ApStateRule(id=rid, board_id=board_id, state=body.state, prop=body.prop,
                       op=body.op, value=body.value, rule_order=body.rule_order))
    db.commit()
    return {"id": rid, "board_id": board_id, "state": body.state}


@router.get("/autopilot/boards/{board_id}/state-rules")
def list_state_rules(board_id: str, db: Session = Depends(get_db),
                     principal: Principal = Depends(production_auth.current_principal)):
    _board(db, board_id, principal)
    rules = db.query(ApStateRule).filter(ApStateRule.board_id == board_id).all()
    return [{"id": r.id, "state": r.state, "prop": r.prop, "op": r.op, "value": r.value,
             "rule_order": r.rule_order} for r in rules]


@router.get("/autopilot/boards/{board_id}/kanban")
def board_kanban(board_id: str, cards: int = Query(100, ge=0, le=1000), db: Session = Depends(get_db),
                 principal: Principal = Depends(production_auth.current_principal)):
    """Group the board's objects into state columns (inferred via rules or a state property).
    Only objects that live in the tracked type's own project are placed.

    A caller without `view_sensitive` reads each card's sensitive properties as `***`, and a
    board whose state rules or state property read a masked property is refused (403), since
    the column an object lands in would reveal the hidden value.

    Each column counts every object in it but shows at most `cards` of them (default 100,
    at most 1000), in id order, and says when it holds more; the board used to load and
    return every object of the type."""
    board = _board(db, board_id, principal)
    rules = db.query(ApStateRule).filter(ApStateRule.board_id == board_id).all()
    project = _type_project(db, board.object_type_id)
    mask = property_masking.for_principal(db, principal, project_ids=[project] if project else None,
                                          object_type_ids=[board.object_type_id])
    state_fields = [r.prop for r in rules] if rules else ([board.state_property] if board.state_property else [])
    mask.refuse(board.object_type_id, {"state": state_fields})
    objs = db.query(models.ObjectInstance.id, models.ObjectInstance.properties).filter(
        models.ObjectInstance.object_type_id == board.object_type_id,
        models.ObjectInstance.project_id == project).order_by(models.ObjectInstance.id)

    columns = list(board.columns or [])
    # if no explicit columns, derive them from the rule states (in order)
    if not columns and rules:
        seen: List[str] = []
        for r in sorted(rules, key=lambda x: x.rule_order):
            if r.state not in seen:
                seen.append(r.state)
        columns = seen

    buckets: Dict[str, List[Dict[str, Any]]] = {c: [] for c in columns}
    counts: Dict[str, int] = {c: 0 for c in columns}
    unassigned: List[Dict[str, Any]] = []
    unassigned_count = 0
    total = 0
    for object_id, properties in objs.yield_per(1000):
        total += 1
        state = _infer_state(board, rules, properties or {})
        if state in buckets:
            counts[state] += 1
            shown = buckets[state]
        else:
            unassigned_count += 1
            shown = unassigned
        if len(shown) < cards:
            shown.append({"id": object_id, "state": state,
                          "properties": mask.properties(board.object_type_id, properties or {})})
    return {
        "board_id": board_id,
        "object_type_id": board.object_type_id,
        "columns": [{"state": c, "count": counts[c], "objects": buckets[c], "truncated": counts[c] > len(buckets[c])}
                    for c in columns],
        "unassigned": {"count": unassigned_count, "objects": unassigned, "truncated": unassigned_count > len(unassigned)},
        "total": total,
    }


# ---------------------------------------------------------------------------
# Workflow dependency graph
# ---------------------------------------------------------------------------

def _workflow_dict(w: ApWorkflow) -> Dict[str, Any]:
    return {"id": w.id, "project_id": w.project_id, "display_name": w.display_name}


@router.post("/autopilot/workflows", status_code=201)
def create_workflow(body: WorkflowCreate, db: Session = Depends(get_db),
                    principal: Principal = Depends(production_auth.current_principal)):
    """A workflow belongs to one project, and making one needs `edit` there."""
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    wid = body.id or uuid.uuid4().hex
    if db.query(ApWorkflow).filter(ApWorkflow.id == wid).first():
        raise HTTPException(status_code=400, detail="ApWorkflow already exists")
    row = ApWorkflow(id=wid, project_id=body.project_id, display_name=body.display_name, created_at=_now())
    db.add(row)
    db.commit()
    return _workflow_dict(row)


@router.get("/autopilot/workflows")
def list_workflows(db: Session = Depends(get_db),
                   principal: Principal = Depends(production_auth.current_principal)):
    projects = semantic_scope.visible_projects(db, principal)
    query = db.query(ApWorkflow)
    if projects is not None:
        query = query.filter(ApWorkflow.project_id.in_(projects)) if projects else query.filter(ApWorkflow.id == "__none__")
    return [_workflow_dict(w) for w in query.order_by(ApWorkflow.created_at, ApWorkflow.id).all()]


@router.post("/autopilot/workflows/{workflow_id}/project")
def assign_workflow_project(workflow_id: str, body: WorkflowProjectAssign, db: Session = Depends(get_db),
                            principal: Principal = Depends(production_auth.current_principal)):
    """Move a workflow, or give an unassigned one a project: `edit` on it and on the target."""
    w = _workflow(db, workflow_id, principal, "edit")
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    previous = w.project_id
    w.project_id = body.project_id
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex, actor=semantic_scope.principal_id(principal),
        event_type="autopilot.workflow.project_assigned", subject_type="ap_workflow", subject_id=w.id,
        payload={"from": previous, "to": body.project_id, "project_id": body.project_id},
    ))
    db.commit()
    return _workflow_dict(w)


@router.post("/autopilot/workflows/{workflow_id}/steps", status_code=201)
def add_step(workflow_id: str, body: StepCreate, db: Session = Depends(get_db),
             principal: Principal = Depends(production_auth.current_principal)):
    _workflow(db, workflow_id, principal, "edit")
    sid = body.id or uuid.uuid4().hex
    if db.query(ApWorkflowStep).filter(ApWorkflowStep.id == sid).first():
        raise HTTPException(status_code=400, detail="step id already exists")
    db.add(ApWorkflowStep(id=sid, workflow_id=workflow_id, name=body.name, step_type=body.step_type,
                          depends_on=body.depends_on, created_at=_now()))
    db.commit()
    return {"id": sid, "workflow_id": workflow_id, "name": body.name}


@router.get("/autopilot/workflows/{workflow_id}/dependency-graph")
def dependency_graph(workflow_id: str, db: Session = Depends(get_db),
                     principal: Principal = Depends(production_auth.current_principal)):
    _workflow(db, workflow_id, principal, "view")
    steps = db.query(ApWorkflowStep).filter(ApWorkflowStep.workflow_id == workflow_id).all()
    ids = {s.id for s in steps}
    nodes = [{"id": s.id, "name": s.name, "type": s.step_type} for s in steps]
    edges = []
    indeg: Dict[str, int] = {s.id: 0 for s in steps}
    adj: Dict[str, List[str]] = {s.id: [] for s in steps}
    for s in steps:
        for dep in (s.depends_on or []):
            if dep in ids:
                edges.append({"from": dep, "to": s.id})
                adj[dep].append(s.id)
                indeg[s.id] += 1

    # Kahn topological sort (deterministic: process ready nodes in sorted order)
    ready = sorted([n for n, d in indeg.items() if d == 0])
    order: List[str] = []
    while ready:
        n = ready.pop(0)
        order.append(n)
        for m in sorted(adj[n]):
            indeg[m] -= 1
            if indeg[m] == 0:
                ready.append(m)
        ready.sort()
    has_cycle = len(order) != len(steps)
    return {"workflow_id": workflow_id, "nodes": nodes, "edges": edges,
            "topological_order": order if not has_cycle else [], "has_cycle": has_cycle}
