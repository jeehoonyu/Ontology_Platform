"""A model release is gated on measured metrics (R9 of GOAL_REPAIR_2026-08-23; plan P7, decision D5).

Training stores metrics made from a hash, now marked `metrics_source: "placeholder"`. An
automatic check on a submission with only those stays pending (not evaluated), which blocks
release. `POST /modeling/objectives/{id}/evaluate` stores what it measures on the submission
(`measured_evaluation`), and the gate then approves or rejects by the measured value.

  python test_model_release_measured_metrics.py
"""
import os
import tempfile

tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmpdir.name, 'measured_metrics.db')}"
os.environ["AUTH_MODE"] = "local"
os.environ["APP_ENV"] = "test"

from fastapi.testclient import TestClient  # noqa: E402
from app import modeling, modeling_evaluation_ops as mev  # noqa: E402
from app.database import SessionLocal  # noqa: E402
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


def released(submission_id):
    with SessionLocal() as db:
        return db.get(modeling.ModelSubmission, submission_id).released


# The deterministic regression model predicts the mean of the feature fields, so `exact`
# is predicted without error and `noisy` is off by 5 on every row.
ok(client.post("/data-assets", json={
    "id": "measured_exact", "display_name": "Exact", "kind": "dataset", "asset_schema": {},
    "records": [{"a": 10, "b": 20, "y": 15}, {"a": 12, "b": 22, "y": 17}, {"a": 4, "b": 6, "y": 5},
                {"a": 1, "b": 1, "y": None}],
}), "exact asset")
ok(client.post("/data-assets", json={
    "id": "measured_noisy", "display_name": "Noisy", "kind": "dataset", "asset_schema": {},
    "records": [{"a": 10, "b": 20, "y": 20}, {"a": 12, "b": 22, "y": 22}],
}), "noisy asset")
objective = ok(client.post("/modeling/objectives", json={
    "id": "measured_obj", "display_name": "Measured", "problem_type": "regression",
    "target_field": "y", "feature_fields": ["a", "b"], "input_asset_id": "measured_exact",
}), "objective")
oid = objective["id"]

# 1. Training marks its metrics as placeholders, in the response, on read and in the row.
trained = ok(client.post(f"/modeling/objectives/{oid}/train", json={"trainer_type": "regression"}), "train")
sid = trained["id"]
placeholder_metrics = dict(trained["metrics"])
check(trained["metrics_source"] == "placeholder", f"training marks its metrics placeholder: {trained}")
check(trained["measured_evaluation"] is None, "a trained submission has no measurement")
read = ok(client.get(f"/modeling/submissions/{sid}"), "read submission")
check(read["metrics_source"] == "placeholder", "a read marks trained metrics placeholder")
listed = ok(client.get(f"/modeling/objectives/{oid}/submissions"), "list submissions")
check(listed[0]["metrics_source"] == "placeholder", "a listing marks trained metrics placeholder")
with SessionLocal() as db:
    check(db.get(modeling.ModelSubmission, sid).metrics_source == "placeholder", "the row is marked placeholder")

# 2. An automatic check on placeholders is pending, and release is refused on both routes.
gate = ok(client.post(f"/modeling/objectives/{oid}/checks", json={
    "name": "mae_gate", "check_type": "automatic", "metric": "mae", "operator": "<=", "threshold": 1.0}), "gate")
results = ok(client.post(f"/modeling/submissions/{sid}/evaluate-checks"), "evaluate checks on placeholders")
check([r["status"] for r in results] == ["pending"], f"an automatic check on placeholders is pending: {results}")
check(results[0]["comment"] == mev.NOT_EVALUATED and results[0]["decided_at"] is None,
      f"the pending result says it was not evaluated and records no decision: {results}")
eligibility = ok(client.get(f"/modeling/submissions/{sid}/release-eligibility"), "eligibility on placeholders")
check(eligibility["eligible"] is False, f"placeholders are not release-eligible: {eligibility}")
check(eligibility["pending_automatic_checks"] == [gate["id"]] and eligibility["rejected_checks"] == [],
      f"the check is pending, not rejected: {eligibility}")
