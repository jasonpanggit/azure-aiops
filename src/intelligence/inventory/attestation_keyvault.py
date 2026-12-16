"""Key Vault REST adapter for the gate attestation signature.

Signing posts a SHA-256 digest to the key's ``sign`` operation; the private key never
leaves Key Vault. Verification is local: the verifier reads the pinned key's public
half once per key version and checks the ES256 signature with ``cryptography``, so the
API needs only key read permission and Key Vault is not on the per-request path.

No Key Vault SDK is used (no ``azure-keyvault-keys``): tokens come from ``azure-identity``
and calls go over ``httpx``. This module is imported only when signing mode is
``observe`` or ``required``.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric import ec

from .attestation_signing import (
    SIGNATURE_BYTES,
    KeyReference,
    SignatureInvalid,
    SignatureUnavailable,
    verify_es256,
)

_LOGGER = logging.getLogger(__name__)

API_VERSION = "7.4"
PUBLIC_KEY_TTL_SECONDS = 900.0
MAX_CACHED_KEYS = 16
_TIMEOUT_SECONDS = 10.0
_EC_KEY_TYPES = frozenset({"EC", "EC-HSM"})


class _LazyCredential:
    """Creates the credential on the first token request, never at configuration time."""

    def __init__(self, client_id: str | None, factory: Callable[[str | None], Any] | None) -> None:
        self._client_id = client_id
        self._factory = factory
        self._credential: Any = None
        self._lock = threading.Lock()

    def get_token(self, scope: str) -> str:
        with self._lock:
            if self._credential is None:
                factory = self._factory or _default_credential
                self._credential = factory(self._client_id)
            credential = self._credential
        return str(credential.get_token(scope).token)


def _default_credential(client_id: str | None) -> Any:
    from azure.identity import DefaultAzureCredential

    return DefaultAzureCredential(managed_identity_client_id=client_id)


def lazy_credential(
    client_id: str | None, factory: Callable[[str | None], Any] | None = None
) -> _LazyCredential:
    """A credential for ``client_id`` (managed identity) or the default chain when ``None``."""
    return _LazyCredential(client_id, factory)


def _scope(key: KeyReference) -> str:
    return f"https://{key.vault_host.split('.', 1)[1]}/.default"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(value: Any) -> bytes:
    if not isinstance(value, str):
        raise TypeError("not base64url")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class _KeyVaultClient:
    def __init__(self, key: KeyReference, credential: _LazyCredential, transport: Any) -> None:
        self._key = key
        self._credential = credential
        self._transport = transport

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        token = self._credential.get_token(_scope(self._key))
        with httpx.Client(transport=self._transport, timeout=_TIMEOUT_SECONDS) as client:
            return client.request(
                method, url, params={"api-version": API_VERSION},
                headers={"Authorization": f"Bearer {token}"}, **kwargs,
            )


class KeyVaultEs256Signer:
    """Signs with the pinned key through Key Vault's sign operation (publisher only)."""

    def __init__(self, key: KeyReference, credential: _LazyCredential, *, transport: Any = None) -> None:
        self._key = key
        self._client = _KeyVaultClient(key, credential, transport)

    def sign(self, message: bytes) -> tuple[str, bytes]:
        digest = hashlib.sha256(message).digest()
        try:
            response = self._client.request(
                "POST", f"{self._key.url}/sign", json={"alg": "ES256", "value": _b64(digest)}
            )
            response.raise_for_status()
            body = response.json()
            kid = body["kid"]
            raw = _unb64(body["value"])
        except Exception as exc:
            _LOGGER.warning("inventory_attestation_sign_failed key=%s error=%s", self._key.name, type(exc).__name__)
            raise RuntimeError("Key Vault signing of the inventory attestation failed") from exc
        self._key.version_of(kid)
        if len(raw) != SIGNATURE_BYTES:
            raise RuntimeError("Key Vault returned an unexpected signature length")
        return kid, raw


class KeyVaultAttestationVerifier:
    """Verifies against the pinned key's public half, cached per key version."""

    def __init__(
        self,
        key: KeyReference,
        credential: _LazyCredential,
        *,
        transport: Any = None,
        ttl_seconds: float = PUBLIC_KEY_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._key = key
        self.key_name = key.name
        self._client = _KeyVaultClient(key, credential, transport)
        self._ttl = ttl_seconds
        self._clock = clock
        self._wall_clock = wall_clock
        self._cache: dict[str, tuple[float, ec.EllipticCurvePublicKey]] = {}
        self._lock = threading.Lock()

    def verify(self, kid: str, message: bytes, signature: bytes) -> None:
        version = self._key.version_of(kid)  # the pin is checked before any network call
        verify_es256(self._public_key(version), message, signature)

    def _public_key(self, version: str) -> ec.EllipticCurvePublicKey:
        now = self._clock()
        with self._lock:
            cached = self._cache.get(version)
            if cached is not None and now - cached[0] < self._ttl:
                return cached[1]
        public_key = self._fetch(version)
        with self._lock:
            self._cache = {k: v for k, v in self._cache.items() if now - v[0] < self._ttl}
            if len(self._cache) >= MAX_CACHED_KEYS:
                self._cache.pop(min(self._cache, key=lambda item: self._cache[item][0]))
            self._cache[version] = (now, public_key)
        return public_key

    def _fetch(self, version: str) -> ec.EllipticCurvePublicKey:
        url = f"{self._key.url}/{version}"
        try:
            response = self._client.request("GET", url)
        except Exception as exc:  # token, transport and DNS failures alike
            raise SignatureUnavailable("Key Vault is unreachable") from exc
        if response.status_code == 404:
            raise SignatureInvalid("key version does not exist")
        if response.status_code != 200:
            raise SignatureUnavailable(f"Key Vault returned {response.status_code}")
        try:
            body = response.json()
            attributes = body.get("attributes") or {}
            jwk = body["key"]
            wall = self._wall_clock()
            if attributes.get("enabled") is False:
                raise SignatureInvalid("key version is disabled")
            if (nbf := attributes.get("nbf")) is not None and wall < nbf:
                raise SignatureInvalid("key version is not yet valid")
            if (exp := attributes.get("exp")) is not None and wall >= exp:
                raise SignatureInvalid("key version is expired")
            if jwk.get("kty") not in _EC_KEY_TYPES or jwk.get("crv") != "P-256":
                raise SignatureInvalid("key is not an EC P-256 key")
            if self._key.version_of(jwk.get("kid")) != version:
                raise SignatureInvalid("key response names another version")
            x, y = _unb64(jwk["x"]), _unb64(jwk["y"])
            if len(x) != 32 or len(y) != 32:
                raise SignatureInvalid("key coordinates have the wrong length")
            return ec.EllipticCurvePublicNumbers(
                int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()
            ).public_key()
        except SignatureInvalid:
            raise
        except Exception as exc:  # a malformed key document is never valid
            raise SignatureInvalid("key document is malformed") from exc
