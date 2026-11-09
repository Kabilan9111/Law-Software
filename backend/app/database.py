from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from backend.app.config import settings

# Configure SQLite or PostgreSQL
connect_args = {}
if settings.DATABASE_URL.startswith("sqlite"):
    connect_args = {"check_same_thread": False}

engine = create_engine(
    settings.DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def init_db():
    from backend.app import models # noqa: F401
    Base.metadata.create_all(bind=engine)
    
    # Auto-migrate SQLite columns if not present
    from sqlalchemy import inspect, text
    inspector = inspect(engine)
    if "messaging_recipients" in inspector.get_table_names():
        existing_cols = {c["name"] for c in inspector.get_columns("messaging_recipients")}
        new_cols = [
            ("document_id", "VARCHAR(36)"),
            ("document_filename", "VARCHAR(255)"),
            ("document_link", "VARCHAR(500)"),
            ("submitted_at", "DATETIME"),
            ("accepted_at", "DATETIME"),
            ("delivered_at", "DATETIME"),
            ("bounced_at", "DATETIME"),
            ("failed_at", "DATETIME"),
            ("first_opened_at", "DATETIME"),
            ("last_opened_at", "DATETIME"),
            ("open_count", "INTEGER DEFAULT 0"),
            ("first_document_accessed_at", "DATETIME"),
            ("last_document_accessed_at", "DATETIME"),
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
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE messaging_jobs ADD COLUMN require_case_pdf BOOLEAN DEFAULT 0"))

    # Seed default Admin and Bank accounts with secure bcrypt hashes
    from backend.app.auth import init_default_users
    init_session = SessionLocal()
    try:
        init_default_users(init_session)
    finally:
        init_session.close()



