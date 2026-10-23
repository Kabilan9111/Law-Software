import os
import io
import csv
import json
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient
import openpyxl

from backend.app.main import app
from backend.app.config import settings
from backend.app.database import SessionLocal, init_db
from backend.app.models import MessagingJob, MessagingRecipient, MessageTemplate
from backend.app.messaging.spreadsheet import (
    validate_email_address,
    normalize_phone_number,
    sanitize_formula_injection,
    auto_guess_column_mapping,
    read_spreadsheet_headers_and_sample,
    extract_and_validate_all_rows
)
from backend.app.messaging.personalization import (
    extract_salutation_and_clean_name,
    personalize_message,
    sanitize_header_injection
)
from backend.app.messaging.brevo_provider import BrevoEmailProvider
from backend.app.messaging.twilio_provider import TwilioWhatsAppProvider
from backend.app.messaging.worker import execute_messaging_job_sync


@pytest.fixture(scope="module")
def client():
    init_db()
    with TestClient(app) as test_client:
        yield test_client


# ==============================================================================
# 1. Email & Phone Validation Unit Tests
# ==============================================================================

def test_email_validation():
    # Valid emails
    assert validate_email_address("client@example.com")[0] == "client@example.com"
    assert validate_email_address("  GANESH.KUMAR+legal@DOMAIN.CO.IN  ")[0] == "ganesh.kumar+legal@domain.co.in"
    
    # Invalid emails
    assert validate_email_address("")[0] is None
    assert validate_email_address(None)[0] is None
    assert validate_email_address("not-an-email")[0] is None
    assert validate_email_address("user@domain")[0] is None
    assert validate_email_address("@domain.com")[0] is None


def test_phone_normalization_e164():
    # 10-digit Indian numbers with default country code
    norm1, err1 = normalize_phone_number("9876543210", default_country_code="+91")
    assert norm1 == "+919876543210"
    assert err1 is None

    # Number with spaces, hyphens, parentheses
    norm2, err2 = normalize_phone_number("+1 (415) 555-2671", default_country_code="+1")
    assert norm2 == "+14155552671"
    assert err2 is None

    # Already valid E.164
    norm3, err3 = normalize_phone_number("+919876543210")
    assert norm3 == "+919876543210"

    # Invalid phone numbers
    assert normalize_phone_number("")[0] is None
    assert normalize_phone_number(None)[0] is None
    assert normalize_phone_number("123")[0] is None
    assert normalize_phone_number("abc-def-ghij")[0] is None


def test_formula_injection_sanitization():
    # Dangerous formula prefixes
    assert sanitize_formula_injection("=SUM(A1:A10)") == "'=SUM(A1:A10)"
    assert sanitize_formula_injection("+123456789") == "'+123456789"
    assert sanitize_formula_injection("-cmd|' /C calc'!A0") == "'-cmd|' /C calc'!A0"
    assert sanitize_formula_injection("@alert('xss')") == "'@alert('xss')"

    # Normal strings
    assert sanitize_formula_injection("Ganesh Kumar") == "Ganesh Kumar"
    assert sanitize_formula_injection("user@example.com") == "user@example.com"


# ==============================================================================
# 2. Personalization & Salutation Redundancy Guard Tests
# ==============================================================================

