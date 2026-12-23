import os
import json
import hashlib
import logging
from pathlib import Path
from typing import List, Optional
from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException, BackgroundTasks, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
import pymupdf

from app.config import settings
from app.database import get_db, SessionLocal
from app.models import PDFJob, DetectedCase, Document, AccessToken
from app.schemas import (
    PDFJobResponse, PDFJobDetailResponse, DetectedCaseResponse,
    DetectedCaseUpdate, DetectedCaseCreate
)
from app.storage import storage
from app.detector import detect_cases_in_pdf, recalculate_case_ranges, validate_case_partitioning
from app.splitter import split_pdf_for_case
from app.messaging.case_delivery import extract_client_name_from_pages
from app.security import create_document_token, build_document_urls
from app.audit import record_audit_event

router = APIRouter(prefix="/api/pdf-jobs", tags=["PDF Jobs"])
logger = logging.getLogger("lexflow.jobs")

def _cleanup_temp_processing_file(file_path: Optional[Path]):
    """Safely removes only temporary working files generated in settings.TEMP_DIR."""
    if file_path is None:
        return
    try:
        p = Path(file_path).resolve()
        temp_dir = settings.TEMP_DIR.resolve()
        if p.is_file() and temp_dir in p.parents:
            p.unlink(missing_ok=True)
            logger.debug(f"Cleaned up temporary working file: {p}")
    except Exception as e:
        logger.warning(f"Error cleaning up temporary file {file_path}: {e}")

def process_pdf_scan_task(job_id: str, custom_pattern: Optional[str] = None):
    """Background task to extract text, run OCR fallback, and detect case boundaries."""
    db = SessionLocal()
    temp_source_path: Optional[Path] = None
    try:
        job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
        if not job:
            return

        job.status = "processing"
        job.current_stage = "Deep Text Extraction & OCR Inspection"
        job.progress_percent = 5
        db.commit()

        source_file = storage.get_file_path(job.storage_path)
        if settings.TEMP_DIR.resolve() in source_file.resolve().parents:
            temp_source_path = source_file
        source_abs_path = str(source_file)

        def update_progress(pct: int, stage: str):
            # Update job progress in database
            if job:
                job.progress_percent = pct
                job.current_stage = stage
                db.commit()

        # Run detector
        detected_cases, total_pages = detect_cases_in_pdf(
            source_abs_path,
            custom_pattern=custom_pattern,
            progress_callback=update_progress
        )

        job.total_pages = total_pages

        # Clean existing detected cases if any (idempotency)
        db.query(DetectedCase).filter(DetectedCase.job_id == job_id).delete()

        # Persist detected cases
        for c in detected_cases:
            case_record = DetectedCase(
                job_id=job.id,
                case_reference=c["case_reference"],
                sequence_number=c["sequence_number"],
                start_page=c["start_page"],
                end_page=c["end_page"],
                total_pages=c["total_pages"],
                confidence_status=c["confidence_status"],
                confidence_score=c["confidence_score"],
                warnings=json.dumps(c["warnings"]),
                marker_text=c.get("marker_text", ""),
                is_confirmed=c.get("is_confirmed", False),
                split_status="pending"
            )
            db.add(case_record)

        # Determine job status based on detections
        has_uncertainties = any(c["confidence_status"] != "CONFIDENT" for c in detected_cases)
        job.status = "needs_review" if has_uncertainties else "ready_to_split"
        job.current_stage = "Case Review & Boundary Verification"
        job.progress_percent = 100
        db.commit()

        record_audit_event(
            db,
            event_type="SCAN_COMPLETE",
            job_id=job.id,
            details={"cases_count": len(detected_cases), "total_pages": total_pages}
        )

    except Exception as e:
        logger.error(f"Error scanning PDF job {job_id}: {e}", exc_info=True)
        job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
        if job:
            job.status = "failed"
            job.current_stage = "Scan Error"
            job.error_message = f"Failed to process PDF: {str(e)}"
            db.commit()
    finally:
        _cleanup_temp_processing_file(temp_source_path)
        db.close()


