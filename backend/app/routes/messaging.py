import os
import json
import uuid
import logging
from pathlib import Path
from typing import List, Optional
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query, Request, status
from sqlalchemy.orm import Session
from sqlalchemy import desc, func, or_

from app.config import settings
from app.database import get_db
from app.storage import storage
from app.models import (
    MessagingJob, MessagingRecipient, MessageTemplate, AuditLog, EmailDeliveryEvent, Document, utc_now
)
from app.schemas import (
    SpreadsheetUploadResponse, ColumnMapping, ValidationRequest,
    ValidationSummaryResponse, RecipientValidationPreview,
    TemplateCreate, TemplateUpdate, TemplateResponse,
    PreviewRequest, PreviewResponse, RenderedPreviewItem,
    MessagingJobCreateRequest, MessagingJobResponse,
    MessagingRecipientResponse, PaginatedRecipientsResponse,
    EmailDeliveryEventResponse, ClientTrackingSummary,
    ClientEmailRecord, ClientTrackingDetail, PaginatedClientsTrackingResponse,
    PreflightDocumentsRequest, PreflightRecipientItem
)
from app.messaging.spreadsheet import (
    read_spreadsheet_headers_and_sample,
    auto_guess_column_mapping,
    extract_and_validate_all_rows
)
from app.messaging.personalization import (
    personalize_message,
    extract_salutation_and_clean_name,
    sanitize_header_injection
)
from app.messaging.case_delivery import (
    find_latest_case_document_for_client,
    get_or_create_secure_document_link,
    inject_case_document_link,
    validate_and_prepare_case_attachment
)
from app.messaging.brevo_sync import sync_brevo_events, _send_time
from app.messaging.dynamodb_tracking import dynamodb_tracking
from app.messaging.suppression import (
    add_email_suppression,
    is_email_suppressed,
    remove_email_suppression,
    list_suppressed_emails
)
from app.messaging.worker import (
    spawn_messaging_worker,
    request_job_cancellation
)
from app.messaging.brevo_provider import BrevoEmailProvider
from app.messaging.twilio_provider import TwilioWhatsAppProvider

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
    request: Request,
    file: UploadFile = File(...),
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
                salutation_col=suggested.get("salutation_col"),
                case_ref_col=suggested.get("case_ref_col"),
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


