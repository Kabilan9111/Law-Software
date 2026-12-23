import os
os.environ["DISABLE_SQLALCHEMY_CEXT"] = "1"
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.database import SessionLocal, init_db
from app.detector import detect_cases_in_pdf
from app.main import app
from app.models import DetectedCase, Document, PDFJob
from app.routes.pdf_jobs import process_pdf_split_task
from app.messaging.case_delivery import find_latest_case_document_for_client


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


def _create_dated_multicase_pdf(pdf_path: Path) -> None:
    doc = pymupdf.open()
    cases = [
        ("HDFC ARB - 101", "JERCY CAROLIN R", "14.12.2026_HDFC_ARB"),
        ("HDFC ARB - 102", "ARUN KUMAR S", "14.12.2026_HDFC_ARB"),
        ("HDFC ARB - 103", "MEENA KUMARI V", "14.12.2026_HDFC_ARB"),
    ]
    for marker, client_name, date_hdr in cases:
        p1 = doc.new_page()
        p1.insert_text(
            pymupdf.Point(50, 40),
            f"{date_hdr}   Date: 14-12-2026\n{marker}\nLEGAL ARBITRATION NOTICE\nTo,\n{client_name}\nChennai",
        )
        p2 = doc.new_page()
        p2.insert_text(
            pymupdf.Point(50, 40),
            f"{date_hdr}\nContinuation of notice for {client_name}.",
        )
    doc.save(str(pdf_path))
    doc.close()


def test_a_split_dated_filename_unique_sequences_and_client_names(db_session, tmp_path):
    """
    (a) Splitting a multi-case PDF whose filename/header contains '14.12.2026' produces
    unique case sequence numbers (never 14 from the date) and stores confident client names on Document.
    """
    pdf_path = tmp_path / "14.12.2026_HDFC_ARB.pdf"
    _create_dated_multicase_pdf(pdf_path)

    detected, total_pages = detect_cases_in_pdf(str(pdf_path))
    assert total_pages == 6
    assert len(detected) == 3
    seqs = [c["sequence_number"] for c in detected]
    assert seqs == [101, 102, 103]
    assert 14 not in seqs

    job = PDFJob(
        id=str(uuid.uuid4()),
        filename="14.12.2026_HDFC_ARB.pdf",
        file_size=pdf_path.stat().st_size,
        total_pages=total_pages,
        storage_path=str(pdf_path),
        status="ready_to_split",
    )
    db_session.add(job)
    db_session.flush()

    for c in detected:
        db_session.add(
            DetectedCase(
                job_id=job.id,
                case_reference=c["case_reference"],
                sequence_number=c["sequence_number"],
                start_page=c["start_page"],
                end_page=c["end_page"],
                total_pages=c["total_pages"],
                confidence_status="CONFIDENT",
                confidence_score=1.0,
                is_confirmed=True,
            )
        )
    db_session.commit()

    with patch("app.routes.pdf_jobs.storage.get_file_path", return_value=pdf_path), patch(
        "app.splitter.storage.save_file", side_effect=lambda data, rel: str((tmp_path / rel).parent.mkdir(parents=True, exist_ok=True) or (tmp_path / rel).write_bytes(data) and (tmp_path / rel))
    ):
        process_pdf_split_task(job.id)

    split_docs = (
        db_session.query(Document)
        .filter(Document.job_id == job.id)
        .order_by(Document.sequence_number.asc())
        .all()
    )
    assert len(split_docs) == 3
    assert [d.sequence_number for d in split_docs] == [101, 102, 103]
    assert [d.case_reference for d in split_docs] == ["JERCY CAROLIN R", "ARUN KUMAR S", "MEENA KUMARI V"]
    assert len({d.filename for d in split_docs}) == 3


def test_b_matching_returns_correct_split_document_per_client(db_session, tmp_path):
    """
    (b) find_latest_case_document_for_client returns each client's own split Document
    and never returns another client's document or an original combined PDF.
    """
    tag = uuid.uuid4().hex[:6]
    names = [f"Client One {tag}", f"Client Two {tag}"]
    docs_by_name = {}
    for idx, nm in enumerate(names, start=1):
        p = tmp_path / f"split_{idx}_{tag}.pdf"
        p.write_bytes(b"%PDF-1.4\n" + f"Notice for {nm}".encode("utf-8"))
        d = Document(
            id=str(uuid.uuid4()),
            job_id=f"job_{tag}",
            case_reference=nm,
            sequence_number=idx,
            start_page=1,
            end_page=1,
            page_count=1,
            filename=p.name,
            storage_key=str(p),
            document_type="split",
            created_at=datetime.now(timezone.utc),
        )
        db_session.add(d)
        docs_by_name[nm] = d
    db_session.commit()

    m1 = find_latest_case_document_for_client(db_session, client_name=names[0])
    m2 = find_latest_case_document_for_client(db_session, client_name=names[1])
    m_missing = find_latest_case_document_for_client(db_session, client_name=f"Unknown Person {tag}")

    assert m1 is not None and m1.id == docs_by_name[names[0]].id
    assert m2 is not None and m2.id == docs_by_name[names[1]].id
    assert m_missing is None


def test_c_preflight_100_recipients_completes_under_30s(client, db_session, tmp_path):
    """
    (c) Pre-flight verification for 100 recipients matches stored split Documents
    and completes well under 30 seconds without combined-PDF re-reading per row.
    """
    tag = uuid.uuid4().hex[:6]
    recipients_payload = []
    for i in range(1, 101):
        nm = f"Fast Client {tag} {i:03d}"
        p = tmp_path / f"fast_{tag}_{i}.pdf"
        p.write_bytes(b"%PDF-1.4\n" + b"0" * 128)
        db_session.add(
            Document(
                id=str(uuid.uuid4()),
                job_id=f"job_fast_{tag}",
                case_reference=nm,
                sequence_number=i,
                start_page=1,
                end_page=1,
                page_count=1,
                filename=p.name,
                storage_key=str(p),
                document_type="split",
                created_at=datetime.now(timezone.utc),
            )
        )
        recipients_payload.append({"row_index": i, "name": nm, "email": f"fast{i}.{tag}@example.com"})
    db_session.commit()

    t0 = time.monotonic()
    with patch("app.messaging.case_delivery.search_and_extract_from_combined_pdf") as mock_combined:
        res = client.post(
            "/api/messaging/preflight-documents",
            json={"channel": "email", "recipients": recipients_payload},
        )
        elapsed = time.monotonic() - t0
        mock_combined.assert_not_called()

    assert res.status_code == 200
    data = res.json()
    assert data["available_count"] == 100
    assert data["missing_count"] == 0
    assert elapsed < 30.0
