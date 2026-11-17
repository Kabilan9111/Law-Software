import uuid
from datetime import datetime, timezone
from typing import Optional
from sqlalchemy import (
    String, Integer, Float, Boolean, DateTime, ForeignKey, Text
)
from sqlalchemy.orm import relationship, Mapped, mapped_column
from app.database import Base

def generate_uuid() -> str:
    return str(uuid.uuid4())

def utc_now() -> datetime:
    return datetime.now(timezone.utc)

class PDFJob(Base):
    __tablename__ = "pdf_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    total_pages: Mapped[int] = mapped_column(Integer, default=0)
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(50), default="uploaded", index=True)
    # uploaded, processing, needs_review, ready_to_split, splitting, completed, failed
    progress_percent: Mapped[int] = mapped_column(Integer, default=0)
    current_stage: Mapped[str] = mapped_column(String(100), default="Uploaded")
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    config_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)

    cases = relationship("DetectedCase", back_populates="job", cascade="all, delete-orphan", order_by="DetectedCase.start_page")
    documents = relationship("Document", back_populates="job", cascade="all, delete-orphan")


class DetectedCase(Base):
    __tablename__ = "detected_cases"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("pdf_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    case_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    start_page: Mapped[int] = mapped_column(Integer, nullable=False) # 1-based
    end_page: Mapped[int] = mapped_column(Integer, nullable=False)   # 1-based
    total_pages: Mapped[int] = mapped_column(Integer, nullable=False)
    confidence_status: Mapped[str] = mapped_column(String(50), default="CONFIDENT")
    # CONFIDENT, UNCERTAIN_GAP, UNCERTAIN_OCR, DUPLICATE_NUMBER, BODY_MATCH, MANUALLY_EDITED, CONFIRMED
    confidence_score: Mapped[float] = mapped_column(Float, default=1.0)
    warnings: Mapped[str] = mapped_column(Text, default="[]") # JSON list
    marker_text: Mapped[Optional[str]] = mapped_column(String(500), default="")
    is_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    split_status: Mapped[str] = mapped_column(String(50), default="pending") # pending, completed, failed
    document_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)

    job = relationship("PDFJob", back_populates="cases")


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("pdf_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    case_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    case_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    start_page: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    end_page: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False) # relative path inside storage/split_cases
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    sha256_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    document_type: Mapped[str] = mapped_column(String(50), default="split", index=True) # 'original' or 'split'
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now)

    job = relationship("PDFJob", back_populates="documents")
    tokens = relationship("AccessToken", back_populates="document", cascade="all, delete-orphan")


class AccessToken(Base):
    __tablename__ = "access_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    document_id: Mapped[str] = mapped_column(String(36), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    recipient_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("messaging_recipients.id", ondelete="SET NULL"), nullable=True, index=True)
    token: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    access_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    revoked_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    document = relationship("Document", back_populates="tokens")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    job_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    document_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    case_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    ip_address: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    user_agent: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True) # JSON payload
    timestamp: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now, index=True)


class MessageTemplate(Base):
    __tablename__ = "message_templates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), nullable=False) # 'email' or 'whatsapp'
    subject: Mapped[Optional[str]] = mapped_column(String(255), nullable=True) # for email
    body: Mapped[str] = mapped_column(Text, nullable=False)
    fallback_salutation: Mapped[str] = mapped_column(String(50), default="")
    fallback_name: Mapped[str] = mapped_column(String(100), default="Valued Client")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class MessagingJob(Base):
    __tablename__ = "messaging_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), nullable=False, index=True) # 'email' or 'whatsapp'
    status: Mapped[str] = mapped_column(String(50), default="draft", index=True)
    # draft, queued, processing, completed, partially_failed, failed, cancelled
    total_recipients: Mapped[int] = mapped_column(Integer, default=0)
    valid_recipients: Mapped[int] = mapped_column(Integer, default=0)
    processed_count: Mapped[int] = mapped_column(Integer, default=0)
    accepted_count: Mapped[int] = mapped_column(Integer, default=0)
    delivered_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    
    template_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    template_subject: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    template_body: Mapped[str] = mapped_column(Text, nullable=False)
    fallback_salutation: Mapped[str] = mapped_column(String(50), default="")
    fallback_name: Mapped[str] = mapped_column(String(100), default="Valued Client")
    
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), unique=True, index=True, nullable=True)
    source_filename: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    column_mapping_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    require_case_pdf: Mapped[bool] = mapped_column(Boolean, default=False)
    
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    recipients = relationship("MessagingRecipient", back_populates="job", cascade="all, delete-orphan", order_by="MessagingRecipient.row_index")


class MessagingRecipient(Base):
    __tablename__ = "messaging_recipients"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("messaging_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    row_index: Mapped[int] = mapped_column(Integer, default=0)
    
    raw_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    raw_salutation: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    raw_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    raw_phone: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    
    normalized_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    normalized_salutation: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    normalized_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    normalized_phone: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    
    personalized_subject: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    personalized_body: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    
    status: Mapped[str] = mapped_column(String(50), default="pending", index=True)
    # pending, accepted, sent, delivered, failed, skipped
    is_valid_for_channel: Mapped[bool] = mapped_column(Boolean, default=True)
    skip_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    
    provider_message_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    provider_response: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    
    # Feature 1: Associated Case PDF Document Information
    document_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True)
    document_filename: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    document_link: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)

    # Feature 2: Distinct Tracking Timestamps (UTC in database)
    submitted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    bounced_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    failed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Email and Document Tracking Telemetry (UTC in database)
    first_opened_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_opened_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    open_count: Mapped[int] = mapped_column(Integer, default=0)
    first_document_accessed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_document_accessed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    document_access_count: Mapped[int] = mapped_column(Integer, default=0)
    document_download_count: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)

    job = relationship("MessagingJob", back_populates="recipients")
    document = relationship("Document")
    events = relationship("EmailDeliveryEvent", back_populates="recipient", cascade="all, delete-orphan", order_by="EmailDeliveryEvent.event_timestamp.asc()")


class EmailDeliveryEvent(Base):
    __tablename__ = "email_delivery_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    recipient_id: Mapped[str] = mapped_column(String(36), ForeignKey("messaging_recipients.id", ondelete="CASCADE"), nullable=False, index=True)
    job_id: Mapped[Optional[str]] = mapped_column(String(36), ForeignKey("messaging_jobs.id", ondelete="CASCADE"), nullable=True, index=True)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    # queued, sending, accepted, sent, delivered, soft_bounce, hard_bounce, bounced, failed, cancelled
    event_timestamp: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, index=True)
    provider_message_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True) # Safe JSON payload / reason
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now)

    recipient = relationship("MessagingRecipient", back_populates="events")


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    username: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(50), nullable=False, default="admin", index=True) # "admin" or "bank"
    full_name: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class EmailSuppression(Base):
    """
    Suppression list to protect sender domain reputation:
    Prevents sending to hard-bounced addresses, spam complainants, or unsubscription requests.
    """
    __tablename__ = "email_suppressions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    reason: Mapped[str] = mapped_column(String(50), nullable=False, index=True) # hard_bounce, spam_complaint, unsubscribed, manual_block
    source: Mapped[str] = mapped_column(String(50), default="brevo_webhook") # brevo_webhook, brevo_api_sync, manual
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, default=utc_now)
