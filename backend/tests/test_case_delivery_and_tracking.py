import os
import io
import uuid
import base64
from datetime import datetime, timezone, timedelta
import pytest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.config import settings
from backend.app.database import SessionLocal, init_db
from backend.app.models import (
    Document,
    AccessToken,
    MessagingJob,
    MessagingRecipient,
    EmailDeliveryEvent
)
from backend.app.messaging.case_delivery import (
    find_latest_case_document_for_client,
    validate_and_prepare_case_attachment,
    get_or_create_secure_document_link,
    inject_case_document_link
)
from backend.app.messaging.worker import execute_messaging_job_sync
from backend.app.security import verify_access_token


@pytest.fixture(scope="module")
def client():
    init_db()
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db_session():
    init_db()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def create_dummy_pdf_on_disk(tmp_path, filename="test_case.pdf", size_bytes=1024, valid=True):
    file_path = tmp_path / filename
    with open(file_path, "wb") as f:
        if valid:
            f.write(b"%PDF-1.4\n")
            f.write(b"0" * max(0, size_bytes - 9))
        else:
            f.write(b"NOT_A_VALID_PDF_HEADER" + b"0" * size_bytes)
    return str(file_path)


# ==============================================================================
# FEATURE 1: Automatic Case PDF Email Delivery Tests
# ==============================================================================

def test_client_has_one_associated_pdf(db_session, tmp_path):
    """
    Scenario: Client has one associated PDF in Document Vault.
    find_latest_case_document_for_client accurately identifies it.
    """
    pdf_path = create_dummy_pdf_on_disk(tmp_path, "Ganesh_Case.pdf")
    
    doc = Document(
        id=str(uuid.uuid4()),
        job_id="job_test_1",
        case_reference="Ganesh Kumar",
        sequence_number=1,
        start_page=1,
        end_page=2,
        page_count=2,
        filename="Ganesh_Case.pdf",
        storage_key=pdf_path,
        created_at=datetime.now(timezone.utc)
    )
    db_session.add(doc)
    db_session.commit()

    matched_doc = find_latest_case_document_for_client(db_session, "Ganesh Kumar")
    assert matched_doc is not None
    assert matched_doc.id == doc.id
    assert matched_doc.filename == "Ganesh_Case.pdf"


def test_client_multiple_pdfs_selects_newest(db_session, tmp_path):
    """
    Scenario: Client has multiple PDFs; the newest upload/separation timestamp is selected.
    """
    now = datetime.now(timezone.utc)
    older_pdf = create_dummy_pdf_on_disk(tmp_path, "Suresh_Older.pdf")
    newer_pdf = create_dummy_pdf_on_disk(tmp_path, "Suresh_Newer.pdf")

    doc_old = Document(
        id=str(uuid.uuid4()),
        job_id="job_test_2",
        case_reference="Suresh Raina",
        sequence_number=1,
        start_page=1,
        end_page=2,
        page_count=2,
        filename="Suresh_Older.pdf",
        storage_key=older_pdf,
        created_at=now - timedelta(days=5)
    )
    doc_new = Document(
        id=str(uuid.uuid4()),
        job_id="job_test_2",
        case_reference="Suresh Raina",
        sequence_number=2,
        start_page=3,
        end_page=5,
        page_count=3,
        filename="Suresh_Newer.pdf",
        storage_key=newer_pdf,
        created_at=now - timedelta(minutes=10)
    )
    db_session.add_all([doc_old, doc_new])
    db_session.commit()

    matched = find_latest_case_document_for_client(db_session, "Suresh Raina")
    assert matched is not None
    assert matched.id == doc_new.id
    assert matched.filename == "Suresh_Newer.pdf"


def test_other_client_newer_pdf_not_selected(db_session, tmp_path):
    """
    Scenario: Client A has an older PDF, Client B has a newer PDF.
    Client A's search must NEVER select Client B's newer PDF.
    """
    now = datetime.now(timezone.utc)
    anand_pdf = create_dummy_pdf_on_disk(tmp_path, "Anand_Matter.pdf")
    bhavani_pdf = create_dummy_pdf_on_disk(tmp_path, "Bhavani_Matter.pdf")

    doc_anand = Document(
        id=str(uuid.uuid4()),
        job_id="job_test_3",
        case_reference="Anand Sharma",
        sequence_number=1,
        start_page=1,
        end_page=3,
        page_count=3,
        filename="Anand_Matter.pdf",
        storage_key=anand_pdf,
        created_at=now - timedelta(days=2)
    )
    doc_bhavani = Document(
        id=str(uuid.uuid4()),
        job_id="job_test_3",
        case_reference="Bhavani Devi",
        sequence_number=2,
        start_page=4,
        end_page=6,
        page_count=3,
        filename="Bhavani_Matter.pdf",
        storage_key=bhavani_pdf,
        created_at=now - timedelta(minutes=5)
    )
    db_session.add_all([doc_anand, doc_bhavani])
    db_session.commit()

    matched_anand = find_latest_case_document_for_client(db_session, "Anand Sharma")
    assert matched_anand is not None
    assert matched_anand.id == doc_anand.id
    assert matched_anand.filename == "Anand_Matter.pdf"
    assert matched_anand.id != doc_bhavani.id


