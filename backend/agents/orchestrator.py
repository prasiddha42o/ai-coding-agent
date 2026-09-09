"""Pipeline orchestration: chains Code Generation -> Review -> Apply ->
Testing -> Commit for an already-approved plan, yielding a stream of
progress events so a client can show live status rather than wait on one
long blocking request.

Failure handling, stage by stage:
- code generation fails -> plan FAILED (nothing was written to disk);
- review fails -> reported, but the run continues: review is advisory;
- apply fails -> anything written is restored, plan FAILED;
- tests fail, or testing/commit itself errors -> the run stops with
  `awaiting_decision` and the plan stays EXECUTING: the user either commits
  anyway (POST /plans/{id}/commit) or discards (POST /plans/{id}/discard).
The pipeline never auto-commits a failing build.
Each stage is also independently callable via its own REST endpoint
(POST /plans/{id}/generate, /review, /apply, ...sessions/{id}/tests,
/plans/{id}/commit) for a user who wants to inspect and intervene between
steps instead of running the whole thing at once.
"""
import json
import logging
import uuid
from collections.abc import Iterator
from typing import Any

from sqlalchemy.orm import Session

from backend.agents.code_generation_agent import generate_changes
from backend.agents.git_session_agent import create_commit
from backend.agents.review_agent import review_changes
from backend.agents.testing_agent import run_session_tests
from backend.database.session import SessionLocal
from backend.models.enums import PlanStatus, TestStatus
from backend.models.plan import Plan
from backend.schemas.change import ChangeRead
from backend.schemas.commit import CommitRead
from backend.schemas.test_run import TestRunRead
from backend.services import plan_service
from backend.services.change_service import apply_changes, discard_changes

logger = logging.getLogger(__name__)


def _event(stage: str, status: str, **data: Any) -> str:
    payload = {"stage": stage, "status": status, **data}
    return f"data: {json.dumps(payload, default=str)}\n\n"


def run_pipeline(plan_id: uuid.UUID) -> Iterator[str]:
    """Owns its own DB session for the generator's entire lifetime.

    FastAPI's `Depends(get_db)` session is torn down as soon as the route
    handler *returns* the StreamingResponse object — not once the stream
    finishes sending. Since this generator's actual work happens later, as
    Starlette pulls chunks from it, a request-scoped session would already
    be closed by the time any of this code runs, and every ORM object
    touched here would raise DetachedInstanceError. Opening a session here
    ties its lifetime to the generator's instead.
    """
    db = SessionLocal()
    try:
        plan = db.get(Plan, plan_id)
        if plan is None:
            yield _event("pipeline", "error", message="Plan not found")
            return
        yield from _run_pipeline_steps(db, plan)
    finally:
        db.close()


_DECISION_MESSAGE = (
    "Changes are applied but not committed. Commit anyway, or discard to "
    "restore the files."
)


def _give_up(db: Session, plan: Plan) -> None:
    """Restore anything the plan wrote and mark it FAILED."""
    db.rollback()
    try:
        discard_changes(db, plan, final_status=PlanStatus.FAILED)
    except Exception:  # noqa: BLE001
        logger.exception("Pipeline: could not discard changes for plan %s", plan.id)
        plan_service.mark_failed(db, plan)


def _run_pipeline_steps(db: Session, plan: Plan) -> Iterator[str]:
    if plan.status != PlanStatus.APPROVED:
        yield _event(
            "pipeline",
            "error",
            message=f"Plan must be approved before running the pipeline (is {plan.status.value})",
        )
        return

    yield _event("code_generation", "started")
    try:
        changes = generate_changes(db, plan)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Pipeline: code generation failed for plan %s", plan.id)
        yield _event("code_generation", "error", message=str(exc))
        return
    yield _event(
        "code_generation",
        "completed",
        changes=[ChangeRead.model_validate(c).model_dump(mode="json") for c in changes],
    )

    yield _event("review", "started")
    try:
        summary = review_changes(db, plan)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Pipeline: review failed for plan %s", plan.id)
        db.rollback()
        yield _event("review", "error", message=f"{exc} — continuing without review notes")
    else:
        yield _event("review", "completed", summary=summary)

    yield _event("apply", "started")
    try:
        applied = apply_changes(db, plan)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Pipeline: apply failed for plan %s", plan.id)
        _give_up(db, plan)
        yield _event("apply", "error", message=str(exc))
        return
    yield _event(
        "apply",
        "completed",
        changes=[ChangeRead.model_validate(c).model_dump(mode="json") for c in applied],
    )

    yield _event("testing", "started")
    try:
        test_run = run_session_tests(db, plan.session)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Pipeline: testing failed for plan %s", plan.id)
        db.rollback()
        yield _event("testing", "error", message=str(exc))
        yield _event("pipeline", "awaiting_decision", message=_DECISION_MESSAGE)
        return
    yield _event(
        "testing", "completed", test_run=TestRunRead.model_validate(test_run).model_dump(mode="json")
    )

    if test_run.status in (TestStatus.FAILED, TestStatus.ERROR):
        yield _event(
            "pipeline",
            "awaiting_decision",
            message=f"Tests did not pass. {_DECISION_MESSAGE}",
        )
        return

    yield _event("commit", "started")
    try:
        commit = create_commit(db, plan)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Pipeline: commit failed for plan %s", plan.id)
        db.rollback()
        yield _event("commit", "error", message=str(exc))
        yield _event("pipeline", "awaiting_decision", message=_DECISION_MESSAGE)
        return
    yield _event("commit", "completed", commit=CommitRead.model_validate(commit).model_dump(mode="json"))

    yield _event("pipeline", "completed")
