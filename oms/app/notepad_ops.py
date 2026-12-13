"""
Notepad — deep render with live charts, templated text & markdown export
(deep-fidelity pass 11). Extends the base render with `chart` blocks (object-set
aggregation series), `template` blocks (interpolated from context + object props),
filtered metrics, and a rendered markdown export string. Additive; deterministic.
"""
import json
from typing import Optional, List, Any, Dict

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field

from .database import get_db
from . import production_auth, runtime, templating, notepad as _notepad
from .production_auth import Principal

router = APIRouter(tags=["notepad_ops"])


def _agg(rows, op, field):
    nums = [(r.properties or {}).get(field) for r in rows
            if isinstance((r.properties or {}).get(field), (int, float)) and not isinstance((r.properties or {}).get(field), bool)]
    if op == "count":
        return len(rows)
    if op == "sum":
        return sum(nums)
    if op == "avg":
        return round(sum(nums) / len(nums), 6) if nums else 0
    if op == "min":
        return min(nums) if nums else None
    if op == "max":
        return max(nums) if nums else None
    return len(rows)


class RenderFullRequest(BaseModel):
    context: Dict[str, Any] = Field(default_factory=dict)


@router.post("/notepad/documents/{document_id}/render-full")
def render_full(document_id: str, body: RenderFullRequest, db: Session = Depends(get_db),
                principal: Principal = Depends(production_auth.current_principal)):
    doc = _notepad.document_for(db, principal, document_id, "view")
    scope = _notepad.LiveScope(db, principal).prefetch(doc.blocks)

    read_rows: Dict[str, List[Any]] = {}

    def rows_for(block):
        """Rows of a visible type, in that type's project; none for a hidden or missing type.

        Blocks over the same type and filters share one read: each block read every row of its
        type again, and a document of charts and metrics over one type read it once a block."""
        project = scope.type_project(block.get("object_type_id"))
        if project is None:
            return []
        try:
            key = json.dumps([block.get("object_type_id"), block.get("filters", {}), project], sort_keys=True, default=str)
        except (TypeError, ValueError):
            key = None
        if key is not None and key in read_rows:
            return read_rows[key]
        rows, _ = runtime._logic_object_rows(db, block.get("object_type_id"), block.get("filters", {}), 10 ** 9,
                                             project_id=project)
        if key is not None:
            read_rows[key] = rows
        return rows

    def masked_for(block, *fields):
        return scope.masked(block.get("object_type_id"), [*(block.get("filters") or {}).keys(), *fields])
    ctx = dict(body.context)
    resolved: List[Dict[str, Any]] = []
    md_lines: List[str] = [f"# {doc.title}", ""]

    for block in (doc.blocks or []):
        bt = block.get("type")
        if bt == "heading":
            text = str(block.get("content", ""))
            resolved.append({"type": bt, "content": text})
            md_lines += [f"## {text}", ""]
        elif bt in ("text", "template"):
            template = str(block.get("content") or block.get("template") or "")
            try:
                text = templating.fill(template, ctx)
            except Exception:
                text = template
            resolved.append({"type": bt, "content": text})
            md_lines += [text, ""]
        elif bt == "object_reference":
            obj = scope.object(block.get("object_id"))
            props = scope.properties(obj)
            resolved.append({"type": bt, "object_id": block.get("object_id"), "resolved": props, "exists": obj is not None})
            md_lines += [f"- **{block.get('object_id')}**: {props}", ""]
        elif bt in ("object_table", "metric"):
            agg = block.get("agg", "count")
            masked = masked_for(block, *([block.get("field")] if bt == "metric" and agg != "count" and block.get("field") else []))
            if masked:
                resolved.append({"type": bt, "object_type_id": block.get("object_type_id"), "masked_fields": masked,
                                 **({"value": None} if bt == "metric" else {"row_count": None, "sample_ids": []})})
                md_lines += [f"_{block.get('object_type_id')}: masked_", ""]
                continue
            rows = rows_for(block)
            if bt == "metric":
                val = _agg(rows, block.get("agg", "count"), block.get("field"))
                resolved.append({"type": "metric", "object_type_id": block.get("object_type_id"), "value": val})
                md_lines += [f"**{block.get('title', 'Metric')}:** {val}", ""]
            else:
                resolved.append({"type": "object_table", "object_type_id": block.get("object_type_id"),
                                 "row_count": len(rows), "sample_ids": [r.id for r in rows[:5]]})
                md_lines += [f"_{block.get('object_type_id')} table — {len(rows)} rows_", ""]
        elif bt == "chart":
            group_by = block.get("group_by")
            agg, field = block.get("agg", "count"), block.get("field")
            masked = masked_for(block, *([group_by] if group_by else []), *([field] if field and agg != "count" else []))
            if masked:
                resolved.append({"type": "chart", "object_type_id": block.get("object_type_id"),
                                 "group_by": group_by, "series": [], "masked_fields": masked})
                md_lines += [f"_{block.get('object_type_id')}: masked_", ""]
                continue
            rows = rows_for(block)
            series = []
            if group_by:
                buckets: Dict[Any, List[Any]] = {}
                for r in rows:
                    buckets.setdefault((r.properties or {}).get(group_by), []).append(r)
                series = [{"group": g, "value": _agg(grp, agg, field)} for g, grp in buckets.items()]
            resolved.append({"type": "chart", "object_type_id": block.get("object_type_id"),
                             "group_by": group_by, "series": series})
            md_lines += [f"_chart: {agg}({field or '*'}) by {group_by}_ -> {series}", ""]
        else:
            resolved.append(dict(block))

    return {"document_id": document_id, "title": doc.title, "blocks": resolved,
            "markdown_export": "\n".join(md_lines)}
