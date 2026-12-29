"""Keep Azure identifiers out of process logs.

Redaction happens where log records are created, so it covers every logger and handler that
formats a record, including third-party ones and exception tracebacks. It recognises identifier
*shapes*: GUIDs and ARM subscription, resource-group or management-group paths. Free-form names,
such as connection IDs or resource names on their own, have no shape to recognise; pass those
through :func:`log_ref` at the call site. A handler that reads ``exc_info`` or ``extra`` fields
directly (a structured exporter, none today) would bypass this.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sys
import traceback
from collections.abc import Mapping
from typing import Any

# Parentheses are legal in resource-group names. A backslash ends a match, so logged JSON survives.
_ARM_PATH = re.compile(
    r"(?i)(?:/|%2F)(?:subscriptions|resourceGroups|managementGroups)(?:/|%2F)"
    r"(?P<tail>[^\s'\"\\\[\]{}<>,;|?]+)"
)
_GUID = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}(?![0-9a-fA-F])")
_SECRET_REFERENCE = re.compile(
    r"(?i)\b(?:akv|keyvault)://[A-Za-z0-9_/-]+"
    r"|[A-Za-z0-9-]+\.vault\.(?:azure\.net|azure\.cn|usgovcloudapi\.net)"  # Key Vault host
    r"|(?<=/secrets/)[A-Za-z0-9/-]+"  # secret name and version in a Key Vault URL or path
)
_REF_ONLY = re.compile(r"ref-[0-9a-f]{10}[).:]*")
# Connection IDs are free-form, so they are found by how this codebase words its messages.
_QUOTED_CONNECTION = re.compile(r"(?i)(?:(?<=connection )|(?<=onboarded as ))'([^'\n]+)'")


def redact(text: str) -> str:
    """Replace ARM paths with a placeholder, and other identifiers with a :func:`log_ref`.

    Covers GUIDs, Key Vault references and quoted connection IDs. Internal record IDs are GUIDs
    too, so a stable stand-in keeps related lines matchable.
    """
    text = _QUOTED_CONNECTION.sub(
        lambda match: match.group(0)
        if _REF_ONLY.fullmatch(match.group(1))
        else f"'{log_ref(match.group(1))}'",
        text,
    )
    text = _SECRET_REFERENCE.sub(lambda match: log_ref(match.group(0)), text)
    text = _ARM_PATH.sub(
        lambda match: match.group(0) if _REF_ONLY.fullmatch(match.group("tail")) else "/<resource>",
        text,
    )
    return _GUID.sub(lambda match: log_ref(match.group(0).lower()), text)


def log_ref(value: object) -> str:
    """A short stable stand-in for a free-form identifier, so related log lines still match."""
    return "ref-" + hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:10]


class TraceId(str):
    """A request correlation ID: a random trace token, logged as received."""


class _Redacted:
    def __init__(self, value: object) -> None:
        self._value = value

    def __str__(self) -> str:
        return redact(str(self._value))

    def __repr__(self) -> str:
        return redact(repr(self._value))


def _clean(value: Any) -> Any:
    # Numbers stay numbers so that %d and %.2f keep working.
    if value is None or isinstance(value, TraceId | int | float):
        return value
    if isinstance(value, str):
        return redact(value)
    try:
        printed = (str(value), repr(value))
    except Exception:  # noqa: BLE001 - logging must never raise into the caller
        return "<unprintable>"
    return _Redacted(value) if any(redact(text) != text for text in printed) else value


def _redact_rendered(record: logging.LogRecord) -> None:
    """Catch identifiers that only appear once the template and its arguments are joined."""
    values = record.args.values() if isinstance(record.args, Mapping) else record.args
    traces = [value for value in values if isinstance(value, TraceId)]
    try:
        rendered = record.getMessage()
    except Exception:  # noqa: BLE001 - logging must never raise into the caller
        # A handler would print the raw template and arguments to report this.
        try:
            record.msg = redact(f"{record.msg} % {record.args!r}")
        except Exception:  # noqa: BLE001
            record.msg = "<unprintable log message>"
        record.args = None
        return
    for index, trace in enumerate(traces):
        rendered = rendered.replace(trace, f"\0{index}\0")
    cleaned = redact(rendered)
    if cleaned == rendered:
        return
    for index, trace in enumerate(traces):
        cleaned = cleaned.replace(f"\0{index}\0", trace)
    record.msg, record.args = cleaned, None


def install_log_redaction() -> None:
    """Redact identifiers in every log record this process creates. Safe to call repeatedly."""
    previous = logging.getLogRecordFactory()
    if getattr(previous, "redacts_identifiers", False):
        return

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        if record.args:
            if isinstance(record.args, Mapping):
                record.args = {key: _clean(value) for key, value in record.args.items()}
            else:
                record.args = tuple(_clean(value) for value in record.args)
            # Uvicorn's access formatter unpacks args, so they must survive there.
            if record.name != "uvicorn.access":
                _redact_rendered(record)
        else:
            record.msg = _clean(record.msg)
        if record.exc_info and record.exc_info[0] is not None:
            # Formatters reuse exc_text when it is already set.
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
        return record

    factory.redacts_identifiers = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)

    def print_uncaught(kind: type[BaseException], value: BaseException, trace: Any) -> None:
        sys.stderr.write(redact("".join(traceback.format_exception(kind, value, trace))))

    # A crash before or outside logging (for example at start-up) is printed by the interpreter.
    sys.excepthook = print_uncaught
