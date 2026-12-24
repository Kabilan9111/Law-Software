import os
import re
import json
import uuid
import base64
import logging
from collections import OrderedDict
from pathlib import Path
from typing import Optional, Dict, Any, Tuple, List, Set
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from sqlalchemy import func, desc
import pymupdf

from app.config import settings
from app.models import Document, AccessToken, PDFJob, DetectedCase, utc_now
from app.storage import storage
from app.security import create_document_token, build_document_urls
from app.splitter import split_pdf_for_case
from app.detector import detect_cases_in_pdf

logger = logging.getLogger("lexflow.messaging.case_delivery")

# In-memory page text cache to ensure fast matching across bulk recipient batches
# Maps (file_path_str, mtime) -> List[str] of page texts
_PDF_PAGE_TEXT_CACHE: Dict[Tuple[str, float], List[str]] = {}

# Bounded LRU cache for split Document page texts (max 300 documents)
_DOC_TEXT_CACHE: "OrderedDict[Tuple[str, str], List[str]]" = OrderedDict()
_DOC_TEXT_CACHE_MAX = 300

_CLIENT_EXCLUDE_TERMS = re.compile(
    r'\b(?:bank|hdfc|icici|sbi|axis|kotak|limited|ltd|pvt|associates|advocate|advocates|chambers|lexflow|arbitrator|tribunal|sir|madam|valued\s+client|notice|dated|subject|reference)\b',
    re.IGNORECASE,
)

_CLIENT_EXTRACT_PATTERNS = [
    re.compile(
        r'\b(?:Borrower|Co-Borrower|Respondent|Noticee|Debtor|Guarantor|Defendant|Customer|Client)\s*(?:Name)?\s*[:\-–]\s*(?:Mr\.?|Mrs\.?|Ms\.?|Dr\.?|Sri\.?|Smt\.?|M/s\.?)?\s*([A-Z][A-Za-z.\s]{2,60})',
        re.IGNORECASE,
    ),
    re.compile(
        r'\bTo\s*,?\s*\n+\s*(?:Mr\.?|Mrs\.?|Ms\.?|Dr\.?|Sri\.?|Smt\.?)?\s*([A-Z][A-Za-z.\s]{2,60})',
        re.IGNORECASE,
    ),
    re.compile(
        r'\bDear\s+(?:Mr\.?|Mrs\.?|Ms\.?|Dr\.?|Sri\.?|Smt\.?)?\s*([A-Z][A-Za-z.\s]{2,60}?)(?:,|\n|$)',
        re.IGNORECASE,
    ),
]


def extract_client_name_from_pages(texts: List[str]) -> Optional[str]:
    """
    Confidently extracts the recipient/client name from a split case's page texts.
    Returns None if no clear match is found or if the candidate looks like a bank/firm/advocate name.
    """
    if not texts:
        return None
    joined = "\n".join(t for t in texts if t)
    for pat in _CLIENT_EXTRACT_PATTERNS:
        for m in pat.finditer(joined):
            raw = m.group(1).splitlines()[0].strip(" ,.;:-–—\t\r\n")
            raw = re.sub(r'\s+', ' ', raw).strip()
            if len(raw) < 3 or len(raw) > 60:
                continue
            if re.search(r'\d', raw):
                continue
            if _CLIENT_EXCLUDE_TERMS.search(raw):
                continue
            return raw
    return None


def _get_split_document_texts(doc: Document) -> List[str]:
    """Reads and caches a split Document's page texts in a bounded LRU cache (max 300 docs)."""
    key = (doc.id, doc.storage_key or "")
    if key in _DOC_TEXT_CACHE:
        _DOC_TEXT_CACHE.move_to_end(key)
        return _DOC_TEXT_CACHE[key]

    disk_p = resolve_pdf_disk_path(doc.storage_key)
    if not disk_p:
        return []
    texts = get_pdf_page_texts(disk_p)
    _DOC_TEXT_CACHE[key] = texts
    if len(_DOC_TEXT_CACHE) > _DOC_TEXT_CACHE_MAX:
        _DOC_TEXT_CACHE.popitem(last=False)
    return texts


