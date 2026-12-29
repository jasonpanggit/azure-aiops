"""Identifiers must not reach process logs."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from onboarding.log_redaction import TraceId, install_log_redaction, log_ref

ROOT = Path(__file__).resolve().parents[1]
SUB = "11111111-1111-1111-1111-111111111111"
REF = log_ref(SUB)
ARM = f"/subscriptions/{SUB}/resourceGroups/example-rg/providers/Microsoft.Compute/virtualMachines/example-vm"


@pytest.fixture
def emitted():
    """Format records the way a stream handler does, from a logger with no special setup."""
    previous = logging.getLogRecordFactory()
    install_log_redaction()
    install_log_redaction()  # installing twice must not stack
    lines: list[str] = []

    class _Capture(logging.Handler):
        def emit(self, record):
            lines.append(self.format(record))

    logger = logging.getLogger("example.third_party")
    handler = _Capture()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield logger, lines
    finally:
        logger.removeHandler(handler)
        logging.setLogRecordFactory(previous)


def test_identifiers_are_removed_from_messages_arguments_and_exception_objects(emitted):
    logger, lines = emitted
    error = RuntimeError(f"denied on {ARM}")
    logger.info(f"literal {SUB}")
    logger.info("encoded %s", ARM.replace("/", "%2F"))
    logger.warning("failed for %s after %d tries: %s / %r", SUB, 3, error, error)
    logger.warning("context %(where)s", {"where": ARM})

    text = "\n".join(lines)
    assert SUB not in text and "example-rg" not in text and "example-vm" not in text
    assert lines[0] == f"literal {REF}"
    assert lines[2] == (
        f"failed for {REF} after 3 tries: denied on /<resource> / RuntimeError('denied on /<resource>')"
    )


def test_tracebacks_keep_the_type_and_frames_but_not_identifiers(emitted):
    logger, lines = emitted
    try:
        try:
            raise KeyError(SUB)
        except KeyError as cause:
            raise ValueError(f"lookup failed for {ARM}") from cause
    except ValueError:
        logger.exception("request failed")

    assert "ValueError: lookup failed for /<resource>" in lines[0]
    assert f"KeyError: '{REF}'" in lines[0]
    assert "test_tracebacks_keep_the_type_and_frames_but_not_identifiers" in lines[0]
    assert SUB not in lines[0] and "example-vm" not in lines[0]


def test_trace_ids_and_code_templates_are_left_alone(emitted):
    logger, lines = emitted
    logger.info("correlation_id=%s", TraceId(SUB))
    logger.info("GET /subscriptions/%s failed in %.1f s", SUB, 1.25)

    assert lines == [f"correlation_id={SUB}", f"GET /subscriptions/{REF} failed in 1.2 s"]


def test_identifiers_split_between_template_and_arguments_are_still_removed(emitted):
    logger, lines = emitted
    logger.info("/subscriptions/%s/resourceGroups/%s for %s", SUB, "example-rg", TraceId(SUB))
    logger.info("scope /providers/Microsoft.Management/managementGroups/%s", "example-group")
    logger.info("/subscriptions/%s/providers/Microsoft.Compute/virtualMachines/%s", SUB, "example-vm")
    logger.info("/resourceGroups/%s/providers/Microsoft.Web/sites/%s", "example(rg)", "example-site")

    assert lines[0] == f"/<resource> for {SUB}"
    assert lines[2:] == ["/<resource>", "/<resource>"]
    assert "example-group" not in lines[1]


def test_formatting_errors_and_secret_references_do_not_expose_identifiers(emitted):
    logger, lines = emitted
    logger.info(f"subscription={SUB} count=%d", "many")
    logger.error("secret akv://example-vault/secrets/example-spn is empty")
    logger.error("GET https://example-vault.vault.azure.net/secrets/example-spn/0123abc failed")

    assert lines[0] == f"subscription={REF} count=%d % ('many',)"
    assert lines[1] == f"secret {log_ref('akv://example-vault/secrets/example-spn')} is empty"
    assert not any(part in lines[2] for part in ("example-vault", "example-spn", "0123abc"))


def test_quoted_connection_ids_in_exception_messages_are_hashed_once(emitted):
    logger, lines = emitted
    logger.error("%s", RuntimeError("Discovery failed for connection 'example-private'"))
    logger.error("Subscription is already onboarded as 'example-private'")

    ref = log_ref("example-private")
    assert lines == [
        f"Discovery failed for connection '{ref}'",
        f"Subscription is already onboarded as '{ref}'",
    ]


def test_every_deployed_python_job_installs_redaction():
    terraform = "".join(path.read_text() for path in (ROOT / "infra" / "terraform").glob("*.tf"))
    modules = re.findall(r'"-m",\s*"([a-z_]+\.[a-z_.]+)"', terraform)
    files = [ROOT / "src" / f"{name.replace('.', '/')}.py" for name in modules]
    files += [ROOT / "scripts" / name for name in re.findall(r'"/app/scripts/([a-z_]+\.py)"', terraform)]

    assert len(set(files)) >= 9
    assert [str(path) for path in files if "install_log_redaction()" not in path.read_text()] == []


def test_log_ref_is_stable_and_does_not_contain_the_value():
    assert log_ref("conn-example") == log_ref("conn-example")
    assert log_ref("conn-example") != log_ref("conn-other")
    assert "conn-example" not in log_ref("conn-example")
