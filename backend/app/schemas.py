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
    file_size: int
    sha256_hash: Optional[str] = None
    created_at: datetime
    active_token: Optional[AccessTokenResponse] = None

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
