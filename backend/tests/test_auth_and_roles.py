import pytest
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.database import init_db
from backend.app.config import settings

client = TestClient(app)

@pytest.fixture(scope="module", autouse=True)
def setup_database():
    init_db()

# ==============================================================================
# 1. Login Authentication & Credential Verification Tests
# ==============================================================================

def test_admin_successful_login():
    """Verify that Admin credentials from configuration authenticate successfully."""
    response = client.post(
        "/api/auth/login",
        json={
            "username": settings.ADMIN_DEFAULT_USERNAME,
            "password": settings.ADMIN_DEFAULT_PASSWORD,
            "role": "admin"
        }
    )
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert "access_token" in data
    assert data["user"]["username"] == settings.ADMIN_DEFAULT_USERNAME
    assert data["user"]["role"] == "admin"
    assert data["redirect_url"] == "/dashboard"


def test_bank_successful_login():
    """Verify that Bank credentials from configuration authenticate successfully."""
    response = client.post(
        "/api/auth/login",
        json={
            "username": settings.BANK_DEFAULT_USERNAME,
            "password": settings.BANK_DEFAULT_PASSWORD,
            "role": "bank"
        }
    )
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert "access_token" in data
    assert data["user"]["username"] == settings.BANK_DEFAULT_USERNAME
    assert data["user"]["role"] == "bank"
    assert data["redirect_url"] == "/dashboard"


def test_invalid_password_rejected():
    """Verify that incorrect passwords are rejected with HTTP 401 Unauthorized."""
    response = client.post(
        "/api/auth/login",
        json={
            "username": settings.ADMIN_DEFAULT_USERNAME,
            "password": "incorrect_password_999",
            "role": "admin"
        }
    )
    assert response.status_code == 401
    assert "Invalid username or password" in response.json()["detail"]


def test_nonexistent_user_rejected():
    """Verify that non-existent accounts are rejected with HTTP 401 Unauthorized."""
    response = client.post(
        "/api/auth/login",
        json={
            "username": "unknown_user_account",
            "password": "any_password",
            "role": "admin"
        }
    )
    assert response.status_code == 401
    assert "Invalid username or password" in response.json()["detail"]


def test_role_mismatch_rejected():
    """Verify that credentials cannot be used to breach another role domain."""
    response = client.post(
        "/api/auth/login",
        json={
            "username": settings.BANK_DEFAULT_USERNAME,
            "password": settings.BANK_DEFAULT_PASSWORD,
            "role": "admin"
        }
    )
    assert response.status_code == 403
    assert "Access denied" in response.json()["detail"]


# ==============================================================================
# 2. Bank Role-Based Access Control & Restrictions (HTTP 403 Forbidden)
# ==============================================================================

def get_tokens():
    r_admin = client.post(
        "/api/auth/login",
        json={"username": settings.ADMIN_DEFAULT_USERNAME, "password": settings.ADMIN_DEFAULT_PASSWORD, "role": "admin"}
    )
    r_bank = client.post(
        "/api/auth/login",
        json={"username": settings.BANK_DEFAULT_USERNAME, "password": settings.BANK_DEFAULT_PASSWORD, "role": "bank"}
    )
    return r_admin.json()["access_token"], r_bank.json()["access_token"]


def test_bank_access_to_documents_vault_denied():
    """Verify Bank users cannot access Document Vault APIs."""
    _, bank_token = get_tokens()
    response = client.get(
        "/api/documents",
        headers={"Authorization": f"Bearer {bank_token}"}
    )
    assert response.status_code == 403
    assert "Bank users cannot access Admin modules" in response.json()["detail"]


def test_bank_access_to_storage_explorer_denied():
    """Verify Bank users cannot access AWS S3 Storage Explorer APIs."""
    _, bank_token = get_tokens()
    response = client.get(
        "/api/storage/s3/stats",
        headers={"Authorization": f"Bearer {bank_token}"}
    )
    assert response.status_code == 403
    assert "Bank users cannot access Admin modules" in response.json()["detail"]


def test_bank_access_to_audit_trail_denied():
    """Verify Bank users cannot access Security Audit Trail APIs."""
    _, bank_token = get_tokens()
    response = client.get(
        "/api/documents/security/audit-logs",
        headers={"Authorization": f"Bearer {bank_token}"}
    )
    assert response.status_code == 403
    assert "Bank users cannot access Admin modules" in response.json()["detail"]


def test_bank_access_to_campaign_dispatch_denied():
    """Verify Bank users cannot create or dispatch bulk messaging jobs."""
    _, bank_token = get_tokens()
    response = client.post(
        "/api/messaging/jobs",
        json={"title": "Unauthorized Bank Campaign", "channel": "email"},
        headers={"Authorization": f"Bearer {bank_token}"}
    )
    assert response.status_code == 403
    assert "Bank users cannot access Admin modules" in response.json()["detail"]


# ==============================================================================
# 3. Bank Allowed Sections & Live Data Verification (HTTP 200 OK)
# ==============================================================================

def test_bank_access_to_email_tracking_allowed():
    """Verify Bank users can access Email Tracking client ledger with live data."""
    _, bank_token = get_tokens()
    response = client.get(
        "/api/messaging/tracking/clients",
        headers={"Authorization": f"Bearer {bank_token}"}
    )
    assert response.status_code == 200
    data = response.json()
    assert "clients" in data
    assert "total_clients" in data


def test_bank_access_to_batch_processing_jobs_allowed():
    """Verify Bank users can access Batch Processing Jobs list with live data."""
    _, bank_token = get_tokens()
    response = client.get(
        "/api/messaging/jobs",
        headers={"Authorization": f"Bearer {bank_token}"}
    )
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_bank_access_to_batch_activity_telemetry_allowed():
    """Verify Bank users can access batch email activity and delivery status."""
    _, bank_token = get_tokens()
    response = client.get(
        "/api/messaging/batch-email-activity",
        headers={"Authorization": f"Bearer {bank_token}"}
    )
    assert response.status_code == 200
    data = response.json()
    assert "items" in data


# ==============================================================================
# 4. Admin Full Access Verification (HTTP 200 OK)
# ==============================================================================

def test_admin_full_access_to_all_modules():
    """Verify Admin users maintain complete access to all modules and APIs."""
    admin_token, _ = get_tokens()
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Document Vault
    doc_res = client.get("/api/documents", headers=headers)
    assert doc_res.status_code == 200

    # Storage Explorer
    storage_res = client.get("/api/storage/s3/stats", headers=headers)
    assert storage_res.status_code == 200

    # Audit Trail
    audit_res = client.get("/api/documents/security/audit-logs", headers=headers)
    assert audit_res.status_code == 200

    # Messaging Jobs
    jobs_res = client.get("/api/messaging/jobs", headers=headers)
    assert jobs_res.status_code == 200

    # Email Tracking
    tracking_res = client.get("/api/messaging/tracking/clients", headers=headers)
    assert tracking_res.status_code == 200
