import re
import json
import logging
from typing import List, Dict, Any, Tuple, Optional
import pymupdf
from app.config import settings
from app.ocr_engine import extract_ocr_from_pixmap

logger = logging.getLogger("lexflow.detector")

# Default regex pattern: Matches an alphanumeric reference identifier followed by a dash and an integer
# Examples: "HDFC 2y83=02774 - 1", "HDFC 2y83=02774 - 301", "STATE/2024/CR-992 - 12"
DEFAULT_MARKER_PATTERN = r'(?:CASE\s*(?:REF|NO|ID)?[:.]?\s*)?([A-Za-z0-9][A-Za-z0-9\s/=_.,#]{1,40}?)\s*[-–—_]\s*(\d{1,6})'

# Body citation triggers that suggest the mention is a citation rather than a case header
CITATION_TRIGGERS = [
    r'refer(?:ence)?(?:\s+to)?',
    r'in\s+re(?:spect\s+of)?',
    r'pursuant\s+to',
    r'see\s+(?:case|matter|item)',
    r'vide\s+(?:order|case)',
    r'against',
    r'connected\s+with',
    r'cross[\s-]ref'
]
CITATION_REGEX = re.compile(r'|'.join(CITATION_TRIGGERS), re.IGNORECASE)

# Date patterns that must never be mistaken for case sequence numbers (e.g. 14.12.2026, 14-12-2026, 2026-12-14)
DATE_LIKE_REGEX = re.compile(
    r'^(?:\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}[./-]\d{1,2}[./-]\d{1,2})$'
)
DATE_PREFIX_REGEX = re.compile(r'^\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b')

# Prefixes that indicate an internal attachment or section rather than a case boundary
NON_CASE_PREFIXES = re.compile(
    r'^(?:annexure|exhibit|schedule|appendix|section|clause|rule|para|order|article|page|p\.)\b',
    re.IGNORECASE
)

class PageTextResult:
    def __init__(self, page_num: int, text: str, blocks: list, is_ocr: bool = False):
        self.page_num = page_num # 1-based
        self.text = text
        self.blocks = blocks # list of (x0, y0, x1, y1, text, block_no, block_type)
        self.is_ocr = is_ocr


class CandidateMarker:
    def __init__(
        self,
        page_num: int,
        raw_match: str,
        case_ref: str,
        sequence_num: int,
        is_header: bool,
        rel_y: float,
        is_ocr: bool,
        is_citation_context: bool = False
    ):
        self.page_num = page_num
        self.raw_match = raw_match.strip()
        self.case_ref = case_ref.strip()
        self.sequence_num = sequence_num
        self.is_header = is_header
        self.rel_y = rel_y
        self.is_ocr = is_ocr
        self.is_citation_context = is_citation_context


def normalize_ocr_text(text: str) -> str:
    """Normalizes typical OCR inconsistencies such as varied dashes, quotes, and whitespace."""
    if not text:
        return ""
    # Standardize dashes
    t = text.replace("—", "-").replace("–", "-").replace("―", "-").replace("_", "-")
    # Standardize spaces
    t = re.sub(r'[ \t]+', ' ', t)
    return t


def extract_page_content(page: pymupdf.Page, page_num: int, ocr_threshold: Optional[int] = None) -> PageTextResult:
    """
    Extracts text and blocks using PyMuPDF. If text is insufficient, renders page
    and runs OCR fallback via Tesseract.
    """
    threshold = ocr_threshold if ocr_threshold is not None else settings.OCR_THRESHOLD_CHARS

    # 1. Try selectable text blocks first
    raw_blocks = page.get_text("blocks")
    blocks = raw_blocks if isinstance(raw_blocks, list) else []
    raw_text = page.get_text("text")
    selectable_text = raw_text.strip() if isinstance(raw_text, str) else ""

    # Check if text is sufficient
    # Filter non-whitespace length
    cleaned_len = len(re.sub(r'\s+', '', selectable_text))
    if cleaned_len >= threshold:
        return PageTextResult(page_num, selectable_text, blocks, is_ocr=False)

    # 2. Text is insufficient -> Trigger OCR fallback
    logger.info(f"Page {page_num} has only {cleaned_len} chars (< {threshold}). Triggering OCR fallback.")
    pix = page.get_pixmap(dpi=settings.OCR_DPI)
    ocr_text = extract_ocr_from_pixmap(pix, page_number=page_num)

    # Synthesize blocks from OCR lines if normal blocks were empty
    ocr_blocks = []
    if ocr_text:
        lines = [l.strip() for l in ocr_text.splitlines() if l.strip()]
        page_height = page.rect.height
        line_height = page_height / max(len(lines), 1)
        for i, line in enumerate(lines):
            # approximate coordinates for OCR blocks
            y0 = i * line_height
            y1 = (i + 1) * line_height
            ocr_blocks.append((0, y0, page.rect.width, y1, line, i, 0))

    return PageTextResult(page_num, ocr_text or selectable_text, ocr_blocks or blocks, is_ocr=True)