def process_pdf_split_task(job_id: str):
    """Background task to split confirmed cases into individual PDFs and generate secure access links."""
    db = SessionLocal()
    temp_source_path: Optional[Path] = None
    try:
        job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
        if not job:
            return

        job.status = "splitting"
        job.current_stage = "Splitting Cases into Individual Documents"
        job.progress_percent = 0
        db.commit()

        cases = db.query(DetectedCase).filter(
            DetectedCase.job_id == job_id
        ).order_by(DetectedCase.start_page).all()

        if not cases:
            job.status = "failed"
            job.error_message = "No confirmed cases available to split."
            db.commit()
            return

        source_file = storage.get_file_path(job.storage_path)
        if settings.TEMP_DIR.resolve() in source_file.resolve().parents:
            temp_source_path = source_file
        source_abs_path = str(source_file)
        total_cases = len(cases)
        used_seqs: set = set()
        src_texts: List[str] = []
        try:
            with pymupdf.open(source_abs_path) as src_pdf:
                src_texts = [str(page.get_text("text") or "") for page in src_pdf]
        except Exception as tex_err:
            logger.warning(f"Could not pre-read page texts for job {job.id}: {tex_err}")

        for idx, case in enumerate(cases):
            pct = int(((idx) / max(total_cases, 1)) * 95)
            job.progress_percent = pct

            split_seq = case.sequence_number
            if split_seq in used_seqs:
                split_seq = max(used_seqs) + 1
            used_seqs.add(split_seq)

            case_pages = src_texts[case.start_page - 1 : case.end_page] if src_texts else []
            extracted_client = extract_client_name_from_pages(case_pages)
            doc_case_ref = extracted_client or case.case_reference

            job.current_stage = f"Splitting Case {idx+1}/{total_cases}: {doc_case_ref} - {split_seq}"
            db.commit()

            try:
                # Split case PDF
                split_result = split_pdf_for_case(
                    source_pdf_path=source_abs_path,
                    job_id=job.id,
                    case_id=case.id,
                    case_ref=doc_case_ref,
                    sequence_num=split_seq,
                    start_page=case.start_page,
                    end_page=case.end_page
                )

                # Check if document record already exists for this case (idempotency)
                doc_record = db.query(Document).filter(
                    Document.job_id == job.id,
                    Document.case_id == case.id
                ).first()

                if not doc_record:
                    doc_record = Document(
                        job_id=job.id,
                        case_id=case.id,
                        case_reference=doc_case_ref,
                        sequence_number=split_seq,
                        start_page=case.start_page,
                        end_page=case.end_page,
                        page_count=split_result["page_count"],
                        filename=split_result["filename"],
                        storage_key=split_result["storage_key"],
                        file_size=split_result["file_size"],
                        sha256_hash=split_result["sha256_hash"]
                    )
                    db.add(doc_record)
                    db.commit()
                    db.refresh(doc_record)
                else:
                    # Update existing record
                    doc_record.storage_key = split_result["storage_key"]
                    doc_record.file_size = split_result["file_size"]
                    doc_record.sha256_hash = split_result["sha256_hash"]
                    db.commit()

                # Link document to case
                case.document_id = doc_record.id
                case.split_status = "completed"
                db.commit()

                # Automatically generate active secure access token for document if not already existing
                existing_token = db.query(AccessToken).filter(
                    AccessToken.document_id == doc_record.id,
                    AccessToken.is_active == True
                ).first()
                if not existing_token:
                    create_document_token(db, doc_record.id)

            except Exception as case_err:
                logger.error(f"Failed to split case {case.id}: {case_err}")
                case.split_status = "failed"
                db.commit()

        job.status = "completed"
        job.progress_percent = 100
        job.current_stage = "All Case Documents Generated Successfully"
        db.commit()

        record_audit_event(
            db,
            event_type="SPLIT_COMPLETE",
            job_id=job.id,
            details={"total_cases_split": total_cases}
        )

    except Exception as e:
        logger.error(f"Error splitting PDF job {job_id}: {e}", exc_info=True)
        job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
        if job:
            job.status = "failed"
            job.current_stage = "Split Error"
            job.error_message = f"Failed to split documents: {str(e)}"
            db.commit()
    finally:
        _cleanup_temp_processing_file(temp_source_path)
        db.close()