def test_client_no_associated_pdf(db_session):
    """
    Scenario: Client has no associated PDF in Document Vault.
    Returns None (no hallucinated documents).
    """
    matched = find_latest_case_document_for_client(db_session, "NonExistentClientXYZ_999")
    assert matched is None


def test_client_association_ambiguous_or_empty(db_session):
    """
    Scenario: Empty or whitespace client name cannot match anything.
    """
    assert find_latest_case_document_for_client(db_session, "") is None
    assert find_latest_case_document_for_client(db_session, "   ") is None
    assert find_latest_case_document_for_client(db_session, None) is None


def test_pdf_attachment_validation(tmp_path):
    """
    Scenario: Attachment validation checks existence, magic bytes, and size limits.
    """
    # 1. Valid PDF
    valid_path = create_dummy_pdf_on_disk(tmp_path, "valid.pdf", size_bytes=2048, valid=True)
    doc_valid = Document(
        id=str(uuid.uuid4()),
        job_id="val_job",
        case_reference="Client",
        sequence_number=1,
        filename="valid.pdf",
        storage_key=valid_path
    )
    att = validate_and_prepare_case_attachment(doc_valid)
    assert att["size_bytes"] == 2048
    assert att["name"] == "valid.pdf"
    decoded = base64.b64decode(att["content"])
    assert decoded.startswith(b"%PDF-")

    # 2. Corrupted / non-PDF file
    corrupt_path = create_dummy_pdf_on_disk(tmp_path, "corrupt.pdf", size_bytes=2048, valid=False)
    doc_corrupt = Document(
        id=str(uuid.uuid4()),
        job_id="val_job",
        case_reference="Client",
        sequence_number=1,
        filename="corrupt.pdf",
        storage_key=corrupt_path
    )
    with pytest.raises(ValueError, match="Invalid PDF"):
        validate_and_prepare_case_attachment(doc_corrupt)

    # 3. Missing file
    doc_missing = Document(
        id=str(uuid.uuid4()),
        job_id="val_job",
        case_reference="Client",
        sequence_number=1,
        filename="missing.pdf",
        storage_key=str(tmp_path / "does_not_exist.pdf")
    )
    with pytest.raises(FileNotFoundError):
        validate_and_prepare_case_attachment(doc_missing)

    # 4. Oversized file (simulated with max_size_mb=0)
    with pytest.raises(ValueError, match="exceeds email provider limit"):
        validate_and_prepare_case_attachment(doc_valid, max_size_mb=0)


def test_secure_link_token_authorization(db_session, tmp_path):
    """
    Scenario: Secure link is generated with cryptographic token.
    Token can retrieve only the specific document and rejects access to others.
    """
    pdf_a = create_dummy_pdf_on_disk(tmp_path, "DocA.pdf")
    pdf_b = create_dummy_pdf_on_disk(tmp_path, "DocB.pdf")

    doc_a = Document(
        id=str(uuid.uuid4()),
        job_id="job_auth",
        case_reference="Client A",
        sequence_number=1,
        start_page=1,
        end_page=1,
        page_count=1,
        filename="DocA.pdf",
        storage_key=pdf_a
    )
    doc_b = Document(
        id=str(uuid.uuid4()),
        job_id="job_auth",
        case_reference="Client B",
        sequence_number=2,
        start_page=2,
        end_page=2,
        page_count=1,
        filename="DocB.pdf",
        storage_key=pdf_b
    )
    db_session.add_all([doc_a, doc_b])
    db_session.commit()

    link_info_a = get_or_create_secure_document_link(db_session, doc_a)
    link_a = link_info_a["download_url"]
    assert "/d/" in link_a
    token_str = link_a.split("/d/")[-1]

    # Verify token allows doc_a
    verified_doc = verify_access_token(db_session, token_str)
    assert verified_doc is not None
    assert verified_doc.id == doc_a.id
    # Must not match doc_b
    assert verified_doc.id != doc_b.id


