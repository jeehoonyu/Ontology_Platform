"""
Modeling Objectives lifecycle deepening: releases (environment tags), checks (manual +
automatic), evaluation datasets / subsets (fairness slices), experiments, model adapters,
and deployment configuration.

Docs (Foundry): manage-models/{create-a-modeling-objective, release-model, set-up-batch,
set-up-live, configure-objective-metadata, set-up-checks, live-deployment-reference};
evaluate-models/{model-evaluation-automatic, evaluator-binary-classification,
evaluator-regression}.

Scope (per critic): Objectives / Checks / Releases / Evaluation / Adapters / Deployment.
Model Studio AutoML trainers are intentionally OUT of scope (separate pass).

Release -> deployment binding (per critic): NOT automatic. A deployment config binds to a
SPECIFIC release (deployment_config.release_id). "promote" explicitly re-points a release's
environment to "production"; it does not silently rebind any deployment. We use the
explicit specific-release binding model throughout.

Server-side evaluation (`POST /modeling/objectives/{id}/evaluate` without predictions) scores
the evaluation dataset with the submission's own model through `modeling._predict` (plan A4):
a fitted local model, a bring-your-own endpoint, or, for a submission that declares no model,
the deterministic stand-in. The result is stored as the submission's measured evaluation and
the automatic checks are judged on it. Labels that are not 0/1 are scored by exact match with
macro-averaged precision, recall and F1.

All ORM classes / tables are prefixed Mev / mev_ to avoid collisions on the shared Base.
The base modeling tables (ModelingObjective, ModelSubmission, ModelDeployment) are imported
read-only from app.modeling.
"""

from .database import Base, get_db
from . import modeling, models, models_action, production_auth, semantic_scope, tenancy
from .modeling import ModelingObjective, ModelSubmission, ModelDeployment
from .production_auth import Principal, require_permission
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import String, Integer, JSON, Boolean, Float, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, Session
from pydantic import BaseModel, ConfigDict, Field
from typing import Optional, List, Any, Dict, Tuple
import json, time, uuid, math, re

# ---------------------------------------------------------------------------
# SQLAlchemy ORM models  (prefix Mev / mev_)
# ---------------------------------------------------------------------------

VALID_ENVIRONMENTS = {"staging", "production"}
VALID_CHECK_TYPES = {"manual", "automatic"}
VALID_CHECK_STATUS = {"pending", "approved", "rejected"}
VALID_OPERATORS = {">", ">=", "<", "<=", "==", "!="}
VALID_DEPLOY_KINDS = {"batch", "live"}


class MevRelease(Base):
    """A released model version pinned to an environment tag (staging / production)."""
    __tablename__ = "mev_releases"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", index=True)
    objective_id: Mapped[str] = mapped_column(String, ForeignKey("modeling_objectives.id"), index=True)
    submission_id: Mapped[str] = mapped_column(String, ForeignKey("model_submissions.id"), index=True)
    version: Mapped[str] = mapped_column(String)
    environment: Mapped[str] = mapped_column(String)  # staging | production
    notes: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer)


class MevCheck(Base):
    """A manual or automatic release-gate check defined on an objective."""
    __tablename__ = "mev_checks"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", index=True)
    objective_id: Mapped[str] = mapped_column(String, ForeignKey("modeling_objectives.id"), index=True)
    name: Mapped[str] = mapped_column(String)
    check_type: Mapped[str] = mapped_column(String)  # manual | automatic
    metric: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    operator: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    threshold: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer)


class MevCheckResult(Base):
    """The decision (pending/approved/rejected) for a check against a submission."""
    __tablename__ = "mev_check_results"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", index=True)
    submission_id: Mapped[str] = mapped_column(String, ForeignKey("model_submissions.id"), index=True)
    check_id: Mapped[str] = mapped_column(String, ForeignKey("mev_checks.id"), index=True)
    status: Mapped[str] = mapped_column(String)  # pending | approved | rejected
    reviewer: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    comment: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    decided_at: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class MevEvalDataset(Base):
    """An evaluation dataset registered for an objective."""
    __tablename__ = "mev_eval_datasets"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", index=True)
    objective_id: Mapped[str] = mapped_column(String, ForeignKey("modeling_objectives.id"), index=True)
    asset_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    display_name: Mapped[str] = mapped_column(String)
    created_at: Mapped[int] = mapped_column(Integer)


class MevEvalSubset(Base):
    """A fairness/analysis slice over an evaluation dataset (filter_column in filter_values)."""
    __tablename__ = "mev_eval_subsets"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", index=True)
    eval_dataset_id: Mapped[str] = mapped_column(String, ForeignKey("mev_eval_datasets.id"), index=True)
    name: Mapped[str] = mapped_column(String)
    filter_column: Mapped[str] = mapped_column(String)
    filter_values: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[int] = mapped_column(Integer)


class MevExperiment(Base):
    """A logged experiment: hyperparameters, metrics, artifacts for a submission."""
    __tablename__ = "mev_experiments"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", index=True)
    submission_id: Mapped[str] = mapped_column(String, ForeignKey("model_submissions.id"), index=True)
    hyperparameters: Mapped[dict] = mapped_column(JSON, default=dict)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    artifacts: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer)


class MevAdapter(Base):
    """A model adapter defining the input/output schema of a submission."""
    __tablename__ = "mev_adapters"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", index=True)
    submission_id: Mapped[str] = mapped_column(String, ForeignKey("model_submissions.id"), index=True)
    input_schema: Mapped[dict] = mapped_column(JSON, default=dict)
    output_schema: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(Integer)


class MevDeploymentConfig(Base):
    """Deployment configuration bound to a SPECIFIC release (batch or live)."""
    __tablename__ = "mev_deployment_configs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, default="default", index=True)
    deployment_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    release_id: Mapped[str] = mapped_column(String, ForeignKey("mev_releases.id"), index=True)
    kind: Mapped[str] = mapped_column(String)  # batch | live
    spark_profile: Mapped[dict] = mapped_column(JSON, default=dict)
    replicas: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    cpu: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    gpu: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer)


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class MevCheckCreate(BaseModel):
    id: Optional[str] = None
    name: str
    check_type: str
    metric: Optional[str] = None
    operator: Optional[str] = None
    threshold: Optional[float] = None


class MevCheckRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    objective_id: str
    name: str
    check_type: str
    metric: Optional[str] = None
    operator: Optional[str] = None
    threshold: Optional[float] = None
    created_at: int


class MevCheckResultRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    submission_id: str
    check_id: str
    status: str
    reviewer: Optional[str] = None
    comment: Optional[str] = None
    decided_at: Optional[int] = None


class MevCheckDecision(BaseModel):
    check_id: str
    status: str  # approved | rejected
    reviewer: Optional[str] = None
    comment: Optional[str] = None


class MevReleaseCreate(BaseModel):
    id: Optional[str] = None
    submission_id: str
    version: str
    environment: str = "staging"
    notes: Optional[str] = None


class MevReleaseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    objective_id: str
    submission_id: str
    version: str
    environment: str
    notes: Optional[str] = None
    created_at: int


class MevEvalDatasetCreate(BaseModel):
    id: Optional[str] = None
    asset_id: Optional[str] = None
    display_name: str


class MevEvalDatasetRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    objective_id: str
    asset_id: Optional[str] = None
    display_name: str
    created_at: int


class MevEvalSubsetCreate(BaseModel):
    id: Optional[str] = None
    name: str
    filter_column: str
    filter_values: List[Any] = Field(default_factory=list)


class MevEvalSubsetRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    eval_dataset_id: str
    name: str
    filter_column: str
    filter_values: List[Any]
    created_at: int


class MevEvaluateRequest(BaseModel):
    """Evaluate a submission on data.

    Give `predictions` and `actuals` together, or neither: then the server scores the
    submission over the records of the evaluation dataset's asset and takes the actuals from
    the objective's target field (rows without a target value are skipped), which is what
    the ModelOps screen's "Evaluate on data" step does.
    """
    submission_id: str
    eval_dataset_id: str
    predictions: Optional[List[Any]] = None
    actuals: Optional[List[Any]] = None
    probability: Optional[List[float]] = None
    rows: Optional[List[Dict[str, Any]]] = None  # optional per-row attributes for subset slicing


class MevExperimentCreate(BaseModel):
    id: Optional[str] = None
    hyperparameters: Dict[str, Any] = Field(default_factory=dict)
    metrics: Dict[str, Any] = Field(default_factory=dict)
    artifacts: Dict[str, Any] = Field(default_factory=dict)


class MevExperimentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    submission_id: str
    hyperparameters: Dict[str, Any]
    metrics: Dict[str, Any]
    artifacts: Dict[str, Any]
    created_at: int


class MevAdapterCreate(BaseModel):
    id: Optional[str] = None
    input_schema: Dict[str, Any] = Field(default_factory=dict)
    output_schema: Dict[str, Any] = Field(default_factory=dict)


class MevAdapterRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    submission_id: str
    input_schema: Dict[str, Any]
    output_schema: Dict[str, Any]
    created_at: int


class MevInferRequest(BaseModel):
    inputs: Dict[str, Any]


class MevDeploymentConfigCreate(BaseModel):
    id: Optional[str] = None
    deployment_id: Optional[str] = None
    release_id: str
    kind: str  # batch | live
    spark_profile: Dict[str, Any] = Field(default_factory=dict)
    replicas: Optional[int] = None
    cpu: Optional[float] = None
    gpu: Optional[float] = None


class MevDeploymentConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    project_id: str
    deployment_id: Optional[str] = None
    release_id: str
    kind: str
    spark_profile: Dict[str, Any]
    replicas: Optional[int] = None
    cpu: Optional[float] = None
    gpu: Optional[float] = None
    created_at: int


# ---------------------------------------------------------------------------
# Router + helpers
# ---------------------------------------------------------------------------

router = APIRouter(tags=["modeling-evaluation"])


def _now() -> int:
    return int(time.time())


def _audit(db: Session, event_type: str, subject_type: str, subject_id: str,
           payload: Dict[str, Any], actor: str = "system") -> None:
    db.add(models_action.AuditLog(
        id=uuid.uuid4().hex, actor=actor, event_type=event_type,
        subject_type=subject_type, subject_id=subject_id, payload=payload,
    ))


def _get_objective(db: Session, objective_id: str, principal: Principal, permission: str = "view") -> ModelingObjective:
    obj = db.query(ModelingObjective).filter(ModelingObjective.id == objective_id).first()
    if not obj:
        raise HTTPException(status_code=404, detail=f"ModelingObjective '{objective_id}' not found")
    tenancy.assert_project_permission(db, principal, obj.project_id, permission)
    return obj


def _get_submission(db: Session, submission_id: str, principal: Principal, permission: str = "view") -> ModelSubmission:
    sub = db.query(ModelSubmission).filter(ModelSubmission.id == submission_id).first()
    if not sub:
        raise HTTPException(status_code=404, detail=f"ModelSubmission '{submission_id}' not found")
    tenancy.assert_project_permission(db, principal, sub.project_id, permission)
    objective = db.get(ModelingObjective, sub.objective_id)
    if not objective or objective.project_id != sub.project_id:
        raise HTTPException(status_code=409, detail="Submission project ownership is inconsistent")
    return sub


def _get_eval_dataset(db: Session, eval_dataset_id: str, principal: Principal, permission: str = "view") -> MevEvalDataset:
    row = db.get(MevEvalDataset, eval_dataset_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"MevEvalDataset '{eval_dataset_id}' not found")
    tenancy.assert_project_permission(db, principal, row.project_id, permission)
    return row


def _get_release(db: Session, release_id: str, principal: Principal, permission: str = "view") -> MevRelease:
    row = db.get(MevRelease, release_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"MevRelease '{release_id}' not found")
    tenancy.assert_project_permission(db, principal, row.project_id, permission)
    return row


def _assert_asset_project(db: Session, asset_id: Optional[str], project_id: str) -> None:
    if not asset_id:
        return
    asset = db.get(models.DataAsset, asset_id)
    if asset and semantic_scope.asset_project(asset) != project_id:
        raise HTTPException(status_code=409, detail="Dataset belongs to a different project")


def _compare(value: float, operator: str, threshold: float) -> bool:
    if operator == ">":
        return value > threshold
    if operator == ">=":
        return value >= threshold
    if operator == "<":
        return value < threshold
    if operator == "<=":
        return value <= threshold
    if operator == "==":
        return value == threshold
    if operator == "!=":
        return value != threshold
    raise HTTPException(status_code=422, detail=f"Unknown operator '{operator}'")


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

