import hashlib
import re
import logging
from pathlib import Path
from typing import Dict, Any, List, Tuple
import pymupdf
from backend.app.storage import storage

logger = logging.getLogger("lexflow.splitter")

def sanitize_filename(name: str) -> str:
    """Removes or replaces illegal characters in filenames."""
    # Replace slashes, colons, equals, asterisks, question marks with underscores
    clean = re.sub(r'[/\\:*?"<>|=#\s]+', '_', name)
    clean = re.sub(r'_+', '_', clean).strip('_')
    return clean or "case"

def generate_case_filename(case_ref: str, sequence_num: int, start_page: int, end_page: int) -> str:
    """Generates a clean, descriptive, safe PDF filename."""
    safe_ref = sanitize_filename(case_ref)
    return f"{safe_ref}_Case_{sequence_num}_p{start_page}-{end_page}.pdf"

def split_pdf_for_case(
    source_pdf_path: str,
    job_id: str,
    case_id: str,
    case_ref: str,
    sequence_num: int,
    start_page: int,
    end_page: int
) -> Dict[str, Any]:
    """
    Extracts pages [start_page, end_page] (1-indexed, inclusive) from source PDF
    into an isolated standalone PDF using PyMuPDF.
    Saves to private storage and computes SHA-256 hash.
    """
    filename = generate_case_filename(case_ref, sequence_num, start_page, end_page)
    # Relative storage path: split_cases/{job_id}/{filename}
    storage_rel_path = f"split_cases/{job_id}/{filename}"

    # Load source document
    src_doc = pymupdf.open(source_pdf_path)
    total_src_pages = len(src_doc)

    # Validate bounds
    if start_page < 1 or end_page > total_src_pages or start_page > end_page:
        src_doc.close()
        raise ValueError(
            f"Invalid page bounds: start {start_page}, end {end_page} for source with {total_src_pages} pages."
        )

    # Create new clean PDF
    dest_doc = pymupdf.open()
    # PyMuPDF insert_pdf uses 0-based page indexing, inclusive
    dest_doc.insert_pdf(src_doc, from_page=start_page - 1, to_page=end_page - 1)

    # Write to memory buffer first to verify integrity and compute hash
    pdf_bytes = dest_doc.tobytes(garbage=4, deflate=True)
    dest_doc.close()
    src_doc.close()

    # Compute SHA-256
    sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    file_size = len(pdf_bytes)
    page_count = end_page - start_page + 1

    # Save to private storage
    saved_key = storage.save_file(pdf_bytes, storage_rel_path)

    return {
        "filename": filename,
        "storage_key": saved_key,
        "file_size": file_size,
        "page_count": page_count,
        "sha256_hash": sha256
    }
