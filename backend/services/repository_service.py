"""Repository import (GitHub clone / ZIP upload), refresh, and deletion."""
import logging
import re
import shutil
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import git
from fastapi import UploadFile
from sqlalchemy.orm import Session

from backend.core.config import get_settings, resolve_project_path
from backend.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from backend.database.session import SessionLocal
from backend.models.enums import RepositorySourceType, RepositoryStatus
from backend.models.repository import Repository
from backend.models.user import User
from backend.repositories import repository_repository
from backend.services.knowledge_graph_service import build_knowledge_graph
from backend.tools.git_ops import ensure_git_repo
from backend.tools.metadata_extractor import extract_metadata
from backend.utils.fs import flatten_single_root, safe_extract_zip, slugify

logger = logging.getLogger(__name__)

# Restricted to https://github.com/<owner>/<repo> to avoid the clone target
# being used as an SSRF/arbitrary-command vector (no ssh://, file://, or
# other-host URLs).
_GITHUB_URL_RE = re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")


def _validate_github_url(url: str) -> re.Match:
    match = _GITHUB_URL_RE.match(url.strip())
    if not match:
        raise ValidationAppError(
            "source_url must look like https://github.com/<owner>/<repo>"
        )
    return match


def get_owned_repository(db: Session, repository_id: uuid.UUID, owner_id: uuid.UUID) -> Repository:
    repository = repository_repository.get_by_id(db, repository_id)
    if repository is None:
        raise NotFoundError("Repository not found")
    if repository.owner_id != owner_id:
        raise ForbiddenError("You do not have access to this repository")
    return repository


def list_repositories(db: Session, owner_id: uuid.UUID) -> list[Repository]:
    return repository_repository.list_by_owner(db, owner_id)


_SETTLING_STATUSES = (RepositoryStatus.PENDING, RepositoryStatus.CLONING, RepositoryStatus.INDEXING)


def _run_metadata_extraction(db: Session, repository: Repository) -> Repository:
    """Extract metadata, build the knowledge graph, and mark the repo ready."""
    repository.status = RepositoryStatus.INDEXING
    db.commit()

    try:
        metadata = extract_metadata(repository.workspace_path)
        build_knowledge_graph(db, repository)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Indexing failed for repository %s", repository.id)
        db.rollback()
        return _mark_error(db, repository, f"Indexing failed: {exc}")

    repository.metadata_json = metadata.model_dump()
    repository.status = RepositoryStatus.READY
    repository.error_message = None
    repository.last_indexed_at = datetime.now(timezone.utc)
    db.commit()
    return repository


def _mark_error(db: Session, repository: Repository, message: str) -> Repository:
    repository.status = RepositoryStatus.ERROR
    repository.error_message = message
    db.commit()
    return repository


# --- Imports ----------------------------------------------------------------
#
# Each import is split into a fast `start_*` step, run inside the request
# (validation, creating the row), and a slow `run_*` step (clone/extract and
# indexing), which the API runs as a background task via `run_job` so a big
# clone doesn't hold the request open — the frontend polls the repository's
# status until it settles. `import_from_*` run both steps inline.


def start_github_import(
    db: Session, owner: User, source_url: str, name: str | None, branch: str | None
) -> Repository:
    match = _validate_github_url(source_url)
    settings = get_settings()
    repository_id = uuid.uuid4()

    repository = repository_repository.create(
        db,
        id=repository_id,
        owner_id=owner.id,
        name=name or slugify(match.group(2)),
        source_type=RepositorySourceType.GITHUB,
        source_url=source_url.strip(),
        default_branch=branch or "main",
        local_path=str(Path(settings.workspaces_dir) / str(repository_id)),
        status=RepositoryStatus.CLONING,
    )
    db.commit()
    return repository


def run_github_clone(db: Session, repository: Repository, branch: str | None) -> Repository:
    try:
        clone_kwargs = {"depth": 1}
        if branch:
            clone_kwargs["branch"] = branch
        cloned = git.Repo.clone_from(
            repository.source_url, str(repository.workspace_path), **clone_kwargs
        )
        if not cloned.head.is_detached:
            repository.default_branch = cloned.active_branch.name
    except Exception as exc:  # noqa: BLE001 — surfaced as repository.error_message, not a 500
        logger.exception("GitHub clone failed for %s", repository.source_url)
        # A failed clone can leave a partial checkout behind.
        shutil.rmtree(repository.workspace_path, ignore_errors=True)
        return _mark_error(db, repository, f"Clone failed: {exc}")

    return _run_metadata_extraction(db, repository)


def import_from_github(
    db: Session, owner: User, source_url: str, name: str | None, branch: str | None
) -> Repository:
    repository = start_github_import(db, owner, source_url, name, branch)
    return run_github_clone(db, repository, branch)


