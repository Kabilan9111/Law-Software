import uuid
import json
import logging
from datetime import timezone
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy.orm import Session
from sqlalchemy import desc

from app.database import get_db
from app.config import settings
from app.storage import storage
from app.security import verify_access_token
from app.audit import record_audit_event
from app.models import AccessToken, MessagingRecipient, EmailDeliveryEvent, utc_now
from app.messaging.dynamodb_tracking import dynamodb_tracking

router = APIRouter(tags=["Document Access & Viewer"])
logger = logging.getLogger("lexflow.viewer")

@router.get("/d/{token}")
def access_document_by_token(
    token: str,
    request: Request,
    download: Optional[int] = Query(0),
    raw: Optional[int] = Query(0),
    db: Session = Depends(get_db)
):
    """
    Step 6: Secure document link validation and delivery.
    - Cryptographically unguessable token.
    - Validates active status and expiration.
    - Returns inline PDF stream or custom viewer HTML.
    - Audits every access attempt.
    """
    doc, error_code = verify_access_token(db, token)

    if error_code == "INVALID":
        record_audit_event(
            db,
            event_type="UNAUTHORIZED_ACCESS_ATTEMPT",
            request=request,
            details={"token_prefix": token[:8] if token else "", "reason": "Invalid or unknown token"}
        )
        return generate_error_html(
            title="404 — Document Not Found",
            subtitle="The requested document link is invalid or does not exist.",
            description="Please verify the URL or contact your legal administrator to issue a valid secure link.",
            status_code=404
        )

    if error_code == "REVOKED":
        record_audit_event(
            db,
            event_type="REVOKED_ACCESS_ATTEMPT",
            document_id=doc.id if doc else None,
            request=request,
            details={"token_prefix": token[:8]}
        )
        return generate_error_html(
            title="403 — Access Link Revoked",
            subtitle="This document access link has been revoked by the sender.",
            description="Access to this confidential legal record is no longer permitted using this link.",
            status_code=403
        )

    if error_code == "EXPIRED":
        record_audit_event(
            db,
            event_type="EXPIRED_ACCESS_ATTEMPT",
            document_id=doc.id if doc else None,
            request=request,
            details={"token_prefix": token[:8]}
        )
        return generate_error_html(
            title="410 — Access Link Expired",
            subtitle="This secure document link has expired.",
            description="In compliance with legal document retention and security policies, temporary access links expire automatically. Request a new link from the case manager.",
            status_code=410
        )

    # File retrieval from private storage
    try:
        file_path = storage.get_file_path(doc.storage_key)
    except FileNotFoundError:
        logger.error(f"Storage file missing for document {doc.id}: {doc.storage_key}")
        if raw or "text/html" not in request.headers.get("accept", ""):
            raise HTTPException(status_code=404, detail="The physical document file could not be located in private storage.")
        return generate_error_html(
            title="404 — Document Not Found",
            subtitle="The physical document file could not be located in storage.",
            description="The document metadata exists in the database, but the physical PDF file could not be located in local storage or AWS S3.",
            status_code=404
        )

    # Record access audit event
    action_type = "DOCUMENT_DOWNLOAD" if download else "DOCUMENT_ACCESS"
    record_audit_event(
        db,
        event_type=action_type,
        document_id=doc.id,
        job_id=doc.job_id,
        request=request,
        details={
            "case_reference": doc.case_reference,
            "sequence_number": doc.sequence_number,
            "filename": doc.filename,
            "download": bool(download)
        }
    )

    # Document Access Tracking for associated recipient
    clean_token = token.split("?")[0].strip() if token else ""
    token_record = db.query(AccessToken).filter(AccessToken.token == clean_token).first()
    recipient = None
    if token_record and token_record.recipient_id:
        recipient = db.query(MessagingRecipient).filter(MessagingRecipient.id == token_record.recipient_id).first()

    if recipient:
        client_ip = request.client.host if request.client else None
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            client_ip = forwarded.split(",")[0].strip()
        user_agent = request.headers.get("user-agent", "")
        now_ts = utc_now()

        if download:
            evt = EmailDeliveryEvent(
                id=str(uuid.uuid4()),
                recipient_id=recipient.id,
                job_id=recipient.job_id,
                event_type="document_downloaded",
                event_timestamp=now_ts,
                provider_message_id=recipient.provider_message_id,
                details=json.dumps({
                    "source": "viewer",
                    "action": "download",
                    "document_id": doc.id,
                    "filename": doc.filename,
                    "client_ip": client_ip,
                    "user_agent": user_agent
                })
            )
            db.add(evt)
            recipient.document_download_count = (recipient.document_download_count or 0) + 1
            if not recipient.first_document_accessed_at:
                recipient.first_document_accessed_at = now_ts
            recipient.last_document_accessed_at = now_ts
            db.commit()
            dynamodb_tracking.record_document_event(
                recipient_id=recipient.id,
                event_type="document_downloaded",
                event_ts=now_ts,
                event_id=evt.id,
                job_id=recipient.job_id,
                provider_message_id=recipient.provider_message_id,
                details=evt.details,
            )
        else:
            # Debounce raw iframe embed request if immediately following viewer HTML request (< 3s)
            last_view = db.query(EmailDeliveryEvent).filter(
                EmailDeliveryEvent.recipient_id == recipient.id,
                EmailDeliveryEvent.event_type == "document_viewed"
            ).order_by(EmailDeliveryEvent.event_timestamp.desc()).first()

            should_record_view = True
            if last_view and last_view.event_timestamp:
                lv_ts = last_view.event_timestamp
                if lv_ts.tzinfo is None:
                    lv_ts = lv_ts.replace(tzinfo=timezone.utc)
                if (now_ts - lv_ts).total_seconds() < 3.0:
                    should_record_view = False

            if should_record_view:
                evt = EmailDeliveryEvent(
                    id=str(uuid.uuid4()),
                    recipient_id=recipient.id,
                    job_id=recipient.job_id,
                    event_type="document_viewed",
                    event_timestamp=now_ts,
                    provider_message_id=recipient.provider_message_id,
                    details=json.dumps({
                        "source": "viewer",
                        "action": "view",
                        "document_id": doc.id,
                        "filename": doc.filename,
                        "client_ip": client_ip,
                        "user_agent": user_agent
                    })
                )
                db.add(evt)
                if not recipient.first_document_accessed_at:
                    recipient.first_document_accessed_at = now_ts
                recipient.last_document_accessed_at = now_ts
                recipient.document_access_count = (recipient.document_access_count or 0) + 1
                db.commit()
                dynamodb_tracking.record_document_event(
                    recipient_id=recipient.id,
                    event_type="document_viewed",
                    event_ts=now_ts,
                    event_id=evt.id,
                    job_id=recipient.job_id,
                    provider_message_id=recipient.provider_message_id,
                    details=evt.details,
                )

    # 1. Attachment download request
    if download:
        if request.query_params.get("presigned"):
            presigned_url = storage.generate_presigned_url(
                doc.storage_key,
                filename=doc.filename,
                expires_in=settings.S3_PRESIGNED_EXPIRY_SECONDS,
                inline=False
            )
            if presigned_url:
                from fastapi.responses import RedirectResponse
                return RedirectResponse(url=presigned_url, status_code=307)

        return FileResponse(
            path=str(file_path),
            media_type="application/pdf",
            filename=doc.filename,
            headers={
                "Content-Disposition": f'attachment; filename="{doc.filename}"',
                "Cache-Control": "private, no-store, max-age=0",
                "X-Content-Type-Options": "nosniff"
            }
        )

    # 2. Raw inline PDF request (e.g., embedded iframe or direct PDF viewer)
    if raw or "text/html" not in request.headers.get("accept", ""):
        return FileResponse(
            path=str(file_path),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'inline; filename="{doc.filename}"',
                "Cache-Control": "private, no-store, max-age=0",
                "X-Content-Type-Options": "nosniff"
            }
        )

    # 3. Interactive Web Viewer with LexFlow legal branding
    return generate_viewer_html(doc, token)


