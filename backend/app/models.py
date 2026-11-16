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
    start_page = Column(Integer, nullable=False, default=1)
    end_page = Column(Integer, nullable=False, default=1)
    page_count = Column(Integer, nullable=False, default=1)
    filename = Column(String(255), nullable=False)
    storage_key = Column(String(500), nullable=False) # relative path inside storage/split_cases
    file_size = Column(Integer, default=0)
    sha256_hash = Column(String(64), nullable=True)
    document_type = Column(String(50), default="split", index=True) # 'original' or 'split'
    created_at = Column(DateTime, default=utc_now)

    job = relationship("PDFJob", back_populates="documents")
    tokens = relationship("AccessToken", back_populates="document", cascade="all, delete-orphan")


class AccessToken(Base):
    __tablename__ = "access_tokens"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    document_id = Column(String(36), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    recipient_id = Column(String(36), ForeignKey("messaging_recipients.id", ondelete="SET NULL"), nullable=True, index=True)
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


class MessageTemplate(Base):
    __tablename__ = "message_templates"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    name = Column(String(100), nullable=False)
    channel = Column(String(20), nullable=False) # 'email' or 'whatsapp'
    subject = Column(String(255), nullable=True) # for email
    body = Column(Text, nullable=False)
    fallback_salutation = Column(String(50), default="")
    fallback_name = Column(String(100), default="Valued Client")
    is_default = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)


class MessagingJob(Base):
    __tablename__ = "messaging_jobs"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    title = Column(String(255), nullable=False)
    channel = Column(String(20), nullable=False, index=True) # 'email' or 'whatsapp'
    status = Column(String(50), default="draft", index=True)
    # draft, queued, processing, completed, partially_failed, failed, cancelled
    total_recipients = Column(Integer, default=0)
    valid_recipients = Column(Integer, default=0)
    processed_count = Column(Integer, default=0)
    accepted_count = Column(Integer, default=0)
    delivered_count = Column(Integer, default=0)
    failed_count = Column(Integer, default=0)
    skipped_count = Column(Integer, default=0)
    
    template_id = Column(String(36), nullable=True)
    template_subject = Column(String(255), nullable=True)
    template_body = Column(Text, nullable=False)
    fallback_salutation = Column(String(50), default="")
    fallback_name = Column(String(100), default="Valued Client")
    
    idempotency_key = Column(String(128), unique=True, index=True, nullable=True)
    source_filename = Column(String(255), nullable=True)
    column_mapping_json = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    require_case_pdf = Column(Boolean, default=False)
    
    created_at = Column(DateTime, default=utc_now)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)

    recipients = relationship("MessagingRecipient", back_populates="job", cascade="all, delete-orphan", order_by="MessagingRecipient.row_index")


class MessagingRecipient(Base):
    __tablename__ = "messaging_recipients"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    job_id = Column(String(36), ForeignKey("messaging_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    row_index = Column(Integer, default=0)
    
    raw_name = Column(String(255), nullable=True)
    raw_salutation = Column(String(100), nullable=True)
    raw_email = Column(String(255), nullable=True)
    raw_phone = Column(String(100), nullable=True)
    
    normalized_name = Column(String(255), nullable=True)
    normalized_salutation = Column(String(100), nullable=True)
    normalized_email = Column(String(255), nullable=True)
    normalized_phone = Column(String(100), nullable=True)
    
    personalized_subject = Column(String(255), nullable=True)
    personalized_body = Column(Text, nullable=True)
    
    status = Column(String(50), default="pending", index=True)
    # pending, accepted, sent, delivered, failed, skipped
    is_valid_for_channel = Column(Boolean, default=True)
    skip_reason = Column(String(255), nullable=True)
    error_message = Column(Text, nullable=True)
    
    provider_message_id = Column(String(255), nullable=True, index=True)
    provider_response = Column(Text, nullable=True)
    retry_count = Column(Integer, default=0)
    
    # Feature 1: Associated Case PDF Document Information
    document_id = Column(String(36), ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True)
    document_filename = Column(String(255), nullable=True)
    document_link = Column(String(500), nullable=True)

    # Feature 2: Distinct Tracking Timestamps (UTC in database)
    submitted_at = Column(DateTime, nullable=True)
    accepted_at = Column(DateTime, nullable=True)
    delivered_at = Column(DateTime, nullable=True)
    bounced_at = Column(DateTime, nullable=True)
    failed_at = Column(DateTime, nullable=True)

    # Email and Document Tracking Telemetry (UTC in database)
    first_opened_at = Column(DateTime, nullable=True)
    last_opened_at = Column(DateTime, nullable=True)
    open_count = Column(Integer, default=0)
    first_document_accessed_at = Column(DateTime, nullable=True)
    last_document_accessed_at = Column(DateTime, nullable=True)
    document_access_count = Column(Integer, default=0)
    document_download_count = Column(Integer, default=0)

    created_at = Column(DateTime, default=utc_now)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now)

    job = relationship("MessagingJob", back_populates="recipients")
    document = relationship("Document")
    events = relationship("EmailDeliveryEvent", back_populates="recipient", cascade="all, delete-orphan", order_by="EmailDeliveryEvent.event_timestamp.asc()")


class EmailDeliveryEvent(Base):
    __tablename__ = "email_delivery_events"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    recipient_id = Column(String(36), ForeignKey("messaging_recipients.id", ondelete="CASCADE"), nullable=False, index=True)
    job_id = Column(String(36), ForeignKey("messaging_jobs.id", ondelete="CASCADE"), nullable=True, index=True)
    event_type = Column(String(50), nullable=False, index=True) 
    # queued, sending, accepted, sent, delivered, soft_bounce, hard_bounce, bounced, failed, cancelled
    event_timestamp = Column(DateTime, nullable=False, default=utc_now, index=True)
    provider_message_id = Column(String(255), nullable=True, index=True)
    details = Column(Text, nullable=True) # Safe JSON payload / reason
    created_at = Column(DateTime, default=utc_now)

    recipient = relationship("MessagingRecipient", back_populates="events")


class User(Base):
    __tablename__ = "users"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    username = Column(String(100), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    role = Column(String(50), nullable=False, default="admin", index=True) # "admin" or "bank"
    full_name = Column(String(150), nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utc_now)
    last_login_at = Column(DateTime, nullable=True)


class EmailSuppression(Base):
    """
    Suppression list to protect sender domain reputation:
    Prevents sending to hard-bounced addresses, spam complainants, or unsubscription requests.
    """
    __tablename__ = "email_suppressions"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    email = Column(String(255), unique=True, nullable=False, index=True)
    reason = Column(String(50), nullable=False, index=True) # hard_bounce, spam_complaint, unsubscribed, manual_block
    source = Column(String(50), default="brevo_webhook") # brevo_webhook, brevo_api_sync, manual
    details = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utc_now)




