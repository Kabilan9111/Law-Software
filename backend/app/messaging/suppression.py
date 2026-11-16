import logging
from typing import Optional, Tuple, List, Dict, Any
from sqlalchemy.orm import Session
from sqlalchemy import desc

from backend.app.models import EmailSuppression, utc_now

logger = logging.getLogger("lexflow.messaging.suppression")


def normalize_email(email: Optional[str]) -> str:
    """Normalizes an email address for consistent suppression matching."""
    if not email:
        return ""
    return email.strip().lower()


def is_email_suppressed(db: Session, email: str) -> Tuple[bool, Optional[str]]:
    """
    Checks if a recipient email is on the suppression list.
    Returns (is_suppressed, reason).
    Prevents damaging sender domain reputation by blocking sends to hard bounces,
    spam complainants, or invalid mailboxes.
    """
    clean_email = normalize_email(email)
    if not clean_email:
        return False, None

    record = db.query(EmailSuppression).filter(
        EmailSuppression.email == clean_email
    ).first()

    if record:
        return True, record.reason

    return False, None


def add_email_suppression(
    db: Session,
    email: str,
    reason: str,
    source: str = "system",
    details: Optional[str] = None
) -> bool:
    """
    Adds an email address to the suppression list idempotently.
    Reasons: 'hard_bounce', 'soft_bounce_max', 'spam_complaint', 'unsubscribed', 'manual_block'.
    """
    clean_email = normalize_email(email)
    if not clean_email:
        return False

    existing = db.query(EmailSuppression).filter(
        EmailSuppression.email == clean_email
    ).first()

    if existing:
        existing.reason = reason
        existing.source = source
        if details:
            existing.details = details
        db.commit()
        logger.info(f"Updated email suppression for {clean_email} ({reason})")
        return True

    new_suppression = EmailSuppression(
        email=clean_email,
        reason=reason,
        source=source,
        details=details,
        created_at=utc_now()
    )
    db.add(new_suppression)
    try:
        db.commit()
        logger.info(f"Added email suppression for {clean_email} ({reason})")
        return True
    except Exception as ex:
        db.rollback()
        logger.error(f"Failed to record email suppression for {clean_email}: {ex}")
        return False


def remove_email_suppression(db: Session, email: str) -> bool:
    """Removes an email from the suppression list (e.g. after manual review)."""
    clean_email = normalize_email(email)
    if not clean_email:
        return False

    record = db.query(EmailSuppression).filter(
        EmailSuppression.email == clean_email
    ).first()

    if record:
        db.delete(record)
        db.commit()
        logger.info(f"Removed suppression for {clean_email}")
        return True

    return False


def list_suppressed_emails(db: Session, limit: int = 100) -> List[Dict[str, Any]]:
    """Returns a list of all currently suppressed email addresses."""
    records = db.query(EmailSuppression).order_by(
        desc(EmailSuppression.created_at)
    ).limit(limit).all()

    return [
        {
            "id": r.id,
            "email": r.email,
            "reason": r.reason,
            "source": r.source,
            "details": r.details,
            "created_at": r.created_at.isoformat() if r.created_at else None
        }
        for r in records
    ]