def generate_error_html(title: str, subtitle: str, description: str, status_code: int = 404):
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>{title} — LexFlow Legal</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;700&family=Playfair+Display:wght@600;700&display=swap" rel="stylesheet">
  <style>
    body {{
      margin: 0;
      padding: 0;
      background: #F8F6F0;
      font-family: 'DM Sans', sans-serif;
      color: #1E293B;
      display: flex;
      align-items: center;
      justify-content: center;
      min-height: 100vh;
    }}
    .card {{
      background: #FFFFFF;
      border: 1px solid #E8E2D9;
      border-top: 5px solid #80142B;
      border-radius: 8px;
      padding: 40px;
      max-width: 520px;
      text-align: center;
      box-shadow: 0 10px 25px rgba(0,0,0,0.05);
    }}
    h1 {{
      font-family: 'Playfair Display', serif;
      color: #80142B;
      margin-top: 0;
      font-size: 26px;
    }}
    h3 {{
      font-size: 17px;
      font-weight: 600;
      color: #0F172A;
      margin-bottom: 12px;
    }}
    p {{
      color: #64748B;
      font-size: 14px;
      line-height: 1.6;
    }}
    .badge {{
      display: inline-block;
      padding: 4px 12px;
      border-radius: 12px;
      font-size: 12px;
      font-weight: 600;
      background: #FEE2E2;
      color: #991B1B;
      margin-bottom: 16px;
    }}
    .brand {{
      font-size: 12px;
      letter-spacing: 1px;
      color: #94A3B8;
      text-transform: uppercase;
      margin-top: 24px;
    }}
  </style>
