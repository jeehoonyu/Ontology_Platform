from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import pytest

from app.models import DataAsset
from app.tenancy import ProjectMembership
from app.production_auth import Principal, _permission_for_request
from app.workshop_data import DashboardQuery, catalog, query


def test_dashboard_viewer_scope_and_aggregation():
    engine = create_engine("sqlite://")
    DataAsset.__table__.create(engine)
    ProjectMembership.__table__.create(engine)
    viewer = Principal("reader", "Reader", None, ["viewer"], ["view"], project_ids=["sales"])
    assert _permission_for_request("POST", "/workshop-data/query") == "view"
    with Session(engine) as db:
        db.add(DataAsset(id="a", project_id="sales", display_name="Sample", created_at=1, updated_at=1,
                         records=[{"kind": "A", "val": -4}, {"kind": "A", "val": "6"}, {"kind": "A", "val": None}]))
        db.commit()
        request = DashboardQuery(source="a", widgets=[dict(id="c", kind="chart", group="kind",
                                                          measure="val", operation="average")])
        assert catalog("sales", db, viewer)[0]["count"] == 3
        result = query(request, db, viewer)
        assert result["rows"] == []
        assert result["charts"]["c"]["points"] == [("A", 1)]
        outsider = Principal("other", "Other", None, ["viewer"], ["view"], project_ids=["other"])
        for fn, arg in [(catalog, "sales"), (query, request)]:
            with pytest.raises(HTTPException) as denied:
                fn(arg, db, outsider)
            assert denied.value.status_code == 403
