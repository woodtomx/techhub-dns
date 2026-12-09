"""Timeouts and retry classification for order reads from InFlow."""

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx


BACKGROUND_ORDER_READ_TIMEOUT = httpx.Timeout(5.0, read=15.0)
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def is_retryable_read_error(error: Exception) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in RETRYABLE_STATUS
    return isinstance(error, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError))


def retry_after_seconds(error: Exception) -> float:
    if not isinstance(error, httpx.HTTPStatusError):
        return 0
    value = error.response.headers.get("Retry-After")
    if not value:
        return 0
    if value.isascii() and value.isdigit() and len(value) <= 9:
        return int(value)
    try:
        deadline = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return max(0, (deadline - datetime.now(UTC)).total_seconds())
