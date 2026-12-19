from __future__ import annotations

import logging
import math
import time
from typing import Any, Callable, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


def safe_float(value: Any) -> float | None:
    """Convert value to a finite float or return None."""
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(num) or math.isinf(num):
        return None
    return num


def retry_call(
    func: Callable[[], T],
    retries: int = 3,
    delay: float = 1.5,
    backoff: float = 2.0,
    label: str = "operation",
) -> T:
    """Run a callable with exponential backoff retries."""
    last_exc: Exception | None = None
    wait = delay
    for attempt in range(1, retries + 1):
        try:
            return func()
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < retries:
                logger.warning(
                    "%s failed (attempt %d/%d): %s. Retrying in %.1fs...",
                    label,
                    attempt,
                    retries,
                    exc,
                    wait,
                )
                time.sleep(wait)
                wait *= backoff
            else:
                logger.error("%s failed after %d attempts: %s", label, retries, exc)
    assert last_exc is not None
    raise last_exc
