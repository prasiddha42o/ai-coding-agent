"""Repository import, listing, refresh, and deletion endpoints."""
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, UploadFile, status
from sqlalchemy.orm import Session

from backend.auth.dependencies import get_current_user
from backend.database.session import get_db
from backend.models.user import User
from backend.schemas.repository import RepositoryCreateFromGithub, RepositoryRead
from backend.services import repository_service

router = APIRouter(prefix="/repositories", tags=["repositories"])


@router.get("", response_model=list[RepositoryRead])
def list_repositories(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list:
    return repository_service.list_repositories(db, current_user.id)


# Imports and refreshes return immediately with status "cloning"; the clone
# or extraction and the indexing pass run as a background task, and the
# client polls GET /repositories/{id} until the status settles.


@router.post("/github", response_model=RepositoryRead, status_code=status.HTTP_201_CREATED)
def import_github_repository(
    payload: RepositoryCreateFromGithub,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    repository = repository_service.start_github_import(
        db, current_user, payload.source_url, payload.name, payload.branch
    )
    background_tasks.add_task(
        repository_service.run_job, repository_service.run_github_clone, repository.id, payload.branch
    )
    return repository


@router.post("/zip", response_model=RepositoryRead, status_code=status.HTTP_201_CREATED)
def import_zip_repository(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    name: str | None = Form(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    repository, tmp_zip_path = repository_service.start_zip_import(db, current_user, file, name)
    background_tasks.add_task(
        repository_service.run_job, repository_service.run_zip_extract, repository.id, tmp_zip_path
    )
    return repository


@router.get("/{repository_id}", response_model=RepositoryRead)
def get_repository(
    repository_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return repository_service.get_owned_repository(db, repository_id, current_user.id)


@router.post("/{repository_id}/refresh", response_model=RepositoryRead)
def refresh_repository(
    repository_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    repository = repository_service.get_owned_repository(db, repository_id, current_user.id)
    repository_service.start_refresh(db, repository)
    background_tasks.add_task(
        repository_service.run_job, repository_service.run_refresh, repository.id
    )
    return repository


@router.delete("/{repository_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_repository(
    repository_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    repository = repository_service.get_owned_repository(db, repository_id, current_user.id)
    repository_service.delete_repository(db, repository)
