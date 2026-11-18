import io
import zipfile
import logging
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.config import settings
from app.models import Document, AccessToken, AuditLog, PDFJob, DetectedCase
from app.schemas import (
    DocumentResponse, OriginalDocumentResponse, AccessTokenResponse, RevokeTokenRequest,
    RevokeTokenResponse, GenerateLinkRequest, AuditLogResponse
)
from app.storage import storage
from app.security import (
    create_document_token, revoke_tokens_for_document, build_document_urls
)
from app.audit import record_audit_event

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
    Populates original_document_name from parent PDFJob.
    Batch-fetches access tokens to eliminate N+1 query overhead.
    """
    query = db.query(Document, PDFJob.filename.label("original_document_name")).outerjoin(
        PDFJob, Document.job_id == PDFJob.id
    ).filter((Document.document_type == None) | (Document.document_type != "original"))
    if job_id:
        query = query.filter(Document.job_id == job_id)
    if search:
        search_pattern = f"%{search.strip()}%"
        query = query.filter(
            (Document.case_reference.ilike(search_pattern)) |
            (Document.filename.ilike(search_pattern)) |
            (PDFJob.filename.ilike(search_pattern))
        )

    results = query.order_by(Document.created_at.desc(), Document.sequence_number.asc()).all()
    if not results:
        return []

    doc_ids = [doc.id for doc, _ in results]

    # Batch query active tokens for all returned documents
    active_tokens = db.query(AccessToken).filter(
        AccessToken.document_id.in_(doc_ids),
        AccessToken.is_active == True
    ).order_by(AccessToken.created_at.desc()).all()

    token_map = {}
    for tok in active_tokens:
        if tok.document_id not in token_map:
            urls = build_document_urls(tok.token)
            token_map[tok.document_id] = {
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

    res = []
    for doc, orig_name in results:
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
            "original_document_name": orig_name or "—",
            "document_type": getattr(doc, "document_type", "split") or "split",
            "file_size": doc.file_size,
            "sha256_hash": doc.sha256_hash,
            "created_at": doc.created_at,
            "active_token": token_map.get(doc.id),
            "view_url": f"/api/documents/{doc.id}/view",
            "download_url": f"/api/documents/{doc.id}/download"
        })
    return res


@router.get("/original", response_model=List[OriginalDocumentResponse])
def list_original_documents(
    search: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """
    List all original PDF documents uploaded by users.
    Grouped and ordered with newest upload dates and exact timestamps first.
    Includes detected case references, file size, status, and action URLs.
    """
    query = db.query(PDFJob)
    if search:
        search_pattern = f"%{search.strip()}%"
        job_ids_with_case = select(DetectedCase.job_id).filter(
            DetectedCase.case_reference.ilike(search_pattern)
        )
        query = query.filter(
            (PDFJob.filename.ilike(search_pattern)) |
            (PDFJob.id.in_(job_ids_with_case))
        )

    jobs = query.order_by(PDFJob.created_at.desc()).all()
    if not jobs:
        return []

    job_ids = [j.id for j in jobs]

    # Pre-fetch detected cases for these jobs in a single query
    cases = db.query(
        DetectedCase.job_id,
        DetectedCase.case_reference
    ).filter(DetectedCase.job_id.in_(job_ids)).all()

    cases_by_job = {}
    for j_id, c_ref in cases:
        if j_id not in cases_by_job:
            cases_by_job[j_id] = []
        if c_ref and c_ref not in cases_by_job[j_id]:
            cases_by_job[j_id].append(c_ref)

    # Pre-fetch split documents count for these jobs
    split_counts = dict(
        db.query(Document.job_id, func.count(Document.id))
        .filter(Document.job_id.in_(job_ids))
        .filter((Document.document_type == None) | (Document.document_type != "original"))
        .group_by(Document.job_id)
        .all()
    )

    # Pre-fetch total cases count
    total_cases_counts = dict(
        db.query(DetectedCase.job_id, func.count(DetectedCase.id))
        .filter(DetectedCase.job_id.in_(job_ids))
        .group_by(DetectedCase.job_id)
        .all()
    )

    res = []
    for j in jobs:
        c_refs = cases_by_job.get(j.id, [])
        if c_refs:
            if len(c_refs) == 1:
                ref_display = c_refs[0]
            else:
                ref_display = f"{c_refs[0]} (+{len(c_refs)-1} more)"
        else:
            ref_display = "—"

        ext = "PDF"
        if "." in j.filename:
            ext = j.filename.rsplit(".", 1)[1].upper()

        res.append({
            "id": j.id,
            "job_id": j.id,
            "filename": j.filename,
            "file_type": ext,
            "file_size": j.file_size or 0,
            "total_pages": j.total_pages or 0,
            "case_reference": ref_display,
            "case_references": c_refs,
            "cases_count": total_cases_counts.get(j.id, 0),
            "splits_count": split_counts.get(j.id, 0),
            "status": j.status,
            "created_at": j.created_at,
            "updated_at": j.updated_at,
            "view_url": f"/api/documents/original/{j.id}/view",
            "download_url": f"/api/documents/original/{j.id}/download"
        })
    return res


@router.get("/original/{job_id}/view")
def view_original_document(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Stream the original uploaded PDF document inline in the browser.
    Supports S3-backed objects and local storage.
    """
    job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Original document not found.")

    if not storage.file_exists(job.storage_path):
        raise HTTPException(status_code=404, detail="Original document file not found in storage.")

    try:
        file_path = storage.get_file_path(job.storage_path)
    except Exception as e:
        logger.error(f"Failed to resolve path for job {job_id}: {e}")
        raise HTTPException(status_code=404, detail="Document file path could not be resolved.")

    record_audit_event(
        db,
        event_type="ORIGINAL_DOCUMENT_VIEW",
        job_id=job.id,
        request=request,
        details={"filename": job.filename, "file_size": job.file_size}
    )

    return FileResponse(
        path=str(file_path),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{job.filename}"',
            "Cache-Control": "private, no-store, max-age=0",
            "X-Content-Type-Options": "nosniff"
        }
    )


