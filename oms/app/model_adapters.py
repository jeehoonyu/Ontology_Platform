"""What a model submission's predictions come from (plan A4, GOAL_REPAIR R9).

Every caller that needs predictions from a submission (live and batch deployments, ModelOps
drift monitors, server-side evaluation, training's own held-out measurement) goes through
`adapter_for(objective, submission)`, which returns one of three adapters:

* ``local_fit`` -- a model fitted here, in plain Python, from a training dataset:
  ordinary least squares linear regression (normal equations with a small ridge term, solved
  by Gaussian elimination) and logistic regression (Newton / IRLS with an L2 term; one-vs-rest
  for more than two classes). Numeric features are standardized with the training mean and
  deviation; text features are one-hot encoded over the categories seen in training (an
  unseen category encodes as all zeros). The fitted parameters are stored as JSON on the
  submission (`model_artifact`), so inference needs nothing but this module.
* ``endpoint`` -- bring your own model: the submission names an HTTP endpoint and, optionally,
  the name of an environment variable that holds a bearer token. Inference POSTs
  ``{"records": [...]}`` (feature fields only; the target is never sent) and expects
  ``{"predictions": [...]}`` of the same length, with optional ``"scores"`` (probability of
  the positive class). The URL passes the model gateway's checks (`_validate_model_url`:
  http(s) only, no embedded credentials, `MODEL_GATEWAY_ALLOWED_HOSTS`, required in
  production, and no private or loopback address unless
  `MODEL_GATEWAY_ALLOW_PRIVATE_NETWORKS` is on), and redirects to another host are refused.
  The token is read from the environment at call time and never stored or returned, and only
  from a variable named ``MODEL_ENDPOINT_SECRET_<PROJECT>_<NAME>`` (upper case; ``<PROJECT>``
  is the submission's project id upper-cased with ``_`` for every character that is not a
  letter or a digit, see ``secret_refs``), checked at training, on project import and again
  at every call, so a reference made for one project never reads another project's token.
* ``stand_in`` -- the deterministic stand-in that existed before: the mean of the numeric
  features for regression, an md5 bucket for classification. Used only for a submission
  that declares no model (trained without data, or on too little to fit and hold out), and
  such a submission's trained metrics stay "placeholder", so no release gate decides on them.

Limits, because the fitting is plain Python and runs inside the request: at most
`MAX_FIT_ROWS` training rows (a seeded sample beyond that), `MAX_ENCODED_FEATURES` encoded
columns, `MAX_CATEGORIES` categories per text feature and `MAX_CLASSES` classes.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import urllib.error
import urllib.request
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple
from . import secret_refs

KIND_STAND_IN = "stand_in"
KIND_LOCAL_FIT = "local_fit"
KIND_ENDPOINT = "endpoint"
MODEL_KINDS = (KIND_STAND_IN, KIND_LOCAL_FIT, KIND_ENDPOINT)

MIN_FIT_ROWS = 10          # fewer rows than this cannot be both fitted and held out
HOLDOUT_FRACTION = 0.25
MIN_HELD_OUT_ROWS = 2
MAX_FIT_ROWS = 2000
MAX_ENCODED_FEATURES = 40
MAX_CATEGORIES = 30
MAX_CLASSES = 20
DEFAULT_SEED = 0
DEFAULT_LINEAR_RIDGE = 1e-6
DEFAULT_LOGISTIC_RIDGE = 1e-3
DEFAULT_MAX_ITER = 30
ENDPOINT_BATCH = 500
ENDPOINT_MAX_RESPONSE_BYTES = 10 * 1024 * 1024
# A submission's token may come only from a variable made for it and for its project, never
# from any variable the server happens to have (DATABASE_URL, a provider key) or from another
# project's: whoever can train names the endpoint, so an open name would send that value to an
# address of their choosing. The name is MODEL_ENDPOINT_SECRET_<PROJECT>_<NAME> (`secret_refs`).
SECRET_REF_PREFIX = secret_refs.MODEL_ENDPOINT_PREFIX


def secret_ref_allowed(secret_ref: Optional[str], project_id: Optional[str], db: Any = None) -> bool:
    return secret_refs.allowed(SECRET_REF_PREFIX, secret_ref, project_id, db)


class ModelError(Exception):
    """A model could not produce predictions. `status_code` is what a route should answer."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class NotFittable(Exception):
    """The data cannot be fitted; the message says why, and training keeps the stand-in."""


