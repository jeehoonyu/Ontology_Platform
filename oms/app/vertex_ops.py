"""
Foundry VERTEX — graph exploration application (deepening module).

Faithful, deterministic implementation of the Vertex graph-exploration app:
    - graphs built from seed objects, expanded via link traversal over LinkInstance
      (mirrors runtime.search_around_objects)
    - deterministic layout positioners (grid / circular / hierarchy / cluster)
    - property filters (fading), styling, templates, events/timeline, and
      what-if scenarios (deterministic simulation, NOT a model invoke)
    - a control-panel settings store

Docs basis: vertex/{overview, graphs-explore, explore-object-relationships,
graphs-template, graphs-display-options, configure-events, timeline,
scenarios-getting-started, link-merging, vertex-settings-control-panel}.

Every ORM class and __tablename__ is prefixed with Vtx / vtx_ to avoid
collisions on the shared SQLAlchemy Base.
"""

from .database import Base, get_db
from . import models, models_action, production_auth, property_masking, runtime, semantic_scope, tenancy
from .production_auth import Principal
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import String, Integer, JSON, Boolean, Float, ForeignKey, or_
from sqlalchemy.orm import Mapped, mapped_column, Session
from pydantic import BaseModel, ConfigDict, Field
from typing import Optional, List, Any, Dict, Tuple
import time, uuid, math, copy

# ---------------------------------------------------------------------------
# SQLAlchemy models (all prefixed Vtx / vtx_)
# ---------------------------------------------------------------------------


class VtxGraph(Base):
    """A materialized exploration graph: seed objects expanded via link traversal."""
    __tablename__ = "vtx_graphs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String)
    description: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    seed_object_ids: Mapped[list] = mapped_column(JSON, default=list)
    nodes: Mapped[list] = mapped_column(JSON, default=list)
    edges: Mapped[list] = mapped_column(JSON, default=list)
    layout_type: Mapped[str] = mapped_column(String, default="auto")
    styles: Mapped[dict] = mapped_column(JSON, default=dict)
    owner: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer)
    # The project the graph lives in: its seeds are there and exploring stays there.
    # Migration 0067 fills it for older graphs whose objects all share one project.
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)


class VtxTemplate(Base):
    """A reusable graph template: parameterized seeds + canned search-arounds."""
    __tablename__ = "vtx_templates"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    display_name: Mapped[str] = mapped_column(String)
    object_params: Mapped[list] = mapped_column(JSON, default=list)   # [{name, object_type_id}]
    scalar_params: Mapped[list] = mapped_column(JSON, default=list)   # [{name, default}]
    search_arounds: Mapped[list] = mapped_column(JSON, default=list)  # [{link_type_id, direction, depth}]
    created_at: Mapped[int] = mapped_column(Integer)
    # The project whose object types and link types the template uses (migration 0068).
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)


class VtxScenario(Base):
    """Deterministic what-if simulation over a graph's node properties."""
    __tablename__ = "vtx_scenarios"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    graph_id: Mapped[str] = mapped_column(String, ForeignKey("vtx_graphs.id"), index=True)
    display_name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    parameter_overrides: Mapped[dict] = mapped_column(JSON, default=dict)
    baseline: Mapped[dict] = mapped_column(JSON, default=dict)
    scenario_output: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer)


class VtxEventConfig(Base):
    """Event configuration: declares which object type carries time fields for the timeline."""
    __tablename__ = "vtx_event_configs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    graph_id: Mapped[str] = mapped_column(String, ForeignKey("vtx_graphs.id"), index=True)
    event_object_type_id: Mapped[str] = mapped_column(String)
    start_time_field: Mapped[str] = mapped_column(String)
    end_time_field: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    intent: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer)


class VtxControlPanel(Base):
    """Vertex control-panel settings, one row per project (vertex-settings-control-panel).

    This was one row for the whole instance, so an editor in any project rewrote every
    tenant's Vertex settings. Migration 0066 gives each row a project and files the old
    instance row under `default`."""
    __tablename__ = "vtx_control_panel"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[int] = mapped_column(Integer)
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

LAYOUT_TYPES = {"auto", "grid", "circular", "radial", "hierarchy", "cluster"}
DIRECTIONS = {"out", "in", "both"}
# Scale factor for circular layouts; positions are still on the unit circle once divided.
_CIRCLE_SCALE = 100.0
_GRID_SPACING = 100.0


class GraphCreate(BaseModel):
    id: Optional[str] = None
    display_name: str
    description: Optional[str] = None
    seed_object_ids: List[str] = Field(default_factory=list)
    layout_type: str = "auto"
    owner: Optional[str] = None
    # Omitted, the graph takes its seeds' project, or `default` when it has none.
    project_id: Optional[str] = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


class GraphProjectAssign(BaseModel):
    project_id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


class GraphRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    display_name: str
    description: Optional[str] = None
    seed_object_ids: List[str]
    nodes: List[Dict[str, Any]]
    edges: List[Dict[str, Any]]
    layout_type: str
    styles: Dict[str, Any]
    owner: Optional[str] = None
    project_id: Optional[str] = None
    created_at: int
    updated_at: int


class ExploreRequest(BaseModel):
    link_type_id: Optional[str] = None
    direction: str = "both"
    depth: int = 1


class ExploreResponse(BaseModel):
    graph: GraphRead
    added_nodes: int
    added_edges: int


class LayoutRequest(BaseModel):
    layout_type: str


class FilterRequest(BaseModel):
    property: str
    op: str
    value: Any = None


class FilterResponse(BaseModel):
    graph: GraphRead
    matched: int
    faded: int


class StyleRequest(BaseModel):
    node_styling: Dict[str, Any] = Field(default_factory=dict)
    edge_styling: Dict[str, Any] = Field(default_factory=dict)


class TemplateObjectParam(BaseModel):
    name: str
    object_type_id: str


class TemplateScalarParam(BaseModel):
    name: str
    default: Any = None


class TemplateSearchAround(BaseModel):
    link_type_id: Optional[str] = None
    direction: str = "both"
    depth: int = 1


class TemplateCreate(BaseModel):
    id: Optional[str] = None
    display_name: str
    object_params: List[TemplateObjectParam] = Field(default_factory=list)
    scalar_params: List[TemplateScalarParam] = Field(default_factory=list)
    search_arounds: List[TemplateSearchAround] = Field(default_factory=list)
    # Omitted, the template takes the project of the types it names, or `default`.
    project_id: Optional[str] = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


class TemplateProjectAssign(BaseModel):
    project_id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


class TemplateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    display_name: str
    object_params: List[Dict[str, Any]]
    scalar_params: List[Dict[str, Any]]
    search_arounds: List[Dict[str, Any]]
    created_at: int
    project_id: Optional[str] = None


class TemplateExecuteRequest(BaseModel):
    object_param_values: Dict[str, str] = Field(default_factory=dict)
    scalar_overrides: Dict[str, Any] = Field(default_factory=dict)
    display_name: Optional[str] = None
    # The new graph's project; omitted, it takes its seeds' project.
    project_id: Optional[str] = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


class EventConfigRequest(BaseModel):
    event_object_type_id: str
    start_time_field: str
    end_time_field: Optional[str] = None
    intent: Optional[str] = None


class TimelineFilterRequest(BaseModel):
    start_ms: int
    end_ms: int


