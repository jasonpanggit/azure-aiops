"""Quick task 261231-q9r: the planner uses the graph for a named resource."""

from __future__ import annotations

import pytest

from operations.investigation import (
    MAX_TOOL_CALLS,
    _extract_quoted_or_capitalized,
    _plan,
)


@pytest.mark.parametrize(
    "question,name",
    [
        ("what does vm1 depend on?", "vm1"),
        ("Show dependencies of vm1", "vm1"),
        ("List the relationships for web-app-01.", "web-app-01"),
        ("Give me the topology of vm1", "vm1"),
    ],
)
def test_graph_question_about_a_named_resource_calls_the_graph(question, name):
    plan = _plan(question)

    assert ("fabric_iq_topology", {"subject": name}) in plan
    assert len(plan) <= MAX_TOOL_CALLS


@pytest.mark.parametrize(
    "question",
    [
        "what third-party services does vm1 depend on?",
        "what are the single-points-of-failure dependencies of vm1?",
        "what depends on TLS1.2 for vm1?",
        "Third-party dependencies of vm1",
        "which high-availability open-source components does vm1 depend on?",
        "Please show the dependencies of vm1",
        "Describe the dependencies of vm1",
        "Explain what vm1 depends on",
        "Get the dependencies of vm1",
        "Display the dependencies of vm1",
    ],
)
def test_only_the_resource_name_becomes_a_subject(question):
    subjects = {args["subject"] for _, args in _plan(question) if "subject" in args}

    assert subjects == {"vm1"}


@pytest.mark.parametrize(
    "question",
    ["what third-party services depend on us?", "which single-points-of-failure depend on TLS1.2?"],
)
def test_descriptive_words_alone_do_not_call_the_graph(question):
    assert not any("subject" in args for _, args in _plan(question))


@pytest.mark.parametrize(
    "command",
    ["Show", "List", "Give", "Tell", "Find", "Please", "Describe", "Explain", "Get", "Display"],
)
def test_command_words_are_never_the_subject(command):
    assert _extract_quoted_or_capitalized(f"{command} dependencies of vm1") == ""
    assert _extract_quoted_or_capitalized(f"{command} Payroll") == "Payroll"


def test_hyphenated_names_are_kept_whole():
    assert _extract_quoted_or_capitalized("what does Real-Time Payments depend on?") == "Real-Time Payments"
    assert ("fabric_iq_topology", {"subject": "real-time-api"}) in _plan("what does real-time-api depend on?")


@pytest.mark.parametrize(
    "question,name",
    [
        ("what does web-api depend on in rg-prod1?", "web-api"),
        ("what does web-api in rg-prod1 depend on?", "web-api"),
        ("in resource group rg-prod1, what does web-api depend on?", "web-api"),
        ("what depends on web-api in the rg-prod1 resource group?", "web-api"),
        ("what does web-api depend on in subscription contoso-prod-001?", "web-api"),
        ("what does web-api depend on in region eastus2?", "web-api"),
        ("what are the dependencies in rg-prod1?", "rg-prod1"),
    ],
)
def test_a_location_is_not_preferred_over_the_resource(question, name):
    assert ("fabric_iq_topology", {"subject": name}) in _plan(question)


@pytest.mark.parametrize(
    "question",
    [
        "Which services depend on the hub firewall?",
        "Which on-premises systems depend on CVE-2024-1234?",
        "Tell me about Retail Banking",
        "what is in vm1?",
    ],
)
def test_other_questions_do_not_call_the_graph(question):
    assert "fabric_iq_topology" not in {name for name, _ in _plan(question)}
