"""Verify Firebase ID tokens server-side.

Firebase ID tokens are RS256 JWTs signed by Google with rotating keys published
at the URL below. We validate the signature, issuer, audience, and expiry —
which is what makes a Google sign-in actually mean something. Without this,
the only thing the backend learns from the frontend is "the user claims this
email," which an attacker can forge trivially.
"""
from __future__ import annotations

import logging
import os
import threading
import time

import jwt
import requests

logger = logging.getLogger(__name__)

# Public x509 certificates Google uses to sign Firebase ID tokens. Rotated
# periodically; we cache and refresh based on Cache-Control max-age.
_GOOGLE_CERTS_URL = (
    "https://www.googleapis.com/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com"
)

_certs_lock = threading.Lock()
_certs_cache: dict[str, str] = {}
_certs_expires_at: float = 0.0


def _refresh_certs() -> None:
    global _certs_cache, _certs_expires_at
    resp = requests.get(_GOOGLE_CERTS_URL, timeout=5)
    resp.raise_for_status()
    _certs_cache = resp.json()
    # Cache-Control: public, max-age=N — use it; fall back to 1h.
    max_age = 3600
    cc = resp.headers.get("Cache-Control", "")
    for token in cc.split(","):
        token = token.strip()
        if token.startswith("max-age="):
            try:
                max_age = int(token.split("=", 1)[1])
            except ValueError:
                pass
    _certs_expires_at = time.time() + max_age


def _get_signing_key(kid: str):
    global _certs_cache
    with _certs_lock:
        if time.time() >= _certs_expires_at or kid not in _certs_cache:
            _refresh_certs()
        cert_pem = _certs_cache.get(kid)
        if not cert_pem:
            raise jwt.InvalidTokenError(f"Unknown kid: {kid}")
    # PyJWT can derive a public key from an x509 cert via cryptography.
    from cryptography.hazmat.backends import default_backend
    from cryptography import x509
    cert = x509.load_pem_x509_certificate(cert_pem.encode("utf-8"), default_backend())
    return cert.public_key()


class FirebaseTokenError(Exception):
    pass


def verify_firebase_id_token(id_token: str) -> dict:
    """Return the decoded claims if the token is a valid Firebase ID token.

    Raises FirebaseTokenError otherwise. Required env var: FIREBASE_PROJECT_ID.
    """
    project_id = os.environ.get("FIREBASE_PROJECT_ID")
    if not project_id:
        raise FirebaseTokenError(
            "FIREBASE_PROJECT_ID not configured — server cannot verify Google sign-ins"
        )

    try:
        unverified_header = jwt.get_unverified_header(id_token)
    except jwt.InvalidTokenError as exc:
        raise FirebaseTokenError(f"malformed token: {exc}") from exc
    kid = unverified_header.get("kid")
    if not kid:
        raise FirebaseTokenError("token header missing kid")

    try:
        signing_key = _get_signing_key(kid)
    except Exception as exc:
        logger.warning("Could not fetch Firebase signing key %s: %s", kid, exc)
        raise FirebaseTokenError("could not fetch signing key") from exc

    try:
        claims = jwt.decode(
            id_token,
            key=signing_key,
            algorithms=["RS256"],
            audience=project_id,
            issuer=f"https://securetoken.google.com/{project_id}",
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise FirebaseTokenError("token expired") from exc
    except jwt.InvalidTokenError as exc:
        raise FirebaseTokenError(f"invalid token: {exc}") from exc

    if not claims.get("email_verified", False):
        raise FirebaseTokenError("email not verified by Google")
    if not claims.get("email"):
        raise FirebaseTokenError("token has no email claim")

    return claims
