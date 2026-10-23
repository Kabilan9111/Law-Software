import os
import json
import uuid
import logging
from pathlib import Path
from typing import List, Optional
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query, Request, status
from sqlalchemy.orm import Session
from sqlalchemy import desc

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.models import (
    MessagingJob, MessagingRecipient, MessageTemplate, AuditLog, utc_now
)
from backend.app.schemas import (
    SpreadsheetUploadResponse, ColumnMapping, ValidationRequest,
    ValidationSummaryResponse, RecipientValidationPreview,
    TemplateCreate, TemplateUpdate, TemplateResponse,
    PreviewRequest, PreviewResponse, RenderedPreviewItem,
    MessagingJobCreateRequest, MessagingJobResponse,
    MessagingRecipientResponse, PaginatedRecipientsResponse
)
from backend.app.messaging.spreadsheet import (
    read_spreadsheet_headers_and_sample,
    auto_guess_column_mapping,
    extract_and_validate_all_rows
)
from backend.app.messaging.personalization import (
    personalize_message,
    extract_salutation_and_clean_name,
    sanitize_header_injection
)
from backend.app.messaging.worker import (
    spawn_messaging_worker,
    request_job_cancellation
)
from backend.app.messaging.brevo_provider import BrevoEmailProvider
from backend.app.messaging.twilio_provider import TwilioWhatsAppProvider

logger = logging.getLogger("lexflow.routes.messaging")
router = APIRouter(prefix="/api/messaging", tags=["Bulk Messaging"])


def record_audit(
    db: Session,
    event_type: str,
    request: Optional[Request] = None,
    job_id: Optional[str] = None,
    details: Optional[dict] = None
):
    """Safely logs messaging compliance audit entries."""
    try:
        ip = request.client.host if request and request.client else "127.0.0.1"
        ua = request.headers.get("user-agent", "") if request else ""
        log = AuditLog(
            event_type=event_type,
            job_id=job_id,
            ip_address=ip,
            user_agent=ua[:250],
            details=json.dumps(details or {})
        )
        db.add(log)
        db.commit()
    except Exception as ex:
        logger.error(f"Audit log recording error: {ex}")


# --- 1. Spreadsheet Upload & Column Discovery ---

@router.post("/upload", response_model=SpreadsheetUploadResponse)
async def upload_spreadsheet(
    file: UploadFile = File(...),
    request: Request = None,
    db: Session = Depends(get_db)
):
    """
    Step 1: Upload Excel (.xlsx, .xls) or CSV spreadsheet.
    Detects column names, provides smart mapping suggestion, and sample preview rows.
    """
    filename = file.filename or "spreadsheet.csv"
    suffix = Path(filename).suffix.lower()

    if suffix not in (".xlsx", ".xlsm", ".csv"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file format '{suffix}'. LexFlow supports .xlsx and .csv spreadsheets."
        )

    file_id = str(uuid.uuid4())
    stored_path = settings.MESSAGING_UPLOADS_DIR / f"{file_id}{suffix}"

    try:
        # Read file content safely with size check
        content = await file.read()
        file_size = len(content)

        max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
        if file_size > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Spreadsheet size exceeds limit of {settings.MAX_UPLOAD_SIZE_MB}MB."
            )

        with open(stored_path, "wb") as f:
            f.write(content)

        # Parse headers and inspect sample
        columns, total_rows, sample_rows = read_spreadsheet_headers_and_sample(stored_path, max_sample_rows=10)
        suggested = auto_guess_column_mapping(columns)

        record_audit(
            db, "MESSAGING_SPREADSHEET_UPLOADED", request,
            details={"filename": filename, "total_rows": total_rows, "columns": columns}
        )

        return SpreadsheetUploadResponse(
            file_id=file_id,
            filename=filename,
            file_size=file_size,
            total_rows=total_rows,
            columns=columns,
            sample_rows=sample_rows,
            suggested_mapping=ColumnMapping(
                name_col=suggested.get("name_col") or (columns[0] if columns else ""),
                email_col=suggested.get("email_col"),
                phone_col=suggested.get("phone_col"),
                salutation_col=suggested.get("salutation_col")
            )
        )

    except HTTPException:
        raise
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))
    except Exception as ex:
        logger.exception(f"Error parsing uploaded spreadsheet: {ex}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to parse spreadsheet: {str(ex)}"
        )


# --- 2. Column Mapping & Data Validation ---

