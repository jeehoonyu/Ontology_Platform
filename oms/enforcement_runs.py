"""Record when each enforcement check ran, so its silence stops reading as success.

Every gate in this repository records what it measured, at which head, and when.
No *check* recorded anything. `audit_evidence_corpus.py` printed "Ratchet held"
and exited 0 with no timestamp, no head, and no memory, so the question "when did
the query-bounds ratchet last hold?" had no answer anywhere.

That is the Tier B envelope's own argument one level up. A gate without
provenance cannot be shown to be stale, so it never expires. A check without
provenance cannot be shown to have stopped running, so its silence is
indistinguishable from its success -- which is exactly what happened here:
GitHub Actions never completed a run on this repository, fourteen attempts over
nineteen days, and nothing noticed because nothing was watching the watchers.

Scope is deliberately the auditors, not the harnesses. `verify_*` and
`benchmark_*` scripts already record their runs -- those records are called
evidence files, and they carry a migration head and a capture time. What had no
record was the code that judges them.

  python oms/audit_enforcement.py
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RUNS = REPO_ROOT / "docs" / "enforcement-runs.json"

# Each check this repository expects to run, and where it is supposed to run.
# A check absent from here is not audited; a check here that has never run is
# reported as NEVER, which is the state this file exists to make visible.
DECLARED: Dict[str, Dict[str, str]] = {
    "audit_evidence_corpus": {
        "purpose": "evidence without a migration head can never be shown stale",
        "runs_in": "suite",
    },
    "audit_extensibility": {
        "purpose": "the next object type must not cost more than the last",
        "runs_in": "suite",
    },
    "audit_latency_observations": {
        "purpose": "a latency gate is the worst of at least six runs, not one",
        "runs_in": "suite",
    },
    "audit_object_writes": {
        "purpose": "an object written outside the chokepoint can skip validation "
                   "and leave no history, so it is absent from every as-of read",
        "runs_in": "suite",
    },
    "audit_auth_coverage": {
        "purpose": "a mutating route with no permission of its own is gated only by "
                   "a middleware that returns early outside AUTH_MODE=oidc",
        "runs_in": "suite",
    },
    "audit_tenancy_scope": {
        "purpose": "a permission is a tier, not a tenancy check; a read that names "
                   "no project returns another tenant's rows to a correct-looking caller",
        "runs_in": "suite",
    },
    "audit_tenant_orphans": {
        "purpose": "a table that records no project cannot have its reads scoped, so "
                   "every route over it is cross-tenant by construction and no accessor "
                   "can be written to fix it",
        "runs_in": "suite",
    },
    "audit_caller_actor": {
        "purpose": "a name the caller typed, recorded as the one who acted, attributes a "
                   "grant, a review or a checkpoint pass to whoever the caller chose to name",
        "runs_in": "suite",
    },
    "audit_ratchet_motion": {
        "purpose": "a ceiling that has never fallen is a measurement nobody acted on, and "
                   "recording one is cheap enough to pass for progress by itself",
        "runs_in": "suite",
    },
    "audit_frontier": {
        "purpose": "a ratchet recorded and unowned is a number nobody is answerable "
                   "for; the backlog running dry looks like having nothing left to do",
        "runs_in": "suite",
    },
    "audit_query_bounds": {
        "purpose": "no read materializes an object type before filtering it",
        "runs_in": "suite",
    },
    "audit_request_cost": {
        "purpose": "no route runs one statement shape over and over",
        "runs_in": "suite",
    },
    "audit_snapshot_scope": {
        "purpose": "no snapshot collection is silently emptied by project scoping",
        "runs_in": "suite",
    },
    "audit_suite_cost": {
        "purpose": "no route, write included, repeats a statement shape more than its baseline",
        "runs_in": "on demand",
    },
    "audit_browser_evidence": {
        "purpose": "the browser suite ran against this commit's bundle and its coverage did not narrow",
        "runs_in": "on demand",
    },
    "audit_iteration_state": {
        "purpose": "every goal condition carries a state, every check runs where it says, every baseline is dated",
        "runs_in": "suite",
    },
    "audit_ui_states": {
        "purpose": "no new hand-written empty state, and every treatment declares its reason",
        "runs_in": "suite",
    },
    "audit_tier_a": {
        "purpose": "no Tier A sub-condition regresses from met",
        "runs_in": "suite",
    },
    "audit_route_payload": {
        "purpose": "no workspace route exceeds the bytes it costs a browser today",
        "runs_in": "suite",
    },
    "audit_style_scope": {
        "purpose": "no stylesheet class couples a second screen without being declared",
        "runs_in": "suite",
    },
    "audit_ui_primitives": {
        "purpose": "every shared primitive is used, and the reference matches the source",
        "runs_in": "suite",
    },
    "audit_route_cost": {
        "purpose": "no workspace route issues more requests on open than it does today",
        "runs_in": "suite",
    },
    "audit_drag_affordances": {
        "purpose": "every drag can also be done without dragging, and a browser test operates the alternative",
        "runs_in": "suite",
    },
    "audit_pane_layout": {
        "purpose": "the count of panes a person can move never falls",
        "runs_in": "suite",
    },
    "audit_inert_controls": {
        "purpose": "no control renders as a control while doing nothing",
        "runs_in": "suite",
    },
    "audit_table_truncation": {
        "purpose": "no screen shows part of a set without saying how much and letting the rest be reached",
        "runs_in": "suite",
    },
    "audit_movement_contract": {
        "purpose": "a move can be cancelled and taken back, or the gap is counted",
        "runs_in": "suite",
    },
    "audit_property_masking": {
        "purpose": "a route that reads objects consults the property mask, or is counted",
        "runs_in": "suite",
    },
    "audit_graph_editor": {
        "purpose": "the pipeline canvas's gap to the original's graph controls is a kept table",
        "runs_in": "suite",
    },
    "audit_style_tokens": {
        "purpose": "a var() nothing defines drops its whole declaration, and a raw colour is "
                   "one more value outside the table the look goal adopts",
        "runs_in": "suite",
    },
    "audit_route_coverage": {
        "purpose": "typed routes stay reachable through /api/v1",
        "runs_in": "suite",
    },
    "validate_docs_conformance": {
        "purpose": "documentation states what the product actually does",
        "runs_in": "suite",
    },
    "validate_schema_freeze": {
        "purpose": "a migration cannot land while a pilot window is collecting",
        "runs_in": "suite",
    },
    "validate_tier_b_evidence": {
        "purpose": "every Tier B gate is current, provenanced and threshold-checked",
        "runs_in": "suite",
    },
    "audit_check_coverage": {
        "purpose": "every check-shaped script is declared and has a home",
        "runs_in": "suite",
    },
    "audit_dependency_provenance": {
        "purpose": "evidence names the dependency set that produced it",
        "runs_in": "suite",
    },
    "validate_external_evaluations": {
        "purpose": "external evaluator submissions carry their own provenance",
        "runs_in": "suite",
    },
}

CURRENT, STALE, NEVER = "CURRENT", "STALE", "NEVER"


def _environment() -> str:
    """Where this process is running, as far as it can tell.

    Recorded because "it passes on my machine" and "it passes in CI" are
    different claims, and for nineteen days this repository could only ever have
    made the first one.
    """
    if os.getenv("GITHUB_ACTIONS", "").strip().lower() == "true":
        return "ci"
    return "local"


def load(runs_file: Optional[Path] = None) -> Dict[str, Any]:
    path = Path(runs_file) if runs_file else DEFAULT_RUNS
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        # An unreadable record is not a run. Treating it as one would be the
        # same mistake as trusting an unparseable evidence file.
        return {}
    return payload if isinstance(payload, dict) else {}


def record(check: str, *, verdict: str, head: Optional[str] = None,
           runs_file: Optional[Path] = None, at: Optional[int] = None) -> Dict[str, Any]:
    """Store this check's latest run.

    Latest rather than append-only, deliberately. The chaos and durability
    journals append because each rehearsal is separate evidence; here the
    question is only "when did this last run", and an append-only file would add
    a line to every diff on every local invocation. One entry per check keeps the
    record honest without making it noise.
    """
    if check not in DECLARED:
        raise ValueError(f"undeclared enforcement check {check!r}; add it to DECLARED")
    if head is None:
        from tier_b_evidence import current_head

        head = current_head()
    path = Path(runs_file) if runs_file else DEFAULT_RUNS
    runs = load(path)
    runs[check] = {
        "verdict": verdict,
        "migration_head": head,
        "at": int(time.time()) if at is None else int(at),
        "environment": _environment(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(runs, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return runs[check]


def classify(runs: Dict[str, Any], head: str) -> Dict[str, Dict[str, Any]]:
    """CURRENT, STALE or NEVER for every declared check."""
    report: Dict[str, Dict[str, Any]] = {}
    for check, declaration in sorted(DECLARED.items()):
        entry = runs.get(check)
        if not isinstance(entry, dict) or not entry.get("migration_head"):
            report[check] = {"state": NEVER, "detail": "no run has ever been recorded",
                             **declaration}
            continue
        if entry["migration_head"] != head:
            report[check] = {
                "state": STALE,
                "detail": f"last ran at {entry['migration_head']}",
                "last_run": entry, **declaration,
            }
            continue
        report[check] = {
            "state": CURRENT,
            "detail": f"{entry.get('verdict', '?')} in {entry.get('environment', '?')}",
            "last_run": entry, **declaration,
        }
    return report


def _baseline_mtimes() -> Dict[str, Any]:
    """When each baseline was last written, and the shelf life it declared.

    The life is captured because several writers rebuild `provenance` from
    scratch and drop it. Rather than teach each of them separately -- the same
    lesson `recorded_at` needed -- it is carried across the rewrite here.
    """
    found: Dict[str, Any] = {}
    for path in (REPO_ROOT / "docs").glob("*baseline*.json"):
        try:
            life = None
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    life = (payload.get("provenance") or {}).get("stale_after")
            except (json.JSONDecodeError, OSError):
                pass
            found[path.name] = (path.stat().st_mtime, life)
        except OSError:
            continue
    return found


def _stamp_rewritten_baselines(before: Dict[str, float]) -> None:
    """Date any baseline this run rewrote, with the moment it was rewritten."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for path in (REPO_ROOT / "docs").glob("*baseline*.json"):
        try:
            prior = before.get(path.name)
            prior_mtime, prior_life = prior if prior else (None, None)
            if prior_mtime == path.stat().st_mtime:
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        provenance = payload.get("provenance")
        provenance = provenance if isinstance(provenance, dict) else {}
        provenance["recorded_at"] = now
        if prior_life and not provenance.get("stale_after"):
            provenance["stale_after"] = prior_life
        # A baseline that claims to expire with the migration head must record
        # which head it was measured at, or the claim is unfalsifiable. Two did
        # exactly that until the gate counted them.
        if provenance.get("stale_after") == "migration head":
            try:
                import sys

                sys.path.insert(0, str(REPO_ROOT / "oms"))
                from audit_evidence_corpus import current_head

                provenance["migration_head"] = current_head()
            except Exception:
                pass
        payload = {"provenance": provenance,
                   **{k: v for k, v in payload.items() if k != "provenance"}}
        path.write_text(json.dumps(payload, indent=2) + chr(10), encoding="utf-8")


