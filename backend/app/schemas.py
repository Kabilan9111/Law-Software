from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field

# --- Detected Cases Schemas ---

class DetectedCaseBase(BaseModel):
    case_reference: str
    sequence_number: int
    start_page: int
    end_page: int
    total_pages: int
    confidence_status: str
    confidence_score: float
    warnings: List[str] = []
    marker_text: Optional[str] = ""
    is_confirmed: bool = False
    split_status: str = "pending"
    document_id: Optional[str] = None

class DetectedCaseUpdate(BaseModel):
    case_reference: Optional[str] = None
    sequence_number: Optional[int] = None
    start_page: Optional[int] = None
    end_page: Optional[int] = None
    is_confirmed: Optional[bool] = None

class DetectedCaseCreate(BaseModel):
    case_reference: str
    sequence_number: int
    start_page: int
    end_page: int

class DetectedCaseResponse(DetectedCaseBase):
    id: str
    job_id: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

# --- PDF Job Schemas ---

class PDFJobCreate(BaseModel):
    filename: str
    file_size: int

class PDFJobResponse(BaseModel):
    id: str
    filename: str
    file_size: int
    total_pages: int
    status: str
    progress_percent: int
    current_stage: str
    error_message: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    cases_count: Optional[int] = 0

    model_config = ConfigDict(from_attributes=True)

class PDFJobDetailResponse(PDFJobResponse):
    cases: List[DetectedCaseResponse] = []

# --- Document & Access Token Schemas ---

class AccessTokenResponse(BaseModel):
    id: str
    document_id: str
    token: str
    is_active: bool
    expires_at: Optional[datetime] = None
    access_count: int
    created_at: datetime
    revoked_at: Optional[datetime] = None
    revoked_reason: Optional[str] = None
    view_url: str
    download_url: str

    model_config = ConfigDict(from_attributes=True)

class DocumentResponse(BaseModel):
    id: str
    job_id: str
    case_id: Optional[str] = None
    case_reference: str
    sequence_number: int
    start_page: int
    end_page: int
    page_count: int
    filename: str
    original_document_name: Optional[str] = None
    document_type: Optional[str] = "split"
    file_size: int
    sha256_hash: Optional[str] = None
    created_at: datetime
    active_token: Optional[AccessTokenResponse] = None
    view_url: Optional[str] = None
    download_url: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)

class OriginalDocumentResponse(BaseModel):
    id: str
    job_id: str
    filename: str
    file_type: str = "PDF"
    file_size: int = 0
    total_pages: int = 0
    case_reference: str = "—"
    case_references: List[str] = []
    cases_count: int = 0
    splits_count: int = 0
    status: str = "uploaded"
    created_at: datetime
    updated_at: Optional[datetime] = None
    view_url: str
    download_url: str

    model_config = ConfigDict(from_attributes=True)

class RevokeTokenRequest(BaseModel):
    reason: Optional[str] = "Revoked by user"

class RevokeTokenResponse(BaseModel):
    success: bool
    document_id: str
    revoked_at: datetime
    message: str

class GenerateLinkRequest(BaseModel):
    expiry_hours: Optional[int] = None

# --- Audit Log Schemas ---

class AuditLogResponse(BaseModel):
    id: str
    event_type: str
    job_id: Optional[str] = None
    document_id: Optional[str] = None
    case_id: Optional[str] = None
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    details: Optional[str] = None
    timestamp: datetime

    model_config = ConfigDict(from_attributes=True)


# --- Messaging Schemas (Email & WhatsApp) ---

class ColumnMapping(BaseModel):
    name_col: str
    email_col: Optional[str] = None
    phone_col: Optional[str] = None
    salutation_col: Optional[str] = None
    case_ref_col: Optional[str] = None

class SpreadsheetUploadResponse(BaseModel):
    file_id: str
    filename: str
    file_size: int
    total_rows: int
    columns: List[str]
    sample_rows: List[dict]
    suggested_mapping: ColumnMapping

