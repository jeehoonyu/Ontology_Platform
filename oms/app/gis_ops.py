"""
GIS geometry operations & network routing (deep-fidelity pass 7, Map/GIS).

Deepens the Map/GIS tool beyond storage/feature-export with the documented spatial
operations: distance, centroid, area, bounding box, buffer, and shortest-path
**routing** over an ontology object+link network with haversine edge weights.
Additive; deterministic; reuses runtime geo helpers.
"""
import heapq
import math
import time
import uuid
from typing import Optional, List, Any, Dict, Tuple

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import String, Integer, JSON
from sqlalchemy.orm import Mapped, mapped_column, Session
from pydantic import BaseModel, ConfigDict, Field

from .database import Base, get_db
from . import models, models_action, production_auth, property_masking, runtime, semantic_scope, tenancy
from .production_auth import Principal

router = APIRouter(tags=["gis_ops"])


# ---------------------------------------------------------------------------
# SQLAlchemy models (prefix: Gis / gis_)
# ---------------------------------------------------------------------------
class GisDisplay(Base):
    """Per-layer cartographic display: symbol + value-driven style rules."""
    __tablename__ = "gis_displays"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    layer_id: Mapped[str] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String)
    symbol: Mapped[str] = mapped_column(String, default="circle")
    style_rules: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer)
    # A display on a map layer takes the layer's project; one on any other layer id names its
    # own (migration 0065 fills older rows from their map layer; the rest keep none).
    project_id: Mapped[Optional[str]] = mapped_column(String, nullable=True, index=True)


def _positions(geometry: Any) -> List[Tuple[float, float]]:
    return list(runtime._iter_positions(geometry.get("coordinates") if isinstance(geometry, dict) else geometry))


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class DistanceRequest(BaseModel):
    from_: List[float] = Field(alias="from")
    to: List[float]
    model_config = {"populate_by_name": True}


class GeometryRequest(BaseModel):
    geometry: Dict[str, Any]


class BufferRequest(BaseModel):
    point: List[float]      # [lon, lat]
    radius_m: float
    segments: int = 16


class RouteRequest(BaseModel):
    object_type_id: str
    start_object_id: str
    end_object_id: str
    link_type_id: Optional[str] = None
    geometry_field: str = "geometry"


# --- Per-layer displays ----------------------------------------------------
class GisDisplayCreate(BaseModel):
    id: Optional[str] = None
    layer_id: str
    name: str
    symbol: str = "circle"
    style_rules: Dict[str, Any] = Field(default_factory=dict)
    # Needed only for a layer id that names no map layer; a map layer's display takes the
    # layer's project, and naming another one is refused.
    project_id: Optional[str] = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


class GisDisplayProjectAssign(BaseModel):
    project_id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$")


class GisDisplayRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    layer_id: str
    name: str
    symbol: str
    style_rules: Dict[str, Any]
    project_id: Optional[str] = None
    created_at: int


# --- Value-based styling ---------------------------------------------------
class StyleStop(BaseModel):
    value: Optional[Any] = None          # exact-match value (categorical)
    max: Optional[float] = None          # graduated upper bound (<=)
    color: Optional[str] = None
    size: Optional[float] = None


class StyleEvaluateRequest(BaseModel):
    field: str
    stops: List[StyleStop]
    features: Optional[List[Dict[str, Any]]] = None
    object_type_id: Optional[str] = None
    geometry_field: str = "geometry"
    default_color: Optional[str] = None
    default_size: Optional[float] = None


# --- Temporal spatial query ------------------------------------------------
class TemporalSpatialQueryRequest(BaseModel):
    object_type_id: str
    geometry_field: str = "geometry"
    time_field: str
    start_ms: int
    end_ms: int
    near: Optional[Dict[str, Any]] = None
    radius_meters: Optional[float] = None
    bbox: Optional[List[float]] = None
    polygon: Optional[Dict[str, Any]] = None
    filters: Optional[Dict[str, Any]] = None
    limit: int = 100