@router.post("", response_model=PDFJobResponse)
async def upload_pdf_job(
    background_tasks: BackgroundTasks,
    request: Request,
    file: UploadFile = File(...),
    custom_pattern: Optional[str] = Form(None),
    db: Session = Depends(get_db)
):
    """
    Step A: Upload PDF and initiate background scanning job.
    Validates PDF format, file size, and encryption.
    """
    # 1. Validate extension and filename
    filename = file.filename
    if not filename or not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF documents are supported (.pdf).")

    # Read initial bytes to validate PDF header
    content = await file.read()
    file_size = len(content)

    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    if file_size > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum allowed size of {settings.MAX_UPLOAD_SIZE_MB} MB."
        )

    if file_size < 10 or not content.startswith(b"%PDF-"):
        raise HTTPException(status_code=400, detail="The uploaded file is not a valid or readable PDF document.")

    # 2. Check encryption / corruption with PyMuPDF
    try:
        test_doc = pymupdf.open(stream=content, filetype="pdf")
        if test_doc.is_encrypted:
            test_doc.close()
            raise HTTPException(
                status_code=400,
                detail="Encrypted or password-protected PDFs are not supported. Please remove password encryption before uploading."
            )
        page_count = len(test_doc)
        test_doc.close()
    except Exception as e:
        if isinstance(e, HTTPException):
            raise e
        raise HTTPException(status_code=400, detail=f"Corrupt or unreadable PDF: {str(e)}")

    if page_count > settings.MAX_PAGES_LIMIT:
        raise HTTPException(
            status_code=400,
            detail=f"PDF page count ({page_count}) exceeds system limit of {settings.MAX_PAGES_LIMIT} pages."
        )

    # 3. Save to private storage
    import uuid
    job_uuid = str(uuid.uuid4())
    safe_name = os.path.basename(filename)
    storage_rel_path = f"uploads/{job_uuid}/{safe_name}"
    storage_key = storage.save_file(content, storage_rel_path)

    # 4. Create database job record
    config_dict = {}
    if custom_pattern:
        config_dict["custom_pattern"] = custom_pattern

    job = PDFJob(
        id=job_uuid,
        filename=safe_name,
        file_size=file_size,
        total_pages=page_count,
        storage_path=storage_key,
        status="uploaded",
        progress_percent=0,
        current_stage="Uploaded, preparing scan...",
        config_json=json.dumps(config_dict) if config_dict else None
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    # Persist corresponding Document record for the original uploaded PDF bundle
    sha256_hash = hashlib.sha256(content).hexdigest()
    orig_doc = Document(
        job_id=job.id,
        case_id=None,
        case_reference=safe_name,
        sequence_number=0,
        start_page=1,
        end_page=page_count,
        page_count=page_count,
        filename=safe_name,
        storage_key=storage_key,
        file_size=file_size,
        sha256_hash=sha256_hash,
        document_type="original"
    )
    db.add(orig_doc)
    db.commit()

    record_audit_event(
        db,
        event_type="UPLOAD",
        job_id=job.id,
        request=request,
        details={"filename": safe_name, "file_size": file_size, "total_pages": page_count}
    )

    # 5. Launch background scan
    background_tasks.add_task(process_pdf_scan_task, job.id, custom_pattern)

    return job


@router.get("", response_model=List[PDFJobResponse])
def list_pdf_jobs(db: Session = Depends(get_db)):
    """List recent PDF processing jobs."""
    jobs = db.query(PDFJob).order_by(PDFJob.created_at.desc()).limit(50).all()
    res = []
    for j in jobs:
        cases_count = db.query(DetectedCase).filter(DetectedCase.job_id == j.id).count()
        j_dict = {
            "id": j.id,
            "filename": j.filename,
            "file_size": j.file_size,
            "total_pages": j.total_pages,
            "status": j.status,
            "progress_percent": j.progress_percent,
            "current_stage": j.current_stage,
            "error_message": j.error_message,
            "created_at": j.created_at,
            "updated_at": j.updated_at,
            "cases_count": cases_count
        }
        res.append(j_dict)
    return res


@router.get("/{job_id}", response_model=PDFJobDetailResponse)
def get_pdf_job(job_id: str, db: Session = Depends(get_db)):
    """Retrieve PDF job status, progress, and detected cases."""
    job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="PDF job not found.")

    cases = db.query(DetectedCase).filter(DetectedCase.job_id == job_id).order_by(DetectedCase.start_page).all()
    cases_resp = []
    for c in cases:
        c_dict = {
            "id": c.id,
            "job_id": c.job_id,
            "case_reference": c.case_reference,
            "sequence_number": c.sequence_number,
            "start_page": c.start_page,
            "end_page": c.end_page,
            "total_pages": c.total_pages,
            "confidence_status": c.confidence_status,
            "confidence_score": c.confidence_score,
            "warnings": json.loads(c.warnings or "[]"),
            "marker_text": c.marker_text,
            "is_confirmed": c.is_confirmed,
            "split_status": c.split_status,
            "document_id": c.document_id,
            "created_at": c.created_at,
            "updated_at": c.updated_at
        }
        cases_resp.append(c_dict)

    return {
        "id": job.id,
        "filename": job.filename,
        "file_size": job.file_size,
        "total_pages": job.total_pages,
        "status": job.status,
        "progress_percent": job.progress_percent,
        "current_stage": job.current_stage,
        "error_message": job.error_message,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "cases_count": len(cases_resp),
        "cases": cases_resp
    }


