"""Read-only, project-scoped dashboard queries over the JSON dataset store."""
from collections import defaultdict
import json
import math
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from . import models, semantic_scope
from .database import get_db
from .production_auth import Principal, require_permission

router = APIRouter()
view = Depends(require_permission("view"))


class Filter(BaseModel):
    column: str
    value: str = ""


class Widget(BaseModel):
    id: str
    kind: Literal["chart", "map"]
    group: str = ""
    measure: str = ""
    operation: Literal["count", "sum", "average"] = "count"
    series: bool = False
    lat: str = ""
    lng: str = ""
    filter_dashboard: bool = False
    bounds: tuple[float, float, float, float] | None = None


class DashboardQuery(BaseModel):
    source: str
    filters: list[Filter] = Field(default_factory=list, max_length=40)
    widgets: list[Widget] = Field(default_factory=list, max_length=60)
    table: bool = False
    page: int = Field(default=0, ge=0)


def records(db, asset_id, project_id):
    # Stream individual rows instead of materializing the whole ORM JSON array.
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        sql = "SELECT j.value FROM data_assets a, json_each(a.records) j WHERE a.id=:id AND a.project_id=:project_id"
    elif dialect == "postgresql":
        sql = "SELECT j.value FROM data_assets a, json_array_elements(a.records::json) j WHERE a.id=:id AND a.project_id=:project_id"
    else:
        yield from db.query(models.DataAsset).filter_by(id=asset_id, project_id=project_id).one().records
        return
    with db.execute(text(sql).execution_options(yield_per=512), {"id": asset_id, "project_id": project_id}) as result:
        for value, in result:
            yield json.loads(value) if isinstance(value, str) else value


@router.get("/workshop-data/catalog")
def catalog(project_id: str, db: Session = Depends(get_db), principal: Principal = view):
    semantic_scope.assert_project(db, principal, project_id, "view")
    dialect = db.get_bind().dialect.name
    # Discover sparse columns without decoding the entire project into Python.
    if dialect in {"sqlite", "postgresql"}:
        keys = """
            (SELECT json_group_array(DISTINCT col.key)
             FROM json_each(a.records) rec, json_each(rec.value) col)
        """ if dialect == "sqlite" else """
            (SELECT json_agg(DISTINCT col.key)
             FROM json_array_elements(a.records::json) rec,
                  LATERAL json_object_keys(rec.value) col(key))
        """
        length = "json_array_length(a.records)" if dialect == "sqlite" else "json_array_length(a.records::json)"
        statement = text(f"SELECT a.id, a.display_name, {length}, {keys} FROM data_assets a WHERE a.project_id=:project")
        return [dict(id=key, display_name=name, count=count,
                     columns=json.loads(columns) if isinstance(columns, str) else (columns or []))
                for key, name, count, columns in db.execute(statement, {"project": project_id})]
    return [dict(id=a.id, display_name=a.display_name, count=len(a.records),
                 columns=list(dict.fromkeys(key for row in a.records for key in row)))
            for a in db.query(models.DataAsset).filter_by(project_id=project_id).yield_per(1)]


