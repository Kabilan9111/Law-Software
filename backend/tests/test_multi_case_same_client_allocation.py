import os
os.environ["DISABLE_SQLALCHEMY_CEXT"] = "1"
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.database import SessionLocal, init_db
from app.main import app
from app.models import Document, MessagingRecipient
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


def _make_split_pdf(db, tmp_path: Path, client_name: str, notice_text: str, seq: int, filename: str) -> Document:
    pdf_path = tmp_path / filename
    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page()
    page.insert_text(pymupdf.Point(50, 50), notice_text)
    pdf_doc.save(str(pdf_path))
    pdf_doc.close()

    doc = Document(
        id=str(uuid.uuid4()),
        job_id=f"job_{uuid.uuid4().hex[:8]}",
        case_reference=client_name,
        sequence_number=seq,
        start_page=seq * 2 - 1,
        end_page=seq * 2,
        page_count=2,
        filename=filename,
        storage_key=str(pdf_path),
        document_type="split",
        created_at=datetime.now(timezone.utc),
    )
    db.add(doc)
    db.commit()
    return doc


def _upload_csv(client: TestClient, csv_text: str):
    res = client.post(
        "/api/messaging/upload",
        files={"file": ("multi_case.csv", csv_text.encode("utf-8"), "text/csv")},
    )
    assert res.status_code == 200
    return res.json()


def test_a_three_people_two_notices_each_match_by_row_number(client, db_session, tmp_path):
    """
    (a) Three people with two notices each (-73/-76, -12/-87, -72/-95) ->
    every row gets the exact notice whose reference ends with -<row_number>,
    and pre-flight matches MessagingRecipient.document_id + worker attachment.
    """
    tag = uuid.uuid4().hex[:6]
    elav = f"ELAVARASAN R {tag}"
    jercy = f"JERCY CAROLIN R {tag}"
    pandi = f"PANDI C {tag}"

    d12 = _make_split_pdf(db_session, tmp_path, jercy, f"HDFC/ARB-14.12.2026-12\nTo,\n{jercy}\nRs.501707.95", 12, f"notice_{tag}_12.pdf")
    d72 = _make_split_pdf(db_session, tmp_path, pandi, f"HDFC/ARB-14.12.2026-72\nTo,\n{pandi}\nRs.555628.31", 72, f"notice_{tag}_72.pdf")
    d73 = _make_split_pdf(db_session, tmp_path, elav, f"HDFC/ARB-14.12.2026-73\nTo,\n{elav}\nRs.746031.68", 73, f"notice_{tag}_73.pdf")
    d76 = _make_split_pdf(db_session, tmp_path, elav, f"HDFC/ARB-14.12.2026-76\nTo,\n{elav}\nRs.606609.57", 76, f"notice_{tag}_76.pdf")
    d87 = _make_split_pdf(db_session, tmp_path, jercy, f"HDFC/ARB-14.12.2026-87\nTo,\n{jercy}\nRs.752937.81", 87, f"notice_{tag}_87.pdf")
    d95 = _make_split_pdf(db_session, tmp_path, pandi, f"HDFC/ARB-14.12.2026-95\nTo,\n{pandi}\nRs.1417715.61", 95, f"notice_{tag}_95.pdf")

    # Build 95-row CSV where rows 12, 72, 73, 76, 87, 95 are the target rows
    lines = ["Name,Email"]
    row_specs = {
        12: (jercy, f"jercy.{tag}@example.com", d12.filename),
        72: (pandi, f"pandi.{tag}@example.com", d72.filename),
        73: (elav, f"elav.{tag}@example.com", d73.filename),
        76: (elav, f"elav.{tag}@example.com", d76.filename),
        87: (jercy, f"jercy.{tag}@example.com", d87.filename),
        95: (pandi, f"pandi.{tag}@example.com", d95.filename),
    }
    for r_idx in range(1, 96):
        if r_idx in row_specs:
            nm, em, _ = row_specs[r_idx]
            lines.append(f"{nm},{em}")
        else:
            lines.append(f"Filler {tag} {r_idx},filler{r_idx}.{tag}@example.com")

    up = _upload_csv(client, "\n".join(lines))
    selected = sorted(row_specs.keys())

    pre = client.post(
        "/api/messaging/preflight-documents",
        json={
            "channel": "email",
            "file_id": up["file_id"],
            "mapping": up["suggested_mapping"],
            "selected_row_indices": selected,
        },
    )
    assert pre.status_code == 200
    pre_data = pre.json()
    assert pre_data["available_count"] == 6
    assert pre_data["missing_count"] == 0
    for item in pre_data["items"]:
        assert item["document_filename"] == row_specs[item["row_index"]][2]

    with patch("app.routes.messaging.spawn_messaging_worker"), patch(
        "app.messaging.brevo_provider.BrevoEmailProvider.is_configured", return_value=True
    ):
        job_res = client.post(
            "/api/messaging/jobs",
            json={
                "title": f"MultiCase {tag}",
                "channel": "email",
                "file_id": up["file_id"],
                "mapping": up["suggested_mapping"],
                "subject": "Notice",
                "body": "Hello {{name}}",
                "selected_row_indices": selected,
                "require_case_pdf": True,
            },
        )
        assert job_res.status_code == 201
        job_id = job_res.json()["id"]

    recs = (
        db_session.query(MessagingRecipient)
        .filter(MessagingRecipient.job_id == job_id)
        .order_by(MessagingRecipient.row_index)
        .all()
    )
    assert [(r.row_index, r.document_filename) for r in recs] == [
        (r_idx, row_specs[r_idx][2]) for r_idx in selected
    ]

    with patch("app.messaging.worker.BrevoEmailProvider") as MockBrevo:
        inst = MockBrevo.return_value
        inst.is_configured.return_value = True
        inst.send_email.return_value = {"success": True, "message_id": f"<m-{tag}@brevo.com>", "status": "sent"}
        execute_messaging_job_sync(job_id)
        assert inst.send_email.call_count == 6
        attached_names = [call.kwargs["attachments"][0]["name"] for call in inst.send_email.call_args_list]
        assert attached_names == [row_specs[r_idx][2] for r_idx in selected]


