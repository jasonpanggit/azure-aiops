from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from fabric_pipelines.gold_grounding_contract import (
    GoldGroundedCitation,
    GoldGroundedFinding,
    parse_gold_grounded_findings,
)


def _valid_citation() -> dict[str, object]:
    return {
        "gold_table": "gold_business_service_health",
        "row_key": "row-1",
        "as_of": "2026-09-01T00:00:00Z",
        "confidence": 0.7,
    }


def _valid_finding_payload() -> dict[str, object]:
    return {
        "finding_id": "finding-1",
        "resource_ids": ["/subscriptions/sub-1/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm1"],
        "citations": [_valid_citation()],
        "scope_ok": True,
        "summary": "Service is healthy.",
    }


def test_gold_grounded_citation_requires_mandatory_fields() -> None:
    citation = GoldGroundedCitation.model_validate(_valid_citation())
    assert citation.as_of == datetime(2026, 9, 1, 0, 0, 0, tzinfo=UTC)

    with pytest.raises(ValidationError):
        GoldGroundedCitation.model_validate({
            **_valid_citation(),
            "gold_table": "",
        })
    with pytest.raises(ValidationError):
        GoldGroundedCitation.model_validate({
            **_valid_citation(),
            "row_key": "",
        })
    with pytest.raises(ValidationError):
        GoldGroundedCitation.model_validate({
            **_valid_citation(),
            "confidence": 1.1,
        })
    with pytest.raises(ValidationError):
        GoldGroundedCitation.model_validate({
            **_valid_citation(),
            "as_of": "not-a-date",
        })


def test_gold_grounded_finding_requires_at_least_one_citation() -> None:
    with pytest.raises(ValidationError):
        GoldGroundedFinding.model_validate({
            **_valid_finding_payload(),
            "citations": [],
        })


def test_gold_grounded_finding_requires_scoped_resource_ids() -> None:
    with pytest.raises(ValidationError, match="resource_ids must be full ARM resource IDs"):
        GoldGroundedFinding.model_validate({
            **_valid_finding_payload(),
            "resource_ids": ["vm-1"],
        })


def test_parse_gold_grounded_findings_skips_prose_and_parses_json_lines() -> None:
    payload_line = GoldGroundedFinding.model_validate(_valid_finding_payload()).model_dump_json()
    lines = [
        "non-json preface",
        "```json",
        payload_line,
        "```",
        "footer",
    ]
    findings = parse_gold_grounded_findings("\n".join(lines))
    assert len(findings) == 1
    assert findings[0].finding_id == "finding-1"
    assert findings[0].degraded is False


def test_parse_gold_grounded_findings_fails_closed_on_malformed_evidence() -> None:
    lines = [
        "{bad json line",
        '{"finding_id":"missing-citations","resource_ids":["/subscriptions/sub-1/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm1"],"citations":[],"scope_ok":true,"summary":"x"}',
        '{"finding_id":"still-invalid","resource_ids":["bad-id"],"citations":[{"gold_table":"x","row_key":"y","as_of":"2026-09-01T00:00:00Z","confidence":0.7}],"scope_ok":true,"summary":"x"}',
    ]
    findings = parse_gold_grounded_findings(
        "\n".join(lines),
        tool_call_id="tool-1",
    )

    assert findings == []


@pytest.mark.parametrize("invalid_line", ["{bad json", '{"finding_id":"incomplete"}'])
@pytest.mark.parametrize("invalid_first", [False, True])
def test_parse_gold_grounded_findings_rejects_mixed_invalid_object_batches(
    invalid_line: str, invalid_first: bool
) -> None:
    valid_line = GoldGroundedFinding.model_validate(_valid_finding_payload()).model_dump_json()
    lines = [invalid_line, valid_line] if invalid_first else [valid_line, invalid_line]
    assert parse_gold_grounded_findings("\n".join(lines)) == []
