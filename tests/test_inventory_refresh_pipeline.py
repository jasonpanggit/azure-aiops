"""Contracts for the Fabric inventory refresh pipeline definition."""

import base64
import json

import pytest

from infra.scripts.push_inventory_refresh_pipeline import (
    build_definition_parts,
    build_pipeline_content,
)


def _named(activities):
    return {activity["name"]: activity for activity in activities}


def test_pipeline_waits_for_the_started_run_and_only_accepts_success():
    pipeline = build_pipeline_content("https://example.test", "secret", "connection")
    props = pipeline["properties"]
    activities = _named(props["activities"])
    trigger = activities["TriggerInventoryRefresh"]
    capture = activities["CaptureInventoryRefreshRun"]
    wait = activities["WaitForInventoryRefresh"]
    check = activities["CheckInventoryRefresh"]

    assert trigger["typeProperties"]["method"] == "POST"
    assert trigger["typeProperties"]["turnOffAsync"] is True
    assert trigger["policy"]["retry"] == 0
    assert capture["dependsOn"] == [
        {"activity": "TriggerInventoryRefresh", "dependencyConditions": ["Succeeded"]}
    ]
    assert capture["typeProperties"]["value"]["value"] == (
        "@activity('TriggerInventoryRefresh').output.run_id"
    )
    assert wait["dependsOn"] == [
        {"activity": "CaptureInventoryRefreshRun", "dependencyConditions": ["Succeeded"]}
    ]
    assert props["variables"]["InventoryRefreshStatus"]["defaultValue"] == "running"
    assert wait["typeProperties"]["expression"]["value"] == (
        "@not(equals(variables('InventoryRefreshStatus'), 'running'))"
    )

    children = _named(wait["typeProperties"]["activities"])
    poll = children["PollInventoryRefresh"]
    assert poll["typeProperties"]["method"] == "GET"
    assert poll["typeProperties"]["relativeUrl"]["value"] == (
        "@concat('/api/v1/inventory/refresh/', "
        "variables('InventoryRefreshRunId'))"
    )
    assert poll["externalReferences"] == trigger["externalReferences"]
    assert poll["typeProperties"]["headers"] == trigger["typeProperties"]["headers"]
    assert poll["policy"]["secureInput"] is True
    assert children["SetInventoryRefreshStatus"]["typeProperties"]["value"]["value"] == (
        "@activity('PollInventoryRefresh').output.status"
    )
    for name, previous in (
        ("MarkInventoryPollFailed", "PollInventoryRefresh"),
        ("MarkInventoryStatusInvalid", "SetInventoryRefreshStatus"),
    ):
        assert children[name]["dependsOn"] == [
            {"activity": previous, "dependencyConditions": ["Failed"]}
        ]
        assert children[name]["typeProperties"]["value"] != "succeeded"

    assert check["dependsOn"] == [
        {"activity": "WaitForInventoryRefresh", "dependencyConditions": ["Succeeded"]}
    ]
    assert check["typeProperties"]["expression"]["value"] == (
        "@not(equals(variables('InventoryRefreshStatus'), 'succeeded'))"
    )
    assert check["typeProperties"]["ifTrueActivities"][0]["type"] == "Fail"
    assert check["typeProperties"]["ifFalseActivities"] == []

    parts = build_definition_parts(pipeline)
    encoded = next(part["payload"] for part in parts if part["path"] == "pipeline-content.json")
    assert json.loads(base64.b64decode(encoded)) == pipeline


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(1, "0.00:00:01"), (15000, "0.04:10:00"), (86401, "1.00:00:01")],
)
def test_pipeline_poll_timeout_is_formatted_as_a_duration(seconds, expected):
    props = build_pipeline_content(
        "https://example.test", "secret", "connection", timeout_seconds=seconds
    )["properties"]
    assert _named(props["activities"])["WaitForInventoryRefresh"]["typeProperties"]["timeout"] == expected


@pytest.mark.parametrize("seconds", [0, -1, 90 * 24 * 60 * 60 + 1])
def test_pipeline_rejects_invalid_poll_timeout(seconds):
    with pytest.raises(ValueError, match="polling timeout"):
        build_pipeline_content(
            "https://example.test", "secret", "connection", timeout_seconds=seconds
        )
