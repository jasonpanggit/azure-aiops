#!/usr/bin/env python3
"""Fail-closed validators for Phase 03.8 native Fabric IQ adoption.

This CLI is the *sole* implementation of every live gate/report verb used by
Phase 03.8.  It is deliberately offline: it only reads repository files and
creates immutable, sanitized reports.  It never calls Azure, Fabric, Foundry,
Entra, Terraform or any network endpoint; live collection happens elsewhere and
arrives here as a sanitized, digest-bound, schema-validated artifact.

Contract (see ``evals/phase_03_8/live-validator-schemas.v1.json``):

* every artifact has a strict schema (unknown fields rejected), a closed
  producer, a recomputed ``content_sha256`` and, where human evidence is
  required, role signatures bound to that digest;
* approvals/readiness/probe receipts must be fresh (``expires_at``);
* paths are repository-relative, symlink-free, declared in the registry, and no
  path may be both input and output (or appear twice);
* producers create reports with atomic create-if-absent semantics and never
  overwrite;
* failures retain only a closed reason code, a static check label and a hash of
  the internal detail -- never raw values or exception text.

Signature records are bound to the artifact digest, role set, signer
uniqueness and freshness AND are cryptographically authenticated: every entry
carries a detached Ed25519 signature that is verified against the trusted
approver public-key registry ``.planning/eval/fabric-iq/approvers.v1.json``
(see :func:`verify_approval_signature`, the single swappable verification
function).  A missing or unparsable registry, an unknown or expired signer, a
role the signer is not registered for, a reused key or a signature that does
not verify all fail closed with a closed reason code.  The signature mechanism
(an Ed25519 registry) is a default design choice awaiting owner confirmation.

Mutation gates additionally require either an immutable dependency receipt
with status PASSED or a signed, scoped and expiring ``--owner-exception``;
``cloud-change-inspect`` independently recomputes the saved-plan change set
from ``terraform show -json`` output so the gate never trusts the manifest's
self-reported actions.
"""

from __future__ import annotations

import argparse
import ast
import base64
import binascii
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "evals" / "phase_03_8" / "live-validator-schemas.v1.json"
REPORT_SCHEMA = "fabric-iq-validator-report.v1"
EXIT_PASS = 0
EXIT_BLOCKED = 2

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
IMAGE_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}$")
ADDRESS_RE = re.compile(r'^[a-z][a-z0-9_]*\.[A-Za-z0-9_.\-\[\]"]{1,120}$')
PATH_RE = re.compile(r"^[A-Za-z0-9._/\-]{1,240}$")
STR_FLAG_RE = re.compile(r"^[A-Za-z0-9._:/*\-]{1,200}$")
LABEL_RE = re.compile(r"^[a-z0-9_.:\-]{1,80}$")
TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:\d{2})$"
)
MAX_DEPTH = 12
MAX_STRING = 1024

REQUIRED_SPANS = frozenset(
    {
        "turn",
        "native_fabric_iq_call",
        "onelake_projection",
        "admission",
        "fallback",
        "ledger_write",
    }
)
PRESERVED_KEYS = frozenset({"ontology", "gold", "evaluation", "audit", "ledger"})
FINAL_EVIDENCE_KEYS = frozenset(
    {
        "shadow",
        "canary1",
        "canary2",
        "release",
        "rollback",
        "dependency",
        "image",
        "config",
    }
)
DEPENDENCY_PATH = ".planning/eval/fabric-iq/dependencies/preflight.v1.json"
DEPENDENCY_PHASES = (("03.7", "03.7-*"), ("11", "11-*"), ("13", "13-*"))
AUTHORIZATION_TTL = timedelta(days=14)
APPROVERS_PATH = ".planning/eval/fabric-iq/approvers.v1.json"
# Domain separation: an approval signature is not valid for any other message kind.
APPROVAL_SIGNATURE_DOMAIN = b"aiops.fabric-iq.approval.v1\n"
B64_RE = re.compile(r"^[A-Za-z0-9+/]{1,160}={0,2}$")
MUTATION_VERBS = (
    "cloud-change-gate",
    "image-gate",
    "stage-start",
    "promotion-gate",
    "kill-switch-drill",
)


class ValidatorError(Exception):
    """A closed, sanitized validator failure."""

    def __init__(
        self,
        code: str,
        label: str = "",
        *,
        checks: Sequence[Mapping[str, Any]] | None = None,
        status: str | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.label = label if LABEL_RE.fullmatch(label) else ""
        self.checks = list(checks or [])
        self.status = status


def require(condition: object, code: str, label: str = "") -> None:
    if not condition:
        raise ValidatorError(code, label)


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #


def load_registry() -> dict[str, Any]:
    registry = _strict_json(REGISTRY_PATH.read_bytes())
    require(isinstance(registry, dict), "schema_invalid", "registry")
    codes = registry.get("reason_codes", [])
    require(len(codes) == len(set(codes)), "schema_invalid", "registry_codes")
    return registry


# --------------------------------------------------------------------------- #
# Primitive helpers
# --------------------------------------------------------------------------- #


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sha256_canonical(value: object) -> str:
    return sha256_bytes(canonical(value))


def content_digest(document: Mapping[str, Any]) -> str:
    """Digest of an artifact excluding ``content_sha256`` and ``signatures``."""

    body = {k: v for k, v in document.items() if k not in {"content_sha256", "signatures"}}
    return sha256_canonical(body)


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValidatorError("json_invalid", "duplicate_key")
        result[key] = value
    return result


def _reject_constant(_name: str) -> Any:
    raise ValidatorError("json_invalid", "non_finite_number")


def _strict_json(data: bytes) -> Any:
    try:
        return json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_reject_duplicates,
            parse_constant=_reject_constant,
        )
    except ValidatorError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValidatorError("json_invalid", "parse") from exc


def parse_timestamp(value: object) -> datetime:
    require(
        isinstance(value, str) and TIMESTAMP_RE.fullmatch(value),
        "schema_invalid",
        "timestamp",
    )
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValidatorError("schema_invalid", "timestamp") from exc
    require(parsed.tzinfo is not None, "schema_invalid", "timestamp_tz")
    return parsed.astimezone(UTC)


def iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _glob_regex(pattern: str) -> re.Pattern[str]:
    return re.compile("^" + re.escape(pattern).replace(r"\*", "[^/]+") + "$")


def matches_any(path: str, patterns: Sequence[str]) -> bool:
    return any(_glob_regex(pattern).fullmatch(path) for pattern in patterns)


# --------------------------------------------------------------------------- #
# Unsafe-content scan (defence in depth; schemas already close every field)
# --------------------------------------------------------------------------- #


def scan_unsafe(value: object, registry: Mapping[str, Any], *, depth: int = 0) -> None:
    require(depth <= MAX_DEPTH, "unsafe_content", "depth")
    forbidden_keys = {item.casefold() for item in registry["forbidden_keys"]}
    patterns = [re.compile(item) for item in registry["forbidden_value_patterns"]]
    if isinstance(value, Mapping):
        for key, child in value.items():
            require(isinstance(key, str), "unsafe_content", "key_type")
            require(key.casefold() not in forbidden_keys, "unsafe_content", "forbidden_key")
            scan_unsafe(child, registry, depth=depth + 1)
    elif isinstance(value, list):
        for child in value:
            scan_unsafe(child, registry, depth=depth + 1)
    elif isinstance(value, str):
        require(len(value) <= MAX_STRING, "unsafe_content", "string_length")
        for pattern in patterns:
            require(not pattern.search(value), "unsafe_content", "forbidden_value")


# --------------------------------------------------------------------------- #
# Schema engine
# --------------------------------------------------------------------------- #


def _scalar(spec: str, value: object) -> None:
    label = "scalar"
    if spec == "sha256":
        # An all-zero digest is a placeholder, never evidence.
        ok = (
            isinstance(value, str)
            and bool(SHA256_RE.fullmatch(value))
            and value != "0" * 64
        )
    elif spec == "image_digest":
        ok = isinstance(value, str) and bool(IMAGE_DIGEST_RE.fullmatch(value))
    elif spec == "id":
        ok = isinstance(value, str) and bool(ID_RE.fullmatch(value))
    elif spec == "address":
        ok = isinstance(value, str) and bool(ADDRESS_RE.fullmatch(value))
    elif spec == "path":
        ok = isinstance(value, str) and _safe_relative(value)
    elif spec == "timestamp":
        parse_timestamp(value)
        ok = True
    elif spec == "b64":
        # Shape only (bounded string): decoding/verifying is the signature check, so a
        # malformed value fails as signature_unverified rather than a schema error.
        ok = isinstance(value, str) and 1 <= len(value) <= 400
    elif spec == "ed25519_key":
        ok = isinstance(value, str) and len(_strict_b64(value)) == 32
    elif spec == "bool":
        ok = type(value) is bool
    elif spec == "true":
        ok = value is True
    elif spec == "false":
        ok = value is False
    elif spec == "uint":
        ok = type(value) is int and value >= 0
    elif spec == "zero":
        ok = type(value) is int and value == 0
    elif spec == "number":
        ok = (
            type(value) in {int, float}
            and math.isfinite(float(value))  # type: ignore[arg-type]
            and float(value) >= 0  # type: ignore[arg-type]
        )
    elif spec.startswith("enum:"):
        ok = isinstance(value, str) and value in spec[5:].split("|")
    elif spec.startswith("const:"):
        ok = isinstance(value, str) and value == spec[6:]
    else:
        raise ValidatorError("internal_error", "unknown_scalar_spec")
    require(ok, "schema_invalid", label)


def _strict_b64(text: str) -> bytes:
    """Canonical standard base64 only; anything else is empty (never accepted)."""

    if not isinstance(text, str) or not B64_RE.fullmatch(text):
        return b""
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return b""
    return raw if base64.b64encode(raw).decode("ascii") == text else b""


def _safe_relative(text: str) -> bool:
    if not PATH_RE.fullmatch(text) or text.startswith(("/", "-")) or "//" in text:
        return False
    return all(part not in {"", ".", ".."} for part in text.split("/"))


def check_spec(spec: object, value: object, defs: Mapping[str, Any]) -> None:
    if isinstance(spec, str):
        if spec.startswith("ref:"):
            check_spec(defs[spec[4:]], value, defs)
        else:
            _scalar(spec, value)
        return
    require(isinstance(spec, dict), "internal_error", "spec_type")
    kind = spec["type"]
    if kind == "object":
        require(isinstance(value, dict), "schema_invalid", "object")
        required = spec.get("required", {})
        optional = spec.get("optional", {})
        require(set(value) <= set(required) | set(optional), "schema_invalid", "unknown_field")
        require(set(required) <= set(value), "schema_invalid", "missing_field")
        for name, child in value.items():
            check_spec(required.get(name, optional.get(name)), child, defs)
    elif kind == "list":
        require(isinstance(value, list), "schema_invalid", "list")
        require(spec["min"] <= len(value) <= spec["max"], "schema_invalid", "list_size")
        for child in value:
            check_spec(spec["items"], child, defs)
    elif kind == "map":
        require(isinstance(value, dict), "schema_invalid", "map")
        require(spec["min"] <= len(value) <= spec["max"], "schema_invalid", "map_size")
        for key, child in value.items():
            _scalar(spec["key"], key)
            check_spec(spec["values"], child, defs)
    else:
        raise ValidatorError("internal_error", "unknown_spec_kind")


ENVELOPE_REQUIRED = {
    "schema_version": "id",
    "artifact_id": "id",
    "created_at": "timestamp",
    "producer": "id",
    "content_sha256": "sha256",
    "input_digests": "ref:hash_map",
}