def number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def token(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class MapPoints:
    def __init__(self, spec):
        self.spec = spec
        self.mapped = self.inside = 0
        self.points = []
        self.grid = {}

    def contains(self, row):
        spec = self.spec
        y, x = number(row.get(spec.lat)), number(row.get(spec.lng))
        if y is None or x is None or abs(y) > 90 or abs(x) > 180:
            return False
        south, west, north, east = spec.bounds
        return south <= y <= north and west <= x <= east

    def add(self, row, index):
        spec = self.spec
        y, x = number(row.get(spec.lat)), number(row.get(spec.lng))
        if y is None or x is None or abs(y) > 90 or abs(x) > 180:
            return
        self.mapped += 1
        south, west, north, east = spec.bounds or (-90, -180, 90, 180)
        if not (south <= y <= north and west <= x <= east):
            return
        self.inside += 1
        if self.inside <= 400:
            self.points.append(dict(lat=y, lng=x, count=1, label=str(row.get("name") or row.get("id") or index)))
        key = (int(16 * (y - south) / max(1e-9, north - south)),
               int(22 * (x - west) / max(1e-9, east - west)))
        cell = self.grid.setdefault(key, dict(lat=0, lng=0, count=0, label="Cluster"))
        cell["lat"] += y
        cell["lng"] += x
        cell["count"] += 1

    def result(self):
        points = self.points if self.inside <= 400 else [
            {**c, "lat": c["lat"] / c["count"], "lng": c["lng"] / c["count"]} for c in self.grid.values()]
        return dict(points=points, mapped=self.mapped, inside=self.inside)


@router.post("/workshop-data/query")
def query(body: DashboardQuery, db: Session = Depends(get_db), principal: Principal = view):
    asset = db.query(models.DataAsset.project_id, models.DataAsset.display_name).filter_by(id=body.source).first()
    if not asset:
        raise HTTPException(404, "Dataset not found")
    semantic_scope.assert_project(db, principal, asset.project_id, "view")
    if len({w.id for w in body.widgets}) != len(body.widgets):
        raise HTTPException(422, "Widget IDs must be unique")
    columns, rows = {}, []
    choices = {f.column: {} for f in body.filters if f.column}
    active = [f for f in body.filters if f.column and f.value]
    charts = [w for w in body.widgets if w.kind == "chart"]
    groups = {w.id: defaultdict(lambda: [0, 0.0]) for w in charts}
    maps = {w.id: MapPoints(w) for w in body.widgets if w.kind == "map"}
    total = matched = 0
    for row in records(db, body.source, asset.project_id):
        total += 1
        columns.update(dict.fromkeys(row))
        for key, options in choices.items():
            if len(options) <= 500:
                options[token(row.get(key))] = None
        if any(token(row.get(f.column)) != f.value for f in active):
            continue
        for layer in maps.values():
            if not layer.spec.lat:
                layer.spec.lat = next((k for k in row if k.lower() in {"lat", "latitude"}), "")
            if not layer.spec.lng:
                layer.spec.lng = next((k for k in row if k.lower() in {"lon", "lng", "longitude"}), "")
        if any(layer.spec.filter_dashboard and layer.spec.bounds and not layer.contains(row)
               for layer in maps.values()):
            continue
        if body.table and body.page * 100 <= matched < (body.page + 1) * 100:
            rows.append(row)
        matched += 1
        for w in charts:
            if not w.group:
                w.group = next((k for k in row if k.lower() in {"status", "category", "type", "region"}), next(iter(row), ""))
            value = 1 if w.operation == "count" else number(row.get(w.measure))
            if value is None:
                continue
            key = row.get(w.group)
            acc = groups[w.id][token(key)]
            acc[0] += 1
            acc[1] += value
        for layer in maps.values():
            layer.add(row, total)
    results = {}
    for w in charts:
        points = [(json.loads(k), s / n if w.operation == "average" else s) for k, (n, s) in groups[w.id].items()]
        if w.series:
            points.sort(key=lambda p: (0, float(p[0])) if number(p[0]) is not None else (1, str(p[0])))
        else:
            points.sort(key=lambda p: -p[1])
        if any(not math.isfinite(value) for _, value in points):
            raise HTTPException(422, "Chart values exceed the supported numeric range")
        visible = points[:100 if w.series else 20]
        results[w.id] = dict(column=w.group, size=len(points),
                             tokens=[token(key) for key, _ in visible],
                             points=[("(missing)" if key is None else str(key), value) for key, value in visible])
    return dict(display_name=asset.display_name, total=total, matched=matched, columns=list(columns),
                rows=rows, choices={k: list(v) for k, v in choices.items()}, charts=results,
                maps={key: m.result() for key, m in maps.items()})
