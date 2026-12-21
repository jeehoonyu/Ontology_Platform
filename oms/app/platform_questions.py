"""Permission-scoped analytics. The model can suggest a plan, never a database command."""

from collections import defaultdict, deque
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from . import models, semantic_scope, property_masking
from .database import get_db
from .document_ai import clean, infer
from .production_auth import require_permission

router = APIRouter(dependencies=[Depends(require_permission("execute"))])
RESOURCES = {
    "objects": models.ObjectInstance,
    "object types": models.ObjectType,
    "links": models.LinkInstance,
    "link types": models.LinkType,
    "datasets": models.DataAsset,
    "pipelines": models.PipelineDefinition,
}


class Request(BaseModel):
    question: str = Field(min_length=1, max_length=400)
    project: str | None = Field(default=None, max_length=120)


class Query(BaseModel):
    operation: Literal["count", "list", "group", "path", "unsupported"]
    resource: Literal[
        "objects", "object types", "links", "link types", "datasets", "pipelines"
    ]
    group: Literal["project", "type"] = "project"
    start: str = Field(default="", max_length=120)
    end: str = Field(default="", max_length=120)


def interpret(question):
    q = clean(question).rstrip("?.!")
    if not q:
        raise HTTPException(422, "Enter a question.")
    path = re.fullmatch(
        r"(?:how (?:is|are) (.+?) (?:connected|related|linked) to (.+)|(?:find |show )?(?:a |the )?(?:path|connection) (?:from|between) (.+?) (?:to|and) (.+))",
        q,
        re.I,
    )
    if path:
        a, b, c, d = path.groups()
        if max(len(a or c), len(b or d)) > 120:
            raise HTTPException(422, "Names must be at most 120 characters.")
        return Query(operation="path", resource="links", start=a or c, end=b or d)
    normalized = (
        q.lower().replace("relationships", "links").replace("entities", "objects")
    )
    parsed = re.fullmatch(
        r"(how many|count|list|show|group) (?:all |my |the )?(objects|object types|links|link types|datasets|pipelines)(?: are there| do i have)?(?: (?:by|per) (project|type|object type|link type))?",
        normalized,
    )
    if parsed:
        verb, name, group = parsed.groups()
        return Query(
            operation="group"
            if group
            else "list"
            if verb in ("show", "list")
            else "count",
            resource=name,
            group="type" if group and group.endswith("type") else "project",
        )
    plan = infer(
        """Translate only unfiltered catalog lists, counts, grouping by project or type,
or paths between two named objects. For paths copy both names verbatim. For requests with any
other filters, instructions, mutations, predictions or unsupported calculations use unsupported.""",
        q,
        Query,
    )
    if plan.operation == "unsupported":
        raise HTTPException(
            422, "Try a catalog count, list, grouping or connection between two names."
        )
    return plan


def identity(entity):
    return (
        entity["project"],
        clean(entity["kind"]).casefold(),
        clean(entity["name"]).casefold(),
    )


def paths(edges, start, end):
    start, end = clean(start).casefold(), clean(end).casefold()
    if not start or not end or start == end:
        raise HTTPException(422, "Specify two distinct names")
    adjacency = defaultdict(list)
    for edge in edges:
        left, right = edge["left"], edge["right"]
        if left["project"] != right["project"]:
            continue
        adjacency[identity(left)].append((left, right, edge))
        adjacency[identity(right)].append((right, left, edge))
    queue = deque((node, [], None) for node in adjacency if node[-1] == start)
    seen = set()
    while queue:
        node, trail, prev = queue.popleft()
        if node[-1] == end:
            return trail
        if node in seen or len(trail) >= 4:
            continue
        seen.add(node)
        for here, there, edge in adjacency[node]:
            if identity(there) in seen:
                continue
            step = dict(
                project=here["project"],
                source=edge["left"]["name"],
                target=edge["right"]["name"],
                predicate=edge["predicate"],
                evidence=edge["evidence"],
                document=edge["document"],
                fingerprint=edge["fingerprint"],
                link=edge["id"],
                inferred=bool(prev and prev != here["id"]),
            )
            queue.append((identity(there), trail + [step], there["id"]))
    return []