@router.post("/validate", response_model=ValidationSummaryResponse)
def validate_spreadsheet(
    payload: ValidationRequest,
    db: Session = Depends(get_db)
):
    """
    Step 1 (cont): Validates recipient rows against the provided column mapping.
    Calculates valid emails, valid phones, missing fields, duplicates, and reasons for invalidity.
    """
    matching_files = list(settings.MESSAGING_UPLOADS_DIR.glob(f"{payload.file_id}.*"))
    if not matching_files:
        raise HTTPException(status_code=404, detail="Spreadsheet file expired or not found. Please re-upload.")

    file_path = matching_files[0]
    mapping_dict = payload.mapping.model_dump()

    try:
        records = extract_and_validate_all_rows(
            file_path=file_path,
            mapping=mapping_dict,
            default_country_code=settings.DEFAULT_COUNTRY_CODE
        )

        valid_email_count = sum(1 for r in records if r["is_valid_email"])
        valid_phone_count = sum(1 for r in records if r["is_valid_phone"])
        dup_email_count = sum(1 for r in records if r["is_duplicate_email"])
        dup_phone_count = sum(1 for r in records if r["is_duplicate_phone"])
        missing_email_count = sum(1 for r in records if not r["raw_email"])
        missing_phone_count = sum(1 for r in records if not r["raw_phone"])
        missing_name_count = sum(1 for r in records if not r["raw_name"])

        # Create previews for all records and track skipped
        all_previews = []
        skipped_previews = []

        for r in records:
            clean_sal, clean_name = extract_salutation_and_clean_name(
                r["raw_name"], r["raw_salutation"],
                payload.default_salutation or "",
                payload.default_name or "Valued Client"
            )
            item = RecipientValidationPreview(
                row_index=r["row_index"],
                name=clean_name,
                salutation=clean_sal,
                email=r["normalized_email"] or r["raw_email"],
                phone=r["normalized_phone"] or r["raw_phone"],
                is_valid_email=r["is_valid_email"],
                is_valid_phone=r["is_valid_phone"],
                email_skip_reason=r["email_skip_reason"],
                phone_skip_reason=r["phone_skip_reason"],
                is_duplicate_email=r["is_duplicate_email"],
                is_duplicate_phone=r["is_duplicate_phone"]
            )
            all_previews.append(item)
            if not r["is_valid_email"] or not r["is_valid_phone"]:
                skipped_previews.append(item)

        return ValidationSummaryResponse(
            total_records=len(records),
            valid_email_count=valid_email_count,
            valid_phone_count=valid_phone_count,
            duplicate_email_count=dup_email_count,
            duplicate_phone_count=dup_phone_count,
            missing_email_count=missing_email_count,
            missing_phone_count=missing_phone_count,
            missing_name_count=missing_name_count,
            sample_records=all_previews,
            all_records=all_previews,
            skipped_records=skipped_previews[:30] # Top 30 skipped reasons
        )

    except Exception as ex:
        logger.exception(f"Error validating spreadsheet rows: {ex}")
        raise HTTPException(status_code=500, detail=f"Validation failed: {str(ex)}")


# --- 3. Message Template Management ---

@router.get("/templates", response_model=List[TemplateResponse])
def list_templates(
    channel: Optional[str] = Query(None, description="'email' or 'whatsapp'"),
    db: Session = Depends(get_db)
):
    """Lists saved message templates filtered optionally by channel."""
    query = db.query(MessageTemplate)
    if channel:
        query = query.filter(MessageTemplate.channel == channel.lower())
    return query.order_by(desc(MessageTemplate.is_default), desc(MessageTemplate.created_at)).all()


@router.post("/templates", response_model=TemplateResponse, status_code=status.HTTP_201_CREATED)
def create_template(
    payload: TemplateCreate,
    request: Request,
    db: Session = Depends(get_db)
):
    """Creates a new reusable email or WhatsApp template."""
    tmpl = MessageTemplate(**payload.model_dump())
    db.add(tmpl)
    db.commit()
    db.refresh(tmpl)
    record_audit(db, "MESSAGE_TEMPLATE_CREATED", request, details={"template_id": tmpl.id, "name": tmpl.name})
    return tmpl


@router.get("/templates/{template_id}", response_model=TemplateResponse)
def get_template(template_id: str, db: Session = Depends(get_db)):
    """Retrieves a specific message template."""
    tmpl = db.query(MessageTemplate).filter(MessageTemplate.id == template_id).first()
    if not tmpl:
        raise HTTPException(status_code=404, detail="Template not found")
    return tmpl