def to_comparable_utc(dt: Optional[datetime]) -> datetime:
    """Normalizes any datetime (naive, aware, or None) to a comparable UTC-aware datetime."""
    if dt is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def check_pdf_file_exists(storage_key_or_path: str) -> bool:
    """Verifies whether a PDF exists, handling both relative storage keys and direct filesystem paths."""
    if not storage_key_or_path:
        return False
    try:
        p = Path(storage_key_or_path)
        if p.exists() and p.is_file():
            return True
    except Exception:
        pass
    try:
        return storage.file_exists(storage_key_or_path)
    except Exception:
        return False


def read_pdf_file_bytes(storage_key_or_path: str) -> bytes:
    """Reads PDF raw bytes, handling both relative storage keys and direct filesystem paths."""
    try:
        p = Path(storage_key_or_path)
        if p.exists() and p.is_file():
            with open(p, "rb") as f:
                return f.read()
    except Exception:
        pass
    return storage.get_file_bytes(storage_key_or_path)


def resolve_pdf_disk_path(storage_key_or_path: str) -> Optional[Path]:
    """Resolves a concrete Path object for a PDF on disk."""
    if not storage_key_or_path:
        return None
    try:
        p = Path(storage_key_or_path)
        if p.exists() and p.is_file():
            return p
    except Exception:
        pass
    try:
        p = storage.get_file_path(storage_key_or_path)
        if p.exists() and p.is_file():
            return p
    except Exception:
        pass
    return None


def get_pdf_page_texts(pdf_path: Path) -> List[str]:
    """Extracts and caches selectable text for each page in a PDF."""
    try:
        mtime = pdf_path.stat().st_mtime
    except Exception:
        mtime = 0.0

    cache_key = (str(pdf_path), mtime)
    if cache_key in _PDF_PAGE_TEXT_CACHE:
        return _PDF_PAGE_TEXT_CACHE[cache_key]

    texts = []
    try:
        with pymupdf.open(str(pdf_path)) as doc:
            for page in doc:
                texts.append(page.get_text("text") or "")
        _PDF_PAGE_TEXT_CACHE[cache_key] = texts
    except Exception as ex:
        logger.warning(f"Could not extract text from {pdf_path}: {ex}")
        return []

    return texts


def build_client_name_regex(client_name: str) -> Optional[re.Pattern]:
    """
    Builds a precision regular expression for matching a client's name inside legal documents,
    accounting for variations in spacing, punctuation, initials, and capitalization.
    Example: 'LATHA S' matches 'LATHA S', 'LATHA  S', 'Latha S.', 'S. Latha', 'Latha-S'.
    """
    if not client_name or not client_name.strip():
        return None

    clean = client_name.strip()

    # Strip standard legal salutations / prefixes
    prefixes = [
        "mr.", "mrs.", "ms.", "dr.", "adv.", "prof.", "shri", "smt.", "smt", "kumari",
        "mr", "mrs", "ms", "dr", "adv", "prof"
    ]
    lower_c = clean.lower()
    for p in prefixes:
        if lower_c.startswith(p + " "):
            clean = clean[len(p) + 1:].strip()
            break
        elif lower_c.startswith(p + "."):
            clean = clean[len(p) + 1:].strip()
            break

    tokens = re.findall(r'[A-Za-z0-9]+', clean)
    if not tokens:
        return None

    if len(tokens) == 1:
        if len(tokens[0]) < 2:
            return None
        return re.compile(r'\b' + re.escape(tokens[0]) + r'\b', re.IGNORECASE)

    parts = [re.escape(t) for t in tokens]
    forward = r'\b' + r'[\s._\-–—]+'.join(parts) + r'\b'

    # If one of the tokens is a single-letter initial (e.g. 'Latha S' vs 'S. Latha'), support both
    if len(tokens) == 2 and (len(tokens[0]) == 1 or len(tokens[1]) == 1):
        reversed_parts = [re.escape(tokens[1]), re.escape(tokens[0])]
        backward = r'\b' + r'[\s._\-–—]+'.join(reversed_parts) + r'\b'
        combined = f'(?:{forward}|{backward})'
        return re.compile(combined, re.IGNORECASE)

    return re.compile(forward, re.IGNORECASE)


