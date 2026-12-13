import json
import time
import uuid
import logging
import threading
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import settings

logger = logging.getLogger("lexflow.messaging.dynamodb")

TABLE_NAME = "EmailTrackingHistory"

STATUS_PRIORITY = {
    "pending": 1,
    "queued": 1,
    "skipped": 1,
    "cancelled": 2,
    "sending": 2,
    "accepted": 3,
    "sent": 4,
    "bounced": 5,
    "failed": 5,
    "delivered": 6,
}

_RETRYABLE_ERROR_CODES = {
    "ProvisionedThroughputExceededException",
    "ThrottlingException",
    "RequestLimitExceeded",
    "InternalServerError",
    "ServiceUnavailable",
}


def _to_iso(dt: Optional[Any]) -> Optional[str]:
    if dt is None:
        return None
    if isinstance(dt, str):
        return dt
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.isoformat()
    return str(dt)


def _parse_iso(val: Optional[Any]) -> Optional[datetime]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if isinstance(val, str) and val.strip():
        try:
            dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None
    return None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _to_int(val: Any, default: int = 0) -> int:
    if val is None:
        return default
    if isinstance(val, Decimal):
        return int(val)
    try:
        return int(val)
    except Exception:
        return default


def _clean_item(data: Dict[str, Any]) -> Dict[str, Any]:
    """Remove None values (DynamoDB allows null, but omitting optional empty keys keeps items clean)."""
    cleaned: Dict[str, Any] = {}
    for k, v in data.items():
        if v is None:
            continue
        if isinstance(v, float):
            cleaned[k] = Decimal(str(v))
        else:
            cleaned[k] = v
    return cleaned


