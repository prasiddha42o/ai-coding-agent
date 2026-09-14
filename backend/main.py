"""FastAPI application entrypoint."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.api.routes import auth, files, knowledge_graph, plans, repositories, sessions
from backend.core.config import get_settings
from backend.core.exceptions import AppError
from backend.core.logging import configure_logging
from backend.database.session import SessionLocal
from backend.services.repository_service import fail_interrupted_imports

settings = get_settings()
configure_logging("DEBUG" if settings.debug else "INFO")


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        with SessionLocal() as db:
            interrupted = fail_interrupted_imports(db)
        if interrupted:
            logger.warning("Marked %d interrupted repository import(s) as failed", interrupted)
    except Exception:  # noqa: BLE001 — a DB hiccup here shouldn't stop the API from booting
        logger.exception("Could not check for interrupted repository imports")
    yield


app = FastAPI(
    title="AI Coding Agent API",
    description="Multi-agent software engineering assistant backend.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.get("/health", tags=["health"])
async def health_check() -> dict:
    return {"status": "ok", "environment": settings.environment}


app.include_router(auth.router, prefix=settings.api_v1_prefix)
app.include_router(repositories.router, prefix=settings.api_v1_prefix)
app.include_router(files.router, prefix=settings.api_v1_prefix)
app.include_router(knowledge_graph.router, prefix=settings.api_v1_prefix)
app.include_router(sessions.router, prefix=settings.api_v1_prefix)
app.include_router(plans.router, prefix=settings.api_v1_prefix)