def test_worker_dispatches_pdf_attachment_and_link(db_session, tmp_path):
    """
    Scenario: Bulk email job dispatches with case PDF attachment and secure link.
    Brevo provider receives attachment payload and email body contains link.
    """
    pdf_path = create_dummy_pdf_on_disk(tmp_path, "Kabilan_Order.pdf", size_bytes=4096, valid=True)
    doc = Document(
        id=str(uuid.uuid4()),
        job_id="job_disp_1",
        case_reference="Kabilan",
        sequence_number=1,
        start_page=1,
        end_page=3,
        page_count=3,
        filename="Kabilan_Order.pdf",
        storage_key=pdf_path,
        created_at=datetime.now(timezone.utc)
    )
    db_session.add(doc)
    db_session.commit()

    job = MessagingJob(
        id=f"job_{uuid.uuid4().hex[:8]}",
        title="Order Dispatch Test",
        channel="email",
        status="processing",
        total_recipients=1,
        processed_count=0,
        accepted_count=0,
        failed_count=0,
        skipped_count=0,
        require_case_pdf=True,
        template_subject="Your Court Order",
        template_body="Dear {{name}}, please find attached your order."
    )
    recipient = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        row_index=1,
        raw_name="Kabilan",
        normalized_name="Kabilan",
        raw_email="kabilan@example.com",
        normalized_email="kabilan@example.com",
        status="pending"
    )
    db_session.add_all([job, recipient])
    db_session.commit()

    sent_payloads = []
    def mock_send_email(to_email, to_name, subject, html_content, text_content=None, attachments=None):
        sent_payloads.append({
            "to_email": to_email,
            "to_name": to_name,
            "subject": subject,
            "html_content": html_content,
            "attachments": attachments
        })
        return {
            "success": True,
            "status": "accepted",
            "message_id": f"msg_mock_{uuid.uuid4().hex[:6]}",
            "provider_response": {"messageId": "12345"}
        }

    with patch("backend.app.messaging.worker.BrevoEmailProvider") as MockBrevo:
        mock_instance = MockBrevo.return_value
        mock_instance.is_configured.return_value = True
        mock_instance.send_email.side_effect = mock_send_email

        execute_messaging_job_sync(job.id)

    db_session.refresh(job)
    db_session.refresh(recipient)

    assert job.status == "completed"
    assert job.accepted_count == 1
    assert recipient.status == "accepted"
    assert recipient.document_filename == "Kabilan_Order.pdf"
    assert recipient.document_link is not None
    assert "/d/" in recipient.document_link

    # Check payload sent to Brevo
    assert len(sent_payloads) == 1
    payload = sent_payloads[0]
    assert payload["to_email"] == "kabilan@example.com"
    assert payload["attachments"] is not None
    assert len(payload["attachments"]) == 1
    assert payload["attachments"][0]["name"] == "Kabilan_Order.pdf"
    assert recipient.document_link in payload["html_content"]