</head>
<body>
  <div class="card">
    <div class="badge">SECURITY ENFORCEMENT</div>
    <h1>{title}</h1>
    <h3>{subtitle}</h3>
    <p>{description}</p>
    <div class="brand">LexFlow Legal Intelligence &bull; Access Control</div>
  </div>
</body>
</html>"""
    return HTMLResponse(content=html, status_code=status_code)


def generate_viewer_html(doc, token: str):
    raw_pdf_url = f"/d/{token}?raw=1"
    download_url = f"/d/{token}?download=1"

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>{doc.case_reference} - Case {doc.sequence_number} | LexFlow Secure Viewer</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Playfair+Display:wght@600;700&display=swap" rel="stylesheet">
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 0;
      background: #0E1726;
      font-family: 'DM Sans', sans-serif;
      display: flex;
      flex-direction: column;
      height: 100vh;
      overflow: hidden;
    }}
    .header {{
      background: #162032;
      border-bottom: 1px solid #2A3850;
      color: #F8F6F0;
      padding: 12px 24px;
      display: flex;
      align-items: center;
      justify-content: space-between;
    }}
    .branding {{
      display: flex;
      align-items: center;
      gap: 12px;
    }}
    .logo {{
      font-family: 'Playfair Display', serif;
      font-size: 20px;
      font-weight: 700;
      color: #F8F6F0;
      letter-spacing: 0.5px;
    }}
    .logo span {{
      color: #C5A880;
    }}
    .case-info {{
      display: flex;
      align-items: center;
      gap: 16px;
    }}
    .case-title {{
      font-weight: 600;
      font-size: 15px;
      color: #F1F5F9;
    }}
    .badge {{
      background: #80142B;
      color: #FFF;
      font-size: 11px;
      padding: 3px 8px;
      border-radius: 4px;
      font-weight: 600;
      letter-spacing: 0.5px;
    }}
    .meta-tag {{
      font-size: 13px;
      color: #94A3B8;
    }}
    .actions {{
      display: flex;
      align-items: center;
      gap: 12px;
    }}
    .btn {{
      background: #80142B;
      color: #FFFFFF;
      border: none;
      padding: 7px 16px;
      border-radius: 4px;
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
      text-decoration: none;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      transition: background 0.15s ease;
    }}
    .btn:hover {{
      background: #9B1B30;
    }}
    .viewer-frame {{
      flex: 1;
      width: 100%;
      height: 100%;
      border: none;
      background: #1E293B;
    }}
  </style>
</head>
<body>
  <div class="header">
    <div class="branding">
      <div class="logo">Lex<span>Flow</span></div>
      <div class="badge">CONFIDENTIAL CASE FILE</div>
    </div>
    <div class="case-info">
      <div class="case-title">{doc.case_reference} &bull; Case {doc.sequence_number}</div>
      <div class="meta-tag">Pages {doc.start_page}–{doc.end_page} ({doc.page_count} pages)</div>
    </div>
    <div class="actions">
      <a href="{download_url}" class="btn">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
          <polyline points="7 10 12 15 17 10"></polyline>
          <line x1="12" y1="15" x2="12" y2="3"></line>
        </svg>
        Download PDF
      </a>
    </div>
  </div>
  <iframe class="viewer-frame" src="{raw_pdf_url}" title="Document Viewer"></iframe>
</body>
</html>"""
    return HTMLResponse(content=html)
