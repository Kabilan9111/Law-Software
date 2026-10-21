import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    Column, String, Integer, Float, Boolean, DateTime, ForeignKey, Text
)
from sqlalchemy.orm import relationship
from backend.app.database import Base

def generate_uuid():
    return str(uuid.uuid4())

def utc_now():
    return datetime.now(timezone.utc)

class PDFJob(Base):
    __tablename__ = "pdf_jobs"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    filename = Column(String(255), nullable=False)
    file_size = Column(Integer, default=0)
    total_pages = Column(Integer, default=0)
    storage_path = Column(String(500), nullable=False)
    status = Column(String(50), default="uploaded", index=True) 
    # uploaded, processing, needs_review, ready_to_split, splitting, completed, failed
    progress_percent = Column(Integer, default=0)
    current_stage = Column(String(100), default="Uploaded")
    error_message = Column(Text, nullable=True)
    config_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    cases = relationship("DetectedCase", back_populates="job", cascade="all, delete-orphan", order_by="DetectedCase.start_page")
    documents = relationship("Document", back_populates="job", cascade="all, delete-orphan")


class DetectedCase(Base):
    __tablename__ = "detected_cases"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    job_id = Column(String(36), ForeignKey("pdf_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    case_reference = Column(String(255), nullable=False)
    sequence_number = Column(Integer, nullable=False)
    start_page = Column(Integer, nullable=False) # 1-based
    end_page = Column(Integer, nullable=False)   # 1-based
    total_pages = Column(Integer, nullable=False)
    confidence_status = Column(String(50), default="CONFIDENT")
    # CONFIDENT, UNCERTAIN_GAP, UNCERTAIN_OCR, DUPLICATE_NUMBER, BODY_MATCH, MANUALLY_EDITED, CONFIRMED
    confidence_score = Column(Float, default=1.0)
    warnings = Column(Text, default="[]") # JSON list
    marker_text = Column(String(500), default="")
    is_confirmed = Column(Boolean, default=False)
    split_status = Column(String(50), default="pending") # pending, completed, failed
    document_id = Column(String(36), nullable=True)
    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    job = relationship("PDFJob", back_populates="cases")


class Document(Base):
    __tablename__ = "documents"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    job_id = Column(String(36), ForeignKey("pdf_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    case_id = Column(String(36), nullable=True, index=True)
    case_reference = Column(String(255), nullable=False)
    sequence_number = Column(Integer, nullable=False)
    start_page = Column(Integer, nullable=False)
    end_page = Column(Integer, nullable=False)
    page_count = Column(Integer, nullable=False)
    filename = Column(String(255), nullable=False)
    storage_key = Column(String(500), nullable=False) # relative path inside storage/split_cases
    file_size = Column(Integer, default=0)
    sha256_hash = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=utc_now)

    job = relationship("PDFJob", back_populates="documents")
    tokens = relationship("AccessToken", back_populates="document", cascade="all, delete-orphan")


class AccessToken(Base):
    __tablename__ = "access_tokens"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    document_id = Column(String(36), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    token = Column(String(128), unique=True, nullable=False, index=True)
    is_active = Column(Boolean, default=True, index=True)
    expires_at = Column(DateTime, nullable=True)
    access_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=utc_now)
    revoked_at = Column(DateTime, nullable=True)
    revoked_reason = Column(String(255), nullable=True)

    document = relationship("Document", back_populates="tokens")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    event_type = Column(String(50), nullable=False, index=True)
    job_id = Column(String(36), nullable=True, index=True)
    document_id = Column(String(36), nullable=True, index=True)
    case_id = Column(String(36), nullable=True)
    ip_address = Column(String(50), nullable=True)
    user_agent = Column(String(255), nullable=True)
    details = Column(Text, nullable=True) # JSON payload
    timestamp = Column(DateTime, default=utc_now, index=True)