def search_and_extract_from_combined_pdf(
    db: Session,
    job: PDFJob,
    client_name: str,
    name_regex: re.Pattern
) -> Optional[Document]:
    """
    Searches inside a combined PDF job for the client's name, identifies the exact case boundaries,
    and extracts or returns the individual case PDF.
    
    Strict Rules:
    1. Never returns the entire combined PDF.
    2. Flags and rejects ambiguous matches where the client matches multiple different cases.
    3. Extracts only the client's exact page range and associates the PDF with the client in the vault.
    4. Preserves source-document reference (job_id) and timestamps.
    """
    pdf_path = resolve_pdf_disk_path(job.storage_path)
    if not pdf_path:
        return None

    page_texts = get_pdf_page_texts(pdf_path)
    if not page_texts:
        return None

    total_pages = len(page_texts)

    # 1. Identify which pages (1-indexed) contain the client's name
    matching_pages = []
    for idx, text in enumerate(page_texts):
        if name_regex.search(text):
            matching_pages.append(idx + 1)

    if not matching_pages:
        return None

    # 2. Retrieve or compute case boundaries for this combined PDF
    cases = db.query(DetectedCase).filter(DetectedCase.job_id == job.id).order_by(DetectedCase.start_page).all()
    if not cases:
        try:
            detected_raw, detected_total = detect_cases_in_pdf(str(pdf_path))
            for c in detected_raw:
                dc = DetectedCase(
                    job_id=job.id,
                    case_reference=c["case_reference"],
                    sequence_number=c["sequence_number"],
                    start_page=c["start_page"],
                    end_page=c["end_page"],
                    total_pages=c["total_pages"],
                    confidence_status=c.get("confidence_status", "CONFIDENT"),
                    confidence_score=c.get("confidence_score", 1.0),
                    warnings=json.dumps(c.get("warnings", [])),
                    marker_text=c.get("marker_text", "")
                )
                db.add(dc)
            db.commit()
            cases = db.query(DetectedCase).filter(DetectedCase.job_id == job.id).order_by(DetectedCase.start_page).all()
        except Exception as det_err:
            logger.warning(f"Error detecting cases in {pdf_path}: {det_err}")
            return None

    if not cases:
        return None

    # 3. Correlate matching pages with detected case boundaries
    matched_cases_set = set()
    for p in matching_pages:
        for c in cases:
            if c.start_page <= p <= c.end_page:
                matched_cases_set.add(c)
                break

    if len(matched_cases_set) == 0:
        logger.info(f"Client '{client_name}' matched pages {matching_pages} in {job.filename}, but no clear case boundaries found.")
        return None

    if len(matched_cases_set) > 1:
        # Ambiguous match: Client's name appears in multiple separate cases
        matched_seqs = [c.sequence_number for c in matched_cases_set]
        logger.warning(
            f"Ambiguous match: Client '{client_name}' matched multiple distinct cases ({matched_seqs}) in combined PDF '{job.filename}'. Skipping automatic guess."
        )
        return None

    # Exactly one case identified
    target_case = list(matched_cases_set)[0]

    # Boundary check: Ensure we never extract the entire combined multi-case file accidentally
    if total_pages > 5 and target_case.start_page == 1 and target_case.end_page == total_pages and target_case.confidence_status == "UNCERTAIN_NO_MARKERS":
        logger.warning(f"Case boundaries for '{job.filename}' cannot be identified reliably. Refusing to send full combined PDF.")
        return None

    # 4. Check if an extracted Document already exists in Document Vault for this case
    existing_doc = db.query(Document).filter(
        Document.job_id == job.id,
        Document.start_page == target_case.start_page,
        Document.end_page == target_case.end_page
    ).first()

    if existing_doc and check_pdf_file_exists(existing_doc.storage_key):
        # Update case_reference to explicitly link client if needed
        if existing_doc.case_reference.lower() != client_name.lower():
            existing_doc.case_reference = client_name
            db.commit()
        get_or_create_secure_document_link(db, existing_doc)
        return existing_doc

    # 5. Extract the individual case PDF
    try:
        case_id = target_case.id if hasattr(target_case, "id") and target_case.id else str(uuid.uuid4())
        split_result = split_pdf_for_case(
            source_pdf_path=str(pdf_path),
            job_id=job.id,
            case_id=case_id,
            case_ref=client_name,
            sequence_num=target_case.sequence_number,
            start_page=target_case.start_page,
            end_page=target_case.end_page
        )

        doc_record = Document(
            job_id=job.id,
            case_id=case_id,
            case_reference=client_name,
            sequence_number=target_case.sequence_number,
            start_page=target_case.start_page,
            end_page=target_case.end_page,
            page_count=split_result["page_count"],
            filename=split_result["filename"],
            storage_key=split_result["storage_key"],
            file_size=split_result["file_size"],
            sha256_hash=split_result["sha256_hash"],
            created_at=job.created_at or utc_now()
        )
        db.add(doc_record)
        db.commit()
        db.refresh(doc_record)

        # Generate secure access token for document
        get_or_create_secure_document_link(db, doc_record)
        return doc_record
    except Exception as split_err:
        logger.error(f"Failed to split case for client '{client_name}' from {job.filename}: {split_err}")
        return None