class Prediction(NamedTuple):
    predictions: List[Any]
    # Probability of the positive class, per record, for a binary classifier; else None.
    scores: Optional[List[float]] = None


# ---------------------------------------------------------------------------
# Small linear algebra
# ---------------------------------------------------------------------------

def solve(matrix: List[List[float]], vector: List[float]) -> List[float]:
    """Solve `matrix @ x = vector` by Gaussian elimination with partial pivoting."""
    n = len(vector)
    a = [list(map(float, row)) + [float(vector[i])] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-14:
            raise NotFittable("the features are linearly dependent; the system has no unique solution")
        if pivot != col:
            a[col], a[pivot] = a[pivot], a[col]
        pivot_row = a[col]
        inv = 1.0 / pivot_row[col]
        for r in range(col + 1, n):
            factor = a[r][col] * inv
            if factor:
                row = a[r]
                for c in range(col, n + 1):
                    row[c] -= factor * pivot_row[c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        total = a[r][n] - sum(a[r][c] * x[c] for c in range(r + 1, n))
        x[r] = total / a[r][r]
    return x


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-min(z, 700.0)))
    e = math.exp(max(z, -700.0))
    return e / (1.0 + e)


# ---------------------------------------------------------------------------
# Feature encoding
# ---------------------------------------------------------------------------

def _as_number(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str) and value.strip():
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _present(value: Any) -> bool:
    return value is not None and not (isinstance(value, str) and not value.strip())


def build_encoder(rows: List[Dict[str, Any]], features: List[str]) -> Dict[str, Any]:
    fields: List[Dict[str, Any]] = []
    dropped: List[str] = []
    for name in features:
        values = [row.get(name) for row in rows if _present(row.get(name))]
        if not values:
            dropped.append(name)
            continue
        numbers = [_as_number(v) for v in values]
        if all(n is not None for n in numbers):
            mean = sum(numbers) / len(numbers)
            std = math.sqrt(sum((n - mean) ** 2 for n in numbers) / len(numbers))
            if std == 0.0:
                dropped.append(name)  # a constant column carries nothing the intercept lacks
                continue
            fields.append({"name": name, "type": "numeric", "mean": mean, "std": std})
            continue
        counts: Dict[str, int] = {}
        for v in values:
            counts[str(v)] = counts.get(str(v), 0) + 1
        kept = sorted(counts, key=lambda c: (-counts[c], c))[:MAX_CATEGORIES]
        if len(kept) < 2:
            dropped.append(name)
            continue
        fields.append({"name": name, "type": "categorical", "categories": sorted(kept)})
    width = sum(1 if f["type"] == "numeric" else len(f["categories"]) for f in fields)
    if not fields:
        raise NotFittable("no feature has values that vary in the training rows")
    if width > MAX_ENCODED_FEATURES:
        raise NotFittable(f"{width} encoded feature columns is more than the {MAX_ENCODED_FEATURES} a local fit takes")
    return {"fields": fields, "dropped": dropped, "width": width}


def column_names(encoder: Dict[str, Any]) -> List[str]:
    names: List[str] = []
    for field in encoder["fields"]:
        if field["type"] == "numeric":
            names.append(field["name"])
        else:
            names.extend(f"{field['name']}={c}" for c in field["categories"])
    return names


def encode(encoder: Dict[str, Any], record: Dict[str, Any]) -> List[float]:
    """One record as [1, encoded features...]; a missing number encodes as its training mean."""
    out = [1.0]
    for field in encoder["fields"]:
        value = record.get(field["name"]) if isinstance(record, dict) else None
        if field["type"] == "numeric":
            number = _as_number(value)
            out.append(0.0 if number is None else (number - field["mean"]) / field["std"])
        else:
            text = str(value) if _present(value) else None
            out.extend(1.0 if text == c else 0.0 for c in field["categories"])
    return out


# ---------------------------------------------------------------------------
# Fitting
# ---------------------------------------------------------------------------

def _penalty(width: int, ridge: float, n: int) -> List[float]:
    # The intercept is (almost) not penalized; every encoded feature is, scaled by row count.
    return [1e-10 * n] + [ridge * n] * width


