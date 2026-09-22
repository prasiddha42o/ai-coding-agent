"""Git & Session Agent: turns a plan's applied changes into a real git
commit with a conventional commit message and PR-style summary, and closes
out the session.

The only agent that touches git directly — Planning/Code Generation/Review/
Testing never call git themselves, so this is the single place commit
behavior lives and can be audited.
"""
import logging
from datetime import datetime, timezone
from pathlib import Path

import git
from sqlalchemy.orm import Session

from backend.core.exceptions import AgentExecutionError, ValidationAppError
from backend.models.change import Change
from backend.models.commit import Commit
from backend.models.enums import ChangeStatus, CommitStatus, PlanStatus, SessionStatus
from backend.models.plan import Plan
from backend.prompts.base import render
from backend.prompts.git_session import COMMIT_PROMPT_TEMPLATE, COMMIT_SCHEMA, COMMIT_SYSTEM_PROMPT
from backend.repositories import change_repository
from backend.services.llm_client import get_llm_client
from backend.tools.git_ops import ensure_git_repo

logger = logging.getLogger(__name__)

_MAX_DIFF_CHARS = 20_000


_MAX_COMMIT_MESSAGE_CHARS = 1024  # Commit.message column width


def create_commit(db: Session, plan: Plan) -> Commit:
    if plan.status != PlanStatus.EXECUTING:
        raise ValidationAppError(f"Plan must be executing to commit (is {plan.status.value})")

    changes = change_repository.list_by_plan(db, plan.id)
    applied = [change for change in changes if change.status == ChangeStatus.APPLIED]
    if not applied:
        raise ValidationAppError("No applied changes to commit for this plan")

    session = plan.session
    repository = session.repository

    commit_message, pr_summary = _draft_message(plan, applied)

    try:
        sha, branch = commit_files(
            repository.workspace_path, [change.file_path for change in applied], commit_message
        )
    except git.GitCommandError as exc:
        logger.exception("git commit failed for plan %s", plan.id)
        raise AgentExecutionError(f"git commit failed: {exc}") from exc

    commit = Commit(
        session_id=session.id,
        message=commit_message,
        diff_summary=pr_summary or _aggregate_diff(applied)[:5000],
        branch=branch or repository.default_branch,
        sha=sha,
        status=CommitStatus.COMMITTED,
    )
    db.add(commit)

    plan.status = PlanStatus.COMPLETED
    session.status = SessionStatus.COMPLETED
    session.completed_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(commit)
    return commit


def _draft_message(plan: Plan, applied: list[Change]) -> tuple[str, str]:
    """(commit message, PR summary). A failed or empty draft falls back to
    a plain message: the changes are already applied and tested, and a
    commit message is not a reason to refuse committing them."""
    prompt = render(
        COMMIT_PROMPT_TEMPLATE,
        user_prompt=plan.user_prompt,
        plan_summary=plan.summary or "",
        changed_files=_summarize_files(applied),
        diff=_aggregate_diff(applied),
    )
    try:
        result = get_llm_client().complete_structured(
            system=COMMIT_SYSTEM_PROMPT,
            prompt=prompt,
            schema=COMMIT_SCHEMA,
            schema_name="commit_message",
            max_tokens=8_000,
            effort="low",  # a commit message, not a judgment call
        )
    except Exception:  # noqa: BLE001
        logger.exception("Git & Session agent could not draft a commit message for plan %s", plan.id)
        result = {}

    message = result.get("commit_message")
    message = message.strip() if isinstance(message, str) else ""
    if not message:
        subject = " ".join(plan.user_prompt.split())
        message = f"chore: {subject[:60]}" if subject else "chore: apply agent changes"

    summary = result.get("pr_summary")
    return message[:_MAX_COMMIT_MESSAGE_CHARS], summary.strip() if isinstance(summary, str) else ""


def commit_files(repo_root: Path, file_paths: list[str], message: str) -> tuple[str, str | None]:
    """Commits exactly `file_paths` (including deletions) on top of HEAD and
    returns (sha, branch name or None when HEAD is detached).

    Not `git add -A`: the working tree may also hold test-run leftovers
    (.pytest_cache, coverage files) or files from an earlier plan that was
    applied but never committed, none of which belong in this commit. The
    index is reset to HEAD first for the same reason — an earlier failed
    commit attempt may have left other files staged.
    """
    repo = ensure_git_repo(repo_root)
    has_head = repo.head.is_valid()
    if has_head:
        repo.git.reset("--quiet")
    # A deleted file git never tracked has nothing to stage, and naming it
    # would fail the whole `git add` with "pathspec did not match".
    tracked = set(repo.git.ls_files("--", *file_paths).splitlines()) if file_paths else set()
    to_stage = [path for path in file_paths if path in tracked or (repo_root / path).exists()]
    if to_stage:
        repo.git.add("--all", "--", *to_stage)

    staged = repo.index.diff("HEAD") if has_head else list(repo.index.entries)
    if not staged:
        raise ValidationAppError("Nothing to commit — the applied files match HEAD")

    commit = repo.index.commit(message)
    try:
        branch = repo.active_branch.name
    except TypeError:  # detached HEAD
        branch = None
    return commit.hexsha, branch


def _summarize_files(changes: list[Change]) -> str:
    return "\n".join(f"- {change.change_type.value}: {change.file_path}" for change in changes)


def _aggregate_diff(changes: list[Change]) -> str:
    parts: list[str] = []
    budget = _MAX_DIFF_CHARS
    for change in changes:
        if budget <= 0:
            break
        diff = change.diff or ""
        parts.append(diff)
        budget -= len(diff)
    return "\n".join(parts)