def find_latest_case_document_for_client(
    db: Session,
    client_name: Optional[str] = None,
    client_reference: Optional[str] = None
) -> Optional[Document]:
    """
    Identifies the most recently uploaded or separated individual case PDF associated with a specific client.
    
    Capabilities:
    1. Matches existing standalone case documents in Document Vault by client name or reference.
    2. Searches actual PDF text inside combined/multi-case PDFs (e.g. ARB files) in Document Vault.
    3. Determines exact case boundaries, extracts the client's case into an individual PDF, and associates it with the client.
    4. Deterministically selects the latest case according to upload/separation timestamps.
    5. Never returns another client's case or the entire combined multi-case PDF.
    """
    if not (client_name and client_name.strip()) and not (client_reference and client_reference.strip()):
        return None

    clean_name = client_name.strip() if client_name else ""
    name_regex = build_client_name_regex(clean_name) if clean_name else None

    # Candidate keys for direct matching
    candidate_keys = set()
    if clean_name:
        candidate_keys.add(clean_name.lower())
        for prefix in ["mr.", "mrs.", "ms.", "dr.", "adv.", "prof.", "mr", "mrs", "ms", "dr", "adv", "prof"]:
            if clean_name.lower().startswith(prefix + " "):
                candidate_keys.add(clean_name.lower()[len(prefix) + 1:].strip())

    if client_reference and client_reference.strip():
        ref_clean = client_reference.strip().lower()
        candidate_keys.add(ref_clean)
        num_match = re.search(r"#?(\d+)", ref_clean)
        if num_match:
            candidate_keys.add(num_match.group(1))

    candidate_documents: List[Document] = []

    # --------------------------------------------------------------------------
    # Step A: Check Existing Individual Split Documents in Document Vault
    # --------------------------------------------------------------------------
    split_filter = (Document.document_type == None) | (Document.document_type != "original")

    def _matches_recipient_safety(doc_obj: Document) -> bool:
        if not name_regex:
            return True
        if name_regex.search(doc_obj.case_reference or "") or name_regex.search(doc_obj.filename or ""):
            return True
        return any(name_regex.search(t) for t in _get_split_document_texts(doc_obj))

    if candidate_keys:
        direct_matches = db.query(Document).filter(
            split_filter,
            func.lower(func.trim(Document.case_reference)).in_(candidate_keys)
        ).all()

        for d in direct_matches:
            if check_pdf_file_exists(d.storage_key) and _matches_recipient_safety(d):
                candidate_documents.append(d)

    # Also search by name pattern / cached split-document page text if not found by exact key
    if not candidate_documents and name_regex:
        tokens = [t for t in re.findall(r'[A-Za-z0-9]+', clean_name) if len(t) >= 3]
        if tokens:
            from sqlalchemy import or_
            token_filters = [or_(Document.case_reference.ilike(f"%{tok}%"), Document.filename.ilike(f"%{tok}%")) for tok in tokens]
            vault_docs = db.query(Document).filter(split_filter, Document.page_count <= 25, or_(*token_filters)).limit(25).all()
        else:
            vault_docs = []

        for vd in vault_docs:
            if name_regex.search(vd.case_reference) or name_regex.search(vd.filename):
                if check_pdf_file_exists(vd.storage_key):
                    candidate_documents.append(vd)
                    continue
            if any(name_regex.search(t) for t in _get_split_document_texts(vd)):
                candidate_documents.append(vd)

        # Fallback: scan split documents' own cached page text (each split PDF read at most once)
        if not candidate_documents:
            recent_splits = (
                db.query(Document)
                .filter(split_filter, Document.page_count <= 25)
                .order_by(Document.created_at.desc())
                .limit(200)
                .all()
            )
            for vd in recent_splits:
                if any(name_regex.search(t) for t in _get_split_document_texts(vd)):
                    candidate_documents.append(vd)

    # --------------------------------------------------------------------------
    # Step B: Search Inside Combined PDFs in Document Vault (PDFJobs) as Last Resort
    # --------------------------------------------------------------------------
    if not candidate_documents and name_regex:
        jobs_with_splits = set(
            row[0] for row in db.query(Document.job_id).filter(split_filter).distinct().all()
        )
        # Query uploaded combined PDF jobs that have not already been split into Documents
        pdf_jobs = db.query(PDFJob).order_by(PDFJob.created_at.desc()).limit(15).all()
        for pj in pdf_jobs:
            if pj.id in jobs_with_splits:
                continue
            extracted_doc = search_and_extract_from_combined_pdf(db, pj, clean_name, name_regex)
            if extracted_doc:
                candidate_documents.append(extracted_doc)
                break

    if not candidate_documents:
        return None

    # --------------------------------------------------------------------------
    # Step C: Deterministic Selection of Latest Document (Requirement 8)
    # --------------------------------------------------------------------------
    # Sort by created_at DESC (newest timestamp), sequence_number DESC, id DESC
    candidate_documents.sort(
        key=lambda doc: (
            to_comparable_utc(doc.created_at),
            doc.sequence_number or 0,
            doc.id or ""
        ),
        reverse=True
    )

    # Return newest valid document
    return candidate_documents[0]