def test_salutation_double_prefix_prevention():
    """
    Critical requirement: Never append another salutation if one is already included in the name.
    """
    # Case 1: Name already starts with 'Mr.' and salutation is 'Mr.'
    sal, name = extract_salutation_and_clean_name("Mr. Ganesh Kumar", "Mr.")
    assert sal == "Mr."
    assert name == "Ganesh Kumar" # Stripped to prevent "Mr. Mr. Ganesh"

    # Case 2: Name starts with 'Dr.' but no salutation column provided
    sal2, name2 = extract_salutation_and_clean_name("Dr. APJ Abdul Kalam", "")
    assert sal2 == "Dr."
    assert name2 == "APJ Abdul Kalam"

    # Case 3: Name has no title, salutation provided
    sal3, name3 = extract_salutation_and_clean_name("Priya Sharma", "Ms.")
    assert sal3 == "Ms."
    assert name3 == "Priya Sharma"

    # Case 4: Missing both name and salutation
    sal4, name4 = extract_salutation_and_clean_name("", "", fallback_salutation="", fallback_name="Valued Client")
    assert sal4 == ""
    assert name4 == "Valued Client"

    # Case 5: Non-English Unicode characters & multi-word names
    sal5, name5 = extract_salutation_and_clean_name("முத்துவேல் கருணாநிதி ஸ்டாலின்", "Mr.")
    assert sal5 == "Mr."
    assert name5 == "முத்துவேல் கருணாநிதி ஸ்டாலின்"


def test_template_rendering_and_html_escaping():
    recipient = {
        "raw_name": "John <script>alert(1)</script>",
        "raw_salutation": "Mr.",
        "normalized_email": "john@example.com"
    }

    template_body = "Dear {{salutation}} {{name}},\nYour legal matter update."
    template_subject = "Update: {{name}}\r\nBcc: evil@hacker.com"

    result = personalize_message(
        template_subject=template_subject,
        template_body=template_body,
        recipient_data=recipient
    )

    # 1. Verify HTML escaping in HTML body to prevent XSS injection
    assert "<script>" not in result["html_body"]
    assert "&lt;script&gt;" in result["html_body"]

    # 2. Verify CRLF header injection prevented in subject
    assert "\r" not in result["personalized_subject"]
    assert "\n" not in result["personalized_subject"]
    assert "Bcc:" in result["personalized_subject"] # newlines stripped to spaces


# ==============================================================================
# 3. Spreadsheet Parsing & Validation Unit Tests
# ==============================================================================

def test_csv_parsing_and_column_guessing(tmp_path):
    csv_file = tmp_path / "clients.csv"
    csv_file.write_text(
        "Client Name,Salutation,Email Address,Mobile Number\n"
        "Ganesh Kumar,Mr.,ganesh@example.com,9876543210\n"
        "Priya Nair,Ms.,priya@example.com,+919123456789\n"
        "Bad Record,,invalid-email,12345\n",
        encoding="utf-8"
    )

    cols, total_rows, sample = read_spreadsheet_headers_and_sample(csv_file)
    assert total_rows == 3
    assert "Client Name" in cols
    assert "Email Address" in cols

    mapping = auto_guess_column_mapping(cols)
    assert mapping["name_col"] == "Client Name"
    assert mapping["email_col"] == "Email Address"
    assert mapping["phone_col"] == "Mobile Number"
    assert mapping["salutation_col"] == "Salutation"

    records = extract_and_validate_all_rows(csv_file, mapping, default_country_code="+91")
    assert len(records) == 3
    assert records[0]["is_valid_email"] is True
    assert records[0]["is_valid_phone"] is True
    assert records[2]["is_valid_email"] is False # invalid-email
    assert records[2]["is_valid_phone"] is False # 12345


def test_excel_xlsx_parsing(tmp_path):
    xlsx_file = tmp_path / "clients.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Clients"
    ws.append(["Full Name", "Title", "Email", "Phone"])
    ws.append(["Adv. Rajesh Verma", "Adv.", "rajesh@verma.law", "+919876543211"])
    ws.append(["Duplicate Person", "Mr.", "rajesh@verma.law", "+919876543211"]) # Duplicate
    wb.save(str(xlsx_file))

    cols, total_rows, sample = read_spreadsheet_headers_and_sample(xlsx_file)
    assert total_rows == 2
    assert "Full Name" in cols

    mapping = auto_guess_column_mapping(cols)
    records = extract_and_validate_all_rows(xlsx_file, mapping)
    assert len(records) == 2
    assert records[0]["is_valid_email"] is True
    assert records[1]["is_duplicate_email"] is True # Duplicate flagged
    assert records[1]["is_valid_email"] is False