def test_b_same_name_two_notices_no_matching_ref_allocated_in_order(client, db_session, tmp_path):
    """(b) Name with two notices and no matching ref -> two rows get different docs in case/page order."""
    tag = uuid.uuid4().hex[:6]
    nm = f"OrderPerson {tag}"
    d1 = _make_split_pdf(db_session, tmp_path, nm, f"HDFC/ARB-501\nTo,\n{nm}", 1, f"ord_{tag}_1.pdf")
    d2 = _make_split_pdf(db_session, tmp_path, nm, f"HDFC/ARB-502\nTo,\n{nm}", 2, f"ord_{tag}_2.pdf")

    csv_text = f"Name,Email\n{nm},ord.{tag}@example.com\n{nm},ord.{tag}@example.com\n"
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
    assert pre_data["available_count"] == 2
    assert pre_data["missing_count"] == 0
    assert [it["document_filename"] for it in pre_data["items"]] == [d1.filename, d2.filename]


def test_c_one_notice_two_rows_second_missing_and_skipped(client, db_session, tmp_path):
    """(c) Name with only one notice on two rows -> first gets it, second is missing in preflight and skipped."""
    tag = uuid.uuid4().hex[:6]
    nm = f"SingleDoc {tag}"
    d1 = _make_split_pdf(db_session, tmp_path, nm, f"HDFC/ARB-1\nTo,\n{nm}", 1, f"single_{tag}.pdf")

    csv_text = f"Name,Email\n{nm},one.{tag}@example.com\n{nm},one.{tag}@example.com\n"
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
    assert pre_data["items"][0]["document_filename"] == d1.filename
    assert pre_data["items"][1]["is_missing"] is True

    with patch("app.routes.messaging.spawn_messaging_worker"), patch(
        "app.messaging.brevo_provider.BrevoEmailProvider.is_configured", return_value=True
    ):
        job_res = client.post(
            "/api/messaging/jobs",
            json={
                "title": f"SingleSkip {tag}",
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
        inst.send_email.return_value = {"success": True, "message_id": f"<ms-{tag}@brevo.com>", "status": "sent"}
        execute_messaging_job_sync(job_id)
        assert inst.send_email.call_count == 1

    recs = db_session.query(MessagingRecipient).filter(MessagingRecipient.job_id == job_id).order_by(MessagingRecipient.row_index).all()
    assert recs[0].status == "sent"
    assert recs[1].status == "skipped"


def test_d_unique_names_unchanged(client, db_session, tmp_path):
    """(d) Unique names match their own documents cleanly."""
    tag = uuid.uuid4().hex[:6]
    n1 = f"UniqA {tag}"
    n2 = f"UniqB {tag}"
    da = _make_split_pdf(db_session, tmp_path, n1, f"To,\n{n1}", 1, f"ua_{tag}.pdf")
    db = _make_split_pdf(db_session, tmp_path, n2, f"To,\n{n2}", 2, f"ub_{tag}.pdf")

    csv_text = f"Name,Email\n{n1},ua.{tag}@example.com\n{n2},ub.{tag}@example.com\n"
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
    assert pre_data["available_count"] == 2
    assert pre_data["missing_count"] == 0
    assert [it["document_filename"] for it in pre_data["items"]] == [da.filename, db.filename]


def test_e_two_pass_out_of_order_batch_76_before_73_and_third_row_missing(client, db_session, tmp_path):
    """
    (e) Notices -73 and -76 where row 76 appears BEFORE row 73 in the batch,
    plus a third row with the same name and no ref match ->
    rows 76 and 73 each get their exact notice, third row is missing.
    """
    tag = uuid.uuid4().hex[:6]
    nm = f"OutOrder {tag}"
    d73 = _make_split_pdf(db_session, tmp_path, nm, f"HDFC/ARB-14.12.2026-73\nTo,\n{nm}", 73, f"oo_{tag}_73.pdf")
    d76 = _make_split_pdf(db_session, tmp_path, nm, f"HDFC/ARB-14.12.2026-76\nTo,\n{nm}", 76, f"oo_{tag}_76.pdf")

    # Request selected rows in order [76, 73, 5] via recipients payload (row 76 before row 73, plus row 5)
    pre = client.post(
        "/api/messaging/preflight-documents",
        json={
            "channel": "email",
            "recipients": [
                {"row_index": 76, "name": nm, "email": f"oo.{tag}@example.com"},
                {"row_index": 73, "name": nm, "email": f"oo.{tag}@example.com"},
                {"row_index": 5, "name": nm, "email": f"oo.{tag}@example.com"},
            ],
        },
    )
    assert pre.status_code == 200
    pre_data = pre.json()
    assert pre_data["available_count"] == 2
    assert pre_data["missing_count"] == 1
    by_row = {it["row_index"]: it for it in pre_data["items"]}
    assert by_row[76]["document_filename"] == d76.filename
    assert by_row[73]["document_filename"] == d73.filename
    assert by_row[5]["is_missing"] is True
