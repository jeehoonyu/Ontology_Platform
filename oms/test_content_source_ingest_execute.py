"""Content-source ingest that calls an embedding model needs `execute` in the source's project.

Ingest (create with content, PATCH with content, reingest) sends a source's chunks to the
project's embedding provider with the provider's secret. Semantic search and every read path
already ask `execute` for that (model_gateway.may_embed); ingest asked only `edit`, so an editor
could have the project's model called and paid for. Now a caller without `execute` gets 403
before anything is changed or sent, and ingest that calls no model is unchanged: a project
without a provider, a deterministic (local) provider, and content with nothing to chunk.

A fake OpenAI-compatible `/v1/embeddings` server on 127.0.0.1 counts the calls.

Run from oms/:  python test_content_source_ingest_execute.py
"""
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'ingest_execute.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)

from fastapi.testclient import TestClient  # noqa: E402

from app import aip_content_sources as acs  # noqa: E402
from app import production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0
calls = []


class EmbeddingHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
        calls.append(list(body.get("input") or []))
        data = [{"object": "embedding", "index": i, "embedding": [float(len(text) % 7), 1.0]}
                for i, text in enumerate(body.get("input") or [])]
        payload = json.dumps({"object": "list", "data": data, "model": body.get("model")}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def check(condition, label):
    global passed
    assert condition, label
    passed += 1


def ok(response, label, expected=200):
    check(response.status_code == expected, f"{label}: {response.status_code} {response.text[:800]}")
    return response.json() if response.content else {}


def use(principal):
    if principal is None:
        app.dependency_overrides.pop(production_auth.current_principal, None)
    else:
        app.dependency_overrides[production_auth.current_principal] = lambda: principal


def chunks(source_id):
    with SessionLocal() as db:
        return [row.embedding for row in db.query(acs.AcsChunk).filter(acs.AcsChunk.source_id == source_id)
                .order_by(acs.AcsChunk.sequence_index)]


server = ThreadingHTTPServer(("127.0.0.1", 0), EmbeddingHandler)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ["INGEST_EMBED_TOKEN"] = "ingest-embed-secret"
os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"

ORG = "ingest-org"
PROJECTS = ("alpha", "plain", "local")
# View and edit, no execute: may write sources, not have the project's model called for them.
EDITOR = production_auth.Principal("editor", "Editor", None, ["editor"], ["view", "edit"],
                                   organization_id=ORG, project_ids=list(PROJECTS))
# View, edit and execute: may have alpha's model called.
RUNNER = production_auth.Principal("runner", "Runner", None, ["editor"], ["view", "edit", "execute"],
                                   organization_id=ORG, project_ids=list(PROJECTS))
DOC = "# Fleet\n\nOur trucks get maintenance every month.\n\n# Billing\n\nInvoices are paid within 30 days.\n"
DOC2 = "# Weather\n\nStorms delay deliveries.\n"

try:
    # --- seed, as the local administrator --------------------------------------------------------
    ok(client.post("/tenancy/organizations", json={"id": ORG, "display_name": "Ingest Org"}), "organization", 201)
    for project in PROJECTS:
        ok(client.post("/tenancy/projects", json={"id": project, "organization_id": ORG, "display_name": project}),
           f"{project} project", 201)
    ok(client.post("/models/gateway/providers", json={
        "id": "alpha_embed", "project_id": "alpha", "display_name": "Alpha embeddings",
        "provider_type": "openai_compatible", "base_url": f"http://127.0.0.1:{server.server_address[1]}/v1",
        "secret_ref": "INGEST_EMBED_TOKEN", "allowed_models": ["fake-embed"],
        "configuration": {"external_calls_enabled": True, "embedding_model": "fake-embed"}}), "alpha provider", 201)
    ok(client.post("/models/gateway/providers", json={
        "id": "local_embed", "project_id": "local", "display_name": "Local hashed", "provider_type": "deterministic",
        "configuration": {"embedding_model": "hashed-bag"}}), "local deterministic provider", 201)
    # A source made with execute, for the editor to try to update and reingest.
    use(RUNNER)
    ok(client.post("/aip/assist/sources", json={"id": "alpha_doc", "display_name": "Alpha doc", "content": DOC,
                                                "project_id": "alpha"}), "a runner creates alpha's source")
    check(len(calls) == 1 and all(isinstance(e, dict) and "|fake-embed|" in e["key"] for e in chunks("alpha_doc")),
          f"with execute, ingest embeds through the model: {calls}")
    before_chunks = chunks("alpha_doc")
    with SessionLocal() as db:
        before_logs = db.query(acs.AcsIngestLog).filter(acs.AcsIngestLog.source_id == "alpha_doc").count()

    # --- an editor without execute: 403 before anything is sent or changed --------------------
    use(EDITOR)
    sent = len(calls)
    ok(client.post("/aip/assist/sources", json={"id": "editor_doc", "display_name": "Editor doc", "content": DOC,
                                                "project_id": "alpha"}), "an editor creates a source in alpha", 403)
    with SessionLocal() as db:
        check(db.get(acs.AcsSource, "editor_doc") is None, "the refused create leaves no source behind")
    denied = ok(client.patch("/aip/assist/sources/alpha_doc", json={"content": DOC2}), "an editor rewrites the content", 403)
    check("execute" in json.dumps(denied), f"the refusal names execute: {denied}")
    ok(client.post("/aip/assist/sources/alpha_doc/reingest"), "an editor reingests", 403)
    ok(client.post("/aip/assist/sources/alpha_doc/reingest", json={"content": DOC2}), "an editor reingests new content", 403)
    check(len(calls) == sent, "nothing was sent to the model for the editor")
    with SessionLocal() as db:
        src = db.get(acs.AcsSource, "alpha_doc")
        logs = db.query(acs.AcsIngestLog).filter(acs.AcsIngestLog.source_id == "alpha_doc").count()
    check(src.raw_content == DOC and chunks("alpha_doc") == before_chunks and logs == before_logs,
          "the source, its chunks and its ingest log are as they were")
    # What calls no model stays open to edit.
    renamed = ok(client.patch("/aip/assist/sources/alpha_doc", json={"display_name": "Alpha handbook"}),
                 "an editor renames the source (no content, no model)")
    check(renamed["display_name"] == "Alpha handbook", "renamed")
    empty = ok(client.post("/aip/assist/sources", json={"id": "alpha_empty", "display_name": "Empty", "content": "",
                                                        "project_id": "alpha"}), "an editor registers an empty source")
    check(empty["ingestion_status"] == "FAILED" and len(calls) == sent, "nothing to chunk: no model, no 403, as before")
    ok(client.post("/aip/assist/sources", json={"id": "plain_doc", "display_name": "Plain", "content": DOC,
                                                "project_id": "plain"}), "an editor ingests where there is no provider")
    check(all(isinstance(e, list) and len(e) == acs.EMBED_DIM for e in chunks("plain_doc")),
          "without a provider the chunks hold the hashed bag")
    ok(client.post("/aip/assist/sources/plain_doc/reingest", json={"content": DOC2}), "an editor reingests there")
    ok(client.post("/aip/assist/sources", json={"id": "local_doc", "display_name": "Local", "content": DOC,
                                                "project_id": "local"}), "an editor ingests with a deterministic provider")
    check(all(isinstance(e, dict) and "|hashed-bag|" in e["key"] for e in chunks("local_doc")),
          f"a local provider embeds for an editor: {chunks('local_doc')}")
    check(len(calls) == sent, "none of those called the model")

    # --- the runner, with execute, may rewrite and reingest through the model ------------------
    use(RUNNER)
    ok(client.patch("/aip/assist/sources/alpha_doc", json={"content": DOC2}), "a runner rewrites the content")
    check(len(calls) == sent + 1 and calls[-1] == ["Storms delay deliveries."], f"the new content was embedded: {calls[-1:]}")
    done = ok(client.post("/aip/assist/sources/alpha_doc/reingest"), "a runner reingests")
    check(done["status"] == "INGESTED" and done["embedding"] == "model" and len(calls) == sent + 2,
          f"reingest through the model: {done}")
finally:
    use(None)
    server.shutdown()

print(f"test_content_source_ingest_execute: {passed} assertions passed")
