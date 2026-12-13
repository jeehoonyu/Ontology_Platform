import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'content_source_suggest_bounds.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from app import models, production_auth  # noqa: E402
from app import aip_content_sources as acs  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
SOURCES = 600
CHUNKS_EACH = 5
CEILING = 50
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
client.post("/tenancy/organizations", json={"id": "acs-org", "display_name": "ACS Org"})
for project_id in ok_projects:
    client.post("/tenancy/projects", json={"id": project_id, "organization_id": "acs-org", "display_name": project_id})

"""Source suggestions read visibility and chunks in batches, not a visibility query and every chunk per source.

SOURCES ingested sources in alpha and beta hold CHUNKS_EACH chunks each. Visibility mixes always,
by-resource rules that match the scope and rules that do not, and sources with no rule. Each answer
is compared with the per-source helpers the endpoint used before, `_is_in_scope` and `_retrieve`.
"""

NOW = 1_700_000_000
WORDS = ("pump", "valve", "pressure", "flow", "maintenance", "alarm", "sensor", "shift", "report", "safety")
client.get("/aip/assist/sources")
sources, visibility, chunks = [], [], []
for index in range(SOURCES):
    source_id = f"src_{index:05d}"
    sources.append({"id": source_id, "display_name": f"Source {index}", "description": None, "source_type": "markdown_docs",
                    "owner": None, "ingestion_status": "INGESTED" if index % 11 else "PENDING", "raw_content": "x" * 2000,
                    "last_ingested_at": NOW, "project_id": ok_projects[index % 2], "created_at": NOW + index,
                    "updated_at": NOW})
    rule = index % 4
    if rule == 1:
        visibility.append({"id": f"vis_{index}", "source_id": source_id, "scope_type": "always", "resource_ids": [],
                           "updated_at": NOW})
    elif rule == 2:
        visibility.append({"id": f"vis_{index}", "source_id": source_id, "scope_type": "by_resource",
                           "resource_ids": ["res_a", "res_b"], "updated_at": NOW})
    elif rule == 3:
        visibility.append({"id": f"vis_{index}", "source_id": source_id, "scope_type": "by_resource",
                           "resource_ids": ["res_z"], "updated_at": NOW})
    for k in range(CHUNKS_EACH if index % 13 else 0):
        text = " ".join(WORDS[(index * 3 + k * 7 + j) % len(WORDS)] for j in range(4 + k))
        chunks.append({"id": f"ch_{index:05d}_{k}", "source_id": source_id, "heading_path": f"# S{index} / {k}",
                       "section_title": f"Part {k}", "text": text, "sequence_index": k,
                       "embedding": acs._embed(text), "created_at": NOW})

with engine.begin() as conn:
    conn.execute(acs.AcsSource.__table__.insert(), sources)
    conn.execute(acs.AcsVisibility.__table__.insert(), visibility)
    conn.execute(acs.AcsChunk.__table__.insert(), chunks)


def reference(prompt, scope_context, projects):
    """The answer as the per-source helpers give it."""
    results = []
    with SessionLocal() as db:
        for src in (db.query(acs.AcsSource).filter(acs.AcsSource.ingestion_status == "INGESTED",
                                                   acs.AcsSource.project_id.in_(projects)).all()):
            if not acs._is_in_scope(db, src.id, scope_context):
                continue
            top = acs._retrieve(db, src.id, prompt, k=1)
            results.append({"source_id": src.id, "display_name": src.display_name,
                            "best_score": top[0]["score"] if top else 0.0,
                            "best_heading_path": top[0]["heading_path"] if top else None})
    results.sort(key=lambda r: (-r["best_score"], r["source_id"]))
    return results


def suggest(label, prompt, scope_context, projects):
    params = {"prompt": prompt, **({"scope_context": scope_context} if scope_context else {})}
    with IdentityMapWatch() as watch, StatementCount() as statements:
        response = client.get("/aip/assist/sources/suggest", params=params)
    check(response.status_code == 200, f"{label} responds", response.text)
    body = response.json()
    print(f"{label}: {len(body['suggestions'])} suggestions, {statements.count} statements, identity-map peak {watch.peak}")
    check(body["suggestions"] == reference(prompt, scope_context, projects), f"{label} matches the per-source answer",
          body["suggestions"][:3])
    check(statements.count <= STATEMENT_CEILING, f"{label} statements stay under {STATEMENT_CEILING}", statements.count)
    check(watch.peak <= CEILING, f"{label} identity map stays under {CEILING}", watch.peak)
    return body


body = suggest("admin, no scope", "pump pressure alarm", None, ok_projects)
check(not any(s["source_id"] in {f"src_{i:05d}" for i in range(SOURCES) if i % 4 in (2, 3)} for s in body["suggestions"]),
      "without a scope, by-resource sources stay hidden")
body = suggest("admin, matching scope", "valve maintenance", "res_a", ok_projects)
check(any(s["source_id"] == "src_00002" for s in body["suggestions"]), "a matching scope shows its by-resource sources")
suggest("admin, other scope", "safety report shift", "res_q", ok_projects)

ALPHA = production_auth.Principal("alpha-operator", "Alpha operator", None, ["operator"], ["view", "edit", "execute"],
                                  organization_id="acs-org", project_ids=["alpha"])
app.dependency_overrides[production_auth.current_principal] = lambda: ALPHA
try:
    suggest("alpha operator", "sensor flow", "res_b", ("alpha",))
finally:
    app.dependency_overrides.pop(production_auth.current_principal, None)

print(f"Content source suggestion bounds verified: {passed} checks passed.")
