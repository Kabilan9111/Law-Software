import pytest
from backend.app.database import SessionLocal
from backend.app.messaging.suppression import (
    add_email_suppression,
    is_email_suppressed,
    remove_email_suppression,
    list_suppressed_emails
)
from backend.app.messaging.email_builder import build_legal_transactional_email


def test_suppression_lifecycle():
    db = SessionLocal()
    test_email = "spam-reporter@example.com"
    try:
        # 1. Clean if exists
        remove_email_suppression(db, test_email)

        # 2. Check not suppressed
        is_supp, reason = is_email_suppressed(db, test_email)
        assert is_supp is False
        assert reason is None

        # 3. Add suppression
        ok = add_email_suppression(db, test_email, reason="spam_complaint", source="test", details="User clicked report spam")
        assert ok is True

        # 4. Verify suppressed
        is_supp, reason = is_email_suppressed(db, test_email)
        assert is_supp is True
        assert reason == "spam_complaint"

        # 5. List
        supp_list = list_suppressed_emails(db, limit=50)
        found = any(s["email"] == test_email for s in supp_list)
        assert found is True

        # 6. Remove suppression
        rem = remove_email_suppression(db, test_email)
        assert rem is True
        is_supp_after, _ = is_email_suppressed(db, test_email)
        assert is_supp_after is False

    finally:
        remove_email_suppression(db, test_email)
        db.close()


def test_email_builder_structure():
    html_out, text_out = build_legal_transactional_email(
        subject="Notice: Hearing Schedule",
        body_text="Dear Client,\n\nPlease attend court tomorrow at 10 AM.",
        client_name="Test Client",
        doc_filename="notice.pdf",
        view_url="https://lexflow.legal/view/test-token",
        pixel_url="https://lexflow.legal/pixel/123.gif",
        firm_name="GGS Associates",
        firm_address="High Court Chambers",
        support_email="support@lexflow.legal"
    )

    # HTML structural checks
    assert "<!DOCTYPE html" in html_out
    assert "xmlns=\"http://www.w3.org/1999/xhtml\"" in html_out
    assert "GGS Associates" in html_out
    assert "ATTORNEY-CLIENT PRIVILEGED" in html_out
    assert "notice.pdf" in html_out
    assert "https://lexflow.legal/view/test-token" in html_out
    assert "display:none;border" not in html_out  # Deliverability safe pixel
    assert "Dear Client" in html_out

    # Plain-text counterpart checks
    assert "CONFIDENTIAL LEGAL DOCUMENT ATTACHED" in text_out
    assert "https://lexflow.legal/view/test-token" in text_out
    assert "ATTORNEY-CLIENT" in text_out or "CONFIDENTIALITY NOTICE" in text_out