# ==============================================================================
# 4. Brevo & Twilio Provider Unit Tests (Mocked)
# ==============================================================================

def test_brevo_unconfigured_rejection():
    provider = BrevoEmailProvider(api_key="your_brevo_api_key_here")
    assert provider.is_configured() is False
    res = provider.send_email(
        to_email="test@example.com",
        to_name="Test User",
        subject="Hello",
        html_content="<p>Test</p>"
    )
    assert res["success"] is False
    assert res["status"] == "failed"
    assert "not configured" in res["error_message"]


@patch("httpx.Client.post")
def test_brevo_live_success(mock_post):
    mock_resp = MagicMock()
    mock_resp.status_code = 201
    mock_resp.json.return_value = {"messageId": "<brevo-real-12345@smtp-relay.mailin.fr>"}
    mock_post.return_value = mock_resp

    provider = BrevoEmailProvider(api_key="xkeysib-real-active-api-key-test")
    res = provider.send_email(
        to_email="test@example.com",
        to_name="Test User",
        subject="Hearing Notice",
        html_content="<p>Notice</p>"
    )
    assert res["success"] is True
    assert res["status"] == "accepted"
    assert res["message_id"] == "<brevo-real-12345@smtp-relay.mailin.fr>"


@patch("httpx.Client.post")
def test_brevo_rate_limit(mock_post):
    mock_resp = MagicMock()
    mock_resp.status_code = 429
    mock_resp.text = "Too Many Requests"
    mock_post.return_value = mock_resp

    provider = BrevoEmailProvider(api_key="xkeysib-real-active-api-key-test")
    res = provider.send_email(
        to_email="test@example.com",
        to_name="Test User",
        subject="Notice",
        html_content="<p>Notice</p>"
    )
    assert res["success"] is False
    assert res["retryable"] is True


def test_twilio_unconfigured_rejection():
    provider = TwilioWhatsAppProvider(account_sid="your_twilio_account_sid_here", auth_token="token")
    assert provider.is_configured() is False
    res = provider.send_whatsapp(
        to_phone="+919876543210",
        message_body="Update on matter"
    )
    assert res["success"] is False
    assert res["status"] == "failed"
    assert "not configured" in res["error_message"]


@patch("httpx.Client.post")
def test_twilio_live_success(mock_post):
    mock_resp = MagicMock()
    mock_resp.status_code = 201
    mock_resp.json.return_value = {"sid": "SM9876543210abcdef", "status": "queued"}
    mock_post.return_value = mock_resp

    provider = TwilioWhatsAppProvider(account_sid="AC1234567890abcdef1234567890abcdef", auth_token="token123")
    res = provider.send_whatsapp(
        to_phone="+919876543210",
        message_body="Update on matter"
    )
    assert res["success"] is True
    assert res["status"] == "queued"
    assert res["message_id"] == "SM9876543210abcdef"


# ==============================================================================
# 5. Full End-to-End API Workflow Tests
# ==============================================================================

