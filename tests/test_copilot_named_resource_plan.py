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


@pytest.mark.parametrize("command", ["Show", "List", "Give", "Tell", "Find"])
def test_command_words_are_never_the_subject(command):
    assert _extract_quoted_or_capitalized(f"{command} dependencies of vm1") == ""
    assert _extract_quoted_or_capitalized(f"{command} Payroll") == "Payroll"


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