@router.get("/original/{job_id}/download")
def download_original_document(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Download the original uploaded PDF document as an attachment.
    Supports direct streaming or temporary S3 pre-signed URL redirection.
    """
    job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Original document not found.")

    if not storage.file_exists(job.storage_path):
        raise HTTPException(status_code=404, detail="Original document file not found in storage.")

    record_audit_event(
        db,
        event_type="ORIGINAL_DOCUMENT_DOWNLOAD",
        job_id=job.id,
        request=request,
        details={"filename": job.filename, "file_size": job.file_size}
    )

    if request.query_params.get("presigned"):
        presigned_url = storage.generate_presigned_url(
            job.storage_path,
            filename=job.filename,
            expires_in=settings.S3_PRESIGNED_EXPIRY_SECONDS,
            inline=False
        )
        if presigned_url:
            from fastapi.responses import RedirectResponse
            return RedirectResponse(url=presigned_url, status_code=307)

    try:
        file_path = storage.get_file_path(job.storage_path)
    except Exception as e:
        logger.error(f"Failed to resolve path for job {job_id}: {e}")
        raise HTTPException(status_code=404, detail="Document file path could not be resolved.")

    return FileResponse(
        path=str(file_path),
        media_type="application/pdf",
        filename=job.filename,
        headers={
            "Content-Disposition": f'attachment; filename="{job.filename}"',
            "Cache-Control": "private, no-store, max-age=0",
            "X-Content-Type-Options": "nosniff"
        }
    )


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

    orig_name = doc.job.filename if doc.job else "—"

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
        "original_document_name": orig_name,
        "document_type": getattr(doc, "document_type", "split") or "split",
        "file_size": doc.file_size,
        "sha256_hash": doc.sha256_hash,
        "created_at": doc.created_at,
        "active_token": tok_resp,
        "view_url": f"/api/documents/{doc.id}/view",
        "download_url": f"/api/documents/{doc.id}/download"
    }


@router.get("/{document_id}/link", response_model=AccessTokenResponse)
def get_or_create_link(
    document_id: str,
    request: Request,
    expiry_hours: Optional[int] = Query(None),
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


@router.get("/{document_id}/view")
def view_document(
    document_id: str,
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Stream the split case PDF document inline in the browser.
    """
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")

    if not storage.file_exists(doc.storage_key):
        raise HTTPException(status_code=404, detail="Document file not found in storage.")

    try:
        file_path = storage.get_file_path(doc.storage_key)
    except Exception as e:
        logger.error(f"Failed to resolve path for document {document_id}: {e}")
        raise HTTPException(status_code=404, detail="Document file path could not be resolved.")

    record_audit_event(
        db,
        event_type="DOCUMENT_VIEW",
        document_id=doc.id,
        job_id=doc.job_id,
        request=request,
        details={"filename": doc.filename, "file_size": doc.file_size}
    )

    return FileResponse(
        path=str(file_path),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{doc.filename}"',
            "Cache-Control": "private, no-store, max-age=0",
            "X-Content-Type-Options": "nosniff"
        }
    )


@router.get("/{document_id}/download")
def download_document(
    document_id: str,
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Download the split case PDF document as an attachment.
    Supports direct streaming or temporary S3 pre-signed URL redirection.
    """
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")

    if not storage.file_exists(doc.storage_key):
        raise HTTPException(status_code=404, detail="Document file not found in storage.")

    record_audit_event(
        db,
        event_type="DOCUMENT_DOWNLOAD",
        document_id=doc.id,
        job_id=doc.job_id,
        request=request,
        details={"filename": doc.filename, "file_size": doc.file_size}
    )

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

    try:
        file_path = storage.get_file_path(doc.storage_key)
    except Exception as e:
        logger.error(f"Failed to resolve path for document {document_id}: {e}")
        raise HTTPException(status_code=404, detail="Document file path could not be resolved.")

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


@router.get("/bundle/zip")
def download_job_zip(
    request: Request,
    job_id: str = Query(..., description="The PDF job ID to bundle"),
    db: Session = Depends(get_db)
):
    """
    Download a consolidated ZIP archive of all split case PDFs for a job.
    Each case remains an individual, cleanly named PDF inside the archive.
    """
    job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    docs = db.query(Document).filter(
        Document.job_id == job_id,
        (Document.document_type == None) | (Document.document_type != "original")
    ).all()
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