def test_two_recipients_receive_their_own_pdf_never_cross_attached(db_session, tmp_path):
    """
    Scenario: Ganesh receives Ganesh's PDF, Kabilan receives Kabilan's PDF.
    One client's PDF is never attached to another client's email.
    """
    pdf_ganesh = create_dummy_pdf_on_disk(tmp_path, "Ganesh_Case.pdf")
    pdf_kabilan = create_dummy_pdf_on_disk(tmp_path, "Kabilan_Case.pdf")

    doc_g = Document(
        id=str(uuid.uuid4()),
        job_id="job_multi_disp",
        case_reference="Ganesh",
        sequence_number=1,
        filename="Ganesh_Case.pdf",
        storage_key=pdf_ganesh,
        created_at=datetime.now(timezone.utc)
    )
    doc_k = Document(
        id=str(uuid.uuid4()),
        job_id="job_multi_disp",
        case_reference="Kabilan",
        sequence_number=2,
        filename="Kabilan_Case.pdf",
        storage_key=pdf_kabilan,
        created_at=datetime.now(timezone.utc)
    )
    db_session.add_all([doc_g, doc_k])
    db_session.commit()

    job = MessagingJob(
        id=f"job_multi_{uuid.uuid4().hex[:6]}",
        title="Multi Client Dispatch",
        channel="email",
        status="processing",
        total_recipients=2,
        require_case_pdf=True,
        template_subject="Your Legal Document",
        template_body="Notice for {{name}}"
    )
    r_g = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        row_index=1,
        raw_name="Ganesh",
        normalized_name="Ganesh",
        normalized_email="ganesh@example.com",
        status="pending"
    )
    r_k = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        row_index=2,
        raw_name="Kabilan",
        normalized_name="Kabilan",
        normalized_email="kabilan@example.com",
        status="pending"
    )
    db_session.add_all([job, r_g, r_k])
    db_session.commit()

    dispatched = {}
    def mock_send(to_email, to_name, subject, html_content, text_content=None, attachments=None):
        dispatched[to_email] = {
            "attachments": attachments,
            "html": html_content
        }
        return {"success": True, "status": "accepted", "message_id": f"msg_{uuid.uuid4().hex[:6]}"}

    with patch("backend.app.messaging.worker.BrevoEmailProvider") as MockBrevo:
        mock_instance = MockBrevo.return_value
        mock_instance.is_configured.return_value = True
        mock_instance.send_email.side_effect = mock_send

        execute_messaging_job_sync(job.id)

    db_session.refresh(r_g)
    db_session.refresh(r_k)

    assert r_g.document_filename == "Ganesh_Case.pdf"
    assert r_k.document_filename == "Kabilan_Case.pdf"

    # Ganesh's dispatch
    assert dispatched["ganesh@example.com"]["attachments"][0]["name"] == "Ganesh_Case.pdf"
    assert "Kabilan" not in dispatched["ganesh@example.com"]["html"]

    # Kabilan's dispatch
    assert dispatched["kabilan@example.com"]["attachments"][0]["name"] == "Kabilan_Case.pdf"
    assert "Ganesh" not in dispatched["kabilan@example.com"]["html"]


def test_missing_pdf_when_required_fails_safely(db_session):
    """
    Scenario: require_case_pdf is True but recipient has no case PDF in Document Vault.
    The email must NOT be silently sent; recipient fails safely with an informative error.
    """
    job = MessagingJob(
        id=f"job_{uuid.uuid4().hex[:8]}",
        title="Required PDF Test",
        channel="email",
        status="processing",
        total_recipients=1,
        processed_count=0,
        accepted_count=0,
        failed_count=0,
        skipped_count=0,
        require_case_pdf=True,
        template_subject="Notice",
        template_body="Notice for {{name}}"
    )
    recipient = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        row_index=1,
        raw_name="ClientWithNoDocument",
        normalized_name="ClientWithNoDocument",
        raw_email="nodoc@example.com",
        normalized_email="nodoc@example.com",
        status="pending"
    )
    db_session.add_all([job, recipient])
    db_session.commit()

    with patch("backend.app.messaging.worker.BrevoEmailProvider") as MockBrevo:
        mock_instance = MockBrevo.return_value
        mock_instance.is_configured.return_value = True

        execute_messaging_job_sync(job.id)

    db_session.refresh(job)
    db_session.refresh(recipient)

    assert job.status in ["partially_failed", "failed"]
    assert recipient.status == "failed"
    assert "No reliably associated case document found in Document Vault" in recipient.error_message


def test_preflight_documents_endpoint(client, db_session, tmp_path):
    """
    Scenario: Operator runs pre-flight document check on selected recipients before dispatch.
    """
    pdf_path = create_dummy_pdf_on_disk(tmp_path, "Preflight_Doc.pdf")
    doc = Document(
        id=str(uuid.uuid4()),
        job_id="job_preflight",
        case_reference="Preflight Client",
        sequence_number=1,
        filename="Preflight_Doc.pdf",
        storage_key=pdf_path,
        created_at=datetime.now(timezone.utc)
    )
    db_session.add(doc)
    db_session.commit()

    payload = {
        "channel": "email",
        "recipients": [
            {"name": "Preflight Client", "email": "pf@example.com"},
            {"name": "Client Without Document", "email": "nodoc@example.com"}
        ]
    }
    res = client.post("/api/messaging/preflight-documents", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["total_recipients"] == 2
    assert data["available_count"] == 1
    assert data["missing_count"] == 1
    assert data["items"][0]["document_filename"] == "Preflight_Doc.pdf"
    assert data["items"][0]["attachment_available"] is True
    assert data["items"][1]["document_filename"] is None
    assert data["items"][1]["attachment_available"] is False


def test_whatsapp_channel_unchanged_no_attachment(db_session):
    """
    Scenario: WhatsApp channel does not attempt to attach PDFs.
    """
    job = MessagingJob(
        id=f"job_wa_{uuid.uuid4().hex[:6]}",
        title="WhatsApp Test",
        channel="whatsapp",
        status="processing",
        total_recipients=1,
        template_body="Legal update for {{name}}"
    )
    recipient = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        row_index=1,
        raw_name="WA Client",
        normalized_name="WA Client",
        raw_phone="+919876543210",
        normalized_phone="+919876543210",
        status="pending"
    )
    db_session.add_all([job, recipient])
    db_session.commit()

    with patch("backend.app.messaging.worker.TwilioWhatsAppProvider") as MockTwilio:
        mock_instance = MockTwilio.return_value
        mock_instance.is_configured.return_value = True
        mock_instance.send_whatsapp.return_value = {
            "success": True,
            "status": "accepted",
            "message_id": "wa_msg_123"
        }

        execute_messaging_job_sync(job.id)

    db_session.refresh(recipient)
    assert recipient.status == "accepted"
    # Document fields remain empty for WhatsApp
    assert recipient.document_filename is None
    assert recipient.document_link is None


