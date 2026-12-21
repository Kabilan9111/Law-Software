import io
import os
import uuid
from datetime import datetime, timezone, timedelta
import pytest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient

from app.main import app
from app.database import SessionLocal, init_db
from app.models import (
    PDFJob,
    Document,
    AccessToken,
    MessagingJob,
    MessagingRecipient,
    EmailDeliveryEvent
)
from app.messaging.case_delivery import get_or_create_secure_document_link
from app.security import create_document_token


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


def _create_test_pdf_job_and_doc(db_session, filename="test_doc.pdf"):
    pdf_job = PDFJob(
        id=str(uuid.uuid4()),
        filename="source_bundle.pdf",
        file_size=1024,
        total_pages=5,
        storage_path="uploads/source_bundle.pdf",
        status="completed"
    )
    db_session.add(pdf_job)
    db_session.flush()

    doc = Document(
        id=str(uuid.uuid4()),
        job_id=pdf_job.id,
        case_reference="Client Notice Matter",
        sequence_number=1,
        start_page=1,
        end_page=2,
        page_count=2,
        filename=filename,
        storage_key=f"split/{uuid.uuid4()}/{filename}",
        file_size=2048,
        created_at=datetime.now(timezone.utc)
    )
    db_session.add(doc)
    db_session.flush()
    return doc


def test_recipient_isolated_document_tokens(db_session):
    """Verify that two recipients for the same document get isolated, unique tokens."""
    doc = _create_test_pdf_job_and_doc(db_session, "client_notice.pdf")

    job = MessagingJob(
        id=str(uuid.uuid4()),
        channel="email",
        title="Notice Campaign",
        template_subject="Notice {{name}}",
        template_body="Please find attached {{document_link}}",
        status="completed",
        total_recipients=2
    )
    db_session.add(job)

    r1 = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        raw_name="Client One",
        normalized_name="Client One",
        raw_email="one@example.com",
        normalized_email="one@example.com",
        status="sent"
    )
    r2 = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        raw_name="Client Two",
        normalized_name="Client Two",
        raw_email="two@example.com",
        normalized_email="two@example.com",
        status="sent"
    )
    db_session.add_all([r1, r2])
    db_session.commit()

    link1_dict = get_or_create_secure_document_link(db_session, doc, recipient_id=r1.id)
    link2_dict = get_or_create_secure_document_link(db_session, doc, recipient_id=r2.id)

    assert link1_dict["download_url"] != link2_dict["download_url"], "Recipients must have distinct URLs"
    assert link1_dict["token"] != link2_dict["token"], "Recipients must have distinct tokens"

    # Verify database tokens are mapped to their respective recipient_id
    token1 = link1_dict["token"]
    token2 = link2_dict["token"]

    rec1_token = db_session.query(AccessToken).filter(AccessToken.token == token1).first()
    rec2_token = db_session.query(AccessToken).filter(AccessToken.token == token2).first()

    assert rec1_token is not None
    assert rec2_token is not None
    assert rec1_token.recipient_id == r1.id
    assert rec2_token.recipient_id == r2.id


def test_tracking_pixel_records_open_event(client, db_session):
    """Verify invisible tracking pixel logs genuine open event and timestamps."""
    job = MessagingJob(
        id=str(uuid.uuid4()),
        channel="email",
        title="Tracking Test Campaign",
        template_subject="Update",
        template_body="Hello {{name}}",
        status="sent",
        total_recipients=1
    )
    db_session.add(job)

    recipient = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        raw_name="Open Test User",
        normalized_name="Open Test User",
        raw_email="opentest@example.com",
        normalized_email="opentest@example.com",
        status="sent"
    )
    db_session.add(recipient)
    db_session.commit()

    # Hit the tracking pixel
    res = client.get(f"/api/messaging/pixel/{recipient.id}.gif")
    assert res.status_code == 200
    assert "image/gif" in res.headers["content-type"]

    # Refresh recipient from DB
    db_session.refresh(recipient)
    assert recipient.first_opened_at is not None
    assert recipient.last_opened_at is not None
    assert recipient.open_count == 1

    # Check delivery event record
    events = db_session.query(EmailDeliveryEvent).filter(
        EmailDeliveryEvent.recipient_id == recipient.id,
        EmailDeliveryEvent.event_type == "email_opened"
    ).all()
    assert len(events) == 1
    assert "Tracking pixel loaded" in events[0].details

    # Test debounce: immediate second hit should NOT increment open_count
    res2 = client.get(f"/api/messaging/pixel/{recipient.id}.gif")
    assert res2.status_code == 200
    db_session.refresh(recipient)
    assert recipient.open_count == 1  # Debounced, no duplicate count


