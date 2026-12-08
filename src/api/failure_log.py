"""Rate-limited failure logging for background loops.

Background refresh loops retry every few seconds. While a dependency is down
(for example a paused Fabric capacity) they used to emit a full traceback per
attempt, ~700 lines an hour, which buries real faults. ``log_failure`` logs the
first occurrence of a failure signature with its traceback, then at most one
summary line per interval carrying the suppressed count. ``log_recovery`` marks
the end of an outage.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

DEFAULT_INTERVAL_SECONDS = 300.0


@dataclass
class _Entry:
    last_logged: float
    suppressed: int = 0


def _signature(
    event: str, fields: dict[str, object], exc: BaseException | None
) -> tuple[str, str, str]:
    context = ",".join(f"{key}={fields[key]}" for key in sorted(fields))
    return (event, context, type(exc).__name__ if exc is not None else "")


class FailureLogger:
    def __init__(
        self,
        *,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._interval = interval_seconds
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str, str], _Entry] = {}

    def failure(
        self,
        logger: logging.Logger,
        event: str,
        exc: BaseException | None = None,
        *,
        level: int = logging.ERROR,
        **fields: object,
    ) -> bool:
        """Log ``event`` unless the same signature was logged within the interval.

        The signature is the event name plus the exception type, so a different
        failure mode of the same loop is never hidden behind an earlier one.
        Returns True when a line was emitted.
        """
        signature = _signature(event, fields, exc)
        now = self._monotonic()
        with self._lock:
            entry = self._entries.get(signature)
            if entry is None:
                self._entries[signature] = _Entry(last_logged=now)
                suppressed = 0
            elif now - entry.last_logged >= self._interval:
                suppressed = entry.suppressed
                entry.last_logged = now
                entry.suppressed = 0
            else:
                entry.suppressed += 1
                return False
        extra = "".join(f" {key}={value}" for key, value in fields.items())
        if suppressed:
            logger.log(
                level,
                "%s%s (repeated %d more times in the last %.0fs)",
                event,
                extra,
                suppressed,
                self._interval,
                exc_info=exc if exc is not None else None,
            )
        else:
            logger.log(
                level,
                "%s%s",
                event,
                extra,
                exc_info=exc if exc is not None else None,
            )
        return True

    def recovered(self, logger: logging.Logger, event: str, **fields: object) -> bool:
        """Log once that ``event`` (same fields) stopped failing.

        Only signatures with the same event and fields are forgotten, so one
        provider recovering never resets the throttle of another that still fails.
        """
        prefix = _signature(event, fields, None)[:2]
        with self._lock:
            keys = [key for key in self._entries if key[:2] == prefix]
            if not keys:
                return False
            suppressed = sum(self._entries.pop(key).suppressed for key in keys)
        extra = "".join(f" {key}={value}" for key, value in fields.items())
        logger.info("%s_recovered%s suppressed=%d", event, extra, suppressed)
        return True


FAILURES = FailureLogger()