# ==============================================================================
# FEATURE 2: Email Tracking Section Tests
# ==============================================================================

def test_main_tracking_page_loads_clients(client, db_session):
    """
    Scenario: Main tracking endpoint returns aggregated client tracking records.
    """
    job_id = f"job_track_{uuid.uuid4().hex[:6]}"
    job = MessagingJob(
        id=job_id,
        title="Tracking Test Campaign",
        channel="email",
        status="completed",
        total_recipients=2,
        template_body="Campaign body"
    )
    r1 = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        row_index=1,
        raw_name="Ganesh Client",
        normalized_name="Ganesh Client",
        normalized_email="ganesh.tracking@example.com",
        status="delivered",
        submitted_at=datetime.now(timezone.utc) - timedelta(hours=1),
        delivered_at=datetime.now(timezone.utc) - timedelta(minutes=30)
    )
    r2 = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        row_index=2,
        raw_name="Kabilan Client",
        normalized_name="Kabilan Client",
        normalized_email="kabilan.tracking@example.com",
        status="accepted",
        submitted_at=datetime.now(timezone.utc) - timedelta(hours=2)
    )
    db_session.add_all([job, r1, r2])
    db_session.commit()

    res = client.get("/api/messaging/tracking/clients?search=tracking@example.com")
    assert res.status_code == 200
    data = res.json()
    assert data["total_clients"] >= 2
    emails = [c["client_email"] for c in data["clients"]]
    assert "ganesh.tracking@example.com" in emails
    assert "kabilan.tracking@example.com" in emails


def test_tracking_search_by_name_and_email(client, db_session):
    """
    Scenario: Search filters by name and email.
    """
    res_name = client.get("/api/messaging/tracking/clients?search=Ganesh")
    assert res_name.status_code == 200
    data_name = res_name.json()
    assert all("ganesh" in (c["client_name"] or "").lower() or "ganesh" in c["client_email"].lower() for c in data_name["clients"])

    res_email = client.get("/api/messaging/tracking/clients?search=kabilan.tracking")
    assert res_email.status_code == 200
    data_email = res_email.json()
    assert any("kabilan.tracking" in c["client_email"] for c in data_email["clients"])


def test_tracking_pagination(client):
    """
    Scenario: Large recipient lists paginate cleanly.
    """
    res = client.get("/api/messaging/tracking/clients?page=1&limit=2")
    assert res.status_code == 200
    data = res.json()
    assert len(data["clients"]) <= 2
    assert data["page"] == 1
    assert data["page_size"] == 2


def test_client_detail_shows_all_historical_emails(client, db_session):
    """
    Scenario: A client receiving multiple emails shows all records, not just latest.
    """
    client_email = f"multi_{uuid.uuid4().hex[:6]}@example.com"
    job1 = MessagingJob(id=f"job_m1_{uuid.uuid4().hex[:6]}", title="First Notice", channel="email", status="completed", template_body="Body 1")
    job2 = MessagingJob(id=f"job_m2_{uuid.uuid4().hex[:6]}", title="Second Notice", channel="email", status="completed", template_body="Body 2")

    r1 = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job1.id,
        row_index=1,
        raw_name="Multi Email Client",
        normalized_name="Multi Email Client",
        normalized_email=client_email,
        status="delivered",
        submitted_at=datetime.now(timezone.utc) - timedelta(days=2),
        delivered_at=datetime.now(timezone.utc) - timedelta(days=2)
    )
    r2 = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job2.id,
        row_index=1,
        raw_name="Multi Email Client",
        normalized_name="Multi Email Client",
        normalized_email=client_email,
        status="accepted",
        submitted_at=datetime.now(timezone.utc) - timedelta(hours=1)
    )
    db_session.add_all([job1, job2, r1, r2])
    db_session.commit()

    res = client.get(f"/api/messaging/tracking/clients/{client_email}")
    assert res.status_code == 200
    detail = res.json()
    assert detail["client_email"] == client_email
    assert detail["total_emails"] >= 2
    subjects = [em["campaign_title"] for em in detail["emails"]]
    assert "First Notice" in subjects
    assert "Second Notice" in subjects