def test_full_messaging_api_lifecycle(client):
    # 1. Create a synthetic CSV file for test upload
    csv_content = (
        "Name,Title,Email,Mobile\n"
        "Ganesh Kumar,Mr.,ganesh@testfirm.com,9876543210\n"
        "Priya Nair,Ms.,priya@testfirm.com,+919123456780\n"
        "Mr. Sharma,,sharma@testfirm.com,+919999888877\n"
        "Invalid Client,Mr.,not-an-email,000\n"
    )

    upload_res = client.post(
        "/api/messaging/upload",
        files={"file": ("sample_clients.csv", csv_content.encode("utf-8"), "text/csv")}
    )
    assert upload_res.status_code == 200, upload_res.text
    upload_data = upload_res.json()
    file_id = upload_data["file_id"]
    assert upload_data["total_rows"] == 4
    assert "Name" in upload_data["columns"]

    # 2. Validate spreadsheet
    mapping = {
        "name_col": "Name",
        "salutation_col": "Title",
        "email_col": "Email",
        "phone_col": "Mobile"
    }
    val_res = client.post(
        "/api/messaging/validate",
        json={
            "file_id": file_id,
            "mapping": mapping,
            "default_salutation": "",
            "default_name": "Valued Client"
        }
    )
    assert val_res.status_code == 200
    val_data = val_res.json()
    assert val_data["total_records"] == 4
    assert val_data["valid_email_count"] == 3
    assert val_data["valid_phone_count"] == 3

    # 3. Manage templates
    tmpl_res = client.post(
        "/api/messaging/templates",
        json={
            "name": "Integration Test Template",
            "channel": "email",
            "subject": "Notice for {{name}}",
            "body": "Dear {{salutation}} {{name}},\nYour legal matter update.",
            "fallback_salutation": "",
            "fallback_name": "Client",
            "is_default": False
        }
    )
    assert tmpl_res.status_code == 201
    template_id = tmpl_res.json()["id"]

    # 4. Preview personalized messages
    prev_res = client.post(
        "/api/messaging/preview",
        json={
            "channel": "email",
            "subject": "Notice for {{name}}",
            "body": "Respect {{salutation}} {{name}},\nRegarding matter 101.",
            "fallback_salutation": "",
            "fallback_name": "Valued Client",
            "sample_recipients": [
                {"name": "Ganesh Kumar", "salutation": "Mr.", "email": "ganesh@testfirm.com"},
                {"name": "Mr. Sharma", "salutation": "Mr.", "email": "sharma@testfirm.com"} # Test salutation guard
            ]
        }
    )
    assert prev_res.status_code == 200
    previews = prev_res.json()["previews"]
    assert len(previews) == 2
    # Recipient 1
    assert previews[0]["salutation"] == "Mr."
    assert previews[0]["name"] == "Ganesh Kumar"
    assert "Respect Mr. Ganesh Kumar" in previews[0]["personalized_body"]
    # Recipient 2: No double 'Mr. Mr.'!
    assert "Mr. Mr." not in previews[1]["personalized_body"]
    assert "Respect Mr. Sharma" in previews[1]["personalized_body"]

    # 5. Dispatch Bulk Email Job
    job_res = client.post(
        "/api/messaging/jobs",
        json={
            "title": "Quarterly Legal Notice Campaign",
            "channel": "email",
            "file_id": file_id,
            "mapping": mapping,
            "template_id": template_id,
            "subject": "Notice Regarding Your File - {{name}}",
            "body": "Respect {{salutation}} {{name}},\n\nKindly note that your matter file is updated.\n\nRegards,\nGGS Associates",
            "fallback_salutation": "",
            "fallback_name": "Valued Client",
            "idempotency_key": f"test-idemp-{file_id}"
        }
    )
    assert job_res.status_code == 201
    job_data = job_res.json()
    job_id = job_data["id"]
    assert job_data["total_recipients"] == 4
    assert job_data["valid_recipients"] == 3

    # Test idempotency: submitting same idempotency key returns existing job without duplicate creation
    dup_res = client.post(
        "/api/messaging/jobs",
        json={
            "title": "Quarterly Legal Notice Campaign",
            "channel": "email",
            "file_id": file_id,
            "mapping": mapping,
            "template_id": template_id,
            "subject": "Notice Regarding Your File - {{name}}",
            "body": "Respect {{salutation}} {{name}},\n\nKindly note that your matter file is updated.",
            "idempotency_key": f"test-idemp-{file_id}"
        }
    )
    assert dup_res.status_code == 200 or dup_res.status_code == 201
    assert dup_res.json()["id"] == job_id

    # Execute synchronous worker cycle directly to verify DB state updates
    execute_messaging_job_sync(job_id)

    # 6. Check Job Progress & Final Status
    final_job_res = client.get(f"/api/messaging/jobs/{job_id}")
    assert final_job_res.status_code == 200
    final_job = final_job_res.json()
    assert final_job["processed_count"] == 4
    assert final_job["accepted_count"] == 3
    assert final_job["skipped_count"] == 1
    assert final_job["status"] in ("completed", "partially_failed")

    # 7. Check Recipient-level drilldown results
    rec_res = client.get(f"/api/messaging/jobs/{job_id}/recipients?page=1&page_size=50")
    assert rec_res.status_code == 200
    rec_data = rec_res.json()
    assert rec_data["total"] == 4
    accepted_recipients = [r for r in rec_data["recipients"] if r["status"] == "accepted"]
    skipped_recipients = [r for r in rec_data["recipients"] if r["status"] == "skipped"]
    assert len(accepted_recipients) == 3
    assert len(skipped_recipients) == 1
    assert "Invalid email format" in skipped_recipients[0]["skip_reason"]

    # 8. Cancel Job endpoint test
    cancel_res = client.post(f"/api/messaging/jobs/{job_id}/cancel")
    assert cancel_res.status_code == 200