def _tagging_argparse_exit(original: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap `ArgumentParser.exit` so the SystemExit it raises is marked as argparse's."""

    def exit_from_argparse(self: argparse.ArgumentParser, status: int = 0,
                           message: Optional[str] = None) -> Any:
        try:
            return original(self, status, message)
        except SystemExit as exit_request:
            exit_request._from_argparse = True  # type: ignore[attr-defined]
            raise

    return exit_from_argparse


def recording(check: str, main: Callable[[], int]) -> int:
    """Run a check's `main` and record that it ran, whatever the outcome.

    Recorded on failure too. Whether the check passed is the verdict; whether it
    ran at all is the thing this file tracks, and a failing check has certainly
    run. Recorded on an exception for the same reason -- a check that crashed is
    a check that executed and needs looking at, not a check that is silently
    absent.

    Not recorded when argparse itself ends the run: a usage error (exit 2) or
    `--help` (exit 0). Then the check rejected its arguments, or only printed
    them, and never looked at the tree, so neither FAIL nor PASS is a verdict it
    reached, and writing one would overwrite the last real result (K9). A check
    that exits non-zero on its own, by returning it or by `raise SystemExit(n)`,
    is still a FAIL.
    """
    # Every audit that records a baseline goes through here, and none of them
    # stamped the file with when it was recorded. Rather than teach eight writers
    # the same lesson separately, note which baselines exist before the check runs
    # and date whichever one it rewrote. An undated baseline cannot be shown to be
    # stale, so it never expires -- the argument `audit_evidence_corpus` already
    # makes about evidence, applied to the files holding the ratchets.
    _before = _baseline_mtimes()
    verdict: Optional[str] = "ERROR"
    code = 1
    original_exit = argparse.ArgumentParser.exit
    argparse.ArgumentParser.exit = _tagging_argparse_exit(original_exit)  # type: ignore[method-assign]
    try:
        code = int(main() or 0)
        verdict = "PASS" if code == 0 else "FAIL"
        return code
    except SystemExit as exit_request:  # argparse and `raise SystemExit(...)`
        if getattr(exit_request, "_from_argparse", False):
            verdict = None  # the check never started; keep the last real verdict
        else:
            raw = exit_request.code
            code = 0 if raw is None else (raw if isinstance(raw, int) else 1)
            verdict = "PASS" if code == 0 else "FAIL"
        raise
    finally:
        argparse.ArgumentParser.exit = original_exit  # type: ignore[method-assign]
        try:
            _stamp_rewritten_baselines(_before)
        except Exception as error:  # dating is bookkeeping, never the check
            print(f"[enforcement-runs] could not date a baseline: {error}")
        if verdict is None:
            print(f"[enforcement-runs] {check} stopped at its arguments; "
                  "ledger left at its last real verdict")
        else:
            try:
                record(check, verdict=verdict)
            except Exception as error:  # never let bookkeeping mask the check itself
                print(f"[enforcement-runs] could not record {check}: {error}")
