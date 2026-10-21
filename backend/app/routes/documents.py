import io
import zipfile
import logging
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from backend.app.database import get_db
from backend.app.models import Document, AccessToken, AuditLog, PDFJob
from backend.app.schemas import (
    DocumentResponse, AccessTokenResponse, RevokeTokenRequest,
    RevokeTokenResponse, GenerateLinkRequest, AuditLogResponse
)
from backend.app.storage import storage
from backend.app.security import (
    create_document_token, revoke_tokens_for_document, build_document_urls
)
from backend.app.audit import record_audit_event

router = APIRouter(prefix="/api/documents", tags=["Documents"])
logger = logging.getLogger("lexflow.documents")

@router.get("", response_model=List[DocumentResponse])
def list_documents(
    job_id: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """
    List authorized split case documents. Supports filtering by job_id and text search.
    """
    query = db.query(Document)
    if job_id:
        query = query.filter(Document.job_id == job_id)
    if search:
        search_pattern = f"%{search.strip()}%"
        query = query.filter(
            (Document.case_reference.ilike(search_pattern)) |
            (Document.filename.ilike(search_pattern))
        )

    documents = query.order_by(Document.created_at.desc(), Document.sequence_number.asc()).all()

    res = []
    for doc in documents:
        # Find latest active token
        active_tok = db.query(AccessToken).filter(
            AccessToken.document_id == doc.id,
            AccessToken.is_active == True
        ).order_by(AccessToken.created_at.desc()).first()

        tok_resp = None
        if active_tok:
            urls = build_document_urls(active_tok.token)
            tok_resp = {
                "id": active_tok.id,
                "document_id": active_tok.document_id,
                "token": active_tok.token,
                "is_active": active_tok.is_active,
                "expires_at": active_tok.expires_at,
                "access_count": active_tok.access_count,
                "created_at": active_tok.created_at,
                "revoked_at": active_tok.revoked_at,
                "revoked_reason": active_tok.revoked_reason,
                "view_url": urls["view_url"],
                "download_url": urls["download_url"]
            }

        res.append({
            "id": doc.id,
            "job_id": doc.job_id,
            "case_id": doc.case_id,
            "case_reference": doc.case_reference,
            "sequence_number": doc.sequence_number,
            "start_page": doc.start_page,
            "end_page": doc.end_page,
            "page_count": doc.page_count,
            "filename": doc.filename,
            "file_size": doc.file_size,
            "sha256_hash": doc.sha256_hash,
            "created_at": doc.created_at,
            "active_token": tok_resp
        })
    return res


@router.get("/{document_id}", response_model=DocumentResponse)
def get_document(document_id: str, db: Session = Depends(get_db)):
    """Retrieve metadata and active token for a single document."""
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")

    active_tok = db.query(AccessToken).filter(
        AccessToken.document_id == doc.id,
        AccessToken.is_active == True
    ).order_by(AccessToken.created_at.desc()).first()

    tok_resp = None
    if active_tok:
        urls = build_document_urls(active_tok.token)
        tok_resp = {
            "id": active_tok.id,
            "document_id": active_tok.document_id,
            "token": active_tok.token,
            "is_active": active_tok.is_active,
            "expires_at": active_tok.expires_at,
            "access_count": active_tok.access_count,
            "created_at": active_tok.created_at,
            "revoked_at": active_tok.revoked_at,
            "revoked_reason": active_tok.revoked_reason,
            "view_url": urls["view_url"],
            "download_url": urls["download_url"]
        }

    return {
        "id": doc.id,
        "job_id": doc.job_id,
        "case_id": doc.case_id,
        "case_reference": doc.case_reference,
        "sequence_number": doc.sequence_number,
        "start_page": doc.start_page,
        "end_page": doc.end_page,
        "page_count": doc.page_count,
        "filename": doc.filename,
        "file_size": doc.file_size,
        "sha256_hash": doc.sha256_hash,
        "created_at": doc.created_at,
        "active_token": tok_resp
    }


@router.get("/{document_id}/link", response_model=AccessTokenResponse)
def get_or_create_link(
    document_id: str,
    expiry_hours: Optional[int] = Query(None),
    request: Request = None,
    db: Session = Depends(get_db)
):
    """
    Generate or retrieve an authorized unguessable access link for a document.
    """
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")

    # Check for existing active token
    tok = db.query(AccessToken).filter(
        AccessToken.document_id == doc.id,
        AccessToken.is_active == True
    ).order_by(AccessToken.created_at.desc()).first()

    if not tok:
        tok = create_document_token(db, doc.id, expiry_hours=expiry_hours)
        record_audit_event(
            db,
            event_type="LINK_CREATED",
            document_id=doc.id,
            job_id=doc.job_id,
            request=request,
            details={"token_id": tok.id, "expiry_hours": expiry_hours}
        )

    urls = build_document_urls(tok.token)
    return {
        "id": tok.id,
        "document_id": tok.document_id,
        "token": tok.token,
        "is_active": tok.is_active,
        "expires_at": tok.expires_at,
        "access_count": tok.access_count,
        "created_at": tok.created_at,
        "revoked_at": tok.revoked_at,
        "revoked_reason": tok.revoked_reason,
        "view_url": urls["view_url"],
        "download_url": urls["download_url"]
    }


@router.post("/{document_id}/revoke-link", response_model=RevokeTokenResponse)
def revoke_link(
    document_id: str,
    payload: RevokeTokenRequest,
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Revoke all active access links for a document.
    """
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")

    revoked_count = revoke_tokens_for_document(db, doc.id, reason=payload.reason or "Revoked by user")

    from datetime import datetime, timezone
    revoked_at = datetime.now(timezone.utc)

    record_audit_event(
        db,
        event_type="LINK_REVOKED",
        document_id=doc.id,
        job_id=doc.job_id,
        request=request,
        details={"revoked_count": revoked_count, "reason": payload.reason}
    )

    return {
        "success": True,
        "document_id": doc.id,
        "revoked_at": revoked_at,
        "message": f"Successfully revoked {revoked_count} active access link(s)."
    }


@router.get("/bundle/zip")
def download_job_zip(
    job_id: str = Query(..., description="The PDF job ID to bundle"),
    request: Request = None,
    db: Session = Depends(get_db)
):
    """
    Download a consolidated ZIP archive of all split case PDFs for a job.
    Each case remains an individual, cleanly named PDF inside the archive.
    """
    job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    docs = db.query(Document).filter(Document.job_id == job_id).all()
    if not docs:
        raise HTTPException(status_code=400, detail="No split documents available for this job.")

    # Create in-memory zip
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for d in docs:
            try:
                file_bytes = storage.get_file_bytes(d.storage_key)
                zf.writestr(d.filename, file_bytes)
            except Exception as e:
                logger.error(f"Error packing file {d.filename} into zip: {e}")

    zip_buffer.seek(0)
    zip_filename = f"LexFlow_Job_{job.id[:8]}_SplitCases.zip"

    record_audit_event(
        db,
        event_type="ZIP_DOWNLOAD",
        job_id=job.id,
        request=request,
        details={"documents_count": len(docs), "zip_filename": zip_filename}
    )

    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{zip_filename}"'}
    )


@router.get("/security/audit-logs", response_model=List[AuditLogResponse])
def list_audit_logs(
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db)
):
    """List recent security and access audit logs."""
    logs = db.query(AuditLog).order_by(AuditLog.timestamp.desc()).limit(limit).all()
    return logs