# ---------------------------------------------------------------------------
# Geometry operations
# ---------------------------------------------------------------------------
@router.post("/gis/ops/distance")
def distance(body: DistanceRequest):
    d = runtime.haversine_distance_meters((body.from_[0], body.from_[1]), (body.to[0], body.to[1]))
    return {"meters": round(d, 3), "kilometers": round(d / 1000, 4)}


@router.post("/gis/ops/centroid")
def centroid(body: GeometryRequest):
    pts = _positions(body.geometry)
    if not pts:
        raise HTTPException(status_code=422, detail="geometry has no coordinates")
    lon = sum(p[0] for p in pts) / len(pts)
    lat = sum(p[1] for p in pts) / len(pts)
    return {"centroid": [round(lon, 6), round(lat, 6)], "vertices": len(pts)}


@router.post("/gis/ops/bbox")
def bbox(body: GeometryRequest):
    pts = _positions(body.geometry)
    if not pts:
        raise HTTPException(status_code=422, detail="geometry has no coordinates")
    lons = [p[0] for p in pts]
    lats = [p[1] for p in pts]
    return {"bbox": [min(lons), min(lats), max(lons), max(lats)]}


@router.post("/gis/ops/area")
def area(body: GeometryRequest):
    """Approximate polygon area in m^2 via a local equirectangular projection + shoelace."""
    geom = body.geometry
    if geom.get("type") != "Polygon":
        raise HTTPException(status_code=422, detail="area requires a Polygon geometry")
    ring = geom.get("coordinates", [[]])[0]
    if len(ring) < 4:
        raise HTTPException(status_code=422, detail="polygon ring needs >= 4 positions")
    mean_lat = math.radians(sum(p[1] for p in ring) / len(ring))
    mx = 111320.0 * math.cos(mean_lat)
    my = 110540.0
    xy = [(p[0] * mx, p[1] * my) for p in ring]
    s = 0.0
    for i in range(len(xy) - 1):
        s += xy[i][0] * xy[i + 1][1] - xy[i + 1][0] * xy[i][1]
    return {"area_m2": round(abs(s) / 2.0, 2)}


@router.post("/gis/ops/buffer")
def buffer(body: BufferRequest):
    """Approximate a circular buffer polygon around a point."""
    lon, lat = body.point[0], body.point[1]
    lat_rad = math.radians(lat)
    ring = []
    for i in range(body.segments + 1):
        theta = 2 * math.pi * i / body.segments
        dlat = (body.radius_m * math.cos(theta)) / 110540.0
        dlon = (body.radius_m * math.sin(theta)) / (111320.0 * math.cos(lat_rad) or 1e-9)
        ring.append([round(lon + dlon, 6), round(lat + dlat, 6)])
    return {"type": "Polygon", "coordinates": [ring]}


# ---------------------------------------------------------------------------
# Project boundaries and property masking
# ---------------------------------------------------------------------------
def _scoped_type(db: Session, principal: Principal, object_type_id: str) -> models.ObjectType:
    """The object type, if the caller may view its project: the same rule as `/gis/spatial-query`."""
    return semantic_scope.object_type_for(db, principal, object_type_id, "view")


def _mask(db: Session, principal: Principal, object_type: models.ObjectType) -> property_masking.PropertyMask:
    return property_masking.for_principal(db, principal, project_ids=[object_type.project_id],
                                          object_type_ids=[object_type.id])