@router.get("/{job_id}/cases", response_model=List[DetectedCaseResponse])
def get_pdf_job_cases(job_id: str, db: Session = Depends(get_db)):
    """List detected cases and page ranges for a specific job."""
    cases = db.query(DetectedCase).filter(DetectedCase.job_id == job_id).order_by(DetectedCase.start_page).all()
    res = []
    for c in cases:
        res.append({
            "id": c.id,
            "job_id": c.job_id,
            "case_reference": c.case_reference,
            "sequence_number": c.sequence_number,
            "start_page": c.start_page,
            "end_page": c.end_page,
            "total_pages": c.total_pages,
            "confidence_status": c.confidence_status,
            "confidence_score": c.confidence_score,
            "warnings": json.loads(c.warnings or "[]"),
            "marker_text": c.marker_text,
            "is_confirmed": c.is_confirmed,
            "split_status": c.split_status,
            "document_id": c.document_id,
            "created_at": c.created_at,
            "updated_at": c.updated_at
        })
    return res


@router.patch("/{job_id}/cases/{case_id}", response_model=DetectedCaseResponse)
def update_detected_case(
    job_id: str,
    case_id: str,
    payload: DetectedCaseUpdate,
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Step C: Edit a detected case (reference, sequence number, starting page, confirmation).
    """
    case = db.query(DetectedCase).filter(
        DetectedCase.id == case_id,
        DetectedCase.job_id == job_id
    ).first()

    if not case:
        raise HTTPException(status_code=404, detail="Detected case not found.")

    if payload.case_reference is not None:
        case.case_reference = payload.case_reference.strip()

    if payload.sequence_number is not None:
        case.sequence_number = payload.sequence_number

    if payload.start_page is not None:
        case.start_page = payload.start_page

    if payload.end_page is not None:
        case.end_page = payload.end_page

    if payload.is_confirmed is not None:
        case.is_confirmed = payload.is_confirmed

    case.total_pages = max(1, case.end_page - case.start_page + 1)
    case.confidence_status = "MANUALLY_EDITED"
    case.confidence_score = 1.0

    db.commit()
    db.refresh(case)

    record_audit_event(
        db,
        event_type="CASE_EDIT",
        job_id=job_id,
        case_id=case_id,
        request=request,
        details={
            "case_reference": case.case_reference,
            "sequence_number": case.sequence_number,
            "start_page": case.start_page,
            "end_page": case.end_page
        }
    )

    return {
        "id": case.id,
        "job_id": case.job_id,
        "case_reference": case.case_reference,
        "sequence_number": case.sequence_number,
        "start_page": case.start_page,
        "end_page": case.end_page,
        "total_pages": case.total_pages,
        "confidence_status": case.confidence_status,
        "confidence_score": case.confidence_score,
        "warnings": json.loads(case.warnings or "[]"),
        "marker_text": case.marker_text,
        "is_confirmed": case.is_confirmed,
        "split_status": case.split_status,
        "document_id": case.document_id,
        "created_at": case.created_at,
        "updated_at": case.updated_at
    }


@router.post("/{job_id}/recalculate", response_model=List[DetectedCaseResponse])
def recalculate_job_ranges(job_id: str, db: Session = Depends(get_db)):
    """
    Recalculates adjacent page ranges based on updated start pages,
    ensuring zero page loss and covering 1 to total_pages.
    """
    job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    cases = db.query(DetectedCase).filter(DetectedCase.job_id == job_id).order_by(DetectedCase.start_page).all()
    if not cases:
        raise HTTPException(status_code=400, detail="No cases found to recalculate.")

    cases_dicts = [
        {
            "id": c.id,
            "case_reference": c.case_reference,
            "sequence_number": c.sequence_number,
            "start_page": c.start_page,
            "end_page": c.end_page
        }
        for c in cases
    ]

    recalculated = recalculate_case_ranges(cases_dicts, job.total_pages)

    # Persist back
    case_map = {c.id: c for c in cases}
    for r in recalculated:
        c_obj = case_map.get(r["id"])
        if c_obj:
            c_obj.start_page = r["start_page"]
            c_obj.end_page = r["end_page"]
            c_obj.total_pages = r["total_pages"]

    db.commit()

    return get_pdf_job_cases(job_id, db)


@router.post("/{job_id}/confirm")
def confirm_job_boundaries(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Step C confirmation:
    Validates that:
    1. Zero page loss is maintained (pages 1 through total_pages are fully accounted for).
    2. No overlaps or missing gaps exist.
    Marks all cases as confirmed and job status as ready_to_split.
    """
    job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    cases = db.query(DetectedCase).filter(DetectedCase.job_id == job_id).order_by(DetectedCase.start_page).all()
    if not cases:
        raise HTTPException(status_code=400, detail="Cannot confirm job with no cases.")

    cases_dicts = [
        {
            "start_page": c.start_page,
            "end_page": c.end_page,
            "total_pages": c.total_pages
        }
        for c in cases
    ]

    try:
        validate_case_partitioning(cases_dicts, job.total_pages)
    except ValueError as ve:
        raise HTTPException(
            status_code=422,
            detail=f"Boundary validation failed: {str(ve)}. Please correct page ranges before confirming."
        )

    # Mark cases confirmed
    for c in cases:
        c.is_confirmed = True

    job.status = "ready_to_split"
    job.current_stage = "Confirmed by user, ready for document splitting."
    db.commit()

    record_audit_event(
        db,
        event_type="CASE_CONFIRM",
        job_id=job.id,
        request=request,
        details={"cases_confirmed": len(cases), "total_pages": job.total_pages}
    )

    return {
        "success": True,
        "job_id": job.id,
        "status": job.status,
        "message": f"Successfully verified and confirmed {len(cases)} case boundaries spanning {job.total_pages} pages."
    }


@router.post("/{job_id}/split")
def trigger_job_split(
    job_id: str,
    background_tasks: BackgroundTasks,
    request: Request,
    db: Session = Depends(get_db)
):
    """
    Step D: Split confirmed cases into individual PDF documents and generate access links.
    """
    job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    if job.status not in ["ready_to_split", "needs_review", "failed"]:
        raise HTTPException(
            status_code=400,
            detail=f"Job is in state '{job.status}'. Splitting can only be triggered after review/confirmation."
        )

    record_audit_event(
        db,
        event_type="SPLIT_START",
        job_id=job.id,
        request=request
    )

    background_tasks.add_task(process_pdf_split_task, job.id)

    return {
        "success": True,
        "job_id": job.id,
        "status": "splitting",
        "message": "Document splitting process initiated in the background."
    }


@router.get("/{job_id}/page-preview/{page_num}")
def get_page_preview(job_id: str, page_num: int, db: Session = Depends(get_db)):
    """
    Returns text and thumbnail representation of a specific page for the human review modal.
    """
    job = db.query(PDFJob).filter(PDFJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")

    if page_num < 1 or page_num > job.total_pages:
        raise HTTPException(status_code=400, detail=f"Page number {page_num} is out of bounds (1..{job.total_pages}).")

    source_path = storage.get_file_path(job.storage_path)
    doc = pymupdf.open(str(source_path))
    page = doc[page_num - 1]

    text = page.get_text("text")
    blocks = page.get_text("blocks")

    # Render a lightweight thumbnail pixmap (100 DPI)
    pix = page.get_pixmap(dpi=100)
    png_bytes = pix.tobytes("png")
    doc.close()

    import base64
    b64_img = base64.b64encode(png_bytes).decode("utf-8")

    return {
        "page_num": page_num,
        "total_pages": job.total_pages,
        "text_content": text.strip() if isinstance(text, str) else "",
        "blocks_count": len(blocks),
        "thumbnail_base64": f"data:image/png;base64,{b64_img}"
    }
