"""The durable record that a generation passed the publisher's candidate gate.

The publisher writes ``generations/<id>/gate-results/passed.json`` only after the gate
passed; the API serves a generation only when an attestation document is present and
binds to the generation's own manifest. It is counts and identifiers only, in the same
single-writer document store (and under the same root) as the manifest and promotion
receipts, so it needs no additional access and carries the same trust level as the receipt.

Documents are immutable, so a stale ``passed.json`` (an earlier, lower-version or
otherwise inadmissible pass) can never be rewritten by a later successful gate run. The
run instead writes ``passed.v<gate_version>.json`` and the API reads the highest
supported version first, then the legacy name, serving the first document that satisfies
the admission policy.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from storage.product_reads import ProductReadError

ATTESTATION_DOCUMENT = "gate-results/passed.json"
ATTESTATION_MAX_BYTES = 16 * 1024
# The oldest gate whose pass proves what the API no longer reconciles per replica.
MIN_ATTESTED_GATE_VERSION = 2
# The newest gate version whose versioned marker this API reads; a publisher must never
# write a version above it.
MAX_SUPPORTED_GATE_VERSION = 2
# Gate builds before ``outcome`` was written produced version-2 documents without it.
# Delete this clause once every live generation has been re-gated by a current build.
LEGACY_OUTCOME_FREE_VERSIONS = frozenset({2})
ATTESTED_MODES = frozenset({"record", "enforce"})


def versioned_attestation_document(version: int) -> str:
    """The immutable marker a gate of ``version`` writes when ``passed.json`` is unusable."""
    return f"gate-results/passed.v{version}.json"


def attestation_documents() -> tuple[str, ...]:
    """Marker names in the order the API reads them: highest supported version, then legacy."""
    return (
        *(
            versioned_attestation_document(version)
            for version in range(MAX_SUPPORTED_GATE_VERSION, MIN_ATTESTED_GATE_VERSION - 1, -1)
        ),
        ATTESTATION_DOCUMENT,
    )


@dataclass(frozen=True)
class GateAttestation:
    """A gate pass already bound to one generation and manifest hash."""

    generation: str
    product_hash: str
    gate_version: int
    mode: str


def verify_gate_attestation(
    payload: Mapping[str, Any], *, generation: str, product_hash: str
) -> GateAttestation:
    """Return the attestation only if it proves this generation and manifest passed the gate."""
    version = payload.get("gate_version")
    mode = payload.get("mode")
    # An absent outcome is the legacy form of a known version only; every other
    # document, including any future version, must say it passed.
    outcome = payload.get("outcome")
    if outcome is None and "outcome" not in payload and version in LEGACY_OUTCOME_FREE_VERSIONS:
        outcome = "passed"
    if (
        outcome != "passed"
        or payload.get("generation") != generation
        or payload.get("product_hash") != product_hash
        or type(version) is not int or version < MIN_ATTESTED_GATE_VERSION
        or mode not in ATTESTED_MODES
    ):
        raise ProductReadError("Inventory product gate attestation does not match the generation")
    return GateAttestation(
        generation=generation, product_hash=product_hash, gate_version=version, mode=str(mode)
    )
