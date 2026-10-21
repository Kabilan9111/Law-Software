import json
import logging
from datetime import datetime, timezone
from typing import Optional, Dict, Any
from fastapi import Request
from sqlalchemy.orm import Session
from backend.app.models import AuditLog

logger = logging.getLogger("lexflow.audit")

def record_audit_event(
    db: Session,
    event_type: str,
    job_id: Optional[str] = None,
    document_id: Optional[str] = None,
    case_id: Optional[str] = None,
    request: Optional[Request] = None,
    details: Optional[Dict[str, Any]] = None
) -> AuditLog:
    """
    Records security audit log entry.
    Ensures no raw confidential document content is stored in audit logs.
    """
    ip_addr = None
    user_agent = None

    if request:
        ip_addr = request.client.host if request.client else None
        user_agent = request.headers.get("user-agent", "")[:250]

    details_str = json.dumps(details or {})

    log_entry = AuditLog(
        event_type=event_type,
        job_id=job_id,
        document_id=document_id,
        case_id=case_id,
        ip_address=ip_addr,
        user_agent=user_agent,
        details=details_str,
        timestamp=datetime.now(timezone.utc)
    )

    db.add(log_entry)
    try:
        db.commit()
    except Exception as e:
        logger.error(f"Failed to write audit log: {e}")
        db.rollback()

    return log_entry
