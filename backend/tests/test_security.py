import uuid
from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.database import Base
from backend.app.models import Document, AccessToken
from backend.app.security import (
    generate_secure_token,
    create_document_token,
    verify_access_token,
    revoke_tokens_for_document
)

# Test in-memory SQLite database
TEST_DB_URL = "sqlite:///:memory:"
test_engine = create_engine(TEST_DB_URL, connect_args={"check_same_thread": False})
TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

@pytest.fixture(autouse=True)
def setup_test_db():
    Base.metadata.create_all(bind=test_engine)
    yield
    Base.metadata.drop_all(bind=test_engine)

def test_token_cryptographic_entropy():
    t1 = generate_secure_token(32)
    t2 = generate_secure_token(32)
    assert len(t1) >= 40
    assert len(t2) >= 40
    assert t1 != t2

def test_token_isolation():
    """
    Scenario 12: Verification that one document's access token cannot retrieve another document.
    """
    db = TestSessionLocal()
    try:
        # Create Document A
        doc_a = Document(
            id=str(uuid.uuid4()),
            job_id="job_1",
            case_reference="REF_A",
            sequence_number=1,
            start_page=1,
            end_page=3,
            page_count=3,
            filename="doc_a.pdf",
            storage_key="split_cases/job_1/doc_a.pdf"
        )
        # Create Document B
        doc_b = Document(
            id=str(uuid.uuid4()),
            job_id="job_1",
            case_reference="REF_B",
            sequence_number=2,
            start_page=4,
            end_page=6,
            page_count=3,
            filename="doc_b.pdf",
            storage_key="split_cases/job_1/doc_b.pdf"
        )
        db.add_all([doc_a, doc_b])
        db.commit()

        # Generate token for Doc A
        tok_a = create_document_token(db, doc_a.id)
        # Generate token for Doc B
        tok_b = create_document_token(db, doc_b.id)

        # Token A must retrieve Doc A and never Doc B
        retrieved_a, err_a = verify_access_token(db, tok_a.token)
        assert err_a is None
        assert retrieved_a.id == doc_a.id
        assert retrieved_a.id != doc_b.id

        # Token B must retrieve Doc B and never Doc A
        retrieved_b, err_b = verify_access_token(db, tok_b.token)
        assert err_b is None
        assert retrieved_b.id == doc_b.id
        assert retrieved_b.id != doc_a.id

    finally:
        db.close()

def test_expired_and_revoked_token_behavior():
    """
    Scenario 13: Expired and revoked link behavior.
    """
    db = TestSessionLocal()
    try:
        doc = Document(
            id=str(uuid.uuid4()),
            job_id="job_2",
            case_reference="REF_EXP",
            sequence_number=10,
            start_page=1,
            end_page=2,
            page_count=2,
            filename="exp.pdf",
            storage_key="split_cases/job_2/exp.pdf"
        )
        db.add(doc)
        db.commit()

        # 1. Normal active token
        tok_active = create_document_token(db, doc.id, expiry_hours=24)
        doc_res, err = verify_access_token(db, tok_active.token)
        assert err is None
        assert doc_res is not None

        # 2. Revoke token
        revoke_tokens_for_document(db, doc.id, reason="Legal hold expired")
        doc_revoked, err_rev = verify_access_token(db, tok_active.token)
        assert doc_revoked is None
        assert err_rev == "REVOKED"

        # 3. Expired token
        past_time = datetime.now(timezone.utc) - timedelta(hours=2)
        expired_token_record = AccessToken(
            document_id=doc.id,
            token="expired_token_sample_1234567890",
            is_active=True,
            expires_at=past_time
        )
        db.add(expired_token_record)
        db.commit()

        doc_exp, err_exp = verify_access_token(db, expired_token_record.token)
        assert doc_exp is None
        assert err_exp == "EXPIRED"

        # 4. Bogus / non-existent token
        doc_bogus, err_bogus = verify_access_token(db, "completely_fake_token")
        assert doc_bogus is None
        assert err_bogus == "INVALID"

    finally:
        db.close()