def start_zip_import(
    db: Session, owner: User, upload_file: UploadFile, name: str | None
) -> tuple[Repository, Path]:
    """Saves the upload to disk *before* creating the row: an oversized
    upload is a 422 for the request, not a repository stuck in ERROR."""
    settings = get_settings()
    repository_id = uuid.uuid4()
    max_bytes = settings.max_upload_size_mb * 1024 * 1024

    tmp_zip_path = resolve_project_path(settings.uploads_dir) / f"{repository_id}.zip"
    tmp_zip_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        size_written = 0
        with open(tmp_zip_path, "wb") as out:
            while chunk := upload_file.file.read(1024 * 1024):
                size_written += len(chunk)
                if size_written > max_bytes:
                    raise ValidationAppError(
                        f"Upload exceeds the {settings.max_upload_size_mb}MB limit"
                    )
                out.write(chunk)
    except BaseException:
        tmp_zip_path.unlink(missing_ok=True)
        raise

    repository = repository_repository.create(
        db,
        id=repository_id,
        owner_id=owner.id,
        name=name or slugify(upload_file.filename or "repository"),
        source_type=RepositorySourceType.ZIP,
        source_url=None,
        default_branch="main",
        local_path=str(Path(settings.workspaces_dir) / str(repository_id)),
        status=RepositoryStatus.CLONING,
    )
    db.commit()
    return repository, tmp_zip_path


def run_zip_extract(db: Session, repository: Repository, tmp_zip_path: Path) -> Repository:
    max_bytes = get_settings().max_upload_size_mb * 1024 * 1024
    try:
        safe_extract_zip(tmp_zip_path, repository.workspace_path, max_bytes)
        flatten_single_root(repository.workspace_path)
        # Git-init now, before any agent ever writes to this working
        # directory — see tools/git_ops.py for why the ordering matters.
        ensure_git_repo(repository.workspace_path)
    except Exception as exc:  # noqa: BLE001
        logger.exception("ZIP import failed for repository %s", repository.id)
        shutil.rmtree(repository.workspace_path, ignore_errors=True)
        return _mark_error(db, repository, str(exc))
    finally:
        tmp_zip_path.unlink(missing_ok=True)

    return _run_metadata_extraction(db, repository)


def import_from_zip(db: Session, owner: User, upload_file: UploadFile, name: str | None) -> Repository:
    repository, tmp_zip_path = start_zip_import(db, owner, upload_file, name)
    return run_zip_extract(db, repository, tmp_zip_path)


def start_refresh(db: Session, repository: Repository) -> Repository:
    if repository.source_type != RepositorySourceType.GITHUB:
        raise ValidationAppError("Only GitHub-sourced repositories can be refreshed")
    if repository.status in _SETTLING_STATUSES:
        raise ConflictError(f"Repository is still {repository.status.value}")
    repository.status = RepositoryStatus.CLONING
    repository.error_message = None
    db.commit()
    return repository


def run_refresh(db: Session, repository: Repository) -> Repository:
    try:
        # --ff-only: if the agent committed locally and upstream moved too,
        # fail with a clear message instead of creating a surprise merge.
        git.Repo(repository.workspace_path).remotes.origin.pull(ff_only=True)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Refresh failed for repository %s", repository.id)
        return _mark_error(db, repository, f"Refresh failed: {exc}")
    return _run_metadata_extraction(db, repository)


def refresh_repository(db: Session, repository: Repository) -> Repository:
    return run_refresh(db, start_refresh(db, repository))


def run_job(job: Callable[..., Repository], repository_id: uuid.UUID, *args: object) -> None:
    """Background-task entrypoint: runs a `run_*` step with its own DB
    session (the request's session is closed by the time this runs)."""
    db = SessionLocal()
    try:
        repository = db.get(Repository, repository_id)
        if repository is None:
            return  # deleted before the job started
        try:
            job(db, repository, *args)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Background job %s failed for repository %s", job.__name__, repository_id)
            db.rollback()
            _mark_error(db, repository, f"Import failed: {exc}")
    finally:
        db.close()


def fail_interrupted_imports(db: Session) -> int:
    """A server restart kills in-flight background jobs; without this their
    repositories would show "cloning…" forever. Called at startup.

    Assumes a single API process (as in docker/ and the docs): with several
    workers, one starting up would also fail imports another is running.
    Moving imports to a real job queue is the fix if that ever changes."""
    interrupted = db.query(Repository).filter(Repository.status.in_(_SETTLING_STATUSES)).all()
    for repository in interrupted:
        repository.status = RepositoryStatus.ERROR
        repository.error_message = "Interrupted by a server restart — refresh or re-import it"
    db.commit()
    return len(interrupted)


def delete_repository(db: Session, repository: Repository) -> None:
    shutil.rmtree(repository.workspace_path, ignore_errors=True)
    repository_repository.delete(db, repository)
    db.commit()