def test_document_viewer_tracking_view_and_download(client, db_session, tmp_path):
    """Verify accessing /d/{token} records viewer access and /d/{token}?download=1 records download."""
    # Create actual dummy PDF file on disk
    dummy_pdf = tmp_path / "contract.pdf"
    dummy_pdf.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF")

    doc = _create_test_pdf_job_and_doc(db_session, "contract.pdf")

    job = MessagingJob(
        id=str(uuid.uuid4()),
        channel="email",
        title="Document Tracking Test",
        template_subject="Contract",
        template_body="Review contract {{document_link}}",
        status="sent",
        total_recipients=1
    )
    db_session.add(job)

    rec = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        raw_name="Viewer Test Client",
        normalized_name="Viewer Test Client",
        raw_email="viewerclient@example.com",
        normalized_email="viewerclient@example.com",
        document_id=doc.id,
        document_filename=doc.filename,
        status="delivered"
    )
    db_session.add(rec)
    db_session.commit()

    # Generate token bound to recipient
    token_record = create_document_token(db_session, doc.id, recipient_id=rec.id)
    token_str = token_record.token

    # 1. Access viewer (HTML preview) with storage pointing to temp file
    with patch("app.routes.viewer.storage.get_file_path", return_value=str(dummy_pdf)):
        res_view = client.get(f"/d/{token_str}", headers={"accept": "text/html"})
        assert res_view.status_code == 200
        assert "text/html" in res_view.headers["content-type"]

        db_session.refresh(rec)
        assert rec.first_document_accessed_at is not None
        assert rec.last_document_accessed_at is not None
        assert rec.document_access_count == 1
        assert rec.document_download_count == 0

        view_event = db_session.query(EmailDeliveryEvent).filter(
            EmailDeliveryEvent.recipient_id == rec.id,
            EmailDeliveryEvent.event_type == "document_viewed"
        ).first()
        assert view_event is not None

    # 2. Access download: mock storage get_file_path returning temp file
    with patch("app.routes.viewer.storage.get_file_path", return_value=str(dummy_pdf)):
        res_dl = client.get(f"/d/{token_str}?download=1")
        assert res_dl.status_code == 200

        db_session.refresh(rec)
        assert rec.document_download_count == 1
        assert rec.document_access_count == 1

        dl_event = db_session.query(EmailDeliveryEvent).filter(
            EmailDeliveryEvent.recipient_id == rec.id,
            EmailDeliveryEvent.event_type == "document_downloaded"
        ).first()
        assert dl_event is not None
        assert "download" in dl_event.details


def test_tracking_clients_api(client, db_session):
    """Verify GET /api/messaging/tracking/clients returns accurate open and document metrics."""
    test_email = f"client_{uuid.uuid4().hex[:6]}@lawfirm.test"
    job = MessagingJob(
        id=str(uuid.uuid4()),
        channel="email",
        title="Dashboard Test Campaign",
        template_subject="Dashboard Subject",
        template_body="Body {{name}}",
        status="sent",
        total_recipients=1
    )
    db_session.add(job)

    rec = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        raw_name="Dashboard Test Client",
        normalized_name="Dashboard Test Client",
        raw_email=test_email,
        normalized_email=test_email,
        status="delivered",
        first_opened_at=datetime.now(timezone.utc),
        last_opened_at=datetime.now(timezone.utc),
        open_count=3,
        document_filename="case_summary.pdf",
        first_document_accessed_at=datetime.now(timezone.utc),
        last_document_accessed_at=datetime.now(timezone.utc),
        document_access_count=2,
        document_download_count=1
    )
    db_session.add(rec)
    db_session.commit()

    # Query summary list
    res = client.get(f"/api/messaging/tracking/clients?search={test_email}")
    assert res.status_code == 200
    data = res.json()
    assert data["total_clients"] >= 1
    matching = next(c for c in data["clients"] if c["client_email"] == test_email)
    assert matching["open_count"] == 3
    assert "Open signal" in matching["open_status"]
    assert matching["document_access_count"] == 2
    assert matching["document_download_count"] == 1
    assert "Document accessed" in matching["document_status"]

    # Query client detail
    res_detail = client.get(f"/api/messaging/tracking/clients/{test_email}")
    assert res_detail.status_code == 200
    detail = res_detail.json()
    assert detail["client_email"] == test_email
    assert len(detail["emails"]) >= 1
    em = detail["emails"][0]
    assert em["open_count"] == 3
    assert em["document_access_count"] == 2
    assert em["document_download_count"] == 1


def test_batch_email_activity_isolated_document_tracking(client, db_session):
    """Verify that batch email activity does NOT show document opens if recipient never opened the document."""
    doc = _create_test_pdf_job_and_doc(db_session, "matter_isolated.pdf")

    job = MessagingJob(
        id=str(uuid.uuid4()),
        channel="email",
        title="Matter Isolated Campaign",
        template_subject="Notice",
        template_body="Body",
        status="sent",
        total_recipients=1
    )
    db_session.add(job)

    rec = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        raw_name="Unopened Client",
        normalized_name="Unopened Client",
        raw_email="unopened@example.com",
        normalized_email="unopened@example.com",
        document_id=doc.id,
        document_filename=doc.filename,
        status="sent",
        document_access_count=0,
        document_download_count=0,
        first_document_accessed_at=None
    )
    db_session.add(rec)
    db_session.commit()

    # Query batch activity
    res = client.get(f"/api/messaging/batch-email-activity?search=unopened@example.com")
    assert res.status_code == 200
    data = res.json()
    item = next(i for i in data["items"] if i["id"] == rec.id)
    assert item["doc_opened"] is False
    assert item["doc_access_count"] == 0
    assert item["doc_download_count"] == 0

    # Query recipient history
    res_hist = client.get(f"/api/messaging/batch-email-activity/{rec.id}/history")
    assert res_hist.status_code == 200
    hist = res_hist.json()
    assert hist["doc_opened"] is False
    assert hist["doc_access_count"] == 0
    assert len(hist["document_events"]) == 0


