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

from app.database import SessionLocal, init_db
from app.main import app
from app.models import Document, MessagingJob, MessagingRecipient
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


def test_a_same_email_different_docs_both_selectable_and_sent(client, db_session, tmp_path):
    """(a) Same email, different docs -> both selectable/pre-ticked, second has amber badge text, both sent."""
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
    recs = val.json()["all_records"]
    assert recs[0]["is_valid_email"] is True
    assert recs[0]["is_duplicate_email"] is False
    assert recs[1]["is_valid_email"] is True
    assert recs[1]["is_duplicate_email"] is True
    assert recs[1]["email_skip_reason"] == "Duplicate – also on row 1"

    pre = client.post(
        "/api/messaging/preflight-documents",
        json={
            "channel": "email",
            "file_id": up["file_id"],
            "mapping": up["suggested_mapping"],
            "selected_row_indices": [1, 2],
        },
    )
    assert pre.status_code == 200
    pre_data = pre.json()
    assert pre_data["available_count"] == 2
    assert pre_data["missing_count"] == 0

    with patch("app.routes.messaging.spawn_messaging_worker"), patch(
        "app.messaging.brevo_provider.BrevoEmailProvider.is_configured", return_value=True
    ):
        job_res = client.post(
            "/api/messaging/jobs",
            json={
                "title": f"DupSend {tag}",
                "channel": "email",
                "file_id": up["file_id"],
                "mapping": up["suggested_mapping"],
                "subject": "Notice",
                "body": "Hello {{name}}",
                "selected_row_indices": [1, 2],
                "require_case_pdf": True,
            },
        )
        assert job_res.status_code == 201
        job_id = job_res.json()["id"]

    with patch("app.messaging.worker.BrevoEmailProvider") as MockBrevo:
        inst = MockBrevo.return_value
        inst.is_configured.return_value = True
        inst.send_email.return_value = {"success": True, "message_id": f"<m-{tag}@brevo.com>", "status": "sent"}
        execute_messaging_job_sync(job_id)
        assert inst.send_email.call_count == 2

    sent_recs = db_session.query(MessagingRecipient).filter(MessagingRecipient.job_id == job_id).order_by(MessagingRecipient.row_index).all()
    assert [r.status for r in sent_recs] == ["sent", "sent"]


def test_b_same_email_second_row_no_doc_preflight_lists_and_worker_skips(client, db_session, tmp_path):
    """(b) Same email, second row has no doc -> both selectable, pre-flight lists second row, second skipped on dispatch."""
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
    recs = val.json()["all_records"]
    assert recs[0]["is_valid_email"] is True
    assert recs[1]["is_valid_email"] is True

    pre = client.post(
        "/api/messaging/preflight-documents",
        json={
            "channel": "email",
            "file_id": up["file_id"],
            "mapping": up["suggested_mapping"],
            "selected_row_indices": [1, 2],
        },
    )
    assert pre.status_code == 200
    pre_data = pre.json()
    assert pre_data["available_count"] == 1
    assert pre_data["missing_count"] == 1
    assert pre_data["items"][1]["is_missing"] is True
    assert pre_data["items"][1]["row_index"] == 2

    with patch("app.routes.messaging.spawn_messaging_worker"), patch(
        "app.messaging.brevo_provider.BrevoEmailProvider.is_configured", return_value=True
    ):
        job_res = client.post(
            "/api/messaging/jobs",
            json={
                "title": f"DupNoDoc {tag}",
                "channel": "email",
                "file_id": up["file_id"],
                "mapping": up["suggested_mapping"],
                "subject": "Notice",
                "body": "Hello {{name}}",
                "selected_row_indices": [1, 2],
                "require_case_pdf": True,
            },
        )
        assert job_res.status_code == 201
        job_id = job_res.json()["id"]

    with patch("app.messaging.worker.BrevoEmailProvider") as MockBrevo:
        inst = MockBrevo.return_value
        inst.is_configured.return_value = True
        inst.send_email.return_value = {"success": True, "message_id": f"<m2-{tag}@brevo.com>", "status": "sent"}
        execute_messaging_job_sync(job_id)
        assert inst.send_email.call_count == 1

    sent_recs = db_session.query(MessagingRecipient).filter(MessagingRecipient.job_id == job_id).order_by(MessagingRecipient.row_index).all()
    assert sent_recs[0].status == "sent"
    assert sent_recs[1].status == "skipped"


