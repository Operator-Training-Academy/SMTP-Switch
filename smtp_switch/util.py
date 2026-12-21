"""Small shared helpers."""

from __future__ import annotations

import random
from calendar import monthrange
from datetime import UTC, datetime, timedelta
from typing import Literal

ResetDay = int | Literal["last"]


def utcnow() -> datetime:
    """Timezone-naive UTC now.

    We keep every stored timestamp naive-UTC so comparisons are consistent
    across SQLite (which does not preserve tzinfo) and in-memory values.
    """
    return datetime.now(UTC).replace(tzinfo=None)


def backoff_delay(
    attempt: int,
    *,
    base_seconds: float,
    max_seconds: float,
    jitter_ratio: float = 0.2,
) -> float:
    """Exponential backoff with full-jitter, clamped to ``max_seconds``.

    ``attempt`` is 1-based (first retry -> attempt=1).
    """
    raw = base_seconds * (2 ** max(0, attempt - 1))
    capped = min(raw, max_seconds)
    if jitter_ratio <= 0:
        return capped
    spread = capped * jitter_ratio
    return max(0.0, capped - spread + random.random() * 2 * spread)


def monthly_window(now: datetime, reset_day: ResetDay) -> tuple[str, datetime]:
    """Return the active billing month and its exclusive UTC end boundary."""
    anchor = 31 if reset_day == "last" else reset_day
    first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def boundary(month: datetime) -> datetime:
        last = monthrange(month.year, month.month)[1]
        return month.replace(day=min(anchor, last))

    reset = boundary(first)
    if now < reset:
        return (first - timedelta(days=1)).strftime("%Y-%m"), reset
    return first.strftime("%Y-%m"), boundary(first + timedelta(days=31))


def month_period_key(now: datetime, reset_day: ResetDay) -> str:
    return monthly_window(now, reset_day)[0]


def day_period_key(now: datetime) -> str:
    return now.strftime("%Y-%m-%d")
