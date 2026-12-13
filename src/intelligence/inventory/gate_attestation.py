"""The durable record that a generation passed the publisher's candidate gate.

The publisher writes ``generations/<id>/gate-results/passed.json`` only after the gate
passed; the API serves a generation only when that document is present and binds to the
generation's own manifest. It is counts and identifiers only, in the same single-writer
document store (and under the same root) as the manifest and promotion receipts, so it
needs no additional access and carries the same trust level as the receipt.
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
ATTESTED_MODES = frozenset({"record", "enforce"})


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
    if (
        payload.get("outcome", "passed") != "passed"
        or payload.get("generation") != generation
        or payload.get("product_hash") != product_hash
        or type(version) is not int or version < MIN_ATTESTED_GATE_VERSION
        or mode not in ATTESTED_MODES
    ):
        raise ProductReadError("Inventory product gate attestation does not match the generation")
    return GateAttestation(
        generation=generation, product_hash=product_hash, gate_version=version, mode=str(mode)
    )