def find_all_case_documents_for_client(
    db: Session,
    client_name: Optional[str] = None,
    client_reference: Optional[str] = None
) -> List[Document]:
    """
    Returns ALL split Documents matching the recipient's name (stored client name or
    the split document's own cached page text), never the original combined PDF,
    sorted in case/page order.
    """
    if not (client_name and client_name.strip()) and not (client_reference and client_reference.strip()):
        return []

    clean_name = client_name.strip() if client_name else ""
    name_regex = build_client_name_regex(clean_name) if clean_name else None

    candidate_keys = set()
    if clean_name:
        candidate_keys.add(clean_name.lower())
        for prefix in ["mr.", "mrs.", "ms.", "dr.", "adv.", "prof.", "mr", "mrs", "ms", "dr", "adv", "prof"]:
            if clean_name.lower().startswith(prefix + " "):
                candidate_keys.add(clean_name.lower()[len(prefix) + 1:].strip())

    if client_reference and client_reference.strip():
        candidate_keys.add(client_reference.strip().lower())

    split_filter = (Document.document_type == None) | (Document.document_type != "original")

    def _matches_recipient_safety(doc_obj: Document) -> bool:
        if not name_regex:
            return True
        if name_regex.search(doc_obj.case_reference or "") or name_regex.search(doc_obj.filename or ""):
            return True
        return any(name_regex.search(t) for t in _get_split_document_texts(doc_obj))

    matched_by_id: Dict[str, Document] = {}

    if candidate_keys:
        direct_matches = db.query(Document).filter(
            split_filter,
            func.lower(func.trim(Document.case_reference)).in_(candidate_keys)
        ).all()
        for d in direct_matches:
            if check_pdf_file_exists(d.storage_key) and _matches_recipient_safety(d):
                matched_by_id[d.id] = d

    if name_regex:
        tokens = [t for t in re.findall(r'[A-Za-z0-9]+', clean_name) if len(t) >= 3]
        if tokens:
            from sqlalchemy import or_
            token_filters = [
                or_(Document.case_reference.ilike(f"%{tok}%"), Document.filename.ilike(f"%{tok}%"))
                for tok in tokens
            ]
            vault_docs = db.query(Document).filter(
                split_filter, Document.page_count <= 25, or_(*token_filters)
            ).limit(100).all()
            for vd in vault_docs:
                if vd.id in matched_by_id:
                    continue
                if (name_regex.search(vd.case_reference) or name_regex.search(vd.filename)) and check_pdf_file_exists(vd.storage_key):
                    matched_by_id[vd.id] = vd
                elif any(name_regex.search(t) for t in _get_split_document_texts(vd)):
                    matched_by_id[vd.id] = vd

        if not matched_by_id:
            recent_splits = (
                db.query(Document)
                .filter(split_filter, Document.page_count <= 25)
                .order_by(Document.created_at.desc())
                .limit(300)
                .all()
            )
            for vd in recent_splits:
                if vd.id not in matched_by_id and any(name_regex.search(t) for t in _get_split_document_texts(vd)):
                    matched_by_id[vd.id] = vd

    docs = list(matched_by_id.values())
    job_latest: Dict[str, datetime] = {}
    for d in docs:
        jid = d.job_id or d.id
        ts = to_comparable_utc(d.created_at)
        if jid not in job_latest or ts > job_latest[jid]:
            job_latest[jid] = ts

    docs.sort(
        key=lambda doc: (
            -job_latest[doc.job_id or doc.id].timestamp(),
            doc.sequence_number or 0,
            doc.start_page or 0,
            doc.id or ""
        )
    )
    return docs


