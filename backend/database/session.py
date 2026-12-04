"""SQLAlchemy engine, session factory, and declarative base."""
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from backend.core.config import get_settings

settings = get_settings()

engine = create_engine(
    settings.database_url,
    # No pool_pre_ping: its SELECT 1 costs a full network round trip on
    # every request, which against a distant Neon region was ~0.4-0.9 s
    # per click. pool_recycle below retires connections before Neon's
    # idle timeout drops them instead.
    # Recycle pooled connections every 5 minutes rather than holding them
    # indefinitely — serverless Postgres providers commonly close idle
    # server-side connections well under typical pool lifetimes, and
    # proactive recycling avoids depending on pre_ping to catch every case.
    pool_recycle=300,
    connect_args={"connect_timeout": 10},
    future=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    """Base class for all ORM models."""


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a request-scoped DB session."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
