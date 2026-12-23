import os
os.environ["DISABLE_SQLALCHEMY_CEXT"] = "1"
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.config import settings
from app.database import SessionLocal, init_db
from app.main import app
from app.models import Document, MessagingJob, MessagingRecipient
from app.messaging.spreadsheet import auto_guess_column_mapping, extract_and_validate_all_rows
from app.messaging.worker import execute_messaging_job_sync


@pytest.fixture(scope="module")
def client():
    init_db()
    with TestClient(app) as c:
        yield c


@pytest.fixture
def db_session():
    init_db()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _make_doc(db, tmp_path: Path, case_ref: str, filename: str) -> Document:
    pdf_path = tmp_path / filename
    pdf_path.write_bytes(b"%PDF-1.4\n" + b"0" * 512)
    doc = Document(
        id=str(uuid.uuid4()),
        job_id=f"job_{uuid.uuid4().hex[:8]}",
        case_reference=case_ref,
        sequence_number=1,
        start_page=1,
        end_page=1,
        page_count=1,
        filename=filename,
        storage_key=str(pdf_path),
        created_at=datetime.now(timezone.utc),
    )
    db.add(doc)
    db.commit()
    return doc


def _upload_csv(client: TestClient, csv_text: str):
    res = client.post(
        "/api/messaging/upload",
        files={"file": ("dups.csv", csv_text.encode("utf-8"), "text/csv")},
    )
    assert res.status_code == 200
    return res.json()


def test_duplicate_email_different_names_different_docs_both_eligible(client, db_session, tmp_path):
    """(a) Same email, different names, different docs -> both eligible."""
    tag = uuid.uuid4().hex[:6]
    name1 = f"DupAlpha {tag}"
    name2 = f"DupBeta {tag}"
    _make_doc(db_session, tmp_path, name1, f"{name1}.pdf")
    _make_doc(db_session, tmp_path, name2, f"{name2}.pdf")

    csv_text = f"Name,Email\n{name1},shared.{tag}@example.com\n{name2},shared.{tag}@example.com\n"
    up = _upload_csv(client, csv_text)
    val = client.post(
        "/api/messaging/validate",
        json={"file_id": up["file_id"], "mapping": up["suggested_mapping"]},
    )
    assert val.status_code == 200
    data = val.json()
    assert data["valid_email_count"] == 2
    assert data["duplicate_email_count"] == 1
    recs = data["all_records"]
    assert recs[0]["is_valid_email"] is True
    assert recs[1]["is_valid_email"] is True
    assert recs[1]["is_duplicate_email"] is True
    assert "also on row 1" in (recs[1]["email_skip_reason"] or "")


def test_duplicate_email_same_name_different_case_refs_both_eligible(client, db_session, tmp_path):
    """(b) Same email, same name, different case numbers, different docs -> both eligible."""
    tag = uuid.uuid4().hex[:6]
    shared_name = f"SameClient {tag}"
    case1 = f"CASE-{tag}-101"
    case2 = f"CASE-{tag}-202"
    _make_doc(db_session, tmp_path, case1, f"{case1}.pdf")
    _make_doc(db_session, tmp_path, case2, f"{case2}.pdf")

    csv_text = (
        f"Name,Email,Case No\n"
        f"{shared_name},same.{tag}@example.com,{case1}\n"
        f"{shared_name},same.{tag}@example.com,{case2}\n"
    )
    up = _upload_csv(client, csv_text)
    assert up["suggested_mapping"]["case_ref_col"] == "Case No"

    val = client.post(
        "/api/messaging/validate",
        json={"file_id": up["file_id"], "mapping": up["suggested_mapping"]},
    )
    assert val.status_code == 200
    data = val.json()
    assert data["valid_email_count"] == 2
    recs = data["all_records"]
    assert recs[0]["is_valid_email"] is True
    assert recs[1]["is_valid_email"] is True
    assert recs[1]["is_duplicate_email"] is True