def _doc_matches_row_ref(doc: Document, row_index: Optional[int], client_reference: Optional[str]) -> bool:
    """
    Exact reference matching on the notice's own reference text from page text (or stored case_reference).
    Never uses splitter filename numbering (e.g. Case_76).
    """
    texts = _get_split_document_texts(doc)
    ref_haystacks = list(texts)
    if doc.case_reference:
        ref_haystacks.append(doc.case_reference)

    if client_reference and client_reference.strip():
        ref_pat = re.compile(r'(?<![A-Za-z0-9])' + re.escape(client_reference.strip()) + r'(?![A-Za-z0-9])', re.IGNORECASE)
        if any(ref_pat.search(h) for h in ref_haystacks):
            return True

    if row_index is not None:
        row_pat = re.compile(rf'-0*{row_index}\b')
        if any(row_pat.search(h) for h in ref_haystacks):
            return True

    return False


def allocate_case_documents_for_batch(
    db: Session,
    rows: List[Dict[str, Any]],
    pre_used_doc_ids: Optional[Set[str]] = None
) -> Dict[int, Dict[str, Any]]:
    """
    Two-pass document allocation across the selected rows in a batch:
      Pass 1: For every selected row, assign an unused candidate whose notice reference
              matches that row number (r'-0*{row}\\b') or mapped client_reference.
      Pass 2: For rows still without a document, assign remaining unused candidates
              for that name in case/page order.
    Returns mapping: row_index -> {"doc": Optional[Document], "reason": Optional[str]}.
    """
    used_doc_ids: Set[str] = set(pre_used_doc_ids or ())
    doc_owner_row: Dict[str, int] = {}
    candidates_by_row: Dict[int, List[Document]] = {}
    assigned: Dict[int, Optional[Document]] = {}

    for item in rows:
        r_idx = int(item["row_index"])
        cands = find_all_case_documents_for_client(
            db,
            client_name=item.get("client_name"),
            client_reference=item.get("client_reference"),
        )
        candidates_by_row[r_idx] = cands
        assigned[r_idx] = None

    # Pass 1: exact reference match
    for item in rows:
        r_idx = int(item["row_index"])
        c_ref = item.get("client_reference")
        for doc in candidates_by_row[r_idx]:
            if doc.id in used_doc_ids:
                continue
            if _doc_matches_row_ref(doc, r_idx, c_ref):
                assigned[r_idx] = doc
                used_doc_ids.add(doc.id)
                doc_owner_row[doc.id] = r_idx
                break

    # Pass 2: remaining unused candidates in case/page order
    for item in rows:
        r_idx = int(item["row_index"])
        if assigned[r_idx] is not None:
            continue
        for doc in candidates_by_row[r_idx]:
            if doc.id in used_doc_ids:
                continue
            assigned[r_idx] = doc
            used_doc_ids.add(doc.id)
            doc_owner_row[doc.id] = r_idx
            break

    result: Dict[int, Dict[str, Any]] = {}
    for item in rows:
        r_idx = int(item["row_index"])
        doc = assigned[r_idx]
        if doc is not None:
            result[r_idx] = {"doc": doc, "reason": None}
        elif candidates_by_row[r_idx]:
            owner_row = doc_owner_row.get(candidates_by_row[r_idx][0].id)
            if owner_row is not None:
                reason = f"separate notice document not found – only the row {owner_row} document exists"
            else:
                reason = "no case document found"
            result[r_idx] = {"doc": None, "reason": reason}
        else:
            result[r_idx] = {"doc": None, "reason": "no case document found"}

    return result