def test_providers_status_endpoint(client):
    res = client.get("/api/messaging/providers/status")
    assert res.status_code == 200
    data = res.json()
    assert "email" in data
    assert "whatsapp" in data
    assert data["email"]["provider"] == "Brevo"
    assert data["whatsapp"]["provider"] == "Twilio"
    assert "configured" in data["email"]
    assert "configured" in data["whatsapp"]
    # Security: Ensure secret tokens and API keys are NEVER exposed
    assert "api_key" not in data["email"]
    assert "auth_token" not in data["whatsapp"]


# ==============================================================================
# 5. Client Selection & Targeted Dispatch Acceptance Tests (50+ recipients)
# ==============================================================================

@patch.object(BrevoEmailProvider, "is_configured", return_value=True)
@patch.object(BrevoEmailProvider, "send_email", return_value={"success": True, "status": "accepted", "message_id": "test-brevo-msg-id"})
def test_client_selection_50_recipients_full(mock_send, mock_conf, client):
    """
    Acceptance Criteria 1:
    Test with a sample spreadsheet containing at least 50 valid recipients.
    Select all 50 eligible clients and confirm the campaign targets exactly 50.
    """
    # 1. Upload 55-row demo spreadsheet (50 valid + 5 invalid/test edge cases)
    csv_path = Path("demo_samples/sample_clients_for_messaging.csv")
    assert csv_path.exists()

    with open(csv_path, "rb") as f:
        upload_res = client.post(
            "/api/messaging/upload",
            files={"file": ("sample_clients.csv", f.read(), "text/csv")}
        )
    assert upload_res.status_code == 200
    upload_data = upload_res.json()
    file_id = upload_data["file_id"]
    assert upload_data["total_rows"] == 55

    # 2. Validate spreadsheet
    mapping = {
        "name_col": "Client Name",
        "salutation_col": "Salutation",
        "email_col": "Email Address",
        "phone_col": "Mobile Number"
    }
    val_res = client.post(
        "/api/messaging/validate",
        json={
            "file_id": file_id,
            "mapping": mapping,
            "default_salutation": "",
            "default_name": "Valued Client"
        }
    )
    assert val_res.status_code == 200
    val_data = val_res.json()
    assert val_data["total_records"] == 55
    assert val_data["valid_email_count"] == 50
    assert len(val_data["all_records"]) == 55

    # Select all 50 valid email rows
    valid_email_indices = [r["row_index"] for r in val_data["all_records"] if r["is_valid_email"]]
    assert len(valid_email_indices) == 50

    # 3. Dispatch campaign selecting all 50 clients
    job_res = client.post(
        "/api/messaging/jobs",
        json={
            "title": "All 50 Clients Campaign",
            "channel": "email",
            "file_id": file_id,
            "mapping": mapping,
            "subject": "Important Legal Notice for {{name}}",
            "body": "Dear {{salutation}} {{name}},\nYour matter is progressing.",
            "selected_row_indices": valid_email_indices,
            "idempotency_key": f"test-all-50-{file_id}"
        }
    )
    assert job_res.status_code == 201
    job_data = job_res.json()
    job_id = job_data["id"]
    assert job_data["total_recipients"] == 50
    assert job_data["valid_recipients"] == 50

    # Verify recipient records in DB contain exactly 50 records
    rec_res = client.get(f"/api/messaging/jobs/{job_id}/recipients?page=1&page_size=100")
    assert rec_res.status_code == 200
    rec_data = rec_res.json()
    assert rec_data["total"] == 50
    assert len(rec_data["recipients"]) == 50

    # Confirm unselected rows (51-55) never appear in recipient records
    recorded_row_indices = {r["row_index"] for r in rec_data["recipients"]}
    for unselected in range(51, 56):
        assert unselected not in recorded_row_indices

    # Execute worker sync
    execute_messaging_job_sync(job_id)
    final_job = client.get(f"/api/messaging/jobs/{job_id}").json()
    assert final_job["processed_count"] == 50
    assert final_job["accepted_count"] == 50
    assert final_job["failed_count"] == 0
    assert final_job["skipped_count"] == 0


