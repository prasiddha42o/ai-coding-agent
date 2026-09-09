"""Pydantic schemas for Plan."""
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.models.enums import ComplexityLevel, PlanStatus


class PlanRequest(BaseModel):
    """A natural-language task submitted against a repository session."""

    prompt: str = Field(min_length=1, max_length=10_000)

    @field_validator("prompt")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("prompt must not be blank")
        return value


class PlanStep(BaseModel):
    title: str
    description: str
    affected_files: list[str] = []


class PlanRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_id: uuid.UUID
    user_prompt: str
    summary: str | None
    status: PlanStatus
    complexity: ComplexityLevel
    steps: list[PlanStep]
    affected_files: list[str]
    approved_at: datetime | None
    rejected_at: datetime | None
    created_at: datetime
