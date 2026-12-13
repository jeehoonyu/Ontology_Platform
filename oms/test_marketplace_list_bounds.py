import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'marketplace_list_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app.marketplace import DevopsProduct, ProductRelease  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
PRODUCTS = 1_200
CEILING = 2_600
STATEMENT_CEILING = 10
passed = 0


def check(condition, label, payload=None):
    global passed
    assert condition, f"{label}: {payload}"
    passed += 1


class IdentityMapWatch:
    def __init__(self):
        self.peak = 0

    def __enter__(self):
        self._listener = lambda session, instance: self._sample(session)
        event.listen(Session, "loaded_as_persistent", self._listener)
        return self

    def _sample(self, session):
        self.peak = max(self.peak, len(session.identity_map))

    def __exit__(self, *exc):
        event.remove(Session, "loaded_as_persistent", self._listener)
        return False


class StatementCount:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        self._listener = lambda *args: setattr(self, "count", self.count + 1)
        event.listen(engine, "before_cursor_execute", self._listener)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._listener)
        return False


ok_projects = ("alpha", "beta")
client.post("/tenancy/organizations", json={"id": "market-org", "display_name": "Market Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "market-org", "display_name": project_id})

"""The marketplace list reads each product's newest release in batches, not one query per product.

PRODUCTS products in alpha or beta have up to four releases each. Some have none, some have two
releases at the newest time (the larger release id is shown).
"""

NOW = 1_700_000_000
client.get("/marketplace")
products, releases, expected_latest = [], [], {}
for index in range(PRODUCTS):
    product_id = f"product_{index:05d}"
    products.append({"id": product_id, "display_name": product_id, "description": None, "resources": [],
                     "publisher": "system", "mode": "bootstrap", "created_at": NOW + index,
                     "project_id": ok_projects[index % 2]})
    count = index % 5
    newest = None
    for release in range(count):
        row = {"id": f"release_{index:05d}_{release}", "product_id": product_id, "version": f"1.{release}.0",
               "channel": "stable", "notes": None, "created_at": NOW + release}
        releases.append(row)
        newest = row
    if newest and index % 3 == 0:  # an equal-time release with a smaller id: the larger id stays shown
        releases.append({**newest, "id": f"release_{index:05d}", "version": "tie"})
    if newest:
        expected_latest[product_id] = newest

with engine.begin() as conn:
    conn.execute(DevopsProduct.__table__.insert(), products)
    conn.execute(ProductRelease.__table__.insert(), releases)

newest_first = [f"product_{index:05d}" for index in reversed(range(PRODUCTS))]


def listing(label):
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/marketplace")
    check(response.status_code == 200, f"{label} list responds", response.text)
    body = response.json()
    print(f"{label}: {len(body)} products, {statements.count} statements, identity-map peak {watch.peak}")
    check(statements.count <= STATEMENT_CEILING, f"{label} statements stay under {STATEMENT_CEILING}", statements.count)
    check(watch.peak <= CEILING, f"{label} identity map stays under {CEILING}", watch.peak)
    for entry in body:
        want = expected_latest.get(entry["id"])
        got = entry["latest_release"]
        check((got or {}).get("id") == (want or {}).get("id"), f"{label} newest release of {entry['id']}", got)
        if want:
            check(got["version"] == want["version"] and got["created_at"] == want["created_at"],
                  f"{label} release fields of {entry['id']}", got)
    return body


body = listing("admin")
check([entry["id"] for entry in body] == newest_first, "admin sees every product, newest first", len(body))

ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute", "deploy"],
                                  organization_id="market-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    body = listing("alpha operator")
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)
check([entry["id"] for entry in body] == [p for p in newest_first if int(p[-5:]) % 2 == 0],
      "a one-project caller sees only that project's products", len(body))

print(f"Marketplace list bounds verified: {passed} checks passed.")