def validate_document(
    document: object,
    schema_id: str,
    registry: Mapping[str, Any],
    now: datetime,
    *,
    require_executable: bool = True,
    root: Path | None = None,
) -> dict[str, Any]:
    """Validate one artifact against its registry schema; return it unchanged.

    ``root`` locates the trusted approver registry; a signed, executable artifact
    validated without it fails closed (it can never be authenticated).
    """

    schemas = registry["schemas"]
    require(schema_id in schemas, "schema_invalid", "unknown_schema")
    schema = schemas[schema_id]
    defs = registry["defs"]
    require(isinstance(document, dict), "schema_invalid", "document")
    doc: dict[str, Any] = document
    scan_unsafe(doc, registry)
    fields = dict(schema["fields"])
    optional = dict(schema.get("optional_fields", {}))
    skew = timedelta(seconds=registry["limits"]["clock_skew_seconds"])

    if not schema.get("envelope", True):
        require(set(doc) == set(fields), "schema_invalid", "fields")
        for name, spec in fields.items():
            check_spec(spec, doc[name], defs)
        created = parse_timestamp(doc["created_at"])
        expires = parse_timestamp(doc["expires_at"])
        require(created <= now + skew, "not_yet_valid", "created_future")
        require(expires > now, "expired", "expired")
        return doc

    status_spec = schema["status"]
    status_field = status_spec["field"]
    roles = schema.get("signature_roles", [])
    fresh = bool(schema.get("fresh"))
    allowed = set(ENVELOPE_REQUIRED) | set(fields) | set(optional) | {status_field}
    required = set(ENVELOPE_REQUIRED) | set(fields) | {status_field}
    if fresh:
        allowed.add("expires_at")
        required.add("expires_at")
    if roles:
        allowed.add("signatures")
    require(set(doc) <= allowed, "schema_invalid", "unknown_field")
    require(required <= set(doc), "schema_invalid", "missing_field")

    for name, spec in ENVELOPE_REQUIRED.items():
        check_spec(spec, doc[name], defs)
    require(doc["schema_version"] == schema_id, "schema_invalid", "schema_version")
    require(doc["producer"] in schema["producers"], "schema_invalid", "producer")
    for name, spec in {**fields, **optional}.items():
        if name in doc:
            check_spec(spec, doc[name], defs)
    status_value = doc[status_field]
    require(status_value in status_spec["values"], "schema_invalid", "status")
    require(doc["content_sha256"] == content_digest(doc), "digest_mismatch", "content_sha256")

    created = parse_timestamp(doc["created_at"])
    require(created <= now + skew, "not_yet_valid", "created_future")
    expires: datetime | None = None
    if fresh:
        expires = parse_timestamp(doc["expires_at"])
        require(expires > created, "schema_invalid", "expiry_order")
        require(
            expires - created <= timedelta(days=registry["limits"]["max_validity_days"]),
            "schema_invalid",
            "validity_window",
        )
        require(expires > now, "expired", "expired")

    executable = status_value in status_spec["executable"]
    if executable and roles:
        _check_signatures(doc, roles, created, expires, now, skew, defs, root=root, registry=registry)
    elif "signatures" in doc:
        check_spec({"type": "list", "items": "ref:signature_entry", "min": 0, "max": 16}, doc["signatures"], defs)
    if require_executable and not executable:
        raise ValidatorError("status_not_executable", "status", status=str(status_value))
    return doc


@dataclass(frozen=True)
class Approver:
    """One trusted approver from the approver public-key registry."""

    approver_id: str
    roles: frozenset[str]
    public_key: bytes
    expires_at: datetime | None


def load_approver_registry(root: Path | None, registry: Mapping[str, Any]) -> dict[str, Approver]:
    """Load the trusted approver registry; any defect fails closed."""

    def invalid(label: str) -> ValidatorError:
        return ValidatorError("approver_registry_invalid", label)

    if root is None:
        raise invalid("root_unavailable")
    try:
        raw = read_regular(root, APPROVERS_PATH, limit=registry["limits"]["max_json_bytes"])
        document = _strict_json(raw)
        spec = registry["approver_registry"]["spec"]
        check_spec(spec, document, registry["defs"])
    except ValidatorError as exc:
        raise invalid("missing" if exc.code == "input_missing" else exc.label or "invalid") from exc
    approvers: dict[str, Approver] = {}
    keys: set[bytes] = set()
    for item in document["approvers"]:
        approver_id = item["approver_id"]
        key = _strict_b64(item["public_key_ed25519"])
        if approver_id in approvers or key in keys or len(set(item["roles"])) != len(item["roles"]):
            raise invalid("duplicate_entry")
        try:
            Ed25519PublicKey.from_public_bytes(key)
        except ValueError as exc:
            raise invalid("public_key") from exc
        expires = parse_timestamp(item["expires_at"]) if "expires_at" in item else None
        approvers[approver_id] = Approver(approver_id, frozenset(item["roles"]), key, expires)
        keys.add(key)
    return approvers


def approval_signing_bytes(document: Mapping[str, Any], entry: Mapping[str, Any]) -> bytes:
    """Exact bytes an approver signs: the canonical JSON of the approval document
    (everything but ``signatures``) bound to this entry's role, signer and time."""

    body = {k: v for k, v in document.items() if k != "signatures"}
    claims = {
        "approval": body,
        "role": entry["role"],
        "signed_at": entry["signed_at"],
        "signer_id": entry["signer_id"],
    }
    return APPROVAL_SIGNATURE_DOMAIN + canonical(claims)


def verify_approval_signature(
    document: Mapping[str, Any],
    entry: Mapping[str, Any],
    approvers: Mapping[str, Approver],
    now: datetime,
) -> str:
    """Authenticate one signature entry; return the signing key fingerprint.

    This is the single, swappable verification function: replace it (or the
    registry it reads) to change the authentication mechanism without touching
    any verb.  It must raise ``ValidatorError`` on any doubt and must never
    return for an unauthenticated entry.
    """

    approver = approvers.get(entry["signer_id"])
    require(approver is not None, "approver_unknown", "signer")
    assert approver is not None
    require(entry["signer_hash"] == sha256_bytes(entry["signer_id"].encode()), "signature_invalid", "signer_hash")
    signed_at = parse_timestamp(entry["signed_at"])
    if approver.expires_at is not None:
        require(approver.expires_at > now and signed_at < approver.expires_at, "approver_key_expired", "key_expiry")
    require(entry["role"] in approver.roles, "approver_role_mismatch", "role")
    signature = _strict_b64(entry["signature"])
    require(len(signature) == 64, "signature_unverified", "malformed")
    try:
        Ed25519PublicKey.from_public_bytes(approver.public_key).verify(
            signature, approval_signing_bytes(document, entry)
        )
    except (InvalidSignature, ValueError) as exc:
        raise ValidatorError("signature_unverified", "bad_signature") from exc
    return sha256_bytes(approver.public_key)


def _check_signatures(
    doc: Mapping[str, Any],
    roles: Sequence[str],
    created: datetime,
    expires: datetime | None,
    now: datetime,
    skew: timedelta,
    defs: Mapping[str, Any],
    *,
    root: Path | None = None,
    registry: Mapping[str, Any] | None = None,
) -> None:
    signatures = doc.get("signatures")
    require(isinstance(signatures, list) and signatures, "signature_invalid", "missing")
    check_spec({"type": "list", "items": "ref:signature_entry", "min": 1, "max": 16}, signatures, defs)
    seen_roles: set[str] = set()
    seen_signers: set[str] = set()
    seen_ids: set[str] = set()
    for entry in signatures:
        require(entry["role"] in roles, "signature_invalid", "role_not_allowed")
        require(entry["role"] not in seen_roles, "signature_invalid", "duplicate_role")
        # One identity (hence one key) may not sign two roles on the same artifact.
        require(entry["signer_id"] not in seen_ids, "approver_key_reused", "signer_two_roles")
        require(entry["signer_hash"] not in seen_signers, "signature_invalid", "duplicate_signer")
        require(entry["signed_content_sha256"] == doc["content_sha256"], "signature_invalid", "digest")
        signed_at = parse_timestamp(entry["signed_at"])
        require(created - skew <= signed_at <= now + skew, "signature_invalid", "signed_at")
        if expires is not None:
            require(signed_at <= expires, "signature_invalid", "signed_after_expiry")
        seen_roles.add(entry["role"])
        seen_signers.add(entry["signer_hash"])
        seen_ids.add(entry["signer_id"])
    require(set(roles) <= seen_roles, "role_missing", "required_roles")
    # Authentication: structure alone is never human authorization.
    require(registry is not None, "approver_registry_invalid", "registry_unavailable")
    assert registry is not None
    approvers = load_approver_registry(root, registry)
    fingerprints: set[str] = set()
    for entry in signatures:
        fingerprint = verify_approval_signature(doc, entry, approvers, now)
        require(fingerprint not in fingerprints, "approver_key_reused", "key_two_roles")
        fingerprints.add(fingerprint)


# --------------------------------------------------------------------------- #
# Paths and immutable writes
# --------------------------------------------------------------------------- #


def resolve_rel(root: Path, text: str) -> tuple[str, Path]:
    require(isinstance(text, str) and _safe_relative(text), "path_invalid", "shape")
    current = root
    for part in text.split("/"):
        current = current / part
        require(not current.is_symlink(), "path_symlink", "component")
    return text, root / text


