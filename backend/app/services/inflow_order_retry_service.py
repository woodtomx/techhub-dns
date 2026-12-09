"""Retry webhook order lookups in the Always-on scheduler."""

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.models.inflow_order_retry import InflowOrderRetry
from app.services.inflow_read_policy import (
    BACKGROUND_ORDER_READ_TIMEOUT,
    is_retryable_read_error,
    retry_after_seconds,
)
from app.services.inflow_service import InflowService
from app.services.order_service import OrderService


logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 4
CLAIM_LIFETIME = timedelta(minutes=5)


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class InflowOrderRetryService:
    def __init__(self, db: Session):
        self.db = db

    def enqueue(
        self, *, sales_order_id: str | None, order_number: str | None, delay: float = 0
    ) -> None:
        """Commit one job per identifier before the webhook is acknowledged."""
        identity = f"id:{sales_order_id}" if sales_order_id else f"number:{order_number}"
        key = hashlib.sha256(identity.casefold().encode()).hexdigest()
        for attempt in range(2):
            if self.db.get(InflowOrderRetry, key):
                updated = self.db.query(InflowOrderRetry).filter_by(key=key).update(
                    {InflowOrderRetry.generation: InflowOrderRetry.generation + 1},
                    synchronize_session=False,
                )
                if updated:
                    self.db.commit()
                    return

            self.db.add(InflowOrderRetry(
                key=key,
                sales_order_id=sales_order_id,
                order_number=order_number,
                next_attempt_at=_utc_now() + timedelta(seconds=delay),
            ))
            try:
                self.db.commit()
                return
            except IntegrityError:
                # Another webhook committed this key after our read.
                self.db.rollback()
                if attempt == 1:
                    raise

    def process_pending(self, *, limit: int = 10) -> int:
        keys = [
            key for key, in self.db.query(InflowOrderRetry.key)
            .filter(InflowOrderRetry.next_attempt_at <= _utc_now())
            .order_by(InflowOrderRetry.next_attempt_at, InflowOrderRetry.key)
            .limit(limit)
        ]
        self.db.rollback()
        return sum(self._process(key) for key in keys)

    def _process(self, key: str) -> bool:
        now = _utc_now()
        job = (
            self.db.query(InflowOrderRetry)
            .filter(InflowOrderRetry.key == key, InflowOrderRetry.next_attempt_at <= now)
            .with_for_update()
            .first()
        )
        if job is None:
            self.db.rollback()
            return False

        claim = str(uuid4())
        sales_order_id, order_number = job.sales_order_id, job.order_number
        generation, attempt = job.generation, job.attempts + 1
        job.claim_token = claim
        job.next_attempt_at = now + CLAIM_LIFETIME
        self.db.commit()  # Release the database lock and connection before the InFlow read.

        imported = False
        error = None
        try:
            service = InflowService()
            order = None
            if sales_order_id:
                order = service.get_order_by_id_sync(sales_order_id, timeout=BACKGROUND_ORDER_READ_TIMEOUT)
            if order is None and order_number:
                order = service.get_order_by_number_sync(order_number, timeout=BACKGROUND_ORDER_READ_TIMEOUT)
            if order and service.is_started_and_picked(order):
                OrderService(self.db).create_order_from_inflow(order)
                imported = True
        except Exception as exc:
            error = exc
            self.db.rollback()

        job = (
            self.db.query(InflowOrderRetry)
            .filter_by(key=key, claim_token=claim)
            .populate_existing()
            .with_for_update()
            .first()
        )
        if job is None:
            self.db.rollback()
            return imported

        identifier = sales_order_id or order_number
        if error is not None:
            retryable = is_retryable_read_error(error) or isinstance(error, OperationalError)
            if retryable and attempt < MAX_ATTEMPTS:
                delay = max(30 * 2 ** (attempt - 1), retry_after_seconds(error))
                job.attempts = attempt
                job.claim_token = None
                job.next_attempt_at = _utc_now() + timedelta(seconds=delay)
                logger.warning(
                    "InFlow order lookup deferred: order=%s attempt=%s next_in=%.1fs error=%s",
                    identifier, attempt, delay, type(error).__name__,
                )
            else:
                self.db.delete(job)
                logger.error(
                    "InFlow order retry stopped: order=%s attempt=%s error=%s http_status=%s",
                    identifier, attempt, type(error).__name__,
                    getattr(getattr(error, "response", None), "status_code", None),
                )
        elif job.generation != generation:
            # An update was queued during this attempt. Read the latest order again.
            job.attempts = 0
            job.claim_token = None
            job.next_attempt_at = _utc_now()
        else:
            self.db.delete(job)
        self.db.commit()

        if error is None:
            logger.info(
                "InFlow order retry completed: order=%s attempt=%s outcome=%s",
                identifier, attempt, "imported" if imported else "missing_or_ineligible",
            )
        return imported
