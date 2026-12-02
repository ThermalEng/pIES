"""Stateless HMAC-signed OTP challenge and submission token helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Mapping
from typing import Any

from pies_market_gateway.contracts import GatewayValidationError, compute_publisher_email_digest


def _require_secret_bytes(hmac_secret: str | bytes) -> bytes:
    if isinstance(hmac_secret, str):
        raw = hmac_secret.encode("utf-8")
    elif isinstance(hmac_secret, (bytes, bytearray)):
        raw = bytes(hmac_secret)
    else:
        raise TypeError("hmac_secret must be str or bytes")
    if not raw:
        raise GatewayValidationError("hmac_secret must not be empty")
    return raw


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(token_part: str) -> bytes:
    pad_len = (-len(token_part)) % 4
    return base64.urlsafe_b64decode(token_part + ("=" * pad_len))


def _sign_token(payload: Mapping[str, Any], secret: bytes) -> str:
    encoded = _b64url_encode(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    sig = hmac.new(secret, encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{sig}"


def _verify_signed_token(
    token: str,
    *,
    secret: bytes,
    expected_purpose: str,
    now: int | None = None,
) -> dict[str, Any]:
    if not isinstance(token, str) or "." not in token:
        raise GatewayValidationError("Malformed signed token")
    encoded, dot, sig = token.partition(".")
    if not dot or not encoded or not sig or "." in sig:
        raise GatewayValidationError("Malformed signed token")

    expected_sig = hmac.new(secret, encoded.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        raise GatewayValidationError("Invalid token signature")

    try:
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except Exception as exc:
        raise GatewayValidationError(f"Malformed token payload: {exc}") from exc

    if not isinstance(payload, dict):
        raise GatewayValidationError("Token payload must be a JSON object")
    if payload.get("purpose") != expected_purpose:
        raise GatewayValidationError(
            f"Token purpose mismatch: expected {expected_purpose!r}, got {payload.get('purpose')!r}"
        )

    exp = payload.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, int):
        raise GatewayValidationError("Token missing integer 'exp'")
    current_time = int(time.time()) if now is None else int(now)
    if current_time > exp:
        raise GatewayValidationError("Token has expired")
    return payload


def _otp_digest(secret: bytes, salt: str, email_digest: str, otp_code: str) -> str:
    msg = f"otp:{salt}:{email_digest}:{otp_code}".encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def issue_otp_challenge(
    *,
    email: str,
    otp_code: str,
    hmac_secret: str | bytes,
    ttl_seconds: int = 600,
    now: int | None = None,
    salt: str | None = None,
) -> str:
    """Issue a stateless HMAC-signed OTP challenge token bound to email digest and expiry."""
    if not isinstance(otp_code, str) or not otp_code.strip():
        raise GatewayValidationError("otp_code must be a non-empty string")
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds < 1:
        raise GatewayValidationError("ttl_seconds must be a positive integer")
    secret = _require_secret_bytes(hmac_secret)
    issued_at = int(time.time()) if now is None else int(now)
    challenge_salt = secrets.token_hex(16) if salt is None else salt
    if not isinstance(challenge_salt, str) or not challenge_salt:
        raise GatewayValidationError("salt must be a non-empty string")
    email_digest = compute_publisher_email_digest(email, hmac_secret=secret)
    payload = {
        "purpose": "otp_challenge",
        "email_digest": email_digest,
        "salt": challenge_salt,
        "otp_digest": _otp_digest(secret, challenge_salt, email_digest, otp_code),
        "iat": issued_at,
        "exp": issued_at + ttl_seconds,
    }
    return _sign_token(payload, secret)


def verify_otp_challenge(
    challenge_token: str,
    *,
    email: str,
    otp_code: str,
    hmac_secret: str | bytes,
    now: int | None = None,
) -> dict[str, Any]:
    """Verify an OTP challenge token against email, otp_code, HMAC signature, and expiry."""
    if not isinstance(otp_code, str) or not otp_code:
        raise GatewayValidationError("otp_code must be a non-empty string")
    secret = _require_secret_bytes(hmac_secret)
    payload = _verify_signed_token(
        challenge_token,
        secret=secret,
        expected_purpose="otp_challenge",
        now=now,
    )
    email_digest = compute_publisher_email_digest(email, hmac_secret=secret)
    stored_email_digest = payload.get("email_digest")
    if not isinstance(stored_email_digest, str) or not hmac.compare_digest(
        stored_email_digest, email_digest
    ):
        raise GatewayValidationError("OTP challenge email mismatch")

    salt = payload.get("salt")
    stored_otp_digest = payload.get("otp_digest")
    if not isinstance(salt, str) or not isinstance(stored_otp_digest, str):
        raise GatewayValidationError("Malformed OTP challenge claims")
    expected_otp_digest = _otp_digest(secret, salt, email_digest, otp_code)
    if not hmac.compare_digest(stored_otp_digest, expected_otp_digest):
        raise GatewayValidationError("Invalid OTP code")
    return payload


def issue_submission_token(
    *,
    email: str,
    hmac_secret: str | bytes,
    ttl_seconds: int = 1800,
    now: int | None = None,
    nonce: str | None = None,
) -> str:
    """Issue a short-lived stateless market submission token bound to email digest."""
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds < 1:
        raise GatewayValidationError("ttl_seconds must be a positive integer")
    secret = _require_secret_bytes(hmac_secret)
    issued_at = int(time.time()) if now is None else int(now)
    token_nonce = secrets.token_hex(16) if nonce is None else nonce
    if not isinstance(token_nonce, str) or not token_nonce:
        raise GatewayValidationError("nonce must be a non-empty string")
    payload = {
        "purpose": "market_submission",
        "email_digest": compute_publisher_email_digest(email, hmac_secret=secret),
        "nonce": token_nonce,
        "iat": issued_at,
        "exp": issued_at + ttl_seconds,
    }
    return _sign_token(payload, secret)


def verify_submission_token(
    token: str,
    *,
    hmac_secret: str | bytes,
    expected_email: str | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    """Verify a stateless market submission token against HMAC signature, expiry, and optional email."""
    secret = _require_secret_bytes(hmac_secret)
    payload = _verify_signed_token(
        token,
        secret=secret,
        expected_purpose="market_submission",
        now=now,
    )
    stored_email_digest = payload.get("email_digest")
    if not isinstance(stored_email_digest, str) or len(stored_email_digest) != 64:
        raise GatewayValidationError("Submission token missing valid email_digest")
    if expected_email is not None:
        expected_digest = compute_publisher_email_digest(expected_email, hmac_secret=secret)
        if not hmac.compare_digest(stored_email_digest, expected_digest):
            raise GatewayValidationError("Submission token email mismatch")
    return payload