def fit_linear(X: List[List[float]], y: List[float], ridge: float) -> List[float]:
    p = len(X[0])
    a = [[0.0] * p for _ in range(p)]
    b = [0.0] * p
    for row, target in zip(X, y):
        for i in range(p):
            ri = row[i]
            if ri:
                b[i] += ri * target
                ai = a[i]
                for j in range(i, p):
                    ai[j] += ri * row[j]
    for i in range(p):
        for j in range(i):
            a[i][j] = a[j][i]
    for i, lam in enumerate(_penalty(p - 1, ridge, len(X))):
        a[i][i] += lam
    return solve(a, b)


def fit_logistic_binary(X: List[List[float]], y: List[int], ridge: float, max_iter: int) -> Tuple[List[float], int, bool]:
    """Newton's method (IRLS) on the L2-penalized log loss. Returns weights, iterations, converged."""
    p = len(X[0])
    w = [0.0] * p
    lam = _penalty(p - 1, ridge, len(X))
    for iteration in range(1, max_iter + 1):
        grad = [lam[i] * w[i] for i in range(p)]
        hess = [[0.0] * p for _ in range(p)]
        for row, target in zip(X, y):
            prob = _sigmoid(_dot(w, row))
            err = prob - target
            weight = prob * (1.0 - prob)
            for i in range(p):
                ri = row[i]
                if ri:
                    grad[i] += err * ri
                    wi = weight * ri
                    hi = hess[i]
                    for j in range(i, p):
                        hi[j] += wi * row[j]
        for i in range(p):
            hess[i][i] += lam[i] + 1e-12
            for j in range(i):
                hess[i][j] = hess[j][i]
        step = solve(hess, grad)
        w = [wi - si for wi, si in zip(w, step)]
        if max(abs(s) for s in step) < 1e-8:
            return w, iteration, True
    return w, max_iter, False


def _class_key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _is_positive_label(value: Any) -> bool:
    return value in (1, "1")  # 1 == 1.0 == True


