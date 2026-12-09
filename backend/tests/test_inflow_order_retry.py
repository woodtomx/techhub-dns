import base64
import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta
from unittest.mock import Mock

import httpx
import pytest
from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")

from app import database, scheduler
from app.api.routes.inflow import bp as inflow_bp
from app.config import settings
from app.models.inflow_order_retry import InflowOrderRetry
from app.models.order import Order
from app.services import inflow_order_retry_service
from app.services.inflow_order_retry_service import CLAIM_LIFETIME, InflowOrderRetryService
from app.services.inflow_read_policy import BACKGROUND_ORDER_READ_TIMEOUT
from app.services.inflow_service import InflowService


SALES_ORDER_ID = "ff331d43-09c5-472b-a7ea-2ca99b119e68"
SECRET = "test-signing-secret"
PICKED_ORDER = {
    "salesOrderId": SALES_ORDER_ID,
    "orderNumber": "TH-RETRY-TEST",
    "inventoryStatus": "started",
    "pickLines": [{"productId": "demo-product"}],
    "shippingAddress": {"city": "Houston"},
}


@pytest.fixture
def retry_app(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'order-retry.sqlite'}")
    database.Base.metadata.create_all(engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(settings, "inflow_webhook_secret", SECRET)
    app = Flask(__name__)
    app.register_blueprint(inflow_bp, url_prefix="/api/inflow")
    try:
        yield app.test_client(), engine
    finally:
        engine.dispose()


def send_update(client):
    payload = json.dumps({"event": "salesOrder.updated", "salesOrderId": SALES_ORDER_ID}).encode()
    signature = base64.b64encode(hmac.digest(SECRET.encode(), payload, hashlib.sha256)).decode()
    return client.post(
        "/api/inflow/webhook", data=payload, headers={"x-inflow-hmac-sha256": signature},
    )


def test_timed_out_webhooks_import_once_after_scheduler_restart(retry_app, monkeypatch):
    client, engine = retry_app
    fetch = Mock(side_effect=[httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"), PICKED_ORDER])
    monkeypatch.setattr(InflowService, "get_order_by_id_sync", fetch)
    broadcast = Mock()
    monkeypatch.setattr(scheduler.broadcast_dedup, "request_broadcast", broadcast)
    for _ in range(2):
        response = send_update(client)
        assert response.status_code == 200
        assert response.json["status"] == "queued"

    with database.get_db() as db:
        assert db.query(InflowOrderRetry).count() == 1
        assert db.query(Order).count() == 0
        # Simulate a worker crash after committing a claim.
        job = db.query(InflowOrderRetry).one()
        job.claim_token = "interrupted-worker"
        job.next_attempt_at += CLAIM_LIFETIME
        expired_at = job.next_attempt_at + timedelta(seconds=1)
        db.commit()

    # Close pooled connections and start a new scheduler pass on the persisted database.
    engine.dispose()
    monkeypatch.setattr(inflow_order_retry_service, "_utc_now", lambda: expired_at)
    scheduler.sync_pending_inflow_orders()
    scheduler.sync_pending_inflow_orders()
    with database.get_db() as db:
        order = db.query(Order).one()
        assert order.inflow_sales_order_id == SALES_ORDER_ID
        assert order.status == "picked"
        assert db.query(InflowOrderRetry).count() == 0
    assert fetch.call_count == 3
    assert fetch.call_args.kwargs == {"timeout": BACKGROUND_ORDER_READ_TIMEOUT}
    broadcast.assert_called_once()


def test_webhook_reports_failure_if_queue_cannot_be_saved(retry_app, monkeypatch):
    client, _ = retry_app
    monkeypatch.setattr(InflowService, "get_order_by_id_sync", Mock(side_effect=httpx.ReadTimeout("slow")))
    monkeypatch.setattr(InflowOrderRetryService, "enqueue", Mock(side_effect=RuntimeError("DB down")))
    assert send_update(client).status_code == 500
    with database.get_db() as db:
        assert db.query(InflowOrderRetry).count() == 0


def test_retry_rechecks_eligibility_and_retains_update_during_claim(retry_app, monkeypatch):
    _, _engine = retry_app
    with database.get_db() as db:
        InflowOrderRetryService(db).enqueue(sales_order_id=SALES_ORDER_ID, order_number=None)

    def unpicked_with_new_update(*_args, **_kwargs):
        with database.get_db() as db:
            InflowOrderRetryService(db).enqueue(sales_order_id=SALES_ORDER_ID, order_number=None)
        return {**PICKED_ORDER, "pickLines": []}

    monkeypatch.setattr(InflowService, "get_order_by_id_sync", unpicked_with_new_update)
    with database.get_db() as db:
        assert InflowOrderRetryService(db).process_pending() == 0
        assert db.query(Order).count() == 0
        assert db.query(InflowOrderRetry).one().claim_token is None

    monkeypatch.setattr(InflowService, "get_order_by_id_sync", Mock(return_value=PICKED_ORDER))
    with database.get_db() as db:
        assert InflowOrderRetryService(db).process_pending() == 1
        assert db.query(Order).count() == 1
        assert db.query(InflowOrderRetry).count() == 0


def test_background_retry_backs_off_and_stops_after_four_failures(retry_app, monkeypatch, caplog):
    now = datetime(2026, 12, 9, 12)
    monkeypatch.setattr(inflow_order_retry_service, "_utc_now", lambda: now)
    fetch = Mock(side_effect=httpx.ReadTimeout("slow"))
    monkeypatch.setattr(InflowService, "get_order_by_id_sync", fetch)
    with database.get_db() as db:
        retry = InflowOrderRetryService(db)
        retry.enqueue(sales_order_id=SALES_ORDER_ID, order_number=None)
        for attempt, delay in enumerate((30, 60, 120), 1):
            assert retry.process_pending() == 0
            job = db.query(InflowOrderRetry).one()
            assert job.attempts == attempt
            assert job.next_attempt_at == now + timedelta(seconds=delay)
            assert retry.process_pending() == 0
            assert fetch.call_count == attempt
            now += timedelta(seconds=delay)
        assert retry.process_pending() == 0
        assert fetch.call_count == 4
        assert db.query(InflowOrderRetry).count() == 0
        assert "InFlow order retry stopped" in caplog.text


def test_bulk_poll_retries_transient_page_reads(monkeypatch):
    service = InflowService()
    fetch = Mock(side_effect=[httpx.ReadTimeout("slow"), [PICKED_ORDER]])
    monkeypatch.setattr(service, "fetch_orders_sync", fetch)
    sleep = Mock()
    monkeypatch.setattr("app.services.inflow_service.time.sleep", sleep)
    assert service.sync_recent_started_orders_sync(max_pages=1) == [PICKED_ORDER]
    assert fetch.call_count == 2
    assert fetch.call_args.kwargs["timeout"] is BACKGROUND_ORDER_READ_TIMEOUT
    sleep.assert_called_once_with(1)