check(eligibility["metrics_source"] == "placeholder", "eligibility says it judged placeholders")
refused = ok(client.post(f"/modeling/objectives/{oid}/release", json={"submission_id": sid}), "release on placeholders", 422)
check(refused["detail"]["pending_automatic_checks"] == [gate["id"]], f"the refusal names the pending check: {refused}")
ok(client.post(f"/modeling/objectives/{oid}/releases", json={"submission_id": sid, "version": "v0"}),
   "versioned release on placeholders", 422)
check(released(sid) is False, "a refused release marks nothing released")

# 3. Evaluate on caller-supplied predictions that miss by 5: stored, measured, and rejected.
ok(client.post(f"/modeling/objectives/{oid}/eval-datasets", json={
    "id": "noisy_eval", "asset_id": "measured_noisy", "display_name": "Noisy eval"}), "noisy eval dataset")
ok(client.post(f"/modeling/objectives/{oid}/evaluate", json={
    "submission_id": sid, "eval_dataset_id": "noisy_eval", "predictions": [1, 2]}), "predictions without actuals", 422)
# Sending predictions takes the right to approve: a caller who may only run checks could
# otherwise pass every automatic gate with predictions equal to the actuals.
from app import production_auth  # noqa: E402
runner = production_auth.Principal("runner", "Runner", None, ["operator"], ["view", "execute"], project_ids=["*"])
app.dependency_overrides[production_auth.current_principal] = lambda: runner
ok(client.post(f"/modeling/objectives/{oid}/evaluate", json={
    "submission_id": sid, "eval_dataset_id": "noisy_eval", "predictions": [20, 22], "actuals": [20, 22]}),
   "predictions sent by a caller who may not approve", 403)
app.dependency_overrides.clear()
bad = ok(client.post(f"/modeling/objectives/{oid}/evaluate", json={
    "submission_id": sid, "eval_dataset_id": "noisy_eval", "predictions": [15, 17], "actuals": [20, 22]}), "evaluate (bad)")
check(bad["metrics_source"] == "measured" and bad["stored"] is True, f"the evaluation is marked measured and stored: {bad}")
check(bad["metrics"]["mae"] == 5.0 and bad["predictions_source"] == "request", f"mae measured as 5: {bad}")
check(bad["check_results"] == [{"check_id": gate["id"], "status": "rejected"}], f"the gate is judged at once: {bad}")
stored = ok(client.get(f"/modeling/submissions/{sid}"), "read evaluated submission")
evaluation = stored["measured_evaluation"]
check(evaluation["metrics_source"] == "measured" and evaluation["metrics"]["mae"] == 5.0, f"stored measurement: {evaluation}")
check(evaluation["eval_dataset_id"] == "noisy_eval" and evaluation["eval_asset_id"] == "measured_noisy"
      and evaluation["row_count"] == 2 and evaluation["evaluated_at"] > 0 and evaluation["evaluated_by"],
      f"the measurement records on what data, when and by whom: {evaluation}")
check(stored["metrics"] == placeholder_metrics and stored["metrics_source"] == "placeholder",
      "the trained metrics are kept, still marked placeholder")
refused = ok(client.post(f"/modeling/objectives/{oid}/release", json={"submission_id": sid}), "release on mae 5", 422)
check(refused["detail"]["rejected_checks"] == [gate["id"]] and refused["detail"]["pending_automatic_checks"] == [],
      f"refused by the measured value: {refused}")
check(released(sid) is False, "still not released")

# 4. Evaluate on data, scored by the server: mae 0 on the rows with a target. Released.
ok(client.post(f"/modeling/objectives/{oid}/eval-datasets", json={
    "id": "exact_eval", "asset_id": "measured_exact", "display_name": "Exact eval"}), "exact eval dataset")
good = ok(client.post(f"/modeling/objectives/{oid}/evaluate", json={
    "submission_id": sid, "eval_dataset_id": "exact_eval"}), "evaluate on data")
