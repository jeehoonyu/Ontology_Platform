"""The action outbox's delivery state (R8 of GOAL_REPAIR_2026-08-23, G4 of PLAN_EVALS_ROUND_2026-12-28).

An `action_outbox` row is the handle `POST /actions/execute` returns (`outbox_event_id`), and
the record `POST /ontology/action-types/{id}/execute` writes for each webhook side effect. Its
`status` was written PENDING and never changed, so the handle could not say whether anything
the action owed had gone out.

What an action owes inside this app is a set of live webhook deliveries (`wh_deliveries`):

- a webhook side effect that names a live webhook of the action's project (`action.applied`);
- the `action.executed` event of `POST /actions/execute`, pushed to every live webhook an
  active event subscription of the project points at.

Those are the row's consumers. They are listed when the row is written, in
`payload["delivery"]`, and the row's status follows them:

- PENDING     at least one consumer has not been delivered yet and none has given up;
- DELIVERED   every consumer was delivered, or the row has none (nothing in this app is owed:
              a side effect with only a `url`, or a webhook that is not live, sends nothing, as
              before, and the block says `in_app_consumers: 0`);
- DEAD_LETTER a consumer gave up after its last attempt; `error` is its last error. Redelivering
              that delivery puts the row back to PENDING, and to DELIVERED once it lands.

The table has no columns for times or errors and this change adds no migration, so they live
in the same JSON block: `updated_at`, `delivered_at`, `failed_at`, `error`, and each consumer's
status, attempts and last error. The Debezium connector that captures `public.action_outbox`
(`debezium-connector.json`) runs outside the app; it reads the table, not this state, and is not
counted. A row written before this change has no `delivery` block, so what it owed was never
recorded; it keeps the status it had.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from . import models_action

PENDING = models_action.ActionStatus.PENDING.value
DELIVERED = models_action.ActionStatus.DELIVERED.value
DEAD_LETTER = models_action.ActionStatus.DEAD_LETTER.value

NO_CONSUMER_NOTE = ("Nothing in this app is owed for this action; the external CDC relay, if one "
                    "runs, reads the row outside the app and is not tracked here.")


def _now() -> int:
    return int(time.time())


def _consumer(delivery: Any) -> Dict[str, Any]:
    return {
        "kind": "webhook_delivery", "id": delivery.id, "webhook_id": delivery.webhook_id,
        "source": delivery.source, "status": delivery.status or "pending",
        "attempts": int(delivery.attempts or 0), "last_error": delivery.last_error,
        "delivered_at": delivery.delivered_at,
    }


def _summarise(consumers: List[Dict[str, Any]], previous: Optional[Dict[str, Any]], now: int) -> tuple[str, Dict[str, Any]]:
    previous = previous or {}
    dead = [c for c in consumers if c.get("status") == "dead_letter"]
    waiting = [c for c in consumers if c.get("status") not in ("delivered", "dead_letter")]
    if dead:
        status = DEAD_LETTER
    elif waiting:
        status = PENDING
    else:
        status = DELIVERED
    block: Dict[str, Any] = {
        "in_app_consumers": len(consumers),
        "consumers": consumers,
        "pending": len(waiting),
        "delivered": sum(1 for c in consumers if c.get("status") == "delivered"),
        "dead_letter": len(dead),
        "updated_at": now,
        "delivered_at": None,
        "failed_at": None,
        "error": None,
    }
    if not consumers:
        block["note"] = NO_CONSUMER_NOTE
    if status == DELIVERED:
        times = [c.get("delivered_at") for c in consumers if c.get("delivered_at")]
        block["delivered_at"] = max(times) if times else now
    elif status == DEAD_LETTER:
        block["failed_at"] = previous.get("failed_at") if previous.get("error") else now
        block["error"] = dead[0].get("last_error") or "Delivery gave up"
        block["failed_delivery_id"] = dead[0].get("id")
    return status, block


def record_consumers(row: models_action.OutboxEvent, deliveries: Iterable[Any], *, now: Optional[int] = None) -> str:
    """Set a fresh outbox row's consumers and the status they give; called before its commit."""
    now = _now() if now is None else int(now)
    status, block = _summarise([_consumer(d) for d in deliveries], None, now)
    row.payload = {**dict(row.payload or {}), "delivery": block}
    row.status = status
    return status