@patch.object(BrevoEmailProvider, "is_configured", return_value=True)
@patch.object(BrevoEmailProvider, "send_email", return_value={"success": True, "status": "accepted", "message_id": "test-brevo-msg-id"})
def test_client_selection_12_recipients_partial(mock_send, mock_conf, client):
    """
    Acceptance Criteria 2:
    Deselect all, select 12 clients, and confirm the campaign targets exactly those 12.
    Confirm the other 38 valid clients and invalid clients NEVER appear in the campaign.
    """
    csv_path = Path("demo_samples/sample_clients_for_messaging.csv")
    with open(csv_path, "rb") as f:
        upload_res = client.post(
            "/api/messaging/upload",
            files={"file": ("sample_clients.csv", f.read(), "text/csv")}
        )
    file_id = upload_res.json()["file_id"]

    mapping = {
        "name_col": "Client Name",
        "salutation_col": "Salutation",
        "email_col": "Email Address",
        "phone_col": "Mobile Number"
    }
    client.post(
        "/api/messaging/validate",
        json={"file_id": file_id, "mapping": mapping}
    )

    # Select exactly 12 specific rows
    selected_12 = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]

    job_res = client.post(
        "/api/messaging/jobs",
        json={
            "title": "Selected 12 Clients Notice",
            "channel": "email",
            "file_id": file_id,
            "mapping": mapping,
            "subject": "Case Brief for {{name}}",
            "body": "Dear {{name}},\nPlease review your brief.",
            "selected_row_indices": selected_12,
            "idempotency_key": f"test-12-clients-{file_id}"
        }
    )
    assert job_res.status_code == 201
    job_data = job_res.json()
    job_id = job_data["id"]

    # Must target exactly 12 recipients
    assert job_data["total_recipients"] == 12
    assert job_data["valid_recipients"] == 12

    # Verify recipient records contain ONLY those 12
    rec_res = client.get(f"/api/messaging/jobs/{job_id}/recipients?page=1&page_size=50")
    rec_data = rec_res.json()
    assert rec_data["total"] == 12
    recipient_row_indices = [r["row_index"] for r in rec_data["recipients"]]
    assert sorted(recipient_row_indices) == selected_12

    # Unselected 38 clients (and 5 invalid clients) MUST NOT appear
    for other_idx in range(13, 56):
        assert other_idx not in recipient_row_indices

    # Execute worker
    execute_messaging_job_sync(job_id)
    final_job = client.get(f"/api/messaging/jobs/{job_id}").json()
    assert final_job["processed_count"] == 12
    assert final_job["accepted_count"] == 12


