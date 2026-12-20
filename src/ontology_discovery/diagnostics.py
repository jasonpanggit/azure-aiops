"""Opt-in, content-free timing for the finite discovery CLI."""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from enum import Enum


class Stage(Enum):
    INITIALIZE = "initialize"
    RUN = "run"
    CLOSE = "close"


def _emit(message: str) -> None:
    with suppress(OSError, ValueError):
        sys.stderr.write(f"{message}\n")


@contextmanager
def timed_stage(enabled: bool, stage: Stage) -> Iterator[None]:
    """Report only a fixed stage, outcome and duration; never exception content."""
    if not enabled:
        yield
        return

    started = time.monotonic()
    _emit(f"ontology_stage event=start stage={stage.value}")
    try:
        yield
    except BaseException:
        elapsed = (time.monotonic() - started) * 1000
        _emit(f"ontology_stage event=interrupted stage={stage.value} elapsed_ms={elapsed:.1f}")
        raise
    else:
        elapsed = (time.monotonic() - started) * 1000
        _emit(f"ontology_stage event=complete stage={stage.value} elapsed_ms={elapsed:.1f}")
