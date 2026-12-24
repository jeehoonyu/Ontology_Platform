"""Real models in ModelOps (plan A4; GOAL_REPAIR R9).

Training on a dataset fits a linear or logistic regression in plain Python and measures it on a
seeded held-out split; a submission may instead bring its own HTTP model endpoint. Deployments,
monitors and server-side evaluation predict with the submission's own model, so two models on
one dataset score differently and a release gate passes or fails on that.

  python test_model_fitting.py
"""
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'model_fitting.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"
os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS", None)

from fastapi.testclient import TestClient  # noqa: E402
from app import model_adapters  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
passed = 0


def ok(response, label, expect=200):
    global passed
    assert response.status_code == expect, f"{label}: expected {expect}, got {response.status_code} {response.text[:800]}"
    passed += 1
    return response.json() if response.content else {}


def check(condition, label):
    global passed
    assert condition, f"CHECK FAILED: {label}"
    passed += 1


def noise(i):
    return ((i * 37) % 11 - 5) / 20.0  # deterministic, within +-0.25


# ---------------------------------------------------------------------------
# 1. The fitting itself
# ---------------------------------------------------------------------------

rows = [{"a": i % 9, "b": (i * 7) % 13, "y": 3.0 + 2.0 * (i % 9) - 1.5 * ((i * 7) % 13)} for i in range(40)]
linear = model_adapters.fit(rows, features=["a", "b"], target="y", problem_type="regression")
coef = linear["coefficients"]
check(abs(coef["a"] - 2.0) < 1e-4 and abs(coef["b"] + 1.5) < 1e-4 and abs(linear["intercept"] - 3.0) < 1e-3,
      f"linear fit recovers y = 3 + 2a - 1.5b: {coef}, {linear['intercept']}")
check(abs(model_adapters.LocalFitAdapter(linear).predict([{"a": 10, "b": 2}]).predictions[0] - 20.0) < 1e-3,
      "a fitted linear model predicts outside its training rows")

categorical = [{"x": i % 5, "line": "AB"[i % 2], "y": 1.0 + i % 5 + (4.0 if i % 2 else 0.0)} for i in range(30)]
fitted = model_adapters.fit(categorical, features=["x", "line"], target="y", problem_type="regression")
predicted = model_adapters.LocalFitAdapter(fitted).predict([{"x": 2, "line": "B"}, {"x": 2, "line": "A"}]).predictions
check(abs(predicted[0] - 7.0) < 1e-3 and abs(predicted[1] - 3.0) < 1e-3, f"a text feature is one-hot encoded: {predicted}")
check(fitted["encoder"]["fields"][1]["categories"] == ["A", "B"], "the categories seen in training are stored")

separable = [{"x": v, "t": 1 if v > 0 else 0} for v in [-5, -4, -3, -2, -1, -0.5, 0.5, 1, 2, 3, 4, 5]]
logistic = model_adapters.fit(separable, features=["x"], target="t", problem_type="classification")
result = model_adapters.LocalFitAdapter(logistic).predict(separable)
check(result.predictions == [r["t"] for r in separable], f"logistic fit separates a separable set: {result.predictions}")
check(result.scores is not None and result.scores == sorted(result.scores), "positive-class scores rise with x")
check(logistic["training"]["converged"] is True, "Newton steps converge with the L2 term")

three = [{"x": v, "c": "low" if v < 3 else ("mid" if v < 6 else "high")} for v in range(9) for _ in range(2)]
multi = model_adapters.fit(three, features=["x"], target="c", problem_type="classification")
multi_predictions = model_adapters.LocalFitAdapter(multi).predict(three).predictions
accuracy = sum(p == r["c"] for p, r in zip(multi_predictions, three)) / len(three)
check(len(multi["models"]) == 3 and accuracy >= 0.8, f"one-vs-rest over three classes: accuracy {accuracy}")

try:
    model_adapters.fit([{"x": 1, "y": 1}] * 12, features=["x"], target="y", problem_type="regression")
    check(False, "a constant feature cannot be fitted")
except model_adapters.NotFittable as exc:
    check("vary" in str(exc), f"a constant feature is refused with a reason: {exc}")

train_part, held_part = model_adapters.split_rows(list(range(20)), 0, 0.25)
check(len(held_part) == 5 and (train_part, held_part) == model_adapters.split_rows(list(range(20)), 0, 0.25),
      "the held-out split is seeded")

# ---------------------------------------------------------------------------
# 2. Training, evaluation and release through the API
# ---------------------------------------------------------------------------

data = [{"a": i % 10, "b": (i * 3) % 7, "line": "PQ"[i % 2],
         "y": round(2.0 * (i % 10) + 3.0 * ((i * 3) % 7) + (5.0 if i % 2 else 0.0) + noise(i), 4)} for i in range(60)]