# ---------------------------------------------------------------------------
# Network routing (shortest path over object+link graph)
# ---------------------------------------------------------------------------
@router.post("/gis/route")
def route(body: RouteRequest, db: Session = Depends(get_db),
          principal: Principal = Depends(production_auth.current_principal)):
    object_type = _scoped_type(db, principal, body.object_type_id)
    # Edge weights are distances between geometries, so a masked geometry refuses the route.
    mask = _mask(db, principal, object_type)
    mask.refuse(object_type.id, {"spatial": mask.geometry_masked(object_type.id, body.geometry_field)})
    # The route needs each object's point and each link's two ends, so it reads those
    # columns in batches; it used to hold every object and link of the type as entities.
    objects = db.query(models.ObjectInstance).filter(
        models.ObjectInstance.object_type_id == body.object_type_id,
        models.ObjectInstance.project_id == object_type.project_id,
    )
    found = {row_id for (row_id,) in objects.with_entities(models.ObjectInstance.id).filter(
        models.ObjectInstance.id.in_({body.start_object_id, body.end_object_id}))}
    if body.start_object_id not in found or body.end_object_id not in found:
        raise HTTPException(status_code=404, detail="start/end object not found in object type")

    points: Dict[str, Tuple[Any, ...]] = {}
    for object_id, properties in objects.with_entities(models.ObjectInstance.id, models.ObjectInstance.properties).yield_per(1000):
        g = (properties or {}).get(body.geometry_field)
        if isinstance(g, dict) and g.get("type") == "Point":
            point = tuple(g.get("coordinates", [None, None]))
            if point:
                points[object_id] = point

    link_q = db.query(models.LinkInstance.source_object_id, models.LinkInstance.target_object_id).filter(
        models.LinkInstance.project_id == object_type.project_id)
    if body.link_type_id:
        link_q = link_q.filter(models.LinkInstance.link_type_id == body.link_type_id)
    adjacency: Dict[str, List[Tuple[str, float]]] = {}
    edges = 0
    for a, b in link_q.yield_per(1000):
        if a in points and b in points:
            w = runtime.haversine_distance_meters(points[a], points[b])
            adjacency.setdefault(a, []).append((b, w))
            adjacency.setdefault(b, []).append((a, w))  # treat links as bidirectional for routing
            edges += 1

    # Dijkstra, keeping distances only for the objects it reaches.
    dist: Dict[str, float] = {body.start_object_id: 0.0}
    prev: Dict[str, Optional[str]] = {body.start_object_id: None}
    pq: List[Tuple[float, str]] = [(0.0, body.start_object_id)]
    while pq:
        d, node = heapq.heappop(pq)
        if d > dist.get(node, math.inf):
            continue
        if node == body.end_object_id:
            break
        for nbr, w in adjacency.get(node, []):
            nd = d + w
            if nd < dist.get(nbr, math.inf):
                dist[nbr] = nd
                prev[nbr] = node
                heapq.heappush(pq, (nd, nbr))

    if dist.get(body.end_object_id, math.inf) == math.inf:
        return {"reachable": False, "edges": edges, "path": [], "total_distance_m": None}
    path = []
    cur: Optional[str] = body.end_object_id
    while cur is not None:
        path.append(cur)
        cur = prev[cur]
    path.reverse()
    return {"reachable": True, "edges": edges, "hops": len(path) - 1,
            "path": path, "total_distance_m": round(dist[body.end_object_id], 3)}


# ---------------------------------------------------------------------------
# Per-layer DISPLAYS (symbol + style rules)
# ---------------------------------------------------------------------------
def _layer_projects(db: Session, layer_ids: List[str]) -> Dict[str, str]:
    """The project of each named layer that is a map layer definition."""
    if not layer_ids:
        return {}
    rows = db.query(models.MapLayerDefinition.id, models.MapLayerDefinition.project_id).filter(
        models.MapLayerDefinition.id.in_(sorted(set(layer_ids)))
    ).all()
    return {layer_id: project_id for layer_id, project_id in rows}


def gis_display_for(db: Session, principal: Principal, display_id: str, permission: str) -> GisDisplay:
    """A display belongs to its project, and one in a project the caller cannot reach reads as
    missing. One made before migration 0065 on a layer id that names no map layer has none,
    and only a principal who holds every project reaches it until it is assigned."""
    projects = tenancy.accessible_project_ids(db, semantic_scope.effective_principal(principal), permission)
    query = db.query(GisDisplay).filter(GisDisplay.id == display_id)
    if projects is not None:
        query = query.filter(GisDisplay.project_id.in_(projects))
    row = query.first()
    if not row:
        raise HTTPException(status_code=404, detail=f"GisDisplay '{display_id}' not found")
    return row