def validate_and_prepare_case_attachment(
    doc: Document,
    max_size_mb: Optional[int] = None
) -> Dict[str, Any]:
    """
    Validates physical existence, PDF format, and file size limits.
    Returns attachment metadata with base64 encoded content for Brevo MIME delivery.
    """
    max_mb = max_size_mb if max_size_mb is not None else settings.EMAIL_MAX_ATTACHMENT_SIZE_MB
    max_bytes = max_mb * 1024 * 1024

    # 1. Verify physical existence
    if not check_pdf_file_exists(doc.storage_key):
        raise FileNotFoundError(
            f"Physical PDF file for case document '{doc.filename}' (Key: {doc.storage_key}) is missing from private storage."
        )

    # 2. Read bytes
    try:
        pdf_bytes = read_pdf_file_bytes(doc.storage_key)
    except Exception as ex:
        raise IOError(f"Could not read case document '{doc.filename}': {str(ex)}")

    file_size = len(pdf_bytes)

    # 3. Check file size against provider limit
    if file_size > max_bytes:
        raise ValueError(
            f"Case PDF '{doc.filename}' ({file_size / (1024*1024):.2f} MB) exceeds maximum allowed attachment limit (exceeds email provider limit of {max_mb} MB)."
        )

    # 4. Validate PDF header magic bytes
    if not pdf_bytes.startswith(b"%PDF-"):
        raise ValueError(
            f"Invalid PDF: Case document '{doc.filename}' is corrupted or missing standard %PDF- header."
        )

    # 5. Base64 encode for provider attachment payload
    b64_content = base64.b64encode(pdf_bytes).decode("ascii")

    return {
        "name": doc.filename,
        "content": b64_content,
        "size_bytes": file_size,
        "file_size": file_size
    }