def test_brevo_sync_reconciles_open_and_click_events(db_session):
    """Verify that sync_brevo_events parses Brevo events, updates recipient telemetry and avoids duplicate entries."""
    from app.messaging.brevo_sync import sync_brevo_events

    job = MessagingJob(
        id=str(uuid.uuid4()),
        channel="email",
        title="Sync Test Campaign",
        template_subject="Sync",
        template_body="Body",
        status="sent",
        total_recipients=1
    )
    db_session.add(job)

    test_msg_id = f"<test-{uuid.uuid4().hex[:8]}@brevo.com>"
    rec = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        raw_name="Sync Test Recipient",
        normalized_name="Sync Test Recipient",
        raw_email="synctest@example.com",
        normalized_email="synctest@example.com",
        provider_message_id=test_msg_id,
        submitted_at=datetime(2026, 11, 7, 11, 55, 0, tzinfo=timezone.utc),
        status="sent",
        open_count=0
    )
    db_session.add(rec)
    db_session.commit()

    mock_events = [
        {
            "email": "synctest@example.com",
            "date": "2026-11-07T12:00:00+00:00",
            "messageId": test_msg_id,
            "event": "delivered"
        },
        {
            "email": "synctest@example.com",
            "date": "2026-11-07T12:05:00+00:00",
            "messageId": test_msg_id,
            "event": "opened",
            "ip": "1.2.3.4"
        },
        {
            "email": "synctest@example.com",
            "date": "2026-11-07T12:06:00+00:00",
            "messageId": test_msg_id,
            "event": "clicks",
            "link": "http://localhost:8000/d/test",
            "ip": "1.2.3.4"
        }
    ]

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"events": mock_events}

    with patch("httpx.Client.get", return_value=mock_resp):
        res = sync_brevo_events(db_session, limit=10, email="synctest@example.com")
        assert res["success"] is True
        assert res["new_events"] == 3

    db_session.refresh(rec)
    assert rec.status == "delivered"
    assert rec.open_count >= 1
    assert rec.first_opened_at is not None

    # Verify idempotency on second run with identical events
    with patch("httpx.Client.get", return_value=mock_resp):
        res2 = sync_brevo_events(db_session, limit=10, email="synctest@example.com")
        assert res2["new_events"] == 0  # No duplicates created


def test_brevo_sync_ignores_old_open_with_unknown_message_id(db_session):
    """
    Recipient sent at T: an open event at T - 7 days with an unknown messageId must be ignored,
    while an open at T + 5 minutes with the matching messageId sets first_opened_at = T + 5m and open_count = 1.
    """
    from app.messaging.brevo_sync import sync_brevo_events

    send_t = datetime(2026, 12, 21, 10, 0, 0, tzinfo=timezone.utc)
    old_open_t = send_t - timedelta(days=7)
    real_open_t = send_t + timedelta(minutes=5)

    job = MessagingJob(
        id=str(uuid.uuid4()),
        channel="email",
        title="Guard Test Campaign",
        template_subject="Guard",
        template_body="Body",
        status="sent",
        total_recipients=1,
    )
    db_session.add(job)

    test_email = f"guard-{uuid.uuid4().hex[:8]}@example.com"
    real_msg_id = f"<real-{uuid.uuid4().hex[:8]}@brevo.com>"
    unknown_msg_id = f"<old-unknown-{uuid.uuid4().hex[:8]}@brevo.com>"

    rec = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        raw_name="Guard Client",
        normalized_name="Guard Client",
        raw_email=test_email,
        normalized_email=test_email,
        provider_message_id=real_msg_id,
        submitted_at=send_t,
        accepted_at=send_t,
        created_at=send_t,
        status="sent",
        open_count=0,
    )
    db_session.add(rec)
    db_session.commit()

    mock_events = [
        {
            "email": test_email,
            "date": old_open_t.isoformat(),
            "messageId": unknown_msg_id,
            "event": "opened",
            "ip": "1.2.3.4",
        },
        {
            "email": test_email,
            "date": real_open_t.isoformat(),
            "messageId": real_msg_id,
            "event": "opened",
            "ip": "1.2.3.4",
        },
    ]

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"events": mock_events}

    with patch("httpx.Client.get", return_value=mock_resp):
        res = sync_brevo_events(db_session, limit=10, email=test_email)
        assert res["success"] is True
        assert res["new_events"] == 1

    db_session.refresh(rec)
    first_opened = rec.first_opened_at
    assert first_opened is not None
    if first_opened.tzinfo is None:
        first_opened = first_opened.replace(tzinfo=timezone.utc)
    assert first_opened == real_open_t
    assert rec.open_count == 1

