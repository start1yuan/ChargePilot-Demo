"""Bounded transport retries; unknown usage remains conservatively reserved."""

import random
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from openai import APIConnectionError, APIStatusError


def retry_delay(exc, attempt, base):
    if isinstance(exc, APIStatusError):
        if exc.status_code not in {429, 500, 502, 503, 504}:
            return None
        value = exc.response.headers.get("retry-after")
        if value:
            try:
                return max(0, float(value))
            except ValueError:
                try:
                    return max(
                        0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
                    )
                except (TypeError, ValueError, OverflowError):
                    pass
    elif not isinstance(exc, APIConnectionError):
        return None
    return base * 2**attempt * random.uniform(0.8, 1.2)


def within_deadline(ledger, delay):
    return delay < getattr(ledger, "deadline", float("inf")) - time.monotonic()
