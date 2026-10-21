import os
import tempfile
import pytest
import pymupdf
from backend.tests.sample_generator import generate_standard_consecutive_pdf
from backend.app.splitter import split_pdf_for_case, generate_case_filename, sanitize_filename
from backend.app.storage import storage

def test_sanitize_filename():
    unsafe = 'HDFC/2y83=02774 *?: "quote" <tag> | pipe'
    safe = sanitize_filename(unsafe)
    assert "/" not in safe
    assert "\\" not in safe
    assert ":" not in safe
    assert "*" not in safe
    assert "?" not in safe
    assert '"' not in safe
    assert "<" not in safe
    assert ">" not in safe
    assert "|" not in safe
    assert safe == "HDFC_2y83_02774_quote_tag_pipe"

def test_split_pdf_for_case_isolation():
    """
    Scenario 11: Verification that each generated PDF contains only the pages assigned to that case.
    """
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        src_pdf_path = f.name
    try:
        generate_standard_consecutive_pdf(src_pdf_path)

        # Split Case 301 (pages 1 to 3)
        res1 = split_pdf_for_case(
            source_pdf_path=src_pdf_path,
            job_id="test_job_1",
            case_id="case_1",
            case_ref="HDFC 2y83=02774",
            sequence_num=301,
            start_page=1,
            end_page=3
        )

        assert res1["page_count"] == 3
        assert res1["sha256_hash"] is not None
        assert storage.file_exists(res1["storage_key"])

        # Open generated split PDF and verify exact page count and content
        split_path = storage.get_file_path(res1["storage_key"])
        split_doc = pymupdf.open(str(split_path))
        assert len(split_doc) == 3
        # Page 1 should contain Case 301 marker
        assert "301" in split_doc[0].get_text()
        # Page 3 should contain third page content
        assert "third page" in split_doc[2].get_text()
        split_doc.close()

        # Split Case 303 (pages 7 to 8)
        res3 = split_pdf_for_case(
            source_pdf_path=src_pdf_path,
            job_id="test_job_1",
            case_id="case_3",
            case_ref="HDFC 2y83=02774",
            sequence_num=303,
            start_page=7,
            end_page=8
        )
        assert res3["page_count"] == 2
        split_doc3 = pymupdf.open(str(storage.get_file_path(res3["storage_key"])))
        assert len(split_doc3) == 2
        assert "303" in split_doc3[0].get_text()
        split_doc3.close()

    finally:
        if os.path.exists(src_pdf_path):
            os.remove(src_pdf_path)

def test_split_invalid_bounds_rejected():
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        src_pdf_path = f.name
    try:
        generate_standard_consecutive_pdf(src_pdf_path) # 8 pages

        with pytest.raises(ValueError):
            # start > end
            split_pdf_for_case(src_pdf_path, "job_err", "c_err", "REF", 1, 5, 2)

        with pytest.raises(ValueError):
            # end > total_pages
            split_pdf_for_case(src_pdf_path, "job_err", "c_err", "REF", 1, 1, 20)
    finally:
        if os.path.exists(src_pdf_path):
            os.remove(src_pdf_path)
