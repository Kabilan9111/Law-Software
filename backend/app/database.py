from typing import Optional, Dict, Any, overload
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from app.config import settings

@overload
def normalize_database_url(url: None) -> None:
    ...

@overload
def normalize_database_url(url: str) -> str:
    ...

def normalize_database_url(url: Optional[str]) -> Optional[str]:
    """
    Normalizes database connection URLs for SQLAlchemy 2.x and psycopg2 compatibility.
    - Converts legacy 'postgres://' (common in Heroku/Render) to 'postgresql+psycopg2://'
    - Converts generic 'postgresql://' without specified driver to 'postgresql+psycopg2://'
    - Preserves 'sqlite://' and explicit dialect drivers (e.g., 'postgresql+asyncpg://')
    """
    if url is None:
        return None
    trimmed = str(url).strip()
    if not trimmed:
        return ""
    if trimmed.startswith("postgres://"):
        return trimmed.replace("postgres://", "postgresql+psycopg2://", 1)
    if trimmed.startswith("postgresql://") and not trimmed.startswith("postgresql+"):
        return trimmed.replace("postgresql://", "postgresql+psycopg2://", 1)
    return trimmed


# Configure SQLite or PostgreSQL
raw_db_url: str = getattr(settings, "DATABASE_URL", None) or "sqlite:///./storage/lexflow.db"
db_url: str = normalize_database_url(raw_db_url) or "sqlite:///./storage/lexflow.db"

connect_args: Dict[str, Any] = {}
if db_url.startswith("sqlite"):
    connect_args = {"check_same_thread": False}
elif db_url.startswith("postgresql"):
    connect_args = {"connect_timeout": 10}

engine = create_engine(
    db_url,
    connect_args=connect_args,
    pool_pre_ping=True
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

class Base(DeclarativeBase):
    pass

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def init_db():
    from app import models # noqa: F401
    Base.metadata.create_all(bind=engine)
    
    # Auto-migrate SQLite and PostgreSQL columns if not present
    from sqlalchemy import inspect, text
    inspector = inspect(engine)
    is_postgres = engine.dialect.name == "postgresql"
    dt_type = "TIMESTAMP" if is_postgres else "DATETIME"
    if "messaging_recipients" in inspector.get_table_names():
        existing_cols = {c["name"] for c in inspector.get_columns("messaging_recipients")}
        new_cols = [
            ("document_id", "VARCHAR(36)"),
            ("document_filename", "VARCHAR(255)"),
            ("document_link", "VARCHAR(500)"),
            ("submitted_at", dt_type),
            ("accepted_at", dt_type),
            ("delivered_at", dt_type),
            ("bounced_at", dt_type),
            ("failed_at", dt_type),
            ("first_opened_at", dt_type),
            ("last_opened_at", dt_type),
            ("open_count", "INTEGER DEFAULT 0"),
            ("first_document_accessed_at", dt_type),
            ("last_document_accessed_at", dt_type),
            ("document_access_count", "INTEGER DEFAULT 0"),
            ("document_download_count", "INTEGER DEFAULT 0"),
        ]
        with engine.begin() as conn:
            for col_name, col_type in new_cols:
                if col_name not in existing_cols:
                    conn.execute(text(f"ALTER TABLE messaging_recipients ADD COLUMN {col_name} {col_type}"))

    if "access_tokens" in inspector.get_table_names():
        existing_tok_cols = {c["name"] for c in inspector.get_columns("access_tokens")}
        if "recipient_id" not in existing_tok_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE access_tokens ADD COLUMN recipient_id VARCHAR(36)"))

    if "messaging_jobs" in inspector.get_table_names():
        existing_job_cols = {c["name"] for c in inspector.get_columns("messaging_jobs")}
        if "require_case_pdf" not in existing_job_cols:
            bool_type = "BOOLEAN DEFAULT FALSE" if is_postgres else "BOOLEAN DEFAULT 0"
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE messaging_jobs ADD COLUMN require_case_pdf {bool_type}"))

    # Seed default Admin and Bank accounts with secure bcrypt hashes
    from app.auth import init_default_users
    init_session = SessionLocal()
    try:
        init_default_users(init_session)
    finally:
        init_session.close()