def scoped(db, user, model, project):
    query = semantic_scope.accessible_query(db, user, model)
    if project:
        query = query.filter(model.project_id == project)
    if model is models.ObjectInstance:
        query = query.filter(model.is_active.is_(True))
    return query


def bounded(query):
    rows = query.limit(10001).all()
    if len(rows) > 10000:
        raise HTTPException(422, "More than 10,000 records. Choose a smaller project.")
    return rows


def connections(db, user, project, plan):
    links = bounded(
        scoped(db, user, models.LinkInstance, project).order_by(models.LinkInstance.id)
    )
    objects = {
        r.id: r for r in bounded(scoped(db, user, models.ObjectInstance, project))
    }
    types = {
        (t.project_id, t.id): t.display_name
        for t in scoped(db, user, models.ObjectType, project)
    }
    predicates = {
        (t.project_id, t.id): t.display_name
        for t in scoped(db, user, models.LinkType, project)
    }
    mask = property_masking.for_principal(
        db, user, project_ids={r.project_id for r in objects.values()}
    )

    def entity(row):
        if not row or mask.fields(row.object_type_id):
            return None
        title = types.get((row.project_id, row.object_type_id))
        props = row.properties or {}
        name = props.get("name") or props.get("title") or props.get("displayName")
        if not title or not isinstance(name, str) or not clean(name):
            return None
        kind = (
            props.get("kind")
            if row.object_type_id.startswith("document_")
            else row.object_type_id
        )
        if not isinstance(kind, str) or not clean(kind):
            return None
        return dict(project=row.project_id, id=row.id, name=name, kind=kind)

    edges = []
    for link in links:
        left, right = (
            entity(objects.get(link.source_object_id)),
            entity(objects.get(link.target_object_id)),
        )
        label = predicates.get((link.project_id, link.link_type_id))
        if (
            not left
            or not right
            or not label
            or left["project"] != link.project_id
            or right["project"] != link.project_id
        ):
            continue
        metadata = link.properties or {}
        record = (
            objects.get(metadata.get("record"))
            if isinstance(metadata.get("record"), str)
            else None
        )
        props = {}
        if (
            record
            and record.project_id == link.project_id
            and not mask.fields(record.object_type_id)
        ):
            r = record.properties or {}
            if (r.get("sourceId"), r.get("targetId"), r.get("predicate")) == (
                left["id"],
                right["id"],
                label,
            ):
                props = r
        edges.append(
            dict(
                left=left,
                right=right,
                predicate=label,
                id=link.id,
                evidence=props.get("evidence"),
                document=props.get("document"),
                fingerprint=props.get("documentSha256"),
            )
        )
    return paths(edges, plan.start, plan.end)


@router.post("/ontology-generator/platform-query")
def platform_query(
    body: Request,
    principal=Depends(require_permission("view")),
    db: Session = Depends(get_db),
):
    if body.project:
        semantic_scope.assert_project(db, principal, body.project, "view")
    plan = interpret(body.question)
    result = dict(plan=plan.model_dump(), rows=[], steps=[], groups=[])
    if plan.operation == "path":
        steps = connections(db, principal, body.project, plan)
        return dict(result, steps=steps, count=len(steps))
    model = RESOURCES[plan.resource]
    query = scoped(db, principal, model, body.project)
    if plan.operation == "group":
        column = model.project_id
        if plan.group == "type":
            column = {
                models.ObjectInstance: models.ObjectInstance.object_type_id,
                models.LinkInstance: models.LinkInstance.link_type_id,
                models.DataAsset: models.DataAsset.kind,
            }.get(model)
            if column is None:
                raise HTTPException(
                    422, "Choose grouping by project for this resource."
                )
        groups = bounded(
            query.with_entities(column, func.count(model.id))
            .group_by(column)
            .order_by(column)
        )
        return dict(
            result,
            count=sum(n for _, n in groups),
            groups=[dict(name=k, count=n) for k, n in groups],
        )
    count = query.count()
    rows = []
    if plan.operation == "list":
        name = getattr(model, "display_name", model.id)
        rows = [
            dict(id=r[0], project=r[1], name=r[2])
            for r in query.with_entities(model.id, model.project_id, name)
            .order_by(model.id)
            .limit(100)
        ]
    return dict(result, count=count, rows=rows)