def test_c_same_email_same_doc_preflight_lists_second_and_worker_skips(client, db_session, tmp_path):
    """(c) Same email, both rows resolve to the same doc -> pre-flight lists second row, second skipped."""
    tag = uuid.uuid4().hex[:6]
    shared_name = f"SameDocClient {tag}"
    _make_doc(db_session, tmp_path, shared_name, f"{shared_name}.pdf")

    csv_text = f"Name,Email\n{shared_name},samedoc.{tag}@example.com\n{shared_name},samedoc.{tag}@example.com\n"
    up = _upload_csv(client, csv_text)

    pre = client.post(
        "/api/messaging/preflight-documents",
        json={
            "channel": "email",
            "file_id": up["file_id"],
            "mapping": up["suggested_mapping"],
            "selected_row_indices": [1, 2],
        },
    )
    assert pre.status_code == 200
    pre_data = pre.json()
    assert pre_data["available_count"] == 1
    assert pre_data["missing_count"] == 1
    assert pre_data["items"][1]["is_missing"] is True
    assert "only the row 1 document exists" in pre_data["items"][1]["status_note"]

    with patch("app.routes.messaging.spawn_messaging_worker"), patch(
        "app.messaging.brevo_provider.BrevoEmailProvider.is_configured", return_value=True
    ):
        job_res = client.post(
            "/api/messaging/jobs",
            json={
                "title": f"DupSameDoc {tag}",
                "channel": "email",
                "file_id": up["file_id"],
                "mapping": up["suggested_mapping"],
                "subject": "Notice",
                "body": "Hello {{name}}",
                "selected_row_indices": [1, 2],
                "require_case_pdf": True,
            },
        )
        assert job_res.status_code == 201
        job_id = job_res.json()["id"]

    with patch("app.messaging.worker.BrevoEmailProvider") as MockBrevo:
        inst = MockBrevo.return_value
        inst.is_configured.return_value = True
        inst.send_email.return_value = {"success": True, "message_id": f"<m3-{tag}@brevo.com>", "status": "sent"}
        execute_messaging_job_sync(job_id)
        assert inst.send_email.call_count == 1

    sent_recs = db_session.query(MessagingRecipient).filter(MessagingRecipient.job_id == job_id).order_by(MessagingRecipient.row_index).all()
    assert sent_recs[0].status == "sent"
    assert sent_recs[1].status == "skipped"
    assert "only the row 1 document exists" in (sent_recs[1].skip_reason or "")


def test_d_unticked_duplicate_not_checked_not_listed_not_sent(client, db_session, tmp_path):
    """(d) Unticked duplicate -> not checked in pre-flight, not listed, not sent."""
    tag = uuid.uuid4().hex[:6]
    name1 = f"FirstOnly {tag}"
    name2 = f"UntickedDup {tag}"
    _make_doc(db_session, tmp_path, name1, f"{name1}.pdf")

    csv_text = f"Name,Email\n{name1},untick.{tag}@example.com\n{name2},untick.{tag}@example.com\n"
    up = _upload_csv(client, csv_text)

    pre = client.post(
        "/api/messaging/preflight-documents",
        json={
            "channel": "email",
            "file_id": up["file_id"],
            "mapping": up["suggested_mapping"],
            "selected_row_indices": [1],
        },
    )
    assert pre.status_code == 200
    pre_data = pre.json()
    assert pre_data["total_selected"] == 1
    assert pre_data["available_count"] == 1
    assert pre_data["missing_count"] == 0

    with patch("app.routes.messaging.spawn_messaging_worker"), patch(
        "app.messaging.brevo_provider.BrevoEmailProvider.is_configured", return_value=True
    ):
        job_res = client.post(
            "/api/messaging/jobs",
            json={
                "title": f"UntickedDup {tag}",
                "channel": "email",
                "file_id": up["file_id"],
                "mapping": up["suggested_mapping"],
                "subject": "Notice",
                "body": "Hello {{name}}",
                "selected_row_indices": [1],
                "require_case_pdf": True,
            },
        )
        assert job_res.status_code == 201
        job_id = job_res.json()["id"]

    with patch("app.messaging.worker.BrevoEmailProvider") as MockBrevo:
        inst = MockBrevo.return_value
        inst.is_configured.return_value = True
        inst.send_email.return_value = {"success": True, "message_id": f"<m4-{tag}@brevo.com>", "status": "sent"}
        execute_messaging_job_sync(job_id)
        assert inst.send_email.call_count == 1

    sent_recs = db_session.query(MessagingRecipient).filter(MessagingRecipient.job_id == job_id).all()
    assert len(sent_recs) == 1
    assert sent_recs[0].row_index == 1


def test_e_unique_emails_unchanged(client):
    """(e) Unique emails remain eligible with no duplicate flags."""
    tag = uuid.uuid4().hex[:6]
    csv_text = f"Name,Email\nUnique One,u1.{tag}@example.com\nUnique Two,u2.{tag}@example.com\n"
    up = _upload_csv(client, csv_text)
    val = client.post(
        "/api/messaging/validate",
        json={"file_id": up["file_id"], "mapping": up["suggested_mapping"]},
    )
    assert val.status_code == 200
    data = val.json()
    assert data["valid_email_count"] == 2
    assert data["duplicate_email_count"] == 0
    assert all(r["is_valid_email"] is True and r["is_duplicate_email"] is False for r in data["all_records"])


def test_f_first_occurrence_never_flagged_duplicate(client):
    """(f) First occurrence of a repeated email is never flagged is_duplicate_email=True."""
    tag = uuid.uuid4().hex[:6]
    csv_text = (
        f"Name,Email\n"
        f"Row One,rep.{tag}@example.com\n"
        f"Row Two,rep.{tag}@example.com\n"
        f"Row Three,rep.{tag}@example.com\n"
    )
    up = _upload_csv(client, csv_text)
    val = client.post(
        "/api/messaging/validate",
        json={"file_id": up["file_id"], "mapping": up["suggested_mapping"]},
    )
    assert val.status_code == 200
    recs = val.json()["all_records"]
    assert recs[0]["is_duplicate_email"] is False
    assert recs[0]["email_skip_reason"] is None
    assert recs[1]["is_duplicate_email"] is True
    assert recs[2]["is_duplicate_email"] is True
