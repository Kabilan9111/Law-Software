import os
import tempfile
import pytest
from backend.tests.sample_generator import (
    generate_standard_consecutive_pdf,
    generate_body_marker_pdf,
    generate_sequence_gap_pdf,
    generate_duplicate_marker_pdf,
    generate_scanned_page_pdf
)
from backend.app.detector import (
    detect_cases_in_pdf,
    validate_case_partitioning,
    recalculate_case_ranges,
    normalize_ocr_text
)
from backend.app.ocr_engine import register_mock_ocr_text, clear_mock_ocr_registry

def test_text_normalization():
    raw = "HDFC 2y83=02774  —  301 \t\t note"
    norm = normalize_ocr_text(raw)
    assert "-" in norm
    assert "  " not in norm

def test_standard_consecutive_cases():
    """
    Scenario 1, 2, 3, 8, 10:
    Consecutive markers starting at 301, different page counts (3, 3, 2),
    last case continuing to final page, and zero page loss.
    """
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        pdf_path = f.name
    try:
        generate_standard_consecutive_pdf(pdf_path)
        cases, total_pages = detect_cases_in_pdf(pdf_path)

        assert total_pages == 8
        assert len(cases) == 3

        # Case 1: 301 (pages 1-3)
        assert cases[0]["sequence_number"] == 301
        assert cases[0]["start_page"] == 1
        assert cases[0]["end_page"] == 3
        assert cases[0]["total_pages"] == 3
        assert cases[0]["confidence_status"] == "CONFIDENT"

        # Case 2: 302 (pages 4-6)
        assert cases[1]["sequence_number"] == 302
        assert cases[1]["start_page"] == 4
        assert cases[1]["end_page"] == 6
        assert cases[1]["total_pages"] == 3
        assert cases[1]["confidence_status"] == "CONFIDENT"

        # Case 3: 303 (pages 7-8, continuing to final page)
        assert cases[2]["sequence_number"] == 303
        assert cases[2]["start_page"] == 7
        assert cases[2]["end_page"] == 8
        assert cases[2]["total_pages"] == 2
        assert cases[2]["confidence_status"] == "CONFIDENT"

        # Scenario 10: Zero page loss verification
        assert validate_case_partitioning(cases, total_pages) is True
        total_assigned_pages = sum(c["total_pages"] for c in cases)
        assert total_assigned_pages == total_pages
    finally:
        if os.path.exists(pdf_path):
            os.remove(pdf_path)

def test_body_marker_citation_handling():
    """
    Scenario 4: Marker in body text as citation does not falsely trigger case boundary.
    """
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        pdf_path = f.name
    try:
        generate_body_marker_pdf(pdf_path)
        cases, total_pages = detect_cases_in_pdf(pdf_path)

        assert total_pages == 3
        # Should detect only 2 genuine cases (101 and 102), not splitting page 2
        assert len(cases) == 2
        assert cases[0]["sequence_number"] == 101
        assert cases[0]["start_page"] == 1
        assert cases[0]["end_page"] == 2 # page 2 belongs to case 101
        assert cases[1]["sequence_number"] == 102
        assert cases[1]["start_page"] == 3
        assert cases[1]["end_page"] == 3
    finally:
        if os.path.exists(pdf_path):
            os.remove(pdf_path)

def test_sequence_gap_detection():
    """
    Scenario 6: Missing / skipped sequence numbers are detected and flagged.
    """
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        pdf_path = f.name
    try:
        generate_sequence_gap_pdf(pdf_path)
        cases, total_pages = detect_cases_in_pdf(pdf_path)

        assert len(cases) == 2
        assert cases[0]["sequence_number"] == 301
        assert cases[1]["sequence_number"] == 304

        # Case 301 should flag warning about gap to 304
        assert cases[0]["confidence_status"] == "UNCERTAIN_GAP"
        assert any("Sequence gap detected" in w for w in cases[0]["warnings"])
    finally:
        if os.path.exists(pdf_path):
            os.remove(pdf_path)

def test_duplicate_marker_detection():
    """
    Scenario: Duplicate sequence numbers detected on adjacent boundaries.
    """
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        pdf_path = f.name
    try:
        generate_duplicate_marker_pdf(pdf_path)
        cases, total_pages = detect_cases_in_pdf(pdf_path)

        assert len(cases) == 2
        assert cases[0]["confidence_status"] == "DUPLICATE_NUMBER"
        assert any("Duplicate sequence number" in w for w in cases[0]["warnings"])
    finally:
        if os.path.exists(pdf_path):
            os.remove(pdf_path)

def test_scanned_page_with_ocr():
    """
    Scenario 5: Scanned page requiring OCR fallback.
    """
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        pdf_path = f.name
    try:
        # Register mock OCR text for page 2
        register_mock_ocr_text("2", "IN THE TRIBUNAL\nREF: HDFC 2y83=02774 - 602\nScanned document body")
        generate_scanned_page_pdf(pdf_path)
        cases, total_pages = detect_cases_in_pdf(pdf_path)

        assert total_pages == 3
        assert len(cases) == 2
        assert cases[0]["sequence_number"] == 601
        assert cases[1]["sequence_number"] == 602
        assert cases[1]["start_page"] == 2
        assert cases[1]["end_page"] == 3
        # Should note OCR fallback
        assert any("OCR" in w for w in cases[1]["warnings"])
    finally:
        clear_mock_ocr_registry()
        if os.path.exists(pdf_path):
            os.remove(pdf_path)

def test_recalculate_ranges():
    """
    Tests recalculate_case_ranges to ensure bounds are strictly contiguous.
    """
    cases = [
        {"id": "c1", "start_page": 1, "end_page": 2},
        {"id": "c2", "start_page": 5, "end_page": 8}, # user moved start_page from 3 to 5
    ]
    recalculated = recalculate_case_ranges(cases, total_pages=10)
    assert recalculated[0]["start_page"] == 1
    assert recalculated[0]["end_page"] == 4 # auto adjusted
    assert recalculated[0]["total_pages"] == 4
    assert recalculated[1]["start_page"] == 5
    assert recalculated[1]["end_page"] == 10 # final page of PDF
    assert recalculated[1]["total_pages"] == 6
