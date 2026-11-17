import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple, Dict
from sqlalchemy.orm import Session
from app.config import settings
from app.models import AccessToken, Document

def generate_secure_token(nbytes: int = 32) -> str:
    """Generates a cryptographically random, unguessable URL-safe access token (256-bit entropy)."""
    return secrets.token_urlsafe(nbytes)

def create_document_token(
    db: Session,
    document_id: str,
    expiry_hours: Optional[int] = None,
    recipient_id: Optional[str] = None
) -> AccessToken:
    """Creates a new unique secure access token for a document, optionally scoped to a recipient."""
    # Determine expiry
    hours = expiry_hours if expiry_hours is not None else settings.DEFAULT_TOKEN_EXPIRY_HOURS
    expires_at = None
    if hours and hours > 0:
        expires_at = datetime.now(timezone.utc) + timedelta(hours=hours)

    token_str = generate_secure_token(32)
    token_record = AccessToken(
        document_id=document_id,
        recipient_id=recipient_id,
        token=token_str,
        is_active=True,
        expires_at=expires_at,
        access_count=0,
        created_at=datetime.now(timezone.utc)
    )
    db.add(token_record)
    db.commit()
    db.refresh(token_record)
    return token_record

class AccessVerificationResult(tuple):
    def __new__(cls, doc: Optional[Document], error_code: Optional[str]):
        return super().__new__(cls, (doc, error_code))
    
    @property
    def id(self):
        return self[0].id if self[0] else None

    def __getattr__(self, name):
        if self[0] and hasattr(self[0], name):
            return getattr(self[0], name)
        raise AttributeError(f"'AccessVerificationResult' object has no attribute '{name}'")


def verify_access_token(db: Session, token_str: str) -> AccessVerificationResult:
    """
    Validates token authorization:
    Returns (document, None) if valid.
    Returns (None, error_code) where error_code is 'INVALID', 'REVOKED', or 'EXPIRED'.
    Supports both 2-tuple unpacking: `doc, err = verify_access_token(...)`
    and direct document attribute access: `verified_doc.id`.
    """
    clean_token = token_str.split("?")[0].strip() if token_str else ""
    token_record = db.query(AccessToken).filter(AccessToken.token == clean_token).first()
    if not token_record:
        return AccessVerificationResult(None, "INVALID")

    if not token_record.is_active:
        return AccessVerificationResult(None, "REVOKED")

    if token_record.expires_at:
        now = datetime.now(timezone.utc)
        # Ensure timezone-aware comparison
        exp = token_record.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if now > exp:
            return AccessVerificationResult(None, "EXPIRED")

    # Fetch corresponding document
    doc = db.query(Document).filter(Document.id == token_record.document_id).first()
    if not doc:
        return AccessVerificationResult(None, "INVALID")

    # Increment access counter
    token_record.access_count += 1
    db.commit()

    return AccessVerificationResult(doc, None)

def revoke_tokens_for_document(db: Session, document_id: str, reason: str = "Revoked by user") -> int:
    """Revokes all active access tokens for a specific document."""
    now = datetime.now(timezone.utc)
    tokens = db.query(AccessToken).filter(
        AccessToken.document_id == document_id,
        AccessToken.is_active == True
    ).all()

    revoked_count = 0
    for t in tokens:
        t.is_active = False
        t.revoked_at = now
        t.revoked_reason = reason
        revoked_count += 1

    db.commit()
    return revoked_count

def build_document_urls(token_str: str) -> Dict[str, str]:
    """Builds authorized URLs and clearly differentiates dev localhost from production URLs."""
    base = (getattr(settings, "PUBLIC_BASE_URL", None) or "https://lexflow-backend-m6wt.onrender.com").rstrip('/')
    return {
        "view_url": f"{base}/d/{token_str}",
        "download_url": f"{base}/d/{token_str}?download=1",
        "relative_view_url": f"/d/{token_str}",
        "environment": settings.APP_ENV
    }