@router.put("/templates/{template_id}", response_model=TemplateResponse)
def update_template(
    template_id: str,
    payload: TemplateUpdate,
    request: Request,
    db: Session = Depends(get_db)
):
    """Updates an existing message template."""
    tmpl = db.query(MessageTemplate).filter(MessageTemplate.id == template_id).first()
    if not tmpl:
        raise HTTPException(status_code=404, detail="Template not found")

    update_data = payload.model_dump(exclude_unset=True)
    for field, val in update_data.items():
        setattr(tmpl, field, val)

    db.commit()
    db.refresh(tmpl)
    record_audit(db, "MESSAGE_TEMPLATE_UPDATED", request, details={"template_id": tmpl.id})
    return tmpl


@router.delete("/templates/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_template(template_id: str, request: Request, db: Session = Depends(get_db)):
    """Deletes a message template."""
    tmpl = db.query(MessageTemplate).filter(MessageTemplate.id == template_id).first()
    if not tmpl:
        raise HTTPException(status_code=404, detail="Template not found")
    db.delete(tmpl)
    db.commit()
    record_audit(db, "MESSAGE_TEMPLATE_DELETED", request, details={"template_id": template_id})
    return None


# --- 4. Personalization & Preview Engine ---

@router.post("/preview", response_model=PreviewResponse)
def preview_personalized_messages(payload: PreviewRequest):
    """
    Step 3 & 4: Personalizes messages for a list of sample recipients,
    verifying salutation guard, whitespace cleanup, and HTML escaping.
    """
    rendered_items: List[RenderedPreviewItem] = []
    channel = payload.channel.lower()

    for idx, r in enumerate(payload.sample_recipients, start=1):
        raw_name = r.get("name") or r.get("raw_name") or ""
        raw_salutation = r.get("salutation") or r.get("raw_salutation") or ""
        email = r.get("email") or r.get("normalized_email") or ""
        phone = r.get("phone") or r.get("normalized_phone") or ""

        dest = email if channel == "email" else phone
        is_valid = bool(dest)
        skip_reason = None if is_valid else f"Missing destination {channel} identifier"

        rendered = personalize_message(
            template_subject=payload.subject if channel == "email" else None,
            template_body=payload.body,
            recipient_data=r,
            fallback_salutation=payload.fallback_salutation or "",
            fallback_name=payload.fallback_name or "Valued Client",
            is_html=(channel == "email")
        )

        rendered_items.append(
            RenderedPreviewItem(
                row_index=idx,
                raw_name=raw_name,
                salutation=rendered["salutation"],
                name=rendered["name"],
                destination=dest,
                personalized_subject=rendered["personalized_subject"],
                personalized_body=rendered["plain_body"],
                html_rendered_body=rendered["html_body"] if channel == "email" else None,
                is_valid=is_valid,
                skip_reason=skip_reason
            )
        )

    return PreviewResponse(
        channel=channel,
        total_previews=len(rendered_items),
        previews=rendered_items
    )


# --- 5. Bulk Messaging Jobs (Enqueue, Track, Cancel) ---

@router.post("/jobs", response_model=MessagingJobResponse, status_code=status.HTTP_201_CREATED)
def create_messaging_job(
    payload: MessagingJobCreateRequest,
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Steps 5, 6, 7: Enqueues a bulk email or WhatsApp dispatch job.
    Uses idempotency checks to prevent duplicate submissions from rapid clicks or retries.
    Processes recipients in background batches.
    """
    # 1. Idempotency Check
    if payload.idempotency_key:
        existing = db.query(MessagingJob).filter(
            MessagingJob.idempotency_key == payload.idempotency_key
        ).first()
        if existing:
            logger.info(f"Idempotent hit for key {payload.idempotency_key}, returning existing job {existing.id}")
            return existing

    # 2. Locate uploaded spreadsheet
    matching_files = list(settings.MESSAGING_UPLOADS_DIR.glob(f"{payload.file_id}.*"))
    if not matching_files:
        raise HTTPException(
            status_code=404,
            detail="Source spreadsheet was not found. Please upload the file again."
        )
    file_path = matching_files[0]

    channel = payload.channel.lower()
    if channel not in ("email", "whatsapp"):
        raise HTTPException(status_code=400, detail="Channel must be 'email' or 'whatsapp'")

    # Provider Readiness Validation
    if channel == "email":
        brevo = BrevoEmailProvider()
        if not brevo.is_configured():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Brevo Email is not configured. Please set BREVO_API_KEY and verified BREVO_SENDER_EMAIL in .env before dispatching."
            )
    elif channel == "whatsapp":
        twilio = TwilioWhatsAppProvider()
        if not twilio.is_configured():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Twilio WhatsApp is not configured. Please set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and TWILIO_WHATSAPP_FROM in .env before dispatching."
            )

    # 3. Parse all records from spreadsheet
    records = extract_and_validate_all_rows(
        file_path=file_path,
        mapping=payload.mapping.model_dump(),
        default_country_code=settings.DEFAULT_COUNTRY_CODE
    )

    if not records:
        raise HTTPException(status_code=400, detail="Spreadsheet contains no data rows.")

    # 4. Filter & Validate Selected Recipients (Enforced on Backend)
    records_by_idx = {r["row_index"]: r for r in records}

    if payload.selected_row_indices is not None:
        if len(payload.selected_row_indices) == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="At least one eligible recipient must be selected for campaign dispatch."
            )

        # Prevent duplicate selection
        if len(payload.selected_row_indices) != len(set(payload.selected_row_indices)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Duplicate recipient row selection detected. Each recipient can only be selected once."
            )

        target_records = []
        for idx in payload.selected_row_indices:
            if idx not in records_by_idx:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Selected recipient row {idx} does not exist in the uploaded spreadsheet."
                )
            r = records_by_idx[idx]
            is_valid = r["is_valid_email"] if channel == "email" else r["is_valid_phone"]
            if not is_valid:
                reason = r["email_skip_reason"] if channel == "email" else r["phone_skip_reason"]
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Selected recipient at row {idx} ({r.get('raw_name') or 'Unnamed'}) is not eligible for {channel} dispatch: {reason or 'invalid contact info'}."
                )
            target_records.append(r)

        total_count = len(target_records)
        valid_count = len(target_records)
    else:
        # Legacy fallback if selected_row_indices was not provided
        valid_count = sum(
            1 for r in records if (r["is_valid_email"] if channel == "email" else r["is_valid_phone"])
        )
        if valid_count == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Zero valid recipients found for channel '{channel}'. Check your column mapping and file data."
            )
        target_records = records
        total_count = len(records)

    # 5. Create Job Record
    job = MessagingJob(
        title=payload.title,
        channel=channel,
        status="queued",
        total_recipients=total_count,
        valid_recipients=valid_count,
        template_id=payload.template_id,
        template_subject=payload.subject if channel == "email" else None,
        template_body=payload.body,
        fallback_salutation=payload.fallback_salutation or "",
        fallback_name=payload.fallback_name or "Valued Client",
        idempotency_key=payload.idempotency_key,
        source_filename=file_path.name,
        column_mapping_json=json.dumps(payload.mapping.model_dump())
    )
    db.add(job)
    db.flush() # obtain job.id

    # 6. Pre-generate and store recipient entries (strictly for target_records)
    recipients_to_insert = []
    for r in target_records:
        is_valid = r["is_valid_email"] if channel == "email" else r["is_valid_phone"]
        skip_reason = r["email_skip_reason"] if channel == "email" else r["phone_skip_reason"]

        # Render personalized messages
        personalized = personalize_message(
            template_subject=payload.subject if channel == "email" else None,
            template_body=payload.body,
            recipient_data=r,
            fallback_salutation=payload.fallback_salutation or "",
            fallback_name=payload.fallback_name or "Valued Client",
            is_html=(channel == "email")
        )

        rec = MessagingRecipient(
            job_id=job.id,
            row_index=r["row_index"],
            raw_name=r["raw_name"],
            raw_salutation=r["raw_salutation"],
            raw_email=r["raw_email"],
            raw_phone=r["raw_phone"],
            normalized_name=personalized["name"],
            normalized_salutation=personalized["salutation"],
            normalized_email=r["normalized_email"],
            normalized_phone=r["normalized_phone"],
            personalized_subject=personalized["personalized_subject"],
            personalized_body=personalized["plain_body"],
            status="pending" if is_valid else "skipped",
            is_valid_for_channel=is_valid,
            skip_reason=skip_reason if not is_valid else None
        )
        recipients_to_insert.append(rec)

    db.bulk_save_objects(recipients_to_insert)
    db.commit()
    db.refresh(job)

    # 7. Record Audit Log
    record_audit(
        db, "MESSAGING_JOB_DISPATCHED", request, job_id=job.id,
        details={
            "title": job.title,
            "channel": job.channel,
            "total": job.total_recipients,
            "valid": job.valid_recipients
        }
    )

    # 8. Spawn background worker thread
    spawn_messaging_worker(job.id)

    return job


@router.get("/jobs", response_model=List[MessagingJobResponse])
def list_messaging_jobs(
    channel: Optional[str] = None,
    limit: int = 50,
    db: Session = Depends(get_db)
):
    """Step 8: Returns list of past campaigns and active messaging jobs."""
    query = db.query(MessagingJob)
    if channel:
        query = query.filter(MessagingJob.channel == channel.lower())
    return query.order_by(desc(MessagingJob.created_at)).limit(limit).all()


@router.get("/jobs/{job_id}", response_model=MessagingJobResponse)
def get_messaging_job(job_id: str, db: Session = Depends(get_db)):
    """Retrieves current progress, counts, and status of a messaging job."""
    job = db.query(MessagingJob).filter(MessagingJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Messaging job not found")
    return job


@router.get("/jobs/{job_id}/recipients", response_model=PaginatedRecipientsResponse)
def list_job_recipients(
    job_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    status_filter: Optional[str] = None,
    db: Session = Depends(get_db)
):
    """
    Step 8: Drilldown inspection of individual recipient results,
    statuses (accepted, failed, skipped), provider message IDs, and failure reasons.
    """
    query = db.query(MessagingRecipient).filter(MessagingRecipient.job_id == job_id)
    if status_filter:
        query = query.filter(MessagingRecipient.status == status_filter.lower())

    total = query.count()
    recipients = query.order_by(MessagingRecipient.row_index).offset((page - 1) * page_size).limit(page_size).all()

    return PaginatedRecipientsResponse(
        total=total,
        page=page,
        page_size=page_size,
        recipients=recipients
    )


@router.post("/jobs/{job_id}/cancel")
def cancel_messaging_job(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db)
):
    """Step 7: Gracefully cancels an in-progress or queued messaging job."""
    job = db.query(MessagingJob).filter(MessagingJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Messaging job not found")

    if job.status in ("completed", "failed", "partially_failed", "cancelled"):
        return {"message": f"Job is already finalized in state '{job.status}'."}

    # Signal worker thread
    request_job_cancellation(job_id)
    job.status = "cancelled"
    job.completed_at = utc_now()
    db.commit()

    record_audit(db, "MESSAGING_JOB_CANCELLED", request, job_id=job_id)
    return {"message": f"Job {job_id} cancellation requested.", "status": "cancelled"}


# --- 6. Provider Webhooks (Twilio Status Callback) ---

@router.post("/webhooks/twilio")
async def twilio_status_callback(request: Request, db: Session = Depends(get_db)):
    """
    Step 6: Receives Twilio status callbacks (e.g. MessageSid, MessageStatus).
    Updates matching recipient to 'sent', 'delivered', 'undelivered', or 'failed'.
    """
    try:
        form_data = await request.form()
        message_sid = form_data.get("MessageSid")
        message_status = form_data.get("MessageStatus") # e.g. sent, delivered, failed, undelivered

        if not message_sid or not message_status:
            return {"status": "ignored"}

        recipient = db.query(MessagingRecipient).filter(
            MessagingRecipient.provider_message_id == message_sid
        ).first()

        if recipient:
            recipient.status = message_status.lower()
            if message_status.lower() == "delivered":
                job = db.query(MessagingJob).filter(MessagingJob.id == recipient.job_id).first()
                if job:
                    job.delivered_count += 1
            db.commit()
            logger.info(f"Twilio callback updated recipient {recipient.id} to status: {message_status}")

        return {"status": "success"}

    except Exception as ex:
        logger.error(f"Error processing Twilio status webhook: {ex}")
        return {"status": "error", "detail": str(ex)}


# --- 7. Provider Readiness Status ---

@router.get("/providers/status")
def get_providers_status():
    """
    Returns non-sensitive readiness and configuration status for Brevo Email and Twilio WhatsApp.
    Security: Strictly prevents leaking API keys or tokens.
    """
    brevo = BrevoEmailProvider()
    twilio = TwilioWhatsAppProvider()

    return {
        "email": {
            "provider": "Brevo",
            "configured": brevo.is_configured(),
            "sender_email": brevo.sender_email if brevo.is_configured() else (settings.BREVO_SENDER_EMAIL or None),
            "sender_name": brevo.sender_name if brevo.is_configured() else (settings.BREVO_SENDER_NAME or None),
        },
        "whatsapp": {
            "provider": "Twilio",
            "configured": twilio.is_configured(),
            "whatsapp_from": twilio.from_number if twilio.is_configured() else (settings.TWILIO_WHATSAPP_FROM or None),
        }
    }