ok(client.post("/data-assets", json={"id": "fit_train", "display_name": "Fit train", "kind": "dataset",
                                     "asset_schema": {}, "records": data}), "training dataset")
evaluation_rows = [{"a": i % 10, "b": (i * 5) % 7, "line": "PQ"[(i // 3) % 2],
                    "y": 2.0 * (i % 10) + 3.0 * ((i * 5) % 7) + (5.0 if (i // 3) % 2 else 0.0)} for i in range(25)]
ok(client.post("/data-assets", json={"id": "fit_eval", "display_name": "Fit eval", "kind": "dataset",
                                     "asset_schema": {}, "records": evaluation_rows}), "evaluation dataset")
ok(client.post("/data-assets", json={"id": "fit_small", "display_name": "Small", "kind": "dataset",
                                     "asset_schema": {}, "records": data[:5]}), "small dataset")
objective = ok(client.post("/modeling/objectives", json={
    "id": "fit_obj", "display_name": "Fit", "problem_type": "regression", "target_field": "y",
    "feature_fields": ["a", "b", "line"]}), "objective")

full = ok(client.post("/modeling/objectives/fit_obj/train", json={
    "trainer_type": "regression", "training_dataset_id": "fit_train"}), "train on all features")
check(full["model_kind"] == "local_fit" and full["metrics_source"] == "measured",
      f"training on data fits a model and measures it: {full['model_kind']} {full['metrics_source']}")
artifact = full["model_artifact"]
check(artifact["algorithm"] == "linear_regression" and artifact["training"]["rows_held_out"] == 15
      and artifact["training"]["rows_fit"] == 45 and artifact["training"]["seed"] == 0,
      f"the artifact records the fit and the split: {artifact['training']}")
check(abs(artifact["coefficients"]["a"] - 2.0) < 0.05 and abs(artifact["coefficients"]["b"] - 3.0) < 0.05,
      f"coefficients near the truth: {artifact['coefficients']}")
# Beats predicting the mean on the same held-out rows.
train_rows, held_rows = model_adapters.split_rows(data, 0, 0.25)
mean_y = sum(r["y"] for r in train_rows) / len(train_rows)
mean_mae = sum(abs(r["y"] - mean_y) for r in held_rows) / len(held_rows)
check(full["metrics"]["count"] == 15 and full["metrics"]["mae"] < mean_mae / 10 and full["metrics"]["r2"] > 0.99,
      f"the fitted model beats the mean (mae {full['metrics']['mae']} vs {mean_mae})")

only_a = ok(client.post("/modeling/objectives/fit_obj/train", json={
    "trainer_type": "regression", "training_dataset_id": "fit_train", "parameters": {"features": ["a"]}}),
    "train on one feature")
check(only_a["model_kind"] == "local_fit" and only_a["metrics"]["r2"] < full["metrics"]["r2"] - 0.2,
      f"a weaker model measures worse: r2 {only_a['metrics']['r2']} vs {full['metrics']['r2']}")
ok(client.post("/modeling/objectives/fit_obj/train", json={"training_dataset_id": "fit_train",
                                                           "parameters": {"features": ["zzz"]}}), "unknown feature", 422)
ok(client.post("/modeling/objectives/fit_obj/train", json={"training_dataset_id": "fit_train",
                                                           "parameters": {"learning": 1}}), "unknown parameter", 422)

small = ok(client.post("/modeling/objectives/fit_obj/train", json={"training_dataset_id": "fit_small"}), "train on 5 rows")
check(small["model_kind"] == "stand_in" and small["metrics_source"] == "placeholder"
      and "fewer than the 10" in small["model_artifact"]["reason"],
      f"too few rows keeps the stand-in and says why: {small['model_artifact']}")
none = ok(client.post("/modeling/objectives/fit_obj/train", json={}), "train without data")
check(none["model_kind"] == "stand_in" and none["metrics_source"] == "placeholder", "no data, no model: placeholders")

gate = ok(client.post("/modeling/objectives/fit_obj/checks", json={
    "name": "r2_gate", "check_type": "automatic", "metric": "r2", "operator": ">=", "threshold": 0.9}), "r2 gate")
ok(client.post("/modeling/objectives/fit_obj/eval-datasets", json={
    "id": "fit_eval_ds", "asset_id": "fit_eval", "display_name": "Eval"}), "register evaluation dataset")
scored = {}
for name, sub in (("full", full), ("only_a", only_a)):
    scored[name] = ok(client.post("/modeling/objectives/fit_obj/evaluate", json={
        "submission_id": sub["id"], "eval_dataset_id": "fit_eval_ds"}), f"server evaluation of {name}")
check(scored["full"]["predictions_source"] == "server" and scored["full"]["metrics"] != scored["only_a"]["metrics"],
      "two models score differently on one evaluation dataset")
check(scored["full"]["metrics"]["r2"] > 0.99 and scored["only_a"]["metrics"]["r2"] < 0.9,
      f"each is scored by its own model: {scored['full']['metrics']['r2']} / {scored['only_a']['metrics']['r2']}")
check(scored["full"]["check_results"] == [{"check_id": gate["id"], "status": "approved"}]
      and scored["only_a"]["check_results"] == [{"check_id": gate["id"], "status": "rejected"}],
      "the gate passes one and fails the other on their own numbers")
ok(client.post("/modeling/objectives/fit_obj/release", json={"submission_id": only_a["id"]}), "release the weak model", 422)
ok(client.post("/modeling/objectives/fit_obj/release", json={"submission_id": full["id"]}), "release the fitted model")
ok(client.post("/modeling/deployments", json={"id": "fit_dep", "objective_id": "fit_obj", "submission_id": full["id"]}),
   "deploy")
inferred = ok(client.post("/modeling/deployments/fit_dep/infer", json={"records": [{"a": 4, "b": 2, "line": "Q"}]}), "infer")
check(abs(inferred["predictions"][0] - 19.0) < 0.2, f"the deployment predicts with the fitted model: {inferred}")

# Classification through the API: 0/1 labels get ROC AUC from the model's scores; text labels
# are scored by exact match, not as all-negative.
clf_rows = [{"u": i % 12, "v": (i * 5) % 9, "t": 1 if (i % 12) + 0.5 * ((i * 5) % 9) > 8 else 0} for i in range(80)]
ok(client.post("/data-assets", json={"id": "clf_train", "display_name": "Clf", "kind": "dataset",
                                     "asset_schema": {}, "records": clf_rows}), "classification dataset")
ok(client.post("/modeling/objectives", json={"id": "clf_obj", "display_name": "Clf", "problem_type": "classification",
                                             "target_field": "t", "feature_fields": ["u", "v"]}), "classification objective")
clf = ok(client.post("/modeling/objectives/clf_obj/train", json={"training_dataset_id": "clf_train"}), "train classifier")
check(clf["model_artifact"]["algorithm"] == "logistic_regression" and clf["metrics"]["accuracy"] >= 0.9
      and clf["metrics"]["roc_auc"] >= 0.95, f"logistic regression measured on held-out rows: {clf['metrics']}")
word_rows = [dict(r, t="yes" if r["t"] else "no") for r in clf_rows]
ok(client.post("/data-assets", json={"id": "clf_words", "display_name": "Words", "kind": "dataset",
                                     "asset_schema": {}, "records": word_rows}), "text label dataset")
words = ok(client.post("/modeling/objectives/clf_obj/train", json={"training_dataset_id": "clf_words"}), "train on text labels")
check(words["metrics"]["accuracy"] == clf["metrics"]["accuracy"] and words["metrics"].get("averaging") == "macro",
      f"text labels are scored by exact match: {words['metrics']}")

# ---------------------------------------------------------------------------
# 3. Bring your own model: an HTTP endpoint
# ---------------------------------------------------------------------------

calls = []


class ModelHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        calls.append({"path": self.path, "authorization": self.headers.get("Authorization"), "records": body["records"]})
        if self.path == "/short":
            answer = {"predictions": []}
        else:
            # The "true" model, off by 1 on every row in /biased.
            shift = 1.0 if self.path == "/biased" else 0.0
            answer = {"predictions": [2.0 * r["a"] + 3.0 * r["b"] + (5.0 if r["line"] == "Q" else 0.0) + shift
                                      for r in body["records"]]}
        payload = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_address[1]}"
TOKEN = "byom-token-value-7f3a"
os.environ["BYOM_TEST_TOKEN"] = TOKEN
os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"
try:
    byom = ok(client.post("/modeling/objectives/fit_obj/train", json={
        "algorithm": "my-gbm", "training_dataset_id": "fit_train",
        "model_endpoint": f"{base}/biased", "secret_ref": "BYOM_TEST_TOKEN"}), "train an endpoint model")
    check(len(calls) == 1 and calls[0]["authorization"] == f"Bearer {TOKEN}" and len(calls[0]["records"]) == 60,
          "the endpoint is called with the bearer token on every row with a target")
    check(all("y" not in r and set(r) == {"a", "b", "line"} for r in calls[0]["records"]),
          "only feature fields are sent: the target never leaves")
    expected_mae = sum(abs(1.0 - noise(i)) for i in range(60)) / 60
    check(byom["model_kind"] == "endpoint" and byom["metrics_source"] == "measured"
          and abs(byom["metrics"]["mae"] - expected_mae) < 1e-4 and byom["model_artifact"]["measured_on"]["rows"] == 60,
          f"the endpoint's answers are measured: {byom['metrics']} vs mae {expected_mae}")
    raw = json.dumps(byom) + ok(client.get(f"/modeling/submissions/{byom['id']}"), "read endpoint submission").__repr__()
    check(TOKEN not in raw and byom["secret_ref"] == "BYOM_TEST_TOKEN" and byom["secret_configured"] is True,
          "the token is never returned; only its variable's name")
    exact = ok(client.post("/modeling/objectives/fit_obj/train", json={
        "training_dataset_id": "fit_train", "model_endpoint": f"{base}/exact"}), "train an exact endpoint model")
    check(calls[-1]["authorization"] is None and exact["metrics"]["mae"] < byom["metrics"]["mae"],
          "an endpoint without a secret is called without a token, and two endpoints score differently")
    before = len(calls)
    evaluated = ok(client.post("/modeling/objectives/fit_obj/evaluate", json={
        "submission_id": byom["id"], "eval_dataset_id": "fit_eval_ds"}), "server evaluation of the endpoint")
    check(len(calls) == before + 1 and abs(evaluated["metrics"]["mae"] - 1.0) < 1e-9,
          f"server evaluation calls the endpoint and measures it: {evaluated['metrics']}")
    check(evaluated["check_results"] == [{"check_id": gate["id"], "status": "approved"}], "the gate judges the endpoint")
    ok(client.post("/modeling/objectives/fit_obj/release", json={"submission_id": byom["id"]}), "release the endpoint model")
    ok(client.post("/modeling/deployments", json={"id": "byom_dep", "objective_id": "fit_obj", "submission_id": byom["id"]}),
       "deploy the endpoint model")
    served = ok(client.post("/modeling/deployments/byom_dep/infer", json={"inference_data": [{"a": 1, "b": 1, "line": "P"}]}),
                "infer through the endpoint")
    check(served["output_data"] == [{"prediction": 6.0}], f"the deployment answers with the endpoint's prediction: {served}")

    ok(client.post("/modeling/objectives/fit_obj/train", json={
        "training_dataset_id": "fit_train", "model_endpoint": f"{base}/short"}), "an answer of the wrong length", 502)
    os.environ.pop("BYOM_TEST_TOKEN")
    missing = ok(client.post("/modeling/deployments/byom_dep/infer", json={"records": [{"a": 1, "b": 1, "line": "P"}]}),
                 "infer with the secret unset", 503)
    check("BYOM" not in json.dumps(missing) and TOKEN not in json.dumps(missing), "the refusal names no secret")
    os.environ["BYOM_TEST_TOKEN"] = TOKEN
    ok(client.post("/modeling/objectives/fit_obj/train", json={
        "model_endpoint": f"{base}/exact", "secret_ref": "not a variable"}), "a secret_ref that is not a name", 422)
    ok(client.post("/modeling/objectives/fit_obj/train", json={"secret_ref": "BYOM_TEST_TOKEN"}),
       "a secret_ref without an endpoint", 422)
    ok(client.post("/modeling/objectives/fit_obj/train", json={
        "model_endpoint": f"http://user:pw@127.0.0.1:{server.server_address[1]}/exact"}), "credentials in the URL", 422)
    ok(client.post("/modeling/objectives/fit_obj/train", json={"model_endpoint": "file:///etc/passwd"}), "a file URL", 422)

    # The private-network guard: once it is off again, the stored loopback endpoint is refused.
    os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "false"
    before = len(calls)
    ok(client.post("/modeling/deployments/byom_dep/infer", json={"records": [{"a": 1, "b": 1, "line": "P"}]}),
       "loopback endpoint with private networks off", 422)
    check(len(calls) == before, "a refused endpoint is never called")
    os.environ["MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS"] = "true"

    # The allow-list: a host outside it is refused when the submission is made.
    os.environ["MODEL_GATEWAY_ALLOWED_HOSTS"] = "models.example.com"
    ok(client.post("/modeling/objectives/fit_obj/train", json={"model_endpoint": f"{base}/exact"}),
       "a host outside the allow-list", 422)
    os.environ.pop("MODEL_GATEWAY_ALLOWED_HOSTS")

    # In production, with no allow-list, no host is allowed.
    os.environ["APP_ENV"] = "production"
    try:
        model_adapters.EndpointAdapter("https://models.example.com/predict", None, ["a"], "y").predict([{"a": 1}])
        check(False, "production without an allow-list refuses every host")
    except model_adapters.ModelError as exc:
        check(exc.status_code == 422 and "MODEL_GATEWAY_ALLOWED_HOSTS" in str(exc), f"refused host in production: {exc}")
    finally:
        os.environ["APP_ENV"] = "test"
finally:
    server.shutdown()
    os.environ.pop("MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS", None)
    os.environ.pop("BYOM_TEST_TOKEN", None)

print(f"Model fitting and bring-your-own models verified: {passed} checks passed.")
