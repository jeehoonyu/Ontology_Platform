"""Semantic search through gateway embeddings (A7 of PLAN_AIP_ROUND_2026-12-25).

A fake OpenAI-compatible `/v1/embeddings` server on 127.0.0.1 answers deterministic vectors
whose axes are keyword families (vehicles, billing, weather, repair), so "automobile" lands
near "truck" though the two share no letters a substring search could match.

Checked: semantic `GET /search` finds a synonym the substring search misses; content-source
retrieval ranks by the model's cosine and embeds again when the model changes; a provider
without `external_calls_enabled` is never called; a caller never sees another project's rows
and a masked property never reaches the provider; the secret is never returned; batch,
input-length and texts-per-call caps hold; a project without a provider behaves as before.
"""

import json
import os
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'semantic_search.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)

from fastapi.testclient import TestClient  # noqa: E402

from app import aip_content_sources as acs  # noqa: E402
from app import model_gateway, production_auth  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0

AXES = (
    {"car", "cars", "automobile", "automobiles", "vehicle", "vehicles", "truck", "trucks", "sedan", "fleet"},
    {"invoice", "invoices", "bill", "billing", "payment", "payments", "paid"},
    {"rain", "storm", "weather", "forecast"},
    {"repair", "repairs", "maintenance", "service", "fix"},
)
calls = []


def vector(text):
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [float(sum(word in axis for word in words)) for axis in AXES] + [0.1]


class EmbeddingHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
        calls.append({"path": self.path, "authorization": self.headers.get("Authorization"),
                      "model": body.get("model"), "input": list(body.get("input") or [])})
        inputs = body.get("input") or []
        if body.get("model") == "short-embed":
            inputs = inputs[:-1]
        data = [{"object": "embedding", "index": i, "embedding": vector(text)} for i, text in enumerate(inputs)]
        payload = json.dumps({"object": "list", "data": list(reversed(data)), "model": body.get("model")}).encode("utf-8")
        self.send_response(200 if self.path == "/v1/embeddings" else 404)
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


server = ThreadingHTTPServer(("127.0.0.1", 0), EmbeddingHandler)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_address[1]}/v1"
TOKEN = "embed-secret-value-91c2"
os.environ["EMBED_TEST_TOKEN"] = TOKEN
os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"

ALPHA_VIEWER = production_auth.Principal("alpha-viewer", "Alpha viewer", None, ["viewer"], ["view"],
                                         organization_id="sem-org", project_ids=["alpha"])
# View and edit, no execute: may read and write sources, not have the model called for them.
ALPHA_EDITOR = production_auth.Principal("alpha-editor", "Alpha editor", None, ["editor"], ["view", "edit"],
                                         organization_id="sem-org", project_ids=["alpha"])
# View, edit and execute, not cleared for sensitive values: may have alpha's model called for them.
ALPHA_RUNNER = production_auth.Principal("alpha-runner", "Alpha runner", None, ["editor"], ["view", "edit", "execute"],
                                         organization_id="sem-org", project_ids=["alpha"])
BETA_ADMIN = production_auth.Principal("beta-admin", "Beta", None, ["administrator"], ["*"],
                                       organization_id="sem-org", project_ids=["beta"])
responses = []  # every body the API answered, to look for the secret in