check(good["predictions_source"] == "server" and good["row_count"] == 3, f"server scored the 3 rows with a target: {good}")
check(good["metrics"]["mae"] == 0.0, f"mae measured as 0: {good}")
check(good["check_results"] == [{"check_id": gate["id"], "status": "approved"}], f"the latest measurement decides: {good}")
eligibility = ok(client.get(f"/modeling/submissions/{sid}/release-eligibility"), "eligibility on measured")
check(eligibility["eligible"] is True and eligibility["metrics_source"] == "measured", f"eligible on measured: {eligibility}")
ok(client.post(f"/modeling/objectives/{oid}/release", json={"submission_id": sid}), "release on mae 0")
check(released(sid) is True, "released by the measured value")

# 5. A result approved on placeholders before this change is judged again, and is pending.
second = ok(client.post(f"/modeling/objectives/{oid}/train", json={"algorithm": "second"}), "train second")
with SessionLocal() as db:
    db.add(mev.MevCheckResult(id="legacy_result", project_id="default", submission_id=second["id"], check_id=gate["id"],
                              status="approved", reviewer="system", comment="auto: mae=0.1 <= 1.0", decided_at=1))
    db.commit()
eligibility = ok(client.get(f"/modeling/submissions/{second['id']}/release-eligibility"), "eligibility legacy")
check(eligibility["eligible"] is False and eligibility["pending_automatic_checks"] == [gate["id"]],
      f"an approval made on placeholders no longer passes: {eligibility}")
with SessionLocal() as db:
    legacy = db.get(mev.MevCheckResult, "legacy_result")
    check(legacy.status == "pending" and legacy.comment == mev.NOT_EVALUATED, "the same result row is updated in place")

# 6. A metric the evaluation did not report rejects; ROC AUC answers a check named "auc".
clf = ok(client.post("/modeling/objectives", json={
    "id": "measured_clf", "display_name": "Clf", "problem_type": "classification", "target_field": "t",
    "feature_fields": ["a"]}), "classification objective")
clf_sub = ok(client.post(f"/modeling/objectives/{clf['id']}/train", json={}), "train classifier")
auc_gate = ok(client.post(f"/modeling/objectives/{clf['id']}/checks", json={
    "name": "auc_gate", "check_type": "automatic", "metric": "auc", "operator": ">=", "threshold": 0.9}), "auc gate")
ok(client.post(f"/modeling/objectives/{clf['id']}/eval-datasets", json={"id": "clf_eval", "display_name": "Clf eval"}), "clf eval")
no_auc = ok(client.post(f"/modeling/objectives/{clf['id']}/evaluate", json={
    "submission_id": clf_sub["id"], "eval_dataset_id": "clf_eval", "predictions": [1, 0, 1, 0], "actuals": [1, 0, 1, 0]}),
    "evaluate without probabilities")
check(no_auc["check_results"] == [{"check_id": auc_gate["id"], "status": "rejected"}],
      f"an unmeasured metric cannot satisfy the gate: {no_auc}")
with_auc = ok(client.post(f"/modeling/objectives/{clf['id']}/evaluate", json={
    "submission_id": clf_sub["id"], "eval_dataset_id": "clf_eval", "predictions": [1, 0, 1, 0], "actuals": [1, 0, 1, 0],
    "probability": [0.9, 0.1, 0.8, 0.2]}), "evaluate with probabilities")
check(with_auc["metrics"]["roc_auc"] == 1.0 and with_auc["check_results"][0]["status"] == "approved",
      f"roc_auc decides a check named auc: {with_auc}")
ok(client.post(f"/modeling/objectives/{clf['id']}/evaluate", json={
    "submission_id": clf_sub["id"], "eval_dataset_id": "clf_eval"}), "server scoring needs an asset", 422)

# 7. A person's decision on an automatic check stands over the measurement.
ok(client.post(f"/modeling/submissions/{clf_sub['id']}/check-results", json={
    "check_id": auc_gate["id"], "status": "rejected", "reviewer": "reviewer-1", "comment": "hold"}), "override")
eligibility = ok(client.get(f"/modeling/submissions/{clf_sub['id']}/release-eligibility"), "eligibility after override")
check(eligibility["rejected_checks"] == [auc_gate["id"]], f"the person's decision is kept: {eligibility}")

print(f"Model release on measured metrics verified: {passed} checks passed.")
