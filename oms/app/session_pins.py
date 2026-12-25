"""Keep the rows a request looks up by key alive for the rest of that request.

`Session.get` answers from the identity map only while something still holds the
object, because the identity map keeps weak references. A helper that looks an object
type up, reads one attribute and returns lets the object go, so the next call -- for
the next variable, widget, formula or object -- reads the same row again. Measured on
24 December: `POST /apps/workshop/{module_id}/resolve` read one object type 26 times in
one request, Slate, Carbon and Fusion the same way (K10 in GOAL_CONTINUOUS.md).

`get` holds a strong reference on the session's own `info`, which lives exactly as long
as the request's session. It changes nothing a caller sees: it returns what `Session.get`
returns, a missing row is not remembered (so a row created later in the request is still
found), and a row the session has expired -- after a commit -- is refreshed by
`Session.get` as before.

`remember_missing=True` also remembers that a row is absent, for lookups that usually find
nothing -- an object type with no profile. Every remembered absence in a session is forgotten
when that session flushes a new object or executes an INSERT, UPDATE or DELETE construct, so a
row written afterwards is found again.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import event
from sqlalchemy.orm import Session

_PINNED = "_session_pinned_rows"
_ABSENT = "_session_absent_rows"


def get(db: Session, model: Any, ident: Any, *, remember_missing: bool = False) -> Optional[Any]:
    """`db.get(model, ident)`, holding the result for the rest of the session."""
    if ident is None:
        return None
    absent = db.info.get(_ABSENT)
    if remember_missing and absent and (model, ident) in absent:
        return None
    found = db.get(model, ident)
    if found is not None:
        db.info.setdefault(_PINNED, {})[(model, ident)] = found
    elif remember_missing:
        db.info.setdefault(_ABSENT, set()).add((model, ident))
    return found


def prefetch(db: Session, model: Any, idents: Any) -> None:
    """Read the rows among `idents` this session does not hold yet, 500 a statement, and pin them.

    For a caller about to `get` several rows of one table one at a time: each later `get` is then
    answered from the session. Only string keys are read this way; a row that does not exist is
    simply not pinned, so its `get` reads as it always did.
    """
    pinned = db.info.setdefault(_PINNED, {})
    wanted = [ident for ident in dict.fromkeys(idents or []) if isinstance(ident, str) and ident
              and (model, ident) not in pinned]
    if not wanted:
        return
    key_column = model.__mapper__.primary_key[0]
    for start in range(0, len(wanted), 500):
        for row in db.query(model).filter(key_column.in_(wanted[start:start + 500])).all():
            pinned[(model, getattr(row, key_column.key))] = row


@event.listens_for(Session, "after_flush")
def _forget_absences_on_insert(session: Session, flush_context: Any) -> None:
    if session.new and session.info.get(_ABSENT):
        session.info.pop(_ABSENT, None)


@event.listens_for(Session, "do_orm_execute")
def _forget_absences_on_write(state: Any) -> None:
    if (state.is_insert or state.is_update or state.is_delete) and state.session.info.get(_ABSENT):
        state.session.info.pop(_ABSENT, None)
