"""Protect the real worker-loss rehearsal, evidence, and CI gate."""
import json
import re
from pathlib import Path


root = Path(__file__).resolve().parents[1]
rehearsal = (root / "oms/rehearse_pipeline_worker_recovery.py").read_text(encoding="utf-8")
harness = (root / "scripts/run-pipeline-worker-recovery.ps1").read_text(encoding="utf-8")
workflow = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
evidence = json.loads((root / "docs/pipeline-worker-recovery-evidence.json").read_text(encoding="utf-8"))

for requirement in (
    "pipeline.duckdb.deliver", "worker1.kill()", 'job["status"] == "QUEUED"',
    'event["event_type"] == "job.requeued"', 'len(claims) == 2',
    'len(snapshots) == 1', 'execution_fence_job_id',
):
    assert requirement in rehearsal, requirement
for requirement in ("postgres:16-alpine", "bitnamilegacy/minio@sha256:", "toxiproxy@sha256:", "alembic upgrade head"):
    assert requirement in harness, requirement
assert "Rehearse worker-process loss with independent S3 caches" in workflow
assert "rehearse_pipeline_worker_recovery.py" in workflow

assert evidence["status"] == "PASS"

# The head is asserted for shape and internal consistency, not for currency. R14:
# comparing it to a pinned literal made this a tripwire on the migration chain --
# every revision failed it, and the evidence being stale is not the same defect as
# the evidence being malformed. Staleness already has an owner that treats it as a
# reported ratchet rather than a broken build: audit_evidence_corpus.py reads every
# docs/*evidence*.json and reports CURRENT / STALE / UNPROVENANCED against the
# current head. What must hold here is that the file names a head at all, and that
# the head it declares is the one it says it observed -- a mismatch there means the
# harness measured a different database than it claims, which no staleness report
# would catch.
assert re.fullmatch(r"\d{4}_[a-z0-9_]+", evidence["provenance"]["migration_head"] or ""), \
    evidence["provenance"]["migration_head"]
assert evidence["provenance"]["observed_migration_head"] == evidence["provenance"]["migration_head"]
assert evidence["database"] == "postgresql"
assert evidence["storage"] == "s3-compatible"
assert evidence["failure"]["cache_files_before_kill"] >= 1
assert evidence["recovery"]["attempt"] == 2
assert evidence["recovery"]["claim_count"] == 2
assert evidence["recovery"]["replacement_cache_files"] == evidence["input"]["partitions"]
assert evidence["recovery"]["output_snapshot_count"] == 1
assert evidence["recovery"]["execution_fenced"] is True

print("Pipeline worker recovery contract verified: process loss, lease recovery, private caches, and one fenced output.")