class DynamoDBTrackingService:
    """
    Persistent AWS DynamoDB storage for LexFlow email sending & tracking history.
    Table: EmailTrackingHistory (PK: String, SK: String, PROVISIONED 5 RCU / 5 WCU).
    Uses existing AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, and AWS_REGION.
    """

    def __init__(self, table_name: str = TABLE_NAME):
        self.table_name = table_name
        self._lock = threading.Lock()
        self._client: Any = None
        self._resource: Any = None
        self._table: Any = None
        self._table_ready = False
        self._last_check_failed = False

    def _build_session(self):
        region = settings.AWS_REGION or "ap-south-2"
        session_kwargs: Dict[str, Any] = {"region_name": region}
        if getattr(settings, "AWS_PROFILE", None):
            session_kwargs["profile_name"] = settings.AWS_PROFILE
        if getattr(settings, "AWS_ACCESS_KEY_ID", None) and getattr(settings, "AWS_SECRET_ACCESS_KEY", None):
            session_kwargs["aws_access_key_id"] = settings.AWS_ACCESS_KEY_ID
            session_kwargs["aws_secret_access_key"] = settings.AWS_SECRET_ACCESS_KEY
            if getattr(settings, "AWS_SESSION_TOKEN", None):
                session_kwargs["aws_session_token"] = settings.AWS_SESSION_TOKEN
        return boto3.Session(**session_kwargs), region

    def _get_clients(self):
        if self._client is not None and self._table is not None:
            return self._client, self._table

        with self._lock:
            if self._client is not None and self._table is not None:
                return self._client, self._table

            session, region = self._build_session()
            cfg = Config(
                region_name=region,
                retries={"max_attempts": 4, "mode": "standard"},
                connect_timeout=5,
                read_timeout=10,
            )
            self._client = session.client("dynamodb", region_name=region, config=cfg, use_ssl=True)
            self._resource = session.resource("dynamodb", region_name=region, config=cfg, use_ssl=True)
            self._table = self._resource.Table(self.table_name)
            return self._client, self._table

    def reset_client(self):
        with self._lock:
            self._client = None
            self._resource = None
            self._table = None
            self._table_ready = False
            self._last_check_failed = False

    def is_configured(self) -> bool:
        return bool(
            (getattr(settings, "AWS_ACCESS_KEY_ID", None) and getattr(settings, "AWS_SECRET_ACCESS_KEY", None))
            or getattr(settings, "AWS_PROFILE", None)
        )

    def ensure_table(self, wait_active: bool = True) -> bool:
        """
        Checks if EmailTrackingHistory table exists during startup.
        Creates it with PROVISIONED billing (5 RCU / 5 WCU) if missing, and waits until ACTIVE.
        """
        if not self.is_configured():
            logger.warning("AWS credentials not configured; DynamoDB tracking disabled.")
            self._table_ready = False
            return False

        try:
            client, _ = self._get_clients()
            try:
                desc = client.describe_table(TableName=self.table_name)
                status = desc.get("Table", {}).get("TableStatus")
                if status != "ACTIVE" and wait_active:
                    logger.info(f"Waiting for DynamoDB table '{self.table_name}' (status={status}) to become ACTIVE...")
                    waiter = client.get_waiter("table_exists")
                    waiter.wait(TableName=self.table_name, WaiterConfig={"Delay": 2, "MaxAttempts": 30})
                self._table_ready = True
                self._last_check_failed = False
                logger.info(f"DynamoDB table '{self.table_name}' verified ACTIVE.")
                return True
            except ClientError as ce:
                code = ce.response.get("Error", {}).get("Code", "")
                if code != "ResourceNotFoundException":
                    raise

                logger.info(f"Creating DynamoDB table '{self.table_name}' (PROVISIONED 5 RCU / 5 WCU)...")
                client.create_table(
                    TableName=self.table_name,
                    KeySchema=[
                        {"AttributeName": "PK", "KeyType": "HASH"},
                        {"AttributeName": "SK", "KeyType": "RANGE"},
                    ],
                    AttributeDefinitions=[
                        {"AttributeName": "PK", "AttributeType": "S"},
                        {"AttributeName": "SK", "AttributeType": "S"},
                    ],
                    BillingMode="PROVISIONED",
                    ProvisionedThroughput={
                        "ReadCapacityUnits": 5,
                        "WriteCapacityUnits": 5,
                    },
                )
                if wait_active:
                    waiter = client.get_waiter("table_exists")
                    waiter.wait(TableName=self.table_name, WaiterConfig={"Delay": 2, "MaxAttempts": 30})
                self._table_ready = True
                self._last_check_failed = False
                logger.info(f"DynamoDB table '{self.table_name}' created and ACTIVE.")
                return True
        except Exception as ex:
            self._table_ready = False
            self._last_check_failed = True
            logger.error(f"DynamoDB ensure_table failed for '{self.table_name}': {type(ex).__name__}: {ex}")
            return False

    def is_available(self) -> bool:
        if self._table_ready:
            return True
        if self._last_check_failed or not self.is_configured():
            return False
        return self.ensure_table(wait_active=True)

    def _with_retry(self, fn, op_name: str) -> Dict[str, Any]:
        max_attempts = 3
        for attempt in range(max_attempts):
            try:
                res = fn()
                return res if isinstance(res, dict) else {}
            except ClientError as ce:
                code = ce.response.get("Error", {}).get("Code", "")
                if code == "ConditionalCheckFailedException":
                    raise
                if code in _RETRYABLE_ERROR_CODES and attempt < max_attempts - 1:
                    time.sleep(0.25 * (2 ** attempt))
                    continue
                logger.error(f"DynamoDB {op_name} ClientError ({code}): {ce}")
                raise
            except BotoCoreError as be:
                if attempt < max_attempts - 1:
                    time.sleep(0.25 * (2 ** attempt))
                    continue
                logger.error(f"DynamoDB {op_name} BotoCoreError: {be}")
                raise
        raise RuntimeError(f"DynamoDB {op_name} exhausted retries")

    # --- Write / Update Operations ---

    def put_job(self, job_data: Dict[str, Any]) -> bool:
        if not self.is_available():
            return False
        try:
            _, table = self._get_clients()
            item = _clean_item({
                "PK": f"JOB#{job_data['id']}",
                "SK": "META",
                "record_type": "JOB",
                "job_id": job_data["id"],
                "title": job_data.get("title", ""),
                "channel": job_data.get("channel", "email"),
                "status": job_data.get("status", "queued"),
                "total_recipients": _to_int(job_data.get("total_recipients")),
                "valid_recipients": _to_int(job_data.get("valid_recipients")),
                "processed_count": _to_int(job_data.get("processed_count")),
                "accepted_count": _to_int(job_data.get("accepted_count")),
                "delivered_count": _to_int(job_data.get("delivered_count")),
                "failed_count": _to_int(job_data.get("failed_count")),
                "skipped_count": _to_int(job_data.get("skipped_count")),
                "template_subject": job_data.get("template_subject"),
                "source_filename": job_data.get("source_filename"),
                "created_at": _to_iso(job_data.get("created_at")) or _utc_now_iso(),
                "started_at": _to_iso(job_data.get("started_at")),
                "completed_at": _to_iso(job_data.get("completed_at")),
            })
            self._with_retry(lambda: table.put_item(Item=item), "put_job")
            return True
        except Exception as ex:
            logger.error(f"Failed to persist job {job_data.get('id')} to DynamoDB: {ex}")
            return False

    def put_recipient_summary(self, rec_data: Dict[str, Any], overwrite: bool = True) -> bool:
        if not self.is_available():
            return False
        try:
            _, table = self._get_clients()
            item = _clean_item({
                "PK": f"RECIPIENT#{rec_data['id']}",
                "SK": "SUMMARY",
                "record_type": "RECIPIENT",
                "recipient_id": rec_data["id"],
                "job_id": rec_data.get("job_id"),
                "campaign_title": rec_data.get("campaign_title") or "Direct Dispatch",
                "channel": (rec_data.get("channel") or "email").lower(),
                "row_index": _to_int(rec_data.get("row_index")),
                "raw_name": rec_data.get("raw_name"),
                "raw_salutation": rec_data.get("raw_salutation"),
                "raw_email": rec_data.get("raw_email"),
                "raw_phone": rec_data.get("raw_phone"),
                "normalized_name": rec_data.get("normalized_name"),
                "normalized_salutation": rec_data.get("normalized_salutation"),
                "normalized_email": (rec_data.get("normalized_email") or "").strip().lower() or None,
                "normalized_phone": rec_data.get("normalized_phone"),
                "personalized_subject": rec_data.get("personalized_subject"),
                "status": (rec_data.get("status") or "pending").lower(),
                "is_valid_for_channel": bool(rec_data.get("is_valid_for_channel", True)),
                "skip_reason": rec_data.get("skip_reason"),
                "error_message": rec_data.get("error_message"),
                "provider_message_id": rec_data.get("provider_message_id"),
                "document_id": rec_data.get("document_id"),
                "document_filename": rec_data.get("document_filename"),
                "document_link": rec_data.get("document_link"),
                "submitted_at": _to_iso(rec_data.get("submitted_at")),
                "accepted_at": _to_iso(rec_data.get("accepted_at")),
                "delivered_at": _to_iso(rec_data.get("delivered_at")),
                "bounced_at": _to_iso(rec_data.get("bounced_at")),
                "failed_at": _to_iso(rec_data.get("failed_at")),
                "first_opened_at": _to_iso(rec_data.get("first_opened_at")),
                "last_opened_at": _to_iso(rec_data.get("last_opened_at")),
                "open_count": _to_int(rec_data.get("open_count")),
                "first_document_accessed_at": _to_iso(rec_data.get("first_document_accessed_at")),
                "last_document_accessed_at": _to_iso(rec_data.get("last_document_accessed_at")),
                "document_access_count": _to_int(rec_data.get("document_access_count")),
                "document_download_count": _to_int(rec_data.get("document_download_count")),
                "created_at": _to_iso(rec_data.get("created_at")) or _utc_now_iso(),
                "updated_at": _to_iso(rec_data.get("updated_at")) or _utc_now_iso(),
            })

            def _op():
                if overwrite:
                    return table.put_item(Item=item)
                return table.put_item(
                    Item=item,
                    ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
                )

            try:
                self._with_retry(_op, "put_recipient_summary")
            except ClientError as ce:
                if ce.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise

            msg_id = (rec_data.get("provider_message_id") or "").strip().strip("<>")
            if msg_id:
                self._index_message_id(msg_id, rec_data["id"])
            return True
        except Exception as ex:
            logger.error(f"Failed to persist recipient {rec_data.get('id')} to DynamoDB: {ex}")
            return False

    def _index_message_id(self, bare_msg_id: str, recipient_id: str):
        if not bare_msg_id or not recipient_id:
            return
        try:
            _, table = self._get_clients()
            item = {
                "PK": f"MSGID#{bare_msg_id}",
                "SK": "LOOKUP",
                "record_type": "MSGID_LOOKUP",
                "provider_message_id": bare_msg_id,
                "recipient_id": recipient_id,
                "updated_at": _utc_now_iso(),
            }
            self._with_retry(lambda: table.put_item(Item=item), "index_message_id")
        except Exception as ex:
            logger.warning(f"Failed to index provider_message_id '{bare_msg_id}' in DynamoDB: {ex}")

    def put_event(self, evt_data: Dict[str, Any]) -> bool:
        """Idempotently inserts an EmailDeliveryEvent item into DynamoDB."""
        if not self.is_available():
            return False
        try:
            _, table = self._get_clients()
            evt_id = evt_data.get("id") or str(uuid.uuid4())
            ts_iso = _to_iso(evt_data.get("event_timestamp")) or _utc_now_iso()
            item = _clean_item({
                "PK": f"RECIPIENT#{evt_data['recipient_id']}",
                "SK": f"EVENT#{ts_iso}#{evt_id}",
                "record_type": "EVENT",
                "event_id": evt_id,
                "recipient_id": evt_data["recipient_id"],
                "job_id": evt_data.get("job_id"),
                "event_type": evt_data["event_type"],
                "event_timestamp": ts_iso,
                "provider_message_id": evt_data.get("provider_message_id"),
                "details": evt_data.get("details"),
                "created_at": _to_iso(evt_data.get("created_at")) or _utc_now_iso(),
            })
            try:
                self._with_retry(
                    lambda: table.put_item(
                        Item=item,
                        ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
                    ),
                    "put_event",
                )
            except ClientError as ce:
                if ce.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
            return True
        except Exception as ex:
            logger.error(f"Failed to persist event {evt_data.get('id')} to DynamoDB: {ex}")
            return False

    def update_dispatch_status(
        self,
        recipient_id: str,
        status: str,
        submitted_at: Optional[datetime] = None,
        accepted_at: Optional[datetime] = None,
        delivered_at: Optional[datetime] = None,
        bounced_at: Optional[datetime] = None,
        failed_at: Optional[datetime] = None,
        provider_message_id: Optional[str] = None,
        error_message: Optional[str] = None,
        skip_reason: Optional[str] = None,
        document_id: Optional[str] = None,
        document_filename: Optional[str] = None,
        document_link: Optional[str] = None,
    ) -> bool:
        """Atomically updates recipient delivery status & timestamps without overwriting newer/higher-priority states."""
        if not self.is_available():
            return False
        try:
            _, table = self._get_clients()
            existing = self.get_recipient_summary(recipient_id)
            curr_status = (existing.get("status") if existing else "pending") or "pending"
            curr_prio = STATUS_PRIORITY.get(curr_status, 1)
            new_prio = STATUS_PRIORITY.get(status, 1)

            set_parts = ["#upd = :upd"]
            expr_names: Dict[str, str] = {"#upd": "updated_at"}
            expr_vals: Dict[str, Any] = {":upd": _utc_now_iso()}

            if new_prio >= curr_prio:
                set_parts.append("#st = :st")
                expr_names["#st"] = "status"
                expr_vals[":st"] = status

            ts_fields = {
                "submitted_at": _to_iso(submitted_at),
                "accepted_at": _to_iso(accepted_at),
                "delivered_at": _to_iso(delivered_at),
                "bounced_at": _to_iso(bounced_at),
                "failed_at": _to_iso(failed_at),
            }
            for fname, fval in ts_fields.items():
                if fval:
                    set_parts.append(f"#{fname} = if_not_exists(#{fname}, :{fname})")
                    expr_names[f"#{fname}"] = fname
                    expr_vals[f":{fname}"] = fval

            str_fields = {
                "provider_message_id": provider_message_id,
                "error_message": error_message,
                "skip_reason": skip_reason,
                "document_id": document_id,
                "document_filename": document_filename,
                "document_link": document_link,
            }
            for fname, fval in str_fields.items():
                if fval is not None:
                    set_parts.append(f"#{fname} = :{fname}")
                    expr_names[f"#{fname}"] = fname
                    expr_vals[f":{fname}"] = fval

            self._with_retry(
                lambda: table.update_item(
                    Key={"PK": f"RECIPIENT#{recipient_id}", "SK": "SUMMARY"},
                    UpdateExpression="SET " + ", ".join(set_parts),
                    ExpressionAttributeNames=expr_names,
                    ExpressionAttributeValues=expr_vals,
                ),
                "update_dispatch_status",
            )

            if provider_message_id:
                self._index_message_id(provider_message_id.strip().strip("<>"), recipient_id)
            return True
        except Exception as ex:
            logger.error(f"Failed to update dispatch status for {recipient_id} in DynamoDB: {ex}")
            return False

    def record_email_open(
        self,
        recipient_id: str,
        event_ts: datetime,
        event_id: Optional[str] = None,
        event_type: str = "email_opened",
        provider_message_id: Optional[str] = None,
        details: Optional[str] = None,
        dedup_window_seconds: float = 5.0,
    ) -> bool:
        """
        Records an email open/click event and atomically increments open_count
        while preserving earliest first_opened_at and latest last_opened_at.
        """
        if not self.is_available():
            return False
        try:
            _, table = self._get_clients()
            ts_iso = _to_iso(event_ts) or _utc_now_iso()
            ts_dt = _parse_iso(ts_iso) or datetime.now(timezone.utc)

            if dedup_window_seconds > 0:
                existing_events = self.get_recipient_events(recipient_id)
                for ex in existing_events:
                    if ex.get("event_type") == event_type:
                        ex_dt = _parse_iso(ex.get("event_timestamp"))
                        if ex_dt and abs((ex_dt - ts_dt).total_seconds()) < dedup_window_seconds:
                            return False

            self.put_event({
                "id": event_id or str(uuid.uuid4()),
                "recipient_id": recipient_id,
                "event_type": event_type,
                "event_timestamp": ts_iso,
                "provider_message_id": provider_message_id,
                "details": details,
            })

            summary = self.get_recipient_summary(recipient_id)
            curr_first = _parse_iso(summary.get("first_opened_at")) if summary else None
            curr_last = _parse_iso(summary.get("last_opened_at")) if summary else None

            set_parts = ["#upd = :upd"]
            expr_names: Dict[str, str] = {"#upd": "updated_at"}
            expr_vals: Dict[str, Any] = {":upd": _utc_now_iso(), ":one": 1}

            if not curr_first or ts_dt < curr_first:
                set_parts.append("first_opened_at = :first_ts")
                expr_vals[":first_ts"] = ts_iso
            if not curr_last or ts_dt > curr_last:
                set_parts.append("last_opened_at = :last_ts")
                expr_vals[":last_ts"] = ts_iso

            if summary and summary.get("status") in ("pending", "sending", "accepted", "sent"):
                set_parts.append("#st = :deliv")
                expr_names["#st"] = "status"
                expr_vals[":deliv"] = "delivered"
                set_parts.append("delivered_at = if_not_exists(delivered_at, :deliv_ts)")
                expr_vals[":deliv_ts"] = ts_iso

            self._with_retry(
                lambda: table.update_item(
                    Key={"PK": f"RECIPIENT#{recipient_id}", "SK": "SUMMARY"},
                    UpdateExpression=f"SET {', '.join(set_parts)} ADD open_count :one",
                    ExpressionAttributeNames=expr_names,
                    ExpressionAttributeValues=expr_vals,
                ),
                "record_email_open",
            )
            return True
        except Exception as ex:
            logger.error(f"Failed to record email open for {recipient_id} in DynamoDB: {ex}")
            return False

    def record_document_event(
        self,
        recipient_id: str,
        event_type: str,
        event_ts: datetime,
        event_id: Optional[str] = None,
        job_id: Optional[str] = None,
        provider_message_id: Optional[str] = None,
        details: Optional[str] = None,
    ) -> bool:
        """
        Records document_viewed or document_downloaded event and atomically increments
        document_access_count or document_download_count.
        """
        if not self.is_available():
            return False
        try:
            _, table = self._get_clients()
            ts_iso = _to_iso(event_ts) or _utc_now_iso()
            ts_dt = _parse_iso(ts_iso) or datetime.now(timezone.utc)

            self.put_event({
                "id": event_id or str(uuid.uuid4()),
                "recipient_id": recipient_id,
                "job_id": job_id,
                "event_type": event_type,
                "event_timestamp": ts_iso,
                "provider_message_id": provider_message_id,
                "details": details,
            })

            summary = self.get_recipient_summary(recipient_id)
            curr_first = _parse_iso(summary.get("first_document_accessed_at")) if summary else None
            curr_last = _parse_iso(summary.get("last_document_accessed_at")) if summary else None

            set_parts = ["#upd = :upd"]
            expr_names: Dict[str, str] = {"#upd": "updated_at"}
            expr_vals: Dict[str, Any] = {":upd": _utc_now_iso(), ":one": 1}

            if not curr_first or ts_dt < curr_first:
                set_parts.append("first_document_accessed_at = :first_ts")
                expr_vals[":first_ts"] = ts_iso
            if not curr_last or ts_dt > curr_last:
                set_parts.append("last_document_accessed_at = :last_ts")
                expr_vals[":last_ts"] = ts_iso

            count_field = "document_download_count" if event_type == "document_downloaded" else "document_access_count"

            self._with_retry(
                lambda: table.update_item(
                    Key={"PK": f"RECIPIENT#{recipient_id}", "SK": "SUMMARY"},
                    UpdateExpression=f"SET {', '.join(set_parts)} ADD {count_field} :one",
                    ExpressionAttributeNames=expr_names,
                    ExpressionAttributeValues=expr_vals,
                ),
                "record_document_event",
            )
            return True
        except Exception as ex:
            logger.error(f"Failed to record document event for {recipient_id} in DynamoDB: {ex}")
            return False

    # --- Query / Read Operations ---

    def get_recipient_summary(self, recipient_id: str) -> Optional[Dict[str, Any]]:
        if not self.is_available():
            return None
        try:
            _, table = self._get_clients()
            resp = self._with_retry(
                lambda: table.get_item(Key={"PK": f"RECIPIENT#{recipient_id}", "SK": "SUMMARY"}),
                "get_recipient_summary",
            )
            return resp.get("Item")
        except Exception as ex:
            logger.error(f"Failed to get recipient summary {recipient_id} from DynamoDB: {ex}")
            return None

    def get_recipient_events(self, recipient_id: str) -> List[Dict[str, Any]]:
        if not self.is_available():
            return []
        try:
            _, table = self._get_clients()
            items: List[Dict[str, Any]] = []
            kwargs: Dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(f"RECIPIENT#{recipient_id}") & Key("SK").begins_with("EVENT#"),
                "ScanIndexForward": True,
            }
            while True:
                resp = self._with_retry(lambda kw=kwargs: table.query(**kw), "get_recipient_events")
                items.extend(resp.get("Items", []))
                last_key = resp.get("LastEvaluatedKey")
                if not last_key:
                    break
                kwargs["ExclusiveStartKey"] = last_key
            items.sort(key=lambda e: e.get("event_timestamp") or "")
            return items
        except Exception as ex:
            logger.error(f"Failed to query events for {recipient_id} from DynamoDB: {ex}")
            return []

    def find_recipient_id_by_message_id(self, msg_id: str) -> Optional[str]:
        if not msg_id or not self.is_available():
            return None
        bare = msg_id.strip().strip("<>")
        if not bare:
            return None
        try:
            _, table = self._get_clients()
            resp = self._with_retry(
                lambda: table.get_item(Key={"PK": f"MSGID#{bare}", "SK": "LOOKUP"}),
                "find_recipient_id_by_message_id",
            )
            item = resp.get("Item")
            if item and item.get("recipient_id"):
                return str(item["recipient_id"])
            return None
        except Exception as ex:
            logger.error(f"Failed to lookup message_id '{bare}' in DynamoDB: {ex}")
            return None

    def list_all_email_recipients(self) -> List[Dict[str, Any]]:
        """Scans all email recipient SUMMARY items from DynamoDB."""
        if not self.is_available():
            return []
        try:
            _, table = self._get_clients()
            items: List[Dict[str, Any]] = []
            kwargs: Dict[str, Any] = {
                "FilterExpression": Attr("SK").eq("SUMMARY") & Attr("record_type").eq("RECIPIENT") & Attr("channel").eq("email"),
            }
            while True:
                resp = self._with_retry(lambda kw=kwargs: table.scan(**kw), "list_all_email_recipients")
                items.extend(resp.get("Items", []))
                last_key = resp.get("LastEvaluatedKey")
                if not last_key:
                    break
                kwargs["ExclusiveStartKey"] = last_key
            return items
        except Exception as ex:
            logger.error(f"Failed to scan email recipients from DynamoDB: {ex}")
            return []

    def get_clients_tracking_paginated(
        self,
        search: Optional[str] = None,
        status: Optional[str] = None,
        page: int = 1,
        page_size: int = 50,
    ) -> Dict[str, Any]:
        all_recs = self.list_all_email_recipients()
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        s_pat = search.strip().lower() if search else None

        for r in all_recs:
            c_email = (r.get("normalized_email") or "").strip().lower()
            if not c_email:
                continue
            if s_pat:
                name_norm = (r.get("normalized_name") or "").lower()
                name_raw = (r.get("raw_name") or "").lower()
                if s_pat not in c_email and s_pat not in name_norm and s_pat not in name_raw:
                    continue
            grouped.setdefault(c_email, []).append(r)

        client_rows: List[Dict[str, Any]] = []
        for c_email, recs in grouped.items():
            recs.sort(key=lambda x: x.get("created_at") or "", reverse=True)
            latest = recs[0]
            if status and (latest.get("status") or "").lower() != status.lower():
                continue

            client_name = latest.get("normalized_name") or latest.get("raw_name") or c_email
            open_cnt = _to_int(latest.get("open_count"))
            has_open = open_cnt > 0 or bool(latest.get("first_opened_at"))
            doc_access = _to_int(latest.get("document_access_count"))
            doc_dl = _to_int(latest.get("document_download_count"))
            has_doc = (doc_access + doc_dl) > 0 or bool(latest.get("first_document_accessed_at"))

            client_rows.append({
                "client_email": c_email,
                "client_name": client_name,
                "total_emails_sent": len(recs),
                "latest_job_id": latest.get("job_id"),
                "latest_job_title": latest.get("campaign_title") or "Direct Dispatch",
                "latest_subject": latest.get("personalized_subject"),
                "latest_status": latest.get("status") or "pending",
                "latest_submitted_at": latest.get("submitted_at") or latest.get("accepted_at"),
                "latest_delivered_at": latest.get("delivered_at"),
                "latest_bounced_at": latest.get("bounced_at"),
                "latest_failed_at": latest.get("failed_at"),
                "latest_updated_at": latest.get("updated_at"),
                "latest_document_filename": latest.get("document_filename"),
                "first_opened_at": latest.get("first_opened_at"),
                "last_opened_at": latest.get("last_opened_at"),
                "open_count": open_cnt,
                "open_status": "Open signal detected" if has_open else "Not detected",
                "first_document_accessed_at": latest.get("first_document_accessed_at"),
                "last_document_accessed_at": latest.get("last_document_accessed_at"),
                "document_access_count": doc_access,
                "document_download_count": doc_dl,
                "document_status": "Document accessed" if has_doc else "No tracked document access detected",
                "_sort_key": latest.get("created_at") or "",
            })

        client_rows.sort(key=lambda x: x["_sort_key"], reverse=True)
        total_clients = len(client_rows)
        start = (page - 1) * page_size
        end = start + page_size
        paged = client_rows[start:end]
        for row in paged:
            row.pop("_sort_key", None)

        return {
            "total_clients": total_clients,
            "page": page,
            "page_size": page_size,
            "clients": paged,
        }

    def get_client_tracking_detail(self, client_email: str) -> Optional[Dict[str, Any]]:
        clean_email = client_email.strip().lower()
        all_recs = self.list_all_email_recipients()
        recs = [r for r in all_recs if (r.get("normalized_email") or "").strip().lower() == clean_email]
        if not recs:
            return None

        recs.sort(key=lambda x: x.get("created_at") or "", reverse=True)
        client_name = recs[0].get("normalized_name") or recs[0].get("raw_name") or clean_email

        email_records = []
        for r in recs:
            rid = r["recipient_id"]
            evts = self.get_recipient_events(rid)
            if not evts:
                evts_resp = [{
                    "id": f"init-{rid}",
                    "recipient_id": rid,
                    "job_id": r.get("job_id"),
                    "event_type": r.get("status") or "pending",
                    "event_timestamp": r.get("delivered_at") or r.get("accepted_at") or r.get("submitted_at") or r.get("created_at") or _utc_now_iso(),
                    "provider_message_id": r.get("provider_message_id"),
                    "details": r.get("error_message") or "Initial record state",
                    "created_at": r.get("created_at") or _utc_now_iso(),
                }]
            else:
                evts_resp = [
                    {
                        "id": e.get("event_id") or e.get("SK"),
                        "recipient_id": rid,
                        "job_id": e.get("job_id"),
                        "event_type": e.get("event_type"),
                        "event_timestamp": e.get("event_timestamp"),
                        "provider_message_id": e.get("provider_message_id"),
                        "details": e.get("details"),
                        "created_at": e.get("created_at") or e.get("event_timestamp"),
                    }
                    for e in evts
                ]

            open_cnt = _to_int(r.get("open_count"))
            has_open = open_cnt > 0 or bool(r.get("first_opened_at"))
            doc_access = _to_int(r.get("document_access_count"))
            doc_dl = _to_int(r.get("document_download_count"))
            has_doc = (doc_access + doc_dl) > 0 or bool(r.get("first_document_accessed_at"))

            email_records.append({
                "recipient_id": rid,
                "job_id": r.get("job_id") or "",
                "campaign_title": r.get("campaign_title") or "Direct Dispatch",
                "channel": r.get("channel") or "email",
                "personalized_subject": r.get("personalized_subject"),
                "status": r.get("status") or "pending",
                "created_at": r.get("created_at") or _utc_now_iso(),
                "submitted_at": r.get("submitted_at"),
                "accepted_at": r.get("accepted_at"),
                "delivered_at": r.get("delivered_at"),
                "bounced_at": r.get("bounced_at"),
                "failed_at": r.get("failed_at"),
                "provider_message_id": r.get("provider_message_id"),
                "error_message": r.get("error_message"),
                "document_id": r.get("document_id"),
                "document_filename": r.get("document_filename"),
                "document_link": r.get("document_link"),
                "first_opened_at": r.get("first_opened_at"),
                "last_opened_at": r.get("last_opened_at"),
                "open_count": open_cnt,
                "open_status": "Open signal detected" if has_open else "Not detected",
                "first_document_accessed_at": r.get("first_document_accessed_at"),
                "last_document_accessed_at": r.get("last_document_accessed_at"),
                "document_access_count": doc_access,
                "document_download_count": doc_dl,
                "document_status": "Document accessed" if has_doc else "No tracked document access detected",
                "events": evts_resp,
            })

        return {
            "client_email": clean_email,
            "client_name": client_name,
            "total_emails": len(email_records),
            "emails": email_records,
        }

    def get_batch_email_activity(
        self,
        search: Optional[str] = None,
        status_filter: Optional[str] = None,
        page: int = 1,
        page_size: int = 100,
    ) -> Dict[str, Any]:
        all_recs = self.list_all_email_recipients()
        valid_recs = [
            r for r in all_recs
            if r.get("is_valid_for_channel", True) and (r.get("status") or "").lower() != "skipped"
        ]

        status_counts: Dict[str, int] = {}
        for r in valid_recs:
            st = (r.get("status") or "pending").lower()
            status_counts[st] = status_counts.get(st, 0) + 1

        filtered = valid_recs
        if search:
            pat = search.strip().lower()
            filtered = [
                r for r in filtered
                if pat in (r.get("normalized_name") or "").lower()
                or pat in (r.get("raw_name") or "").lower()
                or pat in (r.get("normalized_email") or "").lower()
                or pat in (r.get("raw_email") or "").lower()
            ]
        if status_filter and status_filter != "all":
            sf = status_filter.lower()
            filtered = [r for r in filtered if (r.get("status") or "").lower() == sf]

        filtered.sort(key=lambda x: x.get("created_at") or "", reverse=True)
        total = len(filtered)
        start = (page - 1) * page_size
        end = start + page_size
        page_recs = filtered[start:end]

        items = []
        for r in page_recs:
            doc_cnt = _to_int(r.get("document_access_count"))
            dl_cnt = _to_int(r.get("document_download_count"))
            open_cnt = _to_int(r.get("open_count"))
            has_doc_opened = doc_cnt > 0 or bool(r.get("first_document_accessed_at"))
            has_doc_downloaded = dl_cnt > 0
            has_email_opened = open_cnt > 0 or bool(r.get("first_opened_at"))
            email_opened_time = r.get("first_opened_at")

            items.append({
                "id": r["recipient_id"],
                "job_id": r.get("job_id"),
                "name": r.get("normalized_name") or r.get("raw_name") or r.get("normalized_email") or r.get("raw_email") or "Unknown",
                "email": r.get("normalized_email") or r.get("raw_email") or "",
                "subject": r.get("personalized_subject") or "",
                "status": r.get("status") or "pending",
                "document_filename": r.get("document_filename"),
                "document_id": r.get("document_id"),
                "document_link": r.get("document_link"),
                "docs_sent": 1 if r.get("document_filename") else 0,
                "email_opened": has_email_opened,
                "email_opened_at": email_opened_time,
                "open_count": open_cnt or (1 if has_email_opened else 0),
                "first_opened_at": r.get("first_opened_at"),
                "last_opened_at": r.get("last_opened_at"),
                "doc_opened": has_doc_opened,
                "doc_downloaded": has_doc_downloaded,
                "doc_access_count": doc_cnt,
                "doc_download_count": dl_cnt,
                "first_document_accessed_at": r.get("first_document_accessed_at"),
                "last_document_accessed_at": r.get("last_document_accessed_at"),
                "submitted_at": r.get("submitted_at"),
                "accepted_at": r.get("accepted_at"),
                "delivered_at": r.get("delivered_at"),
                "bounced_at": r.get("bounced_at"),
                "failed_at": r.get("failed_at"),
                "created_at": r.get("created_at"),
            })

        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": items,
            "stats": {
                "total": sum(status_counts.values()),
                "delivered": status_counts.get("delivered", 0),
                "sent": status_counts.get("sent", 0) + status_counts.get("accepted", 0),
                "failed": status_counts.get("failed", 0),
                "bounced": status_counts.get("bounced", 0),
                "pending": status_counts.get("pending", 0),
            },
        }

    def get_recipient_email_history(self, recipient_id: str) -> Optional[Dict[str, Any]]:
        r = self.get_recipient_summary(recipient_id)
        if not r:
            return None
        events = self.get_recipient_events(recipient_id)
        pixel_events = [e for e in events if e.get("event_type") == "email_opened"]
        delivery_events = [e for e in events if e.get("event_type") != "email_opened"]
        doc_events = [
            {
                "event_type": e.get("event_type"),
                "timestamp": e.get("event_timestamp"),
                "ip_address": None,
                "details": e.get("details"),
                "provider_message_id": e.get("provider_message_id"),
            }
            for e in events
            if e.get("event_type") in ("document_viewed", "document_downloaded")
        ]

        open_cnt = _to_int(r.get("open_count"))
        doc_access_count = _to_int(r.get("document_access_count"))
        doc_download_count = _to_int(r.get("document_download_count"))

        return {
            "recipient_id": r["recipient_id"],
            "job_id": r.get("job_id"),
            "campaign_title": r.get("campaign_title") or "Unknown Campaign",
            "name": r.get("normalized_name") or r.get("raw_name") or r.get("normalized_email") or r.get("raw_email") or "Unknown",
            "email": r.get("normalized_email") or r.get("raw_email") or "",
            "subject": r.get("personalized_subject") or "",
            "status": r.get("status") or "pending",
            "error_message": r.get("error_message"),
            "provider_message_id": r.get("provider_message_id"),
            "document_id": r.get("document_id"),
            "document_filename": r.get("document_filename"),
            "document_link": r.get("document_link"),
            "email_opened": open_cnt > 0 or len(pixel_events) > 0,
            "email_opened_count": open_cnt or len(pixel_events),
            "email_opened_at": r.get("first_opened_at") or (pixel_events[0].get("event_timestamp") if pixel_events else None),
            "doc_opened": doc_access_count > 0 or bool(r.get("first_document_accessed_at")),
            "doc_access_count": doc_access_count,
            "doc_downloaded": doc_download_count > 0,
            "doc_download_count": doc_download_count,
            "submitted_at": r.get("submitted_at"),
            "accepted_at": r.get("accepted_at"),
            "delivered_at": r.get("delivered_at"),
            "bounced_at": r.get("bounced_at"),
            "failed_at": r.get("failed_at"),
            "created_at": r.get("created_at"),
            "delivery_events": [
                {
                    "id": e.get("event_id") or e.get("SK"),
                    "event_type": e.get("event_type"),
                    "event_timestamp": e.get("event_timestamp"),
                    "provider_message_id": e.get("provider_message_id"),
                    "details": e.get("details"),
                }
                for e in delivery_events
            ],
            "pixel_events": [
                {"event_timestamp": e.get("event_timestamp")}
                for e in pixel_events
            ],
            "document_events": doc_events,
        }

    # --- Historical SQLite Migration ---

    def migrate_from_sqlite(self, db) -> Dict[str, int]:
        """
        Idempotently migrates existing MessagingJob, MessagingRecipient, and EmailDeliveryEvent
        records from SQLAlchemy/SQLite into DynamoDB EmailTrackingHistory.
        """
        from app.models import MessagingJob, MessagingRecipient, EmailDeliveryEvent

        if not self.ensure_table(wait_active=True):
            raise RuntimeError("DynamoDB table EmailTrackingHistory is not available for migration.")

        jobs = db.query(MessagingJob).all()
        job_map = {j.id: j for j in jobs}
        migrated_jobs = 0
        for j in jobs:
            ok = self.put_job({
                "id": j.id,
                "title": j.title,
                "channel": j.channel,
                "status": j.status,
                "total_recipients": j.total_recipients,
                "valid_recipients": j.valid_recipients,
                "processed_count": j.processed_count,
                "accepted_count": j.accepted_count,
                "delivered_count": j.delivered_count,
                "failed_count": j.failed_count,
                "skipped_count": j.skipped_count,
                "template_subject": j.template_subject,
                "source_filename": j.source_filename,
                "created_at": j.created_at,
                "started_at": j.started_at,
                "completed_at": j.completed_at,
            })
            if ok:
                migrated_jobs += 1

        recipients = db.query(MessagingRecipient).all()
        migrated_recipients = 0
        for r in recipients:
            parent_job = job_map.get(r.job_id)
            ok = self.put_recipient_summary(
                {
                    "id": r.id,
                    "job_id": r.job_id,
                    "campaign_title": parent_job.title if parent_job else "Direct Dispatch",
                    "channel": parent_job.channel if parent_job else "email",
                    "row_index": r.row_index,
                    "raw_name": r.raw_name,
                    "raw_salutation": r.raw_salutation,
                    "raw_email": r.raw_email,
                    "raw_phone": r.raw_phone,
                    "normalized_name": r.normalized_name,
                    "normalized_salutation": r.normalized_salutation,
                    "normalized_email": r.normalized_email,
                    "normalized_phone": r.normalized_phone,
                    "personalized_subject": r.personalized_subject,
                    "status": r.status,
                    "is_valid_for_channel": r.is_valid_for_channel,
                    "skip_reason": r.skip_reason,
                    "error_message": r.error_message,
                    "provider_message_id": r.provider_message_id,
                    "document_id": r.document_id,
                    "document_filename": r.document_filename,
                    "document_link": r.document_link,
                    "submitted_at": r.submitted_at,
                    "accepted_at": r.accepted_at,
                    "delivered_at": r.delivered_at,
                    "bounced_at": r.bounced_at,
                    "failed_at": r.failed_at,
                    "first_opened_at": r.first_opened_at,
                    "last_opened_at": r.last_opened_at,
                    "open_count": r.open_count,
                    "first_document_accessed_at": r.first_document_accessed_at,
                    "last_document_accessed_at": r.last_document_accessed_at,
                    "document_access_count": r.document_access_count,
                    "document_download_count": r.document_download_count,
                    "created_at": r.created_at,
                    "updated_at": r.updated_at,
                },
                overwrite=False,
            )
            if ok:
                migrated_recipients += 1

        events = db.query(EmailDeliveryEvent).all()
        migrated_events = 0
        for e in events:
            ok = self.put_event({
                "id": e.id,
                "recipient_id": e.recipient_id,
                "job_id": e.job_id,
                "event_type": e.event_type,
                "event_timestamp": e.event_timestamp,
                "provider_message_id": e.provider_message_id,
                "details": e.details,
                "created_at": e.created_at,
            })
            if ok:
                migrated_events += 1

        return {
            "jobs": migrated_jobs,
            "recipients": migrated_recipients,
            "events": migrated_events,
        }


dynamodb_tracking = DynamoDBTrackingService()