class ValidationRequest(BaseModel):
    file_id: str
    mapping: ColumnMapping
    default_salutation: Optional[str] = ""
    default_name: Optional[str] = "Valued Client"

class RecipientValidationPreview(BaseModel):
    row_index: int
    name: str
    salutation: str
    email: Optional[str] = None
    phone: Optional[str] = None
    is_valid_email: bool
    is_valid_phone: bool
    email_skip_reason: Optional[str] = None
    phone_skip_reason: Optional[str] = None
    is_duplicate_email: bool = False
    is_duplicate_phone: bool = False

class ValidationSummaryResponse(BaseModel):
    total_records: int
    valid_email_count: int
    valid_phone_count: int
    duplicate_email_count: int
    duplicate_phone_count: int
    missing_email_count: int
    missing_phone_count: int
    missing_name_count: int
    sample_records: List[RecipientValidationPreview]
    all_records: Optional[List[RecipientValidationPreview]] = None
    skipped_records: List[RecipientValidationPreview]

# Template Schemas
class TemplateBase(BaseModel):
    name: str
    channel: str # 'email' or 'whatsapp'
    subject: Optional[str] = None
    body: str
    fallback_salutation: Optional[str] = ""
    fallback_name: Optional[str] = "Valued Client"
    is_default: bool = False

class TemplateCreate(TemplateBase):
    pass

class TemplateUpdate(BaseModel):
    name: Optional[str] = None
    subject: Optional[str] = None
    body: Optional[str] = None
    fallback_salutation: Optional[str] = None
    fallback_name: Optional[str] = None
    is_default: Optional[bool] = None

class TemplateResponse(TemplateBase):
    id: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

# Personalization & Preview Schemas
class PreviewRequest(BaseModel):
    channel: str # 'email' or 'whatsapp'
    subject: Optional[str] = None
    body: str
    fallback_salutation: Optional[str] = ""
    fallback_name: Optional[str] = "Valued Client"
    sample_recipients: List[dict]

class RenderedPreviewItem(BaseModel):
    row_index: int
    raw_name: str
    salutation: str
    name: str
    destination: str # email address or phone
    personalized_subject: Optional[str] = None
    personalized_body: str
    html_rendered_body: Optional[str] = None
    is_valid: bool
    skip_reason: Optional[str] = None
    # Feature 1 Case Document Pre-flight Info
    document_filename: Optional[str] = None
    document_timestamp: Optional[datetime] = None
    attachment_available: bool = False
    link_available: bool = False
    document_status_note: Optional[str] = None

class PreviewResponse(BaseModel):
    channel: str
    total_previews: int
    previews: List[RenderedPreviewItem]

# Pre-flight Document Verification Schemas
class PreflightRecipientItem(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    salutation: Optional[str] = None
    row_index: Optional[int] = None

class PreflightDocumentsRequest(BaseModel):
    channel: str = "email"
    recipients: Optional[List[PreflightRecipientItem]] = None
    file_id: Optional[str] = None
    mapping: Optional[ColumnMapping] = None
    selected_row_indices: Optional[List[int]] = None
    fallback_salutation: Optional[str] = ""
    fallback_name: Optional[str] = "Valued Client"

# Job Schemas
class MessagingJobCreateRequest(BaseModel):
    title: str
    channel: str # 'email' or 'whatsapp'
    file_id: str
    mapping: ColumnMapping
    template_id: Optional[str] = None
    subject: Optional[str] = None
    body: str
    fallback_salutation: Optional[str] = ""
    fallback_name: Optional[str] = "Valued Client"
    selected_row_indices: Optional[List[int]] = None
    idempotency_key: Optional[str] = None
    require_case_pdf: Optional[bool] = False

class MessagingJobResponse(BaseModel):
    id: str
    title: str
    channel: str
    status: str
    total_recipients: int
    valid_recipients: int
    processed_count: int
    accepted_count: int
    delivered_count: int
    failed_count: int
    skipped_count: int
    template_subject: Optional[str] = None
    source_filename: Optional[str] = None
    error_message: Optional[str] = None
    require_case_pdf: bool = False
    created_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)