def _display_project(db: Session, layer_id: str, requested: Optional[str]) -> str:
    """The project a display on this layer belongs to."""
    layer_project = _layer_projects(db, [layer_id]).get(layer_id)
    if layer_project is None:
        return requested or "default"
    if requested is not None and requested != layer_project:
        raise HTTPException(status_code=409, detail="A display on a map layer belongs to that layer's project")
    return layer_project


def _audit(db: Session, principal: Principal, event_type: str, display_id: str, payload: Dict[str, Any]) -> None:
    db.add(models_action.AuditLog(id=uuid.uuid4().hex, actor=semantic_scope.principal_id(principal),
                                  event_type=event_type, subject_type="gis_display", subject_id=display_id,
                                  payload=payload))


@router.post("/gis/displays", response_model=GisDisplayRead)
def create_gis_display(body: GisDisplayCreate, db: Session = Depends(get_db),
                       principal: Principal = Depends(production_auth.current_principal)):
    project_id = _display_project(db, body.layer_id, body.project_id)
    semantic_scope.assert_project(db, principal, project_id, "edit")
    display_id = body.id or uuid.uuid4().hex
    # Ids are global, so one held in another project is refused without saying whose it is.
    existing = db.query(GisDisplay.project_id).filter(GisDisplay.id == display_id).first()
    if existing:
        detail = ("GisDisplay already exists" if existing.project_id == project_id
                  else f"GisDisplay id '{display_id}' is taken")
        raise HTTPException(status_code=400, detail=detail)
    row = GisDisplay(
        id=display_id,
        layer_id=body.layer_id,
        name=body.name,
        symbol=body.symbol,
        style_rules=body.style_rules,
        project_id=project_id,
        created_at=int(time.time()),
    )
    db.add(row)
    _audit(db, principal, "gis.display.created", display_id, {"layer_id": body.layer_id, "project_id": project_id})
    db.commit()
    db.refresh(row)
    return row


@router.get("/gis/displays", response_model=List[GisDisplayRead])
def list_gis_displays(
    layer_id: Optional[str] = None,
    db: Session = Depends(get_db),
    principal: Principal = Depends(production_auth.current_principal),
):
    query = semantic_scope.accessible_query(db, principal, GisDisplay)
    if layer_id is not None:
        query = query.filter(GisDisplay.layer_id == layer_id)
    return query.order_by(GisDisplay.created_at).all()


@router.get("/gis/displays/{display_id}", response_model=GisDisplayRead)
def get_gis_display(display_id: str, db: Session = Depends(get_db),
                    principal: Principal = Depends(production_auth.current_principal)):
    return gis_display_for(db, principal, display_id, "view")


@router.post("/gis/displays/{display_id}/project", response_model=GisDisplayRead)
def assign_gis_display_project(display_id: str, body: GisDisplayProjectAssign, db: Session = Depends(get_db),
                               principal: Principal = Depends(production_auth.current_principal)):
    """Move a display, or give an unassigned one a project: `edit` on it and on the target.
    A display on a map layer stays in the layer's project."""
    row = gis_display_for(db, principal, display_id, "edit")
    project_id = _display_project(db, row.layer_id, body.project_id)
    semantic_scope.assert_project(db, principal, project_id, "edit")
    previous = row.project_id
    row.project_id = project_id
    _audit(db, principal, "gis.display.project_assigned", display_id,
           {"from": previous, "to": project_id, "project_id": project_id})
    db.commit()
    db.refresh(row)
    return row