@router.post("/modeling/objectives/{objective_id}/checks", response_model=MevCheckRead)
def create_check(objective_id: str, body: MevCheckCreate,
                 principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    objective = _get_objective(db, objective_id, principal, "edit")
    if body.check_type not in VALID_CHECK_TYPES:
        raise HTTPException(status_code=422, detail=f"check_type must be one of {sorted(VALID_CHECK_TYPES)}")
    if body.check_type == "automatic":
        if not body.metric or not body.operator or body.threshold is None:
            raise HTTPException(status_code=422,
                                detail="automatic check requires metric, operator, and threshold")
        if body.operator not in VALID_OPERATORS:
            raise HTTPException(status_code=422, detail=f"operator must be one of {sorted(VALID_OPERATORS)}")
    cid = body.id or uuid.uuid4().hex
    if db.query(MevCheck).filter(MevCheck.id == cid).first():
        raise HTTPException(status_code=400, detail="MevCheck already exists")
    row = MevCheck(
        id=cid, project_id=objective.project_id, objective_id=objective_id, name=body.name, check_type=body.check_type,
        metric=body.metric, operator=body.operator, threshold=body.threshold, created_at=_now(),
    )
    db.add(row)
    _audit(db, "modeling.check.created", "mev_check", cid,
           {"objective_id": objective_id, "check_type": body.check_type, "project_id": objective.project_id}, principal.id)
    db.commit()
    db.refresh(row)
    return row


@router.get("/modeling/objectives/{objective_id}/checks", response_model=List[MevCheckRead])
def list_checks(objective_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    objective = _get_objective(db, objective_id, principal)
    return db.query(MevCheck).filter(MevCheck.objective_id == objective_id, MevCheck.project_id == objective.project_id).all()


def _objective_checks(db: Session, submission: ModelSubmission) -> List[MevCheck]:
    return db.query(MevCheck).filter(MevCheck.objective_id == submission.objective_id,
                                     MevCheck.project_id == submission.project_id).all()


# A check named for one spelling of ROC AUC is judged by the other when only that one was
# measured: training stored "auc", evaluation on data reports "roc_auc".
_METRIC_ALIASES = {"auc": "roc_auc", "roc_auc": "auc"}

# The comment an automatic check's pending result carries while the submission has no
# measured metrics. The result's status stays "pending" (VALID_CHECK_STATUS): not evaluated.
NOT_EVALUATED = "not evaluated: only placeholder metrics; evaluate the submission on data"


def _measured_value(measured: Dict[str, Any], metric: Optional[str]) -> Any:
    if metric in measured:
        return measured[metric]
    return measured.get(_METRIC_ALIASES.get(metric or ""))


def _automatic_outcome(chk: MevCheck, measured: Optional[Dict[str, Any]]) -> Tuple[str, str, Optional[int]]:
    """(status, comment, decided_at) of an automatic check on what was measured.

    With no measured metrics the check is not evaluated: it stays "pending" with
    `NOT_EVALUATED` as its comment and no decision time, and blocks release like a pending
    manual check, because placeholder metrics can neither pass nor fail a gate (R9, D5).
    With measured metrics it is "approved" or "rejected" by the measured value; a metric the
    evaluation did not report cannot satisfy the gate and rejects.
    """
    if measured is None:
        return "pending", NOT_EVALUATED, None
    metric_val = _measured_value(measured, chk.metric)
    if metric_val is None or isinstance(metric_val, (dict, list)):
        status = "rejected"  # missing metric cannot satisfy the gate
    else:
        status = "approved" if _compare(float(metric_val), chk.operator, float(chk.threshold)) else "rejected"
    return status, f"auto (measured): {chk.metric}={metric_val} {chk.operator} {chk.threshold}", _now()


def _evaluate_submission_checks(db: Session, submission: ModelSubmission,
                                checks: Optional[List[MevCheck]] = None) -> List[MevCheckResult]:
    """
    Materialize check results for a submission. Manual checks start pending. Automatic checks
    judge the submission's measured metrics (`modeling.measured_metrics`) against
    threshold/operator -> approved/rejected; with only placeholder metrics they stay pending
    (`_automatic_outcome`). One result per (submission, check): a manual result, or an
    automatic one a person decided, is reused as it is; an automatic result the system
    decided is judged again on the latest measurement and updated in place, so a new
    evaluation on data (or one made after the result) is what the gate reads. A caller that
    already loaded the objective's checks passes them, so they are not read twice.
    """
    if checks is None:
        checks = _objective_checks(db, submission)
    results: List[MevCheckResult] = []
    measured = modeling.measured_metrics(submission)
    for chk in checks:
        existing = db.query(MevCheckResult).filter(
            MevCheckResult.submission_id == submission.id,
            MevCheckResult.check_id == chk.id,
        ).first()
        if chk.check_type == "automatic":
            if existing and existing.reviewer not in (None, "system"):
                results.append(existing)  # a person's decision stands
                continue
            status, comment, decided_at = _automatic_outcome(chk, measured)
            if existing:
                if (existing.status, existing.comment, existing.reviewer) != (status, comment, "system"):
                    existing.status, existing.comment, existing.decided_at = status, comment, decided_at
                    existing.reviewer = "system"
                results.append(existing)
                continue
            res = MevCheckResult(
                id=uuid.uuid4().hex, project_id=submission.project_id, submission_id=submission.id, check_id=chk.id,
                status=status, reviewer="system", comment=comment, decided_at=decided_at,
            )
        else:
            if existing:
                results.append(existing)
                continue
            res = MevCheckResult(
                id=uuid.uuid4().hex, project_id=submission.project_id, submission_id=submission.id, check_id=chk.id,
                status="pending", reviewer=None, comment=None, decided_at=None,
            )
        db.add(res)
        results.append(res)
    db.commit()
    for r in results:
        db.refresh(r)
    return results


@router.post("/modeling/submissions/{submission_id}/evaluate-checks",
             response_model=List[MevCheckResultRead])
def evaluate_checks(submission_id: str, principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    sub = _get_submission(db, submission_id, principal, "execute")
    return _evaluate_submission_checks(db, sub)


@router.get("/modeling/submissions/{submission_id}/check-results",
            response_model=List[MevCheckResultRead])
def list_check_results(submission_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    sub = _get_submission(db, submission_id, principal)
    return db.query(MevCheckResult).filter(MevCheckResult.submission_id == submission_id,
                                           MevCheckResult.project_id == sub.project_id).all()


@router.post("/modeling/submissions/{submission_id}/check-results",
             response_model=MevCheckResultRead)
def decide_check_result(submission_id: str, body: MevCheckDecision,
                        principal: Principal = Depends(require_permission("approve")), db: Session = Depends(get_db)):
    body = body.model_copy(update={"reviewer": production_auth.acting_as(principal, body.reviewer)})
    sub = _get_submission(db, submission_id, principal, "approve")
    if body.status not in {"approved", "rejected"}:
        raise HTTPException(status_code=422, detail="status must be 'approved' or 'rejected'")
    chk = db.query(MevCheck).filter(MevCheck.id == body.check_id).first()
    if not chk or chk.project_id != sub.project_id or chk.objective_id != sub.objective_id:
        raise HTTPException(status_code=404, detail=f"MevCheck '{body.check_id}' not found")
    res = db.query(MevCheckResult).filter(
        MevCheckResult.submission_id == submission_id,
        MevCheckResult.check_id == body.check_id,
    ).first()
    if not res:
        res = MevCheckResult(
            id=uuid.uuid4().hex, project_id=sub.project_id, submission_id=submission_id, check_id=body.check_id,
            status=body.status,
        )
        db.add(res)
    res.status = body.status
    res.reviewer = body.reviewer or "system"
    res.comment = body.comment
    res.decided_at = _now()
    _audit(db, "modeling.check_result.decided", "mev_check_result", res.id,
           {"submission_id": submission_id, "check_id": body.check_id, "status": body.status,
            "project_id": sub.project_id}, principal.id)
    db.commit()
    db.refresh(res)
    return res


def _release_eligibility(db: Session, submission: ModelSubmission) -> Dict[str, Any]:
    """
    A submission is release-eligible iff no check is rejected, all manual checks are approved,
    and no automatic check is pending. An automatic check is pending while the submission has
    only placeholder metrics (`pending_automatic_checks`); evaluating it on data decides it.
    `metrics_source` says which the automatic checks judged: "measured" or "placeholder".
    Ensures check results exist (materializes automatic ones) before judging.
    """
    # The checks are read once. What judging needs from them is taken before the evaluation
    # commits: after the commit each check would load again (audit_suite_cost counted the
    # second read of the objective's checks on every route that asks the gate).
    submission_id, project_id = submission.id, submission.project_id
    source = modeling.METRICS_MEASURED if modeling.measured_metrics(submission) is not None else modeling.METRICS_PLACEHOLDER
    checks = _objective_checks(db, submission)
    kinds = {check.id: check.check_type for check in checks}
    _evaluate_submission_checks(db, submission, checks)
    results = db.query(MevCheckResult).filter(
        MevCheckResult.submission_id == submission_id,
        MevCheckResult.project_id == project_id).all()
    rejected = [r.check_id for r in results if r.status == "rejected"]
    pending_manual = [
        r.check_id for r in results
        if r.status == "pending" and kinds.get(r.check_id) == "manual"
    ]
    pending_automatic = [
        r.check_id for r in results
        if r.status == "pending" and kinds.get(r.check_id) == "automatic"
    ]
    eligible = not rejected and not pending_manual and not pending_automatic
    return {"eligible": eligible, "rejected_checks": rejected, "pending_manual_checks": pending_manual,
            "pending_automatic_checks": pending_automatic, "metrics_source": source}


@router.get("/modeling/submissions/{submission_id}/release-eligibility")
def get_release_eligibility(submission_id: str, principal: Principal = Depends(require_permission("view")),
                            db: Session = Depends(get_db)) -> Dict[str, Any]:
    sub = _get_submission(db, submission_id, principal)
    return _release_eligibility(db, sub)


# ---------------------------------------------------------------------------
# Releases
# ---------------------------------------------------------------------------

@router.post("/modeling/objectives/{objective_id}/releases", response_model=MevReleaseRead)
def create_release(objective_id: str, body: MevReleaseCreate,
                   principal: Principal = Depends(require_permission("publish")), db: Session = Depends(get_db)):
    objective = _get_objective(db, objective_id, principal, "publish")
    if body.environment not in VALID_ENVIRONMENTS:
        raise HTTPException(status_code=422, detail=f"environment must be one of {sorted(VALID_ENVIRONMENTS)}")
    sub = db.query(ModelSubmission).filter(
        ModelSubmission.id == body.submission_id,
        ModelSubmission.objective_id == objective_id,
        ModelSubmission.project_id == objective.project_id,
    ).first()
    if not sub:
        raise HTTPException(status_code=404,
                            detail=f"ModelSubmission '{body.submission_id}' not found for objective")
    elig = _release_eligibility(db, sub)
    if not elig["eligible"]:
        raise HTTPException(status_code=422, detail={
            "error": "submission not release-eligible",
            "rejected_checks": elig["rejected_checks"],
            "pending_manual_checks": elig["pending_manual_checks"],
            "pending_automatic_checks": elig["pending_automatic_checks"],
        })
    rid = body.id or uuid.uuid4().hex
    if db.query(MevRelease).filter(MevRelease.id == rid).first():
        raise HTTPException(status_code=400, detail="MevRelease already exists")
    row = MevRelease(
        id=rid, project_id=objective.project_id, objective_id=objective_id, submission_id=body.submission_id,
        version=body.version, environment=body.environment, notes=body.notes, created_at=_now(),
    )
    db.add(row)
    # Reconcile with the base modeling lifecycle: a versioned release marks the
    # underlying submission as released, so the base /modeling/deployments gate
    # (which checks ModelSubmission.released) agrees with the release record.
    if hasattr(sub, "released"):
        sub.released = True
    _audit(db, "modeling.release.created", "mev_release", rid,
           {"objective_id": objective_id, "submission_id": body.submission_id,
            "environment": body.environment, "project_id": objective.project_id}, principal.id)
    db.commit()
    db.refresh(row)
    return row


@router.get("/modeling/objectives/{objective_id}/releases", response_model=List[MevReleaseRead])
def list_releases(objective_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    objective = _get_objective(db, objective_id, principal)
    return db.query(MevRelease).filter(
        MevRelease.objective_id == objective_id, MevRelease.project_id == objective.project_id).order_by(MevRelease.created_at.desc()).all()


@router.post("/modeling/releases/{release_id}/promote", response_model=MevReleaseRead)
def promote_release(release_id: str, principal: Principal = Depends(require_permission("publish")), db: Session = Depends(get_db)):
    """
    Promote explicitly re-points a release's environment to 'production'. It does NOT silently
    rebind any deployment config; deployment configs bind to a specific release_id (re-point
    those explicitly via a new deployment config if desired).
    """
    row = _get_release(db, release_id, principal, "publish")
    row.environment = "production"
    _audit(db, "modeling.release.promoted", "mev_release", release_id,
           {"environment": "production", "project_id": row.project_id}, principal.id)
    db.commit()
    db.refresh(row)
    return row


# ---------------------------------------------------------------------------
# Evaluation datasets / subsets
# ---------------------------------------------------------------------------

@router.post("/modeling/objectives/{objective_id}/eval-datasets", response_model=MevEvalDatasetRead)
def create_eval_dataset(objective_id: str, body: MevEvalDatasetCreate,
                        principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    objective = _get_objective(db, objective_id, principal, "edit")
    _assert_asset_project(db, body.asset_id, objective.project_id)
    did = body.id or uuid.uuid4().hex
    if db.query(MevEvalDataset).filter(MevEvalDataset.id == did).first():
        raise HTTPException(status_code=400, detail="MevEvalDataset already exists")
    row = MevEvalDataset(
        id=did, project_id=objective.project_id, objective_id=objective_id, asset_id=body.asset_id,
        display_name=body.display_name, created_at=_now(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.get("/modeling/objectives/{objective_id}/eval-datasets",
            response_model=List[MevEvalDatasetRead])
def list_eval_datasets(objective_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    objective = _get_objective(db, objective_id, principal)
    return db.query(MevEvalDataset).filter(MevEvalDataset.objective_id == objective_id,
                                           MevEvalDataset.project_id == objective.project_id).all()


@router.post("/modeling/eval-datasets/{eval_dataset_id}/subsets", response_model=MevEvalSubsetRead)
def create_eval_subset(eval_dataset_id: str, body: MevEvalSubsetCreate,
                       principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    ds = _get_eval_dataset(db, eval_dataset_id, principal, "edit")
    sid = body.id or uuid.uuid4().hex
    if db.query(MevEvalSubset).filter(MevEvalSubset.id == sid).first():
        raise HTTPException(status_code=400, detail="MevEvalSubset already exists")
    row = MevEvalSubset(
        id=sid, project_id=ds.project_id, eval_dataset_id=eval_dataset_id, name=body.name,
        filter_column=body.filter_column, filter_values=body.filter_values, created_at=_now(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.get("/modeling/eval-datasets/{eval_dataset_id}/subsets",
            response_model=List[MevEvalSubsetRead])
def list_eval_subsets(eval_dataset_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    ds = _get_eval_dataset(db, eval_dataset_id, principal)
    return db.query(MevEvalSubset).filter(MevEvalSubset.eval_dataset_id == eval_dataset_id,
                                          MevEvalSubset.project_id == ds.project_id).all()


# ---------------------------------------------------------------------------
# Deterministic evaluation metric helpers
# ---------------------------------------------------------------------------

def _regression_metrics(preds: List[float], actuals: List[float]) -> Dict[str, Any]:
    n = len(actuals)
    if n == 0:
        raise HTTPException(status_code=422, detail="no rows to evaluate")
    abs_err = [abs(p - a) for p, a in zip(preds, actuals)]
    sq_err = [(p - a) ** 2 for p, a in zip(preds, actuals)]
    mae = sum(abs_err) / n
    rmse = math.sqrt(sum(sq_err) / n)
    mean_actual = sum(actuals) / n
    ss_tot = sum((a - mean_actual) ** 2 for a in actuals)
    ss_res = sum(sq_err)
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot != 0 else 0.0
    out: Dict[str, Any] = {
        "count": n,
        "mae": round(mae, 6),
        "rmse": round(rmse, 6),
        "r2": round(r2, 6),
    }
    # MAPE only if no zero actuals (per brief)
    if all(a != 0 for a in actuals):
        mape = sum(abs((a - p) / a) for p, a in zip(preds, actuals)) / n
        out["mape"] = round(mape, 6)
    return out


_WHOLE_NUMBER = re.compile(r"^[+-]?\d+(?:\.0*)?$")


def _label(value: Any) -> Any:
    """One spelling per label, so the binary test, the positive class and the multiclass keys agree.

    Strings are stripped and lower-cased; booleans become "true"/"false"; a whole number, as a
    float (2.0) or a numeric string ("2", "2.0", " 1.0 "), becomes that int. So 1, 1.0, "1",
    "1.0", True and "TRUE" are one label, and 2 and 2.0 are one class.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if _WHOLE_NUMBER.match(text):
            return int(float(text))
        return text
    return value


# After `_label`: 0/1 and true/false. Other two-valued text labels ("yes"/"no") are scored as
# classes by exact match (macro averaging), since nothing says which of the two is positive.
_BINARY_LABELS = {0, 1, "true", "false"}
_POSITIVE_LABELS = {1, "true"}


def _binary_coded(values: List[Any]) -> bool:
    return all(_label(v) in _BINARY_LABELS for v in values)


def _multiclass_metrics(preds: List[Any], actuals: List[Any]) -> Dict[str, Any]:
    """Exact-match accuracy and macro-averaged precision, recall and F1 over the labels seen.

    Used when the labels are not 0/1: the binary path counted every label that is not 1 as
    the negative class, so "yes"/"no" targets scored a perfect accuracy whatever was predicted.
    Labels are compared after `_label`, so 2 and 2.0, or "Gold" and "gold ", are one class.
    """
    n = len(actuals)
    key = lambda v: json.dumps(_label(v), sort_keys=True, default=str)  # noqa: E731
    p = [key(x) for x in preds]
    a = [key(x) for x in actuals]
    labels = sorted(set(a) | set(p))
    precisions, recalls, f1s = [], [], []
    for label in labels:
        tp = sum(1 for pi, ai in zip(p, a) if pi == label and ai == label)
        fp = sum(1 for pi, ai in zip(p, a) if pi == label and ai != label)
        fn = sum(1 for pi, ai in zip(p, a) if pi != label and ai == label)
        precision = tp / (tp + fp) if (tp + fp) else 0.0
        recall = tp / (tp + fn) if (tp + fn) else 0.0
        precisions.append(precision)
        recalls.append(recall)
        f1s.append((2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0)
    k = len(labels)
    return {
        "count": n,
        "accuracy": round(sum(1 for pi, ai in zip(p, a) if pi == ai) / n, 6),
        "precision": round(sum(precisions) / k, 6),
        "recall": round(sum(recalls) / k, 6),
        "f1": round(sum(f1s) / k, 6),
        "averaging": "macro",
        "label_count": k,
    }


def _binary_classification_metrics(preds: List[Any], actuals: List[Any],
                                   probability: Optional[List[float]] = None) -> Dict[str, Any]:
    n = len(actuals)
    if n == 0:
        raise HTTPException(status_code=422, detail="no rows to evaluate")
    if not _binary_coded(list(preds) + list(actuals)):
        return _multiclass_metrics(preds, actuals)
    # 1, 1.0, "1", "1.0", True and "true" (any case or spacing) are the positive class.
    def _pos(v: Any) -> int:
        return 1 if _label(v) in _POSITIVE_LABELS else 0
    p = [_pos(x) for x in preds]
    a = [_pos(x) for x in actuals]
    tp = sum(1 for pi, ai in zip(p, a) if pi == 1 and ai == 1)
    tn = sum(1 for pi, ai in zip(p, a) if pi == 0 and ai == 0)
    fp = sum(1 for pi, ai in zip(p, a) if pi == 1 and ai == 0)
    fn = sum(1 for pi, ai in zip(p, a) if pi == 0 and ai == 1)
    accuracy = (tp + tn) / n
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    out: Dict[str, Any] = {
        "count": n,
        "accuracy": round(accuracy, 6),
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "f1": round(f1, 6),
        "confusion_matrix": {"tp": tp, "tn": tn, "fp": fp, "fn": fn},
    }
    if probability is not None and len(probability) == n:
        out["roc_auc"] = round(_roc_auc(a, probability), 6)
    return out


def _roc_auc(actual: List[int], scores: List[float]) -> float:
    """
    Deterministic ROC AUC via the Mann-Whitney U statistic (rank-based), with tie handling.
    """
    pos = [s for s, y in zip(scores, actual) if y == 1]
    neg = [s for s, y in zip(scores, actual) if y == 0]
    if not pos or not neg:
        return 0.0
    # Average ranks (1-based) over all scores, ties share the mean rank.
    paired = sorted(zip(scores, range(len(scores))), key=lambda t: t[0])
    ranks = [0.0] * len(scores)
    i = 0
    while i < len(paired):
        j = i
        while j + 1 < len(paired) and paired[j + 1][0] == paired[i][0]:
            j += 1
        avg_rank = (i + 1 + j + 1) / 2.0  # mean of 1-based ranks in the tie block
        for k in range(i, j + 1):
            ranks[paired[k][1]] = avg_rank
        i = j + 1
    sum_ranks_pos = sum(r for r, y in zip(ranks, actual) if y == 1)
    n_pos, n_neg = len(pos), len(neg)
    auc = (sum_ranks_pos - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)
    return auc


def _compute_metrics(problem_type: str, preds: List[Any], actuals: List[Any],
                     probability: Optional[List[float]]) -> Dict[str, Any]:
    if problem_type == "regression":
        return _regression_metrics([float(x) for x in preds], [float(x) for x in actuals])
    return _binary_classification_metrics(preds, actuals, probability)


@router.post("/modeling/objectives/{objective_id}/evaluate")
def evaluate(objective_id: str, body: MevEvaluateRequest,
             principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)) -> Dict[str, Any]:
    objective = _get_objective(db, objective_id, principal, "execute")
    sub = db.query(ModelSubmission).filter(
        ModelSubmission.id == body.submission_id,
        ModelSubmission.objective_id == objective_id,
        ModelSubmission.project_id == objective.project_id,
    ).first()
    if not sub:
        raise HTTPException(status_code=404,
                            detail=f"ModelSubmission '{body.submission_id}' not found for objective")
    ds = db.query(MevEvalDataset).filter(
        MevEvalDataset.id == body.eval_dataset_id,
        MevEvalDataset.objective_id == objective_id,
        MevEvalDataset.project_id == objective.project_id,
    ).first()
    if not ds:
        raise HTTPException(status_code=404,
                            detail=f"MevEvalDataset '{body.eval_dataset_id}' not found for objective")
    if (body.predictions is None) != (body.actuals is None):
        raise HTTPException(status_code=422, detail="give predictions and actuals together, or neither to score the evaluation dataset")
    if body.predictions is None:
        predictions, actuals, rows, probability = _score_eval_dataset(db, objective, ds, sub)
        predictions_source = "server"
    else:
        # Predictions the caller sends are measured by no one but the caller, and the gate judges
        # what is stored here: sending them takes the right to approve a check (review of D5),
        # where scoring the evaluation dataset takes only the right to run one.
        if not principal.allows("approve"):
            raise HTTPException(status_code=403, detail="Permission 'approve' is required to evaluate on predictions you send")
        tenancy.assert_project_permission(db, principal, objective.project_id, "approve")
        predictions, actuals, rows = list(body.predictions), list(body.actuals or []), body.rows or []
        probability, predictions_source = body.probability, "request"
    if len(predictions) != len(actuals):
        raise HTTPException(status_code=422, detail="predictions and actuals must be the same length")
    if not predictions:
        raise HTTPException(status_code=422, detail="no rows to evaluate")

    overall = _compute_metrics(objective.problem_type, predictions, actuals, probability)

    # Per-subset (fairness slice) metrics: filter rows where filter_column value in filter_values.
    subset_metrics: Dict[str, Any] = {}
    subsets = db.query(MevEvalSubset).filter(
        MevEvalSubset.eval_dataset_id == body.eval_dataset_id).all()
    for ss in subsets:
        if not rows:
            subset_metrics[ss.name] = {"count": 0, "note": "no per-row attributes supplied"}
            continue
        idxs = [i for i, r in enumerate(rows)
                if i < len(predictions) and isinstance(r, dict) and r.get(ss.filter_column) in ss.filter_values]
        if not idxs:
            subset_metrics[ss.name] = {"count": 0}
            continue
        s_preds = [predictions[i] for i in idxs]
        s_actuals = [actuals[i] for i in idxs]
        s_prob = ([probability[i] for i in idxs]
                  if probability is not None and len(probability) == len(predictions)
                  else None)
        subset_metrics[ss.name] = _compute_metrics(
            objective.problem_type, s_preds, s_actuals, s_prob)

    # Stored on the submission (D5, plan P7): the release gate's automatic checks judge the
    # latest evaluation, not the placeholders training made. `metrics` is left as it was.
    evaluated_at = _now()
    evaluation = {
        "metrics_source": modeling.METRICS_MEASURED,
        "metrics": overall,
        "subset_metrics": subset_metrics,
        "eval_dataset_id": body.eval_dataset_id,
        "eval_asset_id": ds.asset_id,
        "row_count": len(predictions),
        "predictions_source": predictions_source,
        "evaluated_at": evaluated_at,
        "evaluated_by": principal.id,
    }
    sub.measured_evaluation = evaluation
    _audit(db, "modeling.evaluation.run", "model_submission", body.submission_id,
           {"objective_id": objective_id, "eval_dataset_id": body.eval_dataset_id,
            "project_id": objective.project_id, "metrics_source": modeling.METRICS_MEASURED,
            "metrics": overall, "row_count": len(predictions),
            "predictions_source": predictions_source}, principal.id)
    db.commit()
    # Judge the automatic checks on the new measurement now, so the results the Gates tab
    # lists agree with the gate without another call.
    check_results = [{"check_id": r.check_id, "status": r.status}
                     for r in _evaluate_submission_checks(db, sub)]
    return {
        "submission_id": body.submission_id,
        "eval_dataset_id": body.eval_dataset_id,
        "problem_type": objective.problem_type,
        "metrics": overall,
        "subset_metrics": subset_metrics,
        "metrics_source": modeling.METRICS_MEASURED,
        "stored": True,
        "row_count": len(predictions),
        "predictions_source": predictions_source,
        "evaluated_at": evaluated_at,
        "check_results": check_results,
    }


def _score_eval_dataset(db: Session, objective: ModelingObjective, ds: MevEvalDataset,
                        submission: ModelSubmission) -> Tuple[List[Any], List[Any], List[Dict[str, Any]], Optional[List[float]]]:
    """Predictions, actuals, rows and positive-class scores for an evaluation dataset scored by the server.

    The records come from the dataset's asset; each row with a value in the objective's
    target field is scored by the submission's own model (plan A4) -- its local fit or its
    endpoint, the same adapter its deployments use -- so two models score differently on one
    dataset. A submission that declares no model is scored by the deterministic stand-in.
    """
    if not ds.asset_id:
        raise HTTPException(status_code=422, detail="the evaluation dataset names no asset to score; send predictions and actuals")
    asset = db.get(models.DataAsset, ds.asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail=f"DataAsset '{ds.asset_id}' not found")
    if semantic_scope.asset_project(asset) != objective.project_id:
        raise HTTPException(status_code=409, detail="Dataset belongs to a different project")
    target = objective.target_field
    rows = [dict(row) for row in (asset.records or []) if isinstance(row, dict) and row.get(target) is not None]
    if not rows:
        raise HTTPException(status_code=422, detail=f"no rows with a value for '{target}' to evaluate")
    predicted = modeling._predict(rows, objective, submission)
    return predicted.predictions, [row[target] for row in rows], rows, predicted.scores


# ---------------------------------------------------------------------------
# Experiments
# ---------------------------------------------------------------------------

@router.post("/modeling/submissions/{submission_id}/experiments", response_model=MevExperimentRead)
def create_experiment(submission_id: str, body: MevExperimentCreate,
                      principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)):
    submission = _get_submission(db, submission_id, principal, "execute")
    eid = body.id or uuid.uuid4().hex
    if db.query(MevExperiment).filter(MevExperiment.id == eid).first():
        raise HTTPException(status_code=400, detail="MevExperiment already exists")
    row = MevExperiment(
        id=eid, project_id=submission.project_id, submission_id=submission_id, hyperparameters=body.hyperparameters,
        metrics=body.metrics, artifacts=body.artifacts, created_at=_now(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.get("/modeling/submissions/{submission_id}/experiments",
            response_model=List[MevExperimentRead])
def list_experiments(submission_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    submission = _get_submission(db, submission_id, principal)
    return db.query(MevExperiment).filter(
        MevExperiment.submission_id == submission_id,
        MevExperiment.project_id == submission.project_id).order_by(MevExperiment.created_at).all()


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------

@router.post("/modeling/submissions/{submission_id}/adapter", response_model=MevAdapterRead)
def create_adapter(submission_id: str, body: MevAdapterCreate,
                   principal: Principal = Depends(require_permission("edit")), db: Session = Depends(get_db)):
    submission = _get_submission(db, submission_id, principal, "edit")
    aid = body.id or uuid.uuid4().hex
    if db.query(MevAdapter).filter(MevAdapter.id == aid).first():
        raise HTTPException(status_code=400, detail="MevAdapter already exists")
    row = MevAdapter(
        id=aid, project_id=submission.project_id, submission_id=submission_id, input_schema=body.input_schema,
        output_schema=body.output_schema, created_at=_now(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.get("/modeling/submissions/{submission_id}/adapter", response_model=MevAdapterRead)
def get_adapter(submission_id: str, principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    submission = _get_submission(db, submission_id, principal)
    row = db.query(MevAdapter).filter(MevAdapter.submission_id == submission_id,
                                      MevAdapter.project_id == submission.project_id).order_by(
        MevAdapter.created_at.desc()).first()
    if not row or row.project_id != submission.project_id:
        raise HTTPException(status_code=404, detail="MevAdapter not found for submission")
    return row


def _type_ok(value: Any, type_name: str) -> bool:
    tn = (type_name or "").lower()
    if tn in ("string", "str", "text"):
        return isinstance(value, str)
    if tn in ("integer", "int"):
        return isinstance(value, int) and not isinstance(value, bool)
    if tn in ("double", "float", "number", "numeric"):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if tn in ("boolean", "bool"):
        return isinstance(value, bool)
    # unknown type: accept (permissive) but value must be present
    return True


@router.post("/modeling/submissions/{submission_id}/adapter/infer")
def adapter_infer(submission_id: str, body: MevInferRequest,
                  principal: Principal = Depends(require_permission("execute")), db: Session = Depends(get_db)) -> Dict[str, Any]:
    submission = _get_submission(db, submission_id, principal, "execute")
    adapter = db.query(MevAdapter).filter(MevAdapter.submission_id == submission_id,
                                          MevAdapter.project_id == submission.project_id).order_by(
        MevAdapter.created_at.desc()).first()
    if not adapter or adapter.project_id != submission.project_id:
        raise HTTPException(status_code=404, detail="MevAdapter not found for submission")
    input_schema = adapter.input_schema or {}
    missing = [k for k in input_schema if k not in body.inputs]
    if missing:
        raise HTTPException(status_code=422, detail={"missing_inputs": missing})
    type_errors = [k for k, t in input_schema.items() if not _type_ok(body.inputs[k], t)]
    if type_errors:
        raise HTTPException(status_code=422, detail={"type_errors": type_errors})
    # Deterministic output matching output_schema.
    output_schema = adapter.output_schema or {}
    outputs: Dict[str, Any] = {}
    for key, type_name in output_schema.items():
        tn = (type_name or "").lower()
        if tn in ("integer", "int"):
            outputs[key] = sum(int(v) for v in body.inputs.values() if isinstance(v, (int, float)) and not isinstance(v, bool))
        elif tn in ("double", "float", "number", "numeric"):
            nums = [float(v) for v in body.inputs.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
            outputs[key] = round(sum(nums) / len(nums), 6) if nums else 0.0
        elif tn in ("boolean", "bool"):
            outputs[key] = len(body.inputs) % 2 == 0
        else:
            outputs[key] = ":".join(str(body.inputs[k]) for k in sorted(body.inputs))
    return {"submission_id": submission_id, "outputs": outputs}


# ---------------------------------------------------------------------------
# Deployment configs (bound to a specific release)
# ---------------------------------------------------------------------------

@router.post("/modeling/deployment-configs", response_model=MevDeploymentConfigRead)
def create_deployment_config(body: MevDeploymentConfigCreate,
                             principal: Principal = Depends(require_permission("deploy")), db: Session = Depends(get_db)):
    if body.kind not in VALID_DEPLOY_KINDS:
        raise HTTPException(status_code=422, detail=f"kind must be one of {sorted(VALID_DEPLOY_KINDS)}")
    release = _get_release(db, body.release_id, principal, "deploy")
    if body.deployment_id:
        deployment = db.get(ModelDeployment, body.deployment_id)
        # Configs may reference an external deployment identifier. If it resolves
        # locally, enforce the governed project boundary.
        if deployment and deployment.project_id != release.project_id:
            raise HTTPException(status_code=409, detail="Deployment belongs to a different project")
    cid = body.id or uuid.uuid4().hex
    if db.query(MevDeploymentConfig).filter(MevDeploymentConfig.id == cid).first():
        raise HTTPException(status_code=400, detail="MevDeploymentConfig already exists")
    if body.kind == "live" and body.replicas is None:
        raise HTTPException(status_code=422, detail="live deployment config requires replicas")
    row = MevDeploymentConfig(
        id=cid, project_id=release.project_id, deployment_id=body.deployment_id, release_id=body.release_id, kind=body.kind,
        spark_profile=body.spark_profile, replicas=body.replicas, cpu=body.cpu, gpu=body.gpu,
        created_at=_now(),
    )
    db.add(row)
    _audit(db, "modeling.deployment_config.created", "mev_deployment_config", cid,
           {"release_id": body.release_id, "kind": body.kind, "project_id": release.project_id}, principal.id)
    db.commit()
    db.refresh(row)
    return row


@router.get("/modeling/deployment-configs", response_model=List[MevDeploymentConfigRead])
def list_deployment_configs(principal: Principal = Depends(require_permission("view")), db: Session = Depends(get_db)):
    projects = tenancy.accessible_project_ids(db, principal)
    query = db.query(MevDeploymentConfig)
    if projects is not None:
        query = query.filter(MevDeploymentConfig.project_id.in_(projects))
    return query.order_by(MevDeploymentConfig.created_at.desc()).all()


@router.post("/modeling/deployment-configs/{config_id}/query")
def query_deployment_config(config_id: str, body: MevInferRequest,
                            principal: Principal = Depends(require_permission("execute")),
                            db: Session = Depends(get_db)) -> Dict[str, Any]:
    """
    Validate query inputs against the adapter schema of the submission bound via the config's
    release, then return deterministic outputs.
    """
    cfg = db.query(MevDeploymentConfig).filter(MevDeploymentConfig.id == config_id).first()
    if not cfg:
        raise HTTPException(status_code=404, detail=f"MevDeploymentConfig '{config_id}' not found")
    tenancy.assert_project_permission(db, principal, cfg.project_id, "execute")
    release = db.query(MevRelease).filter(MevRelease.id == cfg.release_id).first()
    if not release or release.project_id != cfg.project_id:
        raise HTTPException(status_code=404, detail="Bound MevRelease not found")
    adapter = db.query(MevAdapter).filter(
        MevAdapter.submission_id == release.submission_id).order_by(
        MevAdapter.created_at.desc()).first()
    if not adapter or adapter.project_id != cfg.project_id:
        raise HTTPException(status_code=404, detail="MevAdapter not found for released submission")
    input_schema = adapter.input_schema or {}
    missing = [k for k in input_schema if k not in body.inputs]
    if missing:
        raise HTTPException(status_code=422, detail={"missing_inputs": missing})
    type_errors = [k for k, t in input_schema.items() if not _type_ok(body.inputs[k], t)]
    if type_errors:
        raise HTTPException(status_code=422, detail={"type_errors": type_errors})
    return {
        "config_id": config_id,
        "release_id": cfg.release_id,
        "submission_id": release.submission_id,
        "kind": cfg.kind,
        "validated": True,
        "echo": body.inputs,
    }
