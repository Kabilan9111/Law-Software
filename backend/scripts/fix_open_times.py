"""
One-time cleanup script to remove invalid email_opened / email_clicked events
whose event_timestamp precedes the recipient's send time, and recompute
first_opened_at, last_opened_at, and open_count in SQLite and DynamoDB.

Defaults to --dry-run (prints what would change without modifying data).
Pass --apply to commit changes.
"""
import os
os.environ.setdefault("DISABLE_SQLALCHEMY_CEXT", "1")
import sys
import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.database import SessionLocal, init_db
from app.models import MessagingRecipient, EmailDeliveryEvent
from app.messaging.brevo_sync import _send_time, _to_utc
from app.messaging.dynamodb_tracking import dynamodb_tracking


def _parse_iso(val: Optional[str]) -> Optional[datetime]:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(str(val).strip().replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _recompute_open_fields(remaining_events: List[Dict[str, Any]]):
    timestamps = [e["ts"] for e in remaining_events if e["ts"] is not None]
    opened_only = [e for e in remaining_events if e["event_type"] == "email_opened"]
    first_ts = min(timestamps) if timestamps else None
    last_ts = max(timestamps) if timestamps else None
    count = len(opened_only) if opened_only else (1 if remaining_events else 0)
    return first_ts, last_ts, count


def cleanup_open_times(apply: bool = False) -> Dict[str, int]:
    init_db()
    db = SessionLocal()
    sql_deleted = 0
    sql_recipients_updated = 0
    ddb_deleted = 0
    ddb_recipients_updated = 0

    try:
        recipients = db.query(MessagingRecipient).all()
        for r in recipients:
            send_ts = _send_time(r)
            if not send_ts:
                continue

            evts = db.query(EmailDeliveryEvent).filter(
                EmailDeliveryEvent.recipient_id == r.id,
                EmailDeliveryEvent.event_type.in_(["email_opened", "email_clicked"]),
            ).order_by(EmailDeliveryEvent.event_timestamp.asc()).all()

            invalid_evts = []
            remaining_evts = []
            for ev in evts:
                ev_ts = _to_utc(ev.event_timestamp)
                if ev_ts is not None and ev_ts < send_ts:
                    invalid_evts.append(ev)
                else:
                    remaining_evts.append({"event_type": ev.event_type, "ts": ev_ts})

            if invalid_evts:
                new_first, new_last, new_count = _recompute_open_fields(remaining_evts)
                curr_first = _to_utc(r.first_opened_at)
                curr_last = _to_utc(r.last_opened_at)
                curr_count = r.open_count or 0
                sql_deleted += len(invalid_evts)
                sql_recipients_updated += 1
                print(
                    f"[SQLite] recipient={r.id} email={r.normalized_email} send={send_ts.isoformat()} | "
                    f"delete_events={len(invalid_evts)} | "
                    f"first_opened: {curr_first} -> {new_first} | "
                    f"last_opened: {curr_last} -> {new_last} | "
                    f"open_count: {curr_count} -> {new_count}"
                )
                if apply:
                    for ev in invalid_evts:
                        db.delete(ev)
                    r.first_opened_at = new_first
                    r.last_opened_at = new_last
                    r.open_count = new_count

        if apply and (sql_deleted > 0 or sql_recipients_updated > 0):
            db.commit()

        # DynamoDB cleanup
        if dynamodb_tracking.is_available():
            _, table = dynamodb_tracking._get_clients()
            ddb_recipients = dynamodb_tracking.list_all_email_recipients()
            for dr in ddb_recipients:
                rid = dr["recipient_id"]
                send_ts = (
                    _parse_iso(dr.get("submitted_at"))
                    or _parse_iso(dr.get("accepted_at"))
                    or _parse_iso(dr.get("created_at"))
                )
                if not send_ts:
                    continue

                ddb_evts = dynamodb_tracking.get_recipient_events(rid)
                invalid_ddb = []
                remaining_ddb = []
                for de in ddb_evts:
                    etype = de.get("event_type")
                    if etype not in ("email_opened", "email_clicked"):
                        continue
                    de_ts = _parse_iso(de.get("event_timestamp"))
                    if de_ts is not None and de_ts < send_ts:
                        invalid_ddb.append(de)
                    else:
                        remaining_ddb.append({"event_type": etype, "ts": de_ts})

                if invalid_ddb:
                    new_first, new_last, new_count = _recompute_open_fields(remaining_ddb)
                    curr_first = _parse_iso(dr.get("first_opened_at"))
                    curr_last = _parse_iso(dr.get("last_opened_at"))
                    curr_count = int(dr.get("open_count") or 0)
                    ddb_deleted += len(invalid_ddb)
                    ddb_recipients_updated += 1
                    print(
                        f"[DynamoDB] recipient={rid} email={dr.get('normalized_email')} send={send_ts.isoformat()} | "
                        f"delete_events={len(invalid_ddb)} | "
                        f"first_opened: {curr_first} -> {new_first} | "
                        f"last_opened: {curr_last} -> {new_last} | "
                        f"open_count: {curr_count} -> {new_count}"
                    )
                    if apply:
                        for de in invalid_ddb:
                            table.delete_item(Key={"PK": f"RECIPIENT#{rid}", "SK": de["SK"]})
                        set_parts = ["open_count = :cnt"]
                        remove_parts = []
                        expr_vals: Dict[str, Any] = {":cnt": new_count}
                        if new_first:
                            set_parts.append("first_opened_at = :fo")
                            expr_vals[":fo"] = new_first.isoformat()
                        else:
                            remove_parts.append("first_opened_at")
                        if new_last:
                            set_parts.append("last_opened_at = :lo")
                            expr_vals[":lo"] = new_last.isoformat()
                        else:
                            remove_parts.append("last_opened_at")

                        update_expr = "SET " + ", ".join(set_parts)
                        if remove_parts:
                            update_expr += " REMOVE " + ", ".join(remove_parts)
                        table.update_item(
                            Key={"PK": f"RECIPIENT#{rid}", "SK": "SUMMARY"},
                            UpdateExpression=update_expr,
                            ExpressionAttributeValues=expr_vals,
                        )
    finally:
        db.close()

    mode = "APPLIED" if apply else "DRY-RUN"
    print(
        f"[{mode}] Summary: SQLite events_deleted={sql_deleted}, recipients_updated={sql_recipients_updated} | "
        f"DynamoDB events_deleted={ddb_deleted}, recipients_updated={ddb_recipients_updated}"
    )
    return {
        "sql_deleted": sql_deleted,
        "sql_recipients_updated": sql_recipients_updated,
        "ddb_deleted": ddb_deleted,
        "ddb_recipients_updated": ddb_recipients_updated,
    }


def main():
    parser = argparse.ArgumentParser(description="Clean up email_opened/email_clicked timestamps predating send time.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true", default=True, help="Preview changes without modifying data (default).")
    group.add_argument("--apply", action="store_true", help="Apply cleanup changes to SQLite and DynamoDB.")
    args = parser.parse_args()
    cleanup_open_times(apply=bool(args.apply))


if __name__ == "__main__":
    main()
