"""Plan retrieval and every Plan status transition.

All status changes go through `transition()`, a conditional UPDATE
(`... WHERE status IN (expected)`), rather than read-check-write in Python:
two concurrent requests (a double-clicked "Run", two tabs) can both read
APPROVED, but only one of them can move it to EXECUTING — the other gets a
409 instead of running the whole pipeline a second time.
"""
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from backend.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from backend.models.enums import PlanStatus
from backend.models.plan import Plan
from backend.repositories import plan_repository
from backend.services.session_service import get_owned_session


def get_owned_plan(db: Session, plan_id: uuid.UUID, owner_id: uuid.UUID) -> Plan:
    plan = plan_repository.get_by_id(db, plan_id)
    if plan is None:
        raise NotFoundError("Plan not found")
    if plan.session.user_id != owner_id:
        raise ForbiddenError("You do not have access to this plan")
    return plan


def list_plans(db: Session, session_id: uuid.UUID, owner_id: uuid.UUID) -> list[Plan]:
    get_owned_session(db, session_id, owner_id)
    return plan_repository.list_by_session(db, session_id)


def transition(
    db: Session,
    plan: Plan,
    expected: PlanStatus | Iterable[PlanStatus],
    new_status: PlanStatus,
    *,
    commit: bool = True,
    **fields: Any,
) -> Plan:
    """Atomically move `plan` from one of `expected` to `new_status`.
    Raises ConflictError if the plan was in any other state.

    With commit=False the row is updated (and locked) but the caller owns
    the transaction — for work that must succeed or fail together with the
    status change."""
    allowed = (expected,) if isinstance(expected, PlanStatus) else tuple(expected)
    result = db.execute(
        update(Plan)
        .where(Plan.id == plan.id, Plan.status.in_(allowed))
        .values(status=new_status, **fields)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        db.refresh(plan)
        expected_text = " or ".join(status.value for status in allowed)
        raise ConflictError(f"Plan is {plan.status.value}, not {expected_text}")
    if commit:
        db.commit()
    db.refresh(plan)
    return plan


def mark_failed(db: Session, plan: Plan) -> None:
    """Best-effort FAILED marker for an agent stage that raised. Rolls back
    first: the exception may have left the session mid-transaction."""
    db.rollback()
    plan.status = PlanStatus.FAILED
    db.commit()


def approve_plan(db: Session, plan: Plan) -> Plan:
    return transition(
        db, plan, PlanStatus.PENDING_APPROVAL, PlanStatus.APPROVED,
        approved_at=datetime.now(timezone.utc),
    )


def reject_plan(db: Session, plan: Plan) -> Plan:
    return transition(
        db, plan, PlanStatus.PENDING_APPROVAL, PlanStatus.REJECTED,
        rejected_at=datetime.now(timezone.utc),
    )