def _apply_duplicate_email_document_rule(
    db: Session,
    records: List[dict],
    fallback_salutation: str = "",
    fallback_name: str = "Valued Client"
) -> None:
    """
    For rows sharing a normalized email address, allow each row only if a separate
    case document is found for it (not already used by another row with the same email).
    Rows with unique emails do not trigger any document lookup here.
    """
    email_counts: dict = {}
    for r in records:
        ne = r.get("normalized_email")
        if r.get("is_valid_email") and ne:
            email_counts[ne] = email_counts.get(ne, 0) + 1

    if not any(cnt > 1 for cnt in email_counts.values()):
        return

    seen_email_docs: dict = {}
    for r in records:
        ne = r.get("normalized_email")
        if not r.get("is_valid_email") or not ne or email_counts.get(ne, 0) <= 1:
            continue

        _, clean_name = extract_salutation_and_clean_name(
            r.get("raw_name") or "",
            r.get("raw_salutation") or "",
            fallback_salutation,
            fallback_name,
        )
        client_ref = (r.get("raw_case_ref") or "").strip() or None
        doc = find_latest_case_document_for_client(
            db,
            client_name=clean_name or r.get("raw_name") or "",
            client_reference=client_ref,
        )
        if not doc:
            r["is_valid_email"] = False
            r["email_skip_reason"] = "Duplicate email – no separate case document found"
            continue

        doc_key = (ne, doc.id)
        if doc_key in seen_email_docs:
            first_row = seen_email_docs[doc_key]
            r["is_valid_email"] = False
            r["email_skip_reason"] = f"Duplicate email – same case document as row {first_row}"
        else:
            seen_email_docs[doc_key] = r["row_index"]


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
        _apply_duplicate_email_document_rule(
            db,
            records,
            fallback_salutation=payload.default_salutation or "",
            fallback_name=payload.default_name or "Valued Client",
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
    return query.order_by(MessageTemplate.is_default.desc(), MessageTemplate.created_at.desc()).all()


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
def preview_personalized_messages(
    payload: PreviewRequest,
    db: Session = Depends(get_db)
):
    """
    Step 3 & 4: Personalizes messages for a list of sample recipients,
    verifying salutation guard, whitespace cleanup, HTML escaping,
    and automatic case PDF document association.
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

        doc_fn = None
        doc_ts = None
        att_avail = False
        link_avail = False
        status_note = None

        html_body = rendered["html_body"] if channel == "email" else None
        plain_body = rendered["plain_body"]

        if channel == "email":
            client_id = rendered["name"] or raw_name
            client_ref = (r.get("raw_case_ref") or r.get("case_ref") or "").strip() or None
            doc = find_latest_case_document_for_client(db, client_name=client_id, client_reference=client_ref)
            if doc:
                doc_fn = doc.filename
                doc_ts = doc.created_at
                att_avail = storage.file_exists(doc.storage_key)
                link_avail = True
                status_note = f"Verified: {doc.filename}"
                try:
                    tok_info = get_or_create_secure_document_link(db, doc)
                    html_body, plain_body = inject_case_document_link(
                        html_body=html_body or "",
                        plain_body=plain_body,
                        doc_filename=doc.filename,
                        view_url=tok_info["view_url"]
                    )
                except Exception as ex:
                    logger.warning(f"Preview link generation note: {ex}")
            else:
                att_avail = False
                link_avail = False
                status_note = "Missing: No associated case PDF in Document Vault"

        rendered_items.append(
            RenderedPreviewItem(
                row_index=idx,
                raw_name=raw_name,
                salutation=rendered["salutation"],
                name=rendered["name"],
                destination=dest,
                personalized_subject=rendered["personalized_subject"],
                personalized_body=plain_body,
                html_rendered_body=html_body,
                is_valid=is_valid,
                skip_reason=skip_reason,
                document_filename=doc_fn,
                document_timestamp=doc_ts,
                attachment_available=att_avail,
                link_available=link_avail,
                document_status_note=status_note
            )
        )

    return PreviewResponse(
        channel=channel,
        total_previews=len(rendered_items),
        previews=rendered_items
    )


@router.post("/preflight-documents")
def preflight_documents_check(
    payload: PreflightDocumentsRequest,
    db: Session = Depends(get_db)
):
    """
    Step 6 Pre-flight Review: Checks document availability for all selected recipients.
    Ensures that for email campaigns, each selected client has an associated case PDF in Document Vault.
    Supports direct verification via `recipients` list or spreadsheet parsing via `file_id`.
    """
    channel = payload.channel.lower()
    results = []
    with_doc_count = 0
    missing_doc_count = 0

    if payload.recipients is not None:
        for idx, r in enumerate(payload.recipients):
            clean_sal, clean_name = extract_salutation_and_clean_name(
                r.name or "", r.salutation or "",
                payload.fallback_salutation or "",
                payload.fallback_name or "Valued Client"
            )

            doc_fn = None
            doc_ts = None
            att_avail = False
            link_avail = False
            is_missing = False

            if channel == "email":
                doc = find_latest_case_document_for_client(db, client_name=clean_name or r.name or "")
                if doc:
                    doc_fn = doc.filename
                    doc_ts = doc.created_at.isoformat() if doc.created_at else None
                    att_avail = True
                    link_avail = True
                    with_doc_count += 1
                else:
                    is_missing = True
                    missing_doc_count += 1
            else:
                with_doc_count += 1

            results.append({
                "row_index": r.row_index if r.row_index is not None else idx,
                "name": clean_name or r.name or "Valued Client",
                "destination": r.email if channel == "email" else r.phone,
                "document_filename": doc_fn,
                "document_timestamp": doc_ts,
                "attachment_available": att_avail,
                "link_available": link_avail,
                "is_missing": is_missing,
                "status_note": (f"Verified: {doc_fn}" if not is_missing else "Missing: No associated case PDF in vault") if channel == "email" else "N/A for WhatsApp"
            })
    elif payload.file_id:
        matching_files = list(settings.MESSAGING_UPLOADS_DIR.glob(f"{payload.file_id}.*"))
        if not matching_files:
            raise HTTPException(status_code=404, detail="Spreadsheet file not found. Please upload again.")

        file_path = matching_files[0]
        records = extract_and_validate_all_rows(
            file_path=file_path,
            mapping=payload.mapping.model_dump() if payload.mapping else {},
            default_country_code=settings.DEFAULT_COUNTRY_CODE
        )
        if channel == "email":
            _apply_duplicate_email_document_rule(
                db,
                records,
                fallback_salutation=payload.fallback_salutation or "",
                fallback_name=payload.fallback_name or "Valued Client",
            )

        records_by_idx = {r["row_index"]: r for r in records}
        target_records = []

        if payload.selected_row_indices:
            for idx in payload.selected_row_indices:
                if idx in records_by_idx:
                    target_records.append(records_by_idx[idx])
        else:
            target_records = [r for r in records if (r["is_valid_email"] if channel == "email" else r["is_valid_phone"])]

        for r in target_records:
            clean_sal, clean_name = extract_salutation_and_clean_name(
                r["raw_name"], r["raw_salutation"],
                payload.fallback_salutation or "",
                payload.fallback_name or "Valued Client"
            )

            doc_fn = None
            doc_ts = None
            att_avail = False
            link_avail = False
            is_missing = False

            if channel == "email":
                client_ref = (r.get("raw_case_ref") or "").strip() or None
                doc = find_latest_case_document_for_client(
                    db,
                    client_name=clean_name or r["raw_name"],
                    client_reference=client_ref,
                )
                if doc:
                    doc_fn = doc.filename
                    doc_ts = doc.created_at.isoformat() if doc.created_at else None
                    att_avail = True
                    link_avail = True
                    with_doc_count += 1
                else:
                    is_missing = True
                    missing_doc_count += 1
            else:
                # WhatsApp does not attach PDF
                with_doc_count += 1

            results.append({
                "row_index": r["row_index"],
                "name": clean_name,
                "destination": r["normalized_email"] if channel == "email" else r["normalized_phone"],
                "document_filename": doc_fn,
                "document_timestamp": doc_ts,
                "attachment_available": att_avail,
                "link_available": link_avail,
                "is_missing": is_missing,
                "status_note": (f"Verified: {doc_fn}" if not is_missing else "Missing: No associated case PDF in vault") if channel == "email" else "N/A for WhatsApp"
            })

    return {
        "channel": channel,
        "total_recipients": len(results),
        "total_selected": len(results),
        "available_count": with_doc_count,
        "with_document_count": with_doc_count,
        "missing_count": missing_doc_count,
        "missing_document_count": missing_doc_count,
        "can_dispatch": True,
        "items": results,
        "recipients": results,
        "results": results
    }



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

    if channel == "email":
        _apply_duplicate_email_document_rule(
            db,
            records,
            fallback_salutation=payload.fallback_salutation or "",
            fallback_name=payload.fallback_name or "Valued Client",
        )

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
        column_mapping_json=json.dumps(payload.mapping.model_dump()),
        require_case_pdf=bool(payload.require_case_pdf)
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

        doc_id = None
        doc_fn = None
        doc_link = None
        if channel == "email":
            client_id = personalized["name"] or r["raw_name"]
            client_ref = (r.get("raw_case_ref") or "").strip() or None
            doc = find_latest_case_document_for_client(db, client_name=client_id, client_reference=client_ref)
            if doc:
                doc_id = doc.id
                doc_fn = doc.filename
                try:
                    tok_info = get_or_create_secure_document_link(db, doc)
                    doc_link = tok_info["view_url"]
                except Exception:
                    pass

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
            skip_reason=skip_reason if not is_valid else None,
            document_id=doc_id,
            document_filename=doc_fn,
            document_link=doc_link
        )
        recipients_to_insert.append(rec)

    db.bulk_save_objects(recipients_to_insert)
    db.commit()
    db.refresh(job)

    if channel == "email" and dynamodb_tracking.is_available():
        dynamodb_tracking.put_job({
            "id": job.id,
            "title": job.title,
            "channel": job.channel,
            "status": job.status,
            "total_recipients": job.total_recipients,
            "valid_recipients": job.valid_recipients,
            "processed_count": job.processed_count,
            "accepted_count": job.accepted_count,
            "delivered_count": job.delivered_count,
            "failed_count": job.failed_count,
            "skipped_count": job.skipped_count,
            "template_subject": job.template_subject,
            "source_filename": job.source_filename,
            "created_at": job.created_at,
        })
        saved_recs = db.query(MessagingRecipient).filter(MessagingRecipient.job_id == job.id).all()
        for sr in saved_recs:
            dynamodb_tracking.put_recipient_summary({
                "id": sr.id,
                "job_id": sr.job_id,
                "campaign_title": job.title,
                "channel": job.channel,
                "row_index": sr.row_index,
                "raw_name": sr.raw_name,
                "raw_salutation": sr.raw_salutation,
                "raw_email": sr.raw_email,
                "raw_phone": sr.raw_phone,
                "normalized_name": sr.normalized_name,
                "normalized_salutation": sr.normalized_salutation,
                "normalized_email": sr.normalized_email,
                "normalized_phone": sr.normalized_phone,
                "personalized_subject": sr.personalized_subject,
                "status": sr.status,
                "is_valid_for_channel": sr.is_valid_for_channel,
                "skip_reason": sr.skip_reason,
                "document_id": sr.document_id,
                "document_filename": sr.document_filename,
                "document_link": sr.document_link,
                "created_at": sr.created_at,
                "updated_at": sr.updated_at,
            })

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
    return query.order_by(MessagingJob.created_at.desc()).limit(limit).all()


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
        recipients=[MessagingRecipientResponse.model_validate(r) for r in recipients]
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

        if not message_sid or not isinstance(message_status, str) or not message_status:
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


# --- 7. Brevo Delivery Webhook ---

STATUS_PRIORITY = {
    "pending": 1,
    "queued": 1,
    "sending": 2,
    "accepted": 3,
    "sent": 3,
    "failed": 4,
    "cancelled": 4,
    "bounced": 5,
    "delivered": 6
}


@router.post("/webhooks/brevo")
async def brevo_delivery_webhook(request: Request, db: Session = Depends(get_db)):
    """
    Step 5 / Feature 2: Receives Brevo transactional email delivery webhooks.
    Validates webhook authenticity, maps delivery events (delivered, bounced, failed),
    handles out-of-order events, and updates recipient status and delivery audit trail idempotently.
    """
    # 1. Webhook Authentication
    if settings.BREVO_WEBHOOK_SECRET:
        header_secret = request.headers.get("X-Webhook-Secret") or request.query_params.get("token")
        if header_secret != settings.BREVO_WEBHOOK_SECRET:
            logger.warning("Brevo webhook rejected: Invalid or missing webhook secret.")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook authentication token.")

    # 2. Parse Incoming Payload
    try:
        raw_body = await request.body()
        if not raw_body:
            return {"status": "empty_payload"}
        payload_data = json.loads(raw_body)
    except Exception as ex:
        logger.error(f"Failed to parse Brevo webhook JSON: {ex}")
        raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {str(ex)}")

    events_list = payload_data if isinstance(payload_data, list) else [payload_data]
    processed_count = 0

    for item in events_list:
        event_name = (item.get("event") or "").strip().lower()
        msg_id_raw = item.get("message-id") or item.get("messageId") or item.get("msg_id") or ""
        msg_id = msg_id_raw.strip("<>") if msg_id_raw else None
        email = (item.get("email") or "").strip().lower()

        # Parse Event Timestamp
        event_ts = None
        ts_val = item.get("ts") or item.get("date")
        if isinstance(ts_val, (int, float)):
            # Epoch timestamp
            try:
                event_ts = datetime.fromtimestamp(ts_val / (1000 if ts_val > 1e11 else 1), timezone.utc)
            except Exception:
                event_ts = utc_now()
        elif isinstance(ts_val, str):
            try:
                # Try ISO format or common Brevo format "YYYY-MM-DD HH:MM:SS"
                clean_ts = ts_val.replace(" ", "T")
                event_ts = datetime.fromisoformat(clean_ts)
                if event_ts.tzinfo is None:
                    event_ts = event_ts.replace(tzinfo=timezone.utc)
            except Exception:
                event_ts = utc_now()
        else:
            event_ts = utc_now()

        # Correlate with recipient
        recipient = None
        if msg_id:
            recipient = db.query(MessagingRecipient).filter(
                (MessagingRecipient.provider_message_id == msg_id) |
                (MessagingRecipient.provider_message_id == f"<{msg_id}>")
            ).first()
            if not recipient:
                ddb_rid = dynamodb_tracking.find_recipient_id_by_message_id(msg_id)
                if ddb_rid:
                    recipient = db.query(MessagingRecipient).filter(MessagingRecipient.id == ddb_rid).first()

        if not recipient and not msg_id and email:
            candidate = (
                db.query(MessagingRecipient)
                .join(MessagingJob, MessagingRecipient.job_id == MessagingJob.id)
                .filter(MessagingJob.channel == "email")
                .filter(MessagingRecipient.normalized_email == email)
                .order_by(MessagingRecipient.created_at.desc())
                .first()
            )
            if candidate:
                cand_send_ts = _send_time(candidate)
                if cand_send_ts is None or (event_ts and event_ts >= cand_send_ts):
                    recipient = candidate

        if not recipient:
            logger.info(f"Brevo webhook: No matching recipient found for message_id='{msg_id}', email='{email}'.")
            continue

        # Map event to status and state transitions
        reason = item.get("reason") or item.get("description") or None
        mapped_status = recipient.status
        mapped_event_type = event_name

        if event_name in ("delivered", "accepted_by_server"):
            mapped_event_type = "delivered"
            mapped_status = "delivered"
            recipient.delivered_at = event_ts
            if recipient.status != "delivered":
                job = db.query(MessagingJob).filter(MessagingJob.id == recipient.job_id).first()
                if job:
                    job.delivered_count = (job.delivered_count or 0) + 1

        elif event_name in ("hard_bounce", "soft_bounce", "blocked", "spam", "unsubscribed"):
            mapped_event_type = "bounced"
            mapped_status = "bounced"
            recipient.bounced_at = event_ts
            recipient.error_message = reason or f"Email bounced: {event_name}"
            # Automatically suppress permanently unsendable addresses to protect domain reputation
            if event_name in ("hard_bounce", "blocked", "spam", "unsubscribed"):
                add_email_suppression(
                    db,
                    recipient.normalized_email or email,
                    reason=event_name,
                    source="brevo_webhook",
                    details=reason
                )

        elif event_name in ("error", "failed"):
            mapped_event_type = "failed"
            mapped_status = "failed"
            recipient.failed_at = event_ts
            recipient.error_message = reason or "Brevo delivery failure"

        elif event_name in ("sent", "requests", "request"):
            mapped_event_type = "sent"
            mapped_status = "sent"
            if not recipient.accepted_at:
                recipient.accepted_at = event_ts

        elif event_name in ("opened", "unique_opened"):
            mapped_event_type = "email_opened"
            open_ts = event_ts or utc_now()
            send_ts = _send_time(recipient)
            if send_ts and open_ts < (send_ts - timedelta(seconds=60)):
                logger.info(f"Brevo webhook: Skipping email_opened event predating send time for recipient {recipient.id}.")
                continue
            if not recipient.first_opened_at:
                recipient.first_opened_at = open_ts
            recipient.last_opened_at = open_ts
            recipient.open_count = (recipient.open_count or 0) + 1
            if recipient.status in ("pending", "sending", "accepted", "sent"):
                mapped_status = "delivered"
                if not recipient.delivered_at:
                    recipient.delivered_at = open_ts

        elif event_name in ("click", "clicks"):
            mapped_event_type = "email_clicked"
            click_ts = event_ts or utc_now()
            send_ts = _send_time(recipient)
            if send_ts and click_ts < (send_ts - timedelta(seconds=60)):
                logger.info(f"Brevo webhook: Skipping email_clicked event predating send time for recipient {recipient.id}.")
                continue
            if not recipient.first_opened_at:
                recipient.first_opened_at = click_ts
            if not recipient.last_opened_at:
                recipient.last_opened_at = click_ts
            if (recipient.open_count or 0) == 0:
                recipient.open_count = 1
            if recipient.status in ("pending", "sending", "accepted", "sent"):
                mapped_status = "delivered"
                if not recipient.delivered_at:
                    recipient.delivered_at = click_ts

        # Prevent Duplicate Event Processing (Idempotency within 5 seconds window)
        recent_events = db.query(EmailDeliveryEvent).filter(
            EmailDeliveryEvent.recipient_id == recipient.id,
            EmailDeliveryEvent.event_type == mapped_event_type
        ).all()

        is_duplicate = False
        for ex_ev in recent_events:
            if ex_ev.event_timestamp and event_ts:
                ex_ts = ex_ev.event_timestamp.replace(tzinfo=timezone.utc) if ex_ev.event_timestamp.tzinfo is None else ex_ev.event_timestamp
                ev_ts_cmp = event_ts.replace(tzinfo=timezone.utc) if event_ts.tzinfo is None else event_ts
                if abs((ex_ts - ev_ts_cmp).total_seconds()) < 5.0:
                    is_duplicate = True
                    break

        if is_duplicate:
            logger.info(f"Brevo webhook: Duplicate event '{mapped_event_type}' within 5s for recipient {recipient.id} ignored.")
            continue

        # Out-of-order handling: Never downgrade an authoritative state
        curr_prio = STATUS_PRIORITY.get(recipient.status, 1)
        new_prio = STATUS_PRIORITY.get(mapped_status, 1)
        if new_prio >= curr_prio:
            recipient.status = mapped_status

        recipient.updated_at = utc_now()

        # Persist EmailDeliveryEvent record
        evt = EmailDeliveryEvent(
            id=str(uuid.uuid4()),
            recipient_id=recipient.id,
            job_id=recipient.job_id,
            event_type=mapped_event_type,
            event_timestamp=event_ts,
            provider_message_id=msg_id or recipient.provider_message_id,
            details=json.dumps({
                "event": event_name,
                "reason": reason,
                "link": item.get("link"),
                "ip": item.get("ip"),
                "provider": "brevo"
            })
        )
        db.add(evt)
        processed_count += 1

        if mapped_event_type in ("email_opened", "email_clicked"):
            dynamodb_tracking.record_email_open(
                recipient_id=recipient.id,
                event_ts=event_ts,
                event_id=evt.id,
                event_type=mapped_event_type,
                provider_message_id=evt.provider_message_id,
                details=evt.details,
                dedup_window_seconds=0.0,
            )
        else:
            dynamodb_tracking.update_dispatch_status(
                recipient.id,
                status=recipient.status,
                accepted_at=recipient.accepted_at if mapped_event_type == "sent" else None,
                delivered_at=recipient.delivered_at if mapped_event_type == "delivered" else None,
                bounced_at=recipient.bounced_at if mapped_event_type == "bounced" else None,
                failed_at=recipient.failed_at if mapped_event_type == "failed" else None,
                error_message=recipient.error_message,
            )
            dynamodb_tracking.put_event({
                "id": evt.id,
                "recipient_id": recipient.id,
                "job_id": recipient.job_id,
                "event_type": mapped_event_type,
                "event_timestamp": event_ts,
                "provider_message_id": evt.provider_message_id,
                "details": evt.details,
            })

    db.commit()
    logger.info(f"Brevo webhook processed {processed_count} events successfully.")
    if not events_list or processed_count == 0:
        return {"status": "ignored_duplicate", "processed_events": 0}
    return {"status": "success", "processed_events": processed_count}


# --- 8. Feature 2: Email Tracking API Endpoints ---

@router.post("/tracking/sync")
@router.get("/tracking/sync")
def sync_brevo_tracking_events(
    email: Optional[str] = Query(None, description="Optional recipient email to target sync"),
    db: Session = Depends(get_db)
):
    """
    Pulls recent transactional email delivery and open events directly from Brevo API.
    Reconciles genuine events into the local database idempotently.
    """
    return sync_brevo_events(db, limit=100, email=email)


@router.get("/tracking/clients", response_model=PaginatedClientsTrackingResponse)
def list_email_tracking_clients(
    search: Optional[str] = Query(None, description="Search by client name or email"),
    status: Optional[str] = Query(None, description="Filter by email status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    limit: Optional[int] = Query(None, ge=1, le=200, description="Alias for page_size"),
    db: Session = Depends(get_db)
):
    actual_page_size = limit if limit is not None else page_size
    """
    Feature 2: Searchable, paginated list of clients with email-tracking records.
    Efficient backend grouping handles 1,500+ clients with one row per identified client.
    """
    if dynamodb_tracking.is_available():
        ddb_res = dynamodb_tracking.get_clients_tracking_paginated(
            search=search,
            status=status,
            page=page,
            page_size=actual_page_size,
        )
        return PaginatedClientsTrackingResponse(**ddb_res)
    # Group by client email to find latest created_at and email counts
    subq = (
        db.query(
            MessagingRecipient.normalized_email.label("c_email"),
            func.max(MessagingRecipient.created_at).label("max_created_at"),
            func.count(MessagingRecipient.id).label("total_emails_sent")
        )
        .join(MessagingJob, MessagingRecipient.job_id == MessagingJob.id)
        .filter(MessagingJob.channel == "email")
        .filter(MessagingRecipient.normalized_email.isnot(None))
        .filter(MessagingRecipient.normalized_email != "")
    )

    if search:
        s_pat = f"%{search.strip().lower()}%"
        subq = subq.filter(
            or_(
                func.lower(MessagingRecipient.normalized_name).ilike(s_pat),
                func.lower(MessagingRecipient.normalized_email).ilike(s_pat),
                func.lower(MessagingRecipient.raw_name).ilike(s_pat)
            )
        )

    grouped = subq.group_by(MessagingRecipient.normalized_email).subquery()

    # Join back to obtain latest email status, subject, and job title
    main_query = (
        db.query(
            grouped.c.c_email,
            grouped.c.total_emails_sent,
            MessagingRecipient.normalized_name,
            MessagingRecipient.raw_name,
            MessagingRecipient.status,
            MessagingRecipient.job_id,
            MessagingRecipient.personalized_subject,
            MessagingRecipient.submitted_at,
            MessagingRecipient.accepted_at,
            MessagingRecipient.delivered_at,
            MessagingRecipient.bounced_at,
            MessagingRecipient.failed_at,
            MessagingRecipient.updated_at,
            MessagingRecipient.document_filename,
            MessagingRecipient.first_opened_at,
            MessagingRecipient.last_opened_at,
            MessagingRecipient.open_count,
            MessagingRecipient.first_document_accessed_at,
            MessagingRecipient.last_document_accessed_at,
            MessagingRecipient.document_access_count,
            MessagingRecipient.document_download_count,
            MessagingJob.title.label("job_title")
        )
        .join(
            MessagingRecipient,
            (MessagingRecipient.normalized_email == grouped.c.c_email) &
            (MessagingRecipient.created_at == grouped.c.max_created_at)
        )
        .join(MessagingJob, MessagingRecipient.job_id == MessagingJob.id)
    )

    if status:
        main_query = main_query.filter(MessagingRecipient.status == status.lower())

    total_clients = main_query.count()
    rows = main_query.order_by(desc(grouped.c.max_created_at)).offset((page - 1) * actual_page_size).limit(actual_page_size).all()

    items = []
    for r in rows:
        client_name = r.normalized_name or r.raw_name or r.c_email
        open_cnt = r.open_count or 0
        has_open = open_cnt > 0 or r.first_opened_at is not None
        doc_cnt = (r.document_access_count or 0) + (r.document_download_count or 0)
        has_doc = doc_cnt > 0 or r.first_document_accessed_at is not None

        items.append(
            ClientTrackingSummary(
                client_email=r.c_email,
                client_name=client_name,
                total_emails_sent=r.total_emails_sent,
                latest_job_id=r.job_id,
                latest_job_title=r.job_title,
                latest_subject=r.personalized_subject,
                latest_status=r.status,
                latest_submitted_at=r.submitted_at or r.accepted_at,
                latest_delivered_at=r.delivered_at,
                latest_bounced_at=r.bounced_at,
                latest_failed_at=r.failed_at,
                latest_updated_at=r.updated_at,
                latest_document_filename=r.document_filename,
                first_opened_at=r.first_opened_at,
                last_opened_at=r.last_opened_at,
                open_count=open_cnt,
                open_status="Open signal detected" if has_open else "Not detected",
                first_document_accessed_at=r.first_document_accessed_at,
                last_document_accessed_at=r.last_document_accessed_at,
                document_access_count=r.document_access_count or 0,
                document_download_count=r.document_download_count or 0,
                document_status="Document accessed" if has_doc else "No tracked document access detected"
            )
        )

    return PaginatedClientsTrackingResponse(
        total_clients=total_clients,
        page=page,
        page_size=actual_page_size,
        clients=items
    )


@router.get("/tracking/clients/{client_email:path}", response_model=ClientTrackingDetail)
def get_client_tracking_detail(
    client_email: str,
    db: Session = Depends(get_db)
):
    """
    Feature 2: Complete historical email timeline and delivery events for a specific client.
    """
    clean_email = client_email.strip().lower()
    if dynamodb_tracking.is_available():
        ddb_detail = dynamodb_tracking.get_client_tracking_detail(clean_email)
        if not ddb_detail:
            raise HTTPException(status_code=404, detail=f"No email tracking records found for client '{clean_email}'.")
        return ClientTrackingDetail(**ddb_detail)
    recipients = (
        db.query(MessagingRecipient)
        .join(MessagingJob, MessagingRecipient.job_id == MessagingJob.id)
        .filter(MessagingJob.channel == "email")
        .filter(MessagingRecipient.normalized_email == clean_email)
        .order_by(MessagingRecipient.created_at.desc())
        .all()
    )

    if not recipients:
        raise HTTPException(status_code=404, detail=f"No email tracking records found for client '{clean_email}'.")

    client_name = recipients[0].normalized_name or recipients[0].raw_name or clean_email

    email_records = []
    for r in recipients:
        evts = db.query(EmailDeliveryEvent).filter(
            EmailDeliveryEvent.recipient_id == r.id
        ).order_by(EmailDeliveryEvent.event_timestamp.asc()).all()

        if not evts:
            evts_resp = [
                EmailDeliveryEventResponse(
                    id=f"init-{r.id}",
                    recipient_id=r.id,
                    job_id=r.job_id,
                    event_type=r.status,
                    event_timestamp=r.delivered_at or r.accepted_at or r.submitted_at or r.created_at or utc_now(),
                    provider_message_id=r.provider_message_id,
                    details=r.error_message or r.provider_response or "Initial record state",
                    created_at=r.created_at or utc_now()
                )
            ]
        else:
            evts_resp = [
                EmailDeliveryEventResponse(
                    id=e.id,
                    recipient_id=e.recipient_id,
                    job_id=e.job_id,
                    event_type=e.event_type,
                    event_timestamp=e.event_timestamp,
                    provider_message_id=e.provider_message_id,
                    details=e.details,
                    created_at=e.created_at or utc_now()
                )
                for e in evts
            ]

        open_cnt = r.open_count or 0
        has_open = open_cnt > 0 or r.first_opened_at is not None
        doc_cnt = (r.document_access_count or 0) + (r.document_download_count or 0)
        has_doc = doc_cnt > 0 or r.first_document_accessed_at is not None

        email_records.append(
            ClientEmailRecord(
                recipient_id=r.id,
                job_id=r.job_id,
                campaign_title=r.job.title if r.job else "Direct Dispatch",
                channel=r.job.channel if r.job else "email",
                personalized_subject=r.personalized_subject,
                status=r.status,
                created_at=r.created_at or utc_now(),
                submitted_at=r.submitted_at,
                accepted_at=r.accepted_at,
                delivered_at=r.delivered_at,
                bounced_at=r.bounced_at,
                failed_at=r.failed_at,
                provider_message_id=r.provider_message_id,
                error_message=r.error_message,
                document_id=r.document_id,
                document_filename=r.document_filename,
                document_link=r.document_link,
                first_opened_at=r.first_opened_at,
                last_opened_at=r.last_opened_at,
                open_count=open_cnt,
                open_status="Open signal detected" if has_open else "Not detected",
                first_document_accessed_at=r.first_document_accessed_at,
                last_document_accessed_at=r.last_document_accessed_at,
                document_access_count=r.document_access_count or 0,
                document_download_count=r.document_download_count or 0,
                document_status="Document accessed" if has_doc else "No tracked document access detected",
                events=evts_resp
            )
        )

    return ClientTrackingDetail(
        client_email=clean_email,
        client_name=client_name,
        total_emails=len(email_records),
        emails=email_records
    )


# --- 9. Batch Email Activity Dashboard ---

@router.get("/batch-email-activity")
def get_batch_email_activity(
    search: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db)
):
    """
    Advanced Email Intelligence Centre: paginated list of email recipients with
    pre-computed tracking indicators (email_opened, doc_opened, doc_downloaded).
    Ordered by creation date descending. Grouped by date on the frontend.
    """
    if dynamodb_tracking.is_available():
        return dynamodb_tracking.get_batch_email_activity(
            search=search,
            status_filter=status_filter,
            page=page,
            page_size=page_size,
        )
    query = (
        db.query(MessagingRecipient)
        .join(MessagingJob, MessagingRecipient.job_id == MessagingJob.id)
        .filter(MessagingJob.channel == "email")
        .filter(MessagingRecipient.is_valid_for_channel == True)
        .filter(MessagingRecipient.status != "skipped")
    )
    if search:
        pat = f"%{search.strip()}%"
        query = query.filter(
            or_(
                MessagingRecipient.normalized_name.ilike(pat),
                MessagingRecipient.raw_name.ilike(pat),
                MessagingRecipient.normalized_email.ilike(pat),
                MessagingRecipient.raw_email.ilike(pat),
            )
        )
    if status_filter and status_filter != "all":
        query = query.filter(MessagingRecipient.status == status_filter.lower())

    total = query.count()
    recipients = (
        query.order_by(MessagingRecipient.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    # Batch-load pixel open events for all fetched recipients to avoid N+1 queries
    recipient_ids = [r.id for r in recipients]
    pixel_open_map = {}  # recipient_id -> earliest event_timestamp ISO
    if recipient_ids:
        pixel_events = (
            db.query(EmailDeliveryEvent.recipient_id, EmailDeliveryEvent.event_timestamp)
            .filter(
                EmailDeliveryEvent.recipient_id.in_(recipient_ids),
                EmailDeliveryEvent.event_type == "email_opened"
            )
            .order_by(EmailDeliveryEvent.event_timestamp.asc())
            .all()
        )
        for pe in pixel_events:
            if pe.recipient_id not in pixel_open_map and pe.event_timestamp:
                pixel_open_map[pe.recipient_id] = pe.event_timestamp.isoformat()

    # Document tracking: strictly isolated per recipient (not globally via AuditLog document_id)
    items = []
    for r in recipients:
        doc_cnt = r.document_access_count or 0
        dl_cnt = r.document_download_count or 0
        has_doc_opened = doc_cnt > 0 or r.first_document_accessed_at is not None
        has_doc_downloaded = dl_cnt > 0
        has_email_opened = (r.open_count or 0) > 0 or r.first_opened_at is not None or (r.id in pixel_open_map)
        email_opened_time = r.first_opened_at.isoformat() if r.first_opened_at else pixel_open_map.get(r.id)

        items.append({
            "id": r.id,
            "job_id": r.job_id,
            "name": r.normalized_name or r.raw_name or r.normalized_email or r.raw_email or "Unknown",
            "email": r.normalized_email or r.raw_email or "",
            "subject": r.personalized_subject or "",
            "status": r.status,
            "document_filename": r.document_filename,
            "document_id": r.document_id,
            "document_link": r.document_link,
            "docs_sent": 1 if r.document_filename else 0,
            # Tracking indicators strictly isolated per recipient
            "email_opened": has_email_opened,
            "email_opened_at": email_opened_time,
            "open_count": r.open_count or (1 if has_email_opened else 0),
            "first_opened_at": r.first_opened_at.isoformat() if r.first_opened_at else None,
            "last_opened_at": r.last_opened_at.isoformat() if r.last_opened_at else None,
            "doc_opened": has_doc_opened,
            "doc_downloaded": has_doc_downloaded,
            "doc_access_count": doc_cnt,
            "doc_download_count": dl_cnt,
            "first_document_accessed_at": r.first_document_accessed_at.isoformat() if r.first_document_accessed_at else None,
            "last_document_accessed_at": r.last_document_accessed_at.isoformat() if r.last_document_accessed_at else None,
            # Timestamps
            "submitted_at": r.submitted_at.isoformat() if r.submitted_at else None,
            "accepted_at": r.accepted_at.isoformat() if r.accepted_at else None,
            "delivered_at": r.delivered_at.isoformat() if r.delivered_at else None,
            "bounced_at": r.bounced_at.isoformat() if r.bounced_at else None,
            "failed_at": r.failed_at.isoformat() if r.failed_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        })

    # Aggregate stats across ALL matching records (not just this page)
    all_stats = (
        db.query(MessagingRecipient)
        .join(MessagingJob, MessagingRecipient.job_id == MessagingJob.id)
        .filter(MessagingJob.channel == "email")
        .filter(MessagingRecipient.is_valid_for_channel == True)
        .filter(MessagingRecipient.status != "skipped")
    )
    status_counts: dict = {}
    for row in all_stats.with_entities(MessagingRecipient.status, func.count(MessagingRecipient.id)).group_by(MessagingRecipient.status).all():
        status_counts[row[0]] = row[1]

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": items,
        "stats": {
            "total": sum(status_counts.values()),
            "delivered": status_counts.get("delivered", 0),
            "sent": status_counts.get("sent", 0) + status_counts.get("accepted", 0),
            "failed": status_counts.get("failed", 0),
            "bounced": status_counts.get("bounced", 0),
            "pending": status_counts.get("pending", 0),
        }
    }


@router.get("/batch-email-activity/{recipient_id}/history")
def get_recipient_email_history(recipient_id: str, db: Session = Depends(get_db)):
    """
    Advanced recipient history: full email + document interaction timeline.
    Returns delivery events, pixel opens, and document access/download events from audit_logs.
    """
    if dynamodb_tracking.is_available():
        ddb_hist = dynamodb_tracking.get_recipient_email_history(recipient_id)
        if not ddb_hist:
            raise HTTPException(status_code=404, detail="Recipient not found.")
        return ddb_hist
    r = db.query(MessagingRecipient).filter(MessagingRecipient.id == recipient_id).first()
    if not r:
        raise HTTPException(status_code=404, detail="Recipient not found.")

    # Load the parent job for context
    job = db.query(MessagingJob).filter(MessagingJob.id == r.job_id).first()

    # Delivery events ordered chronologically
    events = (
        db.query(EmailDeliveryEvent)
        .filter(EmailDeliveryEvent.recipient_id == r.id)
        .order_by(EmailDeliveryEvent.event_timestamp.asc())
        .all()
    )

    # Separate pixel open events from delivery events
    pixel_events = [e for e in events if e.event_type == "email_opened"]
    delivery_events = [e for e in events if e.event_type != "email_opened"]

    # Document access/download events from EmailDeliveryEvent (recipient-scoped)
    doc_events = []
    doc_access_count = r.document_access_count or 0
    doc_download_count = r.document_download_count or 0

    recipient_doc_evts = (
        db.query(EmailDeliveryEvent)
        .filter(
            EmailDeliveryEvent.recipient_id == r.id,
            EmailDeliveryEvent.event_type.in_(["document_viewed", "document_downloaded"])
        )
        .order_by(EmailDeliveryEvent.event_timestamp.asc())
        .all()
    )
    for de in recipient_doc_evts:
        doc_events.append({
            "event_type": de.event_type,
            "timestamp": de.event_timestamp.isoformat() if de.event_timestamp else None,
            "ip_address": None,
            "details": de.details,
            "provider_message_id": de.provider_message_id
        })

    return {
        "recipient_id": r.id,
        "job_id": r.job_id,
        "campaign_title": job.title if job else "Unknown Campaign",
        "name": r.normalized_name or r.raw_name or r.normalized_email or r.raw_email or "Unknown",
        "email": r.normalized_email or r.raw_email or "",
        "subject": r.personalized_subject or "",
        "status": r.status,
        "error_message": r.error_message,
        "provider_message_id": r.provider_message_id,
        # Document
        "document_id": r.document_id,
        "document_filename": r.document_filename,
        "document_link": r.document_link,
        # Tracking flags strictly per recipient
        "email_opened": (r.open_count or 0) > 0 or len(pixel_events) > 0,
        "email_opened_count": r.open_count or len(pixel_events),
        "email_opened_at": r.first_opened_at.isoformat() if r.first_opened_at else (pixel_events[0].event_timestamp.isoformat() if pixel_events else None),
        "doc_opened": doc_access_count > 0 or r.first_document_accessed_at is not None,
        "doc_access_count": doc_access_count,
        "doc_downloaded": doc_download_count > 0,
        "doc_download_count": doc_download_count,
        # Timestamps
        "submitted_at": r.submitted_at.isoformat() if r.submitted_at else None,
        "accepted_at": r.accepted_at.isoformat() if r.accepted_at else None,
        "delivered_at": r.delivered_at.isoformat() if r.delivered_at else None,
        "bounced_at": r.bounced_at.isoformat() if r.bounced_at else None,
        "failed_at": r.failed_at.isoformat() if r.failed_at else None,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        # Full event lists
        "delivery_events": [
            {
                "id": e.id,
                "event_type": e.event_type,
                "event_timestamp": e.event_timestamp.isoformat() if e.event_timestamp else None,
                "provider_message_id": e.provider_message_id,
                "details": e.details,
            }
            for e in delivery_events
        ],
        "pixel_events": [
            {
                "event_timestamp": e.event_timestamp.isoformat() if e.event_timestamp else None,
            }
            for e in pixel_events
        ],
        "document_events": doc_events,
    }


@router.get("/pixel/{recipient_id}.gif")
@router.get("/pixel/{recipient_id}.png")
@router.get("/tracking/pixel/{recipient_id}.gif")
@router.get("/tracking/pixel/{recipient_id}.png")
async def tracking_pixel(recipient_id: str, request: Request, db: Session = Depends(get_db)):
    """
    1x1 transparent GIF tracking pixel for email open detection.
    Records genuine open events with exact UTC timestamp, client IP, user-agent,
    and recipient association. Supports multiple opens with a 3-second debounce to handle
    client image prefetchers and proxies without dropping legitimate repeated opens.
    """
    from fastapi.responses import Response as FastAPIResponse
    r = db.query(MessagingRecipient).filter(MessagingRecipient.id == recipient_id).first()
    if r:
        client_ip = request.client.host if request.client else None
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            client_ip = forwarded.split(",")[0].strip()
        user_agent = request.headers.get("user-agent", "")
        now_ts = utc_now()

        # Debounce: avoid counting duplicate proxy/prefetch requests fired within 3 seconds
        last_open = db.query(EmailDeliveryEvent).filter(
            EmailDeliveryEvent.recipient_id == recipient_id,
            EmailDeliveryEvent.event_type == "email_opened"
        ).order_by(EmailDeliveryEvent.event_timestamp.desc()).first()

        should_record = True
        send_ts = _send_time(r)
        if send_ts and now_ts < (send_ts - timedelta(seconds=60)):
            should_record = False
        if should_record and last_open and last_open.event_timestamp:
            ts = last_open.event_timestamp
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if (now_ts - ts).total_seconds() < 3.0:
                should_record = False

        if should_record:
            evt = EmailDeliveryEvent(
                id=str(uuid.uuid4()),
                recipient_id=recipient_id,
                job_id=r.job_id,
                event_type="email_opened",
                event_timestamp=now_ts,
                provider_message_id=r.provider_message_id,
                details=json.dumps({
                    "source": "pixel",
                    "email": r.normalized_email or r.raw_email or "",
                    "campaign_id": r.job_id,
                    "client_ip": client_ip,
                    "user_agent": user_agent,
                    "note": "Tracking pixel loaded by email client."
                })
            )
            db.add(evt)
            if not r.first_opened_at:
                r.first_opened_at = now_ts
            r.last_opened_at = now_ts
            r.open_count = (r.open_count or 0) + 1
            if r.status in ("pending", "sending", "accepted", "sent"):
                r.status = "delivered"
                if not r.delivered_at:
                    r.delivered_at = now_ts
            db.commit()
            dynamodb_tracking.record_email_open(
                recipient_id=recipient_id,
                event_ts=now_ts,
                event_id=evt.id,
                event_type="email_opened",
                provider_message_id=r.provider_message_id,
                details=evt.details,
                dedup_window_seconds=0.0,
            )

    # Minimal 1x1 transparent GIF bytes
    gif_bytes = (
        b'GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00'
        b'!\xf9\x04\x00\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01'
        b'\x00\x00\x02\x02D\x01\x00;'
    )
    return FastAPIResponse(
        content=gif_bytes,
        media_type="image/gif",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        }
    )


# --- 10. Deliverability & Suppression Management ---

@router.get("/suppressions")
def get_suppressions(limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db)):
    """
    Returns the list of suppressed email addresses (hard bounces, spam complaints, unsubscribes)
    to prevent damaging sender domain reputation.
    """
    return {
        "success": True,
        "suppressions": list_suppressed_emails(db, limit=limit)
    }


@router.post("/suppressions")
async def add_suppression(request: Request, db: Session = Depends(get_db)):
    """
    Manually add an email to the suppression list.
    """
    data = await request.json()
    email = data.get("email")
    reason = data.get("reason", "manual_block")
    details = data.get("details", "Manually added via API")
    if not email:
        raise HTTPException(status_code=400, detail="Email is required.")
    success = add_email_suppression(db, email, reason=reason, source="manual", details=details)
    return {"success": success, "email": email, "reason": reason}


@router.delete("/suppressions/{email:path}")
def delete_suppression(email: str, db: Session = Depends(get_db)):
    """
    Remove an email from the suppression list (e.g. after verifying recipient address is valid).
    """
    removed = remove_email_suppression(db, email)
    return {"success": removed, "email": email}


# --- 11. Provider Readiness & Deliverability Status ---

@router.get("/providers/status")
def get_providers_status():
    """
    Returns non-sensitive readiness, deliverability, and configuration status for Brevo Email and Twilio WhatsApp.
    Security: Strictly prevents leaking API keys or tokens.
    """
    brevo = BrevoEmailProvider()
    twilio = TwilioWhatsAppProvider()

    sender_email = brevo.sender_email if brevo.is_configured() else (settings.BREVO_SENDER_EMAIL or "")
    is_free_webmail = any(sender_email.lower().endswith(dom) for dom in ["@gmail.com", "@yahoo.com", "@hotmail.com", "@outlook.com", "@aol.com"])

    return {
        "email": {
            "provider": "Brevo",
            "configured": brevo.is_configured(),
            "sender_email": sender_email or None,
            "sender_name": brevo.sender_name if brevo.is_configured() else (settings.BREVO_SENDER_NAME or None),
            "reply_to_email": brevo.reply_to_email or None,
            "is_webmail_sender": is_free_webmail,
            "deliverability_advisory": (
                "CRITICAL: Sender address is using a free webmail domain (@gmail.com). "
                "Major email providers (Gmail, Outlook, Yahoo) enforce DMARC and require custom domain SPF/DKIM authentication. "
                "Emails sent from free webmail addresses through Brevo are rewritten to shared relay subdomains and will frequently land in Spam. "
                "Transition to a verified custom domain (e.g. notices@yourfirm.com) for production Primary Inbox deliverability."
                if is_free_webmail else "Custom domain detected. Ensure SPF, DKIM, and DMARC DNS records are active in Brevo dashboard."
            )
        },
        "whatsapp": {
            "provider": "Twilio",
            "configured": twilio.is_configured(),
            "whatsapp_from": twilio.from_number if twilio.is_configured() else (settings.TWILIO_WHATSAPP_FROM or None),
        }
    }

