from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import unittest

from app.models import DataAsset
from app.tenancy import ProjectMembership
from app.production_auth import Principal, _permission_for_request
from app.workshop_data import DashboardQuery, catalog, query


class WorkshopDataTest(unittest.TestCase):
    def test_dashboard_viewer_scope_and_aggregation(self):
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
            assert result["charts"]["c"]["tokens"] == ['"A"']
            db.add(DataAsset(id="geo", project_id="sales", display_name="Geo", created_at=1, updated_at=1,
                             records=[{"lat": 10, "lon": 20, "code": 2}, {"lat": 40, "lon": 45, "code": "2"}]))
            db.commit()
            area = dict(id="m", kind="map", bounds=[0, 0, 30, 30])
            chart = dict(id="c", kind="chart", group="code")
            all_rows = query(DashboardQuery(source="geo", widgets=[area, chart]), db, viewer)
            assert all_rows["matched"] == 2 and all_rows["maps"]["m"]["inside"] == 1
            assert all_rows["charts"]["c"]["tokens"] == ["2", '"2"']
            filtered = query(DashboardQuery(source="geo", widgets=[dict(area, filter_dashboard=True), chart]), db, viewer)
            assert filtered["matched"] == 1 and filtered["charts"]["c"]["tokens"] == ["2"]
            outsider = Principal("other", "Other", None, ["viewer"], ["view"], project_ids=["other"])
            for fn, arg in [(catalog, "sales"), (query, request)]:
                with self.assertRaises(HTTPException) as denied:
                    fn(arg, db, outsider)
                assert denied.exception.status_code == 403


if __name__ == "__main__":
    unittest.main()