@patch.object(BrevoEmailProvider, "is_configured", return_value=True)
@patch.object(BrevoEmailProvider, "send_email", return_value={"success": True, "status": "accepted", "message_id": "test-brevo-msg-id"})
def test_client_selection_single_recipient(mock_send, mock_conf, client):
    """
    Acceptance Criteria 3:
    Select one client and confirm the campaign targets only that client.
    """
    csv_path = Path("demo_samples/sample_clients_for_messaging.csv")
    with open(csv_path, "rb") as f:
        upload_res = client.post(
            "/api/messaging/upload",
            files={"file": ("sample_clients.csv", f.read(), "text/csv")}
        )
    file_id = upload_res.json()["file_id"]

    mapping = {
        "name_col": "Client Name",
        "salutation_col": "Salutation",
        "email_col": "Email Address",
        "phone_col": "Mobile Number"
    }

    job_res = client.post(
        "/api/messaging/jobs",
        json={
            "title": "Solo Client Notice",
            "channel": "email",
            "file_id": file_id,
            "mapping": mapping,
            "subject": "Confidential Notice",
            "body": "Dear {{name}},\nYour private update.",
            "selected_row_indices": [5],
            "idempotency_key": f"test-solo-{file_id}"
        }
    )
    assert job_res.status_code == 201
    job_data = job_res.json()
    job_id = job_data["id"]

    assert job_data["total_recipients"] == 1
    assert job_data["valid_recipients"] == 1

    rec_res = client.get(f"/api/messaging/jobs/{job_id}/recipients?page=1&page_size=50")
    rec_data = rec_res.json()
    assert rec_data["total"] == 1
    assert rec_data["recipients"][0]["row_index"] == 5
    assert rec_data["recipients"][0]["normalized_name"] == "Anita Desai"


@patch.object(BrevoEmailProvider, "is_configured", return_value=True)
def test_client_selection_empty_blocked(mock_conf, client):
    """
    Acceptance Criteria 4:
    Attempt dispatch with no recipients selected and confirm dispatch is blocked.
    """
    csv_path = Path("demo_samples/sample_clients_for_messaging.csv")
    with open(csv_path, "rb") as f:
        upload_res = client.post(
            "/api/messaging/upload",
            files={"file": ("sample_clients.csv", f.read(), "text/csv")}
        )
    file_id = upload_res.json()["file_id"]

    mapping = {
        "name_col": "Client Name",
        "salutation_col": "Salutation",
        "email_col": "Email Address",
        "phone_col": "Mobile Number"
    }

    job_res = client.post(
        "/api/messaging/jobs",
        json={
            "title": "Empty Selection Campaign",
            "channel": "email",
            "file_id": file_id,
            "mapping": mapping,
            "subject": "Subject",
            "body": "Body",
            "selected_row_indices": [], # Empty!
            "idempotency_key": f"test-empty-{file_id}"
        }
    )
    assert job_res.status_code == 400
    assert "At least one eligible recipient must be selected" in job_res.json()["detail"]


@patch.object(BrevoEmailProvider, "is_configured", return_value=True)
def test_client_selection_ineligible_rejected(mock_conf, client):
    """
    Acceptance Criteria 5:
    Attempt to include invalid or unapproved recipients and confirm the backend rejects them.
    """
    csv_path = Path("demo_samples/sample_clients_for_messaging.csv")
    with open(csv_path, "rb") as f:
        upload_res = client.post(
            "/api/messaging/upload",
            files={"file": ("sample_clients.csv", f.read(), "text/csv")}
        )
    file_id = upload_res.json()["file_id"]

    mapping = {
        "name_col": "Client Name",
        "salutation_col": "Salutation",
        "email_col": "Email Address",
        "phone_col": "Mobile Number"
    }

    # Row 54 is an invalid email ('not-an-email-format')
    job_res = client.post(
        "/api/messaging/jobs",
        json={
            "title": "Invalid Contact Campaign",
            "channel": "email",
            "file_id": file_id,
            "mapping": mapping,
            "subject": "Subject",
            "body": "Body",
            "selected_row_indices": [1, 54],
            "idempotency_key": f"test-invalid-selection-{file_id}"
        }
    )
    assert job_res.status_code == 400
    assert "not eligible for email dispatch" in job_res.json()["detail"]