def find_markers_on_page(
    page_res: PageTextResult,
    page_height: float,
    pattern: str = DEFAULT_MARKER_PATTERN,
    header_threshold_ratio: float = 0.38
) -> List[CandidateMarker]:
    """
    Finds all candidate case markers on a single page, determining header vs body location.
    """
    regex = re.compile(pattern, re.IGNORECASE)
    candidates = []

    # If we have structured blocks with coordinates
    if page_res.blocks:
        for b in page_res.blocks:
            # block tuple: (x0, y0, x1, y1, text, block_no, block_type)
            if len(b) >= 5 and isinstance(b[4], str):
                b_text = normalize_ocr_text(b[4])
                y0 = b[1]
                rel_y = y0 / max(page_height, 1.0)
                is_header = rel_y <= header_threshold_ratio

                for match in regex.finditer(b_text):
                    ref_id = match.group(1).strip()
                    seq_str = match.group(2).strip()
                    raw_m = match.group(0).strip()

                    if DATE_LIKE_REGEX.match(raw_m) or DATE_PREFIX_REGEX.match(ref_id) or re.fullmatch(r'[\d./\s]+', ref_id):
                        continue

                    try:
                        seq_num = int(seq_str)
                    except ValueError:
                        continue

                    # Check surrounding text for citation indicators or internal attachment prefix
                    start_idx = max(0, match.start() - 60)
                    pre_text = b_text[start_idx:match.start()]
                    is_citation = bool(CITATION_REGEX.search(pre_text)) or bool(NON_CASE_PREFIXES.search(ref_id))

                    candidates.append(CandidateMarker(
                        page_num=page_res.page_num,
                        raw_match=match.group(0),
                        case_ref=ref_id,
                        sequence_num=seq_num,
                        is_header=is_header,
                        rel_y=rel_y,
                        is_ocr=page_res.is_ocr,
                        is_citation_context=is_citation
                    ))
    else:
        # Fallback to plain text search
        norm_text = normalize_ocr_text(page_res.text)
        for match in regex.finditer(norm_text):
            ref_id = match.group(1).strip()
            seq_str = match.group(2).strip()
            raw_m = match.group(0).strip()

            if DATE_LIKE_REGEX.match(raw_m) or DATE_PREFIX_REGEX.match(ref_id) or re.fullmatch(r'[\d./\s]+', ref_id):
                continue

            try:
                seq_num = int(seq_str)
            except ValueError:
                continue

            # Estimate position by line number
            char_pos = match.start()
            rel_y = min(1.0, char_pos / max(len(norm_text), 1))
            is_header = rel_y <= header_threshold_ratio

            pre_text = norm_text[max(0, char_pos - 60):char_pos]
            is_citation = bool(CITATION_REGEX.search(pre_text)) or bool(NON_CASE_PREFIXES.search(ref_id))

            candidates.append(CandidateMarker(
                page_num=page_res.page_num,
                raw_match=match.group(0),
                case_ref=ref_id,
                sequence_num=seq_num,
                is_header=is_header,
                rel_y=rel_y,
                is_ocr=page_res.is_ocr,
                is_citation_context=is_citation
            ))

    return candidates


