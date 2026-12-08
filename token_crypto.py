"""Encryption at rest for Meta access tokens (20 Nov 2026).

Stored form:  enc1:<base64(nonce(12) + AES-256-GCM ciphertext)>
Key:          TOKEN_ENC_KEY env var (base64, 32 bytes), or the file ~/.nuren_monitor/token_enc.key.
decrypt() passes plaintext values through unchanged, so services can be deployed before the rows are migrated,
and a missing key only breaks encrypted values, never plaintext ones.
This same file is copied verbatim into fastapi/, django/ and clinic-api; keep them identical.
"""
from __future__ import annotations

import base64
import os

PREFIX = "enc1:"


def _key() -> bytes | None:
    raw = os.environ.get("TOKEN_ENC_KEY") or ""
    if not raw:
        try:
            raw = open(os.path.expanduser("~/.nuren_monitor/token_enc.key")).read().strip()
        except OSError:
            return None
    try:
        k = base64.b64decode(raw)
    except Exception:  # noqa: BLE001
        return None
    return k if len(k) == 32 else None


def encrypt(plain: str | None) -> str | None:
    if plain is None or plain == "" or str(plain).startswith(PREFIX):
        return plain
    k = _key()
    if k is None:
        raise RuntimeError("TOKEN_ENC_KEY not configured; refusing to store a token in plaintext")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    ct = AESGCM(k).encrypt(nonce, str(plain).encode(), b"meta-token")
    return PREFIX + base64.b64encode(nonce + ct).decode()


def decrypt(value: str | None) -> str | None:
    if value is None or not str(value).startswith(PREFIX):
        return value
    k = _key()
    if k is None:
        raise RuntimeError("TOKEN_ENC_KEY not configured; cannot decrypt stored token")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    blob = base64.b64decode(str(value)[len(PREFIX):])
    return AESGCM(k).decrypt(blob[:12], blob[12:], b"meta-token").decode()


def is_encrypted(value: str | None) -> bool:
    return bool(value) and str(value).startswith(PREFIX)
