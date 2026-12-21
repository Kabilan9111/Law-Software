import logging
import json
import uuid
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, Optional, List, Set
import httpx
from sqlalchemy.orm import Session
from sqlalchemy import desc

from app.config import settings
from app.models import MessagingRecipient, MessagingJob, EmailDeliveryEvent, utc_now
from app.messaging.suppression import add_email_suppression
from app.messaging.dynamodb_tracking import dynamodb_tracking

logger = logging.getLogger("lexflow.messaging.brevo_sync")
BREVO_EVENTS_API = "https://api.brevo.com/v3/smtp/statistics/events"


def _to_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _send_time(recipient: MessagingRecipient) -> Optional[datetime]:
    """Returns the earliest available send/creation timestamp (UTC-aware) for a recipient."""
    candidates = [
        _to_utc(recipient.submitted_at),
        _to_utc(recipient.accepted_at),
        _to_utc(recipient.created_at),
    ]
    valid = [c for c in candidates if c is not None]
    return min(valid) if valid else None


def parse_brevo_timestamp(ts_val: Any) -> datetime:
    """Parses timestamps returned by Brevo API (ISO string, float, or epoch int) into UTC datetime."""
    if isinstance(ts_val, (int, float)):
        # Epoch timestamp
        return datetime.fromtimestamp(ts_val / (1000 if ts_val > 1e11 else 1), timezone.utc)
    elif isinstance(ts_val, str) and ts_val.strip():
        try:
            # Handle format with timezone or space separator: '2026-11-07T13:43:00.311+05:30'
            dt = datetime.fromisoformat(ts_val.strip().replace(" ", "T"))
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            return utc_now()
    return utc_now()


