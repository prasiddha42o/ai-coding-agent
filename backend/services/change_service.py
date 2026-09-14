"""Applies proposed Changes to the repository working directory — and
undoes them.

This is the one point where the pipeline touches the filesystem — kept as
its own explicit step (rather than folded into code generation) so a user
reviews real diffs, and the Review Agent's notes on them, before anything
moves. Path safety is re-checked here independently of the Code Generation
Agent's own check: this function must never trust that a Change row loaded
from the database is safe just because it was safe when it was created.

Content is written and compared as UTF-8 bytes rather than text so that
newline translation can't make a file we just wrote look "modified since"
when it's later reverted.
"""
import logging
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.exceptions import AgentExecutionError, ConflictError, ValidationAppError
from backend.models.change import Change
from backend.models.enums import ChangeStatus, ChangeType, PlanStatus
from backend.models.plan import Plan
from backend.repositories import change_repository
from backend.services import plan_service
from backend.utils.fs import resolve_agent_path

logger = logging.getLogger(__name__)


def _resolve_safe_path(repo_root: Path, file_path: str) -> Path:
    target = resolve_agent_path(repo_root, file_path)
    if target is None:
        raise ValidationAppError(f"Refusing to write outside the repository or into .git: {file_path}")
    return target


def _write(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content.encode("utf-8"))


def _apply_one(change: Change, target: Path) -> None:
    if change.change_type == ChangeType.DELETE:
        target.unlink(missing_ok=True)
    else:
        _write(target, change.new_content or "")


def _restore_one(change: Change, target: Path) -> None:
    """Put `target` back the way it was before `change` was applied."""
    if change.change_type == ChangeType.CREATE:
        target.unlink(missing_ok=True)
    else:
        _write(target, change.original_content or "")


def _matches_applied_state(change: Change, target: Path) -> bool:
    if change.change_type == ChangeType.DELETE:
        return not target.exists()
    try:
        return target.read_bytes() == (change.new_content or "").encode("utf-8")
    except OSError:
        return False


def apply_changes(db: Session, plan: Plan) -> list[Change]:
    if plan.status != PlanStatus.EXECUTING:
        raise ValidationAppError(
            f"Plan changes can only be applied while executing (is {plan.status.value})"
        )

    # Row lock on the plan: a second concurrent apply (double-clicked
    # "Apply", two tabs) waits here, then finds nothing left to apply,
    # instead of writing the same files twice.
    db.execute(select(Plan.id).where(Plan.id == plan.id).with_for_update())
    changes = change_repository.list_by_plan(db, plan.id)
    for change in changes:
        db.refresh(change)
    proposed = [change for change in changes if change.status == ChangeStatus.PROPOSED]
    if not proposed:
        db.rollback()
        raise ValidationAppError("No proposed changes to apply for this plan")

    repo_root = plan.session.repository.workspace_path
    # Resolve every path before writing anything, so one bad path can't
    # leave the working tree half-applied.
    targets = [(change, _resolve_safe_path(repo_root, change.file_path)) for change in proposed]

    written: list[tuple[Change, Path]] = []
    try:
        for change, target in targets:
            _apply_one(change, target)
            written.append((change, target))
    except OSError as exc:
        for change, target in reversed(written):
            try:
                _restore_one(change, target)
            except OSError:
                logger.exception("Could not roll back %s after a failed apply", change.file_path)
        raise AgentExecutionError(f"Applying changes failed, nothing was applied: {exc}") from exc

    for change in proposed:
        change.status = ChangeStatus.APPLIED
    db.commit()
    for change in proposed:
        db.refresh(change)
    return proposed


def discard_changes(
    db: Session, plan: Plan, final_status: PlanStatus = PlanStatus.REJECTED
) -> Plan:
    """Reverts everything this plan applied to disk, marks its changes
    REVERTED, and closes the plan (REJECTED when a user discards it, FAILED
    when the pipeline gives up on it).

    Refuses — without touching anything — if any applied file was edited
    since: restoring the pre-plan content would silently destroy that edit.
    """
    if plan.status not in (PlanStatus.APPROVED, PlanStatus.EXECUTING):
        raise ConflictError(f"Only an approved or executing plan can be discarded (is {plan.status.value})")

    repo_root = plan.session.repository.workspace_path
    changes = change_repository.list_by_plan(db, plan.id)
    applied = [
        (change, _resolve_safe_path(repo_root, change.file_path))
        for change in changes
        if change.status == ChangeStatus.APPLIED
    ]

    modified_since = [
        change.file_path for change, target in applied if not _matches_applied_state(change, target)
    ]
    if modified_since:
        raise ConflictError(
            "These files were modified after the plan applied them, so nothing was discarded: "
            + ", ".join(modified_since)
        )

    # Claim the plan before touching disk (file writes can't be rolled back),
    # so a concurrent discard/commit can't interleave with the restore.
    fields = {"rejected_at": datetime.now(timezone.utc)} if final_status == PlanStatus.REJECTED else {}
    plan_service.transition(
        db, plan, (PlanStatus.APPROVED, PlanStatus.EXECUTING), final_status, commit=False, **fields
    )
    try:
        for change, target in applied:
            _restore_one(change, target)
    except OSError as exc:
        db.rollback()
        raise AgentExecutionError(f"Restoring files failed part-way: {exc}") from exc

    for change in changes:
        change.status = ChangeStatus.REVERTED
    db.commit()
    db.refresh(plan)
    return plan