def detect_cases_in_pdf(
    pdf_path: str,
    custom_pattern: Optional[str] = None,
    progress_callback = None
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Main detection pipeline:
    1. Iterates page by page.
    2. Extracts text (with OCR fallback for scanned pages).
    3. Finds candidate case markers.
    4. Evaluates boundaries, sequence continuity, gaps, and body citations.
    5. Produces non-overlapping case definitions covering 100% of pages (Zero Page Loss).
    """
    doc = pymupdf.open(pdf_path)
    total_pages = len(doc)
    pattern = custom_pattern or DEFAULT_MARKER_PATTERN

    page_candidates: Dict[int, List[CandidateMarker]] = {}
    ocr_pages_detected = []

    # Step 1: Scan each page
    for i in range(total_pages):
        page_num = i + 1
        page = doc[i]
        page_height = page.rect.height

        if progress_callback:
            # 0% to 75% for extraction & detection
            pct = int((page_num / max(total_pages, 1)) * 75)
            progress_callback(pct, f"Scanning page {page_num} of {total_pages}...")

        page_res = extract_page_content(page, page_num)
        if page_res.is_ocr:
            ocr_pages_detected.append(page_num)

        candidates = find_markers_on_page(page_res, page_height, pattern=pattern)
        if candidates:
            page_candidates[page_num] = candidates

    doc.close()

    if progress_callback:
        progress_callback(80, "Analyzing sequence boundaries and calculating case page ranges...")

    # Step 2: Boundary Selection & Disambiguation
    # For each page with candidates, choose the most probable primary case marker
    page_primary_marker: Dict[int, CandidateMarker] = {}

    for p_num, cands in page_candidates.items():
        # Filter out clear citations (e.g. "refer to case...", "connected with...")
        valid_cands = [c for c in cands if not c.is_citation_context]
        if not valid_cands:
            # If all candidates on this page were citations, this page does not start a new case
            continue

        # Prefer non-citation header candidates
        headers = [c for c in valid_cands if c.is_header]
        if headers:
            # If multiple headers, take the one highest on the page
            headers.sort(key=lambda c: c.rel_y)
            page_primary_marker[p_num] = headers[0]
        else:
            # Body candidates: only consider if not explicitly citation context
            valid_cands.sort(key=lambda c: c.rel_y)
            page_primary_marker[p_num] = valid_cands[0]

    # Step 3: Sequence and Boundary Chain Analysis
    sorted_pages = sorted(page_primary_marker.keys())

    # Filter out body markers that merely repeat the preceding case's sequence number
    filtered_boundaries: List[CandidateMarker] = []
    for p in sorted_pages:
        marker = page_primary_marker[p]
        if filtered_boundaries:
            prev_marker = filtered_boundaries[-1]
            # If marker is in body and has the exact same sequence number as previous case,
            # it is just an in-case continuation reference, NOT a new case!
            if not marker.is_header and marker.sequence_num == prev_marker.sequence_num:
                logger.info(f"Page {p} contains body mention of current case {marker.sequence_num}; not splitting.")
                continue
        filtered_boundaries.append(marker)

    # If no markers were found at all, create a single fallback case spanning all pages
    if not filtered_boundaries:
        case_dict = {
            "case_reference": "UNASSIGNED",
            "sequence_number": 1,
            "start_page": 1,
            "end_page": total_pages,
            "total_pages": total_pages,
            "confidence_status": "UNCERTAIN_NO_MARKERS",
            "confidence_score": 0.20,
            "warnings": ["No case markers detected. Entire document grouped as single case for manual review."],
            "marker_text": "",
            "is_confirmed": False
        }
        return [case_dict], total_pages

    detected_boundaries = filtered_boundaries

    # Step 4: Validate Sequence & Build Output Case Records
    cases: List[Dict[str, Any]] = []
    num_boundaries = len(detected_boundaries)

    for idx, curr in enumerate(detected_boundaries):
        next_boundary = detected_boundaries[idx + 1] if idx + 1 < num_boundaries else None
        
        # Determine start page
        if idx == 0 and curr.page_num > 1:
            # First detected marker started after page 1 -> include leading pages
            start_p = 1
            has_leading_pages = True
        else:
            start_p = curr.page_num
            has_leading_pages = False

        # Determine end page: up to the page immediately preceding the next case
        if next_boundary:
            end_p = next_boundary.page_num - 1
        else:
            end_p = total_pages # Last case continues through final page

        case_total_pages = max(1, end_p - start_p + 1)

        # Confidence and warning evaluations
        warnings = []
        confidence_status = "CONFIDENT"
        confidence_score = 1.0

        if has_leading_pages:
            confidence_status = "UNCERTAIN_GAP"
            confidence_score = 0.70
            warnings.append(f"Pages 1 to {curr.page_num - 1} precede first marker. Included in this case; verify start page.")

        if curr.is_citation_context:
            confidence_status = "BODY_MATCH"
            confidence_score = min(confidence_score, 0.60)
            warnings.append("Marker appears within a citation or reference context rather than a standard header.")
        elif not curr.is_header:
            confidence_status = "BODY_MATCH"
            confidence_score = min(confidence_score, 0.75)
            warnings.append("Marker found in body section rather than top header.")

        if curr.is_ocr:
            confidence_score = min(confidence_score, 0.85)
            warnings.append("Text extracted via OCR fallback (scanned image page).")

        # Check sequence continuity with next boundary
        if next_boundary:
            delta = next_boundary.sequence_num - curr.sequence_num
            if delta == 0:
                confidence_status = "DUPLICATE_NUMBER"
                confidence_score = min(confidence_score, 0.50)
                warnings.append(f"Duplicate sequence number {curr.sequence_num} detected on next boundary (page {next_boundary.page_num}).")
            elif delta < 0:
                confidence_status = "UNCERTAIN_GAP"
                confidence_score = min(confidence_score, 0.50)
                warnings.append(f"Sequence decreased from {curr.sequence_num} to {next_boundary.sequence_num} on page {next_boundary.page_num}.")
            elif delta > 1:
                confidence_status = "UNCERTAIN_GAP"
                confidence_score = min(confidence_score, 0.70)
                missing_count = delta - 1
                warnings.append(f"Sequence gap detected: jumped from {curr.sequence_num} to {next_boundary.sequence_num} (missing {missing_count} sequence number(s)).")

        cases.append({
            "case_reference": curr.case_ref,
            "sequence_number": curr.sequence_num,
            "start_page": start_p,
            "end_page": end_p,
            "total_pages": case_total_pages,
            "confidence_status": confidence_status,
            "confidence_score": round(confidence_score, 2),
            "warnings": warnings,
            "marker_text": curr.raw_match,
            "is_confirmed": (confidence_status == "CONFIDENT" and not warnings)
        })

    # Step 5: Final Zero-Page-Loss Verification
    validate_case_partitioning(cases, total_pages)

    if progress_callback:
        progress_callback(100, "Scan and boundary detection complete. Ready for review.")

    return cases, total_pages


def validate_case_partitioning(cases: List[Dict[str, Any]], total_pages: int) -> bool:
    """
    Strictly verifies that:
    1. Every page from 1 to total_pages is assigned to exactly one case.
    2. No overlaps exist.
    3. No gaps exist.
    """
    if not cases:
        raise ValueError("No cases provided for partitioning validation.")

    # Sort cases by start_page
    sorted_cases = sorted(cases, key=lambda c: c["start_page"])
    current_expected = 1

    for idx, c in enumerate(sorted_cases):
        if c["start_page"] != current_expected:
            raise ValueError(f"Partitioning gap/overlap error at case {idx+1}: expected start page {current_expected}, got {c['start_page']}.")
        if c["end_page"] < c["start_page"]:
            raise ValueError(f"Invalid range in case {idx+1}: start_page {c['start_page']} > end_page {c['end_page']}.")
        current_expected = c["end_page"] + 1

    if current_expected - 1 != total_pages:
        raise ValueError(f"Partitioning incomplete: covered up to page {current_expected - 1}, but PDF has {total_pages} pages.")

    return True


def recalculate_case_ranges(cases_list: List[Dict[str, Any]], total_pages: int) -> List[Dict[str, Any]]:
    """
    Re-orders cases by start_page, recomputes end_page and total_pages,
    and sets the final case to reach the last page of the PDF.
    """
    if not cases_list:
        return []

    # Sort by start_page
    sorted_cases = sorted(cases_list, key=lambda c: int(c["start_page"]))

    # Ensure first case starts at page 1
    if sorted_cases[0]["start_page"] != 1:
        sorted_cases[0]["start_page"] = 1

    num_cases = len(sorted_cases)
    for i in range(num_cases):
        curr = sorted_cases[i]
        curr_start = int(curr["start_page"])

        if i + 1 < num_cases:
            next_start = int(sorted_cases[i + 1]["start_page"])
            if next_start <= curr_start:
                # Disambiguate overlap by pushing next start
                next_start = curr_start + 1
                sorted_cases[i + 1]["start_page"] = next_start
            curr["end_page"] = next_start - 1
        else:
            curr["end_page"] = total_pages

        curr["total_pages"] = max(1, curr["end_page"] - curr["start_page"] + 1)

    return sorted_cases
