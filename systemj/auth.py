"""Signed stateless expiring admin session cookies with CSRF tokens and server-side revocation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from flask import Request, Response

from .config import Settings

SESSION_COOKIE_NAME = "systemj_admin"


@dataclass(frozen=True)
class AdminSession:
    sub: str
    iat: int
    exp: int
    csrf: str


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(raw: str) -> bytes:
    pad = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode((raw + pad).encode("ascii"))


def _sign(payload_b64: str, secret: str) -> str:
    mac = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return _b64encode(mac)


def verify_password(candidate: str, settings: Settings) -> bool:
    """Constant-time password check."""
    if not settings.admin_configured or not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), settings.admin_password.encode("utf-8"))


def create_session_token(settings: Settings) -> tuple[str, AdminSession]:
    """Mint a signed session token containing iat, exp, and a random CSRF token."""
    now = int(time.time())
    sess = AdminSession(
        sub="admin",
        iat=now,
        exp=now + settings.session_ttl_seconds,
        csrf=secrets.token_urlsafe(24),
    )
    body = _b64encode(
        json.dumps(
            {"sub": sess.sub, "iat": sess.iat, "exp": sess.exp, "csrf": sess.csrf},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    sig = _sign(body, settings.session_secret)
    return f"{body}.{sig}", sess


def read_session(request: Request, settings: Settings, revoked_before: int = 0) -> AdminSession | None:
    """Verify cookie signature, expiry, and server-side revocation timestamp."""
    if not settings.session_secret or not settings.admin_configured:
        return None
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    if not token or "." not in token:
        return None
    body, sig = token.split(".", 1)
    expected = _sign(body, settings.session_secret)
    if not hmac.compare_digest(sig.encode("ascii"), expected.encode("ascii")):
        return None
    try:
        data: dict[str, Any] = json.loads(_b64decode(body).decode("utf-8"))
        iat = int(data["iat"])
        exp = int(data["exp"])
        sub = str(data["sub"])
        csrf = str(data["csrf"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
    now = int(time.time())
    if sub != "admin" or not csrf or now >= exp or iat <= revoked_before:
        return None
    return AdminSession(sub=sub, iat=iat, exp=exp, csrf=csrf)


def set_session_cookie(response: Response, token: str, settings: Settings) -> Response:
    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="Lax",
        path="/",
    )
    return response


def clear_session_cookie(response: Response, settings: Settings) -> Response:
    response.delete_cookie(
        SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=settings.cookie_secure,
        samesite="Lax",
    )
    return response


def verify_csrf(request: Request, sess: AdminSession) -> bool:
    """Verify session-bound CSRF token from header or form field."""
    candidate = (
        request.headers.get("X-CSRF-Token")
        or request.form.get("csrf_token")
        or ""
    ).strip()
    if not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), sess.csrf.encode("utf-8"))


def is_same_origin(request: Request, settings: Settings) -> bool:
    """Check Sec-Fetch-Site, Origin, and Referer to block cross-site writes."""
    if (request.headers.get("Sec-Fetch-Site") or "").strip().lower() == "cross-site":
        return False
    allowed = {f"{request.scheme}://{request.host}".lower()}
    if settings.public_origin:
        allowed.add(settings.public_origin.lower())
    origin = request.headers.get("Origin")
    if origin:
        return origin.strip().rstrip("/").lower() in allowed
    referer = request.headers.get("Referer")
    if referer:
        from urllib.parse import urlsplit

        p = urlsplit(referer)
        if p.scheme and p.netloc:
            return f"{p.scheme}://{p.netloc}".lower() in allowed
    return True
