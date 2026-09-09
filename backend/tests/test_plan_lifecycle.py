"""Plan lifecycle: atomic status transitions, failure handling in code
generation, and applying/discarding changes on disk.

The first group needs no database (pure file round-trips); the rest use
the db_session fixture.
"""
import io
import zipfile

import pytest
from fastapi import UploadFile

from backend.agents.code_generation_agent import generate_changes
from backend.core.exceptions import AgentExecutionError, ConflictError
from backend.models.change import Change
from backend.models.enums import ChangeStatus, ChangeType, PlanStatus
from backend.models.plan import Plan
from backend.services import change_service, llm_client, plan_service, repository_service, session_service

# --- file round-trips (no database) ----------------------------------------


def _change(change_type: ChangeType, original: str | None, new: str | None) -> Change:
    return Change(
        file_path="f.txt", change_type=change_type, original_content=original, new_content=new
    )


@pytest.mark.parametrize(
    ("change_type", "original", "new"),
    [
        (ChangeType.MODIFY, "a\r\nb\r\n", "a\r\nB\r\n"),  # CRLF must survive both ways
        (ChangeType.CREATE, None, "new file\n"),
        (ChangeType.DELETE, "doomed\n", None),
    ],
)
def test_apply_then_restore_round_trips_exact_bytes(tmp_path, change_type, original, new):
    target = tmp_path / "f.txt"
    if original is not None:
        target.write_bytes(original.encode())
    change = _change(change_type, original, new)

    change_service._apply_one(change, target)
    assert change_service._matches_applied_state(change, target)

    change_service._restore_one(change, target)
    if original is None:
        assert not target.exists()
    else:
        assert target.read_bytes() == original.encode()


def test_edit_after_apply_is_detected(tmp_path):
    target = tmp_path / "f.txt"
    change = _change(ChangeType.MODIFY, "old\n", "new\n")
    change_service._apply_one(change, target)

    target.write_text("someone else's edit\n")

    assert not change_service._matches_applied_state(change, target)


# --- lifecycle (database) ---------------------------------------------------


@pytest.fixture
def mock_llm(monkeypatch):
    monkeypatch.setattr(llm_client, "_client", llm_client.MockClient())


@pytest.fixture
def repository(db_session, test_user):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("app.py", "print('v1')\n")
    buffer.seek(0)
    repo = repository_service.import_from_zip(
        db_session, test_user, UploadFile(filename="p.zip", file=buffer), name="lifecycle"
    )
    yield repo
    repository_service.delete_repository(db_session, repo)


def _plan(db_session, repository, test_user, status: PlanStatus) -> Plan:
    session = session_service.create_session(db_session, repository.id, test_user)
    plan = Plan(session_id=session.id, user_prompt="change it", status=status, steps=[], affected_files=[])
    db_session.add(plan)
    db_session.commit()
    return plan


def _executing_plan_with_change(db_session, repository, test_user) -> tuple[Plan, Change]:
    plan = _plan(db_session, repository, test_user, PlanStatus.EXECUTING)
    change = Change(
        plan_id=plan.id,
        file_path="app.py",
        change_type=ChangeType.MODIFY,
        status=ChangeStatus.PROPOSED,
        original_content="print('v1')\n",
        new_content="print('v2')\n",
    )
    db_session.add(change)
    db_session.commit()
    return plan, change


def test_approve_twice_conflicts(db_session, repository, test_user):
    plan = _plan(db_session, repository, test_user, PlanStatus.PENDING_APPROVAL)
    plan_service.approve_plan(db_session, plan)

    with pytest.raises(ConflictError):
        plan_service.approve_plan(db_session, plan)
    assert plan.status == PlanStatus.APPROVED


def test_generation_with_no_changes_fails_the_plan(db_session, repository, test_user, mock_llm):
    plan = _plan(db_session, repository, test_user, PlanStatus.APPROVED)

    with pytest.raises(AgentExecutionError, match="no file changes"):
        generate_changes(db_session, plan)

    db_session.refresh(plan)
    assert plan.status == PlanStatus.FAILED


def test_generation_cannot_run_twice(db_session, repository, test_user, mock_llm):
    plan = _plan(db_session, repository, test_user, PlanStatus.EXECUTING)

    with pytest.raises(ConflictError):
        generate_changes(db_session, plan)


def test_discard_restores_applied_files(db_session, repository, test_user):
    plan, change = _executing_plan_with_change(db_session, repository, test_user)
    target = repository.workspace_path / "app.py"

    change_service.apply_changes(db_session, plan)
    assert target.read_text() == "print('v2')\n"

    change_service.discard_changes(db_session, plan)

    assert target.read_text() == "print('v1')\n"
    db_session.refresh(change)
    assert change.status == ChangeStatus.REVERTED
    assert plan.status == PlanStatus.REJECTED


def test_discard_refuses_when_file_edited_since_apply(db_session, repository, test_user):
    plan, _ = _executing_plan_with_change(db_session, repository, test_user)
    target = repository.workspace_path / "app.py"
    change_service.apply_changes(db_session, plan)
    target.write_text("hand edit\n")

    with pytest.raises(ConflictError, match="app.py"):
        change_service.discard_changes(db_session, plan)

    assert target.read_text() == "hand edit\n"
    assert plan.status == PlanStatus.EXECUTING
