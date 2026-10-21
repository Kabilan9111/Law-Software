import os
import tempfile
import pytest
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.database import init_db
from backend.tests.sample_generator import (
    generate_standard_consecutive_pdf,
    generate_encrypted_pdf
)
from backend.app.routes.pdf_jobs import process_pdf_scan_task, process_pdf_split_task

client = TestClient(app)

@pytest.fixture(scope="module", autouse=True)
def initialize_database():
    init_db()

def test_reject_invalid_corrupt_pdf():
    """
    Scenario 9: Corrupt / non-PDF files are rejected with clear error.
    """
    corrupt_bytes = b"This is not a real PDF document content."
    response = client.post(
        "/api/pdf-jobs",
        files={"file": ("corrupt.pdf", corrupt_bytes, "application/pdf")}
    )
    assert response.status_code == 400
    assert "not a valid or readable PDF" in response.json()["detail"]

def test_reject_encrypted_pdf():
    """
    Scenario 9: Encrypted/password-protected PDFs are rejected with clear error.
    """
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        enc_path = f.name
    try:
        generate_encrypted_pdf(enc_path)
        with open(enc_path, "rb") as f:
            enc_bytes = f.read()

        response = client.post(
            "/api/pdf-jobs",
            files={"file": ("encrypted.pdf", enc_bytes, "application/pdf")}
        )
        assert response.status_code == 400
        assert "password-protected" in response.json()["detail"]
    finally:
        if os.path.exists(enc_path):
            os.remove(enc_path)

def test_full_api_workflow_end_to_end():
    """
    Full end-to-end integration workflow:
    1. Upload PDF -> 2. Scan & Detect -> 3. Review & Edit -> 4. Confirm -> 5. Split -> 6. Access via /d/{token} -> 7. Revoke -> 8. Bundle ZIP
    """
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        sample_path = f.name
    try:
        generate_standard_consecutive_pdf(sample_path)
        with open(sample_path, "rb") as f:
            pdf_bytes = f.read()

        # Step 1: Upload PDF
        upload_resp = client.post(
            "/api/pdf-jobs",
            files={"file": ("Legal_Bundle_Batch1.pdf", pdf_bytes, "application/pdf")}
        )
        assert upload_resp.status_code == 200
        job_data = upload_resp.json()
        job_id = job_data["id"]
        assert job_data["status"] == "uploaded"
        assert job_data["total_pages"] == 8

        # Run scan task synchronously for test predictability
        process_pdf_scan_task(job_id)

        # Step 2: Retrieve Job Status & Cases
        job_get = client.get(f"/api/pdf-jobs/{job_id}")
        assert job_get.status_code == 200
        job_detail = job_get.json()
        assert job_detail["status"] in ["ready_to_split", "needs_review"]
        assert len(job_detail["cases"]) == 3

        cases = job_detail["cases"]
        case_301 = cases[0]
        case_302 = cases[1]
        case_303 = cases[2]

        assert case_301["sequence_number"] == 301
        assert case_301["start_page"] == 1
        assert case_301["end_page"] == 3

        # Step 3: Test Review & Edit
        # Edit Case 302 reference or pages
        patch_resp = client.patch(
            f"/api/pdf-jobs/{job_id}/cases/{case_302['id']}",
            json={"case_reference": "HDFC-EDITED-REF"}
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["case_reference"] == "HDFC-EDITED-REF"
        assert patch_resp.json()["confidence_status"] == "MANUALLY_EDITED"

        # Test Page Preview endpoint for review
        preview_resp = client.get(f"/api/pdf-jobs/{job_id}/page-preview/1")
        assert preview_resp.status_code == 200
        preview_data = preview_resp.json()
        assert preview_data["page_num"] == 1
        assert "301" in preview_data["text_content"]
        assert preview_data["thumbnail_base64"].startswith("data:image/png;base64,")

        # Step 4: Confirm Job Boundaries (Zero-Page-Loss check)
        confirm_resp = client.post(f"/api/pdf-jobs/{job_id}/confirm")
        assert confirm_resp.status_code == 200
        assert confirm_resp.json()["success"] is True

        # Step 5: Split Confirmed Cases
        split_trigger = client.post(f"/api/pdf-jobs/{job_id}/split")
        assert split_trigger.status_code == 200

        # Execute split task synchronously
        process_pdf_split_task(job_id)

        # Check job completion
        completed_job = client.get(f"/api/pdf-jobs/{job_id}").json()
        assert completed_job["status"] == "completed"

        # Step 6: Verify Generated Documents and Secure Tokens
        docs_resp = client.get(f"/api/documents?job_id={job_id}")
        assert docs_resp.status_code == 200
        docs_list = docs_resp.json()
        assert len(docs_list) == 3

        first_doc = docs_list[0]
        assert first_doc["active_token"] is not None
        token_str = first_doc["active_token"]["token"]
        assert len(token_str) > 30

        # Step 7: Access Document via /d/{token}
        # A. Raw stream
        raw_access = client.get(f"/d/{token_str}?raw=1")
        assert raw_access.status_code == 200
        assert raw_access.headers["content-type"] == "application/pdf"
        assert raw_access.content.startswith(b"%PDF-")

        # B. Download attachment
        dl_access = client.get(f"/d/{token_str}?download=1")
        assert dl_access.status_code == 200
        assert "attachment" in dl_access.headers["content-disposition"]

        # C. Interactive HTML viewer
        html_access = client.get(f"/d/{token_str}", headers={"accept": "text/html"})
        assert html_access.status_code == 200
        assert "CONFIDENTIAL CASE FILE" in html_access.text

        # Step 8: Revoke Token
        revoke_resp = client.post(
            f"/api/documents/{first_doc['id']}/revoke-link",
            json={"reason": "Testing revocation"}
        )
        assert revoke_resp.status_code == 200
        assert revoke_resp.json()["success"] is True

        # Verify access is now rejected with 403
        revoked_access = client.get(f"/d/{token_str}?raw=1")
        assert revoked_access.status_code == 403

        # Step 9: Download ZIP bundle
        zip_resp = client.get(f"/api/documents/bundle/zip?job_id={job_id}")
        assert zip_resp.status_code == 200
        assert zip_resp.headers["content-type"] == "application/zip"
        assert len(zip_resp.content) > 100

        # Step 10: Verify Audit Logs
        audit_resp = client.get("/api/documents/security/audit-logs")
        assert audit_resp.status_code == 200
        logs = audit_resp.json()
        assert len(logs) > 0
        event_types = [l["event_type"] for l in logs]
        assert "UPLOAD" in event_types
        assert "SPLIT_COMPLETE" in event_types
        assert "LINK_REVOKED" in event_types

    finally:
        if os.path.exists(sample_path):
            os.remove(sample_path)