def create_if_absent(root: Path, rel: str, payload: bytes) -> None:
    _, target = resolve_rel(root, rel)
    require(not target.exists(), "output_exists", "exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, target)
        except FileExistsError as exc:
            raise ValidatorError("output_exists", "exists") from exc
        os.chmod(target, 0o444)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def read_regular(root: Path, rel: str, *, limit: int) -> bytes:
    _, target = resolve_rel(root, rel)
    require(target.exists(), "input_missing", "missing")
    require(target.is_file(), "path_invalid", "not_regular")
    require(target.stat().st_size <= limit, "input_too_large", "size")
    return target.read_bytes()


def finalize_document(
    schema_id: str,
    body: Mapping[str, Any],
    registry: Mapping[str, Any],
    now: datetime,
    *,
    producer: str,
    input_digests: Mapping[str, str],
    created_at: datetime | None = None,
    signatures: list[dict[str, Any]] | None = None,
    expires_at: datetime | None = None,
) -> dict[str, Any]:
    schema = registry["schemas"][schema_id]
    document: dict[str, Any] = dict(body)
    document["schema_version"] = schema_id
    document["created_at"] = iso(created_at or now)
    document["producer"] = producer
    document["input_digests"] = dict(input_digests)
    if schema.get("fresh"):
        document["expires_at"] = iso(expires_at or (now + AUTHORIZATION_TTL))
    document["artifact_id"] = f"{schema_id.split('.')[0]}-{sha256_canonical(document)[:16]}"
    document["content_sha256"] = content_digest(document)
    if signatures:
        document["signatures"] = signatures
    return document


# --------------------------------------------------------------------------- #
# Context
# --------------------------------------------------------------------------- #


@dataclass
class Context:
    verb: str
    args: dict[str, Any]
    root: Path
    now: datetime
    registry: dict[str, Any]
    flag_specs: dict[str, str]
    rel_paths: dict[str, str] = field(default_factory=dict)
    cache: dict[tuple[str, bool], dict[str, Any]] = field(default_factory=dict)
    checks: list[dict[str, Any]] = field(default_factory=list)
    artifacts: dict[str, dict[str, str]] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def has(self, flag: str) -> bool:
        value = self.args.get(flag)
        return value is not None and value is not False

    def value(self, flag: str) -> Any:
        return self.args.get(flag)

    def check(self, name: str, ok: bool = True) -> None:
        self.checks.append({"check": name, "ok": bool(ok)})

    def schemas_for(self, flag: str) -> list[str]:
        spec = self.flag_specs[flag]
        kind, _, rest = spec.partition(":")
        if rest == "@schema":
            schema = self.args.get("--schema")
            require(schema in self.registry["schemas"], "schema_invalid", "unknown_schema")
            return [str(schema)]
        require(kind in {"input", "output", "io"}, "internal_error", "flag_kind")
        return rest.split("|")

    def doc(self, flag: str, *, executable: bool = True) -> dict[str, Any]:
        """Load, path-check and validate the artifact supplied via ``flag``."""

        require(self.has(flag), "evidence_missing", "flag_absent")
        key = (flag, executable)
        if key in self.cache:
            return self.cache[key]
        rel = self.rel_paths[flag]
        schemas = self.schemas_for(flag)
        patterns = [p for s in schemas for p in self.registry["schemas"][s]["paths"]]
        require(matches_any(rel, patterns), "path_unknown", "not_declared")
        limit = self.registry["limits"]["max_json_bytes"]
        raw = _strict_json(read_regular(self.root, rel, limit=limit))
        require(isinstance(raw, dict), "schema_invalid", "document")
        schema_id = raw.get("schema_version")
        require(schema_id in schemas, "schema_invalid", "schema_not_allowed_for_flag")
        document = validate_document(
            raw, str(schema_id), self.registry, self.now, require_executable=executable, root=self.root
        )
        self.cache[key] = document
        digest = document.get("content_sha256") or content_digest(document)
        self.artifacts[flag] = {"schema": str(schema_id), "content_sha256": digest}
        return document

    def raw_bytes(self, flag: str) -> bytes:
        require(self.has(flag), "evidence_missing", "flag_absent")
        rel = self.rel_paths[flag]
        kind, _, key = self.flag_specs[flag].partition(":")
        require(kind == "raw", "internal_error", "flag_kind")
        require(matches_any(rel, self.registry["raw_paths"][key]), "path_unknown", "not_declared")
        data = read_regular(self.root, rel, limit=self.registry["limits"]["max_binary_bytes"])
        require(len(data) > 0, "evidence_missing", "empty_saved_plan")
        label = "terraform-saved-plan" if key == "tfplan" else f"raw-{key}"
        self.artifacts[flag] = {"schema": label, "content_sha256": sha256_bytes(data)}
        return data

    def raw_digest(self, flag: str) -> str:
        return sha256_bytes(self.raw_bytes(flag))

    def fixed_doc(self, rel: str, schema_id: str, missing_code: str) -> dict[str, Any]:
        """Load a receipt at its one registry-declared path (not flag-supplied)."""

        _, absolute = resolve_rel(self.root, rel)
        require(absolute.is_file(), missing_code, "receipt_absent")
        require(matches_any(rel, self.registry["schemas"][schema_id]["paths"]), "path_unknown", "not_declared")
        raw = _strict_json(read_regular(self.root, rel, limit=self.registry["limits"]["max_json_bytes"]))
        document = validate_document(raw, schema_id, self.registry, self.now, root=self.root)
        self.artifacts[f"fixed:{schema_id}"] = {
            "schema": schema_id,
            "content_sha256": document["content_sha256"],
        }
        return document

    def producer(self, schema_id: str) -> str:
        producers = self.registry["schemas"][schema_id]["producers"]
        requested = self.args.get("--producer")
        if requested is None:
            return str(producers[0])
        require(requested in producers, "schema_invalid", "producer")
        return str(requested)

    def create(
        self,
        flag: str,
        document: dict[str, Any],
        *,
        expected_path: str | None = None,
        schema_id: str | None = None,
    ) -> None:
        schema_id = schema_id or self.schemas_for(flag)[0]
        require(schema_id in self.schemas_for(flag), "schema_invalid", "output_schema")
        rel = self.rel_paths[flag]
        patterns = self.registry["schemas"][schema_id]["paths"]
        require(matches_any(rel, patterns), "path_unknown", "not_declared")
        if expected_path is not None:
            require(rel == expected_path, "path_unknown", "stage_path")
        require(not self.has("--read-only"), "usage", "read_only_conflict")
        require(self.has("--require-new-path"), "switch_missing", "require_new_path")
        validate_document(
            document, schema_id, self.registry, self.now, require_executable=False, root=self.root
        )
        create_if_absent(self.root, rel, json.dumps(document, indent=2, sort_keys=True).encode() + b"\n")
        self.artifacts[flag] = {
            "schema": schema_id,
            "content_sha256": document["content_sha256"],
            "created": "true",
        }


# --------------------------------------------------------------------------- #
# Shared semantic helpers
# --------------------------------------------------------------------------- #


def csv_values(text: object) -> list[str]:
    require(isinstance(text, str), "usage", "csv")
    values = [item.strip() for item in str(text).split(",")]
    require(all(values) and len(values) == len(set(values)), "usage", "csv_items")
    require(all(STR_FLAG_RE.fullmatch(item) for item in values), "usage", "csv_item_shape")
    return values


def rates_zero(rates: Mapping[str, Any]) -> bool:
    return all(value == 0 for value in rates.values())


def image_binding(image: Mapping[str, Any]) -> str:
    """Digest binding the immutable image to its predecessor."""

    return sha256_canonical(
        {"image": image["registry_digest"], "predecessor": image["predecessor_digest"]}
    )


def normalized_hashes(actions: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    ordered = sorted(
        actions, key=lambda a: (a["resource_address"], a["kind"], a["action"])
    )
    return {
        "actions_sha256": sha256_canonical(ordered),
        "addresses_sha256": sha256_canonical(sorted(a["resource_address"] for a in actions)),
        "config_sha256": sha256_canonical(
            sorted([a["resource_address"], a["config_sha256"]] for a in actions)
        ),
    }


def check_plan_internal(plan: Mapping[str, Any], registry: Mapping[str, Any]) -> None:
    actions = plan["actions"]
    addresses = [item["resource_address"] for item in actions]
    require(len(addresses) == len(set(addresses)), "plan_mismatch", "duplicate_address")
    allowed = set(registry["scope_action_kinds"][plan["scope"]])
    require(all(item["kind"] in allowed for item in actions), "plan_mismatch", "scope_kinds")
    require(
        all(item["action"] not in {"delete", "replace"} for item in actions),
        "plan_mismatch",
        "destructive_action",
    )
    for key, value in normalized_hashes(actions).items():
        require(plan[key] == value, "plan_mismatch", "normalized_hash")


def check_cloud_bindings(
    plan: Mapping[str, Any],
    approval: Mapping[str, Any],
    apply: Mapping[str, Any] | None,
) -> None:
    require(approval["plan_content_sha256"] == plan["content_sha256"], "plan_mismatch", "plan_digest")
    require(approval["saved_plan_sha256"] == plan["saved_plan_sha256"], "plan_mismatch", "saved_plan")
    for key in (
        "actions_sha256",
        "addresses_sha256",
        "config_sha256",
        "predecessor_sha256",
        "image_sha256",
        "evidence_sha256",
        "rollback_sha256",
    ):
        if key in approval:
            require(approval[key] == plan[key], "plan_mismatch", "approval_hash")
    if "scope" in approval:
        require(approval["scope"] == plan["scope"], "plan_mismatch", "scope")
    if apply is not None:
        bind_approval_apply(approval, apply)
        require(apply["actions_sha256"] == plan["actions_sha256"], "plan_mismatch", "apply_actions")
        require(apply["addresses_sha256"] == plan["addresses_sha256"], "plan_mismatch", "apply_addresses")
        require(apply["config_sha256"] == plan["config_sha256"], "plan_mismatch", "apply_config")
        require(apply["stage"] == plan["stage"], "plan_mismatch", "apply_stage")


def bind_approval_apply(approval: Mapping[str, Any], apply: Mapping[str, Any]) -> None:
    require(apply["approval_content_sha256"] == approval["content_sha256"], "binding_mismatch", "approval_digest")
    require(apply["plan_content_sha256"] == approval["plan_content_sha256"], "binding_mismatch", "plan_digest")
    require(apply["saved_plan_sha256"] == approval["saved_plan_sha256"], "binding_mismatch", "saved_plan")
    for key in ("actions_sha256", "addresses_sha256", "config_sha256"):
        if key in approval:
            require(apply[key] == approval[key], "binding_mismatch", "apply_hash")


def probe_ok(probe: Mapping[str, Any] | None) -> None:
    require(probe is not None, "evidence_missing", "data_agent_probe")
    assert probe is not None
    require(
        probe["mode"] == "deployed-application",
        "evidence_missing",
        "direct_agent_only",
    )
    require(probe["allowed_caller_ok"] and probe["denied_caller_ok"], "evidence_missing", "caller_probe")


def check_windows(
    ctx: Context,
    windows: Sequence[Mapping[str, Any]],
    *,
    count: int,
    minutes: int,
    not_before: datetime,
) -> None:
    require(len(windows) >= count, "threshold_not_met", "window_count")
    parsed = sorted(
        ((parse_timestamp(w["start"]), parse_timestamp(w["end"]), w) for w in windows),
        key=lambda item: item[0],
    )
    skew = timedelta(seconds=ctx.registry["limits"]["clock_skew_seconds"])
    previous_end: datetime | None = None
    for start, end, window in parsed:
        require(end - start >= timedelta(minutes=minutes), "threshold_not_met", "window_length")
        require(start >= not_before, "interval_not_elapsed", "window_before_start")
        require(end <= ctx.now + skew, "not_yet_valid", "window_future")
        require(previous_end is None or start >= previous_end, "threshold_not_met", "window_overlap")
        require(
            window["provider_calls"] == 0
            and window["display_calls"] == 0
            and window["native_calls"] == 0,
            "threshold_not_met",
            "window_calls",
        )
        require(window["off_kill"] is True, "threshold_not_met", "window_off_kill")
        previous_end = end


def observation(ctx: Context, kinds: Sequence[str], stages: Sequence[str]) -> dict[str, Any]:
    obs = ctx.doc("--observation")
    require(obs["kind"] in kinds, "binding_mismatch", "observation_kind")
    require(obs["stage"] in stages, "binding_mismatch", "observation_stage")
    require(parse_timestamp(obs["observed_to"]) >= parse_timestamp(obs["observed_from"]), "schema_invalid", "observation_order")
    skew = timedelta(seconds=ctx.registry["limits"]["clock_skew_seconds"])
    require(parse_timestamp(obs["observed_to"]) <= ctx.now + skew, "not_yet_valid", "observation_future")
    return obs


# --------------------------------------------------------------------------- #
# dependency-preflight
# --------------------------------------------------------------------------- #

_FRONT_KEY = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(.*?)\s*$")


_NESTED_FRONT_KEY = re.compile(r"^\s+([A-Za-z_][A-Za-z0-9_]*):\s*(.*?)\s*$")


def _inline_value(raw: str) -> str:
    raw = raw.strip()
    if raw[:1] in {"'", '"'}:
        closing = raw.find(raw[0], 1)
        if closing > 0:
            return raw[1:closing]
        return raw
    return re.sub(r"\s+#.*$", "", raw).strip()


def _front_matter(text: str) -> dict[str, str]:
    """Front-matter values by key; nested keys are added as ``parent.child``.

    An empty inline value takes its indented block, so multi-line lists and mappings
    are visible to the qualification check.
    """

    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    values: dict[str, str] = {}
    top: str | None = None
    leaf: str | None = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        top_match = _FRONT_KEY.match(line) if not line[:1].isspace() else None
        if top_match:
            top = leaf = top_match.group(1)
            values[top] = _inline_value(top_match.group(2))
            continue
        if top is None or not line.strip() or line.lstrip().startswith("#"):
            continue
        nested = _NESTED_FRONT_KEY.match(line)
        if nested and not line.lstrip().startswith("-"):
            leaf = f"{top}.{nested.group(1)}"
            values[leaf] = _inline_value(nested.group(2))
            text_line = line.strip()
        else:
            text_line = _inline_value(line.strip().lstrip("-").strip()) or line.strip()
            if leaf is not None and leaf != top and not values[leaf]:
                values[leaf] = text_line
        values[top] = f"{values[top]} {text_line}".strip()
    return values


_EMPTY_FRONT_VALUES = {"", "0", "false", "[]", "{}", "none", "null", "~"}
_QUALIFYING_KEY_WORDS = ("waiver", "defer", "conditional", "human_needed", "human_verification", "gap")
_HISTORICAL_KEY_WORDS = ("closed", "resolved", "fixed")


def _verification_state(path: Path) -> tuple[str, bool, str]:
    data = path.read_bytes()
    front = _front_matter(data.decode("utf-8", errors="replace"))
    status = front.get("status", "").strip().casefold()
    qualified = False
    for key, value in front.items():
        lowered_key = key.casefold()
        lowered = re.sub(r"\s+", "", value.casefold())
        historical = any(word in lowered_key.rsplit(".", 1)[-1] for word in _HISTORICAL_KEY_WORDS)
        if (
            any(word in lowered_key.rsplit(".", 1)[-1] for word in _QUALIFYING_KEY_WORDS)
            and not historical
            and lowered not in _EMPTY_FRONT_VALUES
        ):
            qualified = True
        if key == "overrides_applied" and lowered not in {"", "0"}:
            qualified = True
        if key == "verdict" and any(word in lowered for word in ("gap", "human", "waiv", "defer", "condition", "blocked")):
            qualified = True
    label = status if status in {"passed", "gaps_found", "human_needed"} else "other"
    return label, qualified, sha256_bytes(data)


def inspect_dependency_state(root: Path) -> list[dict[str, Any]]:
    phases_dir = root / ".planning" / "phases"
    states: list[dict[str, Any]] = []
    for label, pattern in DEPENDENCY_PHASES:
        directories = (
            sorted(p for p in phases_dir.glob(pattern) if p.is_dir() and not p.is_symlink())
            if phases_dir.is_dir()
            else []
        )
        plans: set[str] = set()
        summaries: set[str] = set()
        verification = "missing"
        qualified = False
        digest = ""
        verification_files: list[Path] = []
        for directory in directories:
            for child in directory.iterdir():
                plan = re.fullmatch(r".+-(\d{2})-PLAN\.md", child.name)
                summary = re.fullmatch(r".+-(\d{2})-SUMMARY\.md", child.name)
                if plan:
                    plans.add(plan.group(1))
                elif summary:
                    summaries.add(summary.group(1))
                elif child.name.endswith("-VERIFICATION.md") and child.is_file():
                    verification_files.append(child)
        if len(verification_files) == 1:
            try:
                verification, qualified, digest = _verification_state(verification_files[0])
            except OSError:
                verification, qualified = "unreadable", True
        elif verification_files:
            # Several candidates make "the" verification result ambiguous, never a pass.
            verification, qualified = "ambiguous", True
        missing = len(plans - summaries)
        passed = bool(plans) and missing == 0 and verification == "passed" and not qualified
        states.append(
            {
                "phase": label,
                "plans": len(plans),
                "summaries": len(plans & summaries),
                "missing_summaries": missing,
                "verification": verification,
                "qualified": qualified,
                "passed": passed,
                "verification_sha256": digest,
            }
        )
    return states


def verb_dependency_preflight(ctx: Context) -> None:
    states = inspect_dependency_state(ctx.root)
    ctx.extra["phases"] = [
        {k: v for k, v in state.items() if k != "verification_sha256"} for state in states
    ]
    ctx.extra["phase_03_1_gate"] = "independent_not_evaluated"
    passed = all(state["passed"] for state in states)
    ctx.check("prerequisite_phases_unqualified_passed", passed)
    require(passed, "dependency_unqualified", "state_not_passed")
    if ctx.has("--validate-existing"):
        document = ctx.doc("--validate-existing")
        recorded = {item["phase"]: item for item in document["phases"]}
        for state in states:
            item = recorded.get(state["phase"])
            require(item is not None, "binding_mismatch", "phase_missing")
            assert item is not None
            require(item["verification_sha256"] == state["verification_sha256"], "digest_mismatch", "verification")
            require(item["plans"] == state["plans"] and item["summaries"] == state["summaries"], "binding_mismatch", "counts")
        return
    if ctx.has("--output"):
        body = {
            "status": "PASSED",
            "phases": [
                {
                    "phase": state["phase"],
                    "plans": state["plans"],
                    "summaries": state["summaries"],
                    "verification_status": "passed",
                    "verification_sha256": state["verification_sha256"],
                }
                for state in states
            ],
        }
        digests = {f"phase-{s['phase'].replace('.', '-')}": s["verification_sha256"] for s in states}
        document = finalize_document(
            "fabric-iq-dependency-preflight.v1",
            body,
            ctx.registry,
            ctx.now,
            producer=ctx.producer("fabric-iq-dependency-preflight.v1"),
            input_digests=digests,
        )
        ctx.create("--output", document)


# --------------------------------------------------------------------------- #
# Independent saved-plan inspection (cloud-change-inspect)
# --------------------------------------------------------------------------- #

_TF_ACTIONS = {
    ("no-op",): "no-op",
    ("create",): "create",
    ("update",): "update",
    ("read",): "read",
    ("delete",): "delete",
    ("create", "delete"): "replace",
    ("delete", "create"): "replace",
}
_MASK_KEYS = frozenset({"before_sensitive", "after_sensitive", "sensitive_values"})
_OUTPUT_KEYS = frozenset({"output_changes", "outputs"})
_CREDENTIAL_KEYS = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "bearer",
        "password",
        "secret",
        "client_secret",
        "credential",
        "credentials",
        "authorization_header",
        "signed_url",
        "sas",
    }
)
_TF_DEPTH = 64
_DROP = object()


