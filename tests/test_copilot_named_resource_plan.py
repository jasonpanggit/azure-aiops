"""Quick task 261231-q9r: the planner uses the graph for a named resource."""

from __future__ import annotations

import pytest

from api.scope import Scope
from intelligence.inventory.text_parity import listing_row_matches
from operations import investigation
from operations.investigation import (
    MAX_TOOL_CALLS,
    _extract_quoted_or_capitalized,
    _inventory_resource,
    _plan,
)
from operations.tools import STATUS_EMPTY, ToolResult

_NAMES = ("vm1", "vm10", "web-app-01", "web-api", "real-time-api", "payroll")


class _Inventory:
    """The read port's listing filter over a few named rows."""

    def __init__(self, *names):
        self.rows = [
            {
                "resource_name": name,
                "resource_id": f"/subscriptions/s/resourceGroups/rg-prod1/providers/a/b/{name}",
                "resource_type": "a/b",
            }
            for name in names
        ]

    def inventory_read_port(self):
        return self

    def list_resources(self, scope, *, query=None, offset=0, limit=100):
        matched = [row for row in self.rows if listing_row_matches(row, query=query)]
        return {"resources": matched[offset : offset + limit], "total": len(matched)}


def _planned(question, names=_NAMES):
    inventory = _Inventory(*names)
    return _plan(question, lambda text: _inventory_resource(text, inventory, Scope()))


@pytest.mark.parametrize(
    "question,name",
    [
        ("what does vm1 depend on?", "vm1"),
        ("Show dependencies of VM1", "vm1"),
        ("List the relationships for web-app-01.", "web-app-01"),
        ("what does payroll depend on?", "payroll"),
        ("what does real-time-api depend on?", "real-time-api"),
        ("what does web-api depend on in rg-prod1?", "web-api"),
        ("what does web-api depend on in subscription contoso-prod-001?", "web-api"),
        ("in region eastus2, what does web-api depend on?", "web-api"),
        ("which high-availability open-source components does vm1 depend on?", "vm1"),
    ],
)
def test_graph_question_about_an_inventory_resource_calls_the_graph(question, name):
    plan = _planned(question)

    assert ("fabric_iq_topology", {"subject": name}) in plan
    assert len(plan) <= MAX_TOOL_CALLS


@pytest.mark.parametrize(
    "question,names",
    [
        ("what does vm1 depend on?", ("vm10", "vm1-nic")),
        ("what are the dependencies in rg-prod1?", _NAMES),
        ("Which services depend on the hub firewall?", _NAMES),
        ("what third-party services depend on us?", _NAMES),
        ("Which on-premises systems depend on CVE-2024-1234?", _NAMES),
        ("Tell me about payroll", _NAMES),
        ("what is in vm1?", _NAMES),
    ],
)
def test_the_graph_is_not_called_without_an_exact_resource(question, names):
    assert "fabric_iq_topology" not in {name for name, _ in _planned(question, names)}


def test_the_lookup_stays_in_the_callers_scope_and_is_bounded(monkeypatch):
    lookups = []

    class Recording(_Inventory):
        def list_resources(self, scope, **kwargs):
            lookups.append((scope, kwargs["query"]))
            return super().list_resources(scope, **kwargs)

    monkeypatch.setattr(investigation, "call_tool", lambda name, args, **_: ToolResult(status=STATUS_EMPTY))
    scope = Scope.from_mapping({"subscription": ["s"]})
    question = "which subscription providers depend on alpha beta gamma delta epsilon zeta eta theta?"

    investigation.run_investigation(question, context=Recording(), scope=scope)

    assert lookups == [(scope, word) for word in ("alpha", "beta", "gamma", "delta", "epsilon")]


def test_an_exact_name_beyond_the_first_page_is_found():
    inventory = _Inventory(*(f"vm1-nic-{index}" for index in range(1_500)), "vm1")

    assert _inventory_resource("what does vm1 depend on?", inventory, Scope()) == "vm1"


def test_a_pasted_resource_id_is_the_only_subject():
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/virtualMachines/vm1"

    plan = _plan(f"what depends on this (see {resource_id});")

    assert [args for _, args in plan if "subject" in args] == [{"subject": resource_id}]


def test_a_full_resource_id_needs_no_inventory_lookup():
    resource_id = "/subscriptions/s/resourceGroups/r/providers/a/b/vm1"

    assert ("fabric_iq_topology", {"subject": resource_id}) in _plan(f"what does {resource_id} depend on?")


def test_unavailable_inventory_is_reported_and_the_graph_is_not_queried(monkeypatch):
    class Broken:
        def inventory_read_port(self):
            raise RuntimeError("unavailable")

    monkeypatch.setattr(investigation, "call_tool", lambda name, args, **_: ToolResult(status=STATUS_EMPTY))

    result = investigation.run_investigation("what does vm1 depend on?", context=Broken(), scope=Scope())

    assert "fabric_iq_topology" not in {call.tool for call in result.calls}
    assert any("dependency graph was not queried" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    "command",
    ["Show", "List", "Give", "Tell", "Find", "Please", "Describe", "Explain", "Get", "Display"],
)
def test_command_words_are_never_the_subject(command):
    assert _extract_quoted_or_capitalized(f"{command} dependencies of vm1") == ""
    assert _extract_quoted_or_capitalized(f"{command} Payroll") == "Payroll"


def test_descriptive_words_are_not_an_impact_subject():
    assert _extract_quoted_or_capitalized("what does Real-Time Payments depend on?") == "Real-Time Payments"
    assert not any("subject" in args for _, args in _plan("which single-points-of-failure depend on TLS1.2?"))
