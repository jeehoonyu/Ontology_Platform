"""A second connection source with an id that is taken answers 409, not 500 (F3 of
docs/PLAN_EVALS_ROUND_2026-12-28.md), and the first source is left as it was."""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'dup.db')}"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
checks = 0


def check(condition, label):
    global checks
    assert condition, label
    checks += 1


first = client.post("/connections/sources", json={"id": "src", "display_name": "First", "source_type": "jdbc"})
check(first.status_code == 200, f"first source is created: {first.status_code} {first.text[:200]}")
again = client.post("/connections/sources", json={"id": "src", "display_name": "Second", "source_type": "rest"})
check(again.status_code == 409, f"a taken id answers 409: {again.status_code} {again.text[:200]}")
check("already exists" in again.json().get("detail", ""), "the 409 says why")
listed = client.get("/connections/sources").json()
same = [row for row in listed if row["id"] == "src"]
check(len(same) == 1 and same[0]["display_name"] == "First", "the first source is unchanged")
fresh = client.post("/connections/sources", json={"display_name": "No id", "source_type": "jdbc"})
check(fresh.status_code == 200 and fresh.json()["id"] != "src", "a source without an id still gets a new one")
print(f"connection source duplicate: {checks} checks passed")
