from __future__ import annotations

import pytest

from api.grants import grants_resolver
from api.rbac import ROLE_ONTOLOGY_MAINTAINER

SCOPE = {"subscription": ["sub-1"]}
PAYLOAD = {
    "Subject-A": [
        {"role": "reader", "scope": SCOPE},
        {"role": ROLE_ONTOLOGY_MAINTAINER, "scope": SCOPE},
    ]
}


def test_unknown_subject_has_no_grants() -> None:
    assert grants_resolver(PAYLOAD)("someone-else", []) == ()


def test_subject_match_is_case_insensitive() -> None:
    roles = {g.role for g in grants_resolver(PAYLOAD)("SUBJECT-a", [])}
    assert roles == {"reader"}


def test_maintainer_grant_requires_its_own_asserted_role() -> None:
    resolve = grants_resolver(PAYLOAD)

    assert ROLE_ONTOLOGY_MAINTAINER not in {g.role for g in resolve("subject-a", [])}
    asserted = {g.role for g in resolve("subject-a", [ROLE_ONTOLOGY_MAINTAINER])}
    assert asserted == {ROLE_ONTOLOGY_MAINTAINER}


def test_asserted_roles_never_exceed_configured_grants() -> None:
    resolve = grants_resolver({"subject-b": [{"role": "reader", "scope": SCOPE}]})

    assert resolve("subject-b", [ROLE_ONTOLOGY_MAINTAINER]) == ()


@pytest.mark.parametrize("roles", [[], ["reader"]])
def test_reader_grant_resolves_with_or_without_asserted_roles(roles: list[str]) -> None:
    resolved = grants_resolver(PAYLOAD)("subject-a", roles)

    assert [g.role for g in resolved] == ["reader"]
