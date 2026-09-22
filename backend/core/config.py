"""Application configuration, sourced from environment variables / .env."""
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Anchored to this file rather than the process's working directory: the
# docs run uvicorn/pytest from the repo root but Alembic from backend/, and
# both need to see the same backend/.env and the same workspace directory.
BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent

_INSECURE_DEFAULT_JWT_SECRET = "change-me-in-production"


def resolve_project_path(value: str | Path) -> Path:
    """Absolute paths pass through; relative ones (e.g. the default
    "backend/workspaces", and every Repository.local_path stored with it)
    resolve against the project root instead of the current directory."""
    path = Path(value)
    return path if path.is_absolute() else PROJECT_ROOT / path


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    environment: Literal["development", "test", "production"] = "development"
    debug: bool = True

    # API
    api_v1_prefix: str = "/api/v1"
    cors_origins: list[str] = ["http://localhost:3000"]

    # Database
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/ai_coding_agent"

    @field_validator("database_url")
    @classmethod
    def _use_psycopg3_driver(cls, value: str) -> str:
        """Every hosted Postgres provider (Neon, Supabase, Render, Railway,
        ...) hands you a bare `postgresql://` or `postgres://` connection
        string. SQLAlchemy takes that to mean the legacy psycopg2 driver,
        which this project doesn't install — it uses psycopg3. Rewriting
        the scheme here means pasting a provider's connection string
        straight into .env just works, instead of failing at engine-creation
        time with a ModuleNotFoundError that gives no hint why.
        """
        for bare_scheme in ("postgresql://", "postgres://"):
            if value.startswith(bare_scheme):
                return "postgresql+psycopg://" + value[len(bare_scheme):]
        return value

    # Auth
    jwt_secret_key: str = _INSECURE_DEFAULT_JWT_SECRET
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 14

    # LLM provider
    llm_provider: Literal["anthropic", "ollama", "mock"] = "anthropic"
    anthropic_api_key: str | None = None
    # Must support structured outputs (output_config.format) and effort —
    # see services/llm_client.py.
    anthropic_model: str = "claude-opus-5-5"

    # Ollama: a free local model, no API key (see docs/setup.md). From the
    # backend container, use http://host.docker.internal:11434 instead.
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5-coder:7b"
    ollama_num_ctx: int = 16_384
    # Local models on a laptop are slow; a full-file rewrite can take minutes.
    ollama_timeout_seconds: float = 600

    # Repository storage
    workspaces_dir: str = "backend/workspaces"
    uploads_dir: str = "backend/uploads"
    max_upload_size_mb: int = 200

    # Background execution
    command_timeout_seconds: int = 120

    @model_validator(mode="after")
    def _require_real_jwt_secret_in_production(self) -> "Settings":
        # Anyone who knows the default can mint valid tokens for any user.
        if self.environment == "production" and self.jwt_secret_key == _INSECURE_DEFAULT_JWT_SECRET:
            raise ValueError("JWT_SECRET_KEY must be set to a real secret when ENVIRONMENT=production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