# ---------------------------------------------------------------------------
# VALUE-BASED STYLING (resolve color/size per feature against stops)
# ---------------------------------------------------------------------------
def _resolve_style(value: Any, stops: List[StyleStop],
                   default_color: Optional[str], default_size: Optional[float]) -> Dict[str, Any]:
    """Resolve {color,size} for a property value against an ordered stop list.

    Categorical stops (with `value`) match by equality. Graduated stops (with
    `max`) match the first stop whose `max` is >= the numeric value; graduated
    stops are evaluated in ascending `max` order for a deterministic result.
    """
    resolved: Dict[str, Any] = {"color": default_color, "size": default_size}

    # Exact (categorical) match first.
    for stop in stops:
        if stop.value is not None and stop.value == value:
            return {"color": stop.color, "size": stop.size}

    # Graduated match on numeric value.
    numeric: Optional[float] = None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        numeric = float(value)
    if numeric is not None:
        graduated = sorted(
            [s for s in stops if s.max is not None],
            key=lambda s: float(s.max),
        )
        for stop in graduated:
            if numeric <= float(stop.max):
                return {"color": stop.color, "size": stop.size}

    return resolved


@router.post("/gis/style/evaluate")
def evaluate_gis_style(body: StyleEvaluateRequest, db: Session = Depends(get_db),
                       principal: Principal = Depends(production_auth.current_principal)):
    if not body.features and not body.object_type_id:
        raise HTTPException(status_code=422, detail="provide either features or object_type_id")

    features: List[Dict[str, Any]]
    if body.features is not None:
        features = body.features
    else:
        object_type = _scoped_type(db, principal, body.object_type_id)
        # Each result returns the styled value itself, so a masked field refuses the read.
        _mask(db, principal, object_type).refuse(object_type.id, {"style": [body.field]})
        rows, _ = runtime._logic_object_rows(db, body.object_type_id, {}, limit=10000,
                                             project_id=object_type.project_id)
        features = [
            {"id": row.id, "properties": dict(row.properties or {})}
            for row in rows
        ]

    results: List[Dict[str, Any]] = []
    for index, feature in enumerate(features):
        props = feature.get("properties")
        if not isinstance(props, dict):
            props = feature  # allow a flat dict of properties
        value = props.get(body.field) if isinstance(props, dict) else None
        style = _resolve_style(value, body.stops, body.default_color, body.default_size)
        results.append({
            "id": feature.get("id", index) if isinstance(feature, dict) else index,
            "value": value,
            "color": style["color"],
            "size": style["size"],
        })

    return {
        "field": body.field,
        "count": len(results),
        "results": results,
    }


# ---------------------------------------------------------------------------
# TEMPORAL spatial query (spatial filter + time-window filter)
# ---------------------------------------------------------------------------
@router.post("/gis/spatial-query-temporal")
def spatial_query_temporal(body: TemporalSpatialQueryRequest, db: Session = Depends(get_db),
                           principal: Principal = Depends(production_auth.current_principal)):
    if body.start_ms > body.end_ms:
        raise HTTPException(status_code=422, detail="start_ms must be <= end_ms")
    object_type = _scoped_type(db, principal, body.object_type_id)
    mask = _mask(db, principal, object_type)
    # The time window filters on `time_field`, and the spatial filter on the geometry.
    mask.refuse(object_type.id, {
        "filter": [*property_masking.filter_fields(body.filters), body.time_field],
        "spatial": mask.geometry_masked(object_type.id, body.geometry_field),
    })
    try:
        spatial = runtime.spatial_query_objects(
            db,
            object_type_id=body.object_type_id,
            project_id=object_type.project_id,
            filters=body.filters,
            geometry_field=body.geometry_field,
            near=body.near,
            radius_meters=body.radius_meters,
            bbox=body.bbox,
            polygon=body.polygon,
            limit=body.limit,
            include_lineage=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    matched: List[Dict[str, Any]] = []
    for obj in spatial["objects"]:
        ts = (obj.get("properties") or {}).get(body.time_field)
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            continue
        if body.start_ms <= ts <= body.end_ms:
            matched.append(obj)

    return {
        "object_type_id": body.object_type_id,
        "geometry_field": body.geometry_field,
        "time_field": body.time_field,
        "window": {"start_ms": body.start_ms, "end_ms": body.end_ms},
        "spatial_total": spatial["total"],
        "count": len(matched),
        "objects": mask.objects(matched),
    }