def split_rows(rows: List[Dict[str, Any]], seed: int, fraction: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """A seeded shuffle, then (training rows, held-out rows)."""
    order = list(range(len(rows)))
    random.Random(seed).shuffle(order)
    held = max(MIN_HELD_OUT_ROWS, int(round(len(rows) * fraction)))
    held_idx = set(order[:held])
    return ([rows[i] for i in sorted(order[held:])], [rows[i] for i in sorted(held_idx)])


def fit(rows: List[Dict[str, Any]], *, features: List[str], target: str, problem_type: str,
        parameters: Optional[Dict[str, Any]] = None, seed: int = DEFAULT_SEED) -> Dict[str, Any]:
    """Fit a local model on `rows` and return its artifact (JSON). Raises NotFittable."""
    parameters = parameters or {}
    if len(rows) > MAX_FIT_ROWS:
        rows = random.Random(seed + 1).sample(rows, MAX_FIT_ROWS)
    if not features:
        raise NotFittable("the objective names no feature fields and the data has no other columns")
    encoder = build_encoder(rows, features)
    X = [encode(encoder, row) for row in rows]
    names = column_names(encoder)
    max_iter = int(parameters.get("max_iter", DEFAULT_MAX_ITER))
    if problem_type == "regression":
        y = [_as_number(row.get(target)) for row in rows]
        if any(v is None for v in y):
            raise NotFittable(f"the target '{target}' is not a number in every training row")
        ridge = float(parameters.get("ridge", DEFAULT_LINEAR_RIDGE))
        weights = fit_linear(X, y, ridge)
        coefficients: Dict[str, float] = {}
        intercept = weights[0]
        index = 1
        for field in encoder["fields"]:
            if field["type"] == "numeric":
                coef = weights[index] / field["std"]
                coefficients[field["name"]] = coef
                intercept -= coef * field["mean"]
                index += 1
            else:
                for category in field["categories"]:
                    coefficients[f"{field['name']}={category}"] = weights[index]
                    index += 1
        return {
            "kind": KIND_LOCAL_FIT, "algorithm": "linear_regression", "problem_type": "regression",
            "target": target, "features": features, "encoder": encoder, "columns": names,
            "weights": weights, "intercept": intercept, "coefficients": coefficients,
            "training": {"rows_fit": len(rows), "ridge": ridge},
        }
    # Classification: classes in a stable order, original values kept for predictions.
    classes: Dict[str, Any] = {}
    for row in rows:
        classes.setdefault(_class_key(row.get(target)), row.get(target))
    keys = sorted(classes)
    if len(keys) < 2:
        raise NotFittable(f"the target '{target}' has only one class in the training rows")
    if len(keys) > MAX_CLASSES:
        raise NotFittable(f"{len(keys)} classes is more than the {MAX_CLASSES} a local fit takes")
    ridge = float(parameters.get("ridge", DEFAULT_LOGISTIC_RIDGE))
    labels = [_class_key(row.get(target)) for row in rows]
    if len(keys) == 2:
        positive = next((k for k in keys if _is_positive_label(classes[k])), keys[1])
        y = [1 if label == positive else 0 for label in labels]
        weights, iterations, converged = fit_logistic_binary(X, y, ridge, max_iter)
        models = [{"class": classes[positive], "weights": weights}]
        negative = keys[0] if positive == keys[1] else keys[1]
        info = {"positive_class": classes[positive], "negative_class": classes[negative]}
        iterations_all, converged_all = [iterations], converged
    else:
        models, iterations_all, converged_all, info = [], [], True, {}
        for key in keys:
            y = [1 if label == key else 0 for label in labels]
            weights, iterations, converged = fit_logistic_binary(X, y, ridge, max_iter)
            models.append({"class": classes[key], "weights": weights})
            iterations_all.append(iterations)
            converged_all = converged_all and converged
    return {
        "kind": KIND_LOCAL_FIT, "algorithm": "logistic_regression", "problem_type": "classification",
        "target": target, "features": features, "encoder": encoder, "columns": names,
        "classes": [classes[k] for k in keys], "models": models, **info,
        "training": {"rows_fit": len(rows), "ridge": ridge, "iterations": iterations_all, "converged": converged_all},
    }


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------

class StandInAdapter:
    """The deterministic stand-in, for a submission that declares no model."""

    kind = KIND_STAND_IN
    LABELS = ["class_A", "class_B", "class_C", "class_D"]

    def __init__(self, objective: Any):
        self.problem_type = objective.problem_type
        self.feature_fields = list(objective.feature_fields or [])
        self.objective_id = objective.id

    def _regression(self, record: Dict[str, Any]) -> float:
        values = []
        for f in self.feature_fields:
            try:
                values.append(float(record.get(f, 0)))
            except (TypeError, ValueError):
                values.append(0.0)
        return round(sum(values) / max(len(values), 1), 6)

    def _classification(self, record: Dict[str, Any]) -> str:
        sig = self.objective_id + ":" + ":".join(str(record.get(f, "")) for f in self.feature_fields)
        return self.LABELS[int(hashlib.md5(sig.encode()).hexdigest(), 16) % len(self.LABELS)]

    def predict(self, records: List[Any]) -> Prediction:
        out = []
        for record in records:
            record = record if isinstance(record, dict) else {}
            out.append(self._regression(record) if self.problem_type == "regression" else self._classification(record))
        return Prediction(out, None)


class LocalFitAdapter:
    kind = KIND_LOCAL_FIT

    def __init__(self, artifact: Dict[str, Any]):
        if not isinstance(artifact, dict) or artifact.get("kind") != KIND_LOCAL_FIT or "encoder" not in artifact:
            raise ModelError("the submission's stored model is not a local fit this server can read", 409)
        self.artifact = artifact

    def predict(self, records: List[Any]) -> Prediction:
        artifact = self.artifact
        encoder = artifact["encoder"]
        rows = [encode(encoder, r if isinstance(r, dict) else {}) for r in records]
        if artifact["algorithm"] == "linear_regression":
            weights = artifact["weights"]
            return Prediction([round(_dot(weights, x), 6) for x in rows], None)
        models = artifact["models"]
        if len(models) == 1:  # binary
            weights = models[0]["weights"]
            probs = [_sigmoid(_dot(weights, x)) for x in rows]
            positive, negative = artifact["positive_class"], artifact["negative_class"]
            predictions = [positive if p >= 0.5 else negative for p in probs]
            scores = [round(p, 6) for p in probs] if _is_positive_label(positive) else None
            return Prediction(predictions, scores)
        predictions = []
        for x in rows:
            probs = [_sigmoid(_dot(m["weights"], x)) for m in models]
            best = max(range(len(models)), key=lambda i: probs[i])
            predictions.append(models[best]["class"])
        return Prediction(predictions, None)


class EndpointAdapter:
    """Bring your own model: an HTTP endpoint answers {"predictions": [...]} for {"records": [...]}."""

    kind = KIND_ENDPOINT

    def __init__(self, url: str, secret_ref: Optional[str], feature_fields: List[str], target_field: Optional[str],
                 project_id: Optional[str] = None, db: Any = None):
        self.url = url
        self.secret_ref = secret_ref
        # The project the submission belongs to: its secret reference must be made for it.
        self.project_id = project_id
        self.db = db
        self.feature_fields = list(feature_fields or [])
        self.target_field = target_field

    def _project(self, record: Any) -> Dict[str, Any]:
        record = record if isinstance(record, dict) else {}
        if self.feature_fields:
            return {f: record.get(f) for f in self.feature_fields}
        return {k: v for k, v in record.items() if k != self.target_field}

    def _post(self, records: List[Dict[str, Any]], token: Optional[str]) -> Tuple[List[Any], Optional[List[float]]]:
        from .model_gateway import _model_opener, _validate_model_url

        try:
            _validate_model_url(self.url)
        except RuntimeError as exc:
            raise ModelError(f"model endpoint refused: {exc}", 422) from exc
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(self.url, data=json.dumps({"records": records}, default=str).encode("utf-8"),
                                         headers=headers, method="POST")
        timeout = max(1, min(int(os.getenv("MODEL_ENDPOINT_TIMEOUT_SECONDS", "30") or 30), 300))
        try:
            with _model_opener().open(request, timeout=timeout) as response:
                raw = response.read(ENDPOINT_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise ModelError(f"model endpoint answered HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ModelError(f"model endpoint request failed: {reason}") from exc
        if len(raw) > ENDPOINT_MAX_RESPONSE_BYTES:
            raise ModelError("model endpoint answer is larger than 10 MB")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ModelError("model endpoint did not answer JSON") from exc
        predictions = body.get("predictions") if isinstance(body, dict) else None
        if not isinstance(predictions, list) or len(predictions) != len(records):
            raise ModelError(f"model endpoint must answer {{\"predictions\": [...]}} with {len(records)} entries")
        scores = body.get("scores")
        if scores is not None:
            if not isinstance(scores, list) or len(scores) != len(records) or not all(
                    isinstance(s, (int, float)) and not isinstance(s, bool) for s in scores):
                raise ModelError("model endpoint 'scores' must be a list of numbers, one per record")
            scores = [float(s) for s in scores]
        return predictions, scores

    def predict(self, records: List[Any]) -> Prediction:
        token = None
        if self.secret_ref:
            if not secret_ref_allowed(self.secret_ref, self.project_id, self.db):
                raise ModelError("the submission's secret reference must name a variable "
                                 f"{secret_refs.form(SECRET_REF_PREFIX, self.project_id)} of its own project", 409)
            token = os.getenv(self.secret_ref)
            if not token:
                raise ModelError("the submission's secret reference is not set in this environment", 503)
        projected = [self._project(r) for r in records]
        predictions: List[Any] = []
        scores: Optional[List[float]] = []
        for start in range(0, len(projected), ENDPOINT_BATCH):
            chunk_predictions, chunk_scores = self._post(projected[start:start + ENDPOINT_BATCH], token)
            predictions.extend(chunk_predictions)
            scores = scores + chunk_scores if (scores is not None and chunk_scores is not None) else None
        return Prediction(predictions, scores if projected else None)


def adapter_for(objective: Any, submission: Any = None):
    """The adapter for a submission's model; the stand-in when it declares none."""
    kind = getattr(submission, "model_kind", None) if submission is not None else None
    if kind == KIND_LOCAL_FIT:
        return LocalFitAdapter(submission.model_artifact)
    if kind == KIND_ENDPOINT:
        if not submission.model_endpoint:
            raise ModelError("the submission declares an endpoint model with no URL", 409)
        from sqlalchemy.orm import object_session
        return EndpointAdapter(submission.model_endpoint, submission.secret_ref,
                               list(objective.feature_fields or []), objective.target_field,
                               project_id=getattr(submission, "project_id", None),
                               db=object_session(submission) if hasattr(submission, "_sa_instance_state") else None)
    return StandInAdapter(objective)


def predict(records: List[Any], objective: Any, submission: Any = None) -> Prediction:
    return adapter_for(objective, submission).predict(list(records))
