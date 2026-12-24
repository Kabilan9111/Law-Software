import json
import time
import random
import logging
import threading
from datetime import datetime, timezone
from typing import Optional

from app.database import SessionLocal
from app.models import MessagingJob, MessagingRecipient, EmailDeliveryEvent, Document, utc_now
from app.config import settings
from app.messaging.brevo_provider import BrevoEmailProvider
from app.messaging.twilio_provider import TwilioWhatsAppProvider
from app.messaging.suppression import is_email_suppressed, add_email_suppression
from app.messaging.email_builder import build_legal_transactional_email
from app.messaging.dynamodb_tracking import dynamodb_tracking
from app.messaging.case_delivery import (
    allocate_case_documents_for_batch,
    validate_and_prepare_case_attachment,
    get_or_create_secure_document_link,
    inject_case_document_link
)

logger = logging.getLogger("lexflow.messaging.worker")

# In-memory registry of active worker threads for cancellation
_active_jobs_lock = threading.Lock()
_cancellation_flags = set()


def request_job_cancellation(job_id: str):
    """Sets an in-memory cancellation flag for the job."""
    with _active_jobs_lock:
        _cancellation_flags.add(job_id)


def is_job_cancelled(job_id: str) -> bool:
    """Checks if cancellation has been requested for this job."""
    with _active_jobs_lock:
        return job_id in _cancellation_flags


def clear_cancellation_flag(job_id: str):
    with _active_jobs_lock:
        _cancellation_flags.discard(job_id)