try:
    # --- seed, as the local administrator ------------------------------------------------
    ok(client.post("/tenancy/organizations", json={"id": "sem-org", "display_name": "Semantic Org"}), "organization", 201)
    for project in ("alpha", "beta", "gamma", "delta"):
        ok(client.post("/tenancy/projects", json={"id": project, "organization_id": "sem-org", "display_name": project}),
           f"{project} project", 201)
    for project, type_id, name, description in (
        ("alpha", "vehicle", "Vehicle", "Cars and trucks of the fleet"),
        ("alpha", "invoice", "Invoice", "Billing documents and payments"),
        ("beta", "beta_vehicle", "Beta vehicle", "Trucks of beta"),
        ("delta", "delta_vehicle", "Delta vehicle", "Trucks of delta"),
    ):
        ok(client.post("/object-types", json={"id": type_id, "project_id": project, "display_name": name,
                                              "description": description, "properties": {"name": {"type": "string"}}}),
           f"create {type_id}")
    ok(client.post("/object-types", json={
        "id": "driver", "project_id": "alpha", "display_name": "Driver", "description": "People who drive",
        "properties": {"name": {"type": "string"}, "license_note": {"type": "string", "sensitive": True}}}),
       "create driver with a sensitive property")
    for project, type_id, object_id, props in (
        ("alpha", "vehicle", "truck7", {"name": "Delivery truck 7"}),
        ("alpha", "invoice", "inv42", {"name": "Invoice 42", "note": "x" * 1000}),
        ("alpha", "driver", "drv1", {"name": "Dana", "license_note": "SECRET-LICENSE-ZX81 truck"}),
        ("beta", "beta_vehicle", "btruck", {"name": "Beta truck"}),
    ):
        ok(client.post("/objects", json={"id": object_id, "project_id": project, "object_type_id": type_id,
                                         "properties": props}), f"create {object_id}")

    # Before any provider: substring search misses the synonym, and semantic mode has nothing to rank with.
    substring = ok(client.get("/search", params={"q": "automobile"}), "substring search")
    check(substring["count"] == 0, f"substring search for a synonym finds nothing: {substring['results']}")
    ok(client.get("/search", params={"q": "automobile", "mode": "semantic", "project_id": "alpha"}),
       "semantic search without a provider", 409)
    ok(client.get("/search", params={"q": "automobile", "mode": "semantic"}), "semantic search without a project", 422)
    ok(client.get("/search", params={"q": "automobile", "mode": "fuzzy"}), "an unknown mode", 422)

    # --- content sources without a provider: exactly today's hashed scoring ---------------
    doc = "# Fleet\n\nOur trucks get maintenance every month.\n\n# Billing\n\nInvoices are paid within 30 days.\n"
    ok(client.post("/aip/assist/sources", json={"id": "gamma_doc", "display_name": "Gamma doc", "content": doc,
                                                "project_id": "gamma"}), "gamma source")
    got = ok(client.post("/aip/assist/sources/gamma_doc/retrieve", json={"query": "automobile repair", "k": 2}),
             "gamma retrieve")
    expected = sorted(((acs._hybrid_score("automobile repair", text, acs._embed(text)), i, text) for i, text in enumerate(
        ["Our trucks get maintenance every month.", "Invoices are paid within 30 days."])), key=lambda r: (-r[0], r[1]))
    check([(r["score"], r["text"]) for r in got["results"]] == [(score, text) for score, _, text in expected],
          f"without a provider retrieval scores as before: {got['results']}")
    with SessionLocal() as db:
        stored = [row.embedding for row in db.query(acs.AcsChunk).filter(acs.AcsChunk.source_id == "gamma_doc")]
    check(all(isinstance(e, list) and len(e) == acs.EMBED_DIM for e in stored), "without a provider chunks hold the hashed bag")
    check(calls == [], "nothing was sent anywhere without a provider")

    # --- providers ------------------------------------------------------------------------
    provider = ok(client.post("/models/gateway/providers", json={
        "id": "alpha_embed", "project_id": "alpha", "display_name": "Alpha embeddings", "provider_type": "openai_compatible",
        "base_url": BASE, "secret_ref": "EMBED_TEST_TOKEN", "allowed_models": ["fake-embed", "fake-embed-2", "short-embed"],
        "configuration": {"external_calls_enabled": True, "embedding_model": "fake-embed",
                          "embedding_batch_size": 4, "embedding_max_input_chars": 300}}), "alpha provider", 201)
    responses.append(provider)
    responses.append(ok(client.post("/models/gateway/providers", json={
        "id": "beta_embed", "project_id": "beta", "display_name": "Beta embeddings (calls off)",
        "provider_type": "openai_compatible", "base_url": BASE, "secret_ref": "EMBED_TEST_TOKEN",
        "configuration": {"embedding_model": "fake-embed"}}), "beta provider, external calls not enabled", 201))
    responses.append(ok(client.post("/models/gateway/providers", json={
        "id": "delta_embed", "project_id": "delta", "display_name": "Delta hashed", "provider_type": "deterministic",
        "configuration": {"embedding_model": "hashed-bag"}}), "delta deterministic provider", 201))

    # --- semantic global search finds the synonym --------------------------------------------
    body = ok(client.get("/search", params={"q": "automobile", "mode": "semantic", "project_id": "alpha"}),
              "alpha semantic search")
    responses.append(body)
    top = [(row["kind"], row["id"]) for row in body["results"][:2]]
    check(set(top) == {("object_type", "vehicle"), ("object", "truck7")},
          f"semantic search ranks the vehicle type and the truck first: {body['results'][:4]}")
    check(body["mode"] == "semantic" and body["model"] == "fake-embed" and body["counts"]["object"] == 3,
          f"semantic answer names its mode, model and counts: {body['counts']}")
    check(all(row["project_id"] == "alpha" for row in body["results"]), "only alpha's rows come back")
    check(all(call["authorization"] == f"Bearer {TOKEN}" and call["path"] == "/v1/embeddings" for call in calls),
          "every call carries the bearer token to /v1/embeddings")
    check(all(len(call["input"]) <= 4 for call in calls), f"batches hold at most 4 texts: {[len(c['input']) for c in calls]}")
    check(all(len(text) <= 300 for call in calls for text in call["input"]), "every input is cut to 300 characters")
    sent = json.dumps([call["input"] for call in calls])
    check("SECRET-LICENSE-ZX81" not in sent, "a masked property is never sent to the provider")
    check("Beta truck" not in sent and "beta_vehicle" not in sent, "another project's rows are never embedded")
    before = len(calls)
    again = ok(client.get("/search", params={"q": "automobile", "mode": "semantic", "project_id": "alpha"}), "repeat search")
    check(len(calls) == before + 1 and again["results"] == body["results"],
          "a repeated search embeds only the query; candidate vectors are reused")
    kinds = ok(client.get("/search", params={"q": "payments", "mode": "semantic", "project_id": "alpha", "kind": "object"}),
               "semantic search for one kind")
    check(kinds["results"][0]["id"] == "inv42" and set(kinds["counts"]) == {"object"},
          f"kind narrows semantic search: {kinds['results'][:2]}")
    ok(client.get("/search", params={"q": "x", "mode": "semantic", "project_id": "alpha", "kind": "dataset"}),
       "a kind semantic search does not answer", 422)

    # --- project isolation --------------------------------------------------------------------
    use(BETA_ADMIN)
    ok(client.get("/search", params={"q": "automobile", "mode": "semantic", "project_id": "alpha"}),
       "beta asks alpha's semantic search", 403)
    # Review finding 5: a view-only caller cannot have the provider called with its secret.
    use(ALPHA_VIEWER)
    before_viewer = len(calls)
    with SessionLocal() as db:
        runs_before = db.query(model_gateway.ModelGatewayRun).count()
    ok(client.get("/search", params={"q": "zeppelin", "mode": "semantic", "project_id": "alpha"}),
       "a view-only caller's semantic search", 403)
    check(len(calls) == before_viewer, "the view-only caller sent nothing to the provider")
    use(ALPHA_RUNNER)
    viewer = ok(client.get("/search", params={"q": "truck", "mode": "semantic", "project_id": "alpha"}), "alpha runner")
    with SessionLocal() as db:
        runs = (db.query(model_gateway.ModelGatewayRun).filter(model_gateway.ModelGatewayRun.created_by == "alpha-runner")
                .all())
        check(len(runs) >= 1 and all(r.input_summary.get("kind") == "embedding" and r.status == "SUCCEEDED"
                                     and r.provider_id == "alpha_embed" for r in runs)
              and db.query(model_gateway.ModelGatewayRun).count() == runs_before + len(runs),
              f"each embedding call on the caller's behalf is recorded as a run: {[r.input_summary for r in runs]}")
        check(TOKEN not in json.dumps([[r.input_summary, r.output, r.trace] for r in runs]), "runs name no secret")
    check(all(row["project_id"] == "alpha" for row in viewer["results"]) and viewer["results"][0]["id"] in {"truck7", "vehicle"},
          f"a viewer ranks alpha's rows: {viewer['results'][:3]}")
    drv = [row for row in viewer["results"] if row["id"] == "drv1"]
    check(drv and drv[0]["score"] < viewer["results"][0]["score"], "the masked word 'truck' does not lift the driver")
    check("SECRET-LICENSE-ZX81" not in json.dumps(viewer), "the viewer's answer carries no masked value")
    check("SECRET-LICENSE-ZX81" not in json.dumps([call["input"] for call in calls]), "still nothing masked sent")
    ok(client.get("/search", params={"q": "truck", "mode": "semantic", "project_id": "beta"}), "alpha viewer asks beta", 403)
    use(None)

    # --- a provider without external_calls_enabled is never called ------------------------------
    before = len(calls)
    ok(client.get("/search", params={"q": "truck", "mode": "semantic", "project_id": "beta"}),
       "beta semantic search with calls disabled", 503)
    ok(client.post("/aip/assist/sources", json={"id": "beta_doc", "display_name": "Beta doc", "content": doc,
                                                "project_id": "beta"}), "beta source")
    beta_got = ok(client.post("/aip/assist/sources/beta_doc/retrieve", json={"query": "automobile repair", "k": 2}),
                  "beta retrieve")
    check([(r["score"], r["text"]) for r in beta_got["results"]] == [(s, t) for s, _, t in expected],
          "a source whose provider cannot embed ranks as it always did")
    check(len(calls) == before, "the disabled provider was never called")
    logs = ok(client.get("/aip/assist/sources/ingest-logs", params={"source_id": "beta_doc"}), "beta ingest log")
    responses.append(logs)
    check("hashed embeddings kept" in (logs["logs"][-1]["error_detail"] or ""), f"the ingest log says why: {logs['logs']}")

    # --- the deterministic provider embeds with the hashed bag -----------------------------------
    delta = ok(client.get("/search", params={"q": "delta trucks", "mode": "semantic", "project_id": "delta"}),
               "delta semantic search")
    check(delta["results"][0]["id"] == "delta_vehicle" and len(calls) == before,
          f"the deterministic provider answers locally: {delta['results'][:2]}")

    # --- content sources rank by the model, and embed again when the model changes ----------------
    created = ok(client.post("/aip/assist/sources", json={"id": "alpha_doc", "display_name": "Alpha doc", "content": doc,
                                                          "project_id": "alpha"}), "alpha source")
    responses.append(created)
    with SessionLocal() as db:
        stored = [row.embedding for row in db.query(acs.AcsChunk).filter(acs.AcsChunk.source_id == "alpha_doc")]
    check(all(isinstance(e, dict) and e["key"].startswith("alpha_embed|") and "|fake-embed|" in e["key"] for e in stored),
          f"alpha chunks hold the model's vectors: {stored}")
    got = ok(client.post("/aip/assist/sources/alpha_doc/retrieve", json={"query": "automobile repair", "k": 2}),
             "alpha retrieve")
    check(got["results"][0]["text"].startswith("Our trucks") and got["results"][0]["score"] > 0.9,
          f"retrieval ranks the synonym first by cosine: {got['results']}")
    suggested = ok(client.get("/aip/assist/sources/suggest", params={"prompt": "automobile repair"}), "suggest")
    alpha_suggestion = [s for s in suggested["suggestions"] if s["source_id"] == "alpha_doc"][0]
    check(alpha_suggestion["best_heading_path"] == "Fleet" and alpha_suggestion["best_score"] == got["results"][0]["score"],
          f"suggest agrees with retrieve: {alpha_suggestion}")
    with SessionLocal() as db:
        row = db.get(model_gateway.ModelGatewayProvider, "alpha_embed")
        row.configuration = {**row.configuration, "embedding_model": "fake-embed-2"}
        db.commit()
    answered = ok(client.post("/aip/assist/query-with-sources", json={"prompt": "automobile repair", "k": 1}), "query-with-sources")
    check(answered["citations"][0]["source_id"] in {"alpha_doc", "gamma_doc", "beta_doc"}, "query-with-sources answers")
    with SessionLocal() as db:
        stored = [row.embedding for row in db.query(acs.AcsChunk).filter(acs.AcsChunk.source_id == "alpha_doc")]
    check(all("|fake-embed-2|" in e["key"] for e in stored), "a model change embeds the chunks again")
    check(any(call["model"] == "fake-embed-2" for call in calls), "the new model was asked")

    # Review finding 5: content-source reads by a caller without execute use the hashed-bag
    # scoring, as if the project had no provider; nothing is sent, nothing re-embedded for them.
    with SessionLocal() as db:
        row = db.get(model_gateway.ModelGatewayProvider, "alpha_embed")
        row.configuration = {**row.configuration, "embedding_model": "fake-embed-3"}
        row.allowed_models = [*row.allowed_models, "fake-embed-3"]
        db.commit()
    use(ALPHA_EDITOR)
    before = len(calls)
    ok(client.get("/aip/assist/sources/suggest", params={"prompt": "automobile repair"}), "a suggest without execute")
    plain = ok(client.post("/aip/assist/sources/alpha_doc/retrieve", json={"query": "automobile repair", "k": 2}),
               "a view-only retrieve")
    ok(client.post("/aip/assist/query-with-sources", json={"prompt": "automobile repair", "k": 1}), "view-only query")
    check(len(calls) == before, "content-source reads without execute call no provider")
    with SessionLocal() as db:
        stored = [row.embedding for row in db.query(acs.AcsChunk).filter(acs.AcsChunk.source_id == "alpha_doc")]
    check(all("|fake-embed-2|" in e["key"] for e in stored), "and re-embed nothing")
    check(all(r["score"] < 0.9 for r in plain["results"]), f"scored without the model: {plain['results']}")
    use(ALPHA_RUNNER)
    ran = ok(client.post("/aip/assist/sources/alpha_doc/retrieve", json={"query": "automobile repair", "k": 2}),
             "a retrieve by a caller with execute")
    with SessionLocal() as db:
        stored = [row.embedding for row in db.query(acs.AcsChunk).filter(acs.AcsChunk.source_id == "alpha_doc")]
        purposes = {r.input_summary.get("purpose") for r in db.query(model_gateway.ModelGatewayRun)
                    .filter(model_gateway.ModelGatewayRun.created_by == "alpha-runner").all()}
    check(all("|fake-embed-3|" in e["key"] for e in stored) and ran["results"][0]["score"] > 0.9,
          "a caller with execute embeds again, persisted in its own transaction")
    check({"content_source_query", "content_source_reembed"} <= purposes, f"both calls are recorded: {purposes}")
    use(None)

    # Review finding 8: the vector cache keeps 4-byte floats and a byte budget.
    from app import semantic_search  # noqa: E402
    saved = (semantic_search._CACHE_BYTES_MAX, semantic_search._CACHE_MAX)
    semantic_search._vector_cache.clear()
    semantic_search._cache_bytes = 0
    semantic_search._CACHE_BYTES_MAX, semantic_search._CACHE_MAX = 4 * 1000 * 3, 100
    try:
        for i in range(10):
            semantic_search._cache_put(("k", str(i)), [0.5] * 1000)
        check(len(semantic_search._vector_cache) == 3 and semantic_search._cache_bytes == 12000,
              f"the byte budget evicts the oldest: {len(semantic_search._vector_cache)}, {semantic_search._cache_bytes}")
        check(set(semantic_search._vector_cache) == {("k", "7"), ("k", "8"), ("k", "9")}, "least recent out first")
        check(semantic_search._vector_cache[("k", "9")].itemsize == 4, "vectors are stored as 4-byte floats")
        semantic_search._cache_put(("k", "huge"), [0.5] * 5000)
        check(("k", "huge") not in semantic_search._vector_cache, "a vector larger than the budget is not cached")

        # F1 (PLAN_EVALS_ROUND_2026-12-28): the cache is shared by the request threads, so a read
        # (get, then move_to_end) and a write (pop, insert, evict, count bytes) each hold one lock.
        import threading  # noqa: E402
        lock = getattr(semantic_search, "_cache_lock", None)
        check(lock is not None, "the vector cache has a lock")
        done = []
        with lock:
            writer = threading.Thread(target=lambda: done.append(semantic_search._cache_put(("k", "w"), [0.1] * 10)))
            reader = threading.Thread(target=lambda: done.append(semantic_search._cache_get(("k", "9"))))
            writer.start()
            reader.start()
            writer.join(0.3)
            reader.join(0.3)
            check(not done, "a write and a read wait while the cache is held")
        writer.join(5)
        reader.join(5)
        check(len(done) == 2 and ("k", "w") in semantic_search._vector_cache, "both finish once it is let go")
        semantic_search._CACHE_BYTES_MAX, semantic_search._CACHE_MAX = 64 * 1024 * 1024, 8
        semantic_search._vector_cache.clear()
        semantic_search._cache_bytes = 0
        failures = []

        def churn(worker):
            try:
                for i in range(400):
                    semantic_search._cache_put(("c", f"{worker}-{i % 12}"), [float(i)] * 4)
                    semantic_search._cache_get(("c", f"{(worker + 1) % 6}-{i % 12}"))
            except Exception as exc:  # noqa: BLE001 - any error is the finding
                failures.append(repr(exc))
        workers = [threading.Thread(target=churn, args=(n,)) for n in range(6)]
        for thread in workers:
            thread.start()
        for thread in workers:
            thread.join(30)
        counted = sum(vector.itemsize * len(vector) for vector in semantic_search._vector_cache.values())
        check(not failures and semantic_search._cache_bytes == counted and len(semantic_search._vector_cache) <= 8,
              f"six threads reading and writing keep the cache whole: {failures[:2]}, {semantic_search._cache_bytes} vs {counted}")
    finally:
        semantic_search._CACHE_BYTES_MAX, semantic_search._CACHE_MAX = saved
        semantic_search._vector_cache.clear()
        semantic_search._cache_bytes = 0

    # F1 (PLAN_EVALS_ROUND_2026-12-28): an embedding run's request_hash is not a digest of what was
    # embedded, so a reader of the project's runs cannot confirm a guessed query by hashing it.
    import hashlib  # noqa: E402
    import json as _json  # noqa: E402
    guess = ["Ana Secret earns 123456"]
    with SessionLocal() as db:
        row = db.get(model_gateway.ModelGatewayProvider, "alpha_embed")
        for _ in range(2):
            model_gateway._record_embedding_run(db, None, row, "fake-embed", guess, "probe", "SUCCEEDED", None)
        probes = [r.request_hash for r in db.query(model_gateway.ModelGatewayRun)
                  .filter(model_gateway.ModelGatewayRun.input_summary.isnot(None)).all()
                  if (r.input_summary or {}).get("purpose") == "probe"]
    oracle = hashlib.sha256(_json.dumps([row.id, "fake-embed", guess], default=str).encode("utf-8")).hexdigest()
    check(len(probes) == 2 and oracle not in probes and probes[0] != probes[1],
          f"two runs over the same text hash differently, and neither is the text's digest: {probes}")

    # --- caps and refusals at the gateway ---------------------------------------------------------
    with SessionLocal() as db:
        row = db.get(model_gateway.ModelGatewayProvider, "alpha_embed")
        before = len(calls)
        for texts, model, label in (([str(i) for i in range(model_gateway.EMBED_TEXTS_MAX + 1)], "fake-embed", "too many texts"),
                                    (["a"], "not-allowed", "a model outside the allowlist"),
                                    (["a", "b"], "short-embed", "an answer with a vector missing")):
            try:
                model_gateway.embed(row, model, texts)
                check(False, f"{label} was accepted")
            except model_gateway.EmbeddingUnavailable as exc:
                check(TOKEN not in str(exc), f"{label} refused without naming the secret")
        check(len(calls) == before + 1, "only the short answer reached the server; caps refuse before calling")
        os.environ.pop("EMBED_TEST_TOKEN")
        try:
            model_gateway.embed(row, "fake-embed", ["a"])
            check(False, "an unset secret was accepted")
        except model_gateway.EmbeddingUnavailable as exc:
            check("EMBED_TEST_TOKEN" not in str(exc), "the refusal names no secret variable")
        os.environ["EMBED_TEST_TOKEN"] = TOKEN
        os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "false"
        try:
            model_gateway.embed(row, "fake-embed", ["a"])
            check(False, "a loopback endpoint was called with the private-network guard on")
        except model_gateway.EmbeddingUnavailable:
            check(len(calls) == before + 1, "the private-network guard holds for embeddings")
        os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"

    responses.append(ok(client.get("/models/gateway/providers", params={"project_id": "alpha"}), "list providers"))
    check(TOKEN not in json.dumps(responses), "the secret value is never returned")
    check(all("x" * 301 not in text for call in calls for text in call["input"]), "the long note was cut before sending")
finally:
    app.dependency_overrides.clear()
    server.shutdown()
    os.environ.pop("MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS", None)
    os.environ.pop("EMBED_TEST_TOKEN", None)

print(f"Semantic search through gateway embeddings: {passed} assertions passed.")