def _tf_depth(depth: int) -> None:
    require(depth <= _TF_DEPTH, "plan_inspection_invalid", "depth")


def _sensitive_leaf(mask: object, depth: int = 0) -> bool:
    _tf_depth(depth)
    if mask is True:
        return True
    if isinstance(mask, dict):
        return any(_sensitive_leaf(child, depth + 1) for child in mask.values())
    if isinstance(mask, list):
        return any(_sensitive_leaf(child, depth + 1) for child in mask)
    return False


def _has_sensitive(node: object, depth: int = 0) -> bool:
    """True if Terraform marks ANY value in the plan JSON as sensitive."""

    _tf_depth(depth)
    if isinstance(node, dict):
        for key, child in node.items():
            if key in _MASK_KEYS:
                if _sensitive_leaf(child):
                    return True
                continue
            if (
                key in _OUTPUT_KEYS
                and isinstance(child, dict)
                and any(isinstance(out, dict) and out.get("sensitive") is True for out in child.values())
            ):
                return True
            if _has_sensitive(child, depth + 1):
                return True
    elif isinstance(node, list):
        return any(_has_sensitive(child, depth + 1) for child in node)
    return False


def _secret_like(node: object, depth: int = 0, *, credential_keys: bool = False) -> bool:
    """Secret-shaped strings anywhere; credential-named keys with values in change bodies."""

    _tf_depth(depth)
    if isinstance(node, str):
        return any(pattern.search(node) for pattern in _SOURCE_SECRET_PATTERNS)
    if isinstance(node, dict):
        for key, child in node.items():
            if credential_keys and str(key).casefold() in _CREDENTIAL_KEYS and child not in (None, "", [], {}):
                return True
            if _secret_like(child, depth + 1, credential_keys=credential_keys):
                return True
    elif isinstance(node, list):
        return any(_secret_like(child, depth + 1, credential_keys=credential_keys) for child in node)
    return False


def _drop_sensitive(value: object, mask: object, depth: int = 0) -> object:
    """Remove every value Terraform flags sensitive (defence in depth: such plans
    are rejected before hashing, so this only ever sees an all-false mask)."""

    _tf_depth(depth)
    if mask is True:
        return _DROP
    if isinstance(value, dict) and isinstance(mask, dict):
        kept = {k: _drop_sensitive(child, mask.get(k, False), depth + 1) for k, child in value.items()}
        return {k: child for k, child in kept.items() if child is not _DROP}
    if isinstance(value, list) and isinstance(mask, list):
        kept_items = [
            _drop_sensitive(child, mask[i] if i < len(mask) else False, depth + 1)
            for i, child in enumerate(value)
        ]
        return [child for child in kept_items if child is not _DROP]
    return value


def normalized_config(change: Mapping[str, Any]) -> dict[str, Any]:
    """Secret-free, key-order-independent configuration of one resource change."""

    after = _drop_sensitive(change.get("after"), change.get("after_sensitive"))
    return {"after": None if after is _DROP else after, "after_unknown": change.get("after_unknown")}


