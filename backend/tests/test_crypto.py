"""Unit tests for AES-256-GCM CredentialCipher."""

from __future__ import annotations

import base64
import os

import pytest
from app.core.crypto import (
    CredentialCipher,
    DecryptionError,
    generate_master_key_b64,
)


def test_encrypt_decrypt_roundtrip_with_aad() -> None:
    key_b64 = generate_master_key_b64()
    cipher = CredentialCipher.from_base64(key_b64, version="v1")
    secret = "postgresql+asyncpg://bi_ro:S3cr3t!P@ss@10.0.0.8:5432/analytics"

    envelope = cipher.encrypt(secret, aad="datasource:demo")
    assert envelope.startswith("v1:")
    assert secret not in envelope
    assert "S3cr3t" not in envelope

    decrypted = cipher.decrypt(envelope, aad="datasource:demo")
    assert decrypted == secret


def test_random_nonce_produces_unique_ciphertexts() -> None:
    cipher = CredentialCipher(os.urandom(32))
    secret = "same-password-every-time"

    c1 = cipher.encrypt(secret)
    c2 = cipher.encrypt(secret)
    assert c1 != c2
    assert cipher.decrypt(c1) == secret
    assert cipher.decrypt(c2) == secret


def test_tampered_ciphertext_fails_authentication() -> None:
    cipher = CredentialCipher(os.urandom(32))
    envelope = cipher.encrypt("super-secret-dsn")
    version, _, payload = envelope.partition(":")

    raw = bytearray(base64.urlsafe_b64decode(payload))
    raw[-1] ^= 0xFF
    tampered = f"{version}:{base64.urlsafe_b64encode(bytes(raw)).decode('ascii')}"

    with pytest.raises(DecryptionError):
        cipher.decrypt(tampered)


def test_wrong_aad_or_wrong_key_rejected() -> None:
    cipher_a = CredentialCipher(os.urandom(32))
    cipher_b = CredentialCipher(os.urandom(32))
    envelope = cipher_a.encrypt("secret", aad="ds:1")

    with pytest.raises(DecryptionError):
        cipher_a.decrypt(envelope, aad="ds:2")

    with pytest.raises(DecryptionError):
        cipher_b.decrypt(envelope, aad="ds:1")


def test_malformed_envelopes_rejected() -> None:
    cipher = CredentialCipher(os.urandom(32))

    for bad in ("", "no-version-colon", "v2:AAAA", "v1:not-base64!!!", "v1:AA=="):
        with pytest.raises(DecryptionError):
            cipher.decrypt(bad)


def test_invalid_key_length_rejected() -> None:
    with pytest.raises(ValueError, match="32-byte key"):
        CredentialCipher(b"short-key")

    short_b64 = base64.b64encode(b"x" * 16).decode("ascii")
    with pytest.raises(ValueError, match="32-byte key"):
        CredentialCipher.from_base64(short_b64)

    with pytest.raises(ValueError, match="valid base64"):
        CredentialCipher.from_base64("not!!valid!!base64")


def test_key_rotation_via_legacy_keys() -> None:
    old_key = generate_master_key_b64()
    new_key = generate_master_key_b64()

    old_cipher = CredentialCipher.from_base64(old_key, version="v1")
    old_envelope = old_cipher.encrypt("legacy-secret")

    rotated = CredentialCipher.from_base64(
        new_key,
        version="v2",
        legacy_keys_b64={"v1": old_key},
    )
    assert rotated.decrypt(old_envelope) == "legacy-secret"
    new_envelope = rotated.encrypt("fresh-secret")
    assert new_envelope.startswith("v2:")
    assert rotated.decrypt(new_envelope) == "fresh-secret"