def settle(db: Session, project_id: str, outbox_event_id: str, *, delivery_id: Optional[str] = None,
           now: Optional[int] = None) -> Optional[models_action.OutboxEvent]:
    """Read the row's consumers' current state and set its status from it.

    With `delivery_id`, only a row that lists that delivery is touched, so a delivery whose
    payload names an outbox id it does not belong to cannot move another action's state.
    Statuses are read as columns: a worker updates deliveries without refreshing the session.
    """
    from .webhooks_ops import WhDelivery

    db.flush()  # sessions here do not autoflush; a delivery changed in this one must be read as changed
    row = db.query(models_action.OutboxEvent).filter(
        models_action.OutboxEvent.id == str(outbox_event_id),
        models_action.OutboxEvent.project_id == str(project_id),
    ).first()
    if row is None:
        return None
    payload = dict(row.payload or {})
    block = payload.get("delivery")
    if not isinstance(block, dict):
        return row  # written before consumers were recorded
    listed = [c for c in (block.get("consumers") or []) if isinstance(c, dict) and c.get("id")]
    ids = [str(c["id"]) for c in listed]
    if delivery_id is not None and str(delivery_id) not in ids:
        return row
    current: Dict[str, tuple] = {}
    if ids:
        current = {
            values[0]: values for values in db.query(
                WhDelivery.id, WhDelivery.status, WhDelivery.attempts, WhDelivery.last_error, WhDelivery.delivered_at,
            ).filter(WhDelivery.project_id == row.project_id, WhDelivery.id.in_(ids)).limit(len(ids)).all()
        }
    consumers = []
    for entry in listed:
        found = current.get(str(entry["id"]))
        if found is None:
            consumers.append({**entry, "status": "dead_letter",
                              "last_error": "The delivery record no longer exists"})
        else:
            consumers.append({**entry, "status": found[1], "attempts": int(found[2] or 0),
                              "last_error": found[3], "delivered_at": found[4]})
    now = _now() if now is None else int(now)
    status, new_block = _summarise(consumers, block, now)
    payload["delivery"] = new_block
    row.payload = payload
    row.status = status
    return row


def outbox_id_of_delivery(delivery: Any) -> Optional[str]:
    """The action outbox row a webhook delivery reports, if it reports one."""
    data = delivery.payload or {}
    if delivery.source == "action":
        value = data.get("outbox_event_id")
    elif delivery.source == "event_subscription":
        event = data.get("event") or {}
        value = (event.get("payload") or {}).get("outbox_event_id") if isinstance(event, dict) else None
    else:
        value = None
    return str(value) if value else None


def settle_for_delivery(db: Session, delivery: Any, *, now: Optional[int] = None) -> Optional[models_action.OutboxEvent]:
    outbox_id = outbox_id_of_delivery(delivery)
    if not outbox_id:
        return None
    return settle(db, delivery.project_id, outbox_id, delivery_id=delivery.id, now=now)


def handle_dict(row: models_action.OutboxEvent) -> Dict[str, Any]:
    """What `GET /actions/outbox/{id}` answers: the state, not the action's parameters."""
    payload = dict(row.payload or {})
    return {
        "id": row.id,
        "project_id": row.project_id,
        "action_type_id": row.action_type_id,
        "status": row.status,
        "created_at": row.created_at,
        "approval_request_id": payload.get("approval_request_id"),
        "action_log_id": payload.get("action_log_id"),
        "mutated_object_ids": list(payload.get("mutated_object_ids") or []),
        "delivery": payload.get("delivery"),
    }