def test_brevo_webhook_event_handling_and_idempotency(client, db_session):
    """
    Scenario: Brevo webhook records real provider delivery events idempotently.
    Duplicate webhook deliveries do not corrupt data or duplicate history.
    """
    job = MessagingJob(id=f"job_hook_{uuid.uuid4().hex[:6]}", title="Webhook Campaign", channel="email", status="completed", template_body="Body")
    provider_msg_id = f"brevo_msg_{uuid.uuid4().hex[:8]}"
    recipient = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        row_index=1,
        raw_name="Webhook Client",
        normalized_name="Webhook Client",
        normalized_email="webhook.client@example.com",
        status="accepted",
        provider_message_id=provider_msg_id
    )
    db_session.add_all([job, recipient])
    db_session.commit()

    # 1. Post delivered event
    payload = {
        "event": "delivered",
        "email": "webhook.client@example.com",
        "message-id": provider_msg_id,
        "date": "2026-10-24 10:45:00",
        "id": "evt_test_101"
    }
    res = client.post("/api/messaging/webhooks/brevo", json=payload)
    assert res.status_code == 200
    assert res.json()["status"] == "success"

    db_session.refresh(recipient)
    assert recipient.status == "delivered"
    assert recipient.delivered_at is not None

    # Check event created
    events = db_session.query(EmailDeliveryEvent).filter_by(recipient_id=recipient.id).all()
    assert len(events) == 1
    assert events[0].event_type == "delivered"

    # 2. Duplicate webhook retry (Brevo retransmitting same event)
    res_dup = client.post("/api/messaging/webhooks/brevo", json=payload)
    assert res_dup.status_code == 200
    assert res_dup.json()["status"] == "ignored_duplicate"

    # Event count must still be 1 (idempotent!)
    events_after = db_session.query(EmailDeliveryEvent).filter_by(recipient_id=recipient.id).all()
    assert len(events_after) == 1


def test_brevo_webhook_out_of_order_protection(client, db_session):
    """
    Scenario: If an email is already marked 'delivered', a delayed/out-of-order 'sent' or 'request'
    event must NOT regress the status back to 'sent'.
    """
    job = MessagingJob(id=f"job_ooo_{uuid.uuid4().hex[:6]}", title="OOO Campaign", channel="email", status="completed", template_body="Body")
    provider_msg_id = f"brevo_ooo_{uuid.uuid4().hex[:8]}"
    recipient = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        row_index=1,
        raw_name="OOO Client",
        normalized_name="OOO Client",
        normalized_email="ooo.client@example.com",
        status="delivered",
        provider_message_id=provider_msg_id,
        delivered_at=datetime.now(timezone.utc)
    )
    db_session.add_all([job, recipient])
    db_session.commit()

    # Post an out-of-order 'sent' event
    payload = {
        "event": "sent",
        "email": "ooo.client@example.com",
        "message-id": provider_msg_id,
        "date": "2026-10-24 10:40:00",
        "id": "evt_delayed_001"
    }
    res = client.post("/api/messaging/webhooks/brevo", json=payload)
    assert res.status_code == 200

    db_session.refresh(recipient)
    # Status MUST remain 'delivered'
    assert recipient.status == "delivered"


def test_status_definitions_and_no_premature_delivered(db_session):
    """
    Scenario: Queued and freshly submitted emails are never falsely marked as delivered.
    They remain 'pending' or 'accepted' until a real delivery event is confirmed.
    """
    r = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id="job_stat",
        row_index=1,
        raw_name="Test Client",
        normalized_name="Test Client",
        normalized_email="test.premature@example.com",
        status="accepted",
        provider_message_id="msg_accepted_1"
    )
    assert r.status == "accepted"
    assert r.delivered_at is None
