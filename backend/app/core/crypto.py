"""AES-256-GCM credential encryption utilities with versioned envelopes."""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

AES_256_KEY_BYTES = 32
GCM_NONCE_BYTES = 12
DEFAULT_KEY_VERSION = "v1"


class CryptoError(Exception):
    """Raised when encryption configuration or ciphertext validation fails."""


class DecryptionError(CryptoError):
    """Raised when ciphertext is malformed, corrupted, tampered, or uses wrong key."""


def generate_master_key_b64() -> str:
    """Generate a new 32-byte AES-256 key encoded as standard base64."""
    return base64.b64encode(os.urandom(AES_256_KEY_BYTES)).decode("ascii")


def _validate_key(key: bytes) -> None:
    if len(key) != AES_256_KEY_BYTES:
        raise ValueError(
            f"AES-256-GCM requires a {AES_256_KEY_BYTES}-byte key, got {len(key)} bytes"
        )


def _decode_master_key(key_b64: str) -> bytes:
    try:
        raw = base64.b64decode(key_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Master key must be valid base64") from exc
    _validate_key(raw)
    return raw


class CredentialCipher:
    """Envelope cipher producing `<version>:<urlsafe_b64(nonce || ciphertext+tag)>`."""

    def __init__(
        self,
        key: bytes,
        *,
        version: str = DEFAULT_KEY_VERSION,
        legacy_keys: dict[str, bytes] | None = None,
    ) -> None:
        _validate_key(key)
        if not version or ":" in version:
            raise ValueError("Key version must be non-empty and must not contain ':'")
        self._active_version = version
        self._keys: dict[str, AESGCM] = {version: AESGCM(key)}
        if legacy_keys:
            for legacy_ver, legacy_key in legacy_keys.items():
                _validate_key(legacy_key)
                if legacy_ver == version:
                    continue
                self._keys[legacy_ver] = AESGCM(legacy_key)

    @classmethod
    def from_base64(
        cls,
        key_b64: str,
        *,
        version: str = DEFAULT_KEY_VERSION,
        legacy_keys_b64: dict[str, str] | None = None,
    ) -> CredentialCipher:
        key = _decode_master_key(key_b64)
        legacy = (
            {ver: _decode_master_key(val) for ver, val in legacy_keys_b64.items()}
            if legacy_keys_b64
            else None
        )
        return cls(key, version=version, legacy_keys=legacy)

    @property
    def active_version(self) -> str:
        return self._active_version

    def encrypt(self, plaintext: str, *, aad: str | None = None) -> str:
        """Encrypt a UTF-8 secret string using a fresh random 96-bit nonce."""
        nonce = os.urandom(GCM_NONCE_BYTES)
        aad_bytes = aad.encode("utf-8") if aad is not None else None
        ciphertext = self._keys[self._active_version].encrypt(
            nonce,
            plaintext.encode("utf-8"),
            aad_bytes,
        )
        encoded = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
        return f"{self._active_version}:{encoded}"

    def decrypt(self, envelope: str, *, aad: str | None = None) -> str:
        """Decrypt and authenticate an envelope produced by `encrypt`."""
        if not envelope or ":" not in envelope:
            raise DecryptionError("Malformed encrypted envelope")

        version, _, encoded = envelope.partition(":")
        aead = self._keys.get(version)
        if aead is None:
            raise DecryptionError(f"Unknown encryption key version: {version!r}")

        try:
            blob = base64.urlsafe_b64decode(encoded.encode("ascii"))
        except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
            raise DecryptionError("Encrypted payload is not valid base64") from exc

        # AES-GCM authentication tag is 16 bytes
        if len(blob) < GCM_NONCE_BYTES + 16:
            raise DecryptionError("Encrypted payload is too short")

        nonce = blob[:GCM_NONCE_BYTES]
        ciphertext = blob[GCM_NONCE_BYTES:]
        aad_bytes = aad.encode("utf-8") if aad is not None else None

        try:
            plaintext = aead.decrypt(nonce, ciphertext, aad_bytes)
        except InvalidTag as exc:
            raise DecryptionError("Ciphertext authentication failed") from exc

        try:
            return plaintext.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise DecryptionError("Decrypted payload is not valid UTF-8") from exc
