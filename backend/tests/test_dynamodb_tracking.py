import os
os.environ["DISABLE_SQLALCHEMY_CEXT"] = "1"
import re
import sys
import uuid
import json
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

import pytest
from botocore.exceptions import ClientError

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.database import SessionLocal, init_db
from app.models import MessagingJob, MessagingRecipient, EmailDeliveryEvent
from app.messaging.dynamodb_tracking import DynamoDBTrackingService


class FakeDynamoTable:
    """In-memory DynamoDB table simulator supporting PutItem, GetItem, UpdateItem, Query, Scan."""

    def __init__(self):
        self.items: Dict[tuple, Dict[str, Any]] = {}

    def put_item(self, Item: Dict[str, Any], ConditionExpression: Optional[str] = None, **_kwargs):
        key = (Item["PK"], Item["SK"])
        if ConditionExpression and "attribute_not_exists(PK)" in ConditionExpression:
            if key in self.items:
                raise ClientError(
                    {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Item exists"}},
                    "PutItem",
                )
        self.items[key] = dict(Item)
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def get_item(self, Key: Dict[str, str], **_kwargs):
        key = (Key["PK"], Key["SK"])
        item = self.items.get(key)
        return {"Item": dict(item)} if item else {}

    def update_item(
        self,
        Key: Dict[str, str],
        UpdateExpression: str,
        ExpressionAttributeNames: Optional[Dict[str, str]] = None,
        ExpressionAttributeValues: Optional[Dict[str, Any]] = None,
        **_kwargs,
    ):
        key = (Key["PK"], Key["SK"])
        item = self.items.setdefault(key, {"PK": Key["PK"], "SK": Key["SK"]})
        names = ExpressionAttributeNames or {}
        vals = ExpressionAttributeValues or {}

        # Split SET and ADD clauses
        expr = UpdateExpression.strip()
        add_part = ""
        set_part = expr
        if " ADD " in expr:
            set_part, add_part = expr.split(" ADD ", 1)
        if set_part.startswith("SET "):
            set_part = set_part[4:]
            for assign in [p.strip() for p in re.split(r",\s*(?![^()]*\))", set_part) if p.strip()]:
                lhs, rhs = [x.strip() for x in assign.split("=", 1)]
                attr_name = names.get(lhs, lhs)
                if rhs.startswith("if_not_exists("):
                    inner = rhs[len("if_not_exists("):-1]
                    _, val_key = [x.strip() for x in inner.split(",", 1)]
                    if attr_name not in item or item[attr_name] is None:
                        item[attr_name] = vals[val_key]
                else:
                    item[attr_name] = vals[rhs]

        if add_part:
            for add_expr in [p.strip() for p in add_part.split(",") if p.strip()]:
                parts = add_expr.split()
                attr_name = names.get(parts[0], parts[0])
                inc = vals[parts[1]]
                item[attr_name] = int(item.get(attr_name, 0) or 0) + int(inc)

        return {"Attributes": dict(item)}

    def query(self, **_kwargs):
        # Supports PK = RECIPIENT#<id> and SK begins_with EVENT#
        # Extract from stored items for simplicity
        # Inspect caller's KeyConditionExpression if possible, or return all EVENT# for matching PK
        kce = _kwargs.get("KeyConditionExpression")
        pk_val = None
        sk_prefix = None
        if kce is not None:
            # boto3 ConditionBase._values
            vals = getattr(kce, "_values", ())
            if len(vals) == 2:
                c1, c2 = vals
                pk_val = getattr(c1, "_values", (None, None))[1]
                sk_prefix = getattr(c2, "_values", (None, None))[1]
        matched = [
            dict(v)
            for (pk, sk), v in self.items.items()
            if (pk_val is None or pk == pk_val) and (sk_prefix is None or sk.startswith(sk_prefix))
        ]
        matched.sort(key=lambda x: x["SK"])
        return {"Items": matched}

    def scan(self, **_kwargs):
        matched = [
            dict(v)
            for (_, sk), v in self.items.items()
            if sk == "SUMMARY" and v.get("record_type") == "RECIPIENT" and v.get("channel") == "email"
        ]
        return {"Items": matched}


class FakeDynamoClient:
    def __init__(self):
        self.created_tables: List[Dict[str, Any]] = []
        self.table_exists = False
        self.waiter_called = False

    def describe_table(self, TableName: str):
        if not self.table_exists:
            raise ClientError(
                {"Error": {"Code": "ResourceNotFoundException", "Message": "Not found"}},
                "DescribeTable",
            )
        return {"Table": {"TableName": TableName, "TableStatus": "ACTIVE"}}

    def create_table(self, **kwargs):
        self.created_tables.append(kwargs)
        self.table_exists = True
        return {"TableDescription": {"TableName": kwargs["TableName"], "TableStatus": "CREATING"}}

    def get_waiter(self, name: str):
        client_ref = self

        class _Waiter:
            def wait(self, **_kw):
                client_ref.waiter_called = True

        return _Waiter()


def _make_service(fake_table: FakeDynamoTable, fake_client: FakeDynamoClient) -> DynamoDBTrackingService:
    svc = DynamoDBTrackingService()
    svc._client = fake_client
    svc._table = fake_table
    svc._table_ready = True
    svc.is_configured = lambda: True  # type: ignore[method-assign]
    return svc


def test_ensure_table_creates_provisioned_5_5():
    fake_table = FakeDynamoTable()
    fake_client = FakeDynamoClient()
    svc = DynamoDBTrackingService()
    svc._client = fake_client
    svc._table = fake_table
    svc.is_configured = lambda: True  # type: ignore[method-assign]

    assert svc.ensure_table(wait_active=True) is True
    assert fake_client.waiter_called is True
    assert len(fake_client.created_tables) == 1
    spec = fake_client.created_tables[0]
    assert spec["TableName"] == "EmailTrackingHistory"
    assert spec["BillingMode"] == "PROVISIONED"
    assert spec["ProvisionedThroughput"] == {"ReadCapacityUnits": 5, "WriteCapacityUnits": 5}
    assert spec["KeySchema"] == [
        {"AttributeName": "PK", "KeyType": "HASH"},
        {"AttributeName": "SK", "KeyType": "RANGE"},
    ]


def test_tracking_lifecycle_and_restart_persistence():
    fake_table = FakeDynamoTable()
    fake_client = FakeDynamoClient()
    svc = _make_service(fake_table, fake_client)

    job_id = str(uuid.uuid4())
    rec_id = str(uuid.uuid4())
    t0 = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)

    assert svc.put_job({"id": job_id, "title": "Notice Batch 1", "channel": "email", "status": "queued"})
    assert svc.put_recipient_summary({
        "id": rec_id,
        "job_id": job_id,
        "campaign_title": "Notice Batch 1",
        "channel": "email",
        "row_index": 0,
        "raw_name": "Test Client",
        "normalized_name": "Test Client",
        "raw_email": "client@example.com",
        "normalized_email": "client@example.com",
        "personalized_subject": "Case Hearing Notice",
        "status": "pending",
        "created_at": t0,
    })

    # Dispatch sent -> delivered -> email_opened -> document_viewed -> document_downloaded
    assert svc.update_dispatch_status(
        rec_id,
        status="sent",
        submitted_at=t0 + timedelta(seconds=5),
        accepted_at=t0 + timedelta(seconds=6),
        provider_message_id="<msg-123@brevo.com>",
    )
    assert svc.find_recipient_id_by_message_id("<msg-123@brevo.com>") == rec_id

    assert svc.update_dispatch_status(rec_id, status="delivered", delivered_at=t0 + timedelta(seconds=15))

    # Open events (preserving earliest & latest + deduplicating within 5s)
    open_t1 = t0 + timedelta(minutes=2)
    open_t2 = t0 + timedelta(minutes=10)
    assert svc.record_email_open(rec_id, event_ts=open_t1, details=json.dumps({"source": "pixel"})) is True
    assert svc.record_email_open(rec_id, event_ts=open_t1 + timedelta(seconds=2), details=json.dumps({"source": "pixel"})) is False
    assert svc.record_email_open(rec_id, event_ts=open_t2, details=json.dumps({"source": "pixel"})) is True

    # Document view & downloads
    dl_t1 = t0 + timedelta(minutes=15)
    dl_t2 = t0 + timedelta(minutes=20)
    assert svc.record_document_event(rec_id, "document_viewed", t0 + timedelta(minutes=12)) is True
    assert svc.record_document_event(rec_id, "document_downloaded", dl_t1) is True
    assert svc.record_document_event(rec_id, "document_downloaded", dl_t2) is True

    # Simulate backend restart with fresh service instance pointing to same DynamoDB table
    svc_restarted = _make_service(fake_table, fake_client)

    clients_page = svc_restarted.get_clients_tracking_paginated(search="client@example.com")
    assert clients_page["total_clients"] == 1
    c = clients_page["clients"][0]
    assert c["open_count"] == 2
    assert c["document_access_count"] == 1
    assert c["document_download_count"] == 2
    assert c["first_opened_at"] == open_t1.isoformat()
    assert c["last_opened_at"] == open_t2.isoformat()

    detail = svc_restarted.get_client_tracking_detail("client@example.com")
    assert detail is not None
    assert detail["total_emails"] == 1
    assert len(detail["emails"][0]["events"]) == 5

    batch = svc_restarted.get_batch_email_activity(search="Test Client")
    assert batch["total"] == 1
    assert batch["items"][0]["doc_download_count"] == 2
    assert batch["items"][0]["email_opened"] is True

    history = svc_restarted.get_recipient_email_history(rec_id)
    assert history is not None
    assert history["doc_download_count"] == 2
    assert len(history["pixel_events"]) == 2
    assert len(history["document_events"]) == 3