def sync_brevo_events(db: Session, limit: int = 100, email: Optional[str] = None) -> Dict[str, Any]:
    """
    Pulls genuine transactional email delivery, open, and click events from the Brevo API.
    Reconciles events against database recipients idempotently.
    Enables tracking even in local/development environments where incoming webhooks cannot reach localhost.
    """
    settings.reload_env()
    api_key = (settings.BREVO_API_KEY or "").strip()
    if not api_key or api_key.startswith("your_") or len(api_key) < 10:
        return {"success": False, "reason": "Brevo API key not configured", "synced": 0}

    headers = {
        "api-key": api_key,
        "accept": "application/json"
    }
    params: Dict[str, Any] = {
        "limit": min(limit, 100),
        "sort": "desc"
    }
    if email:
        params["email"] = email.strip().lower()

    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(BREVO_EVENTS_API, headers=headers, params=params)
            if resp.status_code != 200:
                logger.warning(f"Brevo events API returned status {resp.status_code}: {resp.text[:200]}")
                return {"success": False, "status_code": resp.status_code, "synced": 0}

            data = resp.json()
            events = data.get("events", [])
    except Exception as ex:
        logger.error(f"Failed to fetch events from Brevo API: {ex}")
        return {"success": False, "error": str(ex), "synced": 0}

    new_events_count = 0
    updated_recipients: Set[str] = set()

    for item in events:
        event_name = (item.get("event") or "").strip().lower()
        msg_id_raw = (item.get("messageId") or item.get("message-id") or item.get("msg_id") or "").strip()
        recipient_email = (item.get("email") or "").strip().lower()
        event_ts = parse_brevo_timestamp(item.get("date") or item.get("ts"))

        # Strip brackets if present
        bare_msg_id = msg_id_raw.strip("<>") if msg_id_raw else None
        bracket_msg_id = f"<{bare_msg_id}>" if bare_msg_id else None

        recipient = None
        if bare_msg_id:
            recipient = db.query(MessagingRecipient).filter(
                (MessagingRecipient.provider_message_id == bare_msg_id) |
                (MessagingRecipient.provider_message_id == bracket_msg_id)
            ).first()
            if not recipient:
                ddb_rid = dynamodb_tracking.find_recipient_id_by_message_id(bare_msg_id)
                if ddb_rid:
                    recipient = db.query(MessagingRecipient).filter(MessagingRecipient.id == ddb_rid).first()

        if not recipient and not bare_msg_id and recipient_email:
            candidate = (
                db.query(MessagingRecipient)
                .join(MessagingJob, MessagingRecipient.job_id == MessagingJob.id)
                .filter(MessagingJob.channel == "email")
                .filter(MessagingRecipient.normalized_email == recipient_email)
                .order_by(MessagingRecipient.created_at.desc())
                .first()
            )
            if candidate:
                cand_send_ts = _send_time(candidate)
                if cand_send_ts is None or event_ts >= cand_send_ts:
                    recipient = candidate

        if not recipient:
            continue

        # Map event types cleanly
        mapped_type = event_name
        if event_name in ("opened", "unique_opened"):
            mapped_type = "email_opened"
        elif event_name in ("click", "clicks"):
            mapped_type = "email_clicked"
        elif event_name in ("delivered", "accepted_by_server"):
            mapped_type = "delivered"
        elif event_name in ("hard_bounce", "soft_bounce", "blocked", "spam"):
            mapped_type = "bounced"
        elif event_name in ("error", "failed"):
            mapped_type = "failed"
        elif event_name in ("requests", "sent"):
            mapped_type = "sent"

        if mapped_type in ("email_opened", "email_clicked"):
            send_ts = _send_time(recipient)
            if send_ts and event_ts < (send_ts - timedelta(seconds=60)):
                logger.info(
                    f"Brevo sync: Skipping {mapped_type} event predating send time for recipient {recipient.id}."
                )
                continue

        # Check idempotency: avoid inserting exact duplicate events within a 5-second window
        duplicate = False
        existing_evts = db.query(EmailDeliveryEvent).filter(
            EmailDeliveryEvent.recipient_id == recipient.id,
            EmailDeliveryEvent.event_type == mapped_type
        ).all()

        for ex_ev in existing_evts:
            if ex_ev.event_timestamp:
                ts_diff = abs((ex_ev.event_timestamp.replace(tzinfo=timezone.utc) if ex_ev.event_timestamp.tzinfo is None else ex_ev.event_timestamp) - event_ts).total_seconds()
                if ts_diff < 5.0:
                    duplicate = True
                    break

        if duplicate:
            continue

        # Record genuine event
        details_payload = {
            "source": "brevo_api_sync",
            "provider_event": event_name,
            "ip": item.get("ip"),
            "link": item.get("link"),
            "subject": item.get("subject"),
            "from": item.get("from")
        }
        evt = EmailDeliveryEvent(
            id=str(uuid.uuid4()),
            recipient_id=recipient.id,
            job_id=recipient.job_id,
            event_type=mapped_type,
            event_timestamp=event_ts,
            provider_message_id=msg_id_raw or recipient.provider_message_id,
            details=json.dumps(details_payload)
        )
        db.add(evt)
        new_events_count += 1
        updated_recipients.add(recipient.id)

        # Update recipient model state & persist to DynamoDB
        if mapped_type in ("email_opened", "email_clicked"):
            dynamodb_tracking.record_email_open(
                recipient_id=recipient.id,
                event_ts=event_ts,
                event_id=evt.id,
                event_type=mapped_type,
                provider_message_id=evt.provider_message_id,
                details=evt.details,
                dedup_window_seconds=0.0,
            )
        else:
            dynamodb_tracking.put_event({
                "id": evt.id,
                "recipient_id": recipient.id,
                "job_id": recipient.job_id,
                "event_type": mapped_type,
                "event_timestamp": event_ts,
                "provider_message_id": evt.provider_message_id,
                "details": evt.details,
            })

        if mapped_type == "email_opened":
            if not recipient.first_opened_at or event_ts < (recipient.first_opened_at.replace(tzinfo=timezone.utc) if recipient.first_opened_at.tzinfo is None else recipient.first_opened_at):
                recipient.first_opened_at = event_ts
            if not recipient.last_opened_at or event_ts > (recipient.last_opened_at.replace(tzinfo=timezone.utc) if recipient.last_opened_at.tzinfo is None else recipient.last_opened_at):
                recipient.last_opened_at = event_ts
            recipient.open_count = (recipient.open_count or 0) + 1
            if recipient.status in ("pending", "sending", "accepted", "sent"):
                recipient.status = "delivered"
                if not recipient.delivered_at:
                    recipient.delivered_at = event_ts

        elif mapped_type == "email_clicked":
            # Clicking a link confirms the email was opened
            if not recipient.first_opened_at:
                recipient.first_opened_at = event_ts
            if not recipient.last_opened_at:
                recipient.last_opened_at = event_ts
            if (recipient.open_count or 0) == 0:
                recipient.open_count = 1
            if recipient.status in ("pending", "sending", "accepted", "sent"):
                recipient.status = "delivered"
                if not recipient.delivered_at:
                    recipient.delivered_at = event_ts

        elif mapped_type == "delivered":
            recipient.status = "delivered"
            if not recipient.delivered_at:
                recipient.delivered_at = event_ts
            dynamodb_tracking.update_dispatch_status(
                recipient.id, status="delivered", delivered_at=event_ts
            )

        elif mapped_type == "bounced":
            recipient.status = "bounced"
            if not recipient.bounced_at:
                recipient.bounced_at = event_ts
            dynamodb_tracking.update_dispatch_status(
                recipient.id, status="bounced", bounced_at=event_ts
            )
            # If hard bounce, blocked, or spam, automatically suppress recipient email
            if event_name in ("hard_bounce", "hardbounces", "blocked", "spam", "unsubscribed"):
                add_email_suppression(
                    db,
                    recipient.normalized_email or recipient_email,
                    reason=event_name,
                    source="brevo_api_sync",
                    details=item.get("reason")
                )

        elif mapped_type == "failed":
            recipient.status = "failed"
            if not recipient.failed_at:
                recipient.failed_at = event_ts
            dynamodb_tracking.update_dispatch_status(
                recipient.id, status="failed", failed_at=event_ts
            )

        elif mapped_type == "sent":
            dynamodb_tracking.update_dispatch_status(
                recipient.id, status="sent", accepted_at=event_ts
            )

    if new_events_count > 0:
        db.commit()

    return {
        "success": True,
        "total_fetched": len(events),
        "new_events": new_events_count,
        "recipients_updated": len(updated_recipients)
    }