class MessagingRecipientResponse(BaseModel):
    id: str
    job_id: str
    row_index: int
    raw_name: Optional[str] = None
    raw_salutation: Optional[str] = None
    raw_email: Optional[str] = None
    raw_phone: Optional[str] = None
    normalized_name: Optional[str] = None
    normalized_salutation: Optional[str] = None
    normalized_email: Optional[str] = None
    normalized_phone: Optional[str] = None
    personalized_subject: Optional[str] = None
    personalized_body: Optional[str] = None
    status: str
    is_valid_for_channel: bool
    skip_reason: Optional[str] = None
    error_message: Optional[str] = None
    provider_message_id: Optional[str] = None
    retry_count: int
    document_id: Optional[str] = None
    document_filename: Optional[str] = None
    document_link: Optional[str] = None
    submitted_at: Optional[datetime] = None
    accepted_at: Optional[datetime] = None
    delivered_at: Optional[datetime] = None
    bounced_at: Optional[datetime] = None
    failed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

class PaginatedRecipientsResponse(BaseModel):
    total: int
    page: int
    page_size: int
    recipients: List[MessagingRecipientResponse]


# --- Feature 2: Email Tracking Schemas ---

class EmailDeliveryEventResponse(BaseModel):
    id: str
    recipient_id: str
    job_id: Optional[str] = None
    event_type: str
    event_timestamp: datetime
    provider_message_id: Optional[str] = None
    details: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ClientTrackingSummary(BaseModel):
    client_email: str
    client_name: str
    total_emails_sent: int
    latest_job_id: Optional[str] = None
    latest_job_title: Optional[str] = None
    latest_subject: Optional[str] = None
    latest_status: str
    latest_submitted_at: Optional[datetime] = None
    latest_delivered_at: Optional[datetime] = None
    latest_bounced_at: Optional[datetime] = None
    latest_failed_at: Optional[datetime] = None
    latest_updated_at: Optional[datetime] = None
    latest_document_filename: Optional[str] = None
    first_opened_at: Optional[datetime] = None
    last_opened_at: Optional[datetime] = None
    open_count: int = 0
    open_status: str = "Not detected"
    first_document_accessed_at: Optional[datetime] = None
    last_document_accessed_at: Optional[datetime] = None
    document_access_count: int = 0
    document_download_count: int = 0
    document_status: str = "No tracked document access detected"


class ClientEmailRecord(BaseModel):
    recipient_id: str
    job_id: str
    campaign_title: str
    channel: str
    personalized_subject: Optional[str] = None
    status: str
    created_at: datetime
    submitted_at: Optional[datetime] = None
    accepted_at: Optional[datetime] = None
    delivered_at: Optional[datetime] = None
    bounced_at: Optional[datetime] = None
    failed_at: Optional[datetime] = None
    provider_message_id: Optional[str] = None
    error_message: Optional[str] = None
    document_id: Optional[str] = None
    document_filename: Optional[str] = None
    document_link: Optional[str] = None
    first_opened_at: Optional[datetime] = None
    last_opened_at: Optional[datetime] = None
    open_count: int = 0
    open_status: str = "Not detected"
    first_document_accessed_at: Optional[datetime] = None
    last_document_accessed_at: Optional[datetime] = None
    document_access_count: int = 0
    document_download_count: int = 0
    document_status: str = "No tracked document access detected"
    events: List[EmailDeliveryEventResponse] = []

    model_config = ConfigDict(from_attributes=True)


class ClientTrackingDetail(BaseModel):
    client_email: str
    client_name: str
    total_emails: int
    emails: List[ClientEmailRecord]


class PaginatedClientsTrackingResponse(BaseModel):
    total_clients: int
    page: int
    page_size: int
    clients: List[ClientTrackingSummary]