def get_or_create_secure_document_link(
    db: Session,
    doc: Document,
    expiry_hours: Optional[int] = None,
    recipient_id: Optional[str] = None
) -> Dict[str, Any]:
    """
    Retrieves or generates an unguessable, cryptographically secure access link for the document,
    scoped to an individual recipient if recipient_id is provided.
    """
    hours = expiry_hours if expiry_hours is not None else settings.DEFAULT_TOKEN_EXPIRY_HOURS
    now = datetime.now(timezone.utc)
    
    # Check for active non-expired token for this specific recipient (or generic if recipient_id is None)
    query = db.query(AccessToken).filter(
        AccessToken.document_id == doc.id,
        AccessToken.is_active == True
    )
    if recipient_id:
        query = query.filter(AccessToken.recipient_id == recipient_id)
    else:
        query = query.filter(AccessToken.recipient_id.is_(None))

    active_tok = query.order_by(AccessToken.created_at.desc()).first()

    exp = to_comparable_utc(active_tok.expires_at) if active_tok and active_tok.expires_at else None
    if not active_tok or (exp and exp <= now):
        active_tok = create_document_token(db, doc.id, expiry_hours=hours, recipient_id=recipient_id)

    urls = build_document_urls(active_tok.token)
    return {
        "token": active_tok.token,
        "view_url": urls["view_url"],
        "download_url": urls["download_url"],
        "expires_at": active_tok.expires_at
    }


def inject_case_document_link(
    html_body: str,
    plain_body: str,
    doc_filename: str,
    view_url: str
) -> Tuple[str, str]:
    """
    Appends or replaces clear secure document links in both HTML and plain text bodies.
    """
    if "{{document_link}}" in html_body or "{{case_link}}" in html_body:
        rendered_html = html_body.replace("{{document_link}}", view_url).replace("{{case_link}}", view_url)
    else:
        doc_html_block = (
            f"<div style='margin-top: 24px; padding: 14px 16px; background-color: #F8FAFC; border: 1px solid #E2E8F0; border-left: 4px solid #1E3A8A; border-radius: 6px; font-family: -apple-system, BlinkMacSystemFont, \"Segoe UI\", Roboto, sans-serif;'>"
            f"<div style='font-weight: 600; color: #0F172A; margin-bottom: 4px; font-size: 13px;'>Confidential Case Document Delivery</div>"
            f"<div style='font-size: 13px; color: #334155; margin-bottom: 10px;'>Your matter PDF is attached to this email and also available via secure link:</div>"
            f"<div>"
            f"<a href='{view_url}' target='_blank' style='display: inline-block; padding: 8px 14px; background-color: #1E3A8A; color: #FFFFFF; font-size: 13px; font-weight: 500; text-decoration: none; border-radius: 4px;'>"
            f"View &amp; Download Case PDF &rarr;"
            f"</a>"
            f"</div>"
            f"<div style='font-size: 11px; color: #64748B; margin-top: 8px;'>Document: {doc_filename} &bull; Protected under legal privilege. Link access is monitored and encrypted.</div>"
            f"</div>"
        )
        rendered_html = html_body + doc_html_block

    if "{{document_link}}" in plain_body or "{{case_link}}" in plain_body:
        rendered_plain = plain_body.replace("{{document_link}}", view_url).replace("{{case_link}}", view_url)
    else:
        doc_plain_block = (
            f"\n\n------------------------------------------------------------\n"
            f"CONFIDENTIAL CASE DOCUMENT DELIVERY\n"
            f"Document: {doc_filename}\n"
            f"View & Download Secure PDF: {view_url}\n"
            f"(Your case document is also attached to this email as a PDF file)\n"
            f"------------------------------------------------------------"
        )
        rendered_plain = plain_body + doc_plain_block

    return rendered_html, rendered_plain