def execute_messaging_job_sync(job_id: str):
    """
    Synchronous worker routine executed in a background daemon thread.
    Processes recipients in controlled batches, updating database state progressively.
    """
    logger.info(f"Starting background messaging worker for Job ID: {job_id}")
    db = SessionLocal()

    try:
        job = db.query(MessagingJob).filter(MessagingJob.id == job_id).first()
        if not job:
            logger.error(f"Job {job_id} not found in database. Exiting worker.")
            return

        if job.status == "cancelled":
            logger.info(f"Job {job_id} was cancelled before worker started.")
            return

        # Mark job as processing
        job.status = "processing"
        job.started_at = utc_now()
        db.commit()

        channel = job.channel.lower()
        email_provider = BrevoEmailProvider() if channel == "email" else None
        whatsapp_provider = TwilioWhatsAppProvider() if channel == "whatsapp" else None

        # Fetch all recipients
        recipients = db.query(MessagingRecipient).filter(
            MessagingRecipient.job_id == job_id
        ).order_by(MessagingRecipient.row_index).all()

        total = len(recipients)
        batch_size = max(1, settings.MESSAGING_BATCH_SIZE)
        batch_delay = settings.MESSAGING_BATCH_DELAY_SECONDS

        seen_emails_in_job: set = set()
        seen_email_docs: dict = {}
        pre_allocated_docs: dict = {}
        if channel == "email":
            pre_used = {r.document_id for r in recipients if r.document_id}
            unlinked_rows = [
                {
                    "row_index": r.row_index,
                    "client_name": r.normalized_name or r.raw_name or "",
                    "client_reference": None,
                }
                for r in recipients
                if r.is_valid_for_channel and not r.document_id
            ]
            if unlinked_rows:
                pre_allocated_docs = allocate_case_documents_for_batch(db, unlinked_rows, pre_used_doc_ids=pre_used)

        processed_count = 0
        accepted_count = 0
        failed_count = 0
        skipped_count = 0

        for i in range(0, total, batch_size):
            # Check for cancellation before each batch
            if is_job_cancelled(job_id):
                logger.warning(f"Job {job_id} cancellation detected. Halting further batches.")
                db.refresh(job)
                job.status = "cancelled"
                job.completed_at = utc_now()
                # Mark remaining pending recipients as skipped/cancelled
                for remaining in recipients[i:]:
                    if remaining.status in ("pending", "queued"):
                        remaining.status = "cancelled"
                        remaining.skip_reason = "Job cancelled by user"
                        remaining.failed_at = utc_now()
                        if channel == "email":
                            cancel_ts = utc_now()
                            cancel_details = json.dumps({"reason": "Job cancelled by user"})
                            evt = EmailDeliveryEvent(
                                recipient_id=remaining.id,
                                job_id=job.id,
                                event_type="cancelled",
                                event_timestamp=cancel_ts,
                                details=cancel_details
                            )
                            db.add(evt)
                            dynamodb_tracking.update_dispatch_status(
                                remaining.id,
                                status="cancelled",
                                failed_at=remaining.failed_at,
                                skip_reason=remaining.skip_reason,
                            )
                            dynamodb_tracking.put_event({
                                "id": evt.id,
                                "recipient_id": remaining.id,
                                "job_id": job.id,
                                "event_type": "cancelled",
                                "event_timestamp": cancel_ts,
                                "details": cancel_details,
                            })
                db.commit()
                clear_cancellation_flag(job_id)
                return

            batch = recipients[i:i + batch_size]
            for recipient in batch:
                if not recipient.is_valid_for_channel:
                    recipient.status = "skipped"
                    skipped_count += 1
                    processed_count += 1
                    continue

                if channel == "email":
                    # Brevo transactional email
                    to_email = recipient.normalized_email or ""
                    to_name = recipient.normalized_name or "Valued Client"
                    subject = recipient.personalized_subject or "Notice Regarding Your Matter"
                    body = recipient.personalized_body or ""

                    # Deliverability Protection: Check Suppression List (bounces, complaints, unsubscribed)
                    is_suppressed, suppression_reason = is_email_suppressed(db, to_email)
                    if is_suppressed:
                        recipient.status = "skipped"
                        recipient.skip_reason = f"Suppressed: Recipient previously {suppression_reason}"
                        skipped_count += 1
                        processed_count += 1
                        evt = EmailDeliveryEvent(
                            recipient_id=recipient.id,
                            job_id=job.id,
                            event_type="skipped",
                            event_timestamp=utc_now(),
                            details=json.dumps({"reason": recipient.skip_reason, "email": to_email})
                        )
                        db.add(evt)
                        dynamodb_tracking.update_dispatch_status(
                            recipient.id, status="skipped", skip_reason=recipient.skip_reason
                        )
                        dynamodb_tracking.put_event({
                            "recipient_id": recipient.id,
                            "job_id": job.id,
                            "event_type": "skipped",
                            "event_timestamp": evt.event_timestamp,
                            "details": evt.details,
                        })
                        continue

                    # Check if Case PDF delivery is required for this campaign/job
                    is_pdf_required = getattr(job, "require_case_pdf", False) or settings.REQUIRE_CASE_PDF_DELIVERY

                    # Feature 1: Find client's latest associated case PDF in Document Vault
                    client_identifier = recipient.normalized_name or recipient.raw_name or ""
                    doc = None
                    if recipient.document_id:
                        doc = db.query(Document).filter(Document.id == recipient.document_id).first()
                    if not doc:
                        doc = pre_allocated_docs.get(recipient.row_index, {}).get("doc")

                    norm_to_email = to_email.strip().lower()
                    is_dup_occurrence = norm_to_email in seen_emails_in_job
                    if norm_to_email:
                        seen_emails_in_job.add(norm_to_email)

                    if doc and norm_to_email and (norm_to_email, doc.id) not in seen_email_docs:
                        seen_email_docs[(norm_to_email, doc.id)] = recipient.row_index

                    # Server-side guard applies ONLY to duplicate rows (2nd, 3rd... occurrence)
                    if is_dup_occurrence:
                        dup_skip_reason = None
                        if not doc:
                            dup_skip_reason = "no case document found"
                        elif seen_email_docs.get((norm_to_email, doc.id)) != recipient.row_index:
                            first_row = seen_email_docs[(norm_to_email, doc.id)]
                            dup_skip_reason = f"separate notice document not found – only the row {first_row} document exists"

                        if dup_skip_reason:
                            recipient.status = "skipped"
                            recipient.skip_reason = dup_skip_reason
                            skipped_count += 1
                            processed_count += 1
                            evt = EmailDeliveryEvent(
                                recipient_id=recipient.id,
                                job_id=job.id,
                                event_type="skipped",
                                event_timestamp=utc_now(),
                                details=json.dumps({"reason": dup_skip_reason, "email": to_email})
                            )
                            db.add(evt)
                            dynamodb_tracking.update_dispatch_status(
                                recipient.id, status="skipped", skip_reason=dup_skip_reason
                            )
                            dynamodb_tracking.put_event({
                                "recipient_id": recipient.id,
                                "job_id": job.id,
                                "event_type": "skipped",
                                "event_timestamp": evt.event_timestamp,
                                "details": evt.details,
                            })
                            continue
                    
                    if not doc and is_pdf_required:
                        recipient.status = "failed"
                        recipient.failed_at = utc_now()
                        recipient.error_message = (
                            f"Missing Case PDF: No reliably associated case document found in Document Vault for client '{client_identifier}'."
                        )
                        failed_count += 1
                        processed_count += 1
                        evt = EmailDeliveryEvent(
                            recipient_id=recipient.id,
                            job_id=job.id,
                            event_type="failed",
                            event_timestamp=utc_now(),
                            details=json.dumps({"error": recipient.error_message, "client": client_identifier})
                        )
                        db.add(evt)
                        dynamodb_tracking.update_dispatch_status(
                            recipient.id,
                            status="failed",
                            failed_at=recipient.failed_at,
                            error_message=recipient.error_message,
                        )
                        dynamodb_tracking.put_event({
                            "recipient_id": recipient.id,
                            "job_id": job.id,
                            "event_type": "failed",
                            "event_timestamp": evt.event_timestamp,
                            "details": evt.details,
                        })
                        continue

                    attachments_to_send = None
                    doc_filename = None
                    view_url = None

                    if doc:
                        # Validate attachment and generate authorized secure link
                        try:
                            link_info = get_or_create_secure_document_link(db, doc, recipient_id=recipient.id)
                            att_info = validate_and_prepare_case_attachment(doc, max_size_mb=settings.EMAIL_MAX_ATTACHMENT_SIZE_MB)

                            recipient.document_id = doc.id
                            recipient.document_filename = doc.filename
                            recipient.document_link = link_info["view_url"]
                            doc_filename = doc.filename
                            view_url = link_info["view_url"]
                            attachments_to_send = [{"name": att_info["name"], "content": att_info["content"]}]
                        except Exception as doc_err:
                            recipient.status = "failed"
                            recipient.failed_at = utc_now()
                            recipient.error_message = f"Case document attachment error: {str(doc_err)}"
                            failed_count += 1
                            processed_count += 1
                            evt = EmailDeliveryEvent(
                                recipient_id=recipient.id,
                                job_id=job.id,
                                event_type="failed",
                                event_timestamp=utc_now(),
                                details=json.dumps({"error": str(doc_err), "filename": getattr(doc, 'filename', '')})
                            )
                            db.add(evt)
                            dynamodb_tracking.update_dispatch_status(
                                recipient.id,
                                status="failed",
                                failed_at=recipient.failed_at,
                                error_message=recipient.error_message,
                            )
                            dynamodb_tracking.put_event({
                                "recipient_id": recipient.id,
                                "job_id": job.id,
                                "event_type": "failed",
                                "event_timestamp": evt.event_timestamp,
                                "details": evt.details,
                            })
                            continue

                    # Deliverability Safe Tracking Pixel URL (Debounced, no spam-trigger CSS)
                    base_url = (getattr(settings, 'PUBLIC_BASE_URL', None) or getattr(settings, 'BASE_URL', None) or f"http://{settings.HOST}:{settings.PORT}").rstrip('/')
                    pixel_url = f"{base_url}/api/messaging/pixel/{recipient.id}.gif"

                    # Build high-deliverability, responsive XHTML email content and clean plain-text alternative
                    html_content, text_content = build_legal_transactional_email(
                        subject=subject,
                        body_text=body,
                        client_name=to_name,
                        doc_filename=doc_filename,
                        view_url=view_url,
                        pixel_url=pixel_url,
                        firm_name=getattr(settings, "LEGAL_FIRM_NAME", "GGS Associates"),
                        firm_address=getattr(settings, "LEGAL_FIRM_ADDRESS", "Chambers of GGS Associates, High Court Complex"),
                        support_email=getattr(settings, "BREVO_REPLY_TO_EMAIL", "") or getattr(settings, "BREVO_SENDER_EMAIL", "")
                    )

                    # Record submission timestamp
                    recipient.submitted_at = utc_now()

                    # Exponential backoff with jitter for temporary rate limits or network issues
                    max_retries = 2
                    res = None
                    if not email_provider:
                        logger.error(f"Email provider not initialized for job {job_id}")
                        continue

                    for attempt in range(max_retries + 1):
                        res = email_provider.send_email(
                            to_email=to_email,
                            to_name=to_name,
                            subject=subject,
                            html_content=html_content,
                            text_content=text_content,
                            attachments=attachments_to_send
                        )
                        if res["success"] or not res.get("retryable", False) or attempt == max_retries:
                            break
                        backoff = (0.5 * (2 ** attempt)) + random.uniform(0.1, 0.3)
                        time.sleep(backoff)

                    if res and res["success"]:
                        recipient.status = res.get("status") or "accepted" # 'accepted' / 'sent'
                        recipient.accepted_at = utc_now()
                        recipient.provider_message_id = res.get("message_id")
                        accepted_count += 1
                        evt = EmailDeliveryEvent(
                            recipient_id=recipient.id,
                            job_id=job.id,
                            event_type="sent",
                            event_timestamp=utc_now(),
                            provider_message_id=res.get("message_id"),
                            details=json.dumps({
                                "provider": "brevo",
                                "message_id": res.get("message_id"),
                                "document_filename": doc.filename if doc else None,
                                "document_link": view_url
                            })
                        )
                        db.add(evt)
                        dynamodb_tracking.update_dispatch_status(
                            recipient.id,
                            status=recipient.status,
                            submitted_at=recipient.submitted_at,
                            accepted_at=recipient.accepted_at,
                            provider_message_id=recipient.provider_message_id,
                            document_id=recipient.document_id,
                            document_filename=recipient.document_filename,
                            document_link=recipient.document_link,
                        )
                        dynamodb_tracking.put_event({
                            "recipient_id": recipient.id,
                            "job_id": job.id,
                            "event_type": "sent",
                            "event_timestamp": evt.event_timestamp,
                            "provider_message_id": evt.provider_message_id,
                            "details": evt.details,
                        })
                    else:
                        recipient.status = "failed"
                        recipient.failed_at = utc_now()
                        recipient.error_message = res.get("error_message") if res else "Unknown dispatch error"
                        failed_count += 1
                        evt = EmailDeliveryEvent(
                            recipient_id=recipient.id,
                            job_id=job.id,
                            event_type="failed",
                            event_timestamp=utc_now(),
                            details=json.dumps({"error": recipient.error_message})
                        )
                        db.add(evt)
                        dynamodb_tracking.update_dispatch_status(
                            recipient.id,
                            status="failed",
                            submitted_at=recipient.submitted_at,
                            failed_at=recipient.failed_at,
                            error_message=recipient.error_message,
                        )
                        dynamodb_tracking.put_event({
                            "recipient_id": recipient.id,
                            "job_id": job.id,
                            "event_type": "failed",
                            "event_timestamp": evt.event_timestamp,
                            "details": evt.details,
                        })
                        # If Brevo returned an explicit invalid email error, automatically suppress it
                        if recipient.error_message and any(k in (recipient.error_message or "").lower() for k in ["invalid email", "invalid_parameter", "not a valid"]):
                            add_email_suppression(db, to_email, reason="invalid_address", source="brevo_api_dispatch", details=recipient.error_message)

                elif channel == "whatsapp":
                    if not whatsapp_provider:
                        logger.error(f"WhatsApp provider not initialized for job {job_id}")
                        continue
                    # Twilio WhatsApp
                    to_phone = recipient.normalized_phone or ""
                    body = recipient.personalized_body or ""

                    max_retries = 2
                    res = None
                    for attempt in range(max_retries + 1):
                        res = whatsapp_provider.send_whatsapp(
                            to_phone=to_phone,
                            message_body=body
                        )
                        if res["success"] or not res.get("retryable", False) or attempt == max_retries:
                            break
                        time.sleep(0.5 * (attempt + 1))

                    if res and res["success"]:
                        recipient.status = res["status"] # 'accepted' / 'queued'
                        recipient.provider_message_id = res.get("message_id")
                        accepted_count += 1
                    else:
                        recipient.status = "failed"
                        recipient.error_message = res.get("error_message") if res else "Unknown dispatch error"
                        failed_count += 1

                processed_count += 1

            # Commit batch updates and update job counters progressively
            job.processed_count = processed_count
            job.accepted_count = accepted_count
            job.failed_count = failed_count
            job.skipped_count = skipped_count
            db.commit()

            # Rate limit throttle between batches
            if i + batch_size < total:
                time.sleep(batch_delay)

        # Finalize job status
        db.refresh(job)
        if job.status != "cancelled":
            if failed_count > 0 and accepted_count > 0:
                job.status = "partially_failed"
            elif failed_count > 0 and accepted_count == 0:
                job.status = "failed"
            else:
                job.status = "completed"
            job.completed_at = utc_now()
            db.commit()
            if channel == "email":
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
                    "started_at": job.started_at,
                    "completed_at": job.completed_at,
                })

        logger.info(
            f"Finished Job {job_id}. Status: {job.status} | Processed: {processed_count} | Accepted: {accepted_count} | Failed: {failed_count} | Skipped: {skipped_count}"
        )

    except Exception as ex:
        logger.exception(f"Unexpected worker crash for Job {job_id}: {ex}")
        try:
            job = db.query(MessagingJob).filter(MessagingJob.id == job_id).first()
            if job:
                job.status = "failed"
                job.error_message = f"Background worker exception: {str(ex)}"
                job.completed_at = utc_now()
                db.commit()
        except Exception:
            pass
    finally:
        clear_cancellation_flag(job_id)
        db.close()


def spawn_messaging_worker(job_id: str):
    """Spawns an asynchronous background thread to execute the messaging job."""
    thread = threading.Thread(
        target=execute_messaging_job_sync,
        args=(job_id,),
        name=f"MessagingWorker-{job_id}",
        daemon=True
    )
    thread.start()


def recover_interrupted_jobs():
    """
    Called on FastAPI startup: inspects database for any jobs left in 'processing'
    due to previous server shutdown or restart, marking them so records are not lost.
    """
    db = SessionLocal()
    try:
        stuck_jobs = db.query(MessagingJob).filter(MessagingJob.status == "processing").all()
        for job in stuck_jobs:
            logger.warning(f"Recovering interrupted job {job.id} from prior restart.")
            job.status = "partially_failed"
            job.error_message = "Server restarted while job was in progress. Partial batch delivered."
            job.completed_at = utc_now()
        if stuck_jobs:
            db.commit()
            logger.info(f"Recovered {len(stuck_jobs)} interrupted messaging jobs.")
    except Exception as ex:
        logger.error(f"Error checking for interrupted jobs on startup: {ex}")
    finally:
        db.close()