def test_duplicate_email_second_row_no_doc_ineligible(client, db_session, tmp_path):
    """(c) Same email, second row has no doc -> second ineligible."""
    tag = uuid.uuid4().hex[:6]
    name1 = f"HasDoc {tag}"
    name2 = f"NoDoc {tag}"
    _make_doc(db_session, tmp_path, name1, f"{name1}.pdf")

    csv_text = f"Name,Email\n{name1},nodoc.{tag}@example.com\n{name2},nodoc.{tag}@example.com\n"
    up = _upload_csv(client, csv_text)
    val = client.post(
        "/api/messaging/validate",
        json={"file_id": up["file_id"], "mapping": up["suggested_mapping"]},
    )
    assert val.status_code == 200
    data = val.json()
    assert data["valid_email_count"] == 1
    recs = data["all_records"]
    assert recs[0]["is_valid_email"] is True
    assert recs[1]["is_valid_email"] is False
    assert recs[1]["email_skip_reason"] == "Duplicate email – no separate case document found"


def test_duplicate_email_same_doc_second_ineligible_and_worker_skips(client, db_session, tmp_path):
    """(d) Same email, both rows get the same doc -> second ineligible in validate and skipped by worker guard."""
    tag = uuid.uuid4().hex[:6]
    shared_name = f"SameDocClient {tag}"
    doc = _make_doc(db_session, tmp_path, shared_name, f"{shared_name}.pdf")

    csv_text = f"Name,Email\n{shared_name},samedoc.{tag}@example.com\n{shared_name},samedoc.{tag}@example.com\n"
    up = _upload_csv(client, csv_text)
    val = client.post(
        "/api/messaging/validate",
        json={"file_id": up["file_id"], "mapping": up["suggested_mapping"]},
    )
    assert val.status_code == 200
    data = val.json()
    assert data["valid_email_count"] == 1
    recs = data["all_records"]
    assert recs[0]["is_valid_email"] is True
    assert recs[1]["is_valid_email"] is False
    assert recs[1]["email_skip_reason"] == "Duplicate email – same case document as row 1"

    # Also verify worker server-side guard skips second row with same doc.id
    job = MessagingJob(
        id=str(uuid.uuid4()),
        title="Worker Dup Guard",
        channel="email",
        status="queued",
        total_recipients=2,
        valid_recipients=2,
        template_subject="Notice",
        template_body="Body",
    )
    db_session.add(job)
    r1 = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        row_index=1,
        raw_name=shared_name,
        normalized_name=shared_name,
        normalized_email=f"samedoc.{tag}@example.com",
        personalized_subject="Notice",
        personalized_body="Body",
        status="pending",
        is_valid_for_channel=True,
        document_id=doc.id,
    )
    r2 = MessagingRecipient(
        id=str(uuid.uuid4()),
        job_id=job.id,
        row_index=2,
        raw_name=shared_name,
        normalized_name=shared_name,
        normalized_email=f"samedoc.{tag}@example.com",
        personalized_subject="Notice",
        personalized_body="Body",
        status="pending",
        is_valid_for_channel=True,
        document_id=doc.id,
    )
    db_session.add_all([r1, r2])
    db_session.commit()

    with patch("app.messaging.worker.BrevoEmailProvider") as MockBrevo:
        inst = MockBrevo.return_value
        inst.is_configured.return_value = True
        inst.send_email.return_value = {"success": True, "message_id": f"<m-{tag}@brevo.com>", "status": "sent"}
        execute_messaging_job_sync(job.id)
        assert inst.send_email.call_count == 1

    db_session.refresh(r1)
    db_session.refresh(r2)
    assert r1.status == "sent"
    assert r2.status == "skipped"
    assert r2.skip_reason == "Duplicate email – same case document as row 1"


def test_unique_emails_unchanged_no_extra_doc_lookup(client):
    """(e) Unique emails unchanged and trigger zero document lookups during validation."""
    tag = uuid.uuid4().hex[:6]
    csv_text = f"Name,Email\nUnique One,u1.{tag}@example.com\nUnique Two,u2.{tag}@example.com\n"
    up = _upload_csv(client, csv_text)
    with patch("app.routes.messaging.find_latest_case_document_for_client") as mock_lookup:
        val = client.post(
            "/api/messaging/validate",
            json={"file_id": up["file_id"], "mapping": up["suggested_mapping"]},
        )
        assert val.status_code == 200
        mock_lookup.assert_not_called()
    data = val.json()
    assert data["valid_email_count"] == 2
    assert data["duplicate_email_count"] == 0