def derive_inspection(saved_plan_sha256: str, resources: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Every hash of an inspection, recomputed from its resources and saved-plan digest."""

    ordered = sorted(resources, key=lambda item: item["address"])
    addresses = sha256_canonical([item["address"] for item in ordered])
    change_set = sha256_canonical([[item["address"], item["action"]] for item in ordered])
    config = sha256_canonical([[item["address"], item["config_sha256"]] for item in ordered])
    return {
        "addresses_sha256": addresses,
        "change_set_sha256": change_set,
        "config_sha256": config,
        "inspected_digest": sha256_canonical(
            {
                "saved_plan_sha256": saved_plan_sha256,
                "addresses_sha256": addresses,
                "change_set_sha256": change_set,
                "config_sha256": config,
            }
        ),
    }


def inspect_terraform_plan(raw: bytes, saved_plan_sha256: str) -> dict[str, Any]:
    """Compute the inspection body from ``terraform show -json`` bytes (pure, offline)."""

    try:
        plan = _strict_json(raw)
    except ValidatorError as exc:
        raise ValidatorError("plan_inspection_invalid", "json") from exc
    require(
        isinstance(plan, dict)
        and isinstance(plan.get("format_version"), str)
        and isinstance(plan.get("terraform_version"), str)
        and isinstance(plan.get("resource_changes"), list),
        "plan_inspection_invalid",
        "not_terraform_plan",
    )
    require(ID_RE.fullmatch(plan["format_version"]) and ID_RE.fullmatch(plan["terraform_version"]), "plan_inspection_invalid", "version")
    require(plan.get("errored") is not True, "plan_inspection_invalid", "errored_plan")
    require(not _has_sensitive(plan), "sensitive_value_present", "sensitive_marked")
    configuration = plan.get("configuration")
    declared = {}
    if isinstance(configuration, dict) and isinstance(configuration.get("root_module"), dict):
        declared = configuration["root_module"].get("variables") or {}
    supplied = plan.get("variables") or {}
    if isinstance(declared, dict) and isinstance(supplied, dict):
        require(
            not any(isinstance(spec, dict) and spec.get("sensitive") is True and name in supplied for name, spec in declared.items()),
            "sensitive_value_present",
            "sensitive_variable",
        )
    require(not _secret_like(plan), "sensitive_value_present", "secret_pattern")
    resources: list[dict[str, Any]] = []
    seen: set[str] = set()
    no_op = 0
    for item in plan["resource_changes"]:
        require(isinstance(item, dict) and isinstance(item.get("address"), str), "plan_inspection_invalid", "resource_change")
        change = item.get("change")
        require(isinstance(change, dict) and isinstance(change.get("actions"), list), "plan_inspection_invalid", "change")
        address = item["address"]
        require(ADDRESS_RE.fullmatch(address) is not None, "plan_inspection_invalid", "address")
        require(address not in seen, "plan_inspection_invalid", "duplicate_address")
        seen.add(address)
        require(all(isinstance(a, str) for a in change["actions"]), "plan_inspection_invalid", "actions")
        action = _TF_ACTIONS.get(tuple(change["actions"]))
        require(action is not None, "plan_inspection_invalid", "action_set")
        require(
            not _secret_like(
                [change.get("before"), change.get("after")], credential_keys=True
            ),
            "sensitive_value_present",
            "credential_value",
        )
        if action == "no-op":
            no_op += 1
            continue
        resources.append(
            {
                "address": address,
                "action": action,
                "config_sha256": sha256_canonical(normalized_config(change)),
            }
        )
    resources.sort(key=lambda entry: entry["address"])
    return {
        "status": "INSPECTED",
        "saved_plan_sha256": saved_plan_sha256,
        "plan_json_sha256": sha256_bytes(raw),
        "terraform_version": plan["terraform_version"],
        "format_version": plan["format_version"],
        "resources": resources,
        "no_op_count": no_op,
        **derive_inspection(saved_plan_sha256, resources),
    }


def bind_inspection(
    ctx: Context,
    plan: Mapping[str, Any],
    inspection: Mapping[str, Any],
    approval: Mapping[str, Any] | None,
) -> str:
    """Bind the manifest (and the approval, when given) to the independent inspection.

    Returns the independently recomputed inspected digest.
    """

    require(inspection["saved_plan_sha256"] == plan["saved_plan_sha256"], "plan_mismatch", "inspection_saved_plan")
    derived = derive_inspection(inspection["saved_plan_sha256"], inspection["resources"])
    for key, value in derived.items():
        require(inspection[key] == value, "digest_mismatch", "inspection_derived")
    if ctx.has("--plan-show-json"):
        fresh = inspect_terraform_plan(ctx.raw_bytes("--plan-show-json"), plan["saved_plan_sha256"])
        require(
            fresh["resources"] == inspection["resources"] and fresh["inspected_digest"] == derived["inspected_digest"],
            "digest_mismatch",
            "inspection_recompute",
        )
    manifest = {a["resource_address"]: a for a in plan["actions"] if a["action"] != "no-op"}
    inspected = {r["address"]: r for r in inspection["resources"]}
    require(
        {address: a["action"] for address, a in manifest.items()}
        == {address: r["action"] for address, r in inspected.items()},
        "plan_mismatch",
        "inspected_actions",
    )
    require(
        all(a["config_sha256"] == inspected[address]["config_sha256"] for address, a in manifest.items()),
        "plan_mismatch",
        "inspected_config",
    )
    if approval is not None:
        for key in ("addresses_sha256", "config_sha256"):
            if key in approval:
                require(approval[key] == derived[key], "plan_mismatch", "approval_vs_inspected")
        require("inspected_digest" in approval, "evidence_missing", "approval_inspected_digest")
        require(approval["inspected_digest"] == derived["inspected_digest"], "binding_mismatch", "inspected_digest")
    return derived["inspected_digest"]


def verb_cloud_change_inspect(ctx: Context) -> None:
    require(ctx.has("--saved-plan") != ctx.has("--saved-plan-sha256"), "usage", "saved_plan_source")
    raw = ctx.raw_bytes("--plan-show-json")
    if ctx.has("--saved-plan"):
        saved = ctx.raw_digest("--saved-plan")
    else:
        saved = str(ctx.value("--saved-plan-sha256"))
        _scalar("sha256", saved)
    body = inspect_terraform_plan(raw, saved)
    ctx.extra["inspected_digest"] = body["inspected_digest"]
    document = finalize_document(
        "fabric-iq-plan-inspection.v1",
        body,
        ctx.registry,
        ctx.now,
        producer=ctx.producer("fabric-iq-plan-inspection.v1"),
        input_digests={"saved_plan": saved, "plan_json": body["plan_json_sha256"]},
    )
    ctx.create("--output", document)
    ctx.check("terraform_plan_inspected_independently")


# --------------------------------------------------------------------------- #
# Prerequisite enforcement at mutation gates
# --------------------------------------------------------------------------- #


def require_dependency_state_current(ctx: Context, receipt: Mapping[str, Any]) -> None:
    """A receipt is only a cache: the phase files must still say PASSED and match it."""

    states = inspect_dependency_state(ctx.root)
    require(all(state["passed"] for state in states), "dependency_unqualified", "state_not_passed")
    recorded = {item["phase"]: item for item in receipt["phases"]}
    for state in states:
        item = recorded.get(state["phase"])
        require(item is not None, "binding_mismatch", "phase_missing")
        assert item is not None
        require(item["verification_sha256"] == state["verification_sha256"], "digest_mismatch", "verification")
        require(item["plans"] == state["plans"] and item["summaries"] == state["summaries"], "binding_mismatch", "counts")


def require_prerequisites(ctx: Context, saved_plan_sha256: str) -> None:
    """A mutation gate needs a PASSED dependency receipt OR a scoped owner exception."""

    try:
        receipt = ctx.fixed_doc(DEPENDENCY_PATH, "fabric-iq-dependency-preflight.v1", "dependency_unqualified")
        require_dependency_state_current(ctx, receipt)
    except ValidatorError:
        if not ctx.has("--owner-exception"):
            raise
        use_owner_exception(ctx, saved_plan_sha256)
        ctx.extra["prerequisite_basis"] = "owner_exception"
        ctx.check("owner_exception_scoped_signed_current")
        return
    ctx.extra["prerequisite_basis"] = "dependency_receipt"
    ctx.check("dependency_receipt_passed")


def use_owner_exception(ctx: Context, saved_plan_sha256: str) -> None:
    exception = ctx.doc("--owner-exception")  # schema, freshness, owner signature
    scope = exception["action_scope"]
    require(scope["verb"] == ctx.verb, "owner_exception_invalid", "verb_scope")
    require(scope["saved_plan_sha256"] == saved_plan_sha256, "owner_exception_invalid", "plan_scope")
    unpassed = {state["phase"] for state in inspect_dependency_state(ctx.root) if not state["passed"]}
    require(unpassed <= set(exception["prerequisites"]), "owner_exception_invalid", "prerequisite_scope")
    lifetime = parse_timestamp(exception["expires_at"]) - parse_timestamp(exception["created_at"])
    limit = timedelta(days=ctx.registry["limits"]["owner_exception_max_days"])
    require(lifetime <= limit, "owner_exception_invalid", "lifetime")


# --------------------------------------------------------------------------- #
# OBO design / branch
# --------------------------------------------------------------------------- #

_SOURCE_SECRET_PATTERNS = tuple(
    re.compile(item)
    for item in (
        r"-----BEGIN",
        r"Bearer [A-Za-z0-9._~+/-]{12,}",
        r"[?&]sig=[A-Za-z0-9%]{8,}",
        r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    )
)
_MANIFEST_IGNORED = frozenset({"__pycache__", ".pytest_cache", ".DS_Store"})


def parent_manifest(root: Path, rel: str, governed: frozenset[str]) -> str:
    """Digest of the parent directory listing excluding governed/transient names."""

    parent_rel = rel.rpartition("/")[0]
    parent = root / parent_rel if parent_rel else root
    names: list[str] = []
    if parent.is_dir():
        for child in sorted(parent.iterdir(), key=lambda item: item.name):
            child_rel = f"{parent_rel}/{child.name}" if parent_rel else child.name
            if child_rel in governed or child.name in _MANIFEST_IGNORED or child.name.startswith(".tmp-"):
                continue
            names.append(child.name + ("/" if child.is_dir() else ""))
    return sha256_bytes("\n".join(names).encode("utf-8"))


def validate_obo_design(ctx: Context, document: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    own = ctx.registry["ownership"]
    expected = {"APPROVED_GATEWAY": "GATEWAY", "APPROVED_API": "API"}
    require(document["selected_branch"] == expected[document["status"]], "branch_mismatch", "selection")
    branch_files: dict[str, list[dict[str, Any]]] = {}
    for name, key in (("gateway", "GATEWAY"), ("api", "API")):
        files = document["branches"][name]["files"]
        paths = [item["path"] for item in files]
        require(len(paths) == len(set(paths)) and set(paths) == set(own[key]), "ownership_violation", "exact_ownership")
        for item in files:
            if item["baseline"] == "EXISTING":
                require("sha256" in item and "parent_manifest_sha256" not in item, "baseline_invalid", "existing")
            else:
                require("parent_manifest_sha256" in item and "sha256" not in item, "baseline_invalid", "absent")
        branch_files[name] = files
    shared = document["shared_files"]
    require(len(shared) == len(set(shared)) and set(shared) <= set(own["SHARED"]), "ownership_violation", "shared_closed")
    require(not set(shared) & (set(own["GATEWAY"]) | set(own["API"])), "ownership_violation", "shared_in_branch")
    require(not set(own["GATEWAY"]) & set(own["API"]), "ownership_violation", "branch_overlap")
    return branch_files


def verb_obo_approval(ctx: Context) -> None:
    document = ctx.doc("--approval")
    validate_obo_design(ctx, document)
    ctx.check("obo_design_valid")


def _verify_selected(root: Path, rel: str, markers: Sequence[str]) -> str:
    data = read_regular(root, rel, limit=1_048_576)
    require(len(data.strip()) > 0, "ownership_violation", "selected_empty")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidatorError("ownership_violation", "selected_not_utf8") from exc
    for pattern in _SOURCE_SECRET_PATTERNS:
        require(not pattern.search(text), "unsafe_content", "selected_secret")
    try:
        if rel.endswith(".py"):
            ast.parse(text)
        elif rel.endswith(".xml"):
            ElementTree.fromstring(text)
        elif rel.endswith(".tf"):
            require(text.count("{") == text.count("}"), "ownership_violation", "selected_tf_braces")
    except (SyntaxError, ElementTree.ParseError, ValueError) as exc:
        raise ValidatorError("ownership_violation", "selected_schema") from exc
    for marker in markers:
        require(marker in text, "ownership_violation", "selected_marker")
    return sha256_bytes(data)


def verb_obo_branch(ctx: Context) -> None:
    document = ctx.doc("--approval")
    branches = validate_obo_design(ctx, document)
    own = ctx.registry["ownership"]
    allowlist = csv_values(ctx.value("--shared-allowlist"))
    require(set(allowlist) == set(document["shared_files"]) and set(allowlist) <= set(own["SHARED"]), "ownership_violation", "shared_allowlist")
    selected_name = document["selected_branch"].casefold()
    other_name = "api" if selected_name == "gateway" else "gateway"
    governed = frozenset(own["GATEWAY"]) | frozenset(own["API"]) | frozenset(own["SHARED"])

    selected_files: dict[str, str] = {}
    for item in branches[selected_name]:
        selected_files[item["path"]] = _verify_selected(ctx.root, item["path"], item.get("required_markers", []))
    non_selected_existing: dict[str, str] = {}
    non_selected_absent: list[str] = []
    for item in branches[other_name]:
        _, absolute = resolve_rel(ctx.root, item["path"])
        if item["baseline"] == "EXISTING":
            require(absolute.is_file(), "ownership_violation", "non_selected_missing")
            digest = sha256_bytes(absolute.read_bytes())
            require(digest == item["sha256"], "ownership_violation", "non_selected_changed")
            non_selected_existing[item["path"]] = digest
        else:
            require(not absolute.exists(), "ownership_violation", "non_selected_present")
            require(
                parent_manifest(ctx.root, item["path"], governed) == item["parent_manifest_sha256"],
                "baseline_invalid",
                "parent_manifest",
            )
            non_selected_absent.append(item["path"])
    shared_files: dict[str, str] = {}
    for path in allowlist:
        _, absolute = resolve_rel(ctx.root, path)
        require(absolute.is_file(), "ownership_violation", "shared_missing")
        shared_files[path] = sha256_bytes(absolute.read_bytes())
    ctx.check("selected_schema_and_content")
    ctx.check("non_selected_unchanged_or_absent")
    ctx.check("shared_allowlist_closed")
    body = {
        "status": "PASS",
        "selected_branch": document["selected_branch"],
        "approval_content_sha256": document["content_sha256"],
        "selected_files": selected_files,
        "non_selected_existing": non_selected_existing,
        "non_selected_absent": sorted(non_selected_absent),
        "shared_allowlist": sorted(allowlist),
        "shared_files": shared_files,
    }
    receipt = finalize_document(
        "fabric-iq-obo-branch-implementation.v1",
        body,
        ctx.registry,
        ctx.now,
        producer=ctx.producer("fabric-iq-obo-branch-implementation.v1"),
        input_digests={"obo_design": document["content_sha256"]},
    )
    ctx.create("--output", receipt)


# --------------------------------------------------------------------------- #
# Approvals / readiness
# --------------------------------------------------------------------------- #


def verb_data_agent_approval(ctx: Context) -> None:
    document = ctx.doc("--approval")
    delegation = document["delegation"]
    require(delegation["mode"] == "user-delegation" and delegation["direct_managed_identity_allowed"] is False, "delegation_invalid", "mode")
    require(len(document["source_binding_digests"]) >= 1, "delegation_invalid", "source_bindings")
    ctx.check("user_delegation_permissions_required")


def verb_readiness_gate(ctx: Context) -> None:
    delegation = ctx.doc("--data-agent-delegation")
    ctx.doc("--network")
    ctx.doc("--region-tenant")
    require(
        delegation["delegation"]["mode"] == "user-delegation"
        and delegation["delegation"]["direct_managed_identity_allowed"] is False,
        "delegation_invalid",
        "direct_identity",
    )
    ctx.check("three_readiness_receipts_current_and_signed")


def verb_native_connection_readiness(ctx: Context) -> None:
    require(ctx.value("--require-stage") == "off", "usage", "stage")
    readiness = ctx.doc("--readiness")
    apply = ctx.doc("--apply-receipt")
    approval = ctx.doc("--obo-approval")
    implementation = ctx.doc("--obo-implementation")
    validate_obo_design(ctx, approval)
    require(readiness["apply_receipt_content_sha256"] == apply["content_sha256"], "binding_mismatch", "apply")
    require(readiness["obo_approval_content_sha256"] == approval["content_sha256"], "binding_mismatch", "obo_approval")
    require(readiness["obo_implementation_content_sha256"] == implementation["content_sha256"], "binding_mismatch", "obo_implementation")
    require(implementation["approval_content_sha256"] == approval["content_sha256"], "binding_mismatch", "implementation_approval")
    require(implementation["selected_branch"] == approval["selected_branch"], "branch_mismatch", "implementation_branch")
    require(apply["stage"] == "off" and readiness["stage"] == "off", "threshold_not_met", "stage_off")
    require(rates_zero(apply["rates"]) and rates_zero(readiness["rates"]), "threshold_not_met", "zero_rates")
    require(apply["kill_switch_armed"] is True and apply["display_enabled"] is False, "threshold_not_met", "kill_display")
    ctx.check("native_connection_bound_to_apply_and_obo")


# --------------------------------------------------------------------------- #
# Image / cloud change
# --------------------------------------------------------------------------- #


def _git_clean(root: Path, paths: Sequence[str]) -> None:
    try:
        for offset in range(0, len(paths), 200):
            completed = subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "status",
                    "--porcelain",
                    "--untracked-files=no",
                    "--",
                    *paths[offset : offset + 200],
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            require(completed.returncode == 0, "internal_error", "git_status")
            require(not completed.stdout.strip(), "tree_unclean", "uncommitted_runtime_source")
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValidatorError("internal_error", "git_unavailable") from exc


def verb_image_gate(ctx: Context) -> None:
    image = ctx.doc("--image")
    plan = ctx.doc("--plan-json")
    approval = ctx.doc("--approval")
    apply = ctx.doc("--apply-receipt") if ctx.has("--apply-receipt") else None
    require_prerequisites(ctx, plan["saved_plan_sha256"])
    require(plan["scope"] == "image-only", "plan_mismatch", "scope_image_only")
    check_plan_internal(plan, ctx.registry)
    check_cloud_bindings(plan, approval, apply)
    binding = image_binding(image)
    require(plan["image_sha256"] == binding and approval["image_sha256"] == binding, "binding_mismatch", "image_predecessor")
    require(plan["evidence_refs"].get("plan09_config") == image["plan09_config_digest"], "binding_mismatch", "plan09_config")
    for name, key in (("Dockerfile", "dockerfile_sha256"), ("uv.lock", "lock_sha256")):
        _, absolute = resolve_rel(ctx.root, name)
        require(absolute.is_file(), "evidence_missing", "build_input")
        require(sha256_bytes(absolute.read_bytes()) == image[key], "digest_mismatch", "build_input")
    manifest = image["runtime_source_manifest"]
    expected: set[str] = set()
    if ctx.has("--require-files"):
        expected |= set(csv_values(ctx.value("--require-files")))
    if ctx.has("--require-runtime-glob"):
        pattern = str(ctx.value("--require-runtime-glob"))
        require(STR_FLAG_RE.fullmatch(pattern) and not pattern.startswith(("/", "-")) and ".." not in pattern, "usage", "glob")
        matched = sorted(p.relative_to(ctx.root).as_posix() for p in ctx.root.glob(pattern) if p.is_file() and not p.is_symlink())
        require(len(matched) <= 5000, "input_too_large", "glob_count")
        expected |= set(matched)
    require(expected, "evidence_missing", "runtime_source_expectation")
    require(expected <= set(manifest), "digest_mismatch", "manifest_incomplete")
    for path in sorted(set(manifest) | expected):
        _, absolute = resolve_rel(ctx.root, path)
        require(absolute.is_file() and sha256_bytes(absolute.read_bytes()) == manifest.get(path), "digest_mismatch", "manifest_content")
    if ctx.has("--require-committed-clean-tree"):
        _git_clean(ctx.root, sorted(expected | {"Dockerfile", "uv.lock"}))
    for flag in ("--require-deployed-digest", "--require-health-ready", "--require-provider-display-zero"):
        if ctx.has(flag):
            require(apply is not None, "evidence_missing", "apply_receipt_required")
    if apply is not None:
        require(apply.get("deployed_image_digest") == image["registry_digest"], "binding_mismatch", "deployed_digest")
        require(apply.get("predecessor_image_digest") == image["predecessor_digest"], "binding_mismatch", "predecessor")
        require(apply.get("health_ready") is True, "threshold_not_met", "health_ready")
        require(apply.get("health_target_hash") == image["health_target_hash"], "binding_mismatch", "health_target")
        require(apply.get("provider_calls") == 0 and apply.get("display_calls") == 0, "threshold_not_met", "provider_display_zero")
        require(apply["display_enabled"] is False and apply["kill_switch_armed"] is True, "threshold_not_met", "off_state")
    ctx.check("image_bound_to_signed_plan")


_EVIDENCE_REFS = {
    "--require-image-apply": "image_apply",
    "--require-rollout-alert-apply": "rollout_alert_apply",
    "--require-native-readiness": "native_readiness",
    "--require-obo-implementation": "obo_implementation",
}


def verb_cloud_change_gate(ctx: Context) -> None:
    plan = ctx.doc("--plan-json")
    approval = ctx.doc("--approval")
    apply = ctx.doc("--apply-receipt") if ctx.has("--apply-receipt") else None
    require_prerequisites(ctx, plan["saved_plan_sha256"])
    require(ctx.raw_digest("--saved-plan") == plan["saved_plan_sha256"], "digest_mismatch", "saved_plan_file")
    check_plan_internal(plan, ctx.registry)
    check_cloud_bindings(plan, approval, apply)
    bind_inspection(ctx, plan, ctx.doc("--inspection"), approval)
    if ctx.has("--stage"):
        require(plan["stage"] == ctx.value("--stage"), "plan_mismatch", "stage")
    if ctx.has("--require-stage"):
        require(plan["stage"] == ctx.value("--require-stage"), "plan_mismatch", "required_stage")
    rates = plan["rates"]
    if ctx.has("--max-rate"):
        require(all(value <= float(ctx.value("--max-rate")) for value in rates.values()), "threshold_not_met", "max_rate")
    if ctx.has("--require-zero-rates"):
        require(rates_zero(rates), "threshold_not_met", "zero_rates")
    if ctx.has("--require-kill"):
        require(plan["kill_switch_armed"] is True, "threshold_not_met", "kill")
    if ctx.has("--require-no-native-display"):
        require(plan["display_enabled"] is False, "threshold_not_met", "display")
    if ctx.has("--require-audit"):
        require(plan["audit_enabled"] is True, "threshold_not_met", "audit")
    if ctx.has("--require-activation-only-actions"):
        require(plan["scope"] == "activation-only", "plan_mismatch", "activation_only")
    for flag, key in _EVIDENCE_REFS.items():
        if ctx.has(flag):
            referenced = ctx.doc(flag)
            require(plan["evidence_refs"].get(key) == referenced["content_sha256"], "binding_mismatch", "evidence_ref")
    ctx.check("saved_plan_matches_signed_approval")
    ctx.check("approval_bound_to_independent_inspection")


# --------------------------------------------------------------------------- #
# Probes, release, signed artifacts
# --------------------------------------------------------------------------- #


def verb_obo_probe(ctx: Context) -> None:
    require(ctx.has("--validate-existing"), "live_unavailable", "offline_only")
    ctx.doc("--validate-existing")
    ctx.check("obo_probe_receipt_valid")


def verb_native_shape_probe(ctx: Context) -> None:
    require(ctx.has("--validate-existing"), "live_unavailable", "offline_only")
    document = ctx.doc("--validate-existing")
    if ctx.has("--require-status"):
        require(document["status"] == ctx.value("--require-status"), "status_not_executable", "status")
    if ctx.has("--require-capabilities"):
        for name in csv_values(ctx.value("--require-capabilities")):
            require(document["capabilities"].get(name) is True, "threshold_not_met", "capability")
    if ctx.has("--require-connection-readiness"):
        readiness = ctx.doc("--require-connection-readiness")
        require(document["connection_readiness_sha256"] == readiness["content_sha256"], "binding_mismatch", "readiness")
    ctx.check("native_shape_receipt_valid")


def verb_release_report(ctx: Context) -> None:
    wanted = ctx.value("--require-decision")
    document = ctx.doc("--validate-existing", executable=False)
    require(document["case_count"] == 88 and document["paired_n"] == 88, "count_mismatch", "paired_cases")
    if wanted is not None:
        require(document["decision"] == wanted, "status_not_executable", "decision")
    if ctx.has("--require-newer-than"):
        older = ctx.doc("--require-newer-than", executable=False)
        require(parse_timestamp(document["created_at"]) > parse_timestamp(older["created_at"]), "binding_mismatch", "not_newer")
        require(document["content_sha256"] != older["content_sha256"] and document["artifact_id"] != older["artifact_id"], "binding_mismatch", "not_distinct")
    ctx.check("release_report_valid")


def verb_signed_artifact(ctx: Context) -> None:
    schema_id = str(ctx.value("--schema"))
    schema = ctx.registry["schemas"].get(schema_id)
    require(schema is not None and schema.get("signature_roles"), "schema_invalid", "schema_not_signed")
    document = ctx.doc("--artifact")
    if ctx.has("--require-status"):
        require(document[schema["status"]["field"]] == ctx.value("--require-status"), "status_not_executable", "status")
    if ctx.has("--require-roles"):
        present = {entry["role"] for entry in document["signatures"]}
        require(set(csv_values(ctx.value("--require-roles"))) <= present, "role_missing", "roles")
    if ctx.has("--require-count"):
        require(len(document.get("items", [])) == ctx.value("--require-count"), "count_mismatch", "items")
    if ctx.has("--require-independent-reviewers"):
        peer = ctx.doc("--peer")
        require(
            document["reviewer_id_hash"] != peer["reviewer_id_hash"]
            and document["order_digest"] != peer["order_digest"]
            and not {e["signer_hash"] for e in document["signatures"]} & {e["signer_hash"] for e in peer["signatures"]},
            "reviewer_not_independent",
            "reviewers",
        )
    ctx.check("signed_artifact_valid")


# --------------------------------------------------------------------------- #
# Stage lifecycle
# --------------------------------------------------------------------------- #


_CANARY_STAGES = ("canary1", "canary2")
_CANARY_START_PRODUCER = {"canary1": "plan-13", "canary2": "plan-23"}
_CANARY_INTERVAL_DAYS = {"canary1": 7, "canary2": 14}
_CANARY_PRIOR_FLAGS = ("--prior-final", "--exit-review")
_CANARY_ONLY_FLAGS = (
    "--saved-plan", "--plan-json", "--inspection", "--plan-show-json", "--shadow", "--cost", *_CANARY_PRIOR_FLAGS,
)
_SHADOW_ONLY_FLAGS = (
    "--observation", "--require-no-native-display", "--require-deployed-stage-observation",
    "--require-off-kill-zero-native-calls", "--require-real-operation-child-spans",
)


def _pin_canary_inputs(ctx: Context, stage: str) -> None:
    root = ".planning/eval/fabric-iq"
    pinned = {
        "--authorization": f"{root}/approvals/{stage}-01.json",
        "--apply-receipt": f"{root}/cloud-applies/{stage}-01.apply.json",
        "--plan-json": f"{root}/cloud-plans/{stage}-01.plan.json",
        "--inspection": f"{root}/cloud-plans/{stage}-01.inspection.json",
        "--shadow": f"{root}/rollout/shadow-01/final.json",
        "--cost": f"{root}/rollout/shadow-01/cost.json",
    }
    if stage == "canary2":
        pinned["--prior-final"] = f"{root}/rollout/canary1-01/final.json"
        pinned["--exit-review"] = f"{root}/approvals/canary1-exit-01.json"
    for flag, rel in pinned.items():
        require(ctx.has(flag), "evidence_missing", "flag_absent")
        require(ctx.rel_paths.get(flag) == rel, "path_unknown", "stage_input_path")


def _canary_stage_start(ctx: Context, stage: str) -> None:
    """Record that a signed, inspected, applied canary window has opened (canary1 or canary2).

    Never applies anything. The start time is the validator clock: a late record only lengthens
    the wait, and the apply timestamp must fall between the last signature and the expiry. The apply
    receipt is unsigned, as on the Shadow path: STARTED records that an apply was reported, and the
    deployed behaviour is established only by live observation, not by this verb.
    """

    require(not any(ctx.has(flag) for flag in _SHADOW_ONLY_FLAGS), "usage", "shadow_only_input")
    if stage == "canary1":
        require(not any(ctx.has(flag) for flag in _CANARY_PRIOR_FLAGS), "usage", "cross_stage_input")
    _pin_canary_inputs(ctx, stage)
    authorization = ctx.doc("--authorization")
    require(authorization["schema_version"] == "fabric-iq-stage-authorization.v1", "schema_invalid", "authorization_schema")
    apply = ctx.doc("--apply-receipt")
    image = ctx.doc("--image")
    plan = ctx.doc("--plan-json")
    inspection = ctx.doc("--inspection")
    shadow = ctx.doc("--shadow")
    cost = ctx.doc("--cost")
    require_prerequisites(ctx, authorization["saved_plan_sha256"])
    require(authorization["stage"] == stage, "plan_mismatch", "authorization_stage")
    max_rate = float(authorization["max_rate"])
    require(0 < max_rate <= _CANARY_CAPS[stage], "threshold_not_met", "rate_cap")
    require(ctx.raw_digest("--saved-plan") == plan["saved_plan_sha256"], "digest_mismatch", "saved_plan_file")
    check_plan_internal(plan, ctx.registry)
    require(plan["scope"] == "canary" and plan["stage"] == stage, "plan_mismatch", "scope_stage")
    check_cloud_bindings(plan, authorization, apply)
    bind_inspection(ctx, plan, inspection, authorization)
    require(apply["stage"] == stage, "plan_mismatch", "apply_stage")
    require(bool(apply["rates"]) and apply["rates"] == plan["rates"], "plan_mismatch", "apply_rates")
    require(any(value > 0 for value in apply["rates"].values()), "threshold_not_met", "zero_rates")
    require(all(value <= max_rate for value in apply["rates"].values()), "threshold_not_met", "apply_rate")
    require(apply["kill_switch_armed"] is True and plan["kill_switch_armed"] is True, "threshold_not_met", "kill")
    require(plan["audit_enabled"] is True, "threshold_not_met", "audit")
    require(apply["display_enabled"] == plan["display_enabled"], "plan_mismatch", "apply_display")
    require(apply.get("deployed_image_digest") == image["registry_digest"], "binding_mismatch", "deployed_image")
    require(plan["image_sha256"] == image_binding(image), "binding_mismatch", "plan_image")
    require(
        shadow["stage"] == "shadow"
        and shadow["content_sha256"] == authorization["shadow_final_content_sha256"]
        and shadow["elapsed_days"] >= 7
        and shadow["turns"] >= 200,
        "threshold_not_met",
        "shadow_interval",
    )
    probe_ok(shadow.get("data_agent_probe"))
    require(
        cost["content_sha256"] == authorization["cost_content_sha256"]
        and cost["shadow_final_content_sha256"] == shadow["content_sha256"],
        "binding_mismatch",
        "cost_shadow",
    )
    digests = {
        "authorization": authorization["content_sha256"],
        "apply_receipt": apply["content_sha256"],
        "image": image["content_sha256"],
        "plan": plan["content_sha256"],
        "inspection": inspection["content_sha256"],
        "shadow": shadow["content_sha256"],
        "cost": cost["content_sha256"],
    }
    if stage == "canary2":
        prior = ctx.doc("--prior-final")
        exit_review = ctx.doc("--exit-review")
        require(
            prior["stage"] == "canary1" and prior["elapsed_days"] >= 7 and prior["turns"] >= 200 and prior["max_rate_observed"] <= _CANARY_CAPS["canary1"],
            "threshold_not_met",
            "canary1_interval",
        )
        require(authorization.get("exit_review_content_sha256") == exit_review["content_sha256"], "binding_mismatch", "exit_review")
        require(exit_review["stage_report_content_sha256"] == prior["content_sha256"], "binding_mismatch", "exit_review_report")
        review_signed = [parse_timestamp(entry["signed_at"]) for entry in exit_review["signatures"]]
        auth_signed = [parse_timestamp(entry["signed_at"]) for entry in authorization["signatures"]]
        # Approval events are ordered strictly: clock skew is for freshness, not for ordering approvals.
        require(
            parse_timestamp(prior["ended_at"]) <= min(review_signed) and max(review_signed) <= min(auth_signed),
            "binding_mismatch",
            "exit_review_order",
        )
        digests.update(prior_final=prior["content_sha256"], exit_review=exit_review["content_sha256"])
    else:
        require(not any(ctx.has(flag) for flag in _CANARY_PRIOR_FLAGS), "usage", "cross_stage_input")
    skew = timedelta(seconds=ctx.registry["limits"]["clock_skew_seconds"])
    applied = parse_timestamp(apply["applied_at"])
    last_signed = max(parse_timestamp(entry["signed_at"]) for entry in authorization["signatures"])
    expires = parse_timestamp(authorization["expires_at"])
    require(applied >= last_signed, "binding_mismatch", "apply_before_approval")
    require(applied <= ctx.now + skew, "not_yet_valid", "apply_future")
    require(applied <= expires, "expired", "apply_after_expiry")
    require(
        expires - ctx.now >= timedelta(days=_CANARY_INTERVAL_DAYS[stage] + 1),
        "expired",
        "authorization_ends_before_interval",
    )
    producer = _CANARY_START_PRODUCER[stage]
    require(ctx.args.get("--producer") in (None, producer), "usage", "producer_stage")
    body = {
        "status": "STARTED",
        "stage": stage,
        "authorization_content_sha256": authorization["content_sha256"],
        "apply_content_sha256": apply["content_sha256"],
        "started_at": iso(ctx.now),
        "max_rate": max_rate,
        "native_display_enabled": apply["display_enabled"],
    }
    start = finalize_document(
        "fabric-iq-stage-start.v1",
        body,
        ctx.registry,
        ctx.now,
        producer=producer,
        input_digests=digests,
    )
    ctx.create(
        "--start",
        start,
        expected_path=f".planning/eval/fabric-iq/rollout/{stage}-01/start.json",
        schema_id="fabric-iq-stage-start.v1",
    )


def verb_stage_start(ctx: Context) -> None:
    if ctx.value("--stage") in _CANARY_STAGES:
        _canary_stage_start(ctx, str(ctx.value("--stage")))
        return
    require(ctx.value("--stage") == "shadow", "usage", "stage")
    require(not any(ctx.has(flag) for flag in _CANARY_ONLY_FLAGS), "usage", "canary_only_input")
    authorization = ctx.doc("--authorization")
    require(authorization["schema_version"] == "fabric-iq-cloud-change-approval.v1", "schema_invalid", "authorization_schema")
    apply = ctx.doc("--apply-receipt")
    image = ctx.doc("--image")
    require_prerequisites(ctx, authorization["saved_plan_sha256"])
    require(authorization["scope"] == "activation-only", "plan_mismatch", "scope")
    bind_approval_apply(authorization, apply)
    require(apply["stage"] == "shadow" and apply["display_enabled"] is False, "threshold_not_met", "shadow_no_display")
    require(apply.get("deployed_image_digest") == image["registry_digest"], "binding_mismatch", "deployed_image")
    obs = observation(ctx, ["shadow-start"], ["shadow"])
    flags = obs["flags"]
    require(flags.get("off_kill_zero_native_calls") is True, "evidence_missing", "off_kill_zero_calls")
    require(flags.get("native_display_enabled") is False, "threshold_not_met", "display")
    require(REQUIRED_SPANS <= set(obs["span_names"]), "evidence_missing", "child_spans")
    body = {
        "status": "OBSERVED",
        "stage": "shadow",
        "authority": False,
        "observation_only": True,
        "activation_apply_content_sha256": apply["content_sha256"],
        "image_digest": image["registry_digest"],
        "started_at": obs["observed_from"],
        "observation_content_sha256": obs["content_sha256"],
        "off_kill_zero_native_calls": True,
        "real_operation_child_spans": True,
        "display_enabled": False,
    }
    report = finalize_document(
        "fabric-iq-stage-start-report.v1",
        body,
        ctx.registry,
        ctx.now,
        producer=ctx.producer("fabric-iq-stage-start-report.v1"),
        input_digests={
            "authorization": authorization["content_sha256"],
            "apply_receipt": apply["content_sha256"],
            "image": image["content_sha256"],
            "observation": obs["content_sha256"],
        },
    )
    ctx.create("--start", report)


def _start_time(start: Mapping[str, Any]) -> datetime:
    return parse_timestamp(start["started_at"])


def verb_interval_ready(ctx: Context) -> None:
    stage = str(ctx.value("--stage"))
    start = ctx.doc("--start")
    if start["schema_version"] == "fabric-iq-stage-start-report.v1":
        require(start["authority"] is False, "authority_claimed", "start_authority")
        require(stage == "shadow", "binding_mismatch", "stage")
        if ctx.has("--require-activation-apply"):
            apply = ctx.doc("--require-activation-apply")
            require(start["activation_apply_content_sha256"] == apply["content_sha256"], "binding_mismatch", "activation_apply")
    elif start["schema_version"] == "fabric-iq-stage-start.v1":
        require(start["stage"] == stage, "binding_mismatch", "stage")
    else:
        require(stage == "rollback", "binding_mismatch", "stage")
    started = _start_time(start)
    needs_observation = any(
        ctx.has(flag)
        for flag in ("--min-days", "--min-turns", "--min-additional-turns", "--consecutive-windows")
    )
    if needs_observation:
        obs = observation(ctx, ["interval", "stage-final", "rollback"], [stage])
        require(parse_timestamp(obs["observed_from"]) >= started - timedelta(seconds=ctx.registry["limits"]["clock_skew_seconds"]), "interval_not_elapsed", "before_start")
        if ctx.has("--min-days"):
            elapsed = parse_timestamp(obs["observed_to"]) - started
            require(elapsed >= timedelta(days=float(ctx.value("--min-days"))), "interval_not_elapsed", "days")
        if ctx.has("--min-turns"):
            require(obs["turns"] >= ctx.value("--min-turns"), "threshold_not_met", "turns")
        if ctx.has("--min-additional-turns"):
            require(obs["counts"].get("additional_turns", 0) >= ctx.value("--min-additional-turns"), "threshold_not_met", "additional_turns")
        if ctx.has("--consecutive-windows"):
            require(ctx.has("--window-minutes"), "usage", "window_minutes")
            check_windows(
                ctx,
                obs["windows"],
                count=int(ctx.value("--consecutive-windows")),
                minutes=int(ctx.value("--window-minutes")),
                not_before=started,
            )
    ctx.check("interval_elapsed_from_provider_timestamps")


def verb_stage_final(ctx: Context) -> None:
    stage = str(ctx.value("--stage"))
    start = ctx.doc("--start")
    authorization = ctx.doc("--authorization")
    apply = ctx.doc("--apply-receipt")
    obs = observation(ctx, ["stage-final"], [stage])
    require(apply["saved_plan_sha256"] == authorization["saved_plan_sha256"], "binding_mismatch", "saved_plan")
    require(apply["approval_content_sha256"] == authorization["content_sha256"], "binding_mismatch", "approval")
    require(apply["plan_content_sha256"] == authorization["plan_content_sha256"], "binding_mismatch", "plan")
    require(start["stage"] == stage, "binding_mismatch", "start_stage")
    producer_by_stage = {"shadow": "plan-19", "canary1": "plan-21", "canary2": "plan-25"}
    if ctx.args.get("--producer") is None:
        ctx.args["--producer"] = producer_by_stage[stage]
    if start["schema_version"] == "fabric-iq-stage-start-report.v1":
        require(start["authority"] is False, "authority_claimed", "start_authority")
        require(start["activation_apply_content_sha256"] == apply["content_sha256"], "binding_mismatch", "activation_apply")
    else:
        require(start["authorization_content_sha256"] == authorization["content_sha256"], "binding_mismatch", "authorization")
        require(start["apply_content_sha256"] == apply["content_sha256"], "binding_mismatch", "apply")
    started = _start_time(start)
    ended = parse_timestamp(obs["observed_to"])
    require(parse_timestamp(obs["observed_from"]) >= started - timedelta(seconds=ctx.registry["limits"]["clock_skew_seconds"]), "interval_not_elapsed", "before_start")
    elapsed_days = (ended - started).total_seconds() / 86400
    require(elapsed_days >= float(ctx.value("--min-days")), "interval_not_elapsed", "days")
    additional = int(obs["counts"].get("additional_turns", 0))
    if stage == "canary2":
        require(ctx.has("--min-additional-turns"), "usage", "min_additional_turns")
        require(additional >= ctx.value("--min-additional-turns"), "threshold_not_met", "additional_turns")
    else:
        require(ctx.has("--min-turns"), "usage", "min_turns")
        require(obs["turns"] >= ctx.value("--min-turns"), "threshold_not_met", "turns")
    if stage != "shadow":
        require(ctx.has("--max-rate"), "usage", "max_rate")
        require(obs["max_rate_observed"] <= float(ctx.value("--max-rate")), "threshold_not_met", "max_rate")
    display = obs["flags"].get("native_display_enabled")
    require(isinstance(display, bool), "evidence_missing", "display_flag")
    if stage == "shadow" or ctx.has("--require-no-native-display"):
        require(display is False, "threshold_not_met", "display")
    probe = obs.get("data_agent_probe")
    if stage == "shadow":
        probe_ok(probe)
    body: dict[str, Any] = {
        "status": "COMPLETE",
        "stage": stage,
        "start_content_sha256": start["content_sha256"],
        "observation_content_sha256": obs["content_sha256"],
        "started_at": start["started_at"],
        "ended_at": obs["observed_to"],
        "turns": obs["turns"],
        "additional_turns": additional,
        "elapsed_days": round(elapsed_days, 6),
        "max_rate_observed": obs["max_rate_observed"],
        "native_display_enabled": display,
    }
    digests = {
        "start": start["content_sha256"],
        "authorization": authorization["content_sha256"],
        "apply_receipt": apply["content_sha256"],
        "observation": obs["content_sha256"],
    }
    if ctx.has("--release"):
        release = ctx.doc("--release", executable=False)
        body["release_content_sha256"] = release["content_sha256"]
        digests["release"] = release["content_sha256"]
    if probe is not None:
        body["data_agent_probe"] = probe
    report = finalize_document(
        "fabric-iq-stage-report.v1",
        body,
        ctx.registry,
        ctx.now,
        producer=ctx.producer("fabric-iq-stage-report.v1"),
        input_digests=digests,
    )
    ctx.create("--output", report, expected_path=ctx.registry["stage_final_paths"][stage])


def verb_cost_gate(ctx: Context) -> None:
    cost = ctx.doc("--cost")
    shadow = ctx.doc("--shadow")
    require(shadow["stage"] == "shadow", "binding_mismatch", "shadow_stage")
    require(cost["shadow_final_content_sha256"] == shadow["content_sha256"], "binding_mismatch", "shadow_digest")
    require(
        parse_timestamp(cost["window_start"]) == parse_timestamp(shadow["started_at"])
        and parse_timestamp(cost["window_end"]) == parse_timestamp(shadow["ended_at"]),
        "binding_mismatch",
        "same_window",
    )
    require(cost["attributable_cost_micro"] <= cost["budget_micro"], "threshold_not_met", "budget")
    ctx.check("cost_current_and_same_window")


_CANARY_CAPS = {"canary1": 0.01, "canary2": 0.05}


def verb_promotion_gate(ctx: Context) -> None:
    stage = str(ctx.value("--stage"))
    approvers = set(csv_values(ctx.value("--require-approvers")))
    require(set(ctx.registry["required_roles"]["four_role"]) <= approvers, "role_missing", "approvers")
    max_rate = float(ctx.value("--max-rate"))
    require(0 < max_rate <= _CANARY_CAPS[stage], "threshold_not_met", "rate_cap")
    shadow = ctx.doc("--shadow")
    require(shadow["stage"] == "shadow" and shadow["elapsed_days"] >= 7 and shadow["turns"] >= 200, "threshold_not_met", "shadow_interval")
    probe_ok(shadow.get("data_agent_probe"))
    cost = ctx.doc("--cost")
    require(cost["shadow_final_content_sha256"] == shadow["content_sha256"], "binding_mismatch", "cost_shadow")
    plan = ctx.doc("--plan-json")
    require_prerequisites(ctx, plan["saved_plan_sha256"])
    require(plan["scope"] == "canary" and plan["stage"] == stage, "plan_mismatch", "scope_stage")
    check_plan_internal(plan, ctx.registry)
    require(all(value <= max_rate for value in plan["rates"].values()), "threshold_not_met", "plan_rate")
    require(ctx.raw_digest("--saved-plan") == plan["saved_plan_sha256"], "digest_mismatch", "saved_plan_file")
    inspected_digest = bind_inspection(ctx, plan, ctx.doc("--inspection"), None)
    digests = {
        "shadow": shadow["content_sha256"],
        "cost": cost["content_sha256"],
        "plan": plan["content_sha256"],
        "inspection": ctx.artifacts["--inspection"]["content_sha256"],
    }
    body: dict[str, Any] = {
        "status": "APPROVED",
        "stage": stage,
        "max_rate": max_rate,
        "plan_content_sha256": plan["content_sha256"],
        "saved_plan_sha256": plan["saved_plan_sha256"],
        "shadow_final_content_sha256": shadow["content_sha256"],
        "cost_content_sha256": cost["content_sha256"],
        "inspected_digest": inspected_digest,
    }
    if stage == "canary2":
        exit_review = ctx.doc("--exit")
        body["exit_review_content_sha256"] = exit_review["content_sha256"]
        digests["exit_review"] = exit_review["content_sha256"]
    require(ctx.has("--signatures"), "role_missing", "signatures_absent")
    signature_set = ctx.doc("--signatures")
    authorization = finalize_document(
        "fabric-iq-stage-authorization.v1",
        body,
        ctx.registry,
        ctx.now,
        producer=ctx.producer("fabric-iq-stage-authorization.v1"),
        input_digests=digests,
        created_at=parse_timestamp(signature_set["created_at"]),
        expires_at=parse_timestamp(signature_set["expires_at"]),
        signatures=signature_set["signatures"],
    )
    ctx.create("--output", authorization)


def verb_kill_switch_drill(ctx: Context) -> None:
    require(ctx.value("--require-final-stage") == "off", "usage", "final_stage")
    canary = ctx.doc("--canary")
    require(canary["stage"] == "canary2", "binding_mismatch", "canary_stage")
    rehearsal = ctx.doc("--off-state-rehearsal")
    apply = ctx.doc("--apply-receipt")
    approval = ctx.doc("--approval")
    require_prerequisites(ctx, approval["saved_plan_sha256"])
    require(approval["scope"] == "rollback", "plan_mismatch", "scope")
    bind_approval_apply(approval, apply)
    require(apply["stage"] == "off" and rates_zero(apply["rates"]) and apply["kill_switch_armed"] is True, "threshold_not_met", "rollback_off")
    digests = {
        "canary": canary["content_sha256"],
        "off_state_rehearsal": rehearsal["content_sha256"],
        "apply_receipt": apply["content_sha256"],
        "approval": approval["content_sha256"],
    }
    if not ctx.has("--output"):
        obs = observation(ctx, ["rollback"], ["rollback"])
        require(obs["flags"].get("cancellation_hooks_ok") is True, "evidence_missing", "cancellation_hooks")
        body = {
            "status": "STARTED",
            "apply_content_sha256": apply["content_sha256"],
            "approval_content_sha256": approval["content_sha256"],
            "started_at": obs["observed_from"],
            "cancellation_hooks_ok": True,
            "final_stage": "off",
        }
        digests["observation"] = obs["content_sha256"]
        start = finalize_document(
            "fabric-iq-rollback-start.v1",
            body,
            ctx.registry,
            ctx.now,
            producer=ctx.producer("fabric-iq-rollback-start.v1"),
            input_digests=digests,
        )
        ctx.create("--start", start)
        return
    start = ctx.doc("--start")
    require(start["apply_content_sha256"] == apply["content_sha256"], "binding_mismatch", "start_apply")
    require(start["approval_content_sha256"] == approval["content_sha256"], "binding_mismatch", "start_approval")
    obs = observation(ctx, ["rollback"], ["rollback"])
    count = int(ctx.value("--telemetry-windows") or 2)
    minutes = int(ctx.value("--window-minutes") or 15)
    require(count >= 2 and minutes >= 15, "threshold_not_met", "window_policy")
    check_windows(ctx, obs["windows"], count=count, minutes=minutes, not_before=parse_timestamp(start["started_at"]))
    preserved = obs.get("preserved_artifacts", {})
    require(PRESERVED_KEYS <= set(preserved), "preserved_missing", "preserved_artifacts")
    require(obs["flags"].get("final_stage_off") is True, "threshold_not_met", "final_stage")
    digests["start"] = start["content_sha256"]
    digests["observation"] = obs["content_sha256"]
    report = finalize_document(
        "fabric-iq-rollback-report.v1",
        {
            "status": "PASS",
            "start_content_sha256": start["content_sha256"],
            "off_state_rehearsal_content_sha256": rehearsal["content_sha256"],
            "windows": obs["windows"],
            "preserved_artifacts": preserved,
            "final_stage": "off",
        },
        ctx.registry,
        ctx.now,
        producer=ctx.producer("fabric-iq-rollback-report.v1"),
        input_digests=digests,
    )
    ctx.create("--output", report)


def _enabled_artifact_present(root: Path) -> bool:
    base = root / ".planning" / "eval" / "fabric-iq"
    if not base.is_dir():
        return False
    for path in base.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        if "enabled" in path.name.casefold():
            return True
        if path.suffix == ".json" and path.stat().st_size <= 1_048_576:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and (data.get("stage") == "enabled" or data.get("status") in {"ENABLED", "ENABLE"}):
                return True
    return False


def verb_final_gate(ctx: Context) -> None:
    require(ctx.value("--require-status") == "HOLD_OFF", "usage", "status")
    approvers = set(csv_values(ctx.value("--require-approvers")))
    require(set(ctx.registry["required_roles"]["final"]) <= approvers, "role_missing", "approvers")
    decision = ctx.doc("--decision")
    shadow = ctx.doc("--shadow")
    canary1 = ctx.doc("--canary1")
    canary2 = ctx.doc("--canary2")
    release = ctx.doc("--release", executable=False)
    rollback = ctx.doc("--rollback")
    require(shadow["stage"] == "shadow" and canary1["stage"] == "canary1" and canary2["stage"] == "canary2", "binding_mismatch", "stage_reports")
    probe_ok(shadow.get("data_agent_probe"))
    require(rollback["windows"] and all(w["provider_calls"] == 0 and w["display_calls"] == 0 and w["off_kill"] for w in rollback["windows"]), "threshold_not_met", "rollback_zero_calls")
    require(PRESERVED_KEYS <= set(rollback["preserved_artifacts"]), "preserved_missing", "preserved_artifacts")
    require(decision["preserved_artifacts"] == rollback["preserved_artifacts"], "preserved_missing", "decision_preserved")
    dependency = ctx.fixed_doc(DEPENDENCY_PATH, "fabric-iq-dependency-preflight.v1", "dependency_unqualified")
    require(ctx.has("--require-unqualified-dependency-passes"), "switch_missing", "unqualified_dependency_passes")
    require_dependency_state_current(ctx, dependency)
    evidence = decision["decision_evidence"]
    expected = {
        "shadow": shadow["content_sha256"],
        "canary1": canary1["content_sha256"],
        "canary2": canary2["content_sha256"],
        "release": release["content_sha256"],
        "rollback": rollback["content_sha256"],
        "dependency": dependency["content_sha256"],
    }
    require(FINAL_EVIDENCE_KEYS <= set(evidence), "evidence_missing", "decision_evidence_keys")
    for key, value in expected.items():
        require(evidence[key] == value, "digest_mismatch", "decision_evidence")
    require(not _enabled_artifact_present(ctx.root), "enabled_artifact_present", "enabled_artifact")
    ctx.check("final_hold_off_decision_valid")


VERBS: dict[str, Callable[[Context], None]] = {
    "dependency-preflight": verb_dependency_preflight,
    "obo-approval": verb_obo_approval,
    "obo-branch": verb_obo_branch,
    "data-agent-approval": verb_data_agent_approval,
    "readiness-gate": verb_readiness_gate,
    "native-connection-readiness": verb_native_connection_readiness,
    "image-gate": verb_image_gate,
    "cloud-change-inspect": verb_cloud_change_inspect,
    "cloud-change-gate": verb_cloud_change_gate,
    "obo-probe": verb_obo_probe,
    "native-shape-probe": verb_native_shape_probe,
    "release-report": verb_release_report,
    "signed-artifact": verb_signed_artifact,
    "stage-start": verb_stage_start,
    "interval-ready": verb_interval_ready,
    "stage-final": verb_stage_final,
    "cost-gate": verb_cost_gate,
    "promotion-gate": verb_promotion_gate,
    "kill-switch-drill": verb_kill_switch_drill,
    "final-gate": verb_final_gate,
}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


class _UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:
        raise _UsageError

    def exit(self, status: int = 0, message: str | None = None) -> Any:
        raise _UsageError


def _dest(flag: str) -> str:
    return flag.lstrip("-").replace("-", "_")


def build_parser(verb: str, spec: Mapping[str, Any]) -> _Parser:
    parser = _Parser(prog=f"validate_native_fabric_live.py {verb}", add_help=False, allow_abbrev=False)
    flags: dict[str, str] = dict(spec["flags"])
    if any(value.startswith(("output:", "io:")) for value in flags.values()):
        flags["--producer"] = "str"
    for flag, kind in flags.items():
        dest = _dest(flag)
        if kind == "switch":
            parser.add_argument(flag, dest=dest, action="store_true", default=False)
        elif kind == "int":
            parser.add_argument(flag, dest=dest, type=_int_arg, default=None)
        elif kind == "number":
            parser.add_argument(flag, dest=dest, type=_number_arg, default=None)
        elif kind.startswith("enum:"):
            parser.add_argument(flag, dest=dest, choices=kind[5:].split("|"), default=None)
        else:
            parser.add_argument(flag, dest=dest, type=str, default=None)
    return parser


def _int_arg(text: str) -> int:
    if not re.fullmatch(r"\d{1,7}", text):
        raise _UsageError
    return int(text)


def _number_arg(text: str) -> float:
    try:
        value = float(text)
    except ValueError as exc:
        raise _UsageError from exc
    if not math.isfinite(value) or value < 0:
        raise _UsageError
    return value


def _prepare(ctx: Context, spec: Mapping[str, Any]) -> None:
    flags: dict[str, str] = spec["flags"]
    for flag in spec["required"]:
        require(ctx.has(flag), "usage", "required_flag")
    for flag in spec["mandatory_switches"]:
        require(ctx.has(flag), "switch_missing", "mandatory_switch")
    seen: set[str] = set()
    output_present = False
    for flag, kind in flags.items():
        if not ctx.has(flag) or kind.split(":")[0] not in {"input", "output", "io", "raw"}:
            continue
        rel, _ = resolve_rel(ctx.root, str(ctx.value(flag)))
        require(rel not in seen, "path_duplicate", "same_path_twice")
        seen.add(rel)
        ctx.rel_paths[flag] = rel
        output_present = output_present or kind.startswith("output:")
    if output_present:
        require(ctx.has("--require-new-path"), "switch_missing", "require_new_path")
        require(not ctx.has("--read-only"), "usage", "read_only_conflict")
    for flag, kind in flags.items():
        if kind.startswith("output:") and ctx.has(flag):
            _, absolute = resolve_rel(ctx.root, ctx.rel_paths[flag])
            require(not absolute.exists(), "output_exists", "exists")


def _emit(report: Mapping[str, Any]) -> None:
    sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")


def _help_text(registry: Mapping[str, Any], verb: str | None = None) -> str:
    lines = ["usage: validate_native_fabric_live.py <verb> [flags]", ""]
    if verb is None:
        lines.append("Offline, fail-closed Phase 03.8 validators. Verbs:")
        for name in VERBS:
            lines.append(f"  {name}: {registry['verbs'][name]['description']}")
    else:
        spec = registry["verbs"][verb]
        lines.append(f"{verb}: {spec['description']}")
        lines.append(f"required flags: {', '.join(spec['required']) or 'none'}")
        lines.append(f"mandatory switches: {', '.join(spec['mandatory_switches']) or 'none'}")
        for flag, kind in spec["flags"].items():
            lines.append(f"  {flag} <{kind}>")
    return "\n".join(lines) + "\n"


def main(
    argv: Sequence[str] | None = None,
    *,
    root: Path | None = None,
    now: datetime | None = None,
) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    registry = load_registry()
    if not arguments or arguments[0] in {"-h", "--help"}:
        sys.stdout.write(_help_text(registry))
        return EXIT_PASS
    if arguments[0] in VERBS and len(arguments) == 2 and arguments[1] in {"-h", "--help"}:
        sys.stdout.write(_help_text(registry, arguments[0]))
        return EXIT_PASS
    verb = arguments[0]
    report: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA,
        "verb": verb if verb in VERBS else "unknown",
        "status": "BLOCKED",
        "reason_code": "usage",
        "checks": [],
    }
    ctx: Context | None = None
    try:
        require(verb in VERBS and verb in registry["verbs"], "usage", "unknown_verb")
        spec = registry["verbs"][verb]
        try:
            namespace = build_parser(verb, spec).parse_args(arguments[1:])
        except _UsageError as exc:
            raise ValidatorError("usage", "arguments") from exc
        values = {f"--{name.replace('_', '-')}": value for name, value in vars(namespace).items()}
        flag_specs = dict(spec["flags"])
        flag_specs["--producer"] = "str"
        ctx = Context(
            verb=verb,
            args=values,
            root=(root or ROOT).resolve(),
            now=(now or datetime.now(UTC)).astimezone(UTC),
            registry=registry,
            flag_specs=flag_specs,
        )
        _prepare(ctx, spec)
        VERBS[verb](ctx)
        report["status"] = "PASS"
        report["reason_code"] = "ok"
    except ValidatorError as exc:
        code = exc.code if exc.code in registry["reason_codes"] else "internal_error"
        report["status"] = exc.status and "HOLD" or "BLOCKED"
        report["reason_code"] = code
        if exc.label:
            report["failed_check"] = exc.label
        report["reason_sha256"] = sha256_bytes(f"{code}:{exc.label}".encode())
    except Exception as exc:  # noqa: BLE001 - arbitrary failures keep only a hash
        report["status"] = "BLOCKED"
        report["reason_code"] = "internal_error"
        report["reason_sha256"] = sha256_bytes(f"{type(exc).__name__}:{exc}".encode())
    if ctx is not None:
        report["checks"] = ctx.checks
        report["artifacts"] = ctx.artifacts
        report.update(ctx.extra)
    _emit(report)
    return EXIT_PASS if report["status"] == "PASS" else EXIT_BLOCKED


if __name__ == "__main__":
    sys.exit(main())