def test_sqlite_migration_idempotent():
    init_db()
    db = SessionLocal()
    fake_table = FakeDynamoTable()
    fake_client = FakeDynamoClient()
    fake_client.table_exists = True
    svc = _make_service(fake_table, fake_client)

    job_id = str(uuid.uuid4())
    rec_id = str(uuid.uuid4())
    evt_id = str(uuid.uuid4())
    try:
        j = MessagingJob(
            id=job_id,
            title="Migration Test Job",
            channel="email",
            status="completed",
            template_body="Hello",
        )
        r = MessagingRecipient(
            id=rec_id,
            job_id=job_id,
            row_index=0,
            normalized_name="Mig User",
            normalized_email=f"mig-{rec_id[:8]}@example.com",
            status="delivered",
            open_count=1,
            document_download_count=3,
        )
        e = EmailDeliveryEvent(
            id=evt_id,
            recipient_id=rec_id,
            job_id=job_id,
            event_type="delivered",
            event_timestamp=datetime.now(timezone.utc),
        )
        db.add_all([j, r, e])
        db.commit()

        res1 = svc.migrate_from_sqlite(db)
        assert res1["jobs"] >= 1
        assert res1["recipients"] >= 1
        assert res1["events"] >= 1

        # Running migration a second time must be idempotent (no duplicate events)
        count_before = len(fake_table.items)
        svc.migrate_from_sqlite(db)
        assert len(fake_table.items) == count_before

        hist = svc.get_recipient_email_history(rec_id)
        assert hist is not None
        assert hist["doc_download_count"] == 3
    finally:
        db.query(EmailDeliveryEvent).filter(EmailDeliveryEvent.id == evt_id).delete()
        db.query(MessagingRecipient).filter(MessagingRecipient.id == rec_id).delete()
        db.query(MessagingJob).filter(MessagingJob.id == job_id).delete()
        db.commit()
        db.close()