@patch.object(BrevoEmailProvider, "is_configured", return_value=True)
def test_client_selection_duplicate_indices_rejected(mock_conf, client):
    """
    Verify backend rejects duplicate row index selections in the request.
    """
    csv_path = Path("demo_samples/sample_clients_for_messaging.csv")
    with open(csv_path, "rb") as f:
        upload_res = client.post(
            "/api/messaging/upload",
            files={"file": ("sample_clients.csv", f.read(), "text/csv")}
        )
    file_id = upload_res.json()["file_id"]

    mapping = {
        "name_col": "Client Name",
        "salutation_col": "Salutation",
        "email_col": "Email Address",
        "phone_col": "Mobile Number"
    }

    job_res = client.post(
        "/api/messaging/jobs",
        json={
            "title": "Duplicate Row Campaign",
            "channel": "email",
            "file_id": file_id,
            "mapping": mapping,
            "subject": "Subject",
            "body": "Body",
            "selected_row_indices": [1, 1, 2], # Duplicate index 1!
            "idempotency_key": f"test-duplicate-indices-{file_id}"
        }
    )
    assert job_res.status_code == 400
    assert "Duplicate recipient row selection detected" in job_res.json()["detail"]


@patch.object(BrevoEmailProvider, "is_configured", return_value=True)
@patch.object(BrevoEmailProvider, "send_email", return_value={"success": True, "status": "accepted", "message_id": "test-brevo-msg-id"})
def test_client_selection_idempotency_protection(mock_send, mock_conf, client):
    """
    Acceptance Criteria 7:
    Confirm retry and idempotency behaviour does not create duplicate sends.
    """
    csv_path = Path("demo_samples/sample_clients_for_messaging.csv")
    with open(csv_path, "rb") as f:
        upload_res = client.post(
            "/api/messaging/upload",
            files={"file": ("sample_clients.csv", f.read(), "text/csv")}
        )
    file_id = upload_res.json()["file_id"]

    mapping = {
        "name_col": "Client Name",
        "salutation_col": "Salutation",
        "email_col": "Email Address",
        "phone_col": "Mobile Number"
    }

    idemp_key = f"idemp-guard-test-{file_id}"
    req_payload = {
        "title": "Idempotent Campaign",
        "channel": "email",
        "file_id": file_id,
        "mapping": mapping,
        "subject": "Notice {{name}}",
        "body": "Your notice {{name}}.",
        "selected_row_indices": [1, 2, 3],
        "idempotency_key": idemp_key
    }

    res1 = client.post("/api/messaging/jobs", json=req_payload)
    assert res1.status_code == 201
    job_id_1 = res1.json()["id"]

    # Re-send same request with same idempotency key (e.g. double click or network retry)
    res2 = client.post("/api/messaging/jobs", json=req_payload)
    assert res2.status_code in (200, 201)
    job_id_2 = res2.json()["id"]

    assert job_id_1 == job_id_2, "Idempotent hit must return the same job ID"

    # Confirm only one job exists with this idempotency key
    db = SessionLocal()
    try:
        count = db.query(MessagingJob).filter(MessagingJob.idempotency_key == idemp_key).count()
        assert count == 1, "Duplicate jobs must not be created for same idempotency key"
    finally:
        db.close()

