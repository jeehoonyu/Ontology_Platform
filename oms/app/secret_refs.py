"""Secret references bound to the project that owns them.

A model submission names the variable that holds its endpoint token
(`MODEL_ENDPOINT_SECRET_<P>_<NAME>`) and a live webhook the variable that holds its
signing key (`WEBHOOK_SECRET_<P>_<NAME>`). Only the name is stored; the value stays in the
server's environment. `<P>` is the owning project's id upper-cased with every character
that is not a letter or a digit replaced by `_` ("risk-desk" -> "RISK_DESK").

The project part is what keeps one project's caller from naming another project's
variable and sending its value to an address they chose (finding 2 and 3 of F1 in
docs/PLAN_EVALS_ROUND_2026-12-28.md). It is checked when the reference is stored and again
before every use, so a reference stored in one project and copied into another fails.

Two project ids can map to names that overlap: "a" and "a-b" give `..._A_` and `..._A_B_`,
so `MODEL_ENDPOINT_SECRET_A_B_KEY` starts with both prefixes. A reference belongs to the
project with the longest matching prefix, and when two projects map to the same prefix
("a-b" and "a_b") it belongs to neither. That rule needs the list of projects, so it is
applied wherever a database session is at hand.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

MODEL_ENDPOINT_PREFIX = "MODEL_ENDPOINT_SECRET_"
WEBHOOK_PREFIX = "WEBHOOK_SECRET_"
MAX_NAME_LENGTH = 256
_NAME = re.compile(r"^[A-Z0-9_]+$")


def project_token(project_id: Optional[str]) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", str(project_id or "default")).upper()


def project_prefix(kind_prefix: str, project_id: Optional[str]) -> str:
    return f"{kind_prefix}{project_token(project_id)}_"


def form(kind_prefix: str, project_id: Optional[str]) -> str:
    """How a reference must look, for error messages: `WEBHOOK_SECRET_ALPHA_<NAME>`."""
    return project_prefix(kind_prefix, project_id) + "<NAME>"


def shaped(kind_prefix: str, secret_ref: Optional[str]) -> bool:
    """The reference is a variable made for this kind of secret, whatever project it names."""
    ref = str(secret_ref or "")
    return (ref.startswith(kind_prefix) and len(ref) > len(kind_prefix)
            and len(ref) <= MAX_NAME_LENGTH and bool(_NAME.match(ref)))


def _claimed_elsewhere(db, ref: str, kind_prefix: str, project_id: str) -> bool:
    """Another project's prefix matches the reference at least as long as this project's."""
    from sqlalchemy import func, inspect

    from .tenancy import PlatformProject

    own = len(project_token(project_id))
    try:
        if not inspect(db.get_bind()).has_table(PlatformProject.__tablename__):
            return False
    except Exception:  # pragma: no cover - a session without a bind checks only the shape
        return False
    others: Iterable[str] = (
        row[0] for row in db.query(PlatformProject.id)
        .filter(PlatformProject.id != project_id, func.length(PlatformProject.id) >= own,
                func.length(PlatformProject.id) <= len(ref)).all())
    return any(ref.startswith(project_prefix(kind_prefix, other)) for other in others)


def allowed(kind_prefix: str, secret_ref: Optional[str], project_id: Optional[str], db=None) -> bool:
    """`secret_ref` names a variable of this kind made for `project_id`."""
    if not shaped(kind_prefix, secret_ref):
        return False
    ref = str(secret_ref)
    prefix = project_prefix(kind_prefix, project_id)
    if not (ref.startswith(prefix) and len(ref) > len(prefix)):
        return False
    if db is not None and _claimed_elsewhere(db, ref, kind_prefix, str(project_id or "default")):
        return False
    return True


def refusal(kind_prefix: str, project_id: Optional[str]) -> str:
    return (f"secret_ref must name an environment variable {form(kind_prefix, project_id)} "
            "(upper case; the project part is the project id upper-cased, with '_' for every "
            "character that is not a letter or a digit), and no other project's name may claim it")