class ScenarioRequest(BaseModel):
    display_name: Optional[str] = None
    parameter_overrides: Dict[str, Dict[str, Any]] = Field(default_factory=dict)


class ControlPanelRequest(BaseModel):
    settings: Dict[str, Any] = Field(default_factory=dict)
    project_id: str = Field(default="default", pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


MERGE_AGGREGATIONS = {"count", "sum_weight"}
# Property names searched (in order) for a numeric edge weight when summing.
_WEIGHT_PROP_NAMES = ("weight", "value", "amount")


class LinkMergeRequest(BaseModel):
    # Optional: restrict merging to edges of one link type (others left untouched).
    link_type_id: Optional[str] = None
    # Optional: also split the merge buckets by an edge property value.
    group_by: Optional[str] = None
    aggregation: str = "count"


class LinkMergeResponse(BaseModel):
    graph: GraphRead
    before_edge_count: int
    after_edge_count: int
    merged_edge_count: int
    merged_edges: List[Dict[str, Any]]


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

router = APIRouter(tags=["vertex"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> int:
    return int(time.time())


def _audit(db: Session, event_type: str, subject_type: str, subject_id: str, payload: dict,
           actor: str = "system") -> None:
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex,
        actor=actor,
        event_type=event_type,
        subject_type=subject_type,
        subject_id=subject_id,
        payload=payload,
    ))


# ---------------------------------------------------------------------------
# Project scope. A graph has no project column: it is made of objects and links,
# so it is visible to a caller only when every object and link it holds lives in
# one of the caller's projects. `projects` is a set of project ids, or None for
# a caller who reaches every project.
# ---------------------------------------------------------------------------


def _projects(db: Session, principal: Principal) -> Optional[set]:
    return semantic_scope.visible_projects(db, principal)


def _in(project_id: Optional[str], projects: Optional[set]) -> bool:
    return projects is None or project_id in projects


def _visible_object(db: Session, object_id: str, projects: Optional[set]) -> Optional[models.ObjectInstance]:
    obj = db.query(models.ObjectInstance).filter(models.ObjectInstance.id == object_id).first()
    return obj if obj is not None and _in(obj.project_id, projects) else None


def _visible_objects(db: Session, object_ids, projects: Optional[set]) -> Dict[str, models.ObjectInstance]:
    """`_visible_object` for many ids, read 500 ids a query: the visible ones, keyed by id.
    A graph's seeds were each read with a query of their own, and a graph may have any number."""
    found = semantic_scope.rows_by_id(db, models.ObjectInstance, object_ids)
    return {object_id: obj for object_id, obj in found.items() if _in(obj.project_id, projects)}


def _check_link_type(db: Session, link_type_id: Optional[str], projects: Optional[set]) -> None:
    if not link_type_id:
        return
    lt = db.query(models.LinkType).filter(models.LinkType.id == link_type_id).first()
    if lt is None or not _in(lt.project_id, projects):
        raise HTTPException(status_code=404, detail=f"LinkType '{link_type_id}' not found")


def _graph_visible(db: Session, g: VtxGraph, projects: Optional[set]) -> bool:
    if projects is None:
        return True
    object_ids, link_ids = _graph_member_ids(g)
    if object_ids:
        for (pid,) in db.query(models.ObjectInstance.project_id).filter(
                models.ObjectInstance.id.in_(object_ids)).all():
            if pid not in projects:
                return False
    if link_ids:
        for (pid,) in db.query(models.LinkInstance.project_id).filter(
                models.LinkInstance.id.in_(link_ids)).all():
            if pid not in projects:
                return False
    return True


def _graph_member_ids(g: VtxGraph) -> Tuple[set, set]:
    """The object ids and link ids a graph holds, as `_graph_visible` reads them."""
    object_ids = {str(n.get("id")) for n in (g.nodes or []) if n.get("id") is not None}
    object_ids |= {str(x) for x in (g.seed_object_ids or [])}
    link_ids = set()
    for e in g.edges or []:
        link_ids |= {str(x) for x in (e.get("merged_edge_ids") or [e.get("id")]) if x is not None}
    return object_ids, link_ids


def _visible_graphs(db: Session, graphs: List[VtxGraph], projects: Optional[set]) -> List[VtxGraph]:
    """`_graph_visible` for many graphs, with the projects of all their objects and links read
    in batches of 500 ids in place of two queries per graph."""
    if projects is None:
        return list(graphs)
    members = [_graph_member_ids(g) for g in graphs]
    hidden_objects: set = set()
    hidden_links: set = set()
    for model, ids, hidden in (
        (models.ObjectInstance, sorted(set().union(*(objects for objects, _ in members))), hidden_objects),
        (models.LinkInstance, sorted(set().union(*(links for _, links in members))), hidden_links),
    ):
        for start in range(0, len(ids), 500):
            for row_id, project_id in db.query(model.id, model.project_id).filter(model.id.in_(ids[start:start + 500])):
                if project_id not in projects:
                    hidden.add(str(row_id))
    return [g for g, (objects, links) in zip(graphs, members)
            if not (objects & hidden_objects) and not (links & hidden_links)]


def _get_graph(db: Session, graph_id: str, principal: Principal, permission: str = "view") -> VtxGraph:
    """A graph in a project the caller holds `permission` on, whose objects they can all see.

    The project bounds the read itself; the object check stays, because a graph made before
    projects, or by a principal who holds every project, can hold objects the caller cannot
    see. A graph with no project (migration 0067 could not tell which one it belonged to)
    is reachable only by a principal who holds every project, until it is assigned.
    """
    projects = tenancy.accessible_project_ids(db, semantic_scope.effective_principal(principal), permission)
    query = db.query(VtxGraph).filter(VtxGraph.id == graph_id)
    if projects is not None:
        query = query.filter(VtxGraph.project_id.in_(projects))
    g = query.first()
    if not g or not _graph_visible(db, g, _projects(db, principal)):
        raise HTTPException(status_code=404, detail=f"VtxGraph '{graph_id}' not found")
    return g


def _graph_scope(g: "VtxGraph", projects: Optional[set]) -> Optional[set]:
    """The projects exploring a graph may reach: its own, or the caller's for one with none."""
    if g.project_id is None:
        return projects
    return {g.project_id} if projects is None or g.project_id in projects else set()


def _seed_project(seed_objs: List[models.ObjectInstance], requested: Optional[str]) -> str:
    """The project a graph over these seeds lives in."""
    found = {obj.project_id for obj in seed_objs}
    if requested is not None:
        if found - {requested}:
            raise HTTPException(status_code=409, detail="Every seed object must be in the graph's project")
        return requested
    if len(found) > 1:
        raise HTTPException(status_code=422, detail="The seed objects span projects; name the graph's project_id")
    return next(iter(found)) if found else "default"


def _graph_mask(db: Session, principal: Optional[Principal], nodes: Any) -> property_masking.PropertyMask:
    """The caller's mask over the object types a graph's nodes belong to."""
    types = sorted({str(n.get("object_type_id")) for n in nodes or [] if isinstance(n, dict) and n.get("object_type_id")})
    return property_masking.for_principal(db, principal, object_type_ids=types)


def _graph_out(db: Session, principal: Optional[Principal], g: "VtxGraph",
               mask: Optional[property_masking.PropertyMask] = None) -> "GraphRead":
    """A graph as the caller may read it: sensitive node properties read as `***`.

    A graph is shared within its project, so its stored nodes keep the real
    values and every response masks them for the reader. A list passes one mask read for
    all its graphs' types; the mask is per type, so it masks each graph as its own would.
    """
    out = GraphRead.model_validate(g)
    if mask is None:
        mask = _graph_mask(db, principal, out.nodes)
    if mask.empty:
        return out
    return out.model_copy(update={"nodes": mask.objects(out.nodes)})


def _mask_scenario(mask: property_masking.PropertyMask, types: Dict[str, Any], overrides: Dict[str, Any],
                   baseline: Dict[str, Any], output: Dict[str, Any]):
    """Mask a stored scenario: the baseline in full, the output except values the scenario set."""
    shown_baseline = {nid: mask.properties(types.get(nid), props) for nid, props in (baseline or {}).items()}
    shown_output: Dict[str, Any] = {}
    for nid, props in (output or {}).items():
        shown = mask.properties(types.get(nid), props)
        own = (overrides or {}).get(nid) or {}
        if isinstance(shown, dict) and isinstance(props, dict):
            shown = {**shown, **{key: props[key] for key in own if key in props}}
        shown_output[nid] = shown
    return shown_baseline, shown_output


def _template_projects(db: Session, object_params: List[Dict[str, Any]], search_arounds: List[Dict[str, Any]]) -> set:
    """The projects of the object types and link types a template names."""
    found = set()
    for param in object_params or []:
        ot = db.get(models.ObjectType, param.get("object_type_id"))
        if ot is not None:
            found.add(semantic_scope.object_type_project(ot))
    for sa in search_arounds or []:
        lt = db.get(models.LinkType, sa.get("link_type_id")) if sa.get("link_type_id") else None
        if lt is not None:
            found.add(lt.project_id)
    return found


def _get_template(db: Session, template_id: str, principal: Principal, permission: str = "view") -> "VtxTemplate":
    """A template in a project the caller holds `permission` on, whose types they can all see.
    One with no project (migration 0068 could not place it) is reachable only by a principal
    who holds every project, until it is assigned."""
    projects = tenancy.accessible_project_ids(db, semantic_scope.effective_principal(principal), permission)
    query = db.query(VtxTemplate).filter(VtxTemplate.id == template_id)
    if projects is not None:
        query = query.filter(VtxTemplate.project_id.in_(projects))
    t = query.first()
    if not t or not _template_visible(db, t, _projects(db, principal)):
        raise HTTPException(status_code=404, detail=f"VtxTemplate '{template_id}' not found")
    return t


def _template_visible(db: Session, t: "VtxTemplate", projects: Optional[set]) -> bool:
    if projects is None:
        return True
    for param in t.object_params or []:
        ot = db.get(models.ObjectType, param.get("object_type_id"))
        if ot is not None and semantic_scope.object_type_project(ot) not in projects:
            return False
    for sa in t.search_arounds or []:
        lt = db.get(models.LinkType, sa.get("link_type_id")) if sa.get("link_type_id") else None
        if lt is not None and lt.project_id not in projects:
            return False
    return True


def _load_nodes(g: VtxGraph) -> List[Dict[str, Any]]:
    """Return a deep copy of the graph's persisted nodes.

    A fresh copy is required so that reassigning ``g.nodes`` is seen as a NEW object
    by SQLAlchemy's JSON column change detection (mutating the in-place dicts would
    otherwise not be flushed on commit).
    """
    return copy.deepcopy(list(g.nodes or []))


def _load_edges(g: VtxGraph) -> List[Dict[str, Any]]:
    return copy.deepcopy(list(g.edges or []))


def _node_from_object(obj: models.ObjectInstance) -> Dict[str, Any]:
    return {
        "id": obj.id,
        "object_type_id": obj.object_type_id,
        "properties": dict(obj.properties or {}),
        "faded": False,
    }


def _apply_layout(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]], layout_type: str) -> List[Dict[str, Any]]:
    """Deterministically assign each node an {x, y}. Returns the same node list mutated."""
    n = len(nodes)
    if n == 0:
        return nodes
    lt = layout_type if layout_type in LAYOUT_TYPES else "auto"

    if lt in ("auto", "grid"):
        cols = max(1, int(math.ceil(math.sqrt(n))))
        for i, node in enumerate(nodes):
            node["x"] = float((i % cols) * _GRID_SPACING)
            node["y"] = float((i // cols) * _GRID_SPACING)

    elif lt in ("circular", "radial"):
        for k, node in enumerate(nodes):
            angle = 2.0 * math.pi * k / n
            node["x"] = round(math.cos(angle) * _CIRCLE_SCALE, 9)
            node["y"] = round(math.sin(angle) * _CIRCLE_SCALE, 9)

    elif lt == "hierarchy":
        # x by BFS depth from seeds, y by order within depth.
        depth_by_id = _bfs_depths(nodes, edges)
        # group node ids by depth (deterministic by current node order)
        by_depth: Dict[int, List[int]] = {}
        for idx, node in enumerate(nodes):
            d = depth_by_id.get(node["id"], 0)
            by_depth.setdefault(d, []).append(idx)
        for d, idxs in by_depth.items():
            for order, idx in enumerate(idxs):
                nodes[idx]["x"] = float(d * _GRID_SPACING)
                nodes[idx]["y"] = float(order * _GRID_SPACING)

    elif lt == "cluster":
        # group by object_type_id (sorted for determinism), then grid within cluster.
        groups: Dict[str, List[int]] = {}
        for idx, node in enumerate(nodes):
            groups.setdefault(node.get("object_type_id") or "", []).append(idx)
        for gi, key in enumerate(sorted(groups.keys())):
            idxs = groups[key]
            cols = max(1, int(math.ceil(math.sqrt(len(idxs)))))
            for j, idx in enumerate(idxs):
                nodes[idx]["x"] = float(gi * _GRID_SPACING * 10 + (j % cols) * _GRID_SPACING)
                nodes[idx]["y"] = float((j // cols) * _GRID_SPACING)

    return nodes


def _bfs_depths(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> Dict[str, int]:
    """Compute BFS depth of each node from the seed set (faded flag is irrelevant here)."""
    node_ids = {node["id"] for node in nodes}
    # seeds = nodes flagged as seed, else the first node deterministically
    seeds = [node["id"] for node in nodes if node.get("is_seed")]
    if not seeds and nodes:
        seeds = [nodes[0]["id"]]
    adj: Dict[str, set] = {nid: set() for nid in node_ids}
    for e in edges:
        s, t = e.get("source_object_id"), e.get("target_object_id")
        if s in adj and t in adj:
            adj[s].add(t)
            adj[t].add(s)
    depths: Dict[str, int] = {}
    frontier = list(seeds)
    for s in seeds:
        depths[s] = 0
    d = 0
    while frontier:
        d += 1
        nxt: List[str] = []
        for cur in frontier:
            for nb in sorted(adj.get(cur, ())):
                if nb not in depths:
                    depths[nb] = d
                    nxt.append(nb)
        frontier = nxt
    # any unreachable node → depth 0
    for nid in node_ids:
        depths.setdefault(nid, 0)
    return depths


def _expand(
    db: Session,
    current_node_ids: List[str],
    link_type_id: Optional[str],
    direction: str,
    depth: int,
    projects: Optional[set] = None,
) -> Dict[str, Any]:
    """BFS over LinkInstance from current node ids. Mirrors search_around_objects.

    direction uses Vertex vocabulary out/in/both (out == follow source→target).
    Returns {node_ids:set, edges:[edge dicts]}.
    """
    if direction not in DIRECTIONS:
        raise HTTPException(status_code=422, detail="direction must be one of out/in/both")
    _check_link_type(db, link_type_id, projects)

    bounded_depth = max(1, min(int(depth), 6))
    frontier = set(str(x) for x in current_node_ids)
    visited = set(frontier)
    node_ids = set(frontier)
    edge_map: Dict[str, Dict[str, Any]] = {}

    # Each hop reads only the links that touch the frontier, as columns, and checks its
    # neighbours in one batch. The walk used to load every link the caller could see
    # once, then look each neighbour up with a query of its own.
    for _ in range(bounded_depth):
        if not frontier:
            break
        next_frontier: set = set()
        links: Dict[str, Tuple[str, str, str]] = {}
        for chunk in runtime._id_chunks(frontier):
            ends = []
            if direction in ("out", "both"):
                ends.append(models.LinkInstance.source_object_id.in_(chunk))
            if direction in ("in", "both"):
                ends.append(models.LinkInstance.target_object_id.in_(chunk))
            q = db.query(models.LinkInstance.id, models.LinkInstance.link_type_id,
                         models.LinkInstance.source_object_id, models.LinkInstance.target_object_id).filter(or_(*ends))
            if link_type_id:
                q = q.filter(models.LinkInstance.link_type_id == link_type_id)
            if projects is not None:
                # Only links, and below only neighbours, in the caller's projects are walked.
                q = q.filter(models.LinkInstance.project_id.in_(projects))
            for link_id, link_type, source_id, target_id in q:
                links[link_id] = (link_type, source_id, target_id)
        hops = []
        for link_id in sorted(links):
            link_type, source_id, target_id = links[link_id]
            if direction in ("out", "both") and source_id in frontier:
                hops.append((link_id, target_id))
            if direction in ("in", "both") and target_id in frontier:
                hops.append((link_id, source_id))
        visible: set = set()
        for chunk in runtime._id_chunks({neighbor_id for _, neighbor_id in hops}):
            q = db.query(models.ObjectInstance.id).filter(models.ObjectInstance.id.in_(chunk))
            if projects is not None:
                q = q.filter(models.ObjectInstance.project_id.in_(projects))
            visible.update(row_id for (row_id,) in q)
        for link_id, neighbor_id in hops:
            if neighbor_id not in visible:
                continue
            link_type, source_id, target_id = links[link_id]
            edge_map[link_id] = {
                "id": link_id,
                "link_type_id": link_type,
                "source_object_id": source_id,
                "target_object_id": target_id,
            }
            node_ids.add(source_id)
            node_ids.add(target_id)
            if neighbor_id not in visited:
                next_frontier.add(neighbor_id)
        visited.update(next_frontier)
        frontier = next_frontier

    return {"node_ids": node_ids, "edges": list(edge_map.values())}


def _materialize_nodes(db: Session, node_ids, existing: List[Dict[str, Any]], seed_ids: set,
                       projects: Optional[set] = None) -> List[Dict[str, Any]]:
    """Build node dicts for the given ids, preserving existing faded flags.
    Objects outside `projects` are left out."""
    faded_by_id = {n["id"]: n.get("faded", False) for n in existing}
    found: Dict[str, Dict[str, Any]] = {}
    O = models.ObjectInstance
    for chunk in runtime._id_chunks(node_ids):
        rows = db.query(O).with_entities(O.id, O.object_type_id, O.properties, O.project_id).filter(O.id.in_(chunk))
        for oid, object_type_id, properties, project_id in rows:
            if _in(project_id, projects):
                found[oid] = {"id": oid, "object_type_id": object_type_id,
                              "properties": dict(properties or {}), "faded": False}
    result: List[Dict[str, Any]] = []
    for nid in sorted(node_ids):
        node = found.get(nid)
        if node is None:
            continue
        node["faded"] = faded_by_id.get(nid, False)
        node["is_seed"] = nid in seed_ids
        result.append(node)
    return result


def _compare(left: Any, op: str, right: Any) -> bool:
    try:
        if op == "eq":
            return left == right
        if op == "neq":
            return left != right
        if op == "gt":
            return left is not None and left > right
        if op == "gte":
            return left is not None and left >= right
        if op == "lt":
            return left is not None and left < right
        if op == "lte":
            return left is not None and left <= right
        if op == "contains":
            return right in left if left is not None else False
        if op == "exists":
            return left is not None
    except TypeError:
        return False
    raise HTTPException(status_code=422, detail=f"Unsupported op '{op}'")


# ---------------------------------------------------------------------------
# 1. Build graph
# ---------------------------------------------------------------------------


@router.post("/vertex/graphs", response_model=GraphRead)
def create_graph(body: GraphCreate, db: Session = Depends(get_db),
                 principal: Principal = Depends(production_auth.current_principal)):
    if body.layout_type not in LAYOUT_TYPES:
        raise HTTPException(status_code=422, detail=f"layout_type must be one of {sorted(LAYOUT_TYPES)}")

    seed_ids = list(dict.fromkeys(body.seed_object_ids))  # dedupe, keep order
    projects = _projects(db, principal)
    seed_objs = []
    visible = _visible_objects(db, seed_ids, projects)
    for sid in seed_ids:
        obj = visible.get(sid) if isinstance(sid, str) else _visible_object(db, sid, projects)
        if not obj:
            raise HTTPException(status_code=404, detail=f"Seed object '{sid}' not found")
        seed_objs.append(obj)
    project_id = _seed_project(seed_objs, body.project_id)
    semantic_scope.assert_project(db, principal, project_id, "edit")

    nodes = []
    seed_set = set(seed_ids)
    for obj in seed_objs:
        node = _node_from_object(obj)
        node["is_seed"] = True
        nodes.append(node)
    edges: List[Dict[str, Any]] = []
    _apply_layout(nodes, edges, body.layout_type)

    gid = body.id or uuid.uuid4().hex
    # Ids are global, so one held in another project is refused without saying whose it is.
    existing = db.query(VtxGraph.project_id).filter(VtxGraph.id == gid).first()
    if existing:
        raise HTTPException(status_code=400, detail="VtxGraph already exists" if existing.project_id == project_id
                            else f"VtxGraph id '{gid}' is taken")
    now = _now()
    g = VtxGraph(
        id=gid,
        display_name=body.display_name,
        description=body.description,
        seed_object_ids=seed_ids,
        nodes=nodes,
        edges=edges,
        layout_type=body.layout_type,
        styles={},
        owner=body.owner,
        project_id=project_id,
        created_at=now,
        updated_at=now,
    )
    db.add(g)
    _audit(db, "vertex.graph.created", "vtx_graph", gid,
           {"seed_count": len(seed_ids), "layout": body.layout_type, "project_id": project_id},
           actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(g)
    return _graph_out(db, principal, g)


@router.get("/vertex/graphs", response_model=List[GraphRead])
def list_graphs(db: Session = Depends(get_db),
                principal: Principal = Depends(production_auth.current_principal)):
    projects = _projects(db, principal)
    rows = semantic_scope.accessible_query(db, principal, VtxGraph).order_by(VtxGraph.created_at).all()
    graphs = _visible_graphs(db, rows, projects)
    mask = _graph_mask(db, principal, [node for g in graphs for node in (g.nodes or [])])
    return [_graph_out(db, principal, g, mask) for g in graphs]


@router.get("/vertex/graphs/{graph_id}", response_model=GraphRead)
def get_graph(graph_id: str, db: Session = Depends(get_db),
              principal: Principal = Depends(production_auth.current_principal)):
    return _graph_out(db, principal, _get_graph(db, graph_id, principal))


@router.post("/vertex/graphs/{graph_id}/project", response_model=GraphRead)
def assign_graph_project(graph_id: str, body: GraphProjectAssign, db: Session = Depends(get_db),
                         principal: Principal = Depends(production_auth.current_principal)):
    """Move a graph, or give an unassigned one a project: `edit` on it and on the target, and
    every object and link it holds must already be in the target project."""
    g = _get_graph(db, graph_id, principal, "edit")
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    if not _graph_visible(db, g, {body.project_id}):
        raise HTTPException(status_code=409, detail="The graph holds objects or links outside that project")
    previous = g.project_id
    g.project_id = body.project_id
    _audit(db, "vertex.graph.project_assigned", "vtx_graph", graph_id,
           {"from": previous, "to": body.project_id, "project_id": body.project_id},
           actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(g)
    return _graph_out(db, principal, g)


# ---------------------------------------------------------------------------
# 2. Expand / explore
# ---------------------------------------------------------------------------


@router.post("/vertex/graphs/{graph_id}/explore", response_model=ExploreResponse)
def explore_graph(graph_id: str, body: ExploreRequest, db: Session = Depends(get_db),
                  principal: Principal = Depends(production_auth.current_principal)):
    g = _get_graph(db, graph_id, principal, "edit")
    # Exploring stays in the graph's project, so the graph never takes in another's objects.
    projects = _graph_scope(g, _projects(db, principal))
    existing_nodes = _load_nodes(g)
    existing_edges = _load_edges(g)
    prev_node_ids = {n["id"] for n in existing_nodes}
    prev_edge_ids = {e["id"] for e in existing_edges}
    current_ids = [n["id"] for n in existing_nodes]

    result = _expand(db, current_ids, body.link_type_id, body.direction, body.depth, projects)
    new_node_ids = result["node_ids"]
    new_edges = result["edges"]

    seed_set = set(g.seed_object_ids or [])
    merged_node_ids = prev_node_ids | new_node_ids
    merged_nodes = _materialize_nodes(db, merged_node_ids, existing_nodes, seed_set, projects)

    edge_by_id = {e["id"]: e for e in existing_edges}
    for e in new_edges:
        edge_by_id[e["id"]] = e
    merged_edges = list(edge_by_id.values())

    _apply_layout(merged_nodes, merged_edges, g.layout_type)

    added_nodes = len(merged_node_ids - prev_node_ids)
    added_edges = len({e["id"] for e in merged_edges} - prev_edge_ids)

    g.nodes = merged_nodes
    g.edges = merged_edges
    g.updated_at = _now()
    _audit(db, "vertex.graph.explored", "vtx_graph", graph_id,
           {"added_nodes": added_nodes, "added_edges": added_edges},
           actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(g)
    return ExploreResponse(graph=_graph_out(db, principal, g), added_nodes=added_nodes, added_edges=added_edges)


# ---------------------------------------------------------------------------
# 2b. Link merging — collapse parallel/intermediate edges between the same
#     endpoint pair into a SINGLE aggregated edge carrying a count (and a
#     summed weight if a numeric weight property is present).
#     Docs basis: vertex/link-merging.
# ---------------------------------------------------------------------------


def _numeric_weight(props: Dict[str, Any]) -> Optional[float]:
    """Pick the first numeric value among the known weight property names."""
    if not isinstance(props, dict):
        return None
    for name in _WEIGHT_PROP_NAMES:
        val = props.get(name)
        if isinstance(val, bool):
            continue
        if isinstance(val, (int, float)):
            return float(val)
    return None


def _edge_weight(edge: Dict[str, Any], weight_by_edge_id: Dict[str, float]) -> Optional[float]:
    """Return a numeric weight for a graph edge.

    Precedence: a top-level/embedded weight already materialized on the edge dict
    (``weight`` then ``value`` / ``amount``, also inside an edge ``properties``
    sub-dict), then a weight resolved from the underlying LinkInstance properties
    (``weight_by_edge_id``, keyed by edge id). Returns None when no numeric weight
    is present anywhere.
    """
    w = _numeric_weight(edge)
    if w is not None:
        return w
    w = _numeric_weight(edge.get("properties") or {})
    if w is not None:
        return w
    return weight_by_edge_id.get(str(edge.get("id")))


def _endpoint_pair_key(edge: Dict[str, Any]):
    """Unordered endpoint-pair key so parallel edges in either direction collapse."""
    s = edge.get("source_object_id")
    t = edge.get("target_object_id")
    return tuple(sorted((str(s), str(t))))


@router.post("/vertex/graphs/{graph_id}/links/merge", response_model=LinkMergeResponse)
def merge_links(graph_id: str, body: LinkMergeRequest, db: Session = Depends(get_db),
                principal: Principal = Depends(production_auth.current_principal)):
    """Collapse multiple parallel/intermediate edges between the SAME endpoint pair
    into one aggregated edge carrying a ``merged_count`` (and ``merged_weight`` when a
    numeric weight property is present), then persist the rewritten edge list.

    Selection:
      * ``link_type_id`` (optional) — only edges of that link type are eligible to
        merge; all other edges pass through unchanged.
      * ``group_by`` (optional) — additionally split buckets by an edge property
        value so semantically different edges between the same pair stay separate.
      * ``aggregation`` — ``count`` (default) or ``sum_weight``.
    """
    if body.aggregation not in MERGE_AGGREGATIONS:
        raise HTTPException(
            status_code=422,
            detail=f"aggregation must be one of {sorted(MERGE_AGGREGATIONS)}",
        )
    projects = _projects(db, principal)
    _check_link_type(db, body.link_type_id, projects)

    g = _get_graph(db, graph_id, principal, "edit")
    edges = _load_edges(g)
    before_edge_count = len(edges)

    # Resolve numeric weights from the underlying LinkInstance properties for any
    # edge id that maps to a real link (graph edges don't materialize link props).
    edge_ids = [str(e.get("id")) for e in edges if e.get("id") is not None]
    weight_by_edge_id: Dict[str, float] = {}
    # Resolve the group_by property from the underlying LinkInstance too — graph edges
    # don't materialize link properties, so grouping must fall back to the real link.
    group_val_by_edge_id: Dict[str, Any] = {}
    if edge_ids:
        link_query = db.query(models.LinkInstance).filter(models.LinkInstance.id.in_(edge_ids))
        if projects is not None:
            link_query = link_query.filter(models.LinkInstance.project_id.in_(projects))
        for li in link_query.all():
            li_props = li.properties or {}
            w = _numeric_weight(li_props)
            if w is not None:
                weight_by_edge_id[li.id] = w
            if body.group_by and body.group_by in li_props:
                group_val_by_edge_id[li.id] = li_props[body.group_by]

    def _group_val(edge: Dict[str, Any]) -> Any:
        if not body.group_by:
            return None
        # Precedence: materialized on the edge dict, then its embedded properties,
        # then the underlying LinkInstance properties (keyed by edge id).
        if body.group_by in edge:
            return edge.get(body.group_by)
        props = edge.get("properties") if isinstance(edge.get("properties"), dict) else {}
        if body.group_by in props:
            return props.get(body.group_by)
        return group_val_by_edge_id.get(str(edge.get("id")))

    # Bucket eligible edges; pass-through everything not eligible to merge.
    buckets: Dict[Any, List[Dict[str, Any]]] = {}
    bucket_order: List[Any] = []
    passthrough: List[Dict[str, Any]] = []
    for edge in edges:
        eligible = body.link_type_id is None or edge.get("link_type_id") == body.link_type_id
        if not eligible:
            passthrough.append(edge)
            continue
        key = (_endpoint_pair_key(edge), edge.get("link_type_id"), _group_val(edge))
        if key not in buckets:
            buckets[key] = []
            bucket_order.append(key)
        buckets[key].append(edge)

    merged_edges: List[Dict[str, Any]] = []
    new_edges: List[Dict[str, Any]] = []
    for key in bucket_order:
        members = buckets[key]
        if len(members) <= 1:
            # Nothing to collapse — keep the single edge as-is.
            new_edges.extend(members)
            continue
        rep = members[0]
        pair = key[0]
        member_ids = [m.get("id") for m in members]
        weights = [w for w in (_edge_weight(m, weight_by_edge_id) for m in members) if w is not None]
        summed_weight = sum(weights) if weights else None
        merged = {
            "id": f"merged::{pair[0]}::{pair[1]}::{rep.get('link_type_id') or ''}"
                  + (f"::{key[2]}" if body.group_by else ""),
            "link_type_id": rep.get("link_type_id"),
            "source_object_id": pair[0],
            "target_object_id": pair[1],
            "merged": True,
            "merged_count": len(members),
            "aggregation": body.aggregation,
            "merged_edge_ids": member_ids,
        }
        if body.group_by:
            merged["group_by"] = body.group_by
            merged["group_value"] = key[2]
        if summed_weight is not None:
            merged["merged_weight"] = summed_weight
        # The label surfaces the chosen aggregation in the UI.
        if body.aggregation == "sum_weight" and summed_weight is not None:
            merged["label"] = str(summed_weight)
        else:
            merged["label"] = str(len(members))
        merged_edges.append(merged)
        new_edges.append(merged)

    final_edges = passthrough + new_edges
    g.edges = final_edges
    g.updated_at = _now()
    _audit(db, "vertex.links.merged", "vtx_graph", graph_id,
           {"before_edge_count": before_edge_count, "after_edge_count": len(final_edges),
            "merged_edge_count": len(merged_edges), "aggregation": body.aggregation},
           actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(g)
    return LinkMergeResponse(
        graph=_graph_out(db, principal, g),
        before_edge_count=before_edge_count,
        after_edge_count=len(final_edges),
        merged_edge_count=len(merged_edges),
        merged_edges=merged_edges,
    )


# ---------------------------------------------------------------------------
# 3. Layout
# ---------------------------------------------------------------------------


@router.post("/vertex/graphs/{graph_id}/layout", response_model=GraphRead)
def relayout_graph(graph_id: str, body: LayoutRequest, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    if body.layout_type not in LAYOUT_TYPES:
        raise HTTPException(status_code=422, detail=f"layout_type must be one of {sorted(LAYOUT_TYPES)}")
    g = _get_graph(db, graph_id, principal, "edit")
    nodes = _load_nodes(g)
    edges = _load_edges(g)
    _apply_layout(nodes, edges, body.layout_type)
    g.nodes = nodes
    g.layout_type = body.layout_type
    g.updated_at = _now()
    db.commit()
    db.refresh(g)
    return _graph_out(db, principal, g)


# ---------------------------------------------------------------------------
# 4. Filter (fading)
# ---------------------------------------------------------------------------


@router.post("/vertex/graphs/{graph_id}/filter", response_model=FilterResponse)
def filter_graph(graph_id: str, body: FilterRequest, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    g = _get_graph(db, graph_id, principal, "edit")
    nodes = _load_nodes(g)
    mask = _graph_mask(db, principal, nodes)
    for type_id in sorted({str(n.get("object_type_id")) for n in nodes if n.get("object_type_id")}):
        mask.refuse(type_id, {"filter": [body.property]})
    matched = 0
    faded = 0
    for node in nodes:
        val = (node.get("properties") or {}).get(body.property)
        keep = _compare(val, body.op, body.value)
        node["faded"] = not keep
        if keep:
            matched += 1
        else:
            faded += 1
    g.nodes = nodes
    g.updated_at = _now()
    db.commit()
    db.refresh(g)
    return FilterResponse(graph=_graph_out(db, principal, g), matched=matched, faded=faded)


# ---------------------------------------------------------------------------
# 5. Style
# ---------------------------------------------------------------------------


@router.post("/vertex/graphs/{graph_id}/style", response_model=GraphRead)
def style_graph(graph_id: str, body: StyleRequest, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    g = _get_graph(db, graph_id, principal, "edit")
    styles = dict(g.styles or {})
    if body.node_styling:
        styles["node_styling"] = body.node_styling
    if body.edge_styling:
        styles["edge_styling"] = body.edge_styling
    g.styles = styles
    g.updated_at = _now()
    db.commit()
    db.refresh(g)
    return _graph_out(db, principal, g)


# ---------------------------------------------------------------------------
# 6. Templates
# ---------------------------------------------------------------------------


@router.post("/vertex/templates", response_model=TemplateRead)
def create_template(body: TemplateCreate, db: Session = Depends(get_db),
                    principal: Principal = Depends(production_auth.current_principal)):
    projects = _projects(db, principal)
    for param in body.object_params:
        ot = db.get(models.ObjectType, param.object_type_id)
        if ot is None or not _in(semantic_scope.object_type_project(ot), projects):
            raise HTTPException(status_code=404, detail=f"ObjectType '{param.object_type_id}' not found")
    for sa in body.search_arounds:
        _check_link_type(db, sa.link_type_id, projects)
    found = _template_projects(db, [p.model_dump() for p in body.object_params],
                               [s.model_dump() for s in body.search_arounds])
    if body.project_id is not None:
        if found - {body.project_id}:
            raise HTTPException(status_code=409, detail="Every object type and link type must be in the template's project")
        project_id = body.project_id
    elif len(found) > 1:
        raise HTTPException(status_code=422, detail="The template's types span projects; name its project_id")
    else:
        project_id = next(iter(found)) if found else "default"
    semantic_scope.assert_project(db, principal, project_id, "edit")
    tid = body.id or uuid.uuid4().hex
    # Ids are global, so one held in another project is refused without saying whose it is.
    existing = db.query(VtxTemplate.project_id).filter(VtxTemplate.id == tid).first()
    if existing:
        raise HTTPException(status_code=400, detail="VtxTemplate already exists" if existing.project_id == project_id
                            else f"VtxTemplate id '{tid}' is taken")
    t = VtxTemplate(
        id=tid,
        display_name=body.display_name,
        object_params=[p.model_dump() for p in body.object_params],
        scalar_params=[p.model_dump() for p in body.scalar_params],
        search_arounds=[s.model_dump() for s in body.search_arounds],
        project_id=project_id,
        created_at=_now(),
    )
    db.add(t)
    _audit(db, "vertex.template.created", "vtx_template", tid, {"display_name": body.display_name, "project_id": project_id},
           actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(t)
    return t


@router.get("/vertex/templates", response_model=List[TemplateRead])
def list_templates(db: Session = Depends(get_db),
                   principal: Principal = Depends(production_auth.current_principal)):
    projects = _projects(db, principal)
    rows = semantic_scope.accessible_query(db, principal, VtxTemplate).order_by(VtxTemplate.created_at).all()
    if projects is None:
        return rows
    # The projects of every object type and link type the templates name, read in a few
    # batched queries in place of one read per type per template; a template is shown as
    # `_template_visible` decides, when every type it names that exists is in a visible project.
    type_projects = semantic_scope.object_type_projects(
        db, (param.get("object_type_id") for t in rows for param in (t.object_params or [])))
    link_type_ids = sorted({str(sa.get("link_type_id")) for t in rows for sa in (t.search_arounds or []) if sa.get("link_type_id")})
    link_projects: Dict[str, str] = {}
    for start in range(0, len(link_type_ids), 500):
        link_projects.update(
            db.query(models.LinkType.id, models.LinkType.project_id)
            .filter(models.LinkType.id.in_(link_type_ids[start:start + 500]))
            .all()
        )

    def visible(t: "VtxTemplate") -> bool:
        for param in t.object_params or []:
            type_id = str(param.get("object_type_id"))
            if type_id in type_projects and type_projects[type_id] not in projects:
                return False
        for sa in t.search_arounds or []:
            link_id = str(sa.get("link_type_id")) if sa.get("link_type_id") else None
            if link_id in link_projects and link_projects[link_id] not in projects:
                return False
        return True

    return [t for t in rows if visible(t)]


@router.post("/vertex/templates/{template_id}/project", response_model=TemplateRead)
def assign_template_project(template_id: str, body: TemplateProjectAssign, db: Session = Depends(get_db),
                            principal: Principal = Depends(production_auth.current_principal)):
    """Move a template, or give an unassigned one a project: `edit` on it and on the target,
    and every type it names must already be in the target project."""
    t = _get_template(db, template_id, principal, "edit")
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    if _template_projects(db, t.object_params, t.search_arounds) - {body.project_id}:
        raise HTTPException(status_code=409, detail="The template names types outside that project")
    previous = t.project_id
    t.project_id = body.project_id
    _audit(db, "vertex.template.project_assigned", "vtx_template", template_id,
           {"from": previous, "to": body.project_id, "project_id": body.project_id},
           actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(t)
    return t


@router.post("/vertex/templates/{template_id}/execute", response_model=GraphRead)
def execute_template(template_id: str, body: TemplateExecuteRequest, db: Session = Depends(get_db),
                     principal: Principal = Depends(production_auth.current_principal)):
    projects = _projects(db, principal)
    t = _get_template(db, template_id, principal)

    # Resolve seeds from object_param_values, validating against the template's declared params.
    declared = {p["name"]: p["object_type_id"] for p in (t.object_params or [])}
    seed_ids: List[str] = []
    seed_objs: List[models.ObjectInstance] = []
    visible = _visible_objects(db, [body.object_param_values[name] for name in declared if name in body.object_param_values],
                               projects)
    for name, object_type_id in declared.items():
        if name not in body.object_param_values:
            raise HTTPException(status_code=422, detail=f"Missing object param value for '{name}'")
        oid = body.object_param_values[name]
        obj = visible.get(oid) if isinstance(oid, str) else _visible_object(db, oid, projects)
        if not obj:
            raise HTTPException(status_code=404, detail=f"Object '{oid}' for param '{name}' not found")
        if obj.object_type_id != object_type_id:
            raise HTTPException(
                status_code=422,
                detail=f"Object '{oid}' is not of type '{object_type_id}' required by param '{name}'",
            )
        if oid not in seed_ids:
            seed_ids.append(oid)
            seed_objs.append(obj)
    project_id = _seed_project(seed_objs, body.project_id or t.project_id)
    semantic_scope.assert_project(db, principal, project_id, "edit")
    # The search-arounds stay in the new graph's project, as exploring one does.
    projects = {project_id}

    # Build base graph from mapped seeds.
    seed_set = set(seed_ids)
    nodes: List[Dict[str, Any]] = []
    for obj in seed_objs:
        node = _node_from_object(obj)
        node["is_seed"] = True
        nodes.append(node)
    edges: List[Dict[str, Any]] = []

    # Run each defined search-around in order, accumulating nodes/edges.
    for sa in (t.search_arounds or []):
        current_ids = [n["id"] for n in nodes]
        result = _expand(db, current_ids, sa.get("link_type_id"), sa.get("direction", "both"), sa.get("depth", 1),
                         projects)
        merged_node_ids = {n["id"] for n in nodes} | result["node_ids"]
        nodes = _materialize_nodes(db, merged_node_ids, nodes, seed_set, projects)
        edge_by_id = {e["id"]: e for e in edges}
        for e in result["edges"]:
            edge_by_id[e["id"]] = e
        edges = list(edge_by_id.values())

    layout = "auto"
    _apply_layout(nodes, edges, layout)

    gid = uuid.uuid4().hex
    now = _now()
    g = VtxGraph(
        id=gid,
        display_name=body.display_name or f"{t.display_name} (run)",
        description=f"Generated from template {template_id}",
        seed_object_ids=seed_ids,
        nodes=nodes,
        edges=edges,
        layout_type=layout,
        styles={},
        owner=None,
        project_id=project_id,
        created_at=now,
        updated_at=now,
    )
    db.add(g)
    _audit(db, "vertex.template.executed", "vtx_template", template_id,
           {"graph_id": gid, "node_count": len(nodes), "edge_count": len(edges), "project_id": project_id},
           actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(g)
    return _graph_out(db, principal, g)


# ---------------------------------------------------------------------------
# 7. Events / timeline
# ---------------------------------------------------------------------------


@router.post("/vertex/graphs/{graph_id}/events")
def configure_events(graph_id: str, body: EventConfigRequest, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    g = _get_graph(db, graph_id, principal, "edit")
    cfg = VtxEventConfig(
        id=uuid.uuid4().hex,
        graph_id=g.id,
        event_object_type_id=body.event_object_type_id,
        start_time_field=body.start_time_field,
        end_time_field=body.end_time_field,
        intent=body.intent,
        created_at=_now(),
    )
    db.add(cfg)
    db.commit()
    db.refresh(cfg)
    return {
        "id": cfg.id,
        "graph_id": cfg.graph_id,
        "event_object_type_id": cfg.event_object_type_id,
        "start_time_field": cfg.start_time_field,
        "end_time_field": cfg.end_time_field,
        "intent": cfg.intent,
        "created_at": cfg.created_at,
    }


def _graph_event_configs(db: Session, graph_id: str) -> List[VtxEventConfig]:
    return db.query(VtxEventConfig).filter(VtxEventConfig.graph_id == graph_id).all()


def _node_start_ms(node: Dict[str, Any], configs: List[VtxEventConfig]) -> Optional[int]:
    """Resolve a node's event start time using a matching event config, else None."""
    props = node.get("properties") or {}
    for cfg in configs:
        if node.get("object_type_id") == cfg.event_object_type_id and cfg.start_time_field in props:
            val = props.get(cfg.start_time_field)
            if isinstance(val, (int, float)):
                return int(val)
    return None


@router.get("/vertex/graphs/{graph_id}/timeline")
def get_timeline(graph_id: str, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    g = _get_graph(db, graph_id, principal)
    configs = _graph_event_configs(db, graph_id)
    events = []
    # A masked time field reads as `***`, so the node has no time for this caller.
    for node in _graph_mask(db, principal, g.nodes).objects(g.nodes or []):
        start = _node_start_ms(node, configs)
        if start is None:
            continue
        # resolve end if a config provides it
        end = None
        props = node.get("properties") or {}
        for cfg in configs:
            if node.get("object_type_id") == cfg.event_object_type_id and cfg.end_time_field and cfg.end_time_field in props:
                ev = props.get(cfg.end_time_field)
                if isinstance(ev, (int, float)):
                    end = int(ev)
        events.append({"node_id": node["id"], "start_ms": start, "end_ms": end})
    events.sort(key=lambda e: (e["start_ms"], e["node_id"]))
    return {"graph_id": graph_id, "events": events, "count": len(events)}


@router.post("/vertex/graphs/{graph_id}/timeline/filter", response_model=FilterResponse)
def timeline_filter(graph_id: str, body: TimelineFilterRequest, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    g = _get_graph(db, graph_id, principal, "edit")
    configs = _graph_event_configs(db, graph_id)
    nodes = _load_nodes(g)
    shown = {n.get("id"): n for n in _graph_mask(db, principal, nodes).objects(nodes)}
    matched = 0
    faded = 0
    for node in nodes:
        start = _node_start_ms(shown.get(node.get("id"), node), configs)
        # Nodes without an event start are kept visible (no temporal info to filter on).
        if start is None:
            node["faded"] = False
            matched += 1
            continue
        in_window = body.start_ms <= start <= body.end_ms
        node["faded"] = not in_window
        if in_window:
            matched += 1
        else:
            faded += 1
    g.nodes = nodes
    g.updated_at = _now()
    db.commit()
    db.refresh(g)
    return FilterResponse(graph=_graph_out(db, principal, g), matched=matched, faded=faded)


# ---------------------------------------------------------------------------
# 8. Scenarios — DETERMINISTIC what-if simulation (NOT a model invoke)
# ---------------------------------------------------------------------------


@router.post("/vertex/graphs/{graph_id}/scenarios")
def create_scenario(graph_id: str, body: ScenarioRequest, db: Session = Depends(get_db),
        principal: Principal = Depends(production_auth.current_principal)):
    """Clone current node props as baseline, apply overrides to a copy, return the diff.

    This is a fully deterministic what-if simulation: there is NO model / ML invocation.
    """
    g = _get_graph(db, graph_id, principal, "edit")
    baseline: Dict[str, Dict[str, Any]] = {}
    scenario_output: Dict[str, Dict[str, Any]] = {}
    diff: Dict[str, Dict[str, Any]] = {}

    # The baseline is what the caller may read: a masked property's baseline is `***`.
    for node in _graph_mask(db, principal, g.nodes).objects(g.nodes or []):
        nid = node["id"]
        props = dict(node.get("properties") or {})
        baseline[nid] = props
        overridden = dict(props)
        node_overrides = body.parameter_overrides.get(nid, {})
        node_diff: Dict[str, Any] = {}
        for prop, new_val in node_overrides.items():
            old_val = props.get(prop)
            overridden[prop] = new_val
            if old_val != new_val:
                node_diff[prop] = {"baseline": old_val, "scenario": new_val}
        scenario_output[nid] = overridden
        if node_diff:
            diff[nid] = node_diff

    sid = uuid.uuid4().hex
    sc = VtxScenario(
        id=sid,
        graph_id=g.id,
        display_name=body.display_name,
        parameter_overrides=body.parameter_overrides,
        baseline=baseline,
        scenario_output=scenario_output,
        created_at=_now(),
    )
    db.add(sc)
    _audit(db, "vertex.scenario.created", "vtx_scenario", sid,
           {"graph_id": g.id, "changed_nodes": len(diff)},
           actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(sc)
    return {
        "id": sc.id,
        "graph_id": sc.graph_id,
        "display_name": sc.display_name,
        "kind": "deterministic_what_if_simulation",
        "baseline": baseline,
        "scenario_output": scenario_output,
        "diff": diff,
        "created_at": sc.created_at,
    }


@router.get("/vertex/graphs/{graph_id}/scenarios/{scenario_id}")
def get_scenario(graph_id: str, scenario_id: str, db: Session = Depends(get_db),
                 principal: Principal = Depends(production_auth.current_principal)):
    g = _get_graph(db, graph_id, principal)
    sc = db.query(VtxScenario).filter(
        VtxScenario.id == scenario_id, VtxScenario.graph_id == graph_id
    ).first()
    if not sc:
        raise HTTPException(status_code=404, detail=f"VtxScenario '{scenario_id}' not found")
    types = {n.get("id"): n.get("object_type_id") for n in g.nodes or [] if isinstance(n, dict)}
    baseline, scenario_output = _mask_scenario(_graph_mask(db, principal, g.nodes), types,
                                               sc.parameter_overrides or {}, sc.baseline or {}, sc.scenario_output or {})
    return {
        "id": sc.id,
        "graph_id": sc.graph_id,
        "display_name": sc.display_name,
        "kind": "deterministic_what_if_simulation",
        "parameter_overrides": sc.parameter_overrides,
        "baseline": baseline,
        "scenario_output": scenario_output,
        "created_at": sc.created_at,
    }


# ---------------------------------------------------------------------------
# 9. Control panel settings
# ---------------------------------------------------------------------------

def _control_panel_id(project_id: str) -> str:
    return f"vtx_control_panel:{project_id}"


def _control_panel(db: Session, project_id: str) -> Optional[VtxControlPanel]:
    return db.query(VtxControlPanel).filter(VtxControlPanel.project_id == project_id).first()


@router.post("/vertex/control-panel/settings")
def set_control_panel(body: ControlPanelRequest, db: Session = Depends(get_db),
                      principal: Principal = Depends(production_auth.current_principal)):
    """Merge settings into one project's control panel; needs `edit` there."""
    semantic_scope.assert_project(db, principal, body.project_id, "edit")
    row = _control_panel(db, body.project_id)
    now = _now()
    if row:
        merged = dict(row.settings or {})
        merged.update(body.settings)
        row.settings = merged
        row.updated_at = now
    else:
        row = VtxControlPanel(id=_control_panel_id(body.project_id), settings=dict(body.settings), updated_at=now,
                              project_id=body.project_id)
        db.add(row)
    _audit(db, "vertex.control_panel.updated", "vtx_control_panel", row.id,
           {"keys": sorted(body.settings), "project_id": body.project_id},
           actor=semantic_scope.principal_id(principal))
    db.commit()
    db.refresh(row)
    return {"id": row.id, "project_id": row.project_id, "settings": row.settings, "updated_at": row.updated_at}


@router.get("/vertex/control-panel/settings")
def get_control_panel(project_id: str = Query("default", pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$"),
                      db: Session = Depends(get_db),
                      principal: Principal = Depends(production_auth.current_principal)):
    """One project's control panel; needs `view` there."""
    semantic_scope.assert_project(db, principal, project_id, "view")
    row = _control_panel(db, project_id)
    if not row:
        return {"id": _control_panel_id(project_id), "project_id": project_id, "settings": {}, "updated_at": None}
    return {"id": row.id, "project_id": row.project_id, "settings": row.settings, "updated_at": row.updated_at}